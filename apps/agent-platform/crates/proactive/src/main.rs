use agent_proactive::{
    DispatchPolicy, project_inbox,
    temporal::{ProactiveActivities, ProactiveTickWorkflow, reconcile},
};
use sqlx::{
    ConnectOptions,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use std::time::Duration;
use temporalio_client::{
    Client, ClientOptions, Connection, envconfig::LoadClientConfigProfileOptions,
};
use temporalio_sdk::{Runtime, Worker, WorkerOptions};
#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = DispatchPolicy::from_env();
    if !policy.enabled {
        return Err("proactive public research requires explicit policy qualification or synthetic test mode".into());
    }
    let options: PgConnectOptions = std::env::var("DATABASE_URL")?.parse()?;
    let db = PgPoolOptions::new()
        .max_connections(2)
        .acquire_timeout(Duration::from_secs(5))
        .connect_with(options.disable_statement_logging())
        .await?;
    let runtime = Runtime::from_current_tokio(Default::default())?;
    let (connection_options, client_options) =
        ClientOptions::load_from_config(LoadClientConfigProfileOptions::default())?;
    let client = Client::new(
        Connection::connect(connection_options).await?,
        client_options,
    )?;
    let queue = std::env::var("PROACTIVE_TASK_QUEUE").unwrap_or("agent-proactive".into());
    let sync_db = db.clone();
    let sync_client = client.clone();
    let sync_queue = queue.clone();
    tokio::spawn(async move {
        loop {
            let _ = reconcile(&sync_db, &sync_client, &sync_queue).await;
            tokio::time::sleep(Duration::from_secs(5)).await;
        }
    });
    let inbox_db = db.clone();
    tokio::spawn(async move {
        loop {
            let _ = project_inbox(&inbox_db).await;
            tokio::time::sleep(Duration::from_secs(2)).await;
        }
    });
    let options = WorkerOptions::new(&queue)
        .register_workflow::<ProactiveTickWorkflow>()?
        .register_activities(ProactiveActivities { db, policy })
        .build();
    let mut worker = Worker::new(&runtime, client, options)?;
    worker.run().await?;
    Ok(())
}
