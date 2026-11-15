mod artifacts;
mod clarification;
mod evidence;
mod memory;
mod proactive;
mod progress;
use agent_core::{Command, NewRun, Run};
use axum::{
    Json, Router,
    extract::{DefaultBodyLimit, Path, State},
    http::{HeaderMap, StatusCode},
    middleware::{self, Next},
    response::{
        IntoResponse, Response,
        sse::{Event, KeepAlive, Sse},
    },
    routing::{get, post},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::{PgPool, Row, postgres::PgPoolOptions};
use std::{convert::Infallible, sync::Arc, time::Duration};
use subtle::ConstantTimeEq;
use uuid::Uuid;

#[derive(Clone)]
struct App {
    db: PgPool,
    owner: Arc<str>,
    token: Arc<str>,
    proactive: agent_proactive::DispatchPolicy,
    research_mode: Arc<str>,
    discord_enabled: bool,
}
struct ApiError(StatusCode, &'static str);
impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"error": self.1}))).into_response()
    }
}
impl From<sqlx::Error> for ApiError {
    fn from(_: sqlx::Error) -> Self {
        Self(StatusCode::SERVICE_UNAVAILABLE, "storage unavailable")
    }
}
type Result<T> = std::result::Result<T, ApiError>;
fn invalid() -> ApiError {
    ApiError(StatusCode::BAD_REQUEST, "invalid request")
}
fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "idempotency conflict or invalid transition",
    )
}
fn key(headers: &HeaderMap) -> Result<&str> {
    let key = headers
        .get("idempotency-key")
        .and_then(|h| h.to_str().ok())
        .ok_or_else(invalid)?;
    if key.is_empty()
        || key.len() > 128
        || key.chars().any(char::is_control)
        || headers.get_all("idempotency-key").iter().count() != 1
    {
        return Err(invalid());
    }
    Ok(key)
}
async fn authorize(
    State(app): State<App>,
    request: axum::extract::Request,
    next: Next,
) -> Response {
    let headers = request.headers();
    let token = headers
        .get("authorization")
        .and_then(|h| h.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
        .unwrap_or("");
    let owner = headers
        .get("x-agent-owner")
        .and_then(|h| h.to_str().ok())
        .unwrap_or("");
    if headers.get_all("authorization").iter().count() != 1
        || !bool::from(token.as_bytes().ct_eq(app.token.as_bytes()))
        || owner != app.owner.as_ref()
    {
        return ApiError(StatusCode::UNAUTHORIZED, "unauthorized").into_response();
    }
    next.run(request).await
}
#[derive(Serialize)]
struct Record {
    id: Uuid,
    state: Value,
    title: Option<String>,
    awaiting_input: bool,
}
async fn create(
    State(app): State<App>,
    headers: HeaderMap,
    Json(request): Json<NewRun>,
) -> Result<impl IntoResponse> {
    let key = key(&headers)?;
    if request.kind != agent_core::RunKind::Research {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "monitor workflows are not enabled",
        ));
    }
    let run = Run::new(request.clone()).map_err(|_| invalid())?;
    let request = serde_json::to_value(request).map_err(|_| invalid())?;
    let state = serde_json::to_value(run).map_err(|_| invalid())?;
    let mut tx = app.db.begin().await?;
    let id = Uuid::new_v4();
    let inserted = sqlx::query("INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,$2,$3,$4,$5) ON CONFLICT(owner,idempotency_key) DO NOTHING")
        .bind(id).bind(app.owner.as_ref()).bind(key).bind(&request).bind(&state).execute(&mut *tx).await?.rows_affected() == 1;
    let row = sqlx::query(
        "SELECT id,request,state,title FROM runs WHERE owner=$1 AND idempotency_key=$2",
    )
    .bind(app.owner.as_ref())
    .bind(key)
    .fetch_one(&mut *tx)
    .await?;
    if row.get::<Value, _>("request") != request {
        return Err(conflict());
    }
    let id = row.get("id");
    let state: Value = row.get("state");
    let title: Option<String> = row.get("title");
    if inserted {
        sqlx::query("INSERT INTO outbox(run_id,operation,payload) VALUES($1,'start',$2)")
            .bind(id)
            .bind(&request)
            .execute(&mut *tx)
            .await?;
        sqlx::query("INSERT INTO run_events(run_id,kind,payload) VALUES($1,'created',$2)")
            .bind(id)
            .bind(json!({"status":"queued","revision":1}))
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;
    Ok((
        if inserted {
            StatusCode::CREATED
        } else {
            StatusCode::OK
        },
        Json(Record {
            id,
            state,
            title,
            awaiting_input: false,
        }),
    ))
}
async fn list(State(app): State<App>) -> Result<Json<Vec<Record>>> {
    let rows = sqlx::query(
        "SELECT id,state,title,EXISTS(SELECT 1 FROM research_clarifications c WHERE c.run_id=runs.id AND c.revision=(runs.state->>'revision')::bigint AND c.answered_at IS NULL) AS awaiting_input FROM runs WHERE owner=$1 ORDER BY created_at DESC LIMIT 100",
    )
    .bind(app.owner.as_ref())
    .fetch_all(&app.db)
    .await?;
    Ok(Json(
        rows.into_iter()
            .map(|r| Record {
                id: r.get("id"),
                state: r.get("state"),
                title: r.get("title"),
                awaiting_input: r.get("awaiting_input"),
            })
            .collect(),
    ))
}
async fn read(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Record>> {
    let row = sqlx::query("SELECT state,title,EXISTS(SELECT 1 FROM research_clarifications c WHERE c.run_id=runs.id AND c.revision=(runs.state->>'revision')::bigint AND c.answered_at IS NULL) AS awaiting_input FROM runs WHERE id=$1 AND owner=$2")
        .bind(id)
        .bind(app.owner.as_ref())
        .fetch_optional(&app.db)
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "run not found"))?;
    Ok(Json(Record {
        id,
        state: row.get("state"),
        title: row.get("title"),
        awaiting_input: row.get("awaiting_input"),
    }))
}
#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
enum OwnerCommand {
    Instruct { text: String },
    Pause,
    Resume,
    Cancel,
}
impl From<OwnerCommand> for Command {
    fn from(c: OwnerCommand) -> Self {
        match c {
            OwnerCommand::Instruct { text } => Self::Instruct { text },
            OwnerCommand::Pause => Self::Pause,
            OwnerCommand::Resume => Self::Resume,
            OwnerCommand::Cancel => Self::Cancel,
        }
    }
}
async fn command(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(command): Json<OwnerCommand>,
) -> Result<Json<Record>> {
    let key = key(&headers)?;
    let command: Command = command.into();
    let payload = serde_json::to_value(&command).map_err(|_| invalid())?;
    let mut tx = app.db.begin().await?;
    let row = sqlx::query("SELECT state,title FROM runs WHERE id=$1 AND owner=$2 FOR UPDATE")
        .bind(id)
        .bind(app.owner.as_ref())
        .fetch_optional(&mut *tx)
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "run not found"))?;
    if let Some(previous) =
        sqlx::query("SELECT payload,result FROM commands WHERE run_id=$1 AND idempotency_key=$2")
            .bind(id)
            .bind(key)
            .fetch_optional(&mut *tx)
            .await?
    {
        if previous.get::<Value, _>("payload") != payload {
            return Err(conflict());
        }
        return Ok(Json(Record {
            id,
            state: previous.get("result"),
            title: row.get("title"),
            awaiting_input: false,
        }));
    }
    let mut run: Run = serde_json::from_value(row.get("state"))
        .map_err(|_| ApiError(StatusCode::INTERNAL_SERVER_ERROR, "invalid stored state"))?;
    run.apply(command).map_err(|_| conflict())?;
    let state = serde_json::to_value(&run).map_err(|_| invalid())?;
    sqlx::query("UPDATE runs SET state=$2,updated_at=now() WHERE id=$1")
        .bind(id)
        .bind(&state)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO commands(run_id,idempotency_key,payload,result) VALUES($1,$2,$3,$4)")
        .bind(id)
        .bind(key)
        .bind(&payload)
        .bind(&state)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO outbox(run_id,operation,payload) VALUES($1,'command',$2)")
        .bind(id)
        .bind(&payload)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO run_events(run_id,kind,payload) VALUES($1,'command',$2)")
        .bind(id)
        .bind(json!({"status":run.status,"revision":run.revision}))
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(Record {
        id,
        state,
        title: row.get("title"),
        awaiting_input: false,
    }))
}
async fn events(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<impl IntoResponse> {
    let _ = read(State(app.clone()), Path(id)).await?;
    let mut cursor = match headers.get("last-event-id") {
        Some(h) => h
            .to_str()
            .map_err(|_| invalid())?
            .parse::<i64>()
            .map_err(|_| invalid())?,
        None => 0,
    };
    if cursor < 0 {
        return Err(invalid());
    }
    let stream = async_stream::stream! {
        loop {
            let rows=sqlx::query("SELECT sequence,kind,payload FROM run_events WHERE run_id=$1 AND sequence>$2 ORDER BY sequence LIMIT 100").bind(id).bind(cursor).fetch_all(&app.db).await;
            let rows=match rows {Ok(rows)=>rows,Err(_)=>break};
            for row in rows {
                cursor=row.get("sequence");
                yield Ok::<_,Infallible>(Event::default().id(cursor.to_string()).event(row.get::<String,_>("kind")).data(row.get::<Value,_>("payload").to_string()));
            }
            tokio::time::sleep(Duration::from_secs(1)).await;
        }
    };
    Ok(Sse::new(stream).keep_alive(KeepAlive::default()))
}
fn configured_discord_enabled(value: Option<&str>) -> bool {
    value == Some("true")
}
async fn capabilities(State(app): State<App>) -> Json<Value> {
    Json(
        json!({"research_mode":app.research_mode.as_ref(),"schedules_enabled":app.proactive.enabled,"discord_enabled":app.discord_enabled}),
    )
}
async fn ready(State(app): State<App>) -> Result<StatusCode> {
    sqlx::query("SELECT id FROM research_artifacts LIMIT 0")
        .execute(&app.db)
        .await?;
    sqlx::query("SELECT coverage FROM research_reviews LIMIT 0")
        .execute(&app.db)
        .await?;
    sqlx::query("SELECT total_tokens FROM research_turn_usage LIMIT 0")
        .execute(&app.db)
        .await?;
    sqlx::query("SELECT id FROM research_snapshots LIMIT 0")
        .execute(&app.db)
        .await?;
    sqlx::query("SELECT created_at,started_at FROM agent_operations LIMIT 0")
        .execute(&app.db)
        .await?;
    sqlx::query("SELECT id FROM research_clarifications LIMIT 0")
        .execute(&app.db)
        .await?;
    sqlx::query("SELECT id FROM outbox LIMIT 0")
        .execute(&app.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn shutdown() {
    #[cfg(unix)]
    {
        let mut terminate =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
                .expect("install SIGTERM handler");
        tokio::select! { _ = tokio::signal::ctrl_c() => {}, _ = terminate.recv() => {} }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}
#[tokio::main]
async fn main() -> std::result::Result<(), Box<dyn std::error::Error>> {
    let db = PgPoolOptions::new()
        .max_connections(4)
        .acquire_timeout(Duration::from_secs(5))
        .connect(&std::env::var("DATABASE_URL")?)
        .await?;
    if std::env::args().any(|a| a == "migrate") {
        sqlx::migrate!("../../migrations").run(&db).await?;
        return Ok(());
    }
    let token: Arc<str> = std::env::var("BRIDGE_TOKEN")?.into();
    let owner: Arc<str> = std::env::var("OWNER_SUBJECT")?.into();
    if token.len() < 32 || owner.is_empty() {
        return Err(
            "BRIDGE_TOKEN must be at least 32 bytes and OWNER_SUBJECT must not be empty".into(),
        );
    }
    let app = App {
        db,
        owner,
        token,
        proactive: agent_proactive::DispatchPolicy::from_env(),
        discord_enabled: configured_discord_enabled(
            std::env::var("DISCORD_ENABLED").ok().as_deref(),
        ),
        research_mode: match std::env::var("RESEARCH_MODE").as_deref() {
            Ok("synthetic") => "synthetic".into(),
            Ok("unverified") => "unverified".into(),
            _ => "unknown".into(),
        },
    };
    let routes = Router::new()
        .route("/capabilities", get(capabilities))
        .route("/schedules", get(proactive::list).post(proactive::create))
        .route("/schedules/{id}", axum::routing::delete(proactive::delete))
        .route("/schedules/{id}/pause", post(proactive::pause))
        .route("/schedules/{id}/resume", post(proactive::resume))
        .route("/schedules/{id}/run", post(proactive::run))
        .route("/inbox", get(proactive::inbox))
        .route("/inbox/{id}/read", post(proactive::mark_read))
        .route("/inbox/{id}/dismiss", post(proactive::dismiss))
        .route("/runs/{id}/artifacts", get(artifacts::list))
        .route("/artifacts/{id}", get(artifacts::get))
        .route("/memories", post(memory::create).get(memory::list))
        .route("/memories/search", get(memory::search))
        .route("/memories/{id}", axum::routing::delete(memory::delete))
        .route("/memories/{id}/confirm", post(memory::confirm))
        .route("/runs", post(create).get(list))
        .route("/runs/{id}", get(read))
        .route("/runs/{id}/progress", get(progress::read))
        .route("/runs/{id}/evidence", get(evidence::read))
        .route("/runs/{id}/clarification", get(clarification::pending))
        .route("/runs/{id}/clarifications", get(clarification::history))
        .route(
            "/runs/{id}/clarification/{clarification_id}",
            post(clarification::answer),
        )
        .route("/runs/{id}/title", post(progress::title))
        .route("/runs/{id}/commands", post(command))
        .route("/runs/{id}/events", get(events))
        .route_layer(middleware::from_fn_with_state(app.clone(), authorize));
    let router = Router::new()
        .nest("/api/agent-platform/v1", routes)
        .route("/healthz", get(|| async { "ok" }))
        .route("/readyz", get(ready))
        .layer(DefaultBodyLimit::max(131072))
        .with_state(app);
    let listener = tokio::net::TcpListener::bind(
        std::env::var("LISTEN_ADDRESS").unwrap_or("127.0.0.1:8080".into()),
    )
    .await?;
    axum::serve(listener, router)
        .with_graceful_shutdown(shutdown())
        .await?;
    Ok(())
}

#[cfg(test)]
mod capability_tests {
    use super::*;
    #[tokio::test]
    async fn discord_capability_requires_exact_explicit_enablement() {
        let db = PgPoolOptions::new()
            .connect_lazy("postgresql://unused.invalid/unused")
            .unwrap();
        for value in [None, Some("false"), Some("TRUE"), Some("1"), Some("true")] {
            let enabled = configured_discord_enabled(value);
            let app = App {
                db: db.clone(),
                owner: "test-owner".into(),
                token: "test-token-unused".into(),
                proactive: agent_proactive::DispatchPolicy { enabled: false },
                research_mode: "unverified".into(),
                discord_enabled: enabled,
            };
            let Json(result) = capabilities(State(app)).await;
            assert_eq!(result["discord_enabled"], value == Some("true"));
            assert_eq!(result["schedules_enabled"], false);
            assert_eq!(result["research_mode"], "unverified");
        }
    }
}
