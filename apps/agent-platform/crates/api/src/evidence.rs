//! Counts of durable retrieval provenance, separate from coverage or factual validity.
use super::*;
use agent_core::protocol::{AnswerContract, RequirementCoverage, ReviewAction, ReviewIssue};
use std::collections::HashSet;

pub(crate) async fn read(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
    let mut tx = app.db.begin().await?;
    sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        .execute(&mut *tx)
        .await?;
    let row = sqlx::query("SELECT state FROM runs WHERE id=$1 AND owner=$2")
        .bind(id)
        .bind(app.owner.as_ref())
        .fetch_optional(&mut *tx)
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "run not found"))?;
    let state: Value = row.get("state");
    let revision = state
        .get("revision")
        .and_then(Value::as_i64)
        .ok_or_else(invalid)?;
    let incremental = state
        .pointer("/request/incremental")
        .and_then(Value::as_bool)
        == Some(true);
    let result = summary(&mut tx, id, revision, incremental).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn summary(
    tx: &mut sqlx::PgConnection,
    id: Uuid,
    revision: i64,
    incremental: bool,
) -> Result<Value> {
    if !incremental {
        return Ok(
            json!({"protocol":"legacy","provenance_only":true,"counts":null,"packets":[],"latest_snapshot":null,"coverage":null,"review":null,"usage":null}),
        );
    }
    let passages = sqlx::query("SELECT count(*) AS passages,count(DISTINCT p.passage->>'source_url') AS source_urls FROM research_passages p JOIN research_packet_operations o ON o.operation_id=p.operation_id WHERE o.run_id=$1 AND o.revision=$2")
        .bind(id).bind(revision).fetch_one(&mut *tx).await?;
    let checkpoints = sqlx::query("SELECT count(*) AS checkpoints,coalesce(sum(CASE WHEN jsonb_typeof(c.content->'claims')='array' THEN jsonb_array_length(c.content->'claims') ELSE 0 END),0)::bigint AS claims FROM research_checkpoints c JOIN research_packet_operations o ON o.operation_id=c.operation_id WHERE o.run_id=$1 AND o.revision=$2")
        .bind(id).bind(revision).fetch_one(&mut *tx).await?;
    let budgets = sqlx::query("SELECT b.*, (SELECT count(*) FROM research_packet_operations o WHERE o.run_id=b.run_id AND o.revision=b.revision AND o.cycle=b.cycle AND o.packet_id=b.packet_id) AS slices,(SELECT count(*) FROM research_checkpoints c JOIN research_packet_operations o ON o.operation_id=c.operation_id WHERE o.run_id=b.run_id AND o.revision=b.revision AND o.cycle=b.cycle AND o.packet_id=b.packet_id) AS checkpoints,u.settled_turns,u.prompt_tokens,u.output_tokens,u.total_tokens FROM research_packet_budgets b LEFT JOIN LATERAL (SELECT count(*) AS settled_turns,coalesce(sum(t.prompt_tokens),0)::bigint AS prompt_tokens,coalesce(sum(t.output_tokens),0)::bigint AS output_tokens,coalesce(sum(t.total_tokens),0)::bigint AS total_tokens FROM research_turn_usage t JOIN research_packet_operations p ON p.operation_id=t.operation_id WHERE p.run_id=b.run_id AND p.revision=b.revision AND p.cycle=b.cycle AND p.packet_id=b.packet_id) u ON true WHERE b.run_id=$1 AND b.revision=$2 ORDER BY b.cycle,b.packet_id LIMIT 1000")
        .bind(id).bind(revision).fetch_all(&mut *tx).await?;
    let packets = budgets.into_iter().map(|row| json!({
        "packet_id":row.get::<String,_>("packet_id"),"cycle":row.get::<i32,_>("cycle"),
        "searches_used":row.get::<i32,_>("searches_used"),"search_limit":row.get::<i32,_>("search_limit"),
        "turns_used":row.get::<i32,_>("turns_used"),"turn_limit":row.get::<i32,_>("turn_limit"),
        "tokens_reserved":row.get::<i64,_>("tokens_reserved"),"token_limit":row.get::<i64,_>("token_limit"),
        "tokens_actual":if row.get::<i64,_>("settled_turns")>0 {Some(row.get::<i64,_>("tokens_actual"))} else {None},
        "settled_turns":row.get::<i64,_>("settled_turns"),
        "provider_reported":if row.get::<i64,_>("settled_turns")>0 {Some(json!({"prompt_tokens":row.get::<i64,_>("prompt_tokens"),"output_tokens":row.get::<i64,_>("output_tokens"),"total_tokens":row.get::<i64,_>("total_tokens")}))} else {None},
        "slices":row.get::<i64,_>("slices"),"checkpoints":row.get::<i64,_>("checkpoints")})).collect::<Vec<_>>();
    let snapshot = sqlx::query("SELECT s.id,s.digest,s.content->'gaps' AS gaps,EXISTS(SELECT 1 FROM research_snapshot_seals z WHERE z.snapshot_id=s.id) AS sealed,s.created_at::text AS created_at FROM research_snapshots s WHERE s.run_id=$1 AND s.revision=$2 ORDER BY s.created_at DESC,s.id DESC LIMIT 1")
        .bind(id).bind(revision).fetch_optional(&mut *tx).await?;
    let latest = snapshot.map(|row| json!({"id":row.get::<Uuid,_>("id"),"digest":row.get::<String,_>("digest"),"sealed":row.get::<bool,_>("sealed"),"gaps":row.get::<Option<Value>,_>("gaps"),"created_at":row.get::<String,_>("created_at")}));
    let receipts = sqlx::query("SELECT request,response FROM research_phase_receipts WHERE run_id=$1 AND request->'brief'->>'revision'=$2 AND response IS NOT NULL ORDER BY created_at,idempotency_key LIMIT 1000")
        .bind(id).bind(revision.to_string()).fetch_all(&mut *tx).await?;
    let mut contract: Option<AnswerContract> = None;
    let mut plans = Vec::new();
    let mut review = None;
    for receipt in receipts {
        let request: Value = receipt.get("request");
        let response: Value = receipt.get("response");
        if request.get("phase").and_then(Value::as_str) == Some("plan") {
            if let Some(value) = response.get("answer_contract")
                && let Ok(parsed) = serde_json::from_value::<AnswerContract>(value.clone())
            {
                contract = Some(parsed);
            }
            plans.push((
                request.get("cycle").and_then(Value::as_i64).unwrap_or(0),
                response,
            ));
        } else if request.get("phase").and_then(Value::as_str) == Some("review") {
            let action = response
                .get("review_action")
                .cloned()
                .and_then(|value| serde_json::from_value::<ReviewAction>(value).ok());
            let issues = response
                .get("review_issues")
                .cloned()
                .and_then(|value| serde_json::from_value::<Vec<ReviewIssue>>(value).ok())
                .unwrap_or_default();
            review = Some(
                json!({"action":action,"approved":response.get("approved").and_then(Value::as_bool).unwrap_or(false),
                "draft_id":request.get("draft_id").and_then(Value::as_str),"issues":issues,"coverage":semantic_coverage(response.get("coverage").cloned()),"coverage_source":"model_review"}),
            );
        }
    }
    if let Some(latest_review) = review.as_mut()
        && let Some(draft_id) = latest_review["draft_id"].as_str()
        && let Some(row) = sqlx::query("SELECT v.coverage FROM research_reviews v JOIN research_artifacts a ON a.id=v.draft_id WHERE a.run_id=$1 AND a.revision=$2 AND a.id::text=$3 ORDER BY v.created_at DESC,v.review_operation_id DESC LIMIT 1")
            .bind(id).bind(revision).bind(draft_id).fetch_optional(&mut *tx).await?
    {
        // A legacy persisted NULL is unknown, even if another representation
        // happens to contain a field. Do not infer assessment from evidence counts.
        latest_review["coverage"] = semantic_coverage(row.get::<Option<Value>,_>("coverage"));
    }
    let sum = |field: &str| {
        packets
            .iter()
            .filter_map(|packet| packet[field].as_i64())
            .sum::<i64>()
    };
    let settled_turns = sum("settled_turns");
    let provider_reported = (settled_turns>0).then(|| json!({
        "prompt_tokens":packets.iter().filter_map(|p|p.pointer("/provider_reported/prompt_tokens").and_then(Value::as_i64)).sum::<i64>(),
        "output_tokens":packets.iter().filter_map(|p|p.pointer("/provider_reported/output_tokens").and_then(Value::as_i64)).sum::<i64>(),
        "total_tokens":packets.iter().filter_map(|p|p.pointer("/provider_reported/total_tokens").and_then(Value::as_i64)).sum::<i64>()}));
    let usage = json!({"settled_turns":settled_turns,"provider_reported":provider_reported,"budget_charge_tokens":sum("tokens_reserved"),"turns_reserved":sum("turns_used"),"searches_used":sum("searches_used")});
    let coverage = contract.map(|contract| {
        let requirements = contract.requirements.iter().map(|requirement| {
            let mut assigned = HashSet::new();
            for (cycle, plan) in &plans {
                for packet in plan.get("work_packets").and_then(Value::as_array).into_iter().flatten() {
                    if packet.get("requirement_ids").and_then(Value::as_array).is_some_and(|ids| ids.iter().any(|id| id.as_str() == Some(requirement.id.as_str())))
                        && let Some(packet_id) = packet.get("id").and_then(Value::as_str) {
                        assigned.insert((*cycle, packet_id.to_owned()));
                    }
                }
            }
            let checkpoints = packets.iter().filter(|packet| assigned.contains(&(packet["cycle"].as_i64().unwrap_or(0),packet["packet_id"].as_str().unwrap_or("").to_owned())))
                .map(|packet| packet["checkpoints"].as_i64().unwrap_or(0)).sum::<i64>();
            json!({"id":requirement.id,"question":requirement.question,"priority":requirement.priority,"planned_packets":assigned.len(),"checkpoints":checkpoints})
        }).collect::<Vec<_>>();
        json!({"assessment":"evidence_presence_only","requirements":requirements,"unknowns":contract.unknowns})
    });
    Ok(
        json!({"protocol":"incremental_evidence_v1","provenance_only":true,
        "counts":{"copied_passages":passages.get::<i64,_>("passages"),"source_urls":passages.get::<i64,_>("source_urls"),
        "checkpoints":checkpoints.get::<i64,_>("checkpoints"),"claims_with_quote_links":checkpoints.get::<i64,_>("claims")},
        "packets":packets,"latest_snapshot":latest,"coverage":coverage,"review":review,"usage":usage}),
    )
}

fn semantic_coverage(value: Option<Value>) -> Value {
    value
        .and_then(|value| serde_json::from_value::<Vec<RequirementCoverage>>(value).ok())
        .filter(|entries| !entries.is_empty())
        .map_or(Value::Null, |entries| json!(entries))
}
