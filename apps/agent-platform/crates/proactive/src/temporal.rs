//! Official Temporal Schedule API integration; database fences remain authoritative.
use crate::{DispatchPolicy, Error, admit};
use serde::{Deserialize, Serialize};
use sqlx::{PgPool, Row};
use std::{
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use temporalio_client::{
    Client,
    schedules::{
        CreateScheduleOptions, ScheduleAction, ScheduleDescriptionAction, ScheduleError,
        ScheduleOverlapPolicy, ScheduleSpec,
    },
};
use temporalio_macros::{activities, workflow, workflow_methods};
use temporalio_sdk::{
    ActivityOptions, WorkflowContext, WorkflowResult,
    activities::{ActivityContext, ActivityError},
};
use uuid::Uuid;

#[derive(Clone, Serialize, Deserialize)]
pub struct Tick {
    pub schedule_id: String,
    pub firing_key: String,
}
#[workflow]
#[derive(Default)]
pub struct ProactiveTickWorkflow;
#[workflow_methods]
impl ProactiveTickWorkflow {
    #[run]
    pub async fn run(
        ctx: &mut WorkflowContext<Self>,
        schedule_id: String,
    ) -> WorkflowResult<Option<String>> {
        let input = Tick {
            schedule_id,
            firing_key: ctx.workflow_id().to_owned(),
        };
        Ok(ctx
            .execute_activity(
                ProactiveActivities::fire,
                input,
                ActivityOptions::start_to_close_timeout(Duration::from_secs(30)),
            )
            .await?)
    }
}
pub struct ProactiveActivities {
    pub db: PgPool,
    pub policy: DispatchPolicy,
}
#[activities]
impl ProactiveActivities {
    #[activity]
    pub async fn fire(
        self: Arc<Self>,
        _ctx: ActivityContext,
        tick: Tick,
    ) -> Result<Option<String>, ActivityError> {
        let id = Uuid::parse_str(&tick.schedule_id).map_err(ActivityError::from)?;
        admit(
            &self.db,
            id,
            &format!("temporal:{}", tick.firing_key),
            None,
            false,
            self.policy,
        )
        .await
        .map(|run| run.map(|run| run.id.to_string()))
        .map_err(ActivityError::from)
    }
}
fn rpc_code(error: &ScheduleError, code: i32) -> bool {
    matches!(error,ScheduleError::Rpc(status) if status.code() as i32==code)
}

/// Replaying desired state is safe: server schedule IDs are fixed, and PostgreSQL
/// rejects every late firing after pause/delete regardless of RPC ambiguity.
pub async fn reconcile(db: &PgPool, client: &Client, queue: &str) -> Result<usize, Error> {
    let rows=sqlx::query("SELECT id,state,version,interval_seconds FROM proactive_schedules WHERE state<>'deleted' OR synced_version<>version ORDER BY updated_at LIMIT 100").fetch_all(db).await?;
    let count = rows.len();
    for row in rows {
        let id: Uuid = row.get("id");
        let state: String = row.get("state");
        let version: i64 = row.get("version");
        let interval: i32 = row.get("interval_seconds");
        let result = tokio::time::timeout(
            Duration::from_secs(10),
            sync_one(client, queue, id, &state, interval as u64),
        )
        .await;
        match result {
            Ok(Ok(next)) => {
                sqlx::query("UPDATE proactive_schedules SET synced_version=$2,sync_error=NULL,next_action_at=to_timestamp($3) WHERE id=$1 AND version=$2")
                    .bind(id).bind(version).bind(next).execute(db).await?;
            }
            _ => {
                sqlx::query("UPDATE proactive_schedules SET sync_error='Temporal schedule reconciliation failed' WHERE id=$1 AND version=$2").bind(id).bind(version).execute(db).await?;
            }
        }
    }
    Ok(count)
}
async fn sync_one(
    client: &Client,
    queue: &str,
    id: Uuid,
    state: &str,
    interval: u64,
) -> Result<Option<f64>, ScheduleError> {
    let schedule_id = format!("agent-proactive-{id}");
    let handle = client.get_schedule_handle(&schedule_id);
    if state == "deleted" {
        return match handle.delete(Default::default()).await {
            Ok(()) => Ok(None),
            Err(error) if rpc_code(&error, 5) => Ok(None),
            Err(error) => Err(error),
        };
    }
    let mut spec = ScheduleSpec::from_interval(Duration::from_secs(interval));
    spec.start_time = Some(SystemTime::now() + Duration::from_secs(interval));
    let options = CreateScheduleOptions::builder()
        .action(ScheduleAction::start_workflow(
            ProactiveTickWorkflow::run,
            id.to_string(),
            queue,
            format!("proactive-tick-{id}"),
        ))
        .spec(spec)
        .overlap_policy(ScheduleOverlapPolicy::Skip)
        .paused(state == "paused")
        .note("Owner requested public read-only research; local inbox only")
        .build();
    match client.create_schedule(&schedule_id, options).await {
        Ok(_) => (),
        Err(error) if rpc_code(&error, 6) => (),
        Err(error) => return Err(error),
    }
    let description = handle.describe(Default::default()).await?;
    // Do not take over a same-named schedule with another action or namespace.
    match description.action() {
        ScheduleDescriptionAction::StartWorkflow(action)
            if action.workflow_type() == "ProactiveTickWorkflow"
                && action.task_queue() == queue
                && action
                    .args::<String>()
                    .await
                    .map_err(ScheduleError::from)?
                    .as_deref()
                    == Some(&id.to_string()) => {}
        _ => {
            return Err(ScheduleError::MalformedDescription {
                schedule_id,
                reason: "unexpected proactive schedule action".into(),
            });
        }
    }
    if state == "paused" && !description.paused() {
        handle
            .pause(Some("Paused by owner"), Default::default())
            .await?;
    } else if state == "active" && description.paused() {
        handle
            .unpause(Some("Resumed by owner"), Default::default())
            .await?;
    }
    // A finite catchup window plus the database cadence/overlap fence avoids
    // unbounded backfill after an outage. This never starts old research directly.
    handle
        .update(
            |update| {
                update.set_catchup_window(Duration::from_secs(60));
            },
            Default::default(),
        )
        .await?;
    let description = handle.describe(Default::default()).await?;
    Ok(if state == "active" {
        description
            .future_action_times()
            .first()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|duration| duration.as_secs_f64())
    } else {
        None
    })
}
