use agent_proactive::NewSchedule;
use serde_json::json;
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use std::str::FromStr;
use uuid::Uuid;
pub async fn database() -> Result<(PgPool, PgPool, String), Box<dyn std::error::Error>> {
    let url = std::env::var("TEST_DATABASE_URL")?;
    let admin = PgPoolOptions::new()
        .max_connections(1)
        .connect(&url)
        .await?;
    let schema = format!("proactive_test_{}", Uuid::new_v4().simple());
    sqlx::query(&format!("CREATE SCHEMA {schema}"))
        .execute(&admin)
        .await?;
    let options = PgConnectOptions::from_str(&url)?.options([("search_path", schema.as_str())]);
    let db = PgPoolOptions::new()
        .max_connections(4)
        .connect_with(options)
        .await?;
    for migration in [
        include_str!("../../../../migrations/0001_platform.sql"),
        include_str!("../../../../migrations/0002_executor.sql"),
        include_str!("../../../../migrations/0003_discord.sql"),
        include_str!("../../../../migrations/0004_research_service.sql"),
        include_str!("../../../../migrations/0005_proactive.sql"),
    ] {
        sqlx::raw_sql(migration).execute(&db).await?;
    }
    Ok((db, admin, schema))
}
pub async fn cleanup(db: PgPool, admin: PgPool, schema: String) -> Result<(), sqlx::Error> {
    db.close().await;
    sqlx::query(&format!("DROP SCHEMA {schema} CASCADE"))
        .execute(&admin)
        .await?;
    admin.close().await;
    Ok(())
}
pub async fn schedule(db: &PgPool) -> Result<Uuid, sqlx::Error> {
    let id = Uuid::new_v4();
    let input:NewSchedule=serde_json::from_value(json!({"name":"Public release brief","brief":"Compare public releases","interval_seconds":3600,"public_brief":true})).unwrap();
    sqlx::query("INSERT INTO proactive_schedules(id,owner,create_key,request,name,interval_seconds) VALUES($1,'owner',$2,$3,$4,3600)")
        .bind(id).bind(id.to_string()).bind(json!(input)).bind(&input.name).execute(db).await?;
    Ok(id)
}
