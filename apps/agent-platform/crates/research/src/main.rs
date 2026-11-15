use agent_kagent::{Client, Config, session::ResourceReference};
use agent_research::{
    Executor,
    retrieval::{Retrieval, RetrievalConfig},
    service::{Roles, Service},
};
use sqlx::{
    ConnectOptions,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use std::time::Duration;
fn required(name: &str) -> Result<String, Box<dyn std::error::Error>> {
    let value = std::env::var(name)?;
    if value.trim().is_empty() {
        return Err(format!("{name} must be configured").into());
    }
    Ok(value)
}
#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let options: PgConnectOptions = required("DATABASE_URL")?.parse()?;
    let db = PgPoolOptions::new()
        .max_connections(2)
        .acquire_timeout(Duration::from_secs(5))
        .connect_with(options.disable_statement_logging())
        .await?;
    let client = Client::new(Config {
        endpoint: required("KAGENT_URL")?,
        token_path: required("KAGENT_TOKEN_PATH")?.into(),
        ca_cert_path: std::env::var("KAGENT_CA_PATH").ok().map(Into::into),
        request_timeout: Duration::from_secs(60),
    })?;
    let namespace = required("KAGENT_AGENT_NAMESPACE")?;
    let role = |key: &str| -> Result<ResourceReference, Box<dyn std::error::Error>> {
        Ok(ResourceReference {
            namespace: namespace.clone(),
            name: required(key)?,
        })
    };
    let roles = Roles {
        plan: role("KAGENT_PLAN_AGENT")?,
        research: role("KAGENT_RESEARCH_AGENT")?,
        draft: role("KAGENT_DRAFT_AGENT")?,
        review: role("KAGENT_REVIEW_AGENT")?,
    };
    let test_mode = match std::env::var("TEST_MODE").as_deref() {
        Ok("true") => true,
        Ok("false") | Err(_) => false,
        _ => return Err("TEST_MODE must be true or false".into()),
    };
    let allow_unverified = match std::env::var("RESEARCH_ALLOW_UNVERIFIED_REPORTS").as_deref() {
        Ok("true") => true,
        Ok("false") | Err(_) => false,
        _ => return Err("RESEARCH_ALLOW_UNVERIFIED_REPORTS must be true or false".into()),
    };
    let mut service = Service::new(
        db.clone(),
        Executor::new(db.clone(), client),
        roles,
        &required("RESEARCH_ACTIVITY_TOKEN")?,
        test_mode,
    )?
    .allow_unverified_reports(allow_unverified)?;
    if let Ok(name) = std::env::var("RESEARCH_REPAIR_AGENT") {
        service = service.with_repair_role(ResourceReference {
            namespace: namespace.clone(),
            name,
        })?;
    }
    if let Ok(name) = std::env::var("KAGENT_EDIT_AGENT") {
        service = service.with_editor_role(ResourceReference {
            namespace: namespace.clone(),
            name,
        })?;
    }
    if let Ok(name) = std::env::var("KAGENT_PLAN_REVIEW_AGENT") {
        service = service.with_plan_review_role(ResourceReference {
            namespace: namespace.clone(),
            name,
        })?;
    }
    let retrieval = if let Ok(name) = std::env::var("KAGENT_SCOPED_RESEARCH_AGENT") {
        service = service.with_scoped_research_role(ResourceReference {
            namespace: namespace.clone(),
            name: name.clone(),
        })?;
        Some(
            Retrieval::new(
                db,
                RetrievalConfig {
                    issuer: required("RETRIEVAL_JWT_ISSUER")?,
                    audience: required("RETRIEVAL_JWT_AUDIENCE")?,
                    ca_pem: std::fs::read(required("RETRIEVAL_CA_PATH")?)?,
                    atespace: required("RETRIEVAL_ATESPACE")?,
                    namespace: namespace.clone(),
                    agent: name,
                    upstream: "http://kagent-research.agent-research.svc.cluster.local:8000/mcp"
                        .into(),
                },
            )
            .await
            .map_err(|_| "retrieval identity initialization failed")?,
        )
    } else {
        None
    };
    let reconciler = service.clone();
    tokio::spawn(async move {
        loop {
            let _ = reconciler.reconcile().await;
            tokio::time::sleep(Duration::from_secs(5)).await;
        }
    });
    let listener = tokio::net::TcpListener::bind(
        std::env::var("LISTEN_ADDRESS").unwrap_or("127.0.0.1:8082".into()),
    )
    .await?;
    let mut app = service.router();
    if let Some(retrieval) = retrieval {
        app = app.merge(retrieval.router());
    }
    axum::serve(listener, app).await?;
    Ok(())
}
