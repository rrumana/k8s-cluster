//! Owner-scoped progress from durable receipts and immutable artifact metadata.
use super::*;
use sha2::{Digest, Sha256};
use std::collections::HashMap;

struct Operation {
    status: String,
    created_at: Option<String>,
    started_at: Option<String>,
    updated_at: String,
}

fn visible_phase(phase: &str) -> bool {
    matches!(
        phase,
        "plan"
            | "clarify"
            | "research"
            | "extract"
            | "snapshot"
            | "finalize"
            | "draft"
            | "edit"
            | "assemble"
            | "review"
            | "publish"
            | "cancel"
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Title {
    title: String,
}

pub(crate) async fn title(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    Json(input): Json<Title>,
) -> Result<Json<Record>> {
    let text = input.title.trim();
    if text.is_empty() || text.chars().count() > 80 || input.title.chars().any(char::is_control) {
        return Err(invalid());
    }
    let mut tx = app.db.begin().await?;
    let row = sqlx::query("SELECT state,title FROM runs WHERE id=$1 AND owner=$2 FOR UPDATE")
        .bind(id)
        .bind(app.owner.as_ref())
        .fetch_optional(&mut *tx)
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "run not found"))?;
    let existing: Option<String> = row.get("title");
    if existing.as_deref().is_some_and(|v| v != text) {
        return Err(conflict());
    }
    if existing.is_none() {
        sqlx::query("UPDATE runs SET title=$2 WHERE id=$1")
            .bind(id)
            .bind(text)
            .execute(&mut *tx)
            .await?;
    }
    let state = row.get("state");
    tx.commit().await?;
    Ok(Json(Record {
        id,
        state,
        title: Some(text.to_owned()),
        awaiting_input: false,
    }))
}

