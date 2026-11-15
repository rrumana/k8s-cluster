use agent_discord::{Access, Intent, intent};
use agent_kagent::{Client as AgentClient, Config as AgentConfig, Outcome, a2a, session};
use agent_store::{Class, Permit, Pool};
use serenity::{
    all::{
        Channel, Context, CreateAllowedMentions, CreateMessage, EventHandler, GatewayIntents,
        Message, Ready,
    },
    async_trait,
};
use sqlx::{PgPool, Row, postgres::PgPoolOptions};
use std::{
    env,
    error::Error,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};
use uuid::Uuid;

struct Handler {
    access: Access,
    bot_id: AtomicU64,
    db: PgPool,
    agent: AgentClient,
    agent_ref: session::ResourceReference,
    http: reqwest::Client,
    api: String,
    owner_subject: String,
    bridge_token: String,
    webui: String,
}
#[async_trait]
impl EventHandler for Handler {
    async fn ready(&self, _: Context, data: Ready) {
        self.bot_id.store(data.user.id.get(), Ordering::Relaxed);
    }
    async fn message(&self, ctx: Context, msg: Message) {
        let bot_id = self.bot_id.load(Ordering::Relaxed);
        if bot_id == 0
            || msg.author.bot
            || msg.author.id.get() != self.access.owner
            || !self.access.channels.contains(&msg.channel_id.get())
        {
            return;
        }
        let guild = msg.guild_id.map(|id| id.get());
        let direct = if guild.is_none() {
            matches!(msg.channel_id.to_channel(&ctx.http).await, Ok(Channel::Private(channel)) if channel.recipient.id.get() == self.access.owner)
        } else {
            false
        };
        let mentioned = msg.mentions.iter().any(|user| user.id.get() == bot_id);
        if !self.access.permits(
            msg.author.id.get(),
            msg.author.bot,
            guild,
            msg.channel_id.get(),
            direct,
            mentioned,
        ) {
            return;
        }
        let body = msg
            .content
            .replace(&format!("<@{bot_id}>"), "")
            .replace(&format!("<@!{bot_id}>"), "");
        let Some(intent) = intent(&body) else {
            return;
        };
        let (kind, text) = match intent {
            Intent::Research(t) => ("research", t),
            Intent::Conversation(t) => ("conversation", t),
        };
        if text.len() > 65536 {
            return;
        }
        let event_id = msg.id.get().to_string();
        let channel = msg.channel_id.get().to_string();
        // Committing before any downstream side effect makes a redelivery a no-op.
        let admitted = sqlx::query("INSERT INTO discord_events(event_id,channel_id,kind,payload,status) VALUES($1,$2,$3,$4,'accepted') ON CONFLICT DO NOTHING")
            .bind(&event_id).bind(&channel).bind(kind).bind(text).execute(&self.db).await;
        if !matches!(admitted, Ok(done) if done.rows_affected() == 1) {
            return;
        }
        let answer = if kind == "research" {
            self.research(&event_id, text).await
        } else {
            self.conversation(&event_id, &channel, text).await
        };
        // The response contains no automatic mentions, including mentions in model output.
        let message = CreateMessage::new()
            .content(truncate(&answer, 1900))
            .allowed_mentions(CreateAllowedMentions::new().replied_user(false));
        let _ = msg.channel_id.send_message(&ctx.http, message).await;
    }
}
impl Handler {
    async fn mark(&self, event: &str, status: &str, task: Option<&str>) -> bool {
        matches!(sqlx::query("UPDATE discord_events SET status=$2,task_id=COALESCE($3,task_id),updated_at=now() WHERE event_id=$1")
            .bind(event).bind(status).bind(task).execute(&self.db).await, Ok(done) if done.rows_affected() == 1)
    }
    async fn research(&self, event: &str, text: &str) -> String {
        if !self.mark(event, "submitted", None).await {
            return "The request could not be recorded; nothing was sent.".into();
        }
        let response = self
            .http
            .post(format!("{}/api/agent-platform/v1/runs", self.api))
            .bearer_auth(&self.bridge_token)
            .header("x-agent-owner", &self.owner_subject)
            .header("idempotency-key", format!("discord-{event}"))
            .json(&serde_json::json!({"kind":"research","brief":text}))
            .send()
            .await;
        match response {
            Ok(r) if r.status().is_success() => {
                match r
                    .json::<serde_json::Value>()
                    .await
                    .ok()
                    .and_then(|v| v.get("id")?.as_str().map(str::to_owned))
                {
                    Some(id) => {
                        self.mark(event, "completed", None).await;
                        format!(
                            "Research run {id} created. View it at {}/agent-platform?pane=research",
                            self.webui
                        )
                    }
                    None => {
                        self.mark(event, "uncertain", None).await;
                        "The research request may have been accepted, but its response was incomplete. Check the Research pane before trying again.".into()
                    }
                }
            }
            Ok(r)
                if r.status().is_client_error()
                    && r.status().as_u16() != 408
                    && r.status().as_u16() != 429 =>
            {
                self.mark(event, "rejected", None).await;
                "The research request was rejected.".into()
            }
            _ => {
                self.mark(event, "uncertain", None).await;
                "The research request may have been accepted. Check the Research pane before trying again.".into()
            }
        }
    }
    async fn conversation(&self, event: &str, channel: &str, text: &str) -> String {
        let session_id = match self.session(channel).await {
            Some(s) => s,
            None => {
                self.mark(event, "uncertain", None).await;
                return "The conversation session could not be confirmed. No message was sent; contact the operator.".into();
            }
        };
        // Persist the deterministic holder before acquiring. A crash between
        // acquisition and fence persistence leaves an identifiable orphan.
        let holder = Uuid::new_v5(
            &Uuid::NAMESPACE_OID,
            format!("discord-event-{event}").as_bytes(),
        );
        let recorded = sqlx::query(
            "UPDATE discord_events SET permit_holder=$2 WHERE event_id=$1 AND status='accepted'",
        )
        .bind(event)
        .bind(holder)
        .execute(&self.db)
        .await;
        if !matches!(recorded, Ok(done) if done.rows_affected()==1) {
            return "The message could not be recorded; nothing was sent.".into();
        }
        let permit =
            match agent_store::acquire(&self.db, Pool::A2a, Class::Interactive, holder, 3660).await
            {
                Ok(Some(permit)) => permit,
                _ => {
                    self.mark(event, "rejected", None).await;
                    return "The agent is at capacity; nothing was sent.".into();
                }
            };
        let recorded = sqlx::query("UPDATE discord_events SET permit_slot=$2,permit_generation=$3,status='submitted',updated_at=now() WHERE event_id=$1 AND permit_holder=$4 AND status='accepted'")
            .bind(event).bind(permit.slot).bind(permit.generation).bind(permit.holder).execute(&self.db).await;
        if !matches!(recorded, Ok(done) if done.rows_affected()==1) {
            let _ = agent_store::release(&self.db, &permit).await;
            return "The message could not be recorded; nothing was sent.".into();
        }
        // Immutable payload and fence are committed before dispatch.
        match self
            .agent
            .send_message(
                &self.agent_ref,
                &session_id,
                &format!("discord-{event}"),
                text,
            )
            .await
        {
            Ok(Outcome::Acknowledged(response)) => match response.payload {
                Some(a2a::send_message_response::Payload::Message(message))
                    if message.role == 2 && message.task_id.is_empty() =>
                {
                    self.mark(event, "completed", None).await;
                    let _ = agent_store::release(&self.db, &permit).await;
                    message_text(&message).unwrap_or_else(|| "The agent returned no text.".into())
                }
                Some(a2a::send_message_response::Payload::Message(_)) => {
                    self.mark(event, "uncertain", None).await;
                    "The agent returned an unsupported response; its outcome must be reconciled."
                        .into()
                }
                Some(a2a::send_message_response::Payload::Task(task)) => {
                    self.mark(event, "submitted", Some(&task.id)).await;
                    self.wait_for_task(event, &session_id, task, &permit).await
                }
                None => {
                    self.mark(event, "uncertain", None).await;
                    "The agent response was incomplete; do not resend automatically.".into()
                }
            },
            Ok(Outcome::Rejected(agent_kagent::Failure::Grpc(6))) => {
                self.mark(event, "uncertain", None).await;
                "The agent reports an existing operation; its outcome must be reconciled before retrying.".into()
            }
            Ok(Outcome::Rejected(_)) => {
                self.mark(event, "rejected", None).await;
                let _ = agent_store::release(&self.db, &permit).await;
                "The agent rejected this message.".into()
            }
            _ => {
                self.mark(event, "uncertain", None).await;
                "The agent may have received this message; its outcome is uncertain. Do not resend automatically.".into()
            }
        }
    }
    async fn session(&self, channel: &str) -> Option<String> {
        let request = format!("discord-session-{channel}");
        sqlx::query("INSERT INTO discord_sessions(channel_id,session_request_id) VALUES($1,$2) ON CONFLICT(channel_id) DO NOTHING")
            .bind(channel).bind(&request).execute(&self.db).await.ok()?;
        let mut tx = self.db.begin().await.ok()?;
        let row =
            sqlx::query("SELECT session_id FROM discord_sessions WHERE channel_id=$1 FOR UPDATE")
                .bind(channel)
                .fetch_one(&mut *tx)
                .await
                .ok()?;
        let existing: Option<String> = row.try_get("session_id").ok()?;
        if let Some(id) = existing {
            tx.commit().await.ok()?;
            return Some(id);
        }
        let session = match self
            .agent
            .create_session(
                self.agent_ref.clone(),
                &request,
                &format!("Discord channel {channel}"),
            )
            .await
            .ok()?
        {
            Outcome::Acknowledged(value) => value,
            _ => return None,
        };
        sqlx::query(
            "UPDATE discord_sessions SET session_id=$2,updated_at=now() WHERE channel_id=$1",
        )
        .bind(channel)
        .bind(&session.id)
        .execute(&mut *tx)
        .await
        .ok()?;
        tx.commit().await.ok()?;
        Some(session.id)
    }
    async fn wait_for_task(
        &self,
        event: &str,
        session: &str,
        mut task: a2a::Task,
        permit: &Permit,
    ) -> String {
        for _ in 0..20 {
            match task.status.as_ref().map(|s| s.state) {
                Some(3) => {
                    self.mark(event, "completed", Some(&task.id)).await;
                    let _ = agent_store::release(&self.db, permit).await;
                    let text: Vec<String> = task
                        .artifacts
                        .iter()
                        .flat_map(|a| a.parts.iter())
                        .filter_map(part_text)
                        .collect();
                    return if text.is_empty() {
                        task.status
                            .as_ref()
                            .and_then(|s| s.message.as_ref())
                            .and_then(message_text)
                            .unwrap_or_else(|| "The agent completed without text output.".into())
                    } else {
                        text.join("\n")
                    };
                }
                Some(4 | 5 | 7) => {
                    self.mark(event, "rejected", Some(&task.id)).await;
                    let _ = agent_store::release(&self.db, permit).await;
                    return "The agent task did not complete successfully.".into();
                }
                Some(6 | 8) => {
                    self.mark(event, "uncertain", Some(&task.id)).await;
                    return "The agent needs input or authorization; the task was not retried."
                        .into();
                }
                Some(1 | 2) => (),
                _ => {
                    self.mark(event, "uncertain", Some(&task.id)).await;
                    return "The agent returned an unsupported task state; the task was not retried.".into();
                }
            }
            tokio::time::sleep(Duration::from_secs(2)).await;
            match self
                .agent
                .get_task(&self.agent_ref, session, &task.id)
                .await
            {
                Ok(Outcome::Acknowledged(value)) => task = value,
                _ => {
                    self.mark(event, "uncertain", Some(&task.id)).await;
                    return "The agent task could not be observed; it may still be running.".into();
                }
            }
        }
        self.mark(event, "uncertain", Some(&task.id)).await;
        "The agent task is still running; no retry was attempted.".into()
    }
}
fn part_text(part: &a2a::Part) -> Option<String> {
    match &part.content {
        Some(a2a::part::Content::Text(s)) if !s.is_empty() => Some(s.clone()),
        _ => None,
    }
}
fn message_text(message: &a2a::Message) -> Option<String> {
    let v: Vec<_> = message.parts.iter().filter_map(part_text).collect();
    if v.is_empty() {
        None
    } else {
        Some(v.join("\n"))
    }
}
fn truncate(text: &str, max_units: usize) -> String {
    if text.encode_utf16().count() <= max_units {
        return text.into();
    }
    let mut result = String::new();
    let mut units = 0;
    for ch in text.chars() {
        if units + ch.len_utf16() >= max_units {
            break;
        }
        result.push(ch);
        units += ch.len_utf16();
    }
    result.push('…');
    result
}

