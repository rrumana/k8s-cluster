use agent_core::{Command, Run};
use agent_proactive::{DispatchPolicy, Error, admit, project_inbox};
use serde_json::json;
use sqlx::Row;
mod common;
use common::{cleanup, database, schedule};
use uuid::Uuid;

const ENABLED: DispatchPolicy = DispatchPolicy { enabled: true };

#[tokio::test]
#[ignore = "requires disposable PostgreSQL in TEST_DATABASE_URL"]
async fn duplicate_firings_are_atomic_and_disabled_paused_deleted_are_fenced()
-> Result<(), Box<dyn std::error::Error>> {
    let (db, admin, schema) = database().await?;
    let id = schedule(&db).await?;
    assert!(matches!(
        admit(
            &db,
            id,
            "disabled",
            None,
            false,
            DispatchPolicy { enabled: false }
        )
        .await,
        Err(Error::Disabled)
    ));
    let mut calls = Vec::new();
    for _ in 0..24 {
        let db = db.clone();
        calls.push(tokio::spawn(async move {
            admit(&db, id, "same-temporal-occurrence", None, false, ENABLED).await
        }));
    }
    let mut created = 0;
    let mut run_id = None;
    for call in calls {
        let run = call.await??.unwrap();
        created += usize::from(run.created);
        assert!(run_id.is_none_or(|id| id == run.id));
        run_id = Some(run.id);
    }
    assert_eq!(created, 1);
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM outbox")
            .fetch_one(&db)
            .await?,
        1
    );
    for state in ["paused", "deleted"] {
        sqlx::query("UPDATE proactive_schedules SET state=$2 WHERE id=$1")
            .bind(id)
            .bind(state)
            .execute(&db)
            .await?;
        assert!(
            admit(&db, id, &format!("new-{state}"), None, false, ENABLED)
                .await?
                .is_none()
        );
        assert!(
            !admit(&db, id, "same-temporal-occurrence", None, false, ENABLED)
                .await?
                .unwrap()
                .created
        );
        assert!(matches!(
            admit(&db, id, "manual-new", Some("owner"), true, ENABLED).await,
            Err(Error::Blocked)
        ));
    }
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM runs")
            .fetch_one(&db)
            .await?,
        1
    );
    assert!(matches!(
        admit(&db, id, "wrong-owner", Some("other"), true, ENABLED).await,
        Err(Error::NotFound)
    ));
    cleanup(db, admin, schema).await?;
    Ok(())
}

#[tokio::test]
#[ignore = "requires disposable PostgreSQL in TEST_DATABASE_URL"]
async fn overlap_and_catchup_do_not_expand_background_work()
-> Result<(), Box<dyn std::error::Error>> {
    let (db, admin, schema) = database().await?;
    let id = schedule(&db).await?;
    let mut calls = Vec::new();
    for n in 0..16 {
        let db = db.clone();
        calls.push(tokio::spawn(async move {
            admit(&db, id, &format!("occurrence-{n}"), None, false, ENABLED).await
        }));
    }
    let mut run = None;
    let mut count = 0;
    for call in calls {
        if let Some(value) = call.await?? {
            count += 1;
            run = Some(value);
        }
    }
    assert_eq!(count, 1);
    let run = run.unwrap();
    assert!(
        admit(&db, id, "manual-overlap", Some("owner"), true, ENABLED)
            .await
            .is_err()
    );
    sqlx::query("UPDATE runs SET state=jsonb_set(state,'{status}','\"failed\"') WHERE id=$1")
        .bind(run.id)
        .execute(&db)
        .await?;
    assert!(
        admit(&db, id, "old-catchup", None, false, ENABLED)
            .await?
            .is_none()
    );
    let manual = admit(
        &db,
        id,
        "manual-after-completion",
        Some("owner"),
        true,
        ENABLED,
    )
    .await?
    .unwrap();
    assert!(manual.created);
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM runs")
            .fetch_one(&db)
            .await?,
        2
    );
    cleanup(db, admin, schema).await?;
    Ok(())
}

#[tokio::test]
#[ignore = "requires disposable PostgreSQL in TEST_DATABASE_URL"]
async fn pause_or_delete_committing_first_blocks_a_late_tick()
-> Result<(), Box<dyn std::error::Error>> {
    let (db, admin, schema) = database().await?;
    for state in ["paused", "deleted"] {
        let id = schedule(&db).await?;
        let mut tx = db.begin().await?;
        sqlx::query("SELECT id FROM proactive_schedules WHERE id=$1 FOR UPDATE")
            .bind(id)
            .execute(&mut *tx)
            .await?;
        let concurrent = db.clone();
        let tick = tokio::spawn(async move {
            admit(&concurrent, id, "racing-tick", None, false, ENABLED).await
        });
        tokio::task::yield_now().await;
        sqlx::query("UPDATE proactive_schedules SET state=$2 WHERE id=$1")
            .bind(id)
            .bind(state)
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        assert!(tick.await??.is_none());
    }
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM runs")
            .fetch_one(&db)
            .await?,
        0
    );
    cleanup(db, admin, schema).await?;
    Ok(())
}

