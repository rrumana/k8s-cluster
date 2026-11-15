//! Shared admission proxy. Detached drain tasks retain ambiguous permits; no TTL reclamation.
use agent_store::{Class, Permit, Pool};
use async_trait::async_trait;
use axum::{
    Json, Router,
    body::{Body, Bytes},
    extract::{DefaultBodyLimit, Extension, State},
    http::{StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use futures_util::StreamExt;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::PgPool;
use std::{convert::Infallible, sync::Arc, time::Duration};
use subtle::ConstantTimeEq;
use tokio::{
    sync::{Semaphore, mpsc},
    time::Instant,
};
use tokio_stream::wrappers::ReceiverStream;
use uuid::Uuid;

pub const MODEL: &str = "DeepSeek-V4.1-Flash-1017";
pub const BODY_LIMIT: usize = 8 * 1024 * 1024;
pub const PERMIT_DEADLINE_SECONDS: i32 = 3660;
const RESPONSE_LIMIT: usize = 16 * 1024 * 1024;
const BACKGROUND_WAITERS: usize = 32;
const INTERACTIVE_WAITERS: usize = 8;

#[derive(Debug)]
pub struct AdmissionError;
#[async_trait]
pub trait Admission: Send + Sync + 'static {
    async fn acquire(&self, class: Class, holder: Uuid) -> Result<Option<Permit>, AdmissionError>;
    async fn release(&self, permit: &Permit) -> Result<bool, AdmissionError>;
    /// Retain the holder. Expired deadlines never authorize automatic release.
    async fn quarantine(&self, _permit: &Permit) {}
}
pub struct DatabaseAdmission(pub PgPool);
struct PendingPermit {
    admission: Arc<dyn Admission>,
    permit: Option<Permit>,
}
impl PendingPermit {
    fn take(mut self) -> Permit {
        self.permit.take().expect("pending permit exists")
    }
}
impl Drop for PendingPermit {
    fn drop(&mut self) {
        if let Some(permit) = self.permit.take() {
            let admission = self.admission.clone();
            tokio::spawn(async move {
                let _ = admission.release(&permit).await;
            });
        }
    }
}
#[async_trait]
impl Admission for DatabaseAdmission {
    async fn acquire(&self, class: Class, holder: Uuid) -> Result<Option<Permit>, AdmissionError> {
        agent_store::acquire(
            &self.0,
            Pool::Inference,
            class,
            holder,
            PERMIT_DEADLINE_SECONDS,
        )
        .await
        .map_err(|_| AdmissionError)
    }
    async fn release(&self, permit: &Permit) -> Result<bool, AdmissionError> {
        agent_store::release(&self.0, permit)
            .await
            .map_err(|_| AdmissionError)
    }
}

pub struct Config {
    pub interactive_key: String,
    pub background_key: String,
    /// Complete, operator-configured URL; clients can never choose it.
    pub upstream_chat_url: String,
    pub upstream_api_key: String,
    pub upstream_timeout: Duration,
    pub admission_wait: Duration,
}
#[derive(Clone)]
struct App {
    admission: Arc<dyn Admission>,
    interactive_digest: [u8; 32],
    background_digest: [u8; 32],
    http: reqwest::Client,
    upstream_url: reqwest::Url,
    upstream_authorization: header::HeaderValue,
    admission_wait: Duration,
    background_waiters: Arc<Semaphore>,
    interactive_waiters: Arc<Semaphore>,
}
#[derive(Debug)]
pub struct ConfigurationError;
impl std::fmt::Display for ConfigurationError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("invalid model proxy configuration")
    }
}
impl std::error::Error for ConfigurationError {}

