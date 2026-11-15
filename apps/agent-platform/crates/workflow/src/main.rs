use agent_workflow::{ResearchActivities, ResearchWorkflow};
use temporalio_client::{
    Client, ClientOptions, Connection, envconfig::LoadClientConfigProfileOptions,
};
use temporalio_sdk::{Runtime, Worker, WorkerOptions};

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let endpoint = std::env::var("RESEARCH_ACTIVITY_URL")?;
    let url = reqwest::Url::parse(&endpoint)?;
    if !matches!(url.scheme(), "http" | "https") {
        return Err("RESEARCH_ACTIVITY_URL must use HTTP or HTTPS".into());
    }
    let token = std::env::var("RESEARCH_ACTIVITY_TOKEN")?;
    if token.len() < 32 {
        return Err("RESEARCH_ACTIVITY_TOKEN must be at least 32 bytes".into());
    }
    let runtime = Runtime::from_current_tokio(Default::default())?;
    let (conn_opts, client_opts) =
        ClientOptions::load_from_config(LoadClientConfigProfileOptions::default())?;
    let connection = Connection::connect(conn_opts).await?;
    let client = Client::new(connection, client_opts)?;
    let queue = std::env::var("TEMPORAL_TASK_QUEUE").unwrap_or_else(|_| "agent-research".into());
    let options = WorkerOptions::new(&queue)
        .register_workflow::<ResearchWorkflow>()?
        .register_activities(ResearchActivities)
        .build();
    let mut worker = Worker::new(&runtime, client, options)?;
    worker.run().await?;
    Ok(())
}
