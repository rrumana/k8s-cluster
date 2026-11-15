mod common;
use agent_proactive::{
    DispatchPolicy,
    temporal::{ProactiveActivities, ProactiveTickWorkflow, reconcile},
};
use sqlx::{PgPool, Row};
use std::time::Duration;
use temporalio_client::{WorkflowStartOptions, schedules::ScheduleOverlapPolicy};
use temporalio_sdk::{
    Runtime, Worker, WorkerOptions,
    testing::{EphemeralExe, LocalWorkflowEnvironmentOptions, WorkflowEnvironment},
};
use uuid::Uuid;

async fn wait_count(db: &PgPool, count: i64) -> Result<(), Box<dyn std::error::Error>> {
    tokio::time::timeout(Duration::from_secs(15), async {
        loop {
            let current: i64 = sqlx::query_scalar("SELECT count(*) FROM proactive_firings")
                .fetch_one(db)
                .await?;
            if current == count {
                return Ok::<_, sqlx::Error>(());
            }
            tokio::time::sleep(Duration::from_millis(30)).await;
        }
    })
    .await??;
    Ok(())
}
#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires disposable TEST_DATABASE_URL and local TEMPORAL_CLI"]
async fn official_schedule_api_drives_durable_ticks_and_delete_fences_late_delivery()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new().run_until(async {
        let (db,admin,schema)=common::database().await?;
        let id=common::schedule(&db).await?;
        let environment=WorkflowEnvironment::start_local(LocalWorkflowEnvironmentOptions::builder()
            .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
            .startup_timeout(Duration::from_secs(30)).build()).await?;
        let client=environment.client().clone();let queue=format!("proactive-test-{}",Uuid::new_v4());
        let runtime=Runtime::from_current_tokio(Default::default())?;
        let worker_options=||WorkerOptions::new(&queue).register_workflow::<ProactiveTickWorkflow>().unwrap()
            .register_activities(ProactiveActivities { db:db.clone(),policy:DispatchPolicy { enabled:true } }).build();
        let mut worker=Worker::new(&runtime,client.clone(),worker_options())?;
        let stop=worker.shutdown_handle();let task=tokio::task::spawn_local(async move {worker.run().await});
        reconcile(&db,&client,&queue).await?;
        let state=sqlx::query("SELECT version,synced_version,sync_error,next_action_at IS NOT NULL AS has_next FROM proactive_schedules WHERE id=$1").bind(id).fetch_one(&db).await?;
        assert_eq!(state.get::<Option<String>,_>("sync_error"),None);
        assert_eq!(state.get::<i64,_>("version"),state.get::<i64,_>("synced_version"));assert!(state.get::<bool,_>("has_next"));
        let handle=client.get_schedule_handle(format!("agent-proactive-{id}"));
        assert!(!handle.describe(Default::default()).await?.paused());
        handle.trigger(ScheduleOverlapPolicy::Skip,Default::default()).await?;
        if let Err(error)=wait_count(&db,1).await {
            let description=handle.describe(Default::default()).await?;
            eprintln!("schedule actions: {:?}",description.recent_actions());
            for action in description.recent_actions() {
                let workflow=client.get_workflow_handle::<ProactiveTickWorkflow>(&action.workflow_id);
                eprintln!("workflow description: {:?}",workflow.describe(Default::default()).await);
            }
            return Err(error);
        }
        let action=handle.describe(Default::default()).await?.recent_actions().into_iter().next().expect("triggered schedule action");
        let completed=client.get_workflow_handle::<ProactiveTickWorkflow>(&action.workflow_id);
        tokio::time::timeout(Duration::from_secs(10),completed.get_result(Default::default())).await??;
        stop();tokio::time::timeout(Duration::from_secs(10),task).await???;
        sqlx::query("UPDATE runs SET state=jsonb_set(state,'{status}','\"failed\"')").execute(&db).await?;
        sqlx::query("UPDATE proactive_schedules SET last_admitted_at=now()-interval '2 hours'").execute(&db).await?;
        // Temporal's schedule workflow-ID timestamp is second-granular; the
        // production interval is >=900s. Distinct forced test occurrences must
        // not reuse the first occurrence's second and therefore its firing ID.
        tokio::time::sleep(Duration::from_millis(1100)).await;
        handle.trigger(ScheduleOverlapPolicy::Skip,Default::default()).await?;
        let mut worker=Worker::new(&runtime,client.clone(),worker_options())?;
        let stop=worker.shutdown_handle();let task=tokio::task::spawn_local(async move {worker.run().await});
        wait_count(&db,2).await?;
        sqlx::query("UPDATE proactive_schedules SET state='paused',version=version+1 WHERE id=$1").bind(id).execute(&db).await?;
        reconcile(&db,&client,&queue).await?;assert!(handle.describe(Default::default()).await?.paused());
        sqlx::query("UPDATE proactive_schedules SET state='active',version=version+1 WHERE id=$1").bind(id).execute(&db).await?;
        reconcile(&db,&client,&queue).await?;assert!(!handle.describe(Default::default()).await?.paused());
        sqlx::query("UPDATE proactive_schedules SET state='deleted',version=version+1 WHERE id=$1").bind(id).execute(&db).await?;
        reconcile(&db,&client,&queue).await?;assert!(handle.describe(Default::default()).await.is_err());
        let late=client.start_workflow(ProactiveTickWorkflow::run,id.to_string(),WorkflowStartOptions::new(&queue,format!("late-tick-{id}")).build()).await?;
        let result=tokio::time::timeout(Duration::from_secs(10),late.get_result(Default::default())).await??;assert_eq!(result,None);
        assert_eq!(sqlx::query_scalar::<_,i64>("SELECT count(*) FROM proactive_firings").fetch_one(&db).await?,2);
        stop();tokio::time::timeout(Duration::from_secs(10),task).await???;
        environment.shutdown().await?;common::cleanup(db,admin,schema).await?;Ok(())
    }).await
}
