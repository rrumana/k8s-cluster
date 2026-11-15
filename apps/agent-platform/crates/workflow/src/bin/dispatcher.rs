//! Transactional outbox dispatcher and conservative workflow result projection.
use agent_core::{Command, NewRun, Run, RunKind, Status};
use agent_workflow::{Brief, ResearchWorkflow};
use sqlx::{Row, postgres::PgPoolOptions};
use std::time::Duration;
use temporalio_client::{
    Client, ClientOptions, Connection, WorkflowGetResultOptions, WorkflowIdReusePolicy,
    WorkflowSignalOptions, WorkflowStartOptions,
    envconfig::LoadClientConfigProfileOptions,
    errors::{WorkflowGetResultError, WorkflowInteractionError, WorkflowStartError},
};
use uuid::Uuid;

type Error = Box<dyn std::error::Error + Send + Sync>;

#[tokio::main]
async fn main() -> Result<(), Error> {
    let db = PgPoolOptions::new()
        .max_connections(2)
        .connect(&std::env::var("DATABASE_URL")?)
        .await?;
    let (conn_opts, client_opts) =
        ClientOptions::load_from_config(LoadClientConfigProfileOptions::default())
            .map_err(|e| std::io::Error::other(e.to_string()))?;
    let client = Client::new(Connection::connect(conn_opts).await?, client_opts)?;
    let queue = std::env::var("TEMPORAL_TASK_QUEUE").unwrap_or_else(|_| "agent-research".into());
    let projector_db = db.clone();
    let projector_client = client.clone();
    tokio::spawn(async move {
        projection_loop(projector_db, projector_client).await;
    });
    loop {
        match tokio::time::timeout(Duration::from_secs(3), dispatch_one(&db, &client, &queue)).await
        {
            Ok(Ok(true)) => (),
            Ok(Ok(false)) => tokio::time::sleep(Duration::from_secs(1)).await,
            Ok(Err(_)) | Err(_) => {
                eprintln!("outbox dispatch failed or timed out; retrying");
                tokio::time::sleep(Duration::from_secs(5)).await;
            }
        }
    }
}

