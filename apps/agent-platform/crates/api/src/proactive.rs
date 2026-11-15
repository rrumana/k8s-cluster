use super::*;
use agent_proactive::{Error as ProactiveError, NewSchedule};
fn failure(error: ProactiveError) -> ApiError {
    match error {
        ProactiveError::Disabled => ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "public research scheduling is not policy-qualified",
        ),
        ProactiveError::Invalid => invalid(),
        ProactiveError::NotFound => ApiError(StatusCode::NOT_FOUND, "schedule not found"),
        ProactiveError::Blocked | ProactiveError::Conflict => conflict(),
        ProactiveError::Database(_) => {
            ApiError(StatusCode::SERVICE_UNAVAILABLE, "storage unavailable")
        }
    }
}
fn record(row: sqlx::postgres::PgRow) -> Value {
    row.get("record")
}
const SELECT: &str = "SELECT jsonb_build_object('id',id,'name',name,'brief',request->>'brief','interval_seconds',interval_seconds,'profile',request->'profile','public_brief',true,'state',state,'sync_state',CASE WHEN sync_error IS NOT NULL THEN 'error' WHEN synced_version=version THEN 'synced' ELSE 'pending' END,'last_error',sync_error,'last_run_id',last_run_id,'next_action_at',next_action_at,'created_at',created_at) AS record FROM proactive_schedules";
pub(crate) async fn list(State(app): State<App>) -> Result<Json<Value>> {
    let query =
        format!("{SELECT} WHERE owner=$1 AND state<>'deleted' ORDER BY created_at DESC LIMIT 100");
    let rows = sqlx::query(&query)
        .bind(app.owner.as_ref())
        .fetch_all(&app.db)
        .await?;
    Ok(Json(Value::Array(rows.into_iter().map(record).collect())))
}
pub(crate) async fn create(
    State(app): State<App>,
    headers: HeaderMap,
    Json(input): Json<NewSchedule>,
) -> Result<impl IntoResponse> {
    if !app.proactive.enabled {
        return Err(failure(ProactiveError::Disabled));
    }
    if !input.public_brief {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "explicit public research acknowledgement required",
        ));
    }
    input.validate().map_err(failure)?;
    let key = key(&headers)?;
    let payload = json!(input);
    let mut tx = app.db.begin().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)")
        .bind(app.owner.as_ref())
        .execute(&mut *tx)
        .await?;
    let existing =
        sqlx::query("SELECT id,request FROM proactive_schedules WHERE owner=$1 AND create_key=$2")
            .bind(app.owner.as_ref())
            .bind(key)
            .fetch_optional(&mut *tx)
            .await?;
    let (id, created) = if let Some(existing) = existing {
        if existing.get::<Value, _>("request") != payload {
            return Err(conflict());
        }
        (existing.get::<Uuid, _>("id"), false)
    } else {
        let count: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM proactive_schedules WHERE owner=$1 AND state<>'deleted'",
        )
        .bind(app.owner.as_ref())
        .fetch_one(&mut *tx)
        .await?;
        if count >= 20 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "at most 20 schedules are supported",
            ));
        }
        let id = Uuid::new_v4();
        sqlx::query("INSERT INTO proactive_schedules(id,owner,create_key,request,name,interval_seconds) VALUES($1,$2,$3,$4,$5,$6)")
            .bind(id).bind(app.owner.as_ref()).bind(key).bind(&payload).bind(&input.name).bind(input.interval_seconds as i32).execute(&mut *tx).await?;
        (id, true)
    };
    let query = format!("{SELECT} WHERE id=$1");
    let value = record(sqlx::query(&query).bind(id).fetch_one(&mut *tx).await?);
    tx.commit().await?;
    Ok((
        if created {
            StatusCode::CREATED
        } else {
            StatusCode::OK
        },
        Json(value),
    ))
}
async fn change(app: &App, id: Uuid, key: &str, state: &str) -> Result<Value> {
    if state == "active" && !app.proactive.enabled {
        return Err(failure(ProactiveError::Disabled));
    }
    let mut tx = app.db.begin().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)")
        .bind(app.owner.as_ref())
        .execute(&mut *tx)
        .await?;
    let old =
        sqlx::query("SELECT state FROM proactive_schedules WHERE id=$1 AND owner=$2 FOR UPDATE")
            .bind(id)
            .bind(app.owner.as_ref())
            .fetch_optional(&mut *tx)
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "schedule not found"))?;
    let payload = json!({"schedule_id":id,"state":state});
    if let Some(receipt)=sqlx::query("SELECT request,response FROM proactive_schedule_requests WHERE owner=$1 AND idempotency_key=$2").bind(app.owner.as_ref()).bind(key).fetch_optional(&mut *tx).await? {
        if receipt.get::<Value,_>("request")!=payload { return Err(conflict()); }
        return Ok(receipt.get("response"));
    }
    if old.get::<String, _>("state") == "deleted" && state != "deleted" {
        return Err(conflict());
    }
    sqlx::query("UPDATE proactive_schedules SET state=$2,version=version+1,sync_error=NULL,next_action_at=NULL,updated_at=now() WHERE id=$1").bind(id).bind(state).execute(&mut *tx).await?;
    let query = format!("{SELECT} WHERE id=$1");
    let response = record(sqlx::query(&query).bind(id).fetch_one(&mut *tx).await?);
    sqlx::query("INSERT INTO proactive_schedule_requests(owner,idempotency_key,schedule_id,request,response) VALUES($1,$2,$3,$4,$5)").bind(app.owner.as_ref()).bind(key).bind(id).bind(payload).bind(&response).execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(response)
}
pub(crate) async fn pause(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>> {
    Ok(Json(change(&app, id, key(&headers)?, "paused").await?))
}
pub(crate) async fn resume(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>> {
    Ok(Json(change(&app, id, key(&headers)?, "active").await?))
}
pub(crate) async fn delete(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode> {
    change(&app, id, key(&headers)?, "deleted").await?;
    Ok(StatusCode::NO_CONTENT)
}
pub(crate) async fn run(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<impl IntoResponse> {
    let firing = format!("manual:{}", key(&headers)?);
    let result = agent_proactive::admit(
        &app.db,
        id,
        &firing,
        Some(app.owner.as_ref()),
        true,
        app.proactive,
    )
    .await
    .map_err(failure)?
    .ok_or_else(conflict)?;
    Ok((
        if result.created {
            StatusCode::CREATED
        } else {
            StatusCode::OK
        },
        Json(json!({"id":result.id,"state":result.state})),
    ))
}
pub(crate) async fn inbox(State(app): State<App>) -> Result<Json<Value>> {
    let rows=sqlx::query("SELECT jsonb_build_object('id',i.id,'schedule_id',i.schedule_id,'run_id',i.run_id,'artifact_id',i.artifact_id,'title',i.title,'status',i.status,'test_only',i.test_only,'read_at',i.read_at,'dismissed_at',i.dismissed_at,'created_at',i.created_at,'reason',(SELECT e.payload->>'reason' FROM run_events e WHERE e.run_id=i.run_id AND e.payload->>'revision'=r.state->>'revision' AND e.payload ? 'reason' ORDER BY e.sequence DESC LIMIT 1),'clarification',(SELECT jsonb_build_object('id',c.id,'revision',c.revision,'questions',c.questions,'created_at',c.created_at) FROM research_clarifications c WHERE c.run_id=i.run_id AND c.revision=(r.state->>'revision')::bigint AND c.answered_at IS NULL)) AS record FROM proactive_inbox i JOIN runs r ON r.id=i.run_id AND r.owner=i.owner WHERE i.owner=$1 AND i.dismissed_at IS NULL ORDER BY i.created_at DESC LIMIT 100")
        .bind(app.owner.as_ref()).fetch_all(&app.db).await?;
    Ok(Json(Value::Array(rows.into_iter().map(record).collect())))
}
pub(crate) async fn mark_read(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode> {
    key(&headers)?;
    let count = sqlx::query(
        "UPDATE proactive_inbox SET read_at=COALESCE(read_at,now()) WHERE id=$1 AND owner=$2",
    )
    .bind(id)
    .bind(app.owner.as_ref())
    .execute(&app.db)
    .await?
    .rows_affected();
    if count == 0 {
        return Err(ApiError(StatusCode::NOT_FOUND, "inbox item not found"));
    }
    Ok(StatusCode::NO_CONTENT)
}
pub(crate) async fn dismiss(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode> {
    key(&headers)?;
    let count=sqlx::query("UPDATE proactive_inbox SET read_at=COALESCE(read_at,now()),dismissed_at=COALESCE(dismissed_at,now()) WHERE id=$1 AND owner=$2").bind(id).bind(app.owner.as_ref()).execute(&app.db).await?.rows_affected();
    if count == 0 {
        return Err(ApiError(StatusCode::NOT_FOUND, "inbox item not found"));
    }
    Ok(StatusCode::NO_CONTENT)
}