pub(crate) async fn read(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
    let mut tx = app.db.begin().await?;
    sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        .execute(&mut *tx)
        .await?;
    let run = sqlx::query("SELECT state,created_at::text AS created_at,updated_at::text AS updated_at FROM runs WHERE id=$1 AND owner=$2")
        .bind(id).bind(app.owner.as_ref()).fetch_optional(&mut *tx).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "run not found"))?;
    let state: Value = run.get("state");
    let revision = state
        .get("revision")
        .and_then(Value::as_u64)
        .ok_or(ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "invalid stored state",
        ))?;
    let incremental = state
        .pointer("/request/incremental")
        .and_then(Value::as_bool)
        == Some(true);
    let receipts = sqlx::query("SELECT idempotency_key,request,response,created_at::text AS created_at FROM research_phase_receipts WHERE run_id=$1 AND request->'brief'->>'revision'=$2 ORDER BY created_at,idempotency_key LIMIT 1000")
        .bind(id).bind(revision.to_string()).fetch_all(&mut *tx).await?;
    let operations = sqlx::query("SELECT step_key,status,created_at::text AS created_at,started_at::text AS started_at,updated_at::text AS updated_at FROM agent_operations WHERE run_id=$1 AND instruction_revision=$2")
        .bind(id).bind(revision as i64).fetch_all(&mut *tx).await?;
    let mut ops = HashMap::new();
    let mut updated: String = run.get("updated_at");
    for op in operations {
        let stamp: String = op.get("updated_at");
        if stamp > updated {
            updated = stamp.clone();
        }
        ops.insert(
            op.get::<String, _>("step_key"),
            Operation {
                status: op.get("status"),
                created_at: op.get("created_at"),
                started_at: op.get("started_at"),
                updated_at: stamp,
            },
        );
    }
    let mut phase: Option<String> = None;
    let mut cycle: Option<u64> = None;
    for receipt in &receipts {
        let req: Value = receipt.get("request");
        let c = req.get("cycle").and_then(Value::as_u64).unwrap_or(0);
        let p = req.get("phase").and_then(Value::as_str).unwrap_or("");
        if visible_phase(p) && (cycle.is_none() || c >= cycle.unwrap_or(0)) {
            // Receipts are ordered by creation. Later phases can return to a
            // writer fallback, so a static phase rank would hide real work.
            phase = Some(p.to_owned());
            cycle = Some(c);
        }
        let stamp: String = receipt.get("created_at");
        if stamp > updated {
            updated = stamp.clone();
        }
    }
    let awaiting_input: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM research_clarifications WHERE run_id=$1 AND revision=$2 AND answered_at IS NULL)")
        .bind(id).bind(revision as i64).fetch_one(&mut *tx).await?;
    if awaiting_input {
        phase = Some("clarify".into());
    }
    let mut current_step = None;
    if phase.as_deref() == Some("plan")
        && let Some(receipt) = receipts.iter().rev().find(|receipt| {
            let request: Value = receipt.get("request");
            request.get("phase").and_then(Value::as_str) == Some("plan")
                && request.get("cycle").and_then(Value::as_u64) == cycle
        })
    {
        let key: String = receipt.get("idempotency_key");
        let base = format!("phase-{:x}", Sha256::digest(key.as_bytes()));
        // These operations form one fixed chain. Polling an earlier step
        // can update its timestamp, but must never regress the visible stage.
        for (suffix, stage, attempt) in [
            ("", "planning", 1),
            ("-scope-audit-1", "scope_review", 1),
            ("-planner-retry-1", "plan_correction", 2),
            ("-planner-retry-1-scope-audit-1", "scope_review", 2),
        ] {
            if let Some(operation) = ops.get(&format!("{base}{suffix}")) {
                current_step = Some(
                    json!({"stage":stage,"attempt":attempt,"status":operation.status,
                        "created_at":operation.created_at,"started_at":operation.started_at,
                        "updated_at":operation.updated_at,"parent_started_at":receipt.get::<String,_>("created_at")}),
                );
            }
        }
    }
    let mut tasks: Vec<(String, String, String)> = Vec::new();
    let mut packet_ids: Vec<Option<String>> = Vec::new();
    for receipt in &receipts {
        let req: Value = receipt.get("request");
        if req.get("cycle").and_then(Value::as_u64) != cycle {
            continue;
        }
        if req.get("phase").and_then(Value::as_str) == Some("plan")
            && let Some(response) = receipt.get::<Option<Value>, _>("response")
        {
            for (field, kind) in [("tasks", "research"), ("edit_tasks", "edit")] {
                if let Some(planned) = response.get(field).and_then(Value::as_array) {
                    for (packet_index, label) in
                        planned.iter().filter_map(Value::as_str).enumerate()
                    {
                        if tasks.len() < 56 {
                            tasks.push((label.to_owned(), "planned".into(), kind.into()));
                            packet_ids.push(if incremental && kind == "research" {
                                response
                                    .get("work_packets")
                                    .and_then(Value::as_array)
                                    .and_then(|packets| packets.get(packet_index))
                                    .and_then(|packet| packet.get("id"))
                                    .and_then(Value::as_str)
                                    .map(str::to_owned)
                            } else {
                                None
                            });
                        }
                    }
                }
            }
            break;
        }
    }
    let mut latest_slices: HashMap<String, (u64, String)> = HashMap::new();
    if incremental {
        for receipt in &receipts {
            let req: Value = receipt.get("request");
            if req.get("cycle").and_then(Value::as_u64) == cycle
                && req.get("phase").and_then(Value::as_str) == Some("research")
                && let Some(packet_id) = req.pointer("/work/id").and_then(Value::as_str)
            {
                let slice = req.get("slice").and_then(Value::as_u64).unwrap_or(0);
                let key: String = receipt.get("idempotency_key");
                if latest_slices
                    .get(packet_id)
                    .is_none_or(|(previous, _)| slice >= *previous)
                {
                    latest_slices.insert(packet_id.into(), (slice, key));
                }
            }
        }
    }
    let mut matched = vec![false; tasks.len()];
    for receipt in &receipts {
        let req: Value = receipt.get("request");
        if req.get("cycle").and_then(Value::as_u64) != cycle {
            continue;
        }
        let kind = match req.get("phase").and_then(Value::as_str) {
            Some("research") => "research",
            Some("edit") => "edit",
            _ => continue,
        };
        let Some(label) = req.get("task").and_then(Value::as_str) else {
            continue;
        };
        let key: String = receipt.get("idempotency_key");
        let packet_id = if incremental && kind == "research" {
            req.pointer("/work/id").and_then(Value::as_str)
        } else {
            None
        };
        if packet_id
            .and_then(|packet| latest_slices.get(packet))
            .is_some_and(|(_, latest_key)| latest_key != &key)
        {
            continue;
        }
        let step = format!("phase-{:x}", Sha256::digest(key.as_bytes()));
        let op = ops.get(&step).map(|operation| operation.status.as_str());
        let status = if let Some(response) = receipt.get::<Option<Value>, _>("response") {
            if packet_id.is_some() {
                match response.get("slice_state").and_then(Value::as_str) {
                    Some("complete") => "completed",
                    Some("continue") => "continuing",
                    Some("no_progress") => "no_progress",
                    Some("blocked") => "blocked",
                    _ => "received",
                }
            } else {
                "completed"
            }
        } else {
            match op {
                Some("running") => "active",
                Some("prepared") => "queued",
                Some("submitted" | "uncertain") => "unconfirmed",
                Some("cancelling") => "cancelling",
                Some("completed") => "received",
                Some("failed") => "failed",
                Some("cancelled") => "cancelled",
                _ => "pending",
            }
        };
        if let Some(index) = tasks.iter().enumerate().position(|(i, (t, _, task_kind))| {
            !matched[i]
                && if let Some(packet) = packet_id {
                    packet_ids[i].as_deref() == Some(packet)
                } else {
                    t == label && task_kind == kind
                }
        }) {
            tasks[index].1 = status.into();
            matched[index] = true;
        } else if tasks.len() < 56 {
            tasks.push((label.to_owned(), status.into(), kind.into()));
            packet_ids.push(packet_id.map(str::to_owned));
            matched.push(true);
        }
    }
    let wrapping_up = receipts.iter().any(|receipt| {
        let request: Value = receipt.get("request");
        request.get("wrapping_up").and_then(Value::as_bool) == Some(true)
    });
    let max_concurrency = state
        .pointer("/request/profile/fanout")
        .and_then(Value::as_u64);
    let artifact = sqlx::query("SELECT a.id,a.kind,jsonb_build_object('partial',a.content->'partial','gaps',a.content->'gaps','snapshot_id',a.content->'snapshot_id','snapshot_digest',a.content->'snapshot_digest','_snapshot_sealed',CASE WHEN s.id IS NOT NULL THEN EXISTS(SELECT 1 FROM research_snapshot_seals z WHERE z.snapshot_id=s.id) ELSE NULL END) AS metadata FROM research_artifacts a LEFT JOIN research_snapshots s ON s.id::text=a.content->>'snapshot_id' AND s.run_id=a.run_id AND s.revision=a.revision AND s.digest=a.content->>'snapshot_digest' WHERE a.run_id=$1 AND a.revision=$2 AND a.kind IN ('draft','report') ORDER BY a.created_at DESC,a.id DESC LIMIT 1")
        .bind(id).bind(revision as i64).fetch_optional(&mut *tx).await?;
    let latest_artifact = artifact.map(|artifact| {
        let metadata = artifacts::metadata(&artifact.get::<Value, _>("metadata"));
        json!({"id":artifact.get::<Uuid,_>("id"),"kind":artifact.get::<String,_>("kind"),
            "partial":metadata["partial"],"gaps":metadata["gaps"],"provisional":metadata["provisional"],"snapshot_id":metadata["snapshot_id"],"snapshot_digest":metadata["snapshot_digest"]})
    });
    let planned = tasks.len();
    let active = tasks.iter().filter(|(_, s, _)| s == "active").count();
    let completed = tasks.iter().filter(|(_, s, _)| s == "completed").count();
    let type_counts = |kind: &str| {
        let jobs: Vec<_> = tasks
            .iter()
            .filter(|(_, _, task_kind)| task_kind == kind)
            .collect();
        json!({"planned":jobs.len(),"active":jobs.iter().filter(|(_, status, _)| status == "active").count(),
            "completed":jobs.iter().filter(|(_, status, _)| status == "completed").count()})
    };
    let counts_by_type = json!({"research":type_counts("research"),"edit":type_counts("edit")});
    let tasks: Vec<_> = tasks.into_iter().enumerate().map(|(index, (label,status,kind))| {
        let mut task = json!({"label":label.chars().take(240).collect::<String>(),"status":status,"type":kind});
        if incremental {
            task["packet_id"] = json!(packet_ids[index]);
            task["slice"] = json!(packet_ids[index].as_ref().and_then(|id| latest_slices.get(id)).map(|(slice,_)| slice));
        }
        if let Some((_, key)) = packet_ids[index].as_ref().and_then(|id| latest_slices.get(id))
            && let Some(response) = receipts.iter().find(|receipt| receipt.get::<String,_>("idempotency_key") == *key)
                .and_then(|receipt| receipt.get::<Option<Value>,_>("response"))
        {
            for field in ["slice_state", "stop_reason", "next_action"] {
                task[field] = json!(response.get(field).and_then(Value::as_str).filter(|value| value.len() <= 2048));
            }
            task["note_origin"] = json!("investigator");
        }
        task
    }).collect();
    let evidence = evidence::summary(&mut tx, id, revision as i64, incremental).await?;
    let created: String = run.get("created_at");
    // The first investigation clock survives later instructions/revisions.
    // Clarify is the durable protocol marker; old histories retain their
    // creation-based elapsed display when no research_started event exists.
    let clock = sqlx::query("SELECT (SELECT min(created_at)::text FROM run_events WHERE run_id=$1 AND kind='research_started') AS research_started_at,EXISTS(SELECT 1 FROM research_phase_receipts WHERE run_id=$1 AND request->>'phase'='clarify') AS preflight")
        .bind(id).fetch_one(&mut *tx).await?;
    let research_started_at: Option<String> = clock.get("research_started_at");
    let clock_started = research_started_at.is_some()
        || (!clock.get::<bool, _>("preflight") && !awaiting_input && !receipts.is_empty());
    let started = research_started_at.as_ref().unwrap_or(&created);
    if started > &updated {
        updated = started.clone();
    }
    let reason: Option<String> = sqlx::query_scalar("SELECT coalesce(payload->>'stop_reason',payload->>'reason') FROM run_events WHERE run_id=$1 AND payload->>'revision'=$2 AND kind IN ('failed','cancelled','workflow_blocked','publication_verified') AND coalesce(payload->>'stop_reason',payload->>'reason') IS NOT NULL ORDER BY created_at DESC,sequence DESC LIMIT 1")
        .bind(id).bind(revision.to_string()).fetch_optional(&mut *tx).await?;
    let stop_reason = reason.filter(|reason| {
        serde_json::from_value::<agent_core::protocol::ResearchStopReason>(json!(reason)).is_ok()
            || matches!(
                reason.as_str(),
                "budget_exhausted"
                    | "coverage_complete"
                    | "search_budget_exhausted"
                    | "turn_budget_exhausted"
                    | "synthesis_reserve"
                    | "blocked_by_owner"
                    | "no_actionable_work"
                    | "planning_budget_exhausted"
                    | "invalid_agent_output"
                    | "invalid_activity_response"
                    | "evidence_context_limit"
                    | "edit_conflict"
                    | "insufficient_evidence"
                    | "clarification_required"
                    | "clarification_timeout"
                    | "review_unresolved"
                    | "review_limit"
                    | "remote_tasks_terminated"
                    | "missing_publication_commit"
                    | "execution_closed_or_missing"
            )
    });
    tx.commit().await?;
    Ok(Json(
        json!({"run_id":id,"revision":revision,"status":state.get("status"),"phase":phase,"current_step":current_step,"cycle":cycle,"started_at":started,"research_started_at":research_started_at,"clock_started":clock_started,"updated_at":updated,"max_concurrency":max_concurrency,"awaiting_input":awaiting_input,"wrapping_up":wrapping_up,"latest_artifact":latest_artifact,"counts_by_type":counts_by_type,"counts":{"planned":planned,"active":active,"completed":completed},"tasks":tasks,"evidence":evidence,"stop_reason":stop_reason}),
    ))
}

#[cfg(test)]
mod tests {
    use super::visible_phase;

    #[test]
    fn extraction_is_visible_but_untrusted_phase_text_is_not() {
        assert!(visible_phase("extract"));
        assert!(!visible_phase("raw passage or unrecognized phase"));
    }
}