async fn dispatch_one(db: &sqlx::PgPool, client: &Client, queue: &str) -> Result<bool, Error> {
    let mut tx = db.begin().await?;
    let row = sqlx::query("SELECT o.id,o.run_id,o.operation,o.payload FROM outbox o WHERE o.delivered_at IS NULL AND NOT EXISTS (SELECT 1 FROM run_events blocked WHERE blocked.run_id=o.run_id AND blocked.kind='workflow_blocked' AND blocked.payload->>'reason'='execution_closed_or_missing') AND EXISTS (SELECT 1 FROM runs r WHERE r.id=o.run_id AND r.request->>'kind'='research') AND NOT EXISTS (SELECT 1 FROM outbox p WHERE p.run_id=o.run_id AND p.id<o.id AND p.delivered_at IS NULL) ORDER BY o.id LIMIT 1 FOR UPDATE SKIP LOCKED")
        .fetch_optional(&mut *tx).await?;
    let Some(row) = row else {
        tx.commit().await?;
        return Ok(false);
    };
    let id: i64 = row.get("id");
    let run_id: Uuid = row.get("run_id");
    let operation: String = row.get("operation");
    let payload: serde_json::Value = row.get("payload");
    let row = sqlx::query("SELECT state FROM runs WHERE id=$1 FOR UPDATE")
        .bind(run_id)
        .fetch_one(&mut *tx)
        .await?;
    let mut run: Run = serde_json::from_value(row.get("state"))?;
    let workflow_id = run_id.to_string();
    match operation.as_str() {
        "start" => {
            let request: NewRun = serde_json::from_value(payload)?;
            if request.kind != RunKind::Research {
                return Err("workflow kind is not supported by research dispatcher".into());
            }
            let options = WorkflowStartOptions::new(queue, &workflow_id)
                .id_reuse_policy(WorkflowIdReusePolicy::RejectDuplicate)
                .build();
            match client
                .start_workflow(ResearchWorkflow::run, request, options)
                .await
            {
                Ok(_) | Err(WorkflowStartError::AlreadyStarted { .. }) => (),
                Err(e) => return Err(e.into()),
            }
            if run.status == Status::Queued {
                run.apply(Command::Start)?;
                let state = serde_json::to_value(&run)?;
                sqlx::query("UPDATE runs SET state=$2,updated_at=now() WHERE id=$1")
                    .bind(run_id)
                    .bind(&state)
                    .execute(&mut *tx)
                    .await?;
                sqlx::query("INSERT INTO run_events(run_id,kind,payload) VALUES($1,'started',$2)")
                    .bind(run_id)
                    .bind(serde_json::json!({"status": "running", "revision": run.revision}))
                    .execute(&mut *tx)
                    .await?;
            }
        }
        "command" => {
            let command: Command = serde_json::from_value(payload)?;
            let handle = client.get_workflow_handle::<ResearchWorkflow>(workflow_id);
            let options = WorkflowSignalOptions::builder()
                .request_id(format!("outbox-{id}"))
                .build();
            let sent = match command {
                Command::Instruct { .. } => {
                    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM outbox WHERE run_id=$1 AND id<=$2 AND operation='command' AND payload->>'type'='instruct'")
                        .bind(run_id).bind(id).fetch_one(&mut *tx).await?;
                    let revision = usize::try_from(count)? + 1;
                    let instructions = run
                        .instructions
                        .get(..revision)
                        .ok_or("outbox instruction history does not match run state")?
                        .to_vec();
                    handle
                        .signal(
                            ResearchWorkflow::revise_brief,
                            Brief {
                                revision: revision as u64,
                                instructions,
                            },
                            options,
                        )
                        .await
                }
                Command::Pause => handle.signal(ResearchWorkflow::pause, (), options).await,
                Command::Resume => handle.signal(ResearchWorkflow::resume, (), options).await,
                Command::Cancel => handle.signal(ResearchWorkflow::cancel, (), options).await,
                _ => return Err("unsupported outbox command".into()),
            };
            match sent {
                Ok(()) => (),
                Err(WorkflowInteractionError::NotFound(_)) => {
                    if !run.status.terminal()
                        && run.status != Status::Cancelling
                        && run.status != Status::Uncertain
                    {
                        run.apply(Command::MarkUncertain)?;
                        let state = serde_json::to_value(&run)?;
                        sqlx::query("UPDATE runs SET state=$2,updated_at=now() WHERE id=$1")
                            .bind(run_id)
                            .bind(state)
                            .execute(&mut *tx)
                            .await?;
                    }
                    sqlx::query("INSERT INTO run_events(run_id,kind,payload) SELECT $1,'workflow_blocked',jsonb_build_object('reason','execution_closed_or_missing','revision',$2::bigint) WHERE NOT EXISTS(SELECT 1 FROM run_events WHERE run_id=$1 AND kind='workflow_blocked' AND payload->>'reason'='execution_closed_or_missing')")
                        .bind(run_id).bind(run.revision as i64).execute(&mut *tx).await?;
                    // Keep the unsent command pending; it cannot be acknowledged as delivered.
                    tx.commit().await?;
                    return Ok(false);
                }
                Err(error) => return Err(error.into()),
            }
        }
        _ => return Err("unsupported outbox operation".into()),
    }
    sqlx::query("UPDATE outbox SET delivered_at=now() WHERE id=$1")
        .bind(id)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(true)
}

