use super::*;
use std::sync::{Arc, Mutex};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpListener,
    task::JoinHandle,
};

#[derive(Debug)]
struct Recorded {
    path: String,
    authorization: String,
    body: Vec<u8>,
}
struct Reply {
    body: Vec<u8>,
    delay: Duration,
}
fn reply<M: ProtoMessage>(value: &M) -> Reply {
    let mut body = encode_frame(0, &value.encode_to_vec());
    body.extend(encode_frame(128, b"grpc-status: 0\r\n"));
    Reply {
        body,
        delay: Duration::ZERO,
    }
}
async fn server(replies: Vec<Reply>) -> (String, Arc<Mutex<Vec<Recorded>>>, JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = format!("http://{}/", listener.local_addr().unwrap());
    let requests = Arc::new(Mutex::new(Vec::new()));
    let recorded = requests.clone();
    let task = tokio::spawn(async move {
        for reply in replies {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut bytes = Vec::new();
            let header_end = loop {
                let mut buf = [0; 4096];
                let count = socket.read(&mut buf).await.unwrap();
                assert!(count > 0);
                bytes.extend_from_slice(&buf[..count]);
                if let Some(pos) = bytes.windows(4).position(|p| p == b"\r\n\r\n") {
                    break pos + 4;
                }
            };
            let headers = String::from_utf8(bytes[..header_end].to_vec()).unwrap();
            let length: usize = headers
                .lines()
                .find_map(|line| {
                    let (name, value) = line.split_once(':')?;
                    name.eq_ignore_ascii_case("content-length")
                        .then(|| value.trim().parse().unwrap())
                })
                .unwrap();
            while bytes.len() < header_end + length {
                let mut buf = [0; 4096];
                let count = socket.read(&mut buf).await.unwrap();
                assert!(count > 0);
                bytes.extend_from_slice(&buf[..count]);
            }
            let authorization = headers
                .lines()
                .find_map(|line| {
                    let (name, value) = line.split_once(':')?;
                    name.eq_ignore_ascii_case("authorization")
                        .then(|| value.trim().to_owned())
                })
                .unwrap();
            recorded.lock().unwrap().push(Recorded {
                path: headers
                    .lines()
                    .next()
                    .unwrap()
                    .split_whitespace()
                    .nth(1)
                    .unwrap()
                    .into(),
                authorization,
                body: bytes[header_end..header_end + length].to_vec(),
            });
            tokio::time::sleep(reply.delay).await;
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/grpc-web+proto\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                reply.body.len()
            );
            let _ = socket.write_all(head.as_bytes()).await;
            let _ = socket.write_all(&reply.body).await;
        }
    });
    (endpoint, requests, task)
}
fn client(endpoint: String, token: &std::path::Path, timeout: Duration) -> Client {
    Client::new(Config {
        endpoint,
        token_path: token.into(),
        ca_cert_path: None,
        request_timeout: timeout,
    })
    .unwrap()
}
fn agent() -> session::ResourceReference {
    session::ResourceReference {
        namespace: "kagent".into(),
        name: "research-agent".into(),
    }
}
fn session_response() -> session::CreateSessionResponse {
    session::CreateSessionResponse {
        session: Some(session::Session {
            id: "session-1".into(),
            context_id: "session-1".into(),
            agent: Some(session::AgentProvenance {
                r#ref: Some(agent()),
                uid: "agent-uid".into(),
            }),
            ..Default::default()
        }),
    }
}
fn task() -> a2a::Task {
    a2a::Task {
        id: "task-1".into(),
        context_id: "session-1".into(),
        status: Some(a2a::TaskStatus {
            state: 2,
            message: None,
        }),
        ..Default::default()
    }
}
fn request<M: ProtoMessage + Default>(value: &Recorded) -> M {
    assert_eq!(value.body[0], 0);
    assert_eq!(
        u32::from_be_bytes(value.body[1..5].try_into().unwrap()) as usize,
        value.body.len() - 5
    );
    M::decode(&value.body[5..]).unwrap()
}

#[tokio::test]
async fn stable_create_request_id_and_projected_token_refresh() {
    let directory = tempfile::tempdir().unwrap();
    let token = directory.path().join("token");
    std::fs::write(&token, "projected-token-one\n").unwrap();
    let (endpoint, recorded, server) =
        server(vec![reply(&session_response()), reply(&session_response())]).await;
    let client = client(endpoint, &token, Duration::from_secs(2));
    assert!(matches!(
        client
            .create_session(agent(), "durable-operation-create", "isolated activity")
            .await
            .unwrap(),
        Outcome::Acknowledged(_)
    ));
    // Simulate Kubernetes' token symlink replacement by changing the file.
    std::fs::write(&token, "projected-token-two\n").unwrap();
    assert!(matches!(
        client
            .create_session(agent(), "durable-operation-create", "isolated activity")
            .await
            .unwrap(),
        Outcome::Acknowledged(_)
    ));
    server.await.unwrap();
    let calls = recorded.lock().unwrap();
    assert_eq!(calls.len(), 2);
    assert_eq!(calls[0].path, "/kagent.api.v1.SessionService/CreateSession");
    assert_eq!(calls[0].authorization, "Bearer projected-token-one");
    assert_eq!(calls[1].authorization, "Bearer projected-token-two");
    assert_eq!(calls[0].body, calls[1].body);
    let request: session::CreateSessionRequest = request(&calls[0]);
    assert_eq!(request.request_id, "durable-operation-create");
    assert_eq!(request.agent, Some(agent()));
}