pub fn router(config: Config, admission: Arc<dyn Admission>) -> Result<Router, ConfigurationError> {
    if config.interactive_key.len() < 32
        || config.background_key.len() < 32
        || config.interactive_key == config.background_key
        || config.upstream_api_key.is_empty()
        || config.upstream_timeout.is_zero()
        || config.upstream_timeout > Duration::from_secs(3600)
        || config.admission_wait.is_zero()
        || config.admission_wait > Duration::from_secs(900)
    {
        return Err(ConfigurationError);
    }
    let upstream_url =
        reqwest::Url::parse(&config.upstream_chat_url).map_err(|_| ConfigurationError)?;
    let local = matches!(
        upstream_url.host_str(),
        Some("localhost" | "127.0.0.1" | "[::1]")
    );
    if (upstream_url.scheme() != "https" && !(upstream_url.scheme() == "http" && local))
        || upstream_url.path() != "/v1/chat/completions"
        || upstream_url.query().is_some()
        || upstream_url.fragment().is_some()
        || !upstream_url.username().is_empty()
        || upstream_url.password().is_some()
    {
        return Err(ConfigurationError);
    }
    let mut authorization =
        header::HeaderValue::from_str(&format!("Bearer {}", config.upstream_api_key))
            .map_err(|_| ConfigurationError)?;
    authorization.set_sensitive(true);
    let http = reqwest::Client::builder()
        .http1_only()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(config.upstream_timeout)
        .connect_timeout(Duration::from_secs(10).min(config.upstream_timeout))
        .build()
        .map_err(|_| ConfigurationError)?;
    let app = App {
        admission,
        interactive_digest: digest(&config.interactive_key),
        background_digest: digest(&config.background_key),
        http,
        upstream_url,
        upstream_authorization: authorization,
        admission_wait: config.admission_wait,
        background_waiters: Arc::new(Semaphore::new(BACKGROUND_WAITERS)),
        interactive_waiters: Arc::new(Semaphore::new(INTERACTIVE_WAITERS)),
    };
    let authenticated = Router::new()
        .route("/v1/chat/completions", post(completions))
        .route("/v1/models", get(models))
        .route_layer(middleware::from_fn_with_state(app.clone(), authorize));
    Ok(Router::new()
        .merge(authenticated)
        .route("/healthz", get(|| async { "ok" }))
        .layer(DefaultBodyLimit::max(BODY_LIMIT))
        .with_state(app))
}
fn digest(value: &str) -> [u8; 32] {
    Sha256::digest(value.as_bytes()).into()
}
async fn authorize(
    State(app): State<App>,
    mut request: axum::extract::Request,
    next: Next,
) -> Response {
    let headers = request.headers();
    let token = headers
        .get(header::AUTHORIZATION)
        .and_then(|h| h.to_str().ok())
        .and_then(|h| h.strip_prefix("Bearer "))
        .unwrap_or("");
    let hash = digest(token);
    let interactive = hash.ct_eq(&app.interactive_digest);
    let background = hash.ct_eq(&app.background_digest);
    if headers.get_all(header::AUTHORIZATION).iter().count() != 1
        || !bool::from(interactive | background)
    {
        return error(StatusCode::UNAUTHORIZED, "unauthorized");
    }
    request.extensions_mut().insert(if bool::from(interactive) {
        Class::Interactive
    } else {
        Class::Background
    });
    next.run(request).await
}
async fn models() -> Json<Value> {
    Json(json!({"object":"list","data":[{"id":MODEL,"object":"model","owned_by":"tensorfold"}]}))
}
fn error(status: StatusCode, message: &'static str) -> Response {
    (
        status,
        Json(json!({"error":{"message":message,"type":"proxy_error"}})),
    )
        .into_response()
}
fn rate_limit(source: &'static str) -> Response {
    let mut response = error(StatusCode::TOO_MANY_REQUESTS, "model capacity unavailable");
    response.headers_mut().insert(
        "x-agent-rate-limit-source",
        header::HeaderValue::from_static(source),
    );
    response
}
fn validate_request(value: &Value) -> bool {
    const ALLOWED: &[&str] = &[
        "model",
        "messages",
        "temperature",
        "top_p",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "stream_options",
        "stop",
        "seed",
        "n",
        "presence_penalty",
        "frequency_penalty",
        "logit_bias",
        "logprobs",
        "top_logprobs",
        "user",
        "tools",
        "tool_choice",
        "response_format",
        "parallel_tool_calls",
        "reasoning_effort",
        "verbosity",
    ];
    let Some(object) = value.as_object() else {
        return false;
    };
    object.keys().all(|key| ALLOWED.contains(&key.as_str()))
        && object.get("model").and_then(Value::as_str) == Some(MODEL)
        && object
            .get("messages")
            .and_then(Value::as_array)
            .is_some_and(|messages| !messages.is_empty())
        && object.get("stream").is_none_or(Value::is_boolean)
        && object.get("n").is_none_or(|n| n.as_u64() == Some(1))
}
async fn completions(
    State(app): State<App>,
    Extension(class): Extension<Class>,
    Json(request): Json<Value>,
) -> Response {
    if !validate_request(&request) {
        return error(
            StatusCode::BAD_REQUEST,
            "unsupported model or request fields",
        );
    }
    let streaming = request
        .get("stream")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    // Bound pending admission separately by class so background work cannot
    // consume the interactive waiting budget. These are not GPU permits.
    let waiters = match class {
        Class::Interactive => &app.interactive_waiters,
        Class::Background => &app.background_waiters,
    };
    let Ok(waiter) = waiters.clone().try_acquire_owned() else {
        return rate_limit("local_queue");
    };
    let holder = Uuid::new_v4();
    let admission_deadline = Instant::now() + app.admission_wait;
    let permit = loop {
        // A DB statement can commit after the caller times out or disconnects.
        // The detached acquisition releases any late permit if the waiter is gone.
        let admission = app.admission.clone();
        let (sender, receiver) = tokio::sync::oneshot::channel();
        tokio::spawn(async move {
            let result = admission.acquire(class, holder).await.map(|result| {
                result.map(|permit| PendingPermit {
                    admission,
                    permit: Some(permit),
                })
            });
            let _ = sender.send(result);
        });
        match tokio::time::timeout_at(admission_deadline, receiver).await {
            Ok(Ok(Ok(Some(permit)))) => break permit.take(),
            Ok(Ok(Ok(None))) if Instant::now() < admission_deadline => {
                tokio::time::sleep(
                    Duration::from_millis(500)
                        .min(admission_deadline.saturating_duration_since(Instant::now())),
                )
                .await;
            }
            Ok(Ok(Ok(None))) | Err(_) => return rate_limit("local_queue"),
            Ok(Ok(Err(_))) | Ok(Err(_)) => {
                return error(StatusCode::SERVICE_UNAVAILABLE, "admission unavailable");
            }
        }
    };
    drop(waiter);
    // Dispatch and draining belong to this detached task. Dropping the HTTP
    // handler, browser socket, or response receiver cannot cancel upstream work.
    let (headers_tx, headers_rx) = tokio::sync::oneshot::channel();
    let (body_tx, body_rx) = mpsc::channel(8);
    tokio::spawn(drain(app, permit, request, streaming, headers_tx, body_tx));
    match headers_rx.await {
        Ok(Ok(content_type)) => {
            let body = Body::from_stream(ReceiverStream::new(body_rx).map(Ok::<Bytes, Infallible>));
            let mut response = Response::new(body);
            response
                .headers_mut()
                .insert(header::CONTENT_TYPE, content_type);
            response.headers_mut().insert(
                header::CACHE_CONTROL,
                header::HeaderValue::from_static("no-store"),
            );
            response
        }
        Ok(Err(StatusCode::TOO_MANY_REQUESTS)) => rate_limit("upstream"),
        Ok(Err(status)) => error(status, "upstream request failed"),
        Err(_) => error(StatusCode::BAD_GATEWAY, "upstream unavailable"),
    }
}

