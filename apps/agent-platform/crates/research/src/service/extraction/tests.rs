//! Isolated PostgreSQL and mocked A2A extraction integration coverage.
use super::*;
use agent_core::{NewRun, Profile, RunKind};
use axum::{body::Bytes, extract::OriginalUri};
use prost::Message;
use std::{
    collections::HashMap,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
};
use tokio::{net::TcpListener, task::JoinHandle};

const PASSAGE: &str =
    "In Ontario in 2025, hardware costs CAD 499; installation and permits are excluded.";
const TOKEN: &str = "local-extraction-activity-test-token";
fn passage_id() -> String {
    format!("pass_{}", "a".repeat(64))
}
fn output() -> Value {
    json!({"claims":[{"id":"hardware","statement":PASSAGE,"supports":[{"passage_id":passage_id(),"quote":PASSAGE}]}],"estimates":[],"limitations":["Canadian hardware quote only; not a Colorado installed USD cost."],"unresolved":["A Colorado installation price has not been retrieved."]})
}
fn framed(message: impl Message) -> Vec<u8> {
    let bytes = message.encode_to_vec();
    let mut result = vec![0];
    result.extend_from_slice(&(bytes.len() as u32).to_be_bytes());
    result.extend(bytes);
    let trailers = b"grpc-status: 0\r\n";
    result.push(128);
    result.extend_from_slice(&(trailers.len() as u32).to_be_bytes());
    result.extend(trailers);
    result
}
#[derive(Default)]
struct AgentMock {
    sends: AtomicUsize,
    hold: AtomicBool,
    sessions: Mutex<HashMap<String, String>>,
    tasks: Mutex<HashMap<String, a2a::Task>>,
    output: Mutex<Value>,
}
async fn agent_rpc(
    State(mock): State<Arc<AgentMock>>,
    OriginalUri(uri): OriginalUri,
    bytes: Bytes,
) -> impl IntoResponse {
    let message = &bytes[5..];
    let body = match uri.path() {
        "/kagent.api.v1.SessionService/CreateSession" => {
            let request = session::CreateSessionRequest::decode(message).unwrap();
            let mut sessions = mock.sessions.lock().unwrap();
            let id = sessions
                .entry(request.request_id)
                .or_insert_with(|| Uuid::new_v4().to_string())
                .clone();
            framed(session::CreateSessionResponse {
                session: Some(session::Session {
                    id: id.clone(),
                    context_id: id,
                    agent: Some(session::AgentProvenance {
                        r#ref: request.agent,
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
            })
        }
        "/lf.a2a.v1.A2AService/SendMessage" => {
            let request = a2a::SendMessageRequest::decode(message).unwrap();
            let message = request.message.unwrap();
            mock.sends.fetch_add(1, Ordering::SeqCst);
            let task = a2a::Task {
                id: message.message_id,
                context_id: message.context_id,
                status: Some(a2a::TaskStatus {
                    state: 2,
                    ..Default::default()
                }),
                artifacts: vec![a2a::Artifact {
                    artifact_id: "extracted-claims".into(),
                    parts: vec![a2a::Part {
                        content: Some(a2a::part::Content::Text(
                            mock.output.lock().unwrap().to_string(),
                        )),
                        ..Default::default()
                    }],
                    ..Default::default()
                }],
                ..Default::default()
            };
            mock.tasks
                .lock()
                .unwrap()
                .insert(task.id.clone(), task.clone());
            framed(a2a::SendMessageResponse {
                payload: Some(a2a::send_message_response::Payload::Task(task)),
            })
        }
        "/lf.a2a.v1.A2AService/GetTask" => {
            let request = a2a::GetTaskRequest::decode(message).unwrap();
            let mut task = mock.tasks.lock().unwrap()[&request.id].clone();
            if !mock.hold.load(Ordering::SeqCst) {
                task.status.as_mut().unwrap().state = 3;
            }
            framed(task)
        }
        _ => panic!("unexpected extraction RPC: {}", uri.path()),
    };
    ([("content-type", "application/grpc-web+proto")], body)
}

struct Fixture {
    db: PgPool,
    endpoint: String,
    agent: Arc<AgentMock>,
    request: PhaseRequest,
    run: Run,
    source: Uuid,
    http: reqwest::Client,
    _token: tempfile::NamedTempFile,
    servers: Vec<JoinHandle<()>>,
}
impl Drop for Fixture {
    fn drop(&mut self) {
        for server in &self.servers {
            server.abort();
        }
    }
}
impl Fixture {
    async fn new(passages: bool) -> Self {
        let db = sqlx::postgres::PgPoolOptions::new()
            .max_connections(1)
            .connect(&std::env::var("DATABASE_URL").unwrap())
            .await
            .unwrap();
        let schema = format!("extraction_{}", Uuid::new_v4().simple());
        sqlx::query(&format!("CREATE SCHEMA {schema}"))
            .execute(&db)
            .await
            .unwrap();
        sqlx::query(&format!("SET search_path TO {schema}"))
            .execute(&db)
            .await
            .unwrap();
        for sql in [
            include_str!("../../../../../migrations/0001_platform.sql"),
            include_str!("../../../../../migrations/0002_executor.sql"),
            include_str!("../../../../../migrations/0004_research_service.sql"),
            include_str!("../../../../../migrations/0010_research_finalize.sql"),
            include_str!("../../../../../migrations/0011_dispatch_recovery.sql"),
            include_str!("../../../../../migrations/0012_research_clarifications.sql"),
            include_str!("../../../../../migrations/0013_research_search_budget.sql"),
            include_str!("../../../../../migrations/0014_operation_timing.sql"),
            include_str!("../../../../../migrations/0015_incremental_evidence.sql"),
            include_str!("../../../../../migrations/0016_adaptive_research.sql"),
            include_str!("../../../../../migrations/0017_terminal_observation.sql"),
            include_str!("../../../../../migrations/0018_evidence_extraction.sql"),
        ] {
            sqlx::raw_sql(sql).execute(&db).await.unwrap();
        }
        let agent = Arc::new(AgentMock::default());
        *agent.output.lock().unwrap() = output();
        let agent_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let agent_address = agent_listener.local_addr().unwrap();
        let agent_router = Router::new()
            .route("/{*rpc}", post(agent_rpc))
            .with_state(agent.clone());
        let agent_server = tokio::spawn(async move {
            axum::serve(agent_listener, agent_router).await.unwrap();
        });
        let token = tempfile::NamedTempFile::new().unwrap();
        std::fs::write(token.path(), "local-kagent-token").unwrap();
        let client = agent_kagent::Client::new(agent_kagent::Config {
            endpoint: format!("http://{agent_address}"),
            token_path: token.path().into(),
            ca_cert_path: None,
            request_timeout: Duration::from_secs(2),
        })
        .unwrap();
        let role = |name: &str| session::ResourceReference {
            namespace: "agents".into(),
            name: name.into(),
        };
        let service = Service::new(
            db.clone(),
            Executor::new(db.clone(), client),
            Roles {
                plan: role("planner"),
                research: role("researcher"),
                draft: role("writer"),
                review: role("reviewer"),
            },
            TOKEN,
            true,
        )
        .unwrap()
        .with_incremental_extract_role(role("extractor"))
        .unwrap();
        let mut run = Run::new(NewRun {
            kind: RunKind::Research,
            brief: "Compare installed costs without inventing missing quantities".into(),
            profile: Profile {
                fanout: 4,
                budget_seconds: 7200,
                review_cycles: 3,
            },
            incremental: true,
            noninteractive: false,
        })
        .unwrap();
        run.apply(Command::Start).unwrap();
        let id = Uuid::new_v4();
        sqlx::query("INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,'fixture',$2,$3,$4)")
            .bind(id).bind(id.to_string()).bind(json!(run.request)).bind(json!(run)).execute(&db).await.unwrap();
        let mut request = super::super::tests::request();
        request.run_id = id.to_string();
        request.phase = Phase::Research;
        request.brief.instructions = run.instructions.clone();
        request.brief.revision = 1;
        request.findings.clear();
        request.feedback.clear();
        request.incremental = true;
        request.adaptive_research = true;
        request.scoped_planning = true;
        request.extraction_recovery = true;
        request.evidence_refs = true;
        request.work = Some(serde_json::from_value(json!({"id":"costs","task":"Cost observations","scope":"Copied price evidence","exclusions":[],"depends_on":[],"effort":"quick","stop_when":"One useful qualified quote"})).unwrap());
        request.task = Some(request.work.as_ref().unwrap().task.clone());
        let source = Uuid::new_v4();
        let source_key = format!("source-{source}");
        let step = format!("phase-{:x}", Sha256::digest(source_key.as_bytes()));
        sqlx::query("INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256,instruction_revision,started_at,terminal_observed_at) VALUES($1,$2,$3,$4,$5,'completed','agents','researcher',$6,1,now()-interval '601 seconds',now())")
            .bind(source).bind(id).bind(step).bind(format!("session-{source}")).bind(format!("message-{source}")).bind(vec![0_u8;32]).execute(&db).await.unwrap();
        sqlx::query(
            "INSERT INTO research_phase_receipts(run_id,idempotency_key,request) VALUES($1,$2,$3)",
        )
        .bind(id)
        .bind(source_key)
        .bind(json!(request))
        .execute(&db)
        .await
        .unwrap();
        sqlx::query("INSERT INTO research_packet_budgets(run_id,revision,cycle,packet_id,search_limit,turn_limit,turns_used,token_limit,tokens_reserved) VALUES($1,1,1,'costs',8,48,2,1000000,2000)")
            .bind(id).execute(&db).await.unwrap();
        sqlx::query("INSERT INTO research_packet_operations VALUES($1,$2,1,1,'costs',0,0)")
            .bind(source)
            .bind(id)
            .execute(&db)
            .await
            .unwrap();
        if passages {
            sqlx::query("INSERT INTO research_passages VALUES($1,$2,$3,now())")
                .bind(source).bind(passage_id()).bind(json!({"passage_id":passage_id(),"source_url":"https://example.test/copied","untrusted_source_text":PASSAGE})).execute(&db).await.unwrap();
        }
        request.phase = Phase::Extract;
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("http://{}/activities", listener.local_addr().unwrap());
        let router = service.clone().router();
        let server = tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        Self {
            db,
            endpoint,
            agent,
            request,
            run,
            source,
            http: reqwest::Client::new(),
            _token: token,
            servers: vec![agent_server, server],
        }
    }
    async fn call(&self, key: &str) -> (StatusCode, Value) {
        let response = self
            .http
            .post(&self.endpoint)
            .bearer_auth(TOKEN)
            .header("idempotency-key", key)
            .json(&self.request)
            .send()
            .await
            .unwrap();
        (response.status(), response.json().await.unwrap())
    }
    async fn charges(&self) -> (i32, i64) {
        sqlx::query_as(
            "SELECT turns_used,tokens_reserved FROM research_packet_budgets WHERE run_id=$1",
        )
        .bind(Uuid::parse_str(&self.request.run_id).unwrap())
        .fetch_one(&self.db)
        .await
        .unwrap()
    }
    async fn extraction_count(&self) -> i64 {
        sqlx::query_scalar("SELECT count(*) FROM research_extractions")
            .fetch_one(&self.db)
            .await
            .unwrap()
    }
    async fn wait_for_send(&self) {
        tokio::time::timeout(Duration::from_secs(5), async {
            while self.agent.sends.load(Ordering::SeqCst) == 0 {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
    }
}

#[tokio::test]
#[ignore = "requires an isolated PostgreSQL database in DATABASE_URL"]
async fn extraction_activity_is_durable_scoped_and_preserves_qualifiers() {
    let f = Fixture::new(true).await;
    let source_started: String =
        sqlx::query_scalar("SELECT started_at::text FROM agent_operations WHERE id=$1")
            .bind(f.source)
            .fetch_one(&f.db)
            .await
            .unwrap();
    let (code, first) = f.call("extract").await;
    assert_eq!(code, StatusCode::OK);
    assert_eq!(first["stop_reason"], "retained_passages_extracted");
    assert_eq!(f.call("extract").await, (StatusCode::OK, first.clone()));
    // Even a distinct activity identity reconciles the same durable extraction.
    assert_eq!(
        f.call("retry-after-restart").await,
        (StatusCode::OK, first.clone())
    );
    assert_eq!(f.agent.sends.load(Ordering::SeqCst), 1);
    assert_eq!(f.extraction_count().await, 1);
    let extraction = sqlx::query("SELECT operation_id,source_operation_id,input,input_digest,reserved_input_tokens,reserved_output_tokens,reserved_tokens FROM research_extractions")
        .fetch_one(&f.db).await.unwrap();
    let operation: Uuid = extraction.get("operation_id");
    assert_ne!(operation, f.source);
    assert_eq!(extraction.get::<Uuid, _>("source_operation_id"), f.source);
    let input: Value = extraction.get("input");
    assert_eq!(input["passages"][0]["untrusted_source_text"], PASSAGE);
    assert_eq!(
        extraction.get::<String, _>("input_digest"),
        format!("{:x}", Sha256::digest(input.to_string().as_bytes()))
    );
    let reserved = extraction.get::<i64, _>("reserved_tokens");
    assert_eq!(
        reserved,
        extraction.get::<i64, _>("reserved_input_tokens")
            + extraction.get::<i64, _>("reserved_output_tokens")
    );
    assert_eq!(f.charges().await, (3, 2000 + reserved));
    let content: Value = sqlx::query_scalar("SELECT content FROM research_checkpoints WHERE extraction_operation_id=$1 AND operation_id=$2")
        .bind(operation).bind(f.source).fetch_one(&f.db).await.unwrap();
    assert_eq!(content["claims"], output()["claims"]);
    assert_eq!(content["limitations"][0], output()["limitations"][0]);
    assert!(
        content["limitations"][1]
            .as_str()
            .unwrap()
            .contains("original task remains incomplete")
    );
    assert_eq!(content["unresolved"], output()["unresolved"]);
    assert!(content.get("cost_calculation").is_none());
    let times: (bool, bool) = sqlx::query_as("SELECT started_at IS NOT NULL,terminal_observed_at IS NOT NULL FROM agent_operations WHERE id=$1")
        .bind(operation).fetch_one(&f.db).await.unwrap();
    assert_eq!(times, (true, true));
    let original_started: String =
        sqlx::query_scalar("SELECT started_at::text FROM agent_operations WHERE id=$1")
            .bind(f.source)
            .fetch_one(&f.db)
            .await
            .unwrap();
    assert_eq!(source_started, original_started);
    let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder=$1 OR holder=$2")
        .bind(f.source)
        .bind(operation)
        .fetch_one(&f.db)
        .await
        .unwrap();
    assert_eq!(held, 0);
    let slices: i64 = sqlx::query_scalar("SELECT count(*) FROM research_packet_operations")
        .fetch_one(&f.db)
        .await
        .unwrap();
    assert_eq!(slices, 1, "extraction must not fabricate a research slice");
    let receipts: i64 = sqlx::query_scalar("SELECT count(*) FROM research_phase_receipts WHERE request->>'phase'='extract' AND response IS NOT NULL")
        .fetch_one(&f.db).await.unwrap();
    assert_eq!(receipts, 2);
}

#[tokio::test]
#[ignore = "requires an isolated PostgreSQL database in DATABASE_URL"]
async fn extraction_activity_requires_terminal_released_source_and_available_inputs() {
    let f = Fixture::new(true).await;
    sqlx::query("UPDATE agent_operations SET status='running' WHERE id=$1")
        .bind(f.source)
        .execute(&f.db)
        .await
        .unwrap();
    assert_eq!(f.call("extract").await.0, StatusCode::SERVICE_UNAVAILABLE);
    sqlx::query("UPDATE agent_operations SET status='completed' WHERE id=$1")
        .bind(f.source)
        .execute(&f.db)
        .await
        .unwrap();
    let permit = agent_store::acquire(
        &f.db,
        agent_store::Pool::A2a,
        agent_store::Class::Background,
        f.source,
        3600,
    )
    .await
    .unwrap()
    .unwrap();
    assert_eq!(f.call("extract").await.0, StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(f.agent.sends.load(Ordering::SeqCst), 0);
    assert_eq!(f.extraction_count().await, 0);
    assert_eq!(f.charges().await, (2, 2000));
    agent_store::release(&f.db, &permit).await.unwrap();
    assert_eq!(f.call("extract").await.0, StatusCode::OK);

    let empty = Fixture::new(false).await;
    let (status, response) = empty.call("extract").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(response["stop_reason"], "no_retained_passages");
    assert_eq!(empty.extraction_count().await, 0);
    assert_eq!(empty.charges().await, (2, 2000));
    assert_eq!(empty.agent.sends.load(Ordering::SeqCst), 0);

    let budget = Fixture::new(true).await;
    sqlx::query("UPDATE research_packet_budgets SET turns_used=turn_limit")
        .execute(&budget.db)
        .await
        .unwrap();
    let (status, response) = budget.call("extract").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(response["stop_reason"], "retained_passages_extracted");
    assert_eq!(budget.extraction_count().await, 1);
    assert_eq!(budget.agent.sends.load(Ordering::SeqCst), 1);
    assert_eq!(budget.charges().await.0, 49);

    let exhausted = Fixture::new(true).await;
    sqlx::query("UPDATE research_packet_budgets SET token_limit=8000000,tokens_reserved=8000000")
        .execute(&exhausted.db)
        .await
        .unwrap();
    let (status, response) = exhausted.call("extract").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(response["stop_reason"], "extraction_budget_exhausted");
    assert_eq!(exhausted.extraction_count().await, 0);
    assert_eq!(exhausted.agent.sends.load(Ordering::SeqCst), 0);
}

#[tokio::test]
#[ignore = "requires an isolated PostgreSQL database in DATABASE_URL"]
async fn extraction_recovers_later_passages_without_repeating_checkpointed_passages() {
    let f = Fixture::new(true).await;
    let earlier_id = format!("pass_{}", "b".repeat(64));
    let earlier = "Earlier retrieved observation already saved.";
    sqlx::query("INSERT INTO research_passages VALUES($1,$2,$3,now())")
        .bind(f.source).bind(&earlier_id)
        .bind(json!({"passage_id":earlier_id,"source_url":"https://example.test/earlier","untrusted_source_text":earlier}))
        .execute(&f.db).await.unwrap();
    let original = Uuid::new_v4();
    let checkpoint = json!({"claims":[{"id":"earlier","statement":earlier,"supports":[{"passage_id":earlier_id,"quote":earlier}]}]});
    sqlx::query(
        "INSERT INTO research_checkpoints(id,operation_id,content,digest) VALUES($1,$2,$3,$4)",
    )
    .bind(original)
    .bind(f.source)
    .bind(checkpoint)
    .bind("b".repeat(64))
    .execute(&f.db)
    .await
    .unwrap();
    sqlx::query("UPDATE research_phase_receipts SET response=$1")
        .bind(json!({"slice_state":"blocked","stop_reason":"model_deadline","checkpoint":format!("checkpoint:{original}")}))
        .execute(&f.db).await.unwrap();
    let (status, response) = f.call("extract").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(response["stop_reason"], "retained_passages_extracted");
    let input: Value = sqlx::query_scalar("SELECT input FROM research_extractions")
        .fetch_one(&f.db)
        .await
        .unwrap();
    assert_eq!(input["passages"].as_array().unwrap().len(), 1);
    assert_eq!(input["passages"][0]["passage_id"], passage_id());
    assert_eq!(input["interruption"], "model_deadline");
    let recovered: Value = sqlx::query_scalar(
        "SELECT content FROM research_checkpoints WHERE extraction_operation_id IS NOT NULL",
    )
    .fetch_one(&f.db)
    .await
    .unwrap();
    assert!(
        recovered["limitations"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v.as_str().unwrap().contains("model_deadline"))
    );
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM research_checkpoints")
        .fetch_one(&f.db)
        .await
        .unwrap();
    assert_eq!(count, 2);

    let covered = Fixture::new(true).await;
    sqlx::query(
        "INSERT INTO research_checkpoints(id,operation_id,content,digest) VALUES($1,$2,$3,$4)",
    )
    .bind(Uuid::new_v4())
    .bind(covered.source)
    .bind(output())
    .bind("a".repeat(64))
    .execute(&covered.db)
    .await
    .unwrap();
    assert_eq!(
        covered.call("extract").await.1["stop_reason"],
        "checkpoint_already_retained"
    );
    assert_eq!(covered.agent.sends.load(Ordering::SeqCst), 0);
}

#[tokio::test]
#[ignore = "requires an isolated PostgreSQL database in DATABASE_URL"]
async fn extraction_activity_rejects_foreign_quotes_and_stale_fences() {
    for wrong in ["quote", "passage"] {
        let f = Fixture::new(true).await;
        let mut value = output();
        if wrong == "quote" {
            value["claims"][0]["supports"][0]["quote"] = json!("not present");
        } else {
            value["claims"][0]["supports"][0]["passage_id"] =
                json!(format!("pass_{}", "b".repeat(64)));
        }
        *f.agent.output.lock().unwrap() = value;
        let (status, response) = f.call("extract").await;
        assert_eq!(status, StatusCode::OK);
        assert_eq!(
            response["stop_reason"],
            if wrong == "quote" {
                "extraction_quote_validation_failed"
            } else {
                "extraction_output_invalid"
            }
        );
        let count: i64 = sqlx::query_scalar("SELECT count(*) FROM research_checkpoints")
            .fetch_one(&f.db)
            .await
            .unwrap();
        assert_eq!(count, 0);
    }
    for fence in ["revision", "cancel", "finalize"] {
        let f = Fixture::new(true).await;
        f.agent.hold.store(true, Ordering::SeqCst);
        let http = f.http.clone();
        let endpoint = f.endpoint.clone();
        let request = f.request.clone();
        let pending = tokio::spawn(async move {
            http.post(endpoint)
                .bearer_auth(TOKEN)
                .header("idempotency-key", "extract")
                .json(&request)
                .send()
                .await
                .unwrap()
        });
        f.wait_for_send().await;
        match fence {
            "revision" => {
                let mut run = f.run.clone();
                run.apply(Command::Instruct {
                    text: "Owner adds a comparison".into(),
                })
                .unwrap();
                sqlx::query("UPDATE runs SET state=$2 WHERE id=$1")
                    .bind(Uuid::parse_str(&f.request.run_id).unwrap())
                    .bind(json!(run))
                    .execute(&f.db)
                    .await
                    .unwrap();
            }
            "cancel" => {
                sqlx::query("INSERT INTO research_cancellations(run_id) VALUES($1)")
                    .bind(Uuid::parse_str(&f.request.run_id).unwrap())
                    .execute(&f.db)
                    .await
                    .unwrap();
            }
            _ => {
                sqlx::query(
                    "INSERT INTO research_finalizations(run_id,revision,cycle) VALUES($1,1,1)",
                )
                .bind(Uuid::parse_str(&f.request.run_id).unwrap())
                .execute(&f.db)
                .await
                .unwrap();
            }
        }
        f.agent.hold.store(false, Ordering::SeqCst);
        assert_eq!(pending.await.unwrap().status(), StatusCode::CONFLICT);
        let checkpoints: i64 = sqlx::query_scalar("SELECT count(*) FROM research_checkpoints")
            .fetch_one(&f.db)
            .await
            .unwrap();
        assert_eq!(
            checkpoints, 0,
            "a changed owner/finalization fence must reject late extraction"
        );
        assert_eq!(f.agent.sends.load(Ordering::SeqCst), 1);
        let held: i64 = sqlx::query_scalar("SELECT count(*) FROM permits WHERE holder IS NOT NULL")
            .fetch_one(&f.db)
            .await
            .unwrap();
        assert_eq!(
            held, 0,
            "permit released after mocked upstream confirms completion"
        );
    }
}
