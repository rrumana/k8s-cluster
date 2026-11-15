//! Restricted workload invocation bridge for Kagent's trusted-proxy boundary.
//! The Kubernetes API verifies every caller token before any upstream request.
use agent_kagent::{a2a, session};
use axum::{
    Router,
    body::Bytes,
    extract::{DefaultBodyLimit, State},
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use futures_util::StreamExt;
use prost::Message;
use std::{collections::HashMap, path::PathBuf, sync::Arc, time::Duration};

const AUDIENCE: &str = "kagent-invocation";
const SESSION: &str = "/kagent.api.v1.SessionService/";
const A2A: &str = "/lf.a2a.v1.A2AService/";
const MAX_REQUEST: usize = 8 * 1024 * 1024;
const MAX_RESPONSE: usize = 4 * 1024 * 1024;

#[derive(Clone)]
pub struct Gateway {
    pub kube: reqwest::Client,
    pub upstream: reqwest::Client,
    pub review_url: String,
    pub upstream_url: String,
    pub reviewer_token: PathBuf,
    /// Exact Kubernetes subject -> allowed namespace/Agent identifiers.
    pub roles: Arc<HashMap<String, Vec<String>>>,
}
impl Gateway {
    pub fn router(self) -> Router {
        Router::new()
            .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
            .route("/{*rpc}", post(invoke))
            .layer(DefaultBodyLimit::max(MAX_REQUEST))
            .with_state(self)
    }
    async fn authenticate(&self, token: &str) -> Result<Vec<String>, StatusCode> {
        let reviewer = tokio::fs::read_to_string(&self.reviewer_token)
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        let response = self.kube.post(&self.review_url).bearer_auth(reviewer.trim())
            .json(&serde_json::json!({"apiVersion":"authentication.k8s.io/v1","kind":"TokenReview","spec":{"token":token,"audiences":[AUDIENCE]}}))
            .send().await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        if !response.status().is_success() {
            return Err(StatusCode::SERVICE_UNAVAILABLE);
        }
        let data = bounded(response, 65536).await?;
        let review: serde_json::Value =
            serde_json::from_slice(&data).map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        let status = &review["status"];
        if status["authenticated"] != true
            || status["error"].as_str().is_some_and(|s| !s.is_empty())
            || !status["audiences"]
                .as_array()
                .is_some_and(|a| a.iter().any(|v| v == AUDIENCE))
            || status["user"]["uid"].as_str().is_none_or(str::is_empty)
        {
            return Err(StatusCode::UNAUTHORIZED);
        }
        let username = status["user"]["username"]
            .as_str()
            .ok_or(StatusCode::UNAUTHORIZED)?;
        // The controller derives its trusted-proxy identity from the JWT sub.
        // TokenReview establishes authenticity; equality prevents a different
        // username mapping from changing the principal seen by the controller.
        if jwt_subject(token).as_deref() != Some(username) {
            return Err(StatusCode::UNAUTHORIZED);
        }
        self.roles
            .get(username)
            .cloned()
            .ok_or(StatusCode::FORBIDDEN)
    }
}
fn jwt_subject(token: &str) -> Option<String> {
    let mut parts = token.split('.');
    let header = parts.next()?;
    let payload = parts.next()?;
    let signature = parts.next()?;
    if header.is_empty()
        || payload.is_empty()
        || signature.is_empty()
        || parts.next().is_some()
        || payload.len() > 16384
    {
        return None;
    }
    let raw = URL_SAFE_NO_PAD.decode(payload).ok()?;
    let claims: serde_json::Value = serde_json::from_slice(&raw).ok()?;
    claims
        .get("sub")?
        .as_str()
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
}
async fn bounded(response: reqwest::Response, limit: usize) -> Result<Vec<u8>, StatusCode> {
    if response.content_length().is_some_and(|n| n > limit as u64) {
        return Err(StatusCode::BAD_GATEWAY);
    }
    let mut bytes = Vec::new();
    let mut stream = response.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| StatusCode::BAD_GATEWAY)?;
        if bytes.len() + chunk.len() > limit {
            return Err(StatusCode::BAD_GATEWAY);
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes)
}
fn frame(payload: &[u8]) -> Vec<u8> {
    let mut output = vec![0];
    output.extend_from_slice(&(payload.len() as u32).to_be_bytes());
    output.extend_from_slice(payload);
    output
}
fn unframe(bytes: &[u8]) -> Result<&[u8], StatusCode> {
    if bytes.len() < 5
        || bytes[0] != 0
        || u32::from_be_bytes(bytes[1..5].try_into().unwrap()) as usize != bytes.len() - 5
    {
        return Err(StatusCode::BAD_REQUEST);
    }
    Ok(&bytes[5..])
}
fn id(s: &str) -> bool {
    !s.is_empty() && s.len() <= 128 && !s.chars().any(char::is_control)
}
fn allowed(roles: &[String], tenant: &str) -> Result<(), StatusCode> {
    if roles.iter().any(|r| r == tenant) {
        Ok(())
    } else {
        Err(StatusCode::FORBIDDEN)
    }
}
fn decode<T: Message + Default>(body: &[u8]) -> Result<T, StatusCode> {
    T::decode(body).map_err(|_| StatusCode::BAD_REQUEST)
}
/// Decode and reencode the projection so unknown protobuf fields cannot smuggle
/// tools, extra session options, or streaming configuration through the gateway.
pub fn authorize(path: &str, bytes: &[u8], roles: &[String]) -> Result<Vec<u8>, StatusCode> {
    if bytes.len() > MAX_REQUEST {
        return Err(StatusCode::PAYLOAD_TOO_LARGE);
    }
    let body = unframe(bytes)?;
    let output = match path.strip_prefix(SESSION) {
        Some("CreateSession") => {
            let value: session::CreateSessionRequest = decode(body)?;
            let agent = value.agent.as_ref().ok_or(StatusCode::BAD_REQUEST)?;
            allowed(roles, &format!("{}/{}", agent.namespace, agent.name))?;
            if !id(&value.request_id) || value.name.chars().count() > 200 {
                return Err(StatusCode::BAD_REQUEST);
            }
            value.encode_to_vec()
        }
        Some("DeleteSession") => {
            let value: session::DeleteSessionRequest = decode(body)?;
            if !id(&value.session_id) || value.force {
                return Err(StatusCode::BAD_REQUEST);
            }
            value.encode_to_vec()
        }
        Some("GetSession") => {
            let value: session::GetSessionRequest = decode(body)?;
            if !id(&value.session_id) {
                return Err(StatusCode::BAD_REQUEST);
            }
            // Controller resolves this by authenticated creator as well as ID.
            value.encode_to_vec()
        }
        Some(_) => return Err(StatusCode::FORBIDDEN),
        None => match path.strip_prefix(A2A) {
            Some("SendMessage") => {
                let mut value: a2a::SendMessageRequest = decode(body)?;
                allowed(roles, &value.tenant)?;
                let m = value.message.as_mut().ok_or(StatusCode::BAD_REQUEST)?;
                if !id(&m.context_id)
                    || !id(&m.message_id)
                    || !m.task_id.is_empty()
                    || m.role != 1
                    || m.parts.is_empty()
                    || m.parts.len() > 8
                {
                    return Err(StatusCode::BAD_REQUEST);
                }
                for part in &mut m.parts {
                    if !matches!(&part.content,Some(a2a::part::Content::Text(s)) if !s.is_empty()) {
                        return Err(StatusCode::BAD_REQUEST);
                    }
                    part.metadata = None;
                    part.filename.clear();
                    part.media_type.clear();
                }
                value.configuration = Some(a2a::SendMessageConfiguration {
                    history_length: Some(1),
                    return_immediately: true,
                });
                value.encode_to_vec()
            }
            Some("ListTasks") => {
                let mut value: a2a::ListTasksRequest = decode(body)?;
                allowed(roles, &value.tenant)?;
                if !id(&value.context_id) || value.page_token.len() > 4096 {
                    return Err(StatusCode::BAD_REQUEST);
                }
                value.page_size = Some(value.page_size.unwrap_or(100).clamp(1, 100));
                // Uncertain-send reconciliation must see the original message,
                // which can precede the final history entry.
                value.history_length = None;
                value.encode_to_vec()
            }
            Some("GetTask") => {
                let mut value: a2a::GetTaskRequest = decode(body)?;
                allowed(roles, &value.tenant)?;
                if !id(&value.id) {
                    return Err(StatusCode::BAD_REQUEST);
                }
                // Uncertain-send reconciliation must see the original message,
                // which can precede the final history entry.
                value.history_length = None;
                value.encode_to_vec()
            }
            Some("CancelTask") => {
                let value: a2a::CancelTaskRequest = decode(body)?;
                allowed(roles, &value.tenant)?;
                if !id(&value.id) {
                    return Err(StatusCode::BAD_REQUEST);
                }
                value.encode_to_vec()
            }
            _ => return Err(StatusCode::FORBIDDEN),
        },
    };
    if output.len().saturating_add(5) > MAX_REQUEST {
        return Err(StatusCode::PAYLOAD_TOO_LARGE);
    }
    Ok(frame(&output))
}
fn may_delete_session(path: &str, subject: Option<&str>) -> bool {
    path != format!("{SESSION}DeleteSession")
        || subject == Some("system:serviceaccount:agent-platform:agent-platform-research")
}
async fn invoke(
    State(gateway): State<Gateway>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    match invoke_inner(gateway, uri, headers, body).await {
        Ok(response) => response,
        Err(status) => status.into_response(),
    }
}
async fn invoke_inner(
    gateway: Gateway,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Response, StatusCode> {
    if uri.query().is_some()
        || headers.get("content-type").and_then(|v| v.to_str().ok())
            != Some("application/grpc-web+proto")
    {
        return Err(StatusCode::BAD_REQUEST);
    }
    if headers.get_all("authorization").iter().count() != 1 {
        return Err(StatusCode::UNAUTHORIZED);
    }
    let token = headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
        .filter(|s| !s.is_empty())
        .ok_or(StatusCode::UNAUTHORIZED)?;
    let roles = gateway.authenticate(token).await?;
    if !may_delete_session(uri.path(), jwt_subject(token).as_deref()) {
        return Err(StatusCode::FORBIDDEN);
    }
    let body = authorize(uri.path(), &body, &roles)?;
    // No caller identity headers, cookies, query parameters, or proxy headers
    // reach the controller. Its trusted-proxy mode consumes ONLY this verified JWT.
    // No automatic retries: a failed mutation has an uncertain outcome.
    let upstream = gateway
        .upstream
        .post(format!("{}{}", gateway.upstream_url, uri.path()))
        .bearer_auth(token)
        .header("content-type", "application/grpc-web+proto")
        .header("x-grpc-web", "1")
        .header("a2a-version", "1.0")
        .body(body)
        .send()
        .await
        .map_err(|_| StatusCode::BAD_GATEWAY)?;
    let status = upstream.status();
    let mut response = Response::builder().status(status);
    for header in ["content-type", "grpc-status"] {
        if let Some(value) = upstream.headers().get(header) {
            response = response.header(header, value);
        }
    }
    let bytes = bounded(upstream, MAX_RESPONSE).await?;
    response
        .body(axum::body::Body::from(bytes))
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)
}
pub fn client(timeout: Duration) -> Result<reqwest::Client, reqwest::Error> {
    reqwest::Client::builder()
        .timeout(timeout)
        .connect_timeout(Duration::from_secs(5))
        .redirect(reqwest::redirect::Policy::none())
        .no_proxy()
        .http1_only()
        .build()
}