#[tokio::test]
async fn uncertain_send_timeout_never_retries_or_changes_ids() {
    let directory = tempfile::tempdir().unwrap();
    let token = directory.path().join("token");
    std::fs::write(&token, "test-token").unwrap();
    let mut delayed = reply(&a2a::SendMessageResponse {
        payload: Some(a2a::send_message_response::Payload::Task(task())),
    });
    delayed.delay = Duration::from_millis(250);
    let (endpoint, recorded, server) = server(vec![delayed]).await;
    let client = client(endpoint, &token, Duration::from_millis(50));
    let outcome = client
        .send_message(&agent(), "session-1", "durable-message-1", "research this")
        .await
        .unwrap();
    assert_eq!(outcome, Outcome::Uncertain(Failure::Timeout));
    server.await.unwrap();
    let calls = recorded.lock().unwrap();
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].path, "/lf.a2a.v1.A2AService/SendMessage");
    let request: a2a::SendMessageRequest = request(&calls[0]);
    assert_eq!(request.tenant, "kagent/research-agent");
    let message = request.message.unwrap();
    assert_eq!(message.context_id, "session-1");
    assert_eq!(message.message_id, "durable-message-1");
    assert!(request.configuration.unwrap().return_immediately);
}

#[tokio::test]
async fn list_get_and_cancel_use_actual_service_and_isolated_context() {
    let directory = tempfile::tempdir().unwrap();
    let token = directory.path().join("token");
    std::fs::write(&token, "test-token").unwrap();
    let list = a2a::ListTasksResponse {
        tasks: vec![task()],
        next_page_token: "next-page".into(),
        page_size: 100,
        total_size: 101,
    };
    let (endpoint, recorded, server) =
        server(vec![reply(&list), reply(&task()), reply(&task())]).await;
    let client = client(endpoint, &token, Duration::from_secs(2));
    assert!(
        matches!(client.list_tasks(&agent(), "session-1", "current-page").await.unwrap(), Outcome::Acknowledged(value) if value.next_page_token == "next-page")
    );
    assert!(matches!(
        client
            .get_task(&agent(), "session-1", "task-1")
            .await
            .unwrap(),
        Outcome::Acknowledged(_)
    ));
    assert!(matches!(
        client
            .cancel_task(&agent(), "session-1", "task-1")
            .await
            .unwrap(),
        Outcome::Acknowledged(_)
    ));
    server.await.unwrap();
    let calls = recorded.lock().unwrap();
    assert_eq!(
        calls.iter().map(|c| c.path.as_str()).collect::<Vec<_>>(),
        [
            "/lf.a2a.v1.A2AService/ListTasks",
            "/lf.a2a.v1.A2AService/GetTask",
            "/lf.a2a.v1.A2AService/CancelTask"
        ]
    );
    let list_request: a2a::ListTasksRequest = request(&calls[0]);
    assert_eq!(list_request.context_id, "session-1");
    assert_eq!(list_request.page_token, "current-page");
    assert_eq!(list_request.history_length, None);
    assert_eq!(list_request.page_size, Some(100));
}

#[tokio::test]
async fn explicit_permission_rejection_differs_from_ambiguous_grpc_failure() {
    let directory = tempfile::tempdir().unwrap();
    let token = directory.path().join("token");
    std::fs::write(&token, "test-token").unwrap();
    let (endpoint, recorded, server) = server(vec![
        Reply {
            body: encode_frame(128, b"grpc-status: 14\r\n"),
            delay: Duration::ZERO,
        },
        Reply {
            body: encode_frame(128, b"grpc-status: 7\r\n"),
            delay: Duration::ZERO,
        },
    ])
    .await;
    let client = client(endpoint, &token, Duration::from_secs(2));
    assert_eq!(
        client
            .send_message(&agent(), "session-1", "message-1", "hello")
            .await
            .unwrap(),
        Outcome::Uncertain(Failure::Grpc(14))
    );
    assert_eq!(
        client
            .send_message(&agent(), "session-1", "message-2", "hello")
            .await
            .unwrap(),
        Outcome::Rejected(Failure::Grpc(7))
    );
    server.await.unwrap();
    assert_eq!(recorded.lock().unwrap().len(), 2);
}

#[test]
fn incomplete_or_duplicate_trailers_cannot_be_acknowledged() {
    let mut body = encode_frame(0, &task().encode_to_vec());
    assert_eq!(
        decode_unary::<a2a::Task>(&body),
        Err(Failure::InvalidResponse)
    );
    body.extend(encode_frame(128, b"grpc-status: 0\r\ngrpc-status: 0\r\n"));
    assert_eq!(
        decode_unary::<a2a::Task>(&body),
        Err(Failure::InvalidResponse)
    );
}

#[test]
fn production_tokens_cannot_be_sent_to_plaintext_or_redirected_configuration() {
    for endpoint in [
        "http://kagent-controller.kagent.svc:8083",
        "https://controller.example/api",
        "https://user:password@controller.example/",
    ] {
        assert!(
            Client::new(Config {
                endpoint: endpoint.into(),
                token_path: "unused".into(),
                ca_cert_path: None,
                request_timeout: Duration::from_secs(1)
            })
            .is_err()
        );
    }
}

#[tokio::test]
async fn oversized_message_is_rejected_before_network_send() {
    let directory = tempfile::tempdir().unwrap();
    let token = directory.path().join("token");
    std::fs::write(&token, "fixture").unwrap();
    let client = client("http://127.0.0.1:1".into(), &token, Duration::from_secs(1));
    let oversized = "x".repeat(super::MAX_AGENT_MESSAGE_BYTES + 1);
    assert!(matches!(
        client
            .send_message(&agent(), "session", "message", &oversized)
            .await,
        Err(super::Error::InvalidRequest(_))
    ));
}
