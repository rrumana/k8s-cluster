use super::*;
use prost::Message as ProtoMessage;
use std::sync::atomic::{AtomicBool, AtomicUsize};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpListener,
};

fn frame(message: impl ProtoMessage) -> Vec<u8> {
    let data = message.encode_to_vec();
    let mut out = vec![0];
    out.extend_from_slice(&(data.len() as u32).to_be_bytes());
    out.extend_from_slice(&data);
    let trailer = b"grpc-status: 0\r\n";
    out.push(128);
    out.extend_from_slice(&(trailer.len() as u32).to_be_bytes());
    out.extend_from_slice(trailer);
    out
}
#[tokio::test]
#[ignore = "requires isolated PostgreSQL in DATABASE_URL"]
async fn uncertain_send_reconciles_and_channel_remains_serialized() -> Result<(), WorkError> {
    let db = PgPoolOptions::new()
        .max_connections(2)
        .connect(&std::env::var("DATABASE_URL")?)
        .await?;
    // A dedicated database is supplied by the test runner, never a shared one.
    sqlx::raw_sql("CREATE TABLE permits(pool text,slot smallint,holder uuid,generation bigint NOT NULL DEFAULT 0,class text,deadline timestamptz,PRIMARY KEY(pool,slot)); INSERT INTO permits(pool,slot) SELECT 'a2a',generate_series(0,15);").execute(&db).await?;
    sqlx::raw_sql(include_str!("../../../migrations/0003_discord.sql"))
        .execute(&db)
        .await?;
    sqlx::raw_sql(include_str!(
        "../../../migrations/0007_discord_delivery.sql"
    ))
    .execute(&db)
    .await?;
    sqlx::raw_sql(include_str!("../../../migrations/0008_discord_context.sql"))
        .execute(&db)
        .await?;
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let addr = listener.local_addr()?;
    let sent = Arc::new(AtomicUsize::new(0));
    let server_sent = sent.clone();
    let visible = Arc::new(AtomicBool::new(false));
    let server_visible = visible.clone();
    let message_id = Arc::new(std::sync::Mutex::new(String::new()));
    let server_message = message_id.clone();
    let server = tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                break;
            };
            let mut request = Vec::new();
            loop {
                let mut b = [0u8; 4096];
                let n = socket.read(&mut b).await.unwrap();
                if n == 0 {
                    break;
                }
                request.extend_from_slice(&b[..n]);
                if let Some(end) = request.windows(4).position(|x| x == b"\r\n\r\n") {
                    let headers = String::from_utf8_lossy(&request[..end]);
                    let size = headers
                        .lines()
                        .find_map(|l| {
                            l.to_ascii_lowercase()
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
                server_sent.fetch_add(1, Ordering::SeqCst);
                let end = request.windows(4).position(|x| x == b"\r\n\r\n").unwrap();
                let sent_request = a2a::SendMessageRequest::decode(&request[end + 9..]).unwrap();
                *server_message.lock().unwrap() = sent_request.message.unwrap().message_id;
                continue; // Socket closes after receipt, making dispatch ambiguous.
            }
            let body = if header.starts_with("POST /kagent.api.v1.SessionService/CreateSession ") {
                frame(session::CreateSessionResponse {
                    session: Some(session::Session {
                        id: "session-1".into(),
                        context_id: "session-1".into(),
                        agent: Some(session::AgentProvenance {
                            r#ref: Some(session::ResourceReference {
                                namespace: "agents".into(),
                                name: "discord-agent".into(),
                            }),
                            ..Default::default()
                        }),
                        ..Default::default()
                    }),
                })
            } else if header.starts_with("POST /lf.a2a.v1.A2AService/ListTasks ") {
                let tasks = if server_visible.load(Ordering::SeqCst) {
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
                let metadata = a2a::PartMetadata {
                    fields: [(
                        "kagent.dev/a2a/thought".into(),
                        a2a::PartMetadataValue {
                            kind: Some(a2a::part_metadata_value::Kind::BoolValue(true)),
                        },
                    )]
                    .into_iter()
                    .collect(),
                };
                frame(a2a::Task {
                    id: "task-1".into(),
                    context_id: "session-1".into(),
                    history: vec![a2a::Message {
                        message_id: server_message.lock().unwrap().clone(),
                        context_id: "session-1".into(),
                        ..Default::default()
                    }],
                    status: Some(a2a::TaskStatus {
                        state: 3,
                        ..Default::default()
                    }),
                    artifacts: vec![
                        a2a::Artifact {
                            parts: vec![a2a::Part {
                                content: Some(a2a::part::Content::Text(
                                    "intermediate tool narration".into(),
                                )),
                                ..Default::default()
                            }],
                            ..Default::default()
                        },
                        a2a::Artifact {
                            parts: vec![
                                a2a::Part {
                                    content: Some(a2a::part::Content::Text(
                                        "private thought".into(),
                                    )),
                                    metadata: Some(metadata),
                                    ..Default::default()
                                },
                                a2a::Part {
                                    content: Some(a2a::part::Content::Text("final answer".into())),
                                    ..Default::default()
                                },
                            ],
                            ..Default::default()
                        },
                    ],
                })
            } else {
                panic!("unexpected endpoint")
            };
            socket.write_all(format!("HTTP/1.1 200 OK\r\nContent-Type: application/grpc-web+proto\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",body.len()).as_bytes()).await.unwrap();
            socket.write_all(&body).await.unwrap();
        }
    });
    let token = tempfile::NamedTempFile::new()?;
    std::fs::write(token.path(), "token")?;
    let client = AgentClient::new(AgentConfig {
        endpoint: format!("http://{addr}"),
        token_path: token.path().into(),
        ca_cert_path: None,
        request_timeout: Duration::from_secs(2),
    })?;
    let handler = Handler {
        access: Access::parse("2", "3", "5", "", "").unwrap(),
        bot_id: AtomicU64::new(0),
        context_revision: "community-v1".into(),
        db: db.clone(),
        agent: client,
        agent_ref: session::ResourceReference {
            namespace: "agents".into(),
            name: "discord-agent".into(),
        },
    };
    sqlx::query("INSERT INTO discord_sessions(channel_id,session_request_id,session_id) VALUES ('3','discord-session-3','old-session')").execute(&db).await?;
    assert_eq!(
        handler.session("3", "legacy").await?.as_deref(),
        Some("old-session")
    );
    assert!(handler.admit("100", "3", "conversation", "first").await?);
    assert!(!handler.admit("100", "3", "conversation", "first").await?);
    assert!(handler.admit("101", "3", "conversation", "second").await?);
    let first = handler.claim().await?.unwrap();
    assert_eq!(first.id, "100");
    handler
        .conversation(&first)
        .await
        .map_err(|_| "dispatch failed")?;
    assert_eq!(sent.load(Ordering::SeqCst), 1);
    let session_keys: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM discord_sessions WHERE channel_id IN ('3','3:community-v1')",
    )
    .fetch_one(&db)
    .await?;
    assert_eq!(session_keys, 2);
    assert!(handler.claim().await?.is_none());
    let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder IS NOT NULL")
        .fetch_one(&db)
        .await?;
    assert_eq!(held, 1);
    visible.store(true, Ordering::SeqCst);
    sqlx::query(
        "UPDATE discord_events SET lease_until=now()-interval '1 second' WHERE event_id='100'",
    )
    .execute(&db)
    .await?;
    let first = handler.claim().await?.unwrap();
    handler
        .conversation(&first)
        .await
        .map_err(|_| "reconcile failed")?;
    let row = sqlx::query(
        "SELECT status,reply_text,delivery_status FROM discord_events WHERE event_id='100'",
    )
    .fetch_one(&db)
    .await?;
    assert_eq!(row.get::<String, _>("status"), "completed");
    assert_eq!(row.get::<String, _>("reply_text"), "final answer");
    assert_eq!(row.get::<String, _>("delivery_status"), "ready");
    let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder IS NOT NULL")
        .fetch_one(&db)
        .await?;
    assert_eq!(held, 0);
    assert_eq!(sent.load(Ordering::SeqCst), 1);
    let delivery = handler.claim().await?.unwrap();
    assert_eq!(delivery.id, "100");
    sqlx::query("UPDATE discord_events SET delivery_status='sending',lease_until=now()-interval '1 second' WHERE event_id='100'").execute(&db).await?;
    let second = handler.claim().await?.unwrap();
    assert_eq!(second.id, "101");
    let delivery: String =
        sqlx::query_scalar("SELECT delivery_status FROM discord_events WHERE event_id='100'")
            .fetch_one(&db)
            .await?;
    assert_eq!(delivery, "uncertain");
    server.abort();
    Ok(())
}