type HeaderSender = tokio::sync::oneshot::Sender<Result<header::HeaderValue, StatusCode>>;
async fn drain(
    app: App,
    permit: Permit,
    request: Value,
    streaming: bool,
    headers: HeaderSender,
    body: mpsc::Sender<Bytes>,
) {
    let upstream = app
        .http
        .post(app.upstream_url.clone())
        .header(header::AUTHORIZATION, app.upstream_authorization.clone())
        .header(
            header::ACCEPT,
            if streaming {
                "text/event-stream"
            } else {
                "application/json"
            },
        )
        .json(&request)
        .send()
        .await;
    let upstream = match upstream {
        Ok(response) => response,
        Err(_) => {
            app.admission.quarantine(&permit).await;
            let _ = headers.send(Err(StatusCode::BAD_GATEWAY));
            return;
        }
    };
    let status = upstream.status();
    if !status.is_success() {
        if matches!(
            status.as_u16(),
            400 | 401 | 403 | 404 | 405 | 413 | 415 | 422 | 429
        ) {
            let _ = app.admission.release(&permit).await;
        } else {
            app.admission.quarantine(&permit).await;
        }
        let _ = headers.send(Err(if status == StatusCode::TOO_MANY_REQUESTS {
            StatusCode::TOO_MANY_REQUESTS
        } else {
            StatusCode::BAD_GATEWAY
        }));
        return;
    }
    let content_type = upstream.headers().get(header::CONTENT_TYPE).cloned();
    let expected = if streaming {
        "text/event-stream"
    } else {
        "application/json"
    };
    if !content_type
        .as_ref()
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| v.split(';').next() == Some(expected))
    {
        app.admission.quarantine(&permit).await;
        let _ = headers.send(Err(StatusCode::BAD_GATEWAY));
        return;
    }
    let _ = headers.send(Ok(content_type.unwrap()));
    let mut stream = upstream.bytes_stream();
    let mut sse = CompletionMarker::default();
    let mut collected = Vec::new();
    let mut clean = true;
    let mut downstream = true;
    while let Some(chunk) = stream.next().await {
        let chunk = match chunk {
            Ok(chunk) => chunk,
            Err(_) => {
                clean = false;
                break;
            }
        };
        if streaming {
            sse.feed(&chunk);
        } else if collected.len() + chunk.len() <= RESPONSE_LIMIT {
            collected.extend_from_slice(&chunk);
        } else {
            clean = false;
        }
        if downstream {
            // Keep normal clients streaming, but bound slow-client backpressure.
            // A dropped receiver immediately switches this task to drain-only.
            if !matches!(
                tokio::time::timeout(Duration::from_millis(250), body.send(chunk)).await,
                Ok(Ok(()))
            ) {
                downstream = false;
            }
        }
    }
    let complete = if streaming {
        sse.done && !sse.invalid && sse.pending.is_empty()
    } else {
        complete_json(&collected)
    };
    if clean && complete {
        let _ = app.admission.release(&permit).await;
    } else {
        app.admission.quarantine(&permit).await;
    }
}
fn complete_json(body: &[u8]) -> bool {
    serde_json::from_slice::<Value>(body)
        .ok()
        .is_some_and(|value| {
            value
                .get("choices")
                .and_then(Value::as_array)
                .is_some_and(|choices| {
                    !choices.is_empty()
                        && choices.iter().all(|choice| {
                            choice
                                .get("finish_reason")
                                .and_then(Value::as_str)
                                .is_some()
                        })
                })
                && value.get("error").is_none()
        })
}
#[derive(Default)]
struct CompletionMarker {
    pending: Vec<u8>,
    done: bool,
    invalid: bool,
}
impl CompletionMarker {
    fn feed(&mut self, bytes: &[u8]) {
        for byte in bytes {
            if *byte == b'\n' {
                let line = self.pending.strip_suffix(b"\r").unwrap_or(&self.pending);
                if let Some(data) = line.strip_prefix(b"data:") {
                    let data = data.strip_prefix(b" ").unwrap_or(data);
                    if data == b"[DONE]" {
                        self.done = true;
                    } else if self.done {
                        self.invalid = true;
                    } else {
                        match serde_json::from_slice::<Value>(data) {
                            Ok(value) if value.get("error").is_none() => {}
                            _ => self.invalid = true,
                        }
                    }
                }
                self.pending.clear();
            } else if self.pending.len() < RESPONSE_LIMIT {
                self.pending.push(*byte);
            } else {
                self.invalid = true;
            }
        }
    }
}
#[cfg(test)]
mod tests;