#[tokio::test]
#[ignore = "requires disposable PostgreSQL in TEST_DATABASE_URL"]
async fn inbox_requires_verified_report_and_projects_once_across_replicas()
-> Result<(), Box<dyn std::error::Error>> {
    let (db, admin, schema) = database().await?;
    let id = schedule(&db).await?;
    let admitted = admit(&db, id, "report", None, false, ENABLED)
        .await?
        .unwrap();
    let mut run: Run = serde_json::from_value(admitted.state)?;
    let digest = "a".repeat(64);
    let artifact = Uuid::new_v4();
    run.apply(Command::Start)?;
    run.apply(Command::Approve {
        digest: digest.clone(),
        revision: 1,
    })?;
    run.apply(Command::Publish {
        digest: digest.clone(),
        revision: 1,
    })?;
    run.artifact_id = Some(artifact.to_string());
    sqlx::query("UPDATE runs SET state=$2 WHERE id=$1")
        .bind(admitted.id)
        .bind(json!(run))
        .execute(&db)
        .await?;
    assert_eq!(project_inbox(&db).await?, 0);
    sqlx::query("INSERT INTO research_artifacts(id,run_id,revision,kind,content,digest,test_only) VALUES($1,$2,1,'report','{}',$3,true)").bind(artifact).bind(admitted.id).bind(digest).execute(&db).await?;
    let mut calls = Vec::new();
    for _ in 0..12 {
        let db = db.clone();
        calls.push(tokio::spawn(async move { project_inbox(&db).await }));
    }
    let mut inserted = 0;
    for call in calls {
        inserted += call.await??;
    }
    assert_eq!(inserted, 1);
    let row = sqlx::query("SELECT run_id,artifact_id,test_only FROM proactive_inbox")
        .fetch_one(&db)
        .await?;
    assert_eq!(row.get::<Uuid, _>("run_id"), admitted.id);
    assert_eq!(row.get::<Uuid, _>("artifact_id"), artifact);
    assert!(row.get::<bool, _>("test_only"));
    cleanup(db, admin, schema).await?;
    Ok(())
}

#[tokio::test]
#[ignore = "requires disposable PostgreSQL in TEST_DATABASE_URL"]
async fn failed_run_without_report_projects_one_owner_inbox_item()
-> Result<(), Box<dyn std::error::Error>> {
    let (db, admin, schema) = database().await?;
    let schedule_id = schedule(&db).await?;
    let admitted = admit(&db, schedule_id, "failed-occurrence", None, false, ENABLED)
        .await?
        .unwrap();
    let mut run: Run = serde_json::from_value(admitted.state)?;
    run.apply(Command::Start)?;
    run.apply(Command::Fail)?;
    assert!(run.artifact_id.is_none());
    sqlx::query("UPDATE runs SET state=$2 WHERE id=$1")
        .bind(admitted.id)
        .bind(json!(run))
        .execute(&db)
        .await?;
    // Duplicate suppression must not hide unrelated storage/constraint failures.
    sqlx::query(
        "ALTER TABLE proactive_inbox ADD CONSTRAINT reject_failed_inbox CHECK(status <> 'failed')",
    )
    .execute(&db)
    .await?;
    let Error::Database(error) = project_inbox(&db).await.unwrap_err() else {
        panic!("expected the unrelated database constraint failure");
    };
    assert_eq!(
        error
            .as_database_error()
            .and_then(|error| error.code())
            .as_deref(),
        Some("23514")
    );
    sqlx::query("ALTER TABLE proactive_inbox DROP CONSTRAINT reject_failed_inbox")
        .execute(&db)
        .await?;
    let mut calls = Vec::new();
    for _ in 0..12 {
        let db = db.clone();
        calls.push(tokio::spawn(async move { project_inbox(&db).await }));
    }
    let mut inserted = 0;
    for call in calls {
        inserted += call.await??;
    }
    assert_eq!(inserted, 1);
    assert_eq!(project_inbox(&db).await?, 0);
    let rows =
        sqlx::query("SELECT owner,schedule_id,run_id,status,artifact_id FROM proactive_inbox")
            .fetch_all(&db)
            .await?;
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    assert_eq!(row.get::<String, _>("owner"), "owner");
    assert_eq!(row.get::<Uuid, _>("schedule_id"), schedule_id);
    assert_eq!(row.get::<Uuid, _>("run_id"), admitted.id);
    assert_eq!(row.get::<String, _>("status"), "failed");
    assert!(row.get::<Option<Uuid>, _>("artifact_id").is_none());
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM research_artifacts")
            .fetch_one(&db)
            .await?,
        0
    );
    cleanup(db, admin, schema).await?;
    Ok(())
}
