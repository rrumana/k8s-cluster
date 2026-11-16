use super::*;
use agent_core::{NewRun, Profile, RunKind};

#[tokio::test]
#[ignore = "requires isolated PostgreSQL DATABASE_URL"]
async fn blocked_findings_remain_evidence_but_do_not_complete_packets() {
    let db = sqlx::postgres::PgPoolOptions::new()
        .max_connections(1)
        .connect(&std::env::var("DATABASE_URL").unwrap())
        .await
        .unwrap();
    let schema = format!("completion_{}", Uuid::new_v4().simple());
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
    let mut run = Run::new(NewRun {
        kind: RunKind::Research,
        brief: "Compare sources".into(),
        profile: Profile::default(),
        noninteractive: false,
        incremental: true,
    })
    .unwrap();
    run.status = Status::Running;
    sqlx::query("INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,'owner','test','{}',$2)").bind(run_id).bind(json!(run)).execute(&db).await.unwrap();
    let mut req = super::tests::request();
    req.run_id = run_id.to_string();
    req.phase = Phase::Snapshot;
    req.incremental = true;
    req.scoped_planning = true;
    req.evidence_refs = true;
    req.cycle = 3;
    req.findings.clear();
    req.feedback.clear();
    for (cycle, packets) in [
        (
            1,
            json!([{"id":"same-id","task":"same task"},{"id":"finding-done","task":"finding done"},{"id":"checkpoint-done","task":"checkpoint done"}]),
        ),
        (
            2,
            json!([{"id":"same-id","task":"same task"},{"id":"other","task":"other task"}]),
        ),
    ] {
        let tasks: Vec<String> = packets
            .as_array()
            .unwrap()
            .iter()
            .map(|p| p["task"].as_str().unwrap().to_owned())
            .collect();
        sqlx::query("INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES($1,$2,$3,$4)").bind(run_id).bind(format!("plan-{cycle}")).bind(json!({"phase":"plan","brief":req.brief,"cycle":cycle})).bind(json!({"tasks":tasks,"work_packets":packets})).execute(&db).await.unwrap();
    }
    sqlx::query("INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES($1,'plan-3',$2,$3)")
        .bind(run_id).bind(json!({"phase":"plan","brief":req.brief,"cycle":3}))
        .bind(json!({"tasks":[],"edit_tasks":["Revise wording"]})).execute(&db).await.unwrap();
    // A stopped finding in cycle 1 and a completed finding in cycle 2 share
    // both a task label and packet ID; only the latter cycle is complete.
    let mut wrong_key_source = None;
    for (cycle, packet, task, slice, state, kind) in [
        (1, "same-id", "same task", 0, "blocked", "finding"),
        (1, "finding-done", "finding done", 0, "complete", "finding"),
        (
            1,
            "checkpoint-done",
            "checkpoint done",
            0,
            "blocked",
            "finding",
        ),
        (
            1,
            "checkpoint-done",
            "checkpoint done",
            1,
            "complete",
            "checkpoint",
        ),
        (2, "same-id", "same task", 0, "complete", "finding"),
        (2, "other", "other task", 0, "no_progress", "finding"),
    ] {
        let op = Uuid::new_v4();
        let key = format!("research-{cycle}-{packet}-{slice}");
        if packet == "other" {
            wrong_key_source = Some(op);
        }
        let step = format!("phase-{:x}", Sha256::digest(key.as_bytes()));
        sqlx::query("INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256) VALUES($1,$2,$3,$4,$5,'completed','agents','research',decode(repeat('00',32),'hex'))").bind(op).bind(run_id).bind(step).bind(format!("s-{op}")).bind(format!("m-{op}")).execute(&db).await.unwrap();
        sqlx::query("INSERT INTO research_packet_budgets(run_id,revision,cycle,packet_id,search_limit,turn_limit,token_limit) VALUES($1,1,$2,$3,8,24,1000000) ON CONFLICT DO NOTHING").bind(run_id).bind(cycle).bind(packet).execute(&db).await.unwrap();
        sqlx::query("INSERT INTO research_packet_operations(operation_id,run_id,revision,cycle,packet_id,slice) VALUES($1,$2,1,$3,$4,$5)").bind(op).bind(run_id).bind(cycle).bind(packet).bind(slice).execute(&db).await.unwrap();
        let evidence = if kind == "finding" {
            sqlx::query("INSERT INTO research_findings(operation_id,run_id,revision,cycle,task,finding) VALUES($1,$2,1,$3,$4,'{}')").bind(op).bind(run_id).bind(cycle as i16).bind(task).execute(&db).await.unwrap();
            json!({"finding":format!("finding:{op}"),"slice_state":state})
        } else {
            let cp = Uuid::new_v4();
            sqlx::query("INSERT INTO research_checkpoints(id,operation_id,content,digest) VALUES($1,$2,'{}',$3)").bind(cp).bind(op).bind("a".repeat(64)).execute(&db).await.unwrap();
            json!({"checkpoint":format!("checkpoint:{cp}"),"slice_state":state})
        };
        sqlx::query("INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES($1,$2,$3,$4)").bind(run_id).bind(key).bind(json!({"phase":"research","brief":req.brief,"cycle":cycle,"task":task,"work":{"id":packet},"slice":slice})).bind(evidence).execute(&db).await.unwrap();
    }
    // A forged complete receipt for the same packet/slice cannot borrow an
    // unrelated activity's finding; the dispatch key must bind the operation.
    sqlx::query("INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES($1,'wrong-dispatch-key',$2,$3)")
        .bind(run_id).bind(json!({"phase":"research","brief":req.brief,"cycle":2,"task":"other task","work":{"id":"other"},"slice":0}))
        .bind(json!({"finding":format!("finding:{}",wrong_key_source.unwrap()),"slice_state":"complete"})).execute(&db).await.unwrap();
    let snap = service.snapshot(run_id, &req).await.unwrap();
    assert!(
        snap.gaps
            .contains(&"Cycle 1: Unfinished research: same task".to_owned())
    );
    assert!(
        snap.gaps
            .contains(&"Cycle 2: Unfinished research: other task".to_owned())
    );
    assert!(!snap.gaps.iter().any(|g| g.contains("finding done")
        || g.contains("checkpoint done")
        || g == "Cycle 2: Unfinished research: same task"));
    assert!(!snap.gaps.iter().any(|g| g.starts_with("Cycle 3:")));
    assert_eq!(
        snap.findings
            .iter()
            .filter(|f| f.starts_with("finding:"))
            .count(),
        5,
        "all blocked and completed findings remain evidence"
    );
    req.phase = Phase::Finalize;
    let final_result = service.finalize(run_id, &req).await.unwrap();
    assert!(final_result.gaps.contains(&"Cycle 1: same task".to_owned()));
    assert!(
        final_result
            .gaps
            .contains(&"Cycle 2: other task".to_owned())
    );
    assert!(!final_result.gaps.iter().any(|g| g.contains("finding done")
        || g.contains("checkpoint done")
        || g == "Cycle 2: same task"));
    assert!(!final_result.gaps.iter().any(|g| g.starts_with("Cycle 3:")));
    assert_eq!(
        final_result
            .findings
            .iter()
            .filter(|f| f.starts_with("finding:"))
            .count(),
        5
    );
    assert_eq!(
        service.finalize(run_id, &req).await.unwrap(),
        final_result,
        "sealed manifests are stable"
    );
    // The pre-incremental protocol counts its persisted findings exactly as
    // before; it has no packet/slice completion contract.
    let legacy_run = Uuid::new_v4();
    let legacy_op = Uuid::new_v4();
    let mut legacy_state = Run::new(NewRun {
        kind: RunKind::Research,
        brief: "Compare sources".into(),
        profile: Profile::default(),
        noninteractive: false,
        incremental: false,
    })
    .unwrap();
    legacy_state.status = Status::Running;
    sqlx::query("INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,'owner','legacy','{}',$2)")
        .bind(legacy_run).bind(json!(legacy_state)).execute(&db).await.unwrap();
    sqlx::query("INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256) VALUES($1,$2,'legacy-op','legacy-session','legacy-message','completed','legacy','research',decode(repeat('00',32),'hex'))")
        .bind(legacy_op).bind(legacy_run).execute(&db).await.unwrap();
    sqlx::query("INSERT INTO research_findings(operation_id,run_id,revision,cycle,task,finding) VALUES($1,$2,1,1,'legacy task','{}')")
        .bind(legacy_op).bind(legacy_run).execute(&db).await.unwrap();
    let mut legacy = req.clone();
    legacy.run_id = legacy_run.to_string();
    legacy.incremental = false;
    legacy.scoped_planning = false;
    legacy.evidence_refs = true;
    legacy.cycle = 1;
    sqlx::query("INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES($1,'legacy-plan',$2,$3)")
        .bind(legacy_run).bind(json!({"phase":"plan","brief":legacy.brief,"cycle":1})).bind(json!({"tasks":["legacy task"]})).execute(&db).await.unwrap();
    let prior = service.finalize(legacy_run, &legacy).await.unwrap();
    assert!(prior.gaps.is_empty());
    assert_eq!(prior.findings, vec![format!("finding:{legacy_op}")]);
    sqlx::query("SET search_path TO public")
        .execute(&db)
        .await
        .unwrap();
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&db)
        .await
        .unwrap();
}
