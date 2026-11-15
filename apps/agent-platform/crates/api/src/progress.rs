//! Owner-scoped progress from durable receipts, never model or artifact content.
use super::*;
use sha2::{Digest, Sha256};
use std::collections::HashMap;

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
    let receipts = sqlx::query("SELECT idempotency_key,request,response,created_at::text AS created_at FROM research_phase_receipts WHERE run_id=$1 AND request->'brief'->>'revision'=$2 ORDER BY created_at,idempotency_key LIMIT 1000")
        .bind(id).bind(revision.to_string()).fetch_all(&mut *tx).await?;
    let operations = sqlx::query("SELECT step_key,status,updated_at::text AS updated_at FROM agent_operations WHERE run_id=$1 AND instruction_revision=$2")
        .bind(id).bind(revision as i64).fetch_all(&mut *tx).await?;
    let mut ops = HashMap::new();
    let mut updated: String = run.get("updated_at");
    for op in operations {
        let stamp: String = op.get("updated_at");
        if stamp > updated {
            updated = stamp;
        }
        ops.insert(
            op.get::<String, _>("step_key"),
            op.get::<String, _>("status"),
        );
    }
    let mut phase: Option<String> = None;
    let mut cycle: Option<u64> = None;
    let mut rank = 0u8;
    for receipt in &receipts {
        let req: Value = receipt.get("request");
        let c = req.get("cycle").and_then(Value::as_u64).unwrap_or(0);
        let p = req.get("phase").and_then(Value::as_str).unwrap_or("");
        let r = match p {
            "plan" => 1,
            "research" => 2,
            "draft" => 3,
            "review" => 4,
            "publish" => 5,
            "cancel" => 6,
            _ => 0,
        };
        if r > 0 && (cycle.is_none() || c > cycle.unwrap_or(0) || (Some(c) == cycle && r >= rank)) {
            phase = Some(p.to_owned());
            cycle = Some(c);
            rank = r;
        }
        let stamp: String = receipt.get("created_at");
        if stamp > updated {
            updated = stamp;
        }
    }
    let mut tasks: Vec<(String, String)> = Vec::new();
    for receipt in &receipts {
        let req: Value = receipt.get("request");
        if req.get("cycle").and_then(Value::as_u64) != cycle {
            continue;
        }
        if req.get("phase").and_then(Value::as_str) == Some("plan") {
            if let Some(response) = receipt.get::<Option<Value>, _>("response") {
                if let Some(planned) = response.get("tasks").and_then(Value::as_array) {
                    for label in planned.iter().filter_map(Value::as_str) {
                        if tasks.len() < 14 {
                            tasks.push((label.to_owned(), "planned".into()));
                        }
                    }
                    break;
                }
            }
        }
    }
    let mut matched = vec![false; tasks.len()];
    for receipt in &receipts {
        let req: Value = receipt.get("request");
        if req.get("cycle").and_then(Value::as_u64) != cycle
            || req.get("phase").and_then(Value::as_str) != Some("research")
        {
            continue;
        }
        let Some(label) = req.get("task").and_then(Value::as_str) else {
            continue;
        };
        let key: String = receipt.get("idempotency_key");
        let step = format!("phase-{:x}", Sha256::digest(key.as_bytes()));
        let op = ops.get(&step).map(String::as_str);
        let status = if receipt.get::<Option<Value>, _>("response").is_some() {
            "completed"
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
        if let Some(index) = tasks
            .iter()
            .enumerate()
            .position(|(i, (t, _))| t == label && !matched[i])
        {
            tasks[index].1 = status.into();
            matched[index] = true;
        } else if tasks.len() < 14 {
            tasks.push((label.to_owned(), status.into()));
            matched.push(true);
        }
    }
    let planned = tasks.len();
    let active = tasks.iter().filter(|(_, s)| s == "active").count();
    let completed = tasks.iter().filter(|(_, s)| s == "completed").count();
    let tasks: Vec<_> = tasks.into_iter().map(|(label,status)| json!({"label":label.chars().take(240).collect::<String>(),"status":status})).collect();
    let created: String = run.get("created_at");
    tx.commit().await?;
    Ok(Json(
        json!({"run_id":id,"revision":revision,"status":state.get("status"),"phase":phase,"cycle":cycle,"started_at":created,"updated_at":updated,"counts":{"planned":planned,"active":active,"completed":completed},"tasks":tasks}),
    ))
}
