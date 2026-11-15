//! Owner-scoped immutable artifacts. IDs do not grant access by themselves.
use super::*;

pub(super) fn metadata(content: &Value) -> Value {
    json!({
        "provisional": content.get("_snapshot_sealed").and_then(Value::as_bool).map(|sealed| !sealed),
        "snapshot_id":content.get("snapshot_id").and_then(Value::as_str),
        "snapshot_digest":content.get("snapshot_digest").and_then(Value::as_str),
        "partial": content.get("partial").and_then(Value::as_bool).unwrap_or(false),
        "gaps": content.get("gaps").and_then(Value::as_array).map(|gaps| {
            gaps.iter().filter_map(Value::as_str).collect::<Vec<_>>()
        }).unwrap_or_default()
    })
}

pub(crate) async fn list(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
    let _ = read(State(app.clone()), Path(id)).await?;
    let rows = sqlx::query("SELECT a.id,a.revision,a.kind,a.digest,a.test_only,a.created_at::text AS created_at,jsonb_build_object('partial',a.content->'partial','gaps',a.content->'gaps','snapshot_id',a.content->'snapshot_id','snapshot_digest',a.content->'snapshot_digest','_snapshot_sealed',CASE WHEN s.id IS NOT NULL THEN EXISTS(SELECT 1 FROM research_snapshot_seals z WHERE z.snapshot_id=s.id) ELSE NULL END) AS metadata FROM research_artifacts a JOIN runs r ON r.id=a.run_id LEFT JOIN research_snapshots s ON s.id::text=a.content->>'snapshot_id' AND s.run_id=a.run_id AND s.revision=a.revision AND s.digest=a.content->>'snapshot_digest' WHERE a.run_id=$1 AND r.owner=$2 ORDER BY a.created_at,a.id LIMIT 100")
        .bind(id).bind(app.owner.as_ref()).fetch_all(&app.db).await?;
    Ok(Json(Value::Array(rows.into_iter().map(|r| {
        let metadata = metadata(&r.get::<Value,_>("metadata"));
        json!({
            "id":r.get::<Uuid,_>("id"), "revision":r.get::<i64,_>("revision"),
            "kind":r.get::<String,_>("kind"), "digest":r.get::<String,_>("digest"),
            "test_only":r.get::<bool,_>("test_only"), "created_at":r.get::<String,_>("created_at"),
            "partial":metadata["partial"], "gaps":metadata["gaps"],"provisional":metadata["provisional"],"snapshot_id":metadata["snapshot_id"],"snapshot_digest":metadata["snapshot_digest"]
        })
    }).collect())))
}
pub(crate) async fn get(State(app): State<App>, Path(id): Path<Uuid>) -> Result<Json<Value>> {
    let row = sqlx::query("SELECT a.run_id,a.revision,a.kind,a.content,a.digest,a.test_only,CASE WHEN s.id IS NOT NULL THEN EXISTS(SELECT 1 FROM research_snapshot_seals z WHERE z.snapshot_id=s.id) ELSE NULL END AS snapshot_sealed FROM research_artifacts a JOIN runs r ON r.id=a.run_id LEFT JOIN research_snapshots s ON s.id::text=a.content->>'snapshot_id' AND s.run_id=a.run_id AND s.revision=a.revision AND s.digest=a.content->>'snapshot_digest' WHERE a.id=$1 AND r.owner=$2")
        .bind(id).bind(app.owner.as_ref()).fetch_optional(&app.db).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND,"artifact not found"))?;
    let content: Value = row.get("content");
    let mut metadata_source = content.clone();
    metadata_source["_snapshot_sealed"] = json!(row.get::<Option<bool>, _>("snapshot_sealed"));
    let metadata = metadata(&metadata_source);
    Ok(Json(json!({"id":id, "run_id":row.get::<Uuid,_>("run_id"),
        "revision":row.get::<i64,_>("revision"), "kind":row.get::<String,_>("kind"),
        "content":content, "digest":row.get::<String,_>("digest"),
        "test_only":row.get::<bool,_>("test_only"),
        "partial":metadata["partial"], "gaps":metadata["gaps"],"provisional":metadata["provisional"],"snapshot_id":metadata["snapshot_id"],"snapshot_digest":metadata["snapshot_digest"]})))
}