async fn projection_loop(db: sqlx::PgPool, client: Client) {
    let mut cursor: Option<Uuid> = None;
    loop {
        let row = sqlx::query("SELECT r.id FROM runs r WHERE r.request->>'kind'='research' AND r.state->>'status' NOT IN ('queued','cancelled','failed') AND (r.state->>'status' <> 'completed' OR NOT EXISTS(SELECT 1 FROM run_events e WHERE e.run_id=r.id AND e.kind='publication_verified')) AND EXISTS(SELECT 1 FROM outbox o WHERE o.run_id=r.id AND o.operation='start' AND o.delivered_at IS NOT NULL) AND ($1::uuid IS NULL OR r.id > $1) ORDER BY r.id LIMIT 1")
            .bind(cursor).fetch_optional(&db).await;
        match row {
            Ok(Some(row)) => {
                let id: Uuid = row.get("id");
                cursor = Some(id);
                let handle = client.get_workflow_handle::<ResearchWorkflow>(id.to_string());
                match tokio::time::timeout(
                    Duration::from_millis(250),
                    handle.get_result(WorkflowGetResultOptions::default()),
                )
                .await
                {
                    Ok(Ok(result)) => {
                        if let Err(_error) = project_result(&db, id, result).await {
                            eprintln!("workflow result projection failed");
                        }
                    }
                    Ok(Err(
                        WorkflowGetResultError::Failed(_)
                        | WorkflowGetResultError::Terminated { .. }
                        | WorkflowGetResultError::TimedOut
                        | WorkflowGetResultError::Cancelled { .. },
                    )) => {
                        if let Err(_error) = project_failure(&db, id).await {
                            eprintln!("workflow failure projection failed");
                        }
                    }
                    _ => (),
                }
            }
            Ok(None) => {
                cursor = None;
                tokio::time::sleep(Duration::from_secs(1)).await;
            }
            Err(_) => {
                cursor = None;
                eprintln!("workflow projection query failed");
                tokio::time::sleep(Duration::from_secs(5)).await;
            }
        }
    }
}
async fn project_failure(db: &sqlx::PgPool, id: Uuid) -> Result<(), Error> {
    let mut tx = db.begin().await?;
    let row = sqlx::query("SELECT state FROM runs WHERE id=$1 FOR UPDATE")
        .bind(id)
        .fetch_one(&mut *tx)
        .await?;
    let mut run: Run = serde_json::from_value(row.get("state"))?;
    let pending: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM outbox WHERE run_id=$1 AND delivered_at IS NULL)",
    )
    .bind(id)
    .fetch_one(&mut *tx)
    .await?;
    // An unexpected failure does not prove remote work stopped. Never overwrite
    // cancellation or a pending owner command with a guessed terminal state.
    if !pending
        && !run.status.terminal()
        && !matches!(run.status, Status::Cancelling | Status::Uncertain)
    {
        run.apply(Command::MarkUncertain)?;
        persist_projection(
            &mut tx,
            id,
            &run,
            "workflow_blocked",
            "workflow_failed_unconfirmed",
        )
        .await?;
    }
    tx.commit().await?;
    Ok(())
}
async fn project_result(
    db: &sqlx::PgPool,
    id: Uuid,
    result: agent_workflow::ResearchResult,
) -> Result<(), Error> {
    let mut tx = db.begin().await?;
    let row = sqlx::query("SELECT state FROM runs WHERE id=$1 FOR UPDATE")
        .bind(id)
        .fetch_one(&mut *tx)
        .await?;
    let mut run: Run = serde_json::from_value(row.get("state"))?;
    let pending: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM outbox WHERE run_id=$1 AND delivered_at IS NULL)",
    )
    .bind(id)
    .fetch_one(&mut *tx)
    .await?;
    if run.status == Status::Completed && result.status == "completed" {
        let artifact = result
            .artifact_id
            .as_deref()
            .and_then(|s| Uuid::parse_str(s).ok());
        let digest = result.approved_digest.as_deref();
        let exists: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM research_artifacts WHERE id=$1 AND run_id=$2 AND revision=$3 AND kind='report' AND digest=$4)")
            .bind(artifact).bind(id).bind(result.brief.revision as i64).bind(digest).fetch_one(&mut *tx).await?;
        if !exists
            || run.revision != result.brief.revision
            || run.instructions != result.brief.instructions
            || run.artifact_id != result.artifact_id
            || run.approved_digest != result.approved_digest
        {
            return Err("publication result and immutable receipt differ".into());
        }
        let mut payload =
            serde_json::json!({"revision":run.revision,"artifact_id":run.artifact_id});
        if let Some(reason) = result.stop_reason {
            payload["stop_reason"] = serde_json::to_value(reason)?;
        }
        sqlx::query("INSERT INTO run_events(run_id,kind,payload) SELECT $1,'publication_verified',$2 WHERE NOT EXISTS(SELECT 1 FROM run_events WHERE run_id=$1 AND kind='publication_verified')")
            .bind(id).bind(payload).execute(&mut *tx).await?;
        tx.commit().await?;
        return Ok(());
    }
    if pending || run.status.terminal() {
        tx.commit().await?;
        return Ok(());
    }
    if run.revision != result.brief.revision || run.instructions != result.brief.instructions {
        if !matches!(run.status, Status::Cancelling | Status::Uncertain) {
            run.apply(Command::MarkUncertain)?;
            persist_projection(
                &mut tx,
                id,
                &run,
                "workflow_blocked",
                "newer_revision_requires_new_run",
            )
            .await?;
        }
        tx.commit().await?;
        return Ok(());
    }
    match result.status.as_str() {
        "cancelled"
        | "invalid_agent_output"
        | "invalid_activity_response"
        | "evidence_context_limit"
        | "edit_conflict"
        | "insufficient_evidence"
        | "clarification_required"
        | "clarification_timeout"
        | "timed_out"
        | "review_limit"
        | "review_unresolved"
        | "planning_budget_exhausted"
            if run.status == Status::Cancelling =>
        {
            run.apply(Command::ConfirmCancelled)?;
            persist_projection(&mut tx, id, &run, "cancelled", "remote_tasks_terminated").await?;
        }
        "timed_out"
        | "review_limit"
        | "review_unresolved"
        | "planning_budget_exhausted"
        | "invalid_agent_output"
        | "invalid_activity_response"
        | "evidence_context_limit"
        | "edit_conflict"
        | "insufficient_evidence"
        | "clarification_required"
        | "clarification_timeout"
            if run.status != Status::Cancelling =>
        {
            run.apply(Command::Fail)?;
            if result.status == "clarification_required" {
                // The scheduler takes the schedule lock before admitting a new
                // firing. Pause in this same transaction as the terminal run
                // projection, and never override a deleted or newer schedule.
                sqlx::query("UPDATE proactive_schedules s SET state='paused',version=version+1,sync_error='clarification_required',next_action_at=NULL,updated_at=now() FROM proactive_firings f WHERE f.run_id=$1 AND f.schedule_id=s.id AND s.last_run_id=$1 AND s.state='active'")
                    .bind(id).execute(&mut *tx).await?;
            }
            persist_projection(
                &mut tx,
                id,
                &run,
                "failed",
                if result.status == "timed_out" {
                    "budget_exhausted"
                } else if result.status == "invalid_agent_output" {
                    "invalid_agent_output"
                } else if result.status == "invalid_activity_response" {
                    "invalid_activity_response"
                } else if result.status == "evidence_context_limit" {
                    "evidence_context_limit"
                } else if result.status == "edit_conflict" {
                    "edit_conflict"
                } else if result.status == "insufficient_evidence" {
                    "insufficient_evidence"
                } else if result.status == "clarification_required" {
                    "clarification_required"
                } else if result.status == "clarification_timeout" {
                    "clarification_timeout"
                } else if result.status == "review_unresolved" {
                    "review_unresolved"
                } else if result.status == "planning_budget_exhausted" {
                    "planning_budget_exhausted"
                } else {
                    "review_limit"
                },
            )
            .await?;
        }
        "completed" => {
            // Publication is committed by the research service, in the same DB
            // transaction as its immutable receipt. A nonterminal row here means
            // the receipt/state invariant did not hold; do not invent success.
            if !matches!(run.status, Status::Cancelling | Status::Uncertain) {
                run.apply(Command::MarkUncertain)?;
                persist_projection(
                    &mut tx,
                    id,
                    &run,
                    "workflow_blocked",
                    "missing_publication_commit",
                )
                .await?;
            }
        }
        _ => (),
    }
    tx.commit().await?;
    Ok(())
}
async fn persist_projection(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    id: Uuid,
    run: &Run,
    kind: &str,
    reason: &str,
) -> Result<(), Error> {
    sqlx::query("UPDATE runs SET state=$2,updated_at=now() WHERE id=$1")
        .bind(id)
        .bind(serde_json::to_value(run)?)
        .execute(&mut **tx)
        .await?;
    sqlx::query("INSERT INTO run_events(run_id,kind,payload) VALUES($1,$2,$3)")
        .bind(id)
        .bind(kind)
        .bind(serde_json::json!({"status":run.status,"revision":run.revision,"reason":reason}))
        .execute(&mut **tx)
        .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use agent_core::{Profile, RunKind};

    #[tokio::test]
    #[ignore = "requires disposable TEST_DATABASE_URL"]
    async fn confirmed_invalid_output_projects_failed_and_owner_cancel_wins() -> Result<(), Error> {
        let db = PgPoolOptions::new()
            .max_connections(1)
            .connect(&std::env::var("TEST_DATABASE_URL")?)
            .await?;
        for sql in [
            "CREATE TEMP TABLE runs (id uuid PRIMARY KEY, state jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now())",
            "CREATE TEMP TABLE outbox (run_id uuid, delivered_at timestamptz)",
            "CREATE TEMP TABLE run_events (run_id uuid, kind text, payload jsonb)",
            "CREATE TEMP TABLE proactive_schedules (id uuid PRIMARY KEY, state text, version bigint, sync_error text, next_action_at timestamptz, updated_at timestamptz, last_run_id uuid)",
            "CREATE TEMP TABLE proactive_firings (schedule_id uuid, run_id uuid)",
        ] {
            sqlx::query(sql).execute(&db).await?;
        }
        for (status, cancelling) in [
            ("invalid_agent_output", false),
            ("invalid_agent_output", true),
            ("invalid_activity_response", false),
            ("invalid_activity_response", true),
            ("clarification_required", false),
            ("clarification_required", true),
        ] {
            let id = Uuid::new_v4();
            let mut run = Run::new(NewRun {
                noninteractive: false,
                incremental: false,
                kind: RunKind::Research,
                brief: "projection fixture".into(),
                profile: Profile::default(),
            })?;
            run.apply(Command::Start)?;
            if cancelling {
                run.apply(Command::Cancel)?;
            }
            sqlx::query("INSERT INTO runs(id,state) VALUES ($1,$2)")
                .bind(id)
                .bind(serde_json::to_value(&run)?)
                .execute(&db)
                .await?;
            let schedule_id = Uuid::new_v4();
            sqlx::query("INSERT INTO proactive_schedules(id,state,version,last_run_id) VALUES($1,'active',1,$2)").bind(schedule_id).bind(id).execute(&db).await?;
            sqlx::query("INSERT INTO proactive_firings(schedule_id,run_id) VALUES($1,$2)")
                .bind(schedule_id)
                .bind(id)
                .execute(&db)
                .await?;
            let outcome = agent_workflow::ResearchResult {
                status: status.into(),
                brief: Brief {
                    revision: run.revision,
                    instructions: run.instructions.clone(),
                },
                cycles: 0,
                findings: vec![],
                artifact_id: None,
                approved_digest: None,
                partial: false,
                gaps: vec![],
                stop_reason: None,
            };
            project_result(&db, id, outcome).await?;
            let row = sqlx::query("SELECT state FROM runs WHERE id=$1")
                .bind(id)
                .fetch_one(&db)
                .await?;
            let projected: Run = serde_json::from_value(row.get("state"))?;
            assert_eq!(
                projected.status,
                if cancelling {
                    Status::Cancelled
                } else {
                    Status::Failed
                }
            );
            let event: String = sqlx::query_scalar("SELECT kind FROM run_events WHERE run_id=$1")
                .bind(id)
                .fetch_one(&db)
                .await?;
            assert_eq!(event, if cancelling { "cancelled" } else { "failed" });
            let schedule_state: String =
                sqlx::query_scalar("SELECT state FROM proactive_schedules WHERE id=$1")
                    .bind(schedule_id)
                    .fetch_one(&db)
                    .await?;
            assert_eq!(
                schedule_state,
                if status == "clarification_required" && !cancelling {
                    "paused"
                } else {
                    "active"
                }
            );
        }
        Ok(())
    }
}