fn required(name: &str) -> Result<String, Box<dyn Error>> {
    let v = env::var(name)?;
    if v.trim().is_empty() {
        Err(format!("{name} is required").into())
    } else {
        Ok(v)
    }
}
fn origin(name: &str) -> Result<String, Box<dyn Error>> {
    let value = required(name)?;
    let url = reqwest::Url::parse(&value)?;
    let local = matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "::1"));
    if (url.scheme() != "https" && !(local && url.scheme() == "http"))
        || url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(format!("{name} must be an HTTPS origin").into());
    }
    Ok(value.trim_end_matches('/').into())
}
#[tokio::main]
async fn main() -> Result<(), Box<dyn Error>> {
    let access = Access::parse(
        &required("DISCORD_OWNER_ID")?,
        &required("DISCORD_GUILD_ID")?,
        &required("DISCORD_CHANNEL_IDS")?,
    )
    .ok_or("Discord owner, guild and channel IDs must be nonzero numeric IDs")?;
    let token = required("DISCORD_BOT_TOKEN")?;
    let bridge_token = required("BRIDGE_TOKEN")?;
    if bridge_token.len() < 32 {
        return Err("BRIDGE_TOKEN must be at least 32 bytes".into());
    }
    let agent = AgentClient::new(AgentConfig {
        endpoint: origin("KAGENT_URL")?,
        token_path: required("KAGENT_TOKEN_PATH")?.into(),
        ca_cert_path: env::var("KAGENT_CA_PATH").ok().map(Into::into),
        request_timeout: Duration::from_secs(20),
    })?;
    let api = origin("AGENT_PLATFORM_API_URL")?;
    let webui = origin("OPEN_WEBUI_URL")?;
    let owner_subject = required("OWNER_SUBJECT")?;
    let agent_ref = session::ResourceReference {
        namespace: required("KAGENT_AGENT_NAMESPACE")?,
        name: required("KAGENT_AGENT_NAME")?,
    };
    let db = PgPoolOptions::new()
        .max_connections(2)
        .connect(&required("DATABASE_URL")?)
        .await?;
    let mut http = reqwest::Client::builder()
        .timeout(Duration::from_secs(20))
        .redirect(reqwest::redirect::Policy::none())
        .no_proxy();
    if let Ok(path) = env::var("AGENT_PLATFORM_CA_PATH") {
        http = http.add_root_certificate(reqwest::Certificate::from_pem(&std::fs::read(path)?)?);
    }
    let http = http.build()?;
    let handler = Handler {
        access,
        bot_id: AtomicU64::new(0),
        db,
        agent,
        agent_ref,
        http,
        api,
        owner_subject,
        bridge_token,
        webui,
    };
    let intents = GatewayIntents::GUILD_MESSAGES
        | GatewayIntents::DIRECT_MESSAGES
        | GatewayIntents::MESSAGE_CONTENT;
    let mut client = serenity::Client::builder(token, intents)
        .event_handler(handler)
        .await?;
    client.start().await?;
    Ok(())
}
