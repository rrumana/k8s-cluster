//! Durable A2A operation executor. Unknown dispatch is never automatically retried.
use agent_kagent::{Client, Outcome, a2a, session};
use agent_store::{Class, Pool};
use sha2::{Digest, Sha256};
use sqlx::{PgPool, Row};
use uuid::Uuid;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("database error")]
    Database(#[from] sqlx::Error),
    #[error("agent adapter error")]
    Adapter(#[from] agent_kagent::Error),
    #[error("operation payload or agent conflicts with its idempotency key")]
    Conflict,
    #[error("invalid operation input")]
    Invalid,
}
#[derive(Clone, Debug)]
pub struct Request {
    pub run_id: Uuid,
    pub step_key: String,
    pub agent: session::ResourceReference,
    pub message: String,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Progress {
    NoCapacity,
    Pending,
    Running,
    Cancelling,
    Uncertain,
    Completed,
    Failed,
    Cancelled,
}

/// Result references point to a separately persisted evidence artifact. This
/// executor does not synthesize findings or report text.
#[derive(Clone)]
pub struct Executor {
    db: PgPool,
    client: Client,
    retry_opening_messages: bool,
}

impl Executor {
    pub fn new(db: PgPool, client: Client) -> Self {
        Self {
            db,
            client,
            retry_opening_messages: std::env::var("KAGENT_OPENING_MESSAGE_DEDUP")
                .is_ok_and(|v| v == "true"),
        }
    }
    /// Enable only for a verified Kagent deployment implementing the pinned
    /// session-scoped opening-message deduplication and dispatch fence.
    pub fn with_opening_message_retry(mut self) -> Self {
        self.retry_opening_messages = true;
        self
    }
    /// Look up the durable operation ID for later polling or cancellation.
    pub async fn operation_id(&self, run_id: Uuid, step_key: &str) -> Result<Option<Uuid>, Error> {
        Ok(
            sqlx::query_scalar("SELECT id FROM agent_operations WHERE run_id=$1 AND step_key=$2")
                .bind(run_id)
                .bind(step_key)
                .fetch_optional(&self.db)
                .await?,
        )
    }
    pub async fn execute(&self, request: &Request) -> Result<Progress, Error> {
        validate(request)?;
        let hash = request_hash(request);
        let operation_id = Uuid::new_v4();
        let session_request_id = format!("session-{operation_id}");
        let message_id = format!("message-{operation_id}");
        sqlx::query("INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256) VALUES($1,$2,$3,$4,$5,'prepared',$6,$7,$8) ON CONFLICT(run_id,step_key) DO NOTHING")
            .bind(operation_id).bind(request.run_id).bind(&request.step_key).bind(session_request_id).bind(message_id).bind(&request.agent.namespace).bind(&request.agent.name).bind(hash.as_slice()).execute(&self.db).await?;
        let row = sqlx::query("SELECT id,session_request_id,session_id,message_id,task_id,status,request_sha256,agent_namespace,agent_name FROM agent_operations WHERE run_id=$1 AND step_key=$2")
            .bind(request.run_id).bind(&request.step_key).fetch_one(&self.db).await?;
        if row.get::<Vec<u8>, _>("request_sha256") != hash
            || row.get::<String, _>("agent_namespace") != request.agent.namespace
            || row.get::<String, _>("agent_name") != request.agent.name
        {
            return Err(Error::Conflict);
        }
        let id: Uuid = row.get("id");
        let status: String = row.get("status");
        if status != "prepared" {
            if self.retry_opening_messages
                && matches!(status.as_str(), "submitted" | "uncertain")
                && row.get::<Option<String>, _>("task_id").is_none()
            {
                // The persisted hash, session and opening-message ID must be
                // identical. This claim limits repeated attempts; it does not
                // grant authority to release a permit or assume nonacceptance.
                let claimed = sqlx::query("UPDATE agent_operations SET updated_at=now() WHERE id=$1 AND status IN ('submitted','uncertain') AND task_id IS NULL AND cancel_requested=false AND updated_at < now() - make_interval(secs => (10 + get_byte(uuid_send(id), 15) % 21)::double precision)")
                    .bind(id).execute(&self.db).await?.rows_affected() == 1;
                if claimed && let Some(sid) = row.get::<Option<String>, _>("session_id") {
                    return self
                        .send_opening(id, request, &sid, &row.get::<String, _>("message_id"))
                        .await;
                }
            }
            return self.observe(id, &request.agent).await;
        }
        let sid: String = match row.get::<Option<String>, _>("session_id") {
            Some(id) => id,
            None => match self
                .client
                .create_session(
                    request.agent.clone(),
                    &row.get::<String, _>("session_request_id"),
                    "research operation",
                )
                .await?
            {
                Outcome::Acknowledged(session) => {
                    let saved: Option<String> = sqlx::query_scalar("UPDATE agent_operations SET session_id=$2,agent_revision=$3,updated_at=now() WHERE id=$1 AND status='prepared' AND (session_id IS NULL OR session_id=$2) RETURNING session_id")
                        .bind(id).bind(&session.id).bind(&session.prepared_revision).fetch_optional(&self.db).await?;
                    if saved.is_none() {
                        return self.observe(id, &request.agent).await;
                    }
                    session.id
                }
                Outcome::Uncertain(_) => return Ok(Progress::Uncertain),
                Outcome::Rejected(_) => {
                    let updated = sqlx::query("UPDATE agent_operations SET status='failed',terminal_observed_at=now(),updated_at=now() WHERE id=$1 AND status='prepared' AND session_id IS NULL")
                        .bind(id).execute(&self.db).await?.rows_affected();
                    if updated == 1 {
                        return Ok(Progress::Failed);
                    }
                    return self.observe(id, &request.agent).await;
                }
            },
        };
        let Some(permit) =
            agent_store::acquire(&self.db, Pool::A2a, Class::Background, id, 3600).await?
        else {
            return Ok(Progress::NoCapacity);
        };
        // Commit the irreversible send claim and fencing info before the network call.
        let claimed = sqlx::query("UPDATE agent_operations SET status='submitted',permit_pool=$2,permit_slot=$3,permit_generation=$4,started_at=COALESCE(started_at,now()),updated_at=now() WHERE id=$1 AND status='prepared' AND cancel_requested=false AND session_id=$5")
            .bind(id).bind(&permit.pool).bind(permit.slot).bind(permit.generation).bind(&sid).execute(&self.db).await?.rows_affected() == 1;
        if !claimed {
            agent_store::release(&self.db, &permit).await?;
            return self.observe(id, &request.agent).await;
        }
        let message_id: String = row.get("message_id");
        self.send_opening(id, request, &sid, &message_id).await
    }
    async fn send_opening(
        &self,
        id: Uuid,
        request: &Request,
        sid: &str,
        message_id: &str,
    ) -> Result<Progress, Error> {
        match self
            .client
            .send_message(&request.agent, sid, message_id, &request.message)
            .await
        {
            Ok(Outcome::Acknowledged(response)) => match response.payload {
                Some(a2a::send_message_response::Payload::Task(task)) => {
                    self.record_task(id, &task).await?;
                    self.observe(id, &request.agent).await
                }
                _ => {
                    eprintln!("a2a dispatch {id}: direct message response is uncertain");
                    self.mark_uncertain(id, "direct_response").await?;
                    Ok(Progress::Uncertain)
                }
            },
            Ok(Outcome::Uncertain(reason)) => {
                // Only a fixed enum/status is logged; no prompt, token or URL.
                eprintln!("a2a dispatch {id}: uncertain {reason:?}");
                self.mark_uncertain(id, &format!("uncertain:{reason:?}"))
                    .await?;
                Ok(Progress::Uncertain)
            }
            Ok(Outcome::Rejected(reason)) => {
                // An upstream rejection does not disprove acceptance by an
                // earlier in-flight attempt of this same operation.
                eprintln!("a2a dispatch {id}: rejected {reason:?}");
                self.mark_uncertain(id, &format!("rejected:{reason:?}"))
                    .await?;
                Ok(Progress::Uncertain)
            }
            Err(error) => {
                eprintln!("a2a dispatch {id}: adapter error {error}");
                self.mark_uncertain(id, "adapter_error").await?;
                Ok(Progress::Uncertain)
            }
        }
    }
    async fn mark_uncertain(&self, id: Uuid, reason: &str) -> Result<(), Error> {
        sqlx::query("UPDATE agent_operations SET status='uncertain',dispatch_reason=$2,updated_at=now() WHERE id=$1 AND status IN ('submitted','uncertain') AND task_id IS NULL").bind(id).bind(reason).execute(&self.db).await?;
        Ok(())
    }
    async fn record_task(&self, id: Uuid, task: &a2a::Task) -> Result<(), Error> {
        sqlx::query("UPDATE agent_operations SET task_id=$2,status='running',updated_at=now() WHERE id=$1 AND status IN ('submitted','uncertain') AND (task_id IS NULL OR task_id=$2)").bind(id).bind(&task.id).execute(&self.db).await?;
        Ok(())
    }
    pub async fn observe(
        &self,
        id: Uuid,
        agent: &session::ResourceReference,
    ) -> Result<Progress, Error> {
        let row = sqlx::query("SELECT session_id,message_id,task_id,status,agent_namespace,agent_name,cancel_requested FROM agent_operations WHERE id=$1").bind(id).fetch_one(&self.db).await?;
        if row.get::<String, _>("agent_namespace") != agent.namespace
            || row.get::<String, _>("agent_name") != agent.name
        {
            return Err(Error::Conflict);
        }
        let status: String = row.get("status");
        match status.as_str() {
            "prepared" => return Ok(Progress::Pending),
            "completed" => return Ok(Progress::Completed),
            "failed" => return Ok(Progress::Failed),
            "cancelled" => return Ok(Progress::Cancelled),
            _ => (),
        }
        let Some(sid) = row.get::<Option<String>, _>("session_id") else {
            return Ok(Progress::Uncertain);
        };
        let task_id = match row.get::<Option<String>, _>("task_id") {
            Some(id) => Some(id),
            None => {
                self.find_message(agent, &sid, &row.get::<String, _>("message_id"))
                    .await?
            }
        };
        let Some(task_id) = task_id else {
            if row.get::<bool, _>("cancel_requested") {
                return self.cancel_taskless(id, &sid).await;
            }
            return Ok(Progress::Uncertain);
        };
        self.record_task(
            id,
            &a2a::Task {
                id: task_id.clone(),
                ..Default::default()
            },
        )
        .await?;
        if row.get::<bool, _>("cancel_requested") && status != "cancelling" {
            return self.cancel_known(id, agent, &sid, &task_id).await;
        }
        match self.client.get_task(agent, &sid, &task_id).await? {
            Outcome::Acknowledged(task) => {
                let result = self.record_terminal(id, &task).await?;
                Ok(if result == Progress::Running && status == "cancelling" {
                    Progress::Cancelling
                } else {
                    result
                })
            }
            _ => Ok(Progress::Uncertain),
        }
    }
    /// Requests cancellation once. An ambiguous cancellation is reconciled by
    /// observing the task; it is never treated as proof of termination.
    pub async fn cancel(
        &self,
        id: Uuid,
        agent: &session::ResourceReference,
    ) -> Result<Progress, Error> {
        let row = sqlx::query("UPDATE agent_operations SET cancel_requested=CASE WHEN status IN ('completed','failed','cancelled') THEN cancel_requested ELSE true END,terminal_observed_at=CASE WHEN status='prepared' THEN now() ELSE terminal_observed_at END,updated_at=CASE WHEN status IN ('completed','failed','cancelled') THEN updated_at ELSE now() END,status=CASE WHEN status='prepared' THEN 'cancelled' ELSE status END WHERE id=$1 AND agent_namespace=$2 AND agent_name=$3 RETURNING session_id,task_id,status")
            .bind(id).bind(&agent.namespace).bind(&agent.name).fetch_optional(&self.db).await?.ok_or(Error::Conflict)?;
        match row.get::<String, _>("status").as_str() {
            "cancelled" => return Ok(Progress::Cancelled),
            "completed" => return Ok(Progress::Completed),
            "failed" => return Ok(Progress::Failed),
            "cancelling" => return Ok(Progress::Cancelling),
            _ => (),
        }
        let Some(sid) = row.get::<Option<String>, _>("session_id") else {
            return Ok(Progress::Uncertain);
        };
        let Some(task_id) = row.get::<Option<String>, _>("task_id") else {
            return self.cancel_taskless(id, &sid).await;
        };
        self.cancel_known(id, agent, &sid, &task_id).await
    }
    async fn cancel_taskless(&self, id: Uuid, sid: &str) -> Result<Progress, Error> {
        // The upstream non-force deletion takes the same session lock as
        // dispatch, revokes an unused dispatch, and refuses active tasks. Only
        // a confirmed DELETED tombstone proves that no late send can start.
        let claimed = sqlx::query("UPDATE agent_operations SET updated_at=now() WHERE id=$1 AND cancel_requested=true AND task_id IS NULL AND status IN ('submitted','uncertain') AND updated_at < now() - interval '10 seconds'")
            .bind(id).execute(&self.db).await?.rows_affected() == 1;
        if !claimed {
            return Ok(Progress::Uncertain);
        }
        if !matches!(
            self.client.delete_session(sid).await,
            Ok(Outcome::Acknowledged(_))
        ) {
            return Ok(Progress::Uncertain);
        }
        let mut tx = self.db.begin().await?;
        let row = sqlx::query("SELECT task_id,status,cancel_requested,permit_pool,permit_slot,permit_generation FROM agent_operations WHERE id=$1 FOR UPDATE")
            .bind(id).fetch_one(&mut *tx).await?;
        if !row.get::<bool, _>("cancel_requested")
            || row.get::<Option<String>, _>("task_id").is_some()
            || !matches!(
                row.get::<String, _>("status").as_str(),
                "submitted" | "uncertain"
            )
        {
            tx.commit().await?;
            return Ok(Progress::Uncertain);
        }
        sqlx::query("UPDATE agent_operations SET status='cancelled',terminal_observed_at=now(),updated_at=now() WHERE id=$1")
            .bind(id)
            .execute(&mut *tx)
            .await?;
        sqlx::query("UPDATE permits SET holder=NULL,class=NULL,deadline=NULL WHERE pool=$1 AND slot=$2 AND holder=$3 AND generation=$4")
            .bind(row.get::<Option<String>,_>("permit_pool")).bind(row.get::<Option<i16>,_>("permit_slot"))
            .bind(id).bind(row.get::<Option<i64>,_>("permit_generation")).execute(&mut *tx).await?;
        tx.commit().await?;
        Ok(Progress::Cancelled)
    }
    async fn cancel_known(
        &self,
        id: Uuid,
        agent: &session::ResourceReference,
        sid: &str,
        task_id: &str,
    ) -> Result<Progress, Error> {
        let claimed = sqlx::query("UPDATE agent_operations SET status='cancelling',updated_at=now() WHERE id=$1 AND status='running' AND task_id=$2")
            .bind(id).bind(task_id).execute(&self.db).await?.rows_affected() == 1;
        if !claimed {
            return Ok(Progress::Uncertain);
        }
        match self.client.cancel_task(agent, sid, task_id).await {
            Ok(Outcome::Acknowledged(task)) => {
                let result = self.record_terminal(id, &task).await?;
                Ok(if result == Progress::Running {
                    Progress::Cancelling
                } else {
                    result
                })
            }
            _ => Ok(Progress::Uncertain),
        }
    }
    async fn find_message(
        &self,
        agent: &session::ResourceReference,
        sid: &str,
        message_id: &str,
    ) -> Result<Option<String>, Error> {
        let mut page = String::new();
        let mut seen = std::collections::HashSet::new();
        let mut found = None;
        loop {
            if !seen.insert(page.clone()) || seen.len() > 1000 {
                return Ok(None);
            }
            let page_result = match self.client.list_tasks(agent, sid, &page).await? {
                Outcome::Acknowledged(v) => v,
                _ => return Ok(None),
            };
            for candidate in page_result.tasks {
                let task = match self.client.get_task(agent, sid, &candidate.id).await? {
                    Outcome::Acknowledged(task) => task,
                    _ => return Ok(None),
                };
                if task
                    .history
                    .iter()
                    .any(|m| m.message_id == message_id && m.context_id == sid)
                {
                    if found.as_ref().is_some_and(|id| id != &task.id) {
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
    /// Fetch the actual completed task and artifacts; never manufactures findings.
    /// A caller must persist the returned evidence before upstream retention ends.
    pub async fn completed_task(
        &self,
        id: Uuid,
        agent: &session::ResourceReference,
    ) -> Result<Option<a2a::Task>, Error> {
        let row = sqlx::query("SELECT session_id,task_id,status,agent_namespace,agent_name FROM agent_operations WHERE id=$1").bind(id).fetch_one(&self.db).await?;
        if row.get::<String, _>("agent_namespace") != agent.namespace
            || row.get::<String, _>("agent_name") != agent.name
        {
            return Err(Error::Conflict);
        }
        if row.get::<String, _>("status") != "completed" {
            return Ok(None);
        }
        let Some(sid) = row.get::<Option<String>, _>("session_id") else {
            return Ok(None);
        };
        let Some(task_id) = row.get::<Option<String>, _>("task_id") else {
            return Ok(None);
        };
        match self.client.get_task(agent, &sid, &task_id).await? {
            Outcome::Acknowledged(task) if task.status.as_ref().is_some_and(|s| s.state == 3) => {
                Ok(Some(task))
            }
            _ => Ok(None),
        }
    }
    async fn record_terminal(&self, id: Uuid, task: &a2a::Task) -> Result<Progress, Error> {
        let (status, progress) = match task.status.as_ref().map(|s| s.state) {
            Some(3) => ("completed", Progress::Completed),
            Some(4 | 7) => ("failed", Progress::Failed),
            Some(5) => ("cancelled", Progress::Cancelled),
            _ => return Ok(Progress::Running),
        };
        let mut tx = self.db.begin().await?;
        let row = sqlx::query("SELECT permit_pool,permit_slot,permit_generation,status,task_id FROM agent_operations WHERE id=$1 FOR UPDATE").bind(id).fetch_one(&mut *tx).await?;
        if row.get::<Option<String>, _>("task_id").as_deref() != Some(&task.id) {
            return Ok(Progress::Uncertain);
        }
        let old_status: String = row.get("status");
        if matches!(old_status.as_str(), "completed" | "failed" | "cancelled") {
            tx.commit().await?;
            return Ok(match old_status.as_str() {
                "completed" => Progress::Completed,
                "failed" => Progress::Failed,
                _ => Progress::Cancelled,
            });
        }
        sqlx::query("UPDATE agent_operations SET status=$2,terminal_observed_at=now(),updated_at=now() WHERE id=$1")
            .bind(id)
            .bind(status)
            .execute(&mut *tx)
            .await?;
        // Atomic terminal observation and fenced permit release.
        sqlx::query("UPDATE permits SET holder=NULL,class=NULL,deadline=NULL WHERE pool=$1 AND slot=$2 AND holder=$3 AND generation=$4")
            .bind(row.get::<Option<String>,_>("permit_pool")).bind(row.get::<Option<i16>,_>("permit_slot")).bind(id).bind(row.get::<Option<i64>,_>("permit_generation")).execute(&mut *tx).await?;
        tx.commit().await?;
        Ok(progress)
    }
}
fn validate(req: &Request) -> Result<(), Error> {
    if req.step_key.is_empty()
        || req.step_key.len() > 256
        || req.message.is_empty()
        || req.message.len() > agent_kagent::MAX_AGENT_MESSAGE_BYTES
    {
        Err(Error::Invalid)
    } else {
        Ok(())
    }
}
fn request_hash(req: &Request) -> Vec<u8> {
    let mut hash = Sha256::new();
    for field in [
        req.agent.namespace.as_bytes(),
        req.agent.name.as_bytes(),
        req.message.as_bytes(),
    ] {
        hash.update((field.len() as u64).to_be_bytes());
        hash.update(field);
    }
    hash.finalize().to_vec()
}

mod evidence;
mod quantitative;
pub mod retrieval;
pub mod service;
