use agent_kagent::{Client, Config, a2a, session};
use agent_research::{Error, Executor, Progress, Request};
use prost::Message;
use sqlx::{Row, postgres::PgPoolOptions};
use std::{
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpListener,
};
use uuid::Uuid;

fn frame(message: impl Message) -> Vec<u8> {
    let bytes = message.encode_to_vec();
    let mut out = vec![0];
    out.extend_from_slice(&(bytes.len() as u32).to_be_bytes());
    out.extend_from_slice(&bytes);
    let trailers = b"grpc-status: 0\r\n";
    out.push(128);
    out.extend_from_slice(&(trailers.len() as u32).to_be_bytes());
    out.extend_from_slice(trailers);
    out
}

#[tokio::test]
#[ignore = "requires an isolated PostgreSQL database in DATABASE_URL"]
async fn ambiguous_send_is_never_reissued_or_released() -> Result<(), Box<dyn std::error::Error>> {
    let db = PgPoolOptions::new()
        .max_connections(1)
        .connect(&std::env::var("DATABASE_URL")?)
        .await?;
    let schema = format!("test_{}", Uuid::new_v4().simple());
    sqlx::query(&format!("CREATE SCHEMA {schema}"))
        .execute(&db)
        .await?;
    sqlx::query(&format!("SET search_path TO {schema}"))
        .execute(&db)
        .await?;
    sqlx::raw_sql(include_str!("../../../migrations/0001_platform.sql"))
        .execute(&db)
        .await?;
    sqlx::raw_sql(include_str!("../../../migrations/0002_executor.sql"))
        .execute(&db)
        .await?;
    let run_id = Uuid::new_v4();
    sqlx::query("INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,'test','key','{}','{}')").bind(run_id).execute(&db).await?;
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let address = listener.local_addr()?;
    let sent = Arc::new(AtomicUsize::new(0));
    let sent2 = sent.clone();
    let visible = Arc::new(AtomicBool::new(false));
    let visible2 = visible.clone();
    let message_id = Arc::new(Mutex::new(String::new()));
    let message_id2 = message_id.clone();
    let server = tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                break;
            };
            let mut request = Vec::new();
            loop {
                let mut bytes = [0u8; 4096];
                let n = socket.read(&mut bytes).await.unwrap();
                if n == 0 {
                    break;
                }
                request.extend_from_slice(&bytes[..n]);
                if let Some(end) = request.windows(4).position(|x| x == b"\r\n\r\n") {
                    let header = String::from_utf8_lossy(&request[..end]);
                    let size = header
                        .lines()
                        .find_map(|line| {
                            line.to_ascii_lowercase()
                                .strip_prefix("content-length:")
                                .and_then(|s| s.trim().parse::<usize>().ok())
                        })
                        .unwrap_or(0);
                    if request.len() >= end + 4 + size {
                        break;
                    }
                }
            }
            let header = String::from_utf8_lossy(&request);
            if header.starts_with("POST /lf.a2a.v1.A2AService/SendMessage ") {
                sent2.fetch_add(1, Ordering::SeqCst);
                let end = request.windows(4).position(|x| x == b"\r\n\r\n").unwrap();
                let body = &request[end + 9..];
                let sent_request = a2a::SendMessageRequest::decode(body).unwrap();
                *message_id2.lock().unwrap() = sent_request.message.unwrap().message_id;
                continue;
            }
            let body = if header.starts_with("POST /kagent.api.v1.SessionService/CreateSession ") {
                frame(session::CreateSessionResponse {
                    session: Some(session::Session {
                        id: "session-1".into(),
                        context_id: "session-1".into(),
                        agent: Some(session::AgentProvenance {
                            r#ref: Some(session::ResourceReference {
                                namespace: "agents".into(),
                                name: "researcher-candidate".into(),
                            }),
                            ..Default::default()
                        }),
                        ..Default::default()
                    }),
                })
            } else if header.starts_with("POST /lf.a2a.v1.A2AService/ListTasks ") {
                let tasks = if visible2.load(Ordering::SeqCst) {
                    vec![a2a::Task {
                        id: "task-1".into(),
                        context_id: "session-1".into(),
                        ..Default::default()
                    }]
                } else {
                    vec![]
                };
                frame(a2a::ListTasksResponse {
                    tasks,
                    ..Default::default()
                })
            } else if header.starts_with("POST /lf.a2a.v1.A2AService/GetTask ") {
                frame(a2a::Task {
                    id: "task-1".into(),
                    context_id: "session-1".into(),
                    history: vec![a2a::Message {
                        message_id: message_id2.lock().unwrap().clone(),
                        context_id: "session-1".into(),
                        ..Default::default()
                    }],
                    status: Some(a2a::TaskStatus {
                        state: 2,
                        ..Default::default()
                    }),
                    ..Default::default()
                })
            } else if header.starts_with("POST /lf.a2a.v1.A2AService/CancelTask ") {
                frame(a2a::Task {
                    id: "task-1".into(),
                    context_id: "session-1".into(),
                    status: Some(a2a::TaskStatus {
                        state: 5,
                        ..Default::default()
                    }),
                    ..Default::default()
                })
            } else {
                panic!("unexpected endpoint");
            };
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/grpc-web+proto\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            socket.write_all(response.as_bytes()).await.unwrap();
            socket.write_all(&body).await.unwrap();
        }
    });
    let file = tempfile::NamedTempFile::new()?;
    std::fs::write(file.path(), "test-token")?;
    let client = Client::new(Config {
        endpoint: format!("http://{address}"),
        token_path: file.path().into(),
        ca_cert_path: None,
        request_timeout: Duration::from_secs(2),
    })?;
    let executor = Executor::new(db.clone(), client);
    let request = Request {
        run_id,
        step_key: "step".into(),
        agent: session::ResourceReference {
            namespace: "agents".into(),
            name: "researcher-candidate".into(),
        },
        message: "evidence request".into(),
    };
    assert_eq!(executor.execute(&request).await?, Progress::Uncertain);
    assert_eq!(executor.execute(&request).await?, Progress::Uncertain);
    assert_eq!(sent.load(Ordering::SeqCst), 1);
    let row = sqlx::query("SELECT id,status FROM agent_operations")
        .fetch_one(&db)
        .await?;
    assert_eq!(row.get::<String, _>("status"), "uncertain");
    let id: Uuid = row.get("id");
    let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder=$1")
        .bind(id)
        .fetch_one(&db)
        .await?;
    assert_eq!(held, 1);
    assert_eq!(
        executor.cancel(id, &request.agent).await?,
        Progress::Uncertain
    );
    visible.store(true, Ordering::SeqCst);
    assert_eq!(executor.execute(&request).await?, Progress::Cancelled);
    let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder=$1")
        .bind(id)
        .fetch_one(&db)
        .await?;
    assert_eq!(held, 0);
    assert_eq!(sent.load(Ordering::SeqCst), 1);
    let mut changed = request.clone();
    changed.message.push('!');
    assert!(matches!(
        executor.execute(&changed).await,
        Err(Error::Conflict)
    ));
    server.abort();
    sqlx::query("SET search_path TO public")
        .execute(&db)
        .await?;
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&db)
        .await?;
    Ok(())
}
