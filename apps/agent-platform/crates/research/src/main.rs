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
    let incremental_name = std::env::var("KAGENT_INCREMENTAL_RESEARCH_AGENT").ok();
    let test_upstream = std::env::var("RETRIEVAL_TEST_UPSTREAM_URL").ok();
    if test_upstream.is_some() && !test_mode {
        return Err("retrieval test upstream requires TEST_MODE=true".into());
    }
    let retrieval = if let Ok(name) = std::env::var("KAGENT_SCOPED_RESEARCH_AGENT") {
        service = service.with_scoped_research_role(ResourceReference {
            namespace: namespace.clone(),
            name: name.clone(),
        })?;
        let mut retrieval = Retrieval::new(
            db,
            RetrievalConfig {
                issuer: required("RETRIEVAL_JWT_ISSUER")?,
                audience: required("RETRIEVAL_JWT_AUDIENCE")?,
                ca_pem: std::fs::read(required("RETRIEVAL_CA_PATH")?)?,
                atespace: required("RETRIEVAL_ATESPACE")?,
                namespace: namespace.clone(),
                agent: name,
                upstream: test_upstream.clone().unwrap_or_else(|| {
                    "http://kagent-research.agent-research.svc.cluster.local:8000/mcp".into()
                }),
                allow_loopback_test_upstream: test_mode && test_upstream.is_some(),
            },
        )
        .await
        .map_err(|_| "retrieval identity initialization failed")?;
        if let Some(name) = incremental_name {
            service = service.with_incremental_research_role(ResourceReference {
                namespace: namespace.clone(),
                name: name.clone(),
            })?;
            retrieval = retrieval.with_incremental_agent(name)?;
        }
        Some(retrieval)
    } else {
        if incremental_name.is_some() {
            return Err("incremental research requires scoped retrieval configuration".into());
        }
        None
    };
    let optional_role = |key: &str| {
        std::env::var(key).ok().map(|name| ResourceReference {
            namespace: namespace.clone(),
            name,
        })
    };
    service = service.with_incremental_synthesis_roles(
        optional_role("KAGENT_INCREMENTAL_DRAFT_AGENT"),
        optional_role("KAGENT_INCREMENTAL_REVIEW_AGENT"),
        optional_role("KAGENT_INCREMENTAL_EDIT_AGENT"),
    )?;
    if let Some(role) = optional_role("KAGENT_INCREMENTAL_EXTRACT_AGENT") {
        service = service.with_incremental_extract_role(role)?;
    }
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
