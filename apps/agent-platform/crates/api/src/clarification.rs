//! Owner answers are revision-fenced commands, committed with their durable signal.
use super::*;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Answer {
    answer: String,
}

pub(crate) async fn history(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
    let mut tx = app.db.begin().await?;
    sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        .execute(&mut *tx)
        .await?;
    let owned: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM runs WHERE id=$1 AND owner=$2)")
            .bind(id)
            .bind(app.owner.as_ref())
            .fetch_one(&mut *tx)
            .await?;
    if !owned {
        return Err(ApiError(StatusCode::NOT_FOUND, "run not found"));
    }
    let rows = sqlx::query("SELECT id,revision,questions,answer,created_at::text AS created_at,answered_at::text AS answered_at FROM research_clarifications WHERE run_id=$1 ORDER BY revision,created_at,id")
        .bind(id).fetch_all(&mut *tx).await?;
    let history = rows.into_iter().map(|row| json!({"id":row.get::<Uuid,_>("id"),
        "revision":row.get::<i64,_>("revision"),"questions":row.get::<Value,_>("questions"),
        "answer":row.get::<Option<String>,_>("answer"),"created_at":row.get::<String,_>("created_at"),
        "answered_at":row.get::<Option<String>,_>("answered_at")})).collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(history)))
}

pub(crate) async fn pending(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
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
    let question = sqlx::query("SELECT id,revision,questions,created_at::text AS created_at FROM research_clarifications WHERE run_id=$1 AND revision=$2 AND answered_at IS NULL")
        .bind(id).bind(revision).fetch_optional(&mut *tx).await?;
    let result = question.map(|row| {
        json!({"id":row.get::<Uuid,_>("id"),"revision":row.get::<i64,_>("revision"),
        "questions":row.get::<Value,_>("questions"),"created_at":row.get::<String,_>("created_at")})
    });
    tx.commit().await?;
    Ok(Json(result.unwrap_or(Value::Null)))
}

pub(crate) async fn answer(
    State(app): State<App>,
    Path((id, clarification_id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(input): Json<Answer>,
) -> Result<Json<Record>> {
    let key = key(&headers)?;
    if input.answer.trim().is_empty() || input.answer.len() > 65536 {
        return Err(invalid());
    }
    let mut tx = app.db.begin().await?;
    // All owner commands and publication lock the run first. Keep the same order.
    let row = sqlx::query("SELECT state,title FROM runs WHERE id=$1 AND owner=$2 FOR UPDATE")
        .bind(id)
        .bind(app.owner.as_ref())
        .fetch_optional(&mut *tx)
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "run not found"))?;
    let question = sqlx::query("SELECT revision,answer,answered_at IS NOT NULL AS answered FROM research_clarifications WHERE id=$1 AND run_id=$2 FOR UPDATE")
        .bind(clarification_id).bind(id).fetch_optional(&mut *tx).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "clarification not found"))?;
    let state: Value = row.get("state");
    if question.get::<bool, _>("answered") {
        if question.get::<Option<String>, _>("answer").as_deref() != Some(input.answer.as_str()) {
            return Err(conflict());
        }
        // The immutable answer is the receipt. A lost response can be recovered
        // even after later instructions or terminal state, without another signal.
        tx.commit().await?;
        return Ok(Json(Record {
            id,
            state,
            title: row.get("title"),
            awaiting_input: false,
        }));
    }
    let mut run: Run = serde_json::from_value(state)
        .map_err(|_| ApiError(StatusCode::INTERNAL_SERVER_ERROR, "invalid stored state"))?;
    if run.revision as i64 != question.get::<i64, _>("revision") {
        return Err(conflict());
    }
    // Do not let an idempotency key already used by another command be reused.
    if sqlx::query("SELECT 1 FROM commands WHERE run_id=$1 AND idempotency_key=$2")
        .bind(id)
        .bind(key)
        .fetch_optional(&mut *tx)
        .await?
        .is_some()
    {
        return Err(conflict());
    }
    let command = Command::Instruct {
        text: input.answer.clone(),
    };
    let payload = serde_json::to_value(&command).map_err(|_| invalid())?;
    run.apply(command).map_err(|_| conflict())?;
    let state = serde_json::to_value(&run).map_err(|_| invalid())?;
    sqlx::query("UPDATE research_clarifications SET answer=$2,answered_at=now() WHERE id=$1")
        .bind(clarification_id)
        .bind(input.answer)
        .execute(&mut *tx)
        .await?;
    sqlx::query("UPDATE runs SET state=$2,updated_at=now() WHERE id=$1")
        .bind(id)
        .bind(&state)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO commands(run_id,idempotency_key,payload,result) VALUES($1,$2,$3,$4)")
        .bind(id)
        .bind(key)
        .bind(&payload)
        .bind(&state)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO outbox(run_id,operation,payload) VALUES($1,'command',$2)")
        .bind(id)
        .bind(&payload)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO run_events(run_id,kind,payload) VALUES($1,'command',$2)")
        .bind(id).bind(json!({"status":run.status,"revision":run.revision,"clarification_answered":clarification_id}))
        .execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(Json(Record {
        id,
        state,
        title: row.get("title"),
        awaiting_input: false,
    }))
}
