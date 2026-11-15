//! Cross-replica admission. Expiry is deliberately not an automatic release.
use sqlx::{PgPool, Row};
use uuid::Uuid;

#[derive(Clone, Copy)]
pub enum Pool {
    A2a,
    Inference,
}
impl Pool {
    fn name(self) -> &'static str {
        match self {
            Self::A2a => "a2a",
            Self::Inference => "inference",
        }
    }
}
#[derive(Clone, Copy)]
pub enum Class {
    Interactive,
    Background,
}
impl Class {
    fn name(self) -> &'static str {
        match self {
            Self::Interactive => "interactive",
            Self::Background => "background",
        }
    }
}
#[derive(Debug)]
pub struct Permit {
    pub pool: String,
    pub slot: i16,
    pub holder: Uuid,
    pub generation: i64,
}

/// Acquire in a single statement using row locks. Interactive inference uses its
/// reserved slots first, leaving shared slots available for background traffic.
pub async fn acquire(
    db: &PgPool,
    pool: Pool,
    class: Class,
    holder: Uuid,
    deadline_seconds: i32,
) -> Result<Option<Permit>, sqlx::Error> {
    if !(1..=3660).contains(&deadline_seconds) {
        return Err(sqlx::Error::Protocol(
            "deadline must be 1..3660 seconds".into(),
        ));
    }
    let row=sqlx::query("WITH candidate AS (SELECT pool,slot FROM permits WHERE pool=$1 AND holder IS NULL AND ($1 <> 'inference' OR $2='interactive' OR slot<14) ORDER BY CASE WHEN $2='interactive' THEN -slot ELSE slot END FOR UPDATE SKIP LOCKED LIMIT 1) UPDATE permits p SET holder=$3,class=$2,generation=p.generation+1,deadline=now()+make_interval(secs=>$4::double precision) FROM candidate c WHERE p.pool=c.pool AND p.slot=c.slot RETURNING p.slot,p.generation")
        .bind(pool.name()).bind(class.name()).bind(holder).bind(deadline_seconds).fetch_optional(db).await?;
    Ok(row.map(|r| Permit {
        pool: pool.name().into(),
        slot: r.get("slot"),
        generation: r.get("generation"),
        holder,
    }))
}
/// Call only after observing upstream termination. Fencing prevents an old owner
/// from releasing a slot that has since been reconciled and reassigned.
pub async fn release(db: &PgPool, permit: &Permit) -> Result<bool, sqlx::Error> {
    Ok(sqlx::query("UPDATE permits SET holder=NULL,class=NULL,deadline=NULL WHERE pool=$1 AND slot=$2 AND holder=$3 AND generation=$4")
        .bind(&permit.pool).bind(permit.slot).bind(permit.holder).bind(permit.generation).execute(db).await?.rows_affected()==1)
}
