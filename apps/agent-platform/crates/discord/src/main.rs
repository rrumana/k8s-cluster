use agent_discord::{Access, Intent, intent};
use agent_kagent::{Client as AgentClient, Config as AgentConfig, Outcome, a2a, session};
use serenity::{
    all::{
        Channel, ChannelId, Context, CreateAllowedMentions, CreateMessage, EventHandler,
        GatewayIntents, Http, Message, Ready,
    },
    async_trait,
};
use sqlx::{PgPool, Row, postgres::PgPoolOptions};
use std::{
    env,
    error::Error,
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    },
    time::Duration,
};
use uuid::Uuid;

type WorkError = Box<dyn Error + Send + Sync>;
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
        eprintln!("discord gateway ready");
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
        if self
            .admit(
                &msg.id.get().to_string(),
                &msg.channel_id.get().to_string(),
                kind,
                text,
            )
            .await
            .is_err()
        {
            eprintln!("discord event admission failed");
        }
    }
}
#[derive(Debug)]
struct Event {
    id: String,
    channel: String,
    kind: String,
    payload: String,
    status: String,
    task_id: Option<String>,
    reply: Option<String>,
    delivery: String,
    lease: Uuid,
}
impl Handler {
    async fn admit(
        &self,
        id: &str,
        channel: &str,
        kind: &str,
        text: &str,
    ) -> Result<bool, WorkError> {
        let mut tx = self.db.begin().await?;
        // Serialize admission per channel so concurrent deliveries cannot race
        // past the bounded queue limit. Duplicate event IDs remain no-ops.
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(channel)
            .execute(&mut *tx)
            .await?;
        let changed=sqlx::query("INSERT INTO discord_events(event_id,channel_id,kind,payload,status) SELECT $1,$2,$3,$4,'accepted' WHERE (SELECT count(*) FROM discord_events WHERE channel_id=$2 AND status IN ('accepted','dispatching','submitted','uncertain')) < 64 ON CONFLICT DO NOTHING")
            .bind(id).bind(channel).bind(kind).bind(text).execute(&mut *tx).await?.rows_affected()==1;
        tx.commit().await?;
        Ok(changed)
    }

