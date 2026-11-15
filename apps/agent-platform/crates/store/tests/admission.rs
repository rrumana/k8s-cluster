use agent_store::{Class, Pool, acquire, release};
use sqlx::postgres::PgPoolOptions;
use uuid::Uuid;

#[tokio::test]
#[ignore = "requires disposable migrated TEST_DATABASE_URL; run tests/run-api-integration.sh"]
async fn concurrent_admission_reserves_interactive_capacity_and_fences_release() {
    let db = PgPoolOptions::new()
        .max_connections(4)
        .connect(&std::env::var("TEST_DATABASE_URL").unwrap())
        .await
        .unwrap();
    let mut tasks = Vec::new();
    for _ in 0..24 {
        let db = db.clone();
        tasks.push(tokio::spawn(async move {
            acquire(
                &db,
                Pool::Inference,
                Class::Background,
                Uuid::new_v4(),
                3600,
            )
            .await
            .unwrap()
        }));
    }
    let mut permits = Vec::new();
    for task in tasks {
        if let Some(p) = task.await.unwrap() {
            permits.push(p);
        }
    }
    assert_eq!(permits.len(), 14);
    for _ in 0..2 {
        permits.push(
            acquire(
                &db,
                Pool::Inference,
                Class::Interactive,
                Uuid::new_v4(),
                3600,
            )
            .await
            .unwrap()
            .unwrap(),
        );
    }
    assert!(
        acquire(
            &db,
            Pool::Inference,
            Class::Interactive,
            Uuid::new_v4(),
            3600
        )
        .await
        .unwrap()
        .is_none()
    );
    // Even elapsed deadlines don't free permits until reconciliation.
    sqlx::query("UPDATE permits SET deadline=now()-interval '1 hour' WHERE pool='inference'")
        .execute(&db)
        .await
        .unwrap();
    assert!(
        acquire(
            &db,
            Pool::Inference,
            Class::Interactive,
            Uuid::new_v4(),
            3600
        )
        .await
        .unwrap()
        .is_none()
    );
    let original = permits.pop().unwrap();
    assert!(release(&db, &original).await.unwrap());
    let replacement = acquire(
        &db,
        Pool::Inference,
        Class::Interactive,
        Uuid::new_v4(),
        3600,
    )
    .await
    .unwrap()
    .unwrap();
    assert_eq!(original.slot, replacement.slot);
    assert!(!release(&db, &original).await.unwrap());
    assert!(release(&db, &replacement).await.unwrap());
    for permit in permits {
        assert!(release(&db, &permit).await.unwrap());
    }
    let mut a2a = Vec::new();
    for _ in 0..16 {
        a2a.push(
            acquire(&db, Pool::A2a, Class::Background, Uuid::new_v4(), 3600)
                .await
                .unwrap()
                .unwrap(),
        );
    }
    assert!(
        acquire(&db, Pool::A2a, Class::Interactive, Uuid::new_v4(), 3600)
            .await
            .unwrap()
            .is_none()
    );
    for permit in a2a {
        release(&db, &permit).await.unwrap();
    }
}
