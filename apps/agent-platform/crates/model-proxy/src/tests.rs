use super::*;
use axum::{body::to_bytes, http::Request};
use std::sync::{
    Mutex,
    atomic::{AtomicBool, AtomicUsize, Ordering},
};
use tokio::net::TcpListener;
use tower::ServiceExt;

const INTERACTIVE: &str = "interactive-test-key-32-bytes-minimum";
const BACKGROUND: &str = "background-test-key-32-bytes-minimum";
#[derive(Default)]
struct FakeAdmission {
    acquired: AtomicUsize,
    released: AtomicUsize,
    quarantined: AtomicUsize,
    background: AtomicBool,
    deny: AtomicBool,
}
#[async_trait]
impl Admission for FakeAdmission {
    async fn acquire(&self, class: Class, holder: Uuid) -> Result<Option<Permit>, AdmissionError> {
        self.acquired.fetch_add(1, Ordering::SeqCst);
        self.background
            .store(matches!(class, Class::Background), Ordering::SeqCst);
        if self.deny.load(Ordering::SeqCst) {
            return Ok(None);
        }
        Ok(Some(Permit {
            pool: "inference".into(),
            slot: 0,
            holder,
            generation: 1,
        }))
    }
    async fn release(&self, _: &Permit) -> Result<bool, AdmissionError> {
        self.released.fetch_add(1, Ordering::SeqCst);
        Ok(true)
    }
    async fn quarantine(&self, _: &Permit) {
        self.quarantined.fetch_add(1, Ordering::SeqCst);
    }
}
fn configured(url: String, admission: Arc<FakeAdmission>) -> Router {
    router(
        Config {
            interactive_key: INTERACTIVE.into(),
            background_key: BACKGROUND.into(),
            upstream_chat_url: url,
            upstream_api_key: "server-side-upstream-key".into(),
            upstream_timeout: Duration::from_secs(2),
            admission_wait: Duration::from_millis(30),
        },
        admission,
    )
    .unwrap()
}
fn request(key: &str, body: Value) -> Request<Body> {
    Request::builder()
        .method("POST")
        .uri("/v1/chat/completions")
        .header(header::AUTHORIZATION, format!("Bearer {key}"))
        .header(header::CONTENT_TYPE, "application/json")
        .header("x-priority", "interactive")
        .header("x-upstream-url", "http://attacker.invalid")
        .body(Body::from(body.to_string()))
        .unwrap()
}
fn message(stream: bool) -> Value {
    json!({"model":MODEL,"messages":[{"role":"user","content":"private prompt"}],"stream":stream})
}
async fn mock(app: Router) -> (String, tokio::task::JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!(
        "http://{}/v1/chat/completions",
        listener.local_addr().unwrap()
    );
    let task = tokio::spawn(async move {
        axum::serve(listener, app).await.unwrap();
    });
    (url, task)
}
async fn settled(admission: &FakeAdmission) {
    tokio::time::timeout(Duration::from_secs(2), async {
        while admission.released.load(Ordering::SeqCst)
            + admission.quarantined.load(Ordering::SeqCst)
            == 0
        {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn unauthorized_models_and_priority_fields_never_acquire_or_dispatch() {
    let admission = Arc::new(FakeAdmission::default());
    let app = configured(
        "http://127.0.0.1:9/v1/chat/completions".into(),
        admission.clone(),
    );
    assert_eq!(
        app.clone()
            .oneshot(request("bad", message(true)))
            .await
            .unwrap()
            .status(),
        StatusCode::UNAUTHORIZED
    );
    let mut disallowed = message(true);
    disallowed["model"] = json!("other-model");
    assert_eq!(
        app.clone()
            .oneshot(request(INTERACTIVE, disallowed))
            .await
            .unwrap()
            .status(),
        StatusCode::BAD_REQUEST
    );
    let mut priority = message(true);
    priority["priority"] = json!("interactive");
    assert_eq!(
        app.clone()
            .oneshot(request(BACKGROUND, priority))
            .await
            .unwrap()
            .status(),
        StatusCode::BAD_REQUEST
    );
    let unauthenticated = Request::builder()
        .uri("/v1/models")
        .body(Body::empty())
        .unwrap();
    assert_eq!(
        app.clone().oneshot(unauthenticated).await.unwrap().status(),
        StatusCode::UNAUTHORIZED
    );
    let models = Request::builder()
        .uri("/v1/models")
        .header(header::AUTHORIZATION, format!("Bearer {BACKGROUND}"))
        .body(Body::empty())
        .unwrap();
    let response = app.oneshot(models).await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let bytes = to_bytes(response.into_body(), BODY_LIMIT).await.unwrap();
    assert_eq!(
        serde_json::from_slice::<Value>(&bytes).unwrap()["data"][0]["id"],
        MODEL
    );
    assert_eq!(admission.acquired.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn successful_stream_uses_server_key_and_authenticated_background_class() {
    let seen = Arc::new(Mutex::new(None));
    let captured = seen.clone();
    let upstream = Router::new().route("/v1/chat/completions", post(move |headers: axum::http::HeaderMap, Json(body): Json<Value>| {
        let captured = captured.clone(); async move {
            *captured.lock().unwrap() = Some((headers, body));
            ([(header::CONTENT_TYPE, "text/event-stream; charset=utf-8")], "data: {\"choices\":[{\"delta\":{\"content\":\"answer\"}}]}\n\ndata: [DONE]\n\n")
        }
    }));
    let (url, server) = mock(upstream).await;
    let admission = Arc::new(FakeAdmission::default());
    let response = configured(url, admission.clone())
        .oneshot(request(BACKGROUND, message(true)))
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(
        response.headers()[header::CONTENT_TYPE],
        "text/event-stream; charset=utf-8"
    );
    let bytes = to_bytes(response.into_body(), BODY_LIMIT).await.unwrap();
    assert!(bytes.ends_with(b"data: [DONE]\n\n"));
    settled(&admission).await;
    assert_eq!(admission.released.load(Ordering::SeqCst), 1);
    assert_eq!(admission.quarantined.load(Ordering::SeqCst), 0);
    assert!(admission.background.load(Ordering::SeqCst));
    let seen = seen.lock().unwrap();
    let (headers, body) = seen.as_ref().unwrap();
    assert_eq!(
        headers[header::AUTHORIZATION],
        "Bearer server-side-upstream-key"
    );
    assert!(!headers.contains_key("x-priority"));
    assert!(!headers.contains_key("x-upstream-url"));
    assert_eq!(body["messages"][0]["content"], "private prompt");
    server.abort();
}

#[tokio::test]
async fn browser_disconnect_keeps_permit_until_upstream_done_and_drains() {
    let (finish_tx, finish_rx) = tokio::sync::oneshot::channel();
    let finish = Arc::new(Mutex::new(Some(finish_rx)));
    let upstream = Router::new().route(
        "/v1/chat/completions",
        post(move || {
            let finish = finish.lock().unwrap().take().unwrap();
            async move {
                let (tx, rx) = mpsc::channel(2);
                tokio::spawn(async move {
                    tx.send(Bytes::from_static(b"data: {\"choices\":[]}\n\n"))
                        .await
                        .unwrap();
                    let _ = finish.await;
                    tx.send(Bytes::from_static(b"data: [DONE]\n\n"))
                        .await
                        .unwrap();
                });
                (
                    [(header::CONTENT_TYPE, "text/event-stream")],
                    Body::from_stream(ReceiverStream::new(rx).map(Ok::<_, Infallible>)),
                )
            }
        }),
    );
    let (url, server) = mock(upstream).await;
    let admission = Arc::new(FakeAdmission::default());
    let response = configured(url, admission.clone())
        .oneshot(request(INTERACTIVE, message(true)))
        .await
        .unwrap();
    drop(response); // browser closes before the model's confirmed completion
    tokio::time::sleep(Duration::from_millis(30)).await;
    assert_eq!(admission.released.load(Ordering::SeqCst), 0);
    assert_eq!(admission.quarantined.load(Ordering::SeqCst), 0);
    finish_tx.send(()).unwrap();
    settled(&admission).await;
    assert_eq!(admission.released.load(Ordering::SeqCst), 1);
    assert_eq!(admission.quarantined.load(Ordering::SeqCst), 0);
    server.abort();
}

#[tokio::test]
async fn missing_done_and_upstream_internal_error_quarantine_but_explicit_rejection_releases() {
    for (status, text, releases) in [
        (StatusCode::OK, "data: {\"choices\":[]}\n\n", false),
        (
            StatusCode::INTERNAL_SERVER_ERROR,
            "private backend details",
            false,
        ),
        (
            StatusCode::TOO_MANY_REQUESTS,
            "private backend details",
            true,
        ),
    ] {
        let upstream =
            Router::new().route(
                "/v1/chat/completions",
                post(move || async move {
                    (status, [(header::CONTENT_TYPE, "text/event-stream")], text)
                }),
            );
        let (url, server) = mock(upstream).await;
        let admission = Arc::new(FakeAdmission::default());
        let response = configured(url, admission.clone())
            .oneshot(request(INTERACTIVE, message(true)))
            .await
            .unwrap();
        let bytes = to_bytes(response.into_body(), BODY_LIMIT).await.unwrap();
        assert!(!String::from_utf8_lossy(&bytes).contains("private backend details"));
        settled(&admission).await;
        assert_eq!(
            admission.released.load(Ordering::SeqCst),
            usize::from(releases)
        );
        assert_eq!(
            admission.quarantined.load(Ordering::SeqCst),
            usize::from(!releases)
        );
        server.abort();
    }
}

#[tokio::test]
async fn transport_failure_quarantines_without_automatic_retry() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!(
        "http://{}/v1/chat/completions",
        listener.local_addr().unwrap()
    );
    drop(listener);
    let admission = Arc::new(FakeAdmission::default());
    let response = configured(url, admission.clone())
        .oneshot(request(INTERACTIVE, message(true)))
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::BAD_GATEWAY);
    settled(&admission).await;
    assert_eq!(admission.acquired.load(Ordering::SeqCst), 1);
    assert_eq!(admission.released.load(Ordering::SeqCst), 0);
    assert_eq!(admission.quarantined.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn admission_wait_and_request_size_are_bounded() {
    let admission = Arc::new(FakeAdmission::default());
    admission.deny.store(true, Ordering::SeqCst);
    let app = configured(
        "http://127.0.0.1:9/v1/chat/completions".into(),
        admission.clone(),
    );
    let start = Instant::now();
    let response = app
        .clone()
        .oneshot(request(BACKGROUND, message(true)))
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::TOO_MANY_REQUESTS);
    assert!(start.elapsed() < Duration::from_secs(1));
    let huge = Request::builder()
        .method("POST")
        .uri("/v1/chat/completions")
        .header(header::AUTHORIZATION, format!("Bearer {INTERACTIVE}"))
        .header(header::CONTENT_TYPE, "application/json")
        .body(Body::from(vec![b' '; BODY_LIMIT + 1]))
        .unwrap();
    assert_eq!(
        app.oneshot(huge).await.unwrap().status(),
        StatusCode::PAYLOAD_TOO_LARGE
    );
    assert_eq!(admission.released.load(Ordering::SeqCst), 0);
}

#[test]
fn marker_handles_split_done_crlf_and_rejects_error_or_trailing_data() {
    let mut marker = CompletionMarker::default();
    marker.feed(b"data: [DO");
    marker.feed(b"NE]\r\n\r\n");
    assert!(marker.done && !marker.invalid && marker.pending.is_empty());
    marker.feed(b"data: {}\n");
    assert!(marker.invalid);
    let mut marker = CompletionMarker::default();
    marker.feed(b"data: {\"error\":\"failed\"}\n\ndata: [DONE]\n\n");
    assert!(marker.invalid);
    assert!(complete_json(br#"{"choices":[{"finish_reason":"stop"}]}"#));
    assert!(!complete_json(br#"{"choices":[{"finish_reason":null}]}"#));
}

#[tokio::test]
async fn complete_nonstream_response_releases_and_truncated_stream_quarantines() {
    let upstream = Router::new().route(
        "/v1/chat/completions",
        post(|| async {
            Json(json!({"choices":[{"message":{"content":"answer"},"finish_reason":"stop"}]}))
        }),
    );
    let (url, server) = mock(upstream).await;
    let admission = Arc::new(FakeAdmission::default());
    let response = configured(url, admission.clone())
        .oneshot(request(INTERACTIVE, message(false)))
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let body = to_bytes(response.into_body(), BODY_LIMIT).await.unwrap();
    assert!(complete_json(&body));
    settled(&admission).await;
    assert_eq!(admission.released.load(Ordering::SeqCst), 1);
    server.abort();

    let upstream = Router::new().route(
        "/v1/chat/completions",
        post(|| async {
            let (sender, receiver) = mpsc::channel(2);
            tokio::spawn(async move {
                sender
                    .send(Ok::<_, std::io::Error>(Bytes::from_static(
                        b"data: [DONE]\n\n",
                    )))
                    .await
                    .unwrap();
                tokio::time::sleep(Duration::from_millis(20)).await;
                let _ = sender
                    .send(Err(std::io::Error::other("mock transport failure")))
                    .await;
            });
            (
                [(header::CONTENT_TYPE, "text/event-stream")],
                Body::from_stream(ReceiverStream::new(receiver)),
            )
        }),
    );
    let (url, server) = mock(upstream).await;
    let admission = Arc::new(FakeAdmission::default());
    let response = configured(url, admission.clone())
        .oneshot(request(INTERACTIVE, message(true)))
        .await
        .unwrap();
    let _ = to_bytes(response.into_body(), BODY_LIMIT).await;
    settled(&admission).await;
    assert_eq!(admission.released.load(Ordering::SeqCst), 0);
    assert_eq!(admission.quarantined.load(Ordering::SeqCst), 1);
    server.abort();
}
