//! Owner-scoped immutable artifacts. IDs do not grant access by themselves.
use super::*;

pub(crate) async fn list(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
    let _ = read(State(app.clone()), Path(id)).await?;
    let rows = sqlx::query("SELECT a.id,a.revision,a.kind,a.digest,a.test_only,a.created_at::text AS created_at FROM research_artifacts a JOIN runs r ON r.id=a.run_id WHERE a.run_id=$1 AND r.owner=$2 ORDER BY a.created_at,a.id LIMIT 100")
        .bind(id).bind(app.owner.as_ref()).fetch_all(&app.db).await?;
    Ok(Json(Value::Array(rows.into_iter().map(|r| json!({
        "id":r.get::<Uuid,_>("id"), "revision":r.get::<i64,_>("revision"),
        "kind":r.get::<String,_>("kind"), "digest":r.get::<String,_>("digest"),
        "test_only":r.get::<bool,_>("test_only"), "created_at":r.get::<String,_>("created_at")
    })).collect())))
}
pub(crate) async fn get(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
    let row = sqlx::query("SELECT a.run_id,a.revision,a.kind,a.content,a.digest,a.test_only FROM research_artifacts a JOIN runs r ON r.id=a.run_id WHERE a.id=$1 AND r.owner=$2")
        .bind(id).bind(app.owner.as_ref()).fetch_optional(&app.db).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND,"artifact not found"))?;
    Ok(Json(json!({"id":id, "run_id":row.get::<Uuid,_>("run_id"),
        "revision":row.get::<i64,_>("revision"), "kind":row.get::<String,_>("kind"),
        "content":row.get::<Value,_>("content"), "digest":row.get::<String,_>("digest"),
        "test_only":row.get::<bool,_>("test_only")})))
}