    async fn claim(&self) -> Result<Option<Event>, WorkError> {
        let mut tx = self.db.begin().await?;
        // A process may have died after Discord accepted a reply. Never send it twice.
        sqlx::query("UPDATE discord_events SET delivery_status='uncertain',lease_owner=NULL,lease_until=NULL,updated_at=now() WHERE delivery_status='sending' AND lease_until<now()")
            .execute(&mut *tx).await?;
        let row = sqlx::query("SELECT e.event_id,e.channel_id,e.kind,e.payload,e.status,e.task_id,e.reply_text,e.delivery_status FROM discord_events e WHERE (e.lease_until IS NULL OR e.lease_until<now()) AND (e.delivery_status='ready' OR (e.delivery_status='none' AND (e.status IN ('dispatching','submitted','uncertain') OR (e.status='accepted' AND (e.kind<>'conversation' OR NOT EXISTS (SELECT 1 FROM discord_events p WHERE p.channel_id=e.channel_id AND p.kind='conversation' AND p.event_id<>e.event_id AND (p.status IN ('dispatching','submitted','uncertain') OR (p.status='accepted' AND (p.created_at,p.event_id)<(e.created_at,e.event_id))))))))) ORDER BY e.created_at,e.event_id FOR UPDATE SKIP LOCKED LIMIT 1")
            .fetch_optional(&mut *tx).await?;
        let Some(row) = row else {
            tx.commit().await?;
            return Ok(None);
        };
        let id: String = row.get("event_id");
        let mut status: String = row.get("status");
        let delivery: String = row.get("delivery_status");
        let lease = Uuid::new_v4();
        if status == "accepted" && delivery == "none" {
            status = "dispatching".into();
        }
        sqlx::query("UPDATE discord_events SET status=$2,lease_owner=$3,lease_until=now()+interval '90 seconds',updated_at=now() WHERE event_id=$1")
            .bind(&id).bind(&status).bind(lease).execute(&mut *tx).await?;
        let event = Event {
            id,
            channel: row.get("channel_id"),
            kind: row.get("kind"),
            payload: row.get("payload"),
            status,
            task_id: row.get("task_id"),
            reply: row.get("reply_text"),
            delivery,
            lease,
        };
        tx.commit().await?;
        Ok(Some(event))
    }
    async fn defer(&self, e: &Event, uncertain: bool) -> Result<(), WorkError> {
        sqlx::query("UPDATE discord_events SET status=CASE WHEN $3 THEN 'uncertain' ELSE status END,lease_owner=NULL,lease_until=now()+interval '5 seconds',updated_at=now() WHERE event_id=$1 AND lease_owner=$2")
            .bind(&e.id).bind(e.lease).bind(uncertain).execute(&self.db).await?;
        Ok(())
    }
    async fn session(&self, channel: &str) -> Result<Option<String>, WorkError> {
        let request = format!("discord-session-{channel}");
        sqlx::query("INSERT INTO discord_sessions(channel_id,session_request_id) VALUES($1,$2) ON CONFLICT(channel_id) DO NOTHING").bind(channel).bind(&request).execute(&self.db).await?;
        let id: Option<String> =
            sqlx::query_scalar("SELECT session_id FROM discord_sessions WHERE channel_id=$1")
                .bind(channel)
                .fetch_one(&self.db)
                .await?;
        if id.is_some() {
            return Ok(id);
        }
        let session = match self
            .agent
            .create_session(
                self.agent_ref.clone(),
                &request,
                &format!("Discord channel {channel}"),
            )
            .await
        {
            Ok(Outcome::Acknowledged(s)) => s,
            _ => return Ok(None), // Session creation alone is idempotent with the same request ID.
        };
        let id:Option<String> = sqlx::query_scalar("UPDATE discord_sessions SET session_id=$2,updated_at=now() WHERE channel_id=$1 AND (session_id IS NULL OR session_id=$2) RETURNING session_id").bind(channel).bind(&session.id).fetch_optional(&self.db).await?;
        Ok(id)
    }
    async fn reserve(&self, e: &Event) -> Result<bool, WorkError> {
        let holder = Uuid::new_v5(
            &Uuid::NAMESPACE_OID,
            format!("discord-event-{}", e.id).as_bytes(),
        );
        let mut tx = self.db.begin().await?;
        // Lock the durable lease and permit in the same transaction; there is no
        // crash window with an untracked permit or an unclaimed network send.
        let valid:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM discord_events WHERE event_id=$1 AND lease_owner=$2 AND lease_until>now() AND status='dispatching' FOR UPDATE)").bind(&e.id).bind(e.lease).fetch_one(&mut *tx).await?;
        if !valid {
            tx.commit().await?;
            return Ok(false);
        }
        let row=sqlx::query("SELECT slot FROM permits WHERE pool='a2a' AND holder IS NULL ORDER BY slot DESC FOR UPDATE SKIP LOCKED LIMIT 1").fetch_optional(&mut *tx).await?;
        let Some(row) = row else {
            tx.commit().await?;
            return Ok(false);
        };
        let slot: i16 = row.get("slot");
        let generation:i64=sqlx::query_scalar("UPDATE permits SET holder=$2,class='interactive',generation=generation+1,deadline=now()+interval '61 minutes' WHERE pool='a2a' AND slot=$1 RETURNING generation").bind(slot).bind(holder).fetch_one(&mut *tx).await?;
        let changed=sqlx::query("UPDATE discord_events SET status='submitted',permit_holder=$3,permit_slot=$4,permit_generation=$5,updated_at=now() WHERE event_id=$1 AND lease_owner=$2 AND lease_until>now() AND status='dispatching'")
            .bind(&e.id).bind(e.lease).bind(holder).bind(slot).bind(generation).execute(&mut *tx).await?.rows_affected();
        if changed != 1 {
            tx.rollback().await?;
            return Ok(false);
        }
        tx.commit().await?;
        Ok(true)
    }
    async fn complete(&self, e: &Event, status: &str, reply: &str) -> Result<(), WorkError> {
        let mut tx = self.db.begin().await?;
        let row=sqlx::query("SELECT permit_holder,permit_slot,permit_generation FROM discord_events WHERE event_id=$1 AND lease_owner=$2 AND lease_until>now() FOR UPDATE")
            .bind(&e.id).bind(e.lease).fetch_optional(&mut *tx).await?;
        let Some(row) = row else {
            tx.rollback().await?;
            return Ok(());
        };
        sqlx::query("UPDATE discord_events SET status=$3,reply_text=$4,delivery_status='ready',lease_owner=NULL,lease_until=NULL,updated_at=now() WHERE event_id=$1 AND lease_owner=$2")
            .bind(&e.id).bind(e.lease).bind(status).bind(truncate(reply,1900)).execute(&mut *tx).await?;
        let holder: Option<Uuid> = row.get("permit_holder");
        let slot: Option<i16> = row.get("permit_slot");
        let generation: Option<i64> = row.get("permit_generation");
        if let (Some(holder), Some(slot), Some(generation)) = (holder, slot, generation) {
            sqlx::query("UPDATE permits SET holder=NULL,class=NULL,deadline=NULL WHERE pool='a2a' AND slot=$1 AND holder=$2 AND generation=$3").bind(slot).bind(holder).bind(generation).execute(&mut *tx).await?;
        }
        tx.commit().await?;
        Ok(())
    }
    async fn observe_task(&self, e: &Event, task: a2a::Task) -> Result<(), WorkError> {
        match task.status.as_ref().map(|s| s.state) {
            Some(3) => {
                let text: Vec<_> = task
                    .artifacts
                    .iter()
                    .flat_map(|a| a.parts.iter())
                    .filter_map(part_text)
                    .collect();
                let answer = if text.is_empty() {
                    task.status
                        .as_ref()
                        .and_then(|s| s.message.as_ref())
                        .and_then(message_text)
                        .unwrap_or_else(|| "The agent completed without text output.".into())
                } else {
                    text.join("\n")
                };
                self.complete(e, "completed", &answer).await
            }
            Some(4 | 5 | 7) => {
                self.complete(
                    e,
                    "rejected",
                    "The agent task did not complete successfully.",
                )
                .await
            }
            _ => self.defer(e, true).await,
        }
    }
    async fn find_task(
        &self,
        session_id: &str,
        message_id: &str,
    ) -> Result<Option<String>, WorkError> {
        let mut page = String::new();
        let mut seen = std::collections::HashSet::new();
        let mut found = None;
        loop {
            if !seen.insert(page.clone()) || seen.len() > 1000 {
                return Ok(None);
            }
            let page_result = match self
                .agent
                .list_tasks(&self.agent_ref, session_id, &page)
                .await?
            {
                Outcome::Acknowledged(p) => p,
                _ => return Ok(None),
            };
            for candidate in page_result.tasks {
                let task = match self
                    .agent
                    .get_task(&self.agent_ref, session_id, &candidate.id)
                    .await?
                {
                    Outcome::Acknowledged(t) => t,
                    _ => return Ok(None),
                };
                if task
                    .history
                    .iter()
                    .any(|m| m.message_id == message_id && m.context_id == session_id)
                {
                    if found.as_ref().is_some_and(|v| v != &task.id) {
                        return Ok(None);
                    }
                    found = Some(task.id);
                }
            }
            if page_result.next_page_token.is_empty() {
                return Ok(found);
            }
            page = page_result.next_page_token;
        }
    }
    async fn research(&self, e: &Event) -> Result<(), WorkError> {
        // The API explicitly deduplicates the same request under this stable key.
        let response = self
            .http
            .post(format!("{}/api/agent-platform/v1/runs", self.api))
            .bearer_auth(&self.bridge_token)
            .header("x-agent-owner", &self.owner_subject)
            .header("idempotency-key", format!("discord-{}", e.id))
            .json(&serde_json::json!({"kind":"research","brief":e.payload}))
            .send()
            .await;
        match response {
            Ok(r) if r.status().is_success() => {
                if let Some(id) = r
                    .json::<serde_json::Value>()
                    .await
                    .ok()
                    .and_then(|v| v.get("id")?.as_str().and_then(|s| Uuid::parse_str(s).ok()))
                {
                    self.complete(
                        e,
                        "completed",
                        &format!(
                            "Research run {id} created. View it at {}/agent-platform?pane=research",
                            self.webui
                        ),
                    )
                    .await
                } else {
                    self.defer(e, true).await
                }
            }
            Ok(r) if r.status().is_client_error() && !matches!(r.status().as_u16(), 408 | 429) => {
                self.complete(e, "rejected", "The research request was rejected.")
                    .await
            }
            _ => self.defer(e, true).await,
        }
    }
    async fn conversation(&self, e: &Event) -> Result<(), WorkError> {
        let Some(session_id) = self.session(&e.channel).await? else {
            return self.defer(e, e.status != "dispatching").await;
        };
        if e.status == "dispatching" {
            if !self.reserve(e).await? {
                return self.defer(e, false).await;
            }
            match self
                .agent
                .send_message(
                    &self.agent_ref,
                    &session_id,
                    &format!("discord-{}", e.id),
                    &e.payload,
                )
                .await
            {
                Ok(Outcome::Acknowledged(response)) => match response.payload {
                    Some(a2a::send_message_response::Payload::Task(task)) => {
                        let saved = sqlx::query("UPDATE discord_events SET task_id=$3 WHERE event_id=$1 AND lease_owner=$2 AND lease_until>now() AND (task_id IS NULL OR task_id=$3)").bind(&e.id).bind(e.lease).bind(&task.id).execute(&self.db).await?.rows_affected();
                        if saved != 1 {
                            return Ok(());
                        }
                        self.observe_task(e, task).await
                    }
                    Some(a2a::send_message_response::Payload::Message(message))
                        if message.role == 2 && message.task_id.is_empty() =>
                    {
                        self.complete(
                            e,
                            "completed",
                            &message_text(&message)
                                .unwrap_or_else(|| "The agent returned no text.".into()),
                        )
                        .await
                    }
                    _ => self.defer(e, true).await,
                },
                Ok(Outcome::Rejected(agent_kagent::Failure::Grpc(6))) => self.defer(e, true).await,
                Ok(Outcome::Rejected(_)) => {
                    self.complete(e, "rejected", "The agent rejected this message.")
                        .await
                }
                _ => self.defer(e, true).await,
            }
        } else {
            let task_id = match &e.task_id {
                Some(id) => Some(id.clone()),
                None => {
                    self.find_task(&session_id, &format!("discord-{}", e.id))
                        .await?
                }
            };
            let Some(task_id) = task_id else {
                return self.defer(e, true).await;
            };
            let saved = sqlx::query("UPDATE discord_events SET task_id=$3 WHERE event_id=$1 AND lease_owner=$2 AND lease_until>now() AND (task_id IS NULL OR task_id=$3)").bind(&e.id).bind(e.lease).bind(&task_id).execute(&self.db).await?.rows_affected();
            if saved != 1 {
                return Ok(());
            }
            match self
                .agent
                .get_task(&self.agent_ref, &session_id, &task_id)
                .await
            {
                Ok(Outcome::Acknowledged(task)) => self.observe_task(e, task).await,
                _ => self.defer(e, true).await,
            }
        }
    }
    async fn deliver(&self, e: &Event, http: &Http) -> Result<(), WorkError> {
        let Some(text) = &e.reply else {
            return self.defer(e, false).await;
        };
        let channel: u64 = e.channel.parse()?;
        let claimed=sqlx::query("UPDATE discord_events SET delivery_status='sending',updated_at=now() WHERE event_id=$1 AND lease_owner=$2 AND lease_until>now() AND delivery_status='ready'").bind(&e.id).bind(e.lease).execute(&self.db).await?.rows_affected()==1;
        if !claimed {
            return Ok(());
        }
        let message = CreateMessage::new()
            .content(text)
            .allowed_mentions(CreateAllowedMentions::new().replied_user(false));
        let result = ChannelId::new(channel).send_message(http, message).await;
        let (status, message_id) = match result {
            Ok(msg) => ("sent", Some(msg.id.get().to_string())),
            Err(_) => ("uncertain", None),
        };
        sqlx::query("UPDATE discord_events SET delivery_status=$3,delivery_message_id=$4,lease_owner=NULL,lease_until=NULL,updated_at=now() WHERE event_id=$1 AND lease_owner=$2 AND delivery_status='sending'")
            .bind(&e.id).bind(e.lease).bind(status).bind(message_id).execute(&self.db).await?;
        Ok(())
    }
    async fn work(&self, http: &Http) -> Result<bool, WorkError> {
        let Some(event) = self.claim().await? else {
            return Ok(false);
        };
        if event.delivery == "ready" {
            self.deliver(&event, http).await?;
        } else if event.kind == "research" {
            self.research(&event).await?;
        } else {
            self.conversation(&event).await?;
        }
        Ok(true)
    }
}
fn part_text(part: &a2a::Part) -> Option<String> {
    let thought = part
        .metadata
        .as_ref()
        .and_then(|m| m.fields.get("kagent.dev/a2a/thought"))
        .is_some_and(|v| {
            matches!(
                v.kind,
                Some(a2a::part_metadata_value::Kind::BoolValue(true))
            )
        });
    if thought {
        return None;
    }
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
fn api_origin() -> Result<String, Box<dyn Error>> {
    let value = required("AGENT_PLATFORM_API_URL")?;
    let url = reqwest::Url::parse(&value)?;
    // The API's cluster-local hop is deliberately plain HTTP behind namespace
    // NetworkPolicies; no other remote HTTP destination may receive the token.
    if url.scheme() == "http"
        && url.host_str() == Some("agent-platform-api.agent-platform.svc.cluster.local")
        && url.port() == Some(8080)
        && url.username().is_empty()
        && url.password().is_none()
        && url.path() == "/"
        && url.query().is_none()
        && url.fragment().is_none()
    {
        return Ok(value.trim_end_matches('/').into());
    }
    origin("AGENT_PLATFORM_API_URL")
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
    let api = api_origin()?;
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
    let handler = Arc::new(Handler {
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
    });
    let intents = GatewayIntents::GUILD_MESSAGES
        | GatewayIntents::DIRECT_MESSAGES
        | GatewayIntents::MESSAGE_CONTENT;
    let mut client = serenity::Client::builder(token, intents)
        .event_handler_arc(handler.clone())
        .await?;
    let discord_http = client.http.clone();
    let background = tokio::spawn(async move {
        loop {
            match handler.work(&discord_http).await {
                Ok(true) => (),
                Ok(false) => tokio::time::sleep(Duration::from_secs(1)).await,
                Err(_) => {
                    eprintln!("discord reconciliation failed");
                    tokio::time::sleep(Duration::from_secs(5)).await;
                }
            }
        }
    });
    let manager = client.shard_manager.clone();
    tokio::select! {
        result = client.start() => result?,
        _ = shutdown() => { manager.shutdown_all().await; }
    }
    background.abort();
    let _ = background.await;
    Ok(())
}

async fn shutdown() {
    #[cfg(unix)]
    {
        let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
            .expect("install SIGTERM handler");
        tokio::select! { _ = tokio::signal::ctrl_c() => {}, _ = term.recv() => {} }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}

#[cfg(test)]
mod durable_tests;
