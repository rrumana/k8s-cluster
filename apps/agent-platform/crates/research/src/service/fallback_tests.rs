use super::*;
use agent_core::{NewRun, Profile, RunKind};

#[tokio::test]
#[ignore = "requires isolated PostgreSQL DATABASE_URL"]
async fn sealed_fallback_publishes_original_draft_metadata() {
    let db = sqlx::postgres::PgPoolOptions::new()
        .max_connections(1)
        .connect(&std::env::var("DATABASE_URL").unwrap())
        .await
        .unwrap();
    let schema = format!("fallback_{}", Uuid::new_v4().simple());
    sqlx::query(&format!("CREATE SCHEMA {schema}"))
        .execute(&db)
        .await
        .unwrap();
    sqlx::query(&format!("SET search_path TO {schema}"))
        .execute(&db)
        .await
        .unwrap();
    for sql in [
        include_str!("../../../../migrations/0001_platform.sql"),
        include_str!("../../../../migrations/0002_executor.sql"),
        include_str!("../../../../migrations/0004_research_service.sql"),
        include_str!("../../../../migrations/0010_research_finalize.sql"),
        include_str!("../../../../migrations/0013_research_search_budget.sql"),
        include_str!("../../../../migrations/0014_operation_timing.sql"),
        include_str!("../../../../migrations/0015_incremental_evidence.sql"),
        include_str!("../../../../migrations/0016_adaptive_research.sql"),
        include_str!("../../../../migrations/0017_terminal_observation.sql"),
    ] {
        sqlx::raw_sql(sql).execute(&db).await.unwrap();
    }
    let agent = |name: &str| session::ResourceReference {
        namespace: "agents".into(),
        name: name.into(),
    };
    let client = agent_kagent::Client::new(agent_kagent::Config {
        endpoint: "http://127.0.0.1:1".into(),
        token_path: "/unused".into(),
        ca_cert_path: None,
        request_timeout: Duration::from_secs(1),
    })
    .unwrap();
    let service = Service::new(
        db.clone(),
        Executor::new(db.clone(), client),
        Roles {
            plan: agent("plan"),
            research: agent("research"),
            draft: agent("draft"),
            review: agent("review"),
        },
        &"x".repeat(32),
        true,
    )
    .unwrap();
    let run_id = Uuid::new_v4();
    let draft_id = Uuid::new_v4();
    let snapshot_id = Uuid::new_v4();
    let review_op = Uuid::new_v4();
    let mut run = Run::new(NewRun {
        kind: RunKind::Research,
        brief: "Compare sources".into(),
        profile: Profile::default(),
        noninteractive: false,
        incremental: true,
    })
    .unwrap();
    run.status = Status::Running;
    sqlx::query(
        "INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,'owner','one','{}',$2)",
    )
    .bind(run_id)
    .bind(json!(run))
    .execute(&db)
    .await
    .unwrap();
    let mut req = super::tests::request();
    req.run_id = run_id.to_string();
    req.phase = Phase::Publish;
    req.incremental = true;
    req.adaptive_research = true;
    req.evidence_refs = true;
    req.partial = true;
    req.cycle = 1;
    req.findings = vec![format!("checkpoint:{}", Uuid::new_v4())];
    req.gaps = vec!["Unfinished research".into()];
    req.feedback = vec!["Later review guidance".into()];
    req.proposals = vec!["later-proposal".into()];
    req.draft_id = Some(draft_id.to_string());
    req.base_digest = Some("a".repeat(64));
    req.snapshot_id = Some(snapshot_id.to_string());
    req.snapshot_digest = Some("b".repeat(64));
    let snapshot = json!({"brief":req.brief,"cycle":1,"findings":req.findings,"gaps":req.gaps});
    sqlx::query(
        "INSERT INTO research_snapshots(id,run_id,revision,content,digest) VALUES($1,$2,1,$3,$4)",
    )
    .bind(snapshot_id)
    .bind(run_id)
    .bind(snapshot)
    .bind("b".repeat(64))
    .execute(&db)
    .await
    .unwrap();
    let draft = json!({"markdown":"Partial evidence","brief":req.brief,"findings":req.findings,"critic_guidance":[],"partial":true,"gaps":req.gaps,"proposals":[],"snapshot_id":req.snapshot_id,"snapshot_digest":req.snapshot_digest,"answer_contract":req.answer_contract});
    sqlx::query("INSERT INTO research_artifacts(id,run_id,revision,kind,content,digest,test_only) VALUES($1,$2,1,'draft',$3,$4,true)").bind(draft_id).bind(run_id).bind(draft).bind("a".repeat(64)).execute(&db).await.unwrap();
    sqlx::query("INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256) VALUES($1,$2,'review','review-session','review-message','completed','agents','review',decode(repeat('00',32),'hex'))").bind(review_op).bind(run_id).execute(&db).await.unwrap();
    sqlx::query("INSERT INTO research_reviews(draft_id,review_operation_id,brief_hash,draft_digest,approved,feedback) VALUES($1,$2,$3,$4,true,'[]')").bind(draft_id).bind(review_op).bind(brief_hash(&req)).bind("a".repeat(64)).execute(&db).await.unwrap();
    // Normal publication must reject guidance/proposals that do not belong to its draft.
    let payload = json!(req);
    assert!(
        service
            .prepare(run_id, "normal", &req, &payload, "normal-step")
            .await
            .is_err()
    );
    let mut finalize = req.clone();
    finalize.phase = Phase::Finalize;
    finalize.fallback = true;
    let finalized = json!({"approved":true,"snapshot_id":req.snapshot_id,"snapshot_digest":req.snapshot_digest,"findings":req.findings,"gaps":req.gaps});
    sqlx::query("INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES($1,'fallback',$2,$3)").bind(run_id).bind(json!(finalize)).bind(finalized).execute(&db).await.unwrap();
    sqlx::query(
        "INSERT INTO research_snapshot_seals(run_id,revision,cycle,snapshot_id) VALUES($1,1,1,$2)",
    )
    .bind(run_id)
    .bind(snapshot_id)
    .execute(&db)
    .await
    .unwrap();
    let mut tx = db.begin().await.unwrap();
    assert!(
        Service::approved_fallback_binding(&mut tx, run_id, &req, draft_id, &"a".repeat(64))
            .await
            .unwrap()
    );
    assert!(
        !Service::approved_fallback_binding(&mut tx, run_id, &req, Uuid::new_v4(), &"a".repeat(64))
            .await
            .unwrap()
    );
    assert!(
        !Service::approved_fallback_binding(&mut tx, run_id, &req, draft_id, &"c".repeat(64))
            .await
            .unwrap()
    );
    let mut wrong = req.clone();
    wrong.snapshot_id = Some(Uuid::new_v4().to_string());
    assert!(
        !Service::approved_fallback_binding(&mut tx, run_id, &wrong, draft_id, &"a".repeat(64))
            .await
            .unwrap()
    );
    let mut wrong = req.clone();
    wrong.brief.revision = 2;
    assert!(
        !Service::approved_fallback_binding(&mut tx, run_id, &wrong, draft_id, &"a".repeat(64))
            .await
            .unwrap()
    );
    tx.rollback().await.unwrap();
    service
        .prepare(run_id, "publish", &req, &payload, "publish-step")
        .await
        .unwrap();
    let response = service
        .publish(run_id, "publish", &req, &payload)
        .await
        .unwrap();
    let report: Value = sqlx::query_scalar("SELECT content FROM research_artifacts WHERE id=$1")
        .bind(Uuid::parse_str(response.artifact_id.as_ref().unwrap()).unwrap())
        .fetch_one(&db)
        .await
        .unwrap();
    assert_eq!(report["critic_guidance"], json!([]));
    assert_eq!(report["proposals"], json!([]));
    assert_eq!(report["approved_digest"], "a".repeat(64));
    let stored: Value = sqlx::query_scalar(
        "SELECT request FROM research_phase_receipts WHERE run_id=$1 AND idempotency_key='publish'",
    )
    .bind(run_id)
    .fetch_one(&db)
    .await
    .unwrap();
    assert_eq!(stored, payload);
    sqlx::query("SET search_path TO public")
        .execute(&db)
        .await
        .unwrap();
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&db)
        .await
        .unwrap();
}
