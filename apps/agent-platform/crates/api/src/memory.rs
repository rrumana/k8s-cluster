use super::*;
use sha2::{Digest, Sha256};
#[derive(Deserialize)]
pub(crate) struct Search {
    q: String,
}
pub(crate) async fn search(
    State(app): State<App>,
    axum::extract::Query(input): axum::extract::Query<Search>,
) -> Result<Json<Value>> {
    if input.q.trim().is_empty() || input.q.len() > 512 {
        return Err(invalid());
    }
    let rows = sqlx::query("SELECT id,scope,content,provenance FROM memories WHERE owner=$1 AND confirmed AND expires_at IS NULL AND to_tsvector('english',content) @@ websearch_to_tsquery('english',$2) ORDER BY ts_rank_cd(to_tsvector('english',content),websearch_to_tsquery('english',$2)) DESC,created_at DESC,id LIMIT 8")
        .bind(app.owner.as_ref()).bind(input.q).fetch_all(&app.db).await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|row| {
                json!({"id":row.get::<Uuid,_>("id"),
        "scope":row.get::<String,_>("scope"),"content":row.get::<String,_>("content"),
        "provenance":row.get::<Value,_>("provenance"),"confirmed":true})
            })
            .collect(),
    )))
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct NewMemory {
    content: String,
    scope: String,
    provenance: Value,
}
pub(crate) async fn create(
    State(app): State<App>,
    headers: HeaderMap,
    Json(input): Json<NewMemory>,
) -> Result<impl IntoResponse> {
    if input.content.trim().is_empty()
        || input.content.len() > 16384
        || !["public", "private"].contains(&input.scope.as_str())
    {
        return Err(invalid());
    }
    let key = key(&headers)?;
    let fingerprint = Sha256::digest(serde_json::to_vec(&input).map_err(|_| invalid())?).to_vec();
    let candidate = Uuid::new_v4();
    let mut tx = app.db.begin().await?;
    let inserted = sqlx::query("INSERT INTO memory_requests(owner,idempotency_key,request_sha256,memory_id) VALUES($1,$2,$3,$4) ON CONFLICT(owner,idempotency_key) DO NOTHING")
        .bind(app.owner.as_ref()).bind(key).bind(&fingerprint).bind(candidate).execute(&mut *tx).await?.rows_affected()==1;
    let row = sqlx::query("SELECT memory_id,request_sha256 FROM memory_requests WHERE owner=$1 AND idempotency_key=$2")
        .bind(app.owner.as_ref()).bind(key).fetch_one(&mut *tx).await?;
    if row.get::<Vec<u8>, _>("request_sha256") != fingerprint {
        return Err(conflict());
    }
    let id: Uuid = row.get("memory_id");
    if inserted {
        sqlx::query("INSERT INTO memories(id,owner,scope,content,provenance,expires_at) VALUES($1,$2,$3,$4,$5,now()+interval '30 days')")
            .bind(id).bind(app.owner.as_ref()).bind(input.scope).bind(input.content).bind(input.provenance).execute(&mut *tx).await?;
    }
    tx.commit().await?;
    Ok((
        if inserted {
            StatusCode::CREATED
        } else {
            StatusCode::OK
        },
        Json(json!({"id":id})),
    ))
}
pub(crate) async fn list(State(app): State<App>) -> Result<Json<Value>> {
    let rows=sqlx::query("SELECT id,scope,content,provenance,confirmed,expires_at::text AS expiry FROM memories WHERE owner=$1 AND (confirmed OR expires_at>now()) ORDER BY created_at DESC LIMIT 100").bind(app.owner.as_ref()).fetch_all(&app.db).await?;
    Ok(Json(Value::Array(rows.into_iter().map(|r|json!({"id":r.get::<Uuid,_>("id"),"scope":r.get::<String,_>("scope"),"content":r.get::<String,_>("content"),"provenance":r.get::<Value,_>("provenance"),"confirmed":r.get::<bool,_>("confirmed"),"expires_at":r.get::<Option<String>,_>("expiry")})).collect())))
}
pub(crate) async fn confirm(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode> {
    key(&headers)?;
    let n=sqlx::query("UPDATE memories SET confirmed=true,expires_at=NULL WHERE id=$1 AND owner=$2 AND (confirmed OR expires_at>now())").bind(id).bind(app.owner.as_ref()).execute(&app.db).await?.rows_affected();
    if n == 0 {
        return Err(ApiError(StatusCode::NOT_FOUND, "memory not found"));
    }
    Ok(StatusCode::NO_CONTENT)
}
pub(crate) async fn delete(
    State(app): State<App>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode> {
    key(&headers)?;
    sqlx::query("DELETE FROM memories WHERE id=$1 AND owner=$2")
        .bind(id)
        .bind(app.owner.as_ref())
        .execute(&app.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
