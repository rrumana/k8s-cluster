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
    sqlx::raw_sql(include_str!(
        "../../../migrations/0011_dispatch_recovery.sql"
    ))
    .execute(&db)
    .await?;
    sqlx::raw_sql(include_str!(
        "../../../migrations/0014_operation_timing.sql"
    ))
    .execute(&db)
    .await?;
    sqlx::raw_sql(include_str!(
        "../../../migrations/0017_terminal_observation.sql"
    ))
    .execute(&db)
    .await?;
    let run_id = Uuid::new_v4();
    sqlx::query("INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,'test','key','{}','{}')").bind(run_id).execute(&db).await?;
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let address = listener.local_addr()?;
    let sent = Arc::new(AtomicUsize::new(0));
    let sent2 = sent.clone();
    let visible = Arc::new(AtomicBool::new(false));
    let delete_confirmed = Arc::new(AtomicBool::new(false));
    let delete_confirmed2 = delete_confirmed.clone();
    let accept_retry = Arc::new(AtomicBool::new(false));
    let accept_retry2 = accept_retry.clone();
    let completed = Arc::new(AtomicBool::new(false));
    let completed2 = completed.clone();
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
                if accept_retry2.load(Ordering::SeqCst) {
                    let body = frame(a2a::SendMessageResponse {
                        payload: Some(a2a::send_message_response::Payload::Task(a2a::Task {
                            id: "task-1".into(),
                            context_id: "session-1".into(),
                            ..Default::default()
                        })),
                    });
                    let response = format!(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/grpc-web+proto\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        body.len()
                    );
                    socket.write_all(response.as_bytes()).await.unwrap();
                    socket.write_all(&body).await.unwrap();
                }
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
            } else if header.starts_with("POST /kagent.api.v1.SessionService/DeleteSession ") {
                if !delete_confirmed2.load(Ordering::SeqCst) {
                    socket.write_all(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").await.unwrap();
                    continue;
                }
                frame(session::DeleteSessionResponse {
                    session: Some(session::Session {
                        id: "session-1".into(),
                        state: 6,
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
                        state: if completed2.load(Ordering::SeqCst) {
                            3
                        } else {
                            2
                        },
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
    let started: Option<String> = sqlx::query_scalar(
        "SELECT started_at::text FROM agent_operations WHERE run_id=$1 AND step_key=$2",
    )
    .bind(run_id)
    .bind(&request.step_key)
    .fetch_one(&db)
    .await?;
    assert!(started.is_some());
    assert_eq!(executor.execute(&request).await?, Progress::Uncertain);
    let observed_started: Option<String> = sqlx::query_scalar(
        "SELECT started_at::text FROM agent_operations WHERE run_id=$1 AND step_key=$2",
    )
    .bind(run_id)
    .bind(&request.step_key)
    .fetch_one(&db)
    .await?;
    assert_eq!(
        observed_started, started,
        "polling must not reset the dispatch start time"
    );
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
    // A lost response after acceptance can be retried only with the pinned
    // opening-message contract enabled, and must keep the original identity.
    let retry_request = Request {
        step_key: "retry-step".into(),
        ..request.clone()
    };
    let retry_executor = executor.clone().with_opening_message_retry();
    assert_eq!(
        retry_executor.execute(&retry_request).await?,
        Progress::Uncertain
    );
    let original_message = message_id.lock().unwrap().clone();
    let retry_id = retry_executor
        .operation_id(run_id, "retry-step")
        .await?
        .unwrap();
    let retry_started: Option<String> =
        sqlx::query_scalar("SELECT started_at::text FROM agent_operations WHERE id=$1")
            .bind(retry_id)
            .fetch_one(&db)
            .await?;
    let reason: Option<String> =
        sqlx::query_scalar("SELECT dispatch_reason FROM agent_operations WHERE id=$1")
            .bind(retry_id)
            .fetch_one(&db)
            .await?;
    assert!(reason.is_some());
    accept_retry.store(true, Ordering::SeqCst);
    // No unbounded hot loop: a retry before the interval makes no new send.
    let sent_before = sent.load(Ordering::SeqCst);
    visible.store(false, Ordering::SeqCst);
    assert_eq!(
        retry_executor.execute(&retry_request).await?,
        Progress::Uncertain
    );
    assert_eq!(sent.load(Ordering::SeqCst), sent_before);
    sqlx::query("UPDATE agent_operations SET updated_at=now()-interval '31 seconds' WHERE id=$1")
        .bind(retry_id)
        .execute(&db)
        .await?;
    assert_eq!(
        retry_executor.execute(&retry_request).await?,
        Progress::Running
    );
    assert_eq!(*message_id.lock().unwrap(), original_message);
    assert_eq!(sent.load(Ordering::SeqCst), sent_before + 1);
    let after_retry: Option<String> =
        sqlx::query_scalar("SELECT started_at::text FROM agent_operations WHERE id=$1")
            .bind(retry_id)
            .fetch_one(&db)
            .await?;
    assert_eq!(
        after_retry, retry_started,
        "retry must not replace the original start time"
    );
    // A concurrent cancellation prevents another taskless retry.
    let cancelled_request = Request {
        step_key: "cancelled-step".into(),
        ..request.clone()
    };
    accept_retry.store(false, Ordering::SeqCst);
    assert_eq!(
        retry_executor.execute(&cancelled_request).await?,
        Progress::Uncertain
    );
    let cancelled_id = retry_executor
        .operation_id(run_id, "cancelled-step")
        .await?
        .unwrap();
    assert_eq!(
        retry_executor.cancel(cancelled_id, &request.agent).await?,
        Progress::Uncertain
    );
    sqlx::query("UPDATE agent_operations SET updated_at=now()-interval '31 seconds' WHERE id=$1")
        .bind(cancelled_id)
        .execute(&db)
        .await?;
    let before_cancel_poll = sent.load(Ordering::SeqCst);
    assert_eq!(
        retry_executor.execute(&cancelled_request).await?,
        Progress::Uncertain
    );
    assert_eq!(sent.load(Ordering::SeqCst), before_cancel_poll);
    let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder=$1")
        .bind(cancelled_id)
        .fetch_one(&db)
        .await?;
    assert_eq!(held, 1, "an unconfirmed deletion must retain the permit");
    delete_confirmed.store(true, Ordering::SeqCst);
    sqlx::query("UPDATE agent_operations SET updated_at=now()-interval '31 seconds' WHERE id=$1")
        .bind(cancelled_id)
        .execute(&db)
        .await?;
    assert_eq!(
        retry_executor.execute(&cancelled_request).await?,
        Progress::Cancelled
    );
    let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder=$1")
        .bind(cancelled_id)
        .fetch_one(&db)
        .await?;
    assert_eq!(
        held, 0,
        "only a confirmed deleted session releases capacity"
    );
    // A completed task's terminal time must survive a much later cancellation
    // and repeated reconciliation; idle owner time is not model runtime.
    let finished = Request {
        step_key: "finished-step".into(),
        ..request.clone()
    };
    accept_retry.store(true, Ordering::SeqCst);
    assert_eq!(retry_executor.execute(&finished).await?, Progress::Running);
    let finished_id = retry_executor
        .operation_id(run_id, "finished-step")
        .await?
        .unwrap();
    completed.store(true, Ordering::SeqCst);
    assert_eq!(
        retry_executor.execute(&finished).await?,
        Progress::Completed
    );
    let before: (String, String, bool) = sqlx::query_as("SELECT terminal_observed_at::text,updated_at::text,cancel_requested FROM agent_operations WHERE id=$1")
        .bind(finished_id).fetch_one(&db).await?;
    tokio::time::sleep(Duration::from_millis(20)).await;
    assert_eq!(
        retry_executor.cancel(finished_id, &request.agent).await?,
        Progress::Completed
    );
    assert_eq!(
        retry_executor.execute(&finished).await?,
        Progress::Completed
    );
    let after: (String, String, bool) = sqlx::query_as("SELECT terminal_observed_at::text,updated_at::text,cancel_requested FROM agent_operations WHERE id=$1")
        .bind(finished_id).fetch_one(&db).await?;
    assert_eq!(before, after);
    assert!(!after.2);
    // Existing terminal rows have no trustworthy backfill; cancellation must
    // preserve their original nullable timestamp, update time and flag too.
    let legacy_id = Uuid::new_v4();
    sqlx::query("INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256,updated_at) VALUES($1,$2,'legacy-terminal','legacy-session','legacy-message','completed','agents','researcher-candidate',decode(repeat('00',32),'hex'),now()-interval '1 hour')")
        .bind(legacy_id).bind(run_id).execute(&db).await?;
    let legacy_before: String =
        sqlx::query_scalar("SELECT updated_at::text FROM agent_operations WHERE id=$1")
            .bind(legacy_id)
            .fetch_one(&db)
            .await?;
    assert_eq!(
        retry_executor.cancel(legacy_id, &request.agent).await?,
        Progress::Completed
    );
    let legacy: (Option<String>, String, bool) = sqlx::query_as("SELECT terminal_observed_at::text,updated_at::text,cancel_requested FROM agent_operations WHERE id=$1")
        .bind(legacy_id).fetch_one(&db).await?;
    assert_eq!(legacy, (None, legacy_before, false));
    assert!(
        sqlx::query("UPDATE agent_operations SET terminal_observed_at=now() WHERE id=$1")
            .bind(finished_id)
            .execute(&db)
            .await
            .is_err()
    );
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM permits WHERE holder=$1")
            .bind(finished_id)
            .fetch_one(&db)
            .await?,
        0
    );
    // Terminal observation and cancellation race through the same row lock.
    let racing = Request {
        step_key: "racing-step".into(),
        ..request.clone()
    };
    completed.store(false, Ordering::SeqCst);
    assert_eq!(retry_executor.execute(&racing).await?, Progress::Running);
    let racing_id = retry_executor
        .operation_id(run_id, "racing-step")
        .await?
        .unwrap();
    completed.store(true, Ordering::SeqCst);
    let (observed, cancelled) = tokio::join!(
        retry_executor.execute(&racing),
        retry_executor.cancel(racing_id, &request.agent)
    );
    observed?;
    cancelled?;
    let row = sqlx::query("SELECT status,terminal_observed_at IS NOT NULL AS observed FROM agent_operations WHERE id=$1").bind(racing_id).fetch_one(&db).await?;
    assert!(matches!(
        row.get::<String, _>("status").as_str(),
        "completed" | "cancelled"
    ));
    assert!(row.get::<bool, _>("observed"));
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM permits WHERE holder=$1")
            .bind(racing_id)
            .fetch_one(&db)
            .await?,
        0
    );
    let prepared_id = Uuid::new_v4();
    sqlx::query("INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256) VALUES($1,$2,'prepared-cancel','prepared-session','prepared-message','prepared','agents','researcher-candidate',decode(repeat('00',32),'hex'))")
        .bind(prepared_id).bind(run_id).execute(&db).await?;
    assert_eq!(
        retry_executor.cancel(prepared_id, &request.agent).await?,
        Progress::Cancelled
    );
    let prepared_time: String =
        sqlx::query_scalar("SELECT terminal_observed_at::text FROM agent_operations WHERE id=$1")
            .bind(prepared_id)
            .fetch_one(&db)
            .await?;
    assert_eq!(
        retry_executor.cancel(prepared_id, &request.agent).await?,
        Progress::Cancelled
    );
    assert_eq!(
        prepared_time,
        sqlx::query_scalar::<_, String>(
            "SELECT terminal_observed_at::text FROM agent_operations WHERE id=$1"
        )
        .bind(prepared_id)
        .fetch_one(&db)
        .await?
    );
    server.abort();
    sqlx::query("SET search_path TO public")
        .execute(&db)
        .await?;
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&db)
        .await?;
    Ok(())
}
