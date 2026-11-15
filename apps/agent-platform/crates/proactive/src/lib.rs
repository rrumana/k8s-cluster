//! Owner-requested public research schedules and internal result inbox.
use agent_core::{NewRun, Profile, Run, RunKind};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{PgPool, Row};
use uuid::Uuid;

pub mod temporal;

#[derive(Clone, Copy, Debug)]
pub struct DispatchPolicy {
    pub enabled: bool,
}
impl DispatchPolicy {
    /// Operator assertions, never accepted from an HTTP request. Qualification
    /// includes public read-only tools and the supplied-brief-only data flow.
    pub fn from_env() -> Self {
        Self {
            enabled: std::env::var("PROACTIVE_TEST_MODE").as_deref() == Ok("true")
                || std::env::var("PROACTIVE_READ_ONLY_QUALIFIED").as_deref() == Ok("true"),
        }
    }
}
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct NewSchedule {
    pub name: String,
    pub brief: String,
    pub interval_seconds: u32,
    #[serde(default = "default_profile")]
    pub profile: Profile,
    #[serde(default)]
    pub public_brief: bool,
}
fn default_profile() -> Profile {
    Profile {
        fanout: 2,
        budget_seconds: 600,
        review_cycles: 2,
    }
}
impl NewSchedule {
    pub fn validate(&self) -> Result<(), Error> {
        if self.name.trim().is_empty()
            || self.name.len() > 100
            || self.brief.trim().is_empty()
            || self.brief.len() > 65536
            || !(900..=2678400).contains(&self.interval_seconds)
            || !(1..=4).contains(&self.profile.fanout)
            || !(60..=1800).contains(&self.profile.budget_seconds)
            || !(1..=2).contains(&self.profile.review_cycles)
            || !self.public_brief
        {
            return Err(Error::Invalid);
        }
        Ok(())
    }
}
#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("proactive execution has not been policy-qualified")]
    Disabled,
    #[error("invalid public research schedule")]
    Invalid,
    #[error("schedule is unavailable or has an active run")]
    Blocked,
    #[error("schedule owner does not match")]
    NotFound,
    #[error("idempotency key conflicts with another request")]
    Conflict,
    #[error("storage unavailable")]
    Database(#[from] sqlx::Error),
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct AdmittedRun {
    pub id: Uuid,
    pub state: Value,
    pub created: bool,
}

/// Same firing key always retrieves the same run. Locking the schedule row
/// serializes firing with pause/delete and overlapping delivery across replicas.
pub async fn admit(
    db: &PgPool,
    id: Uuid,
    firing_key: &str,
    owner: Option<&str>,
    manual: bool,
    policy: DispatchPolicy,
) -> Result<Option<AdmittedRun>, Error> {
    if !policy.enabled {
        return Err(Error::Disabled);
    }
    if firing_key.is_empty() || firing_key.len() > 1024 {
        return Err(Error::Invalid);
    }
    let mut tx = db.begin().await?;
    let row=sqlx::query("SELECT owner,request,state,last_run_id,(last_admitted_at IS NULL OR last_admitted_at+make_interval(secs=>interval_seconds::double precision)<=now()) AS due FROM proactive_schedules WHERE id=$1 FOR UPDATE")
        .bind(id).fetch_optional(&mut *tx).await?.ok_or(Error::NotFound)?;
    let saved_owner: String = row.get("owner");
    if owner.is_some_and(|owner| owner != saved_owner) {
        return Err(Error::NotFound);
    }
    let hash = format!("{:x}", Sha256::digest(firing_key.as_bytes()));
    if let Some(run)=sqlx::query("SELECT r.id,r.state FROM proactive_firings f JOIN runs r ON r.id=f.run_id WHERE f.schedule_id=$1 AND f.firing_key=$2")
        .bind(id).bind(&hash).fetch_optional(&mut *tx).await? {
        let result=AdmittedRun { id:run.get("id"),state:run.get("state"),created:false };
        tx.commit().await?;return Ok(Some(result));
    }
    if row.get::<String, _>("state") != "active" {
        return if manual {
            Err(Error::Blocked)
        } else {
            Ok(None)
        };
    }
    if !manual && !row.get::<bool, _>("due") {
        return Ok(None);
    }
    if let Some(previous) = row.get::<Option<Uuid>, _>("last_run_id") {
        let state: Value = sqlx::query_scalar("SELECT state FROM runs WHERE id=$1")
            .bind(previous)
            .fetch_one(&mut *tx)
            .await?;
        if !matches!(
            state.get("status").and_then(Value::as_str),
            Some("completed" | "failed" | "cancelled")
        ) {
            return if manual {
                Err(Error::Blocked)
            } else {
                Ok(None)
            };
        }
    }
    let input: NewSchedule =
        serde_json::from_value(row.get("request")).map_err(|_| Error::Invalid)?;
    input.validate()?;
    let new_run = NewRun {
        noninteractive: true,
        incremental: false,
        kind: RunKind::Research,
        profile: input.profile,
        brief: format!(
            "Owner-requested recurring public research. Use only public read-only sources for the supplied brief. Do not modify clusters/accounts, send messages, or use private memory/chat/cluster context. Supplied public brief:\n{}",
            input.brief
        ),
    };
    let run = Run::new(new_run.clone()).map_err(|_| Error::Invalid)?;
    let run_id = Uuid::new_v5(&id, hash.as_bytes());
    let state = json!(run);
    let payload = json!(new_run);
    sqlx::query("INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES($1,$2,$3,$4,$5)")
        .bind(run_id)
        .bind(&saved_owner)
        .bind(format!("proactive-{id}-{hash}"))
        .bind(&payload)
        .bind(&state)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO proactive_firings(schedule_id,firing_key,run_id) VALUES($1,$2,$3)")
        .bind(id)
        .bind(hash)
        .bind(run_id)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO outbox(run_id,operation,payload) VALUES($1,'start',$2)")
        .bind(run_id)
        .bind(payload)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO run_events(run_id,kind,payload) VALUES($1,'created',$2)")
        .bind(run_id)
        .bind(json!({"status":"queued","revision":1,"schedule_id":id,"public_brief":true}))
        .execute(&mut *tx)
        .await?;
    sqlx::query("UPDATE proactive_schedules SET last_run_id=$2,last_admitted_at=now(),updated_at=now() WHERE id=$1").bind(id).bind(run_id).execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(Some(AdmittedRun {
        id: run_id,
        state,
        created: true,
    }))
}

/// Inbox delivery is a local database projection. No email, Discord or external
/// messages are sent. Immutable reports must match the completed run reference.
pub async fn project_inbox(db: &PgPool) -> Result<u64, Error> {
    // id and run_id both equal the run UUID; concurrent inserts can hit either
    // unique index. Other constraint errors must still propagate.
    Ok(sqlx::query("INSERT INTO proactive_inbox(id,owner,schedule_id,run_id,artifact_id,title,status,test_only) SELECT r.id,s.owner,s.id,r.id,a.id,s.name,r.state->>'status',COALESCE(a.test_only,true) FROM proactive_firings f JOIN proactive_schedules s ON s.id=f.schedule_id JOIN runs r ON r.id=f.run_id LEFT JOIN research_artifacts a ON a.run_id=r.id AND a.id::text=r.state->>'artifact_id' AND a.kind='report' AND a.digest=r.state->>'approved_digest' AND a.revision=(r.state->>'revision')::bigint WHERE r.state->>'status' IN ('completed','failed','cancelled') AND (r.state->>'status'<>'completed' OR a.id IS NOT NULL) ON CONFLICT DO NOTHING")
        .execute(db).await?.rows_affected())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn omitted_schedule_profile_stays_bounded_independently_of_research_defaults() {
        let input: NewSchedule = serde_json::from_value(json!({
            "name":"Public brief", "brief":"Compare public releases",
            "interval_seconds":3600, "public_brief":true
        }))
        .unwrap();
        assert_eq!(
            input.profile,
            Profile {
                fanout: 2,
                budget_seconds: 600,
                review_cycles: 2
            }
        );
        assert!(input.validate().is_ok());
        let direct_default = NewSchedule {
            profile: Profile::default(),
            ..input
        };
        assert!(direct_default.validate().is_err());
    }
    #[test]
    fn public_intent_and_bounded_profile_are_required() {
        let mut input = NewSchedule {
            name: "Public brief".into(),
            brief: "Compare public release notes".into(),
            interval_seconds: 3600,
            profile: default_profile(),
            public_brief: true,
        };
        assert!(input.validate().is_ok());
        input.public_brief = false;
        assert!(input.validate().is_err());
        input.public_brief = true;
        input.profile.fanout = 5;
        assert!(input.validate().is_err());
        input.profile.fanout = 2;
        input.interval_seconds = 899;
        assert!(input.validate().is_err());
    }
}