#[cfg(test)]
mod tests {
    use super::*;
    fn roles() -> Vec<String> {
        vec!["kagent/platform-research-planner".into()]
    }
    #[test]
    fn delete_is_non_forced_and_restricted_to_research_identity() {
        let path = format!("{SESSION}DeleteSession");
        let deletion = session::DeleteSessionRequest {
            session_id: "session-1".into(),
            force: false,
        };
        assert!(authorize(&path, &frame(&deletion.encode_to_vec()), &roles()).is_ok());
        let forced = session::DeleteSessionRequest {
            force: true,
            ..deletion
        };
        assert_eq!(
            authorize(&path, &frame(&forced.encode_to_vec()), &roles()),
            Err(StatusCode::BAD_REQUEST)
        );
        assert!(may_delete_session(
            &path,
            Some("system:serviceaccount:agent-platform:agent-platform-research")
        ));
        assert!(!may_delete_session(
            &path,
            Some("system:serviceaccount:agent-platform:agent-platform-discord")
        ));
        assert!(!may_delete_session(&path, None));
    }
    #[test]
    fn large_authorized_agent_request_is_bounded_by_wire_limit() {
        let request = a2a::SendMessageRequest {
            tenant: "kagent/platform-research-planner".into(),
            message: Some(a2a::Message {
                message_id: "message-1".into(),
                context_id: "session-1".into(),
                role: 1,
                parts: vec![a2a::Part {
                    content: Some(a2a::part::Content::Text("x".repeat(2 * 1024 * 1024))),
                    ..Default::default()
                }],
                ..Default::default()
            }),
            ..Default::default()
        };
        let body = frame(&request.encode_to_vec());
        assert!(authorize(&format!("{A2A}SendMessage"), &body, &roles()).is_ok());
        assert_eq!(
            authorize(
                &format!("{A2A}SendMessage"),
                &vec![0; MAX_REQUEST + 1],
                &roles()
            ),
            Err(StatusCode::PAYLOAD_TOO_LARGE)
        );
    }
    #[tokio::test]
    async fn verifies_identity_before_dispatch_and_strips_caller_headers() {
        use axum::{Json, routing::post};
        use std::sync::atomic::{AtomicUsize, Ordering};
        use tower::ServiceExt;
        let valid = format!(
            "header.{}.signature",
            URL_SAFE_NO_PAD.encode(r#"{"sub":"system:serviceaccount:agent-platform:research"}"#)
        );
        let mismatch = format!(
            "header.{}.signature",
            URL_SAFE_NO_PAD.encode(r#"{"sub":"system:serviceaccount:agent-platform:other"}"#)
        );
        let accepted = valid.clone();
        let accepted_review = valid.clone();
        let mismatch_review = mismatch.clone();
        let calls = Arc::new(AtomicUsize::new(0));
        let count = calls.clone();
        let upstream = Router::new().route(
            "/{*rpc}",
            post(move |headers: HeaderMap| {
                let count = count.clone();
                let accepted = accepted.clone();
                async move {
                    assert_eq!(
                        headers.get("authorization").unwrap(),
                        &format!("Bearer {accepted}")
                    );
                    assert!(headers.get("x-user-id").is_none());
                    assert!(headers.get("cookie").is_none());
                    count.fetch_add(1, Ordering::SeqCst);
                    ([("content-type", "application/grpc-web+proto")], frame(&[]))
                }
            }),
        );
        let review = Router::new().route("/review", post(move |headers: HeaderMap, Json(value): Json<serde_json::Value>| {
            let valid = accepted_review.clone(); let mismatch = mismatch_review.clone();
            async move {
                assert_eq!(headers.get("authorization").unwrap(), "Bearer reviewer");
                assert_eq!(value["spec"]["audiences"][0], AUDIENCE);
                if value["spec"]["token"] == valid || value["spec"]["token"] == mismatch {
                    Json(serde_json::json!({"status":{"authenticated":true,"audiences":[AUDIENCE],"user":{"username":"system:serviceaccount:agent-platform:research","uid":"uid"}}}))
                } else { Json(serde_json::json!({"status":{"authenticated":false}})) }
            }
        }));
        let listen = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listen.local_addr().unwrap();
        let upstream_task =
            tokio::spawn(async move { axum::serve(listen, upstream).await.unwrap() });
        let listen = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let review_address = listen.local_addr().unwrap();
        let review_task = tokio::spawn(async move { axum::serve(listen, review).await.unwrap() });
        let path = std::env::temp_dir().join(format!(
            "invocation-reviewer-{}-{}",
            std::process::id(),
            address.port()
        ));
        tokio::fs::write(&path, "reviewer").await.unwrap();
        let app = Gateway {
            kube: client(Duration::from_secs(2)).unwrap(),
            upstream: client(Duration::from_secs(2)).unwrap(),
            review_url: format!("http://{review_address}/review"),
            upstream_url: format!("http://{address}"),
            reviewer_token: path.clone(),
            roles: Arc::new(HashMap::from([(
                "system:serviceaccount:agent-platform:research".into(),
                roles(),
            )])),
        }
        .router();
        for (token, agent, expected) in [
            (
                "forged",
                "platform-research-planner",
                StatusCode::UNAUTHORIZED,
            ),
            (
                mismatch.as_str(),
                "platform-research-planner",
                StatusCode::UNAUTHORIZED,
            ),
            (valid.as_str(), "assistant", StatusCode::FORBIDDEN),
            (valid.as_str(), "platform-research-planner", StatusCode::OK),
        ] {
            let body = frame(
                &session::CreateSessionRequest {
                    request_id: "request".into(),
                    name: "title".into(),
                    agent: Some(session::ResourceReference {
                        namespace: "kagent".into(),
                        name: agent.into(),
                    }),
                }
                .encode_to_vec(),
            );
            let response = app
                .clone()
                .oneshot(
                    axum::http::Request::post(format!("{SESSION}CreateSession"))
                        .header("authorization", format!("Bearer {token}"))
                        .header("content-type", "application/grpc-web+proto")
                        .header("x-user-id", "admin")
                        .header("cookie", "secret-session")
                        .body(axum::body::Body::from(body))
                        .unwrap(),
                )
                .await
                .unwrap();
            assert_eq!(response.status(), expected);
        }
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        tokio::fs::remove_file(path).await.unwrap();
        upstream_task.abort();
        review_task.abort();
    }
    #[test]
    fn rejects_management_and_unlisted_agents() {
        let make = |name: &str| {
            frame(
                &session::CreateSessionRequest {
                    request_id: "request".into(),
                    name: "title".into(),
                    agent: Some(session::ResourceReference {
                        namespace: "kagent".into(),
                        name: name.into(),
                    }),
                }
                .encode_to_vec(),
            )
        };
        assert_eq!(
            authorize(
                &format!("{SESSION}CreateSession"),
                &make("assistant"),
                &roles()
            ),
            Err(StatusCode::FORBIDDEN)
        );
        assert!(
            authorize(
                &format!("{SESSION}CreateSession"),
                &make("platform-research-planner"),
                &roles()
            )
            .is_ok()
        );
    }
    #[test]
    fn disallows_unscoped_task_listing_and_malformed_frames() {
        let body = frame(
            &a2a::ListTasksRequest {
                tenant: roles()[0].clone(),
                ..Default::default()
            }
            .encode_to_vec(),
        );
        assert_eq!(
            authorize(&format!("{A2A}ListTasks"), &body, &roles()),
            Err(StatusCode::BAD_REQUEST)
        );
        assert_eq!(
            authorize(&format!("{A2A}ListTasks"), &[0, 0, 0, 0, 2], &roles()),
            Err(StatusCode::BAD_REQUEST)
        );
    }
    #[test]
    fn task_reconciliation_retains_opening_history() {
        let get = a2a::GetTaskRequest {
            tenant: roles()[0].clone(),
            id: "task".into(),
            history_length: Some(1),
        };
        let encoded = authorize(
            &format!("{A2A}GetTask"),
            &frame(&get.encode_to_vec()),
            &roles(),
        )
        .unwrap();
        assert_eq!(
            a2a::GetTaskRequest::decode(unframe(&encoded).unwrap())
                .unwrap()
                .history_length,
            None
        );
        let list = a2a::ListTasksRequest {
            tenant: roles()[0].clone(),
            context_id: "session".into(),
            history_length: Some(1),
            ..Default::default()
        };
        let encoded = authorize(
            &format!("{A2A}ListTasks"),
            &frame(&list.encode_to_vec()),
            &roles(),
        )
        .unwrap();
        assert_eq!(
            a2a::ListTasksRequest::decode(unframe(&encoded).unwrap())
                .unwrap()
                .history_length,
            None
        );
    }
    #[test]
    fn strips_unknown_fields_and_forces_bounded_unary_calls() {
        let mut body = a2a::SendMessageRequest {
            tenant: roles()[0].clone(),
            message: Some(a2a::Message {
                message_id: "message".into(),
                context_id: "session".into(),
                role: 1,
                parts: vec![a2a::Part {
                    content: Some(a2a::part::Content::Text("hello".into())),
                    ..Default::default()
                }],
                ..Default::default()
            }),
            configuration: None,
        }
        .encode_to_vec();
        body.extend_from_slice(&[0xa0, 0x06, 1]);
        let output = authorize(&format!("{A2A}SendMessage"), &frame(&body), &roles()).unwrap();
        let value = a2a::SendMessageRequest::decode(unframe(&output).unwrap()).unwrap();
        assert!(value.configuration.as_ref().unwrap().return_immediately);
        assert_eq!(output.len(), frame(&value.encode_to_vec()).len());
    }
}
