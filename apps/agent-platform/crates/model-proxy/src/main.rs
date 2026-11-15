use agent_model_proxy::{Config, DatabaseAdmission, router};
use sqlx::{
    ConnectOptions,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use std::{sync::Arc, time::Duration};
#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let connect: PgConnectOptions = std::env::var("DATABASE_URL")?.parse()?;
    let db = PgPoolOptions::new()
        .max_connections(2)
        .acquire_timeout(Duration::from_secs(2))
        .connect_with(connect.disable_statement_logging())
        .await?;
    let seconds: u64 = std::env::var("UPSTREAM_TIMEOUT_SECONDS")
        .unwrap_or("3600".into())
        .parse()?;
    let admission_seconds: u64 = std::env::var("ADMISSION_WAIT_SECONDS")
        .unwrap_or("30".into())
        .parse()?;
    let app = router(
        Config {
            interactive_key: std::env::var("INTERACTIVE_KEY")?,
            background_key: std::env::var("BACKGROUND_KEY")?,
            upstream_chat_url: std::env::var("UPSTREAM_CHAT_URL")?,
            upstream_api_key: std::env::var("UPSTREAM_API_KEY")?,
            upstream_timeout: Duration::from_secs(seconds),
            admission_wait: Duration::from_secs(admission_seconds),
        },
        Arc::new(DatabaseAdmission(db)),
    )?;
    let listener = tokio::net::TcpListener::bind(
        std::env::var("LISTEN_ADDRESS").unwrap_or("127.0.0.1:8081".into()),
    )
    .await?;
    // Abrupt termination leaves held permits for explicit reconciliation. The
    // process intentionally has no expiry sweeper or release-on-drop behavior.
    axum::serve(listener, app).await?;
    Ok(())
}
