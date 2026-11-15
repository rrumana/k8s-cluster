use agent_core::NewRun;
pub use agent_core::protocol::{Brief, Phase, PhaseRequest, PhaseResponse, ResearchResult};
use futures::{FutureExt, StreamExt};
use std::time::Duration;
use temporalio_common::error::{ApplicationFailure, IncomingError, OutgoingWorkflowError};
use temporalio_macros::{activities, workflow, workflow_methods};
use temporalio_sdk::{
    ActivityOptions, SyncWorkflowContext, WorkflowContext, WorkflowContextView, WorkflowResult,
    activities::{ActivityContext, ActivityError},
};

pub const DEFAULT_FANOUT: usize = 4;
pub const MAX_FANOUT: usize = 14;
pub const MAX_REVIEW_CYCLES: u8 = 3;
pub const BUDGET: Duration = Duration::from_secs(7200);

#[workflow]
#[derive(Default)]
pub struct ResearchWorkflow {
    brief: Option<Brief>,
    paused: bool,
    cancelled: bool,
    cycles: u8,
    findings: Vec<String>,
    feedback: Vec<String>,
}

#[workflow_methods]
impl ResearchWorkflow {
    #[run]
    pub async fn run(
        ctx: &mut WorkflowContext<Self>,
        input: NewRun,
    ) -> WorkflowResult<ResearchResult> {
        ctx.state_mut(|s| {
            if s.brief.is_none() {
                s.brief = Some(Brief {
                    revision: 1,
                    instructions: vec![input.brief.clone()],
                });
            }
        });
        let run_id = ctx.workflow_id().to_owned();
        let fanout = (input.profile.fanout as usize).clamp(1, MAX_FANOUT);
        let budget = Duration::from_secs(
            u64::from(input.profile.budget_seconds).clamp(60, BUDGET.as_secs()),
        );
        let review_limit = input.profile.review_cycles.clamp(1, MAX_REVIEW_CYCLES);
        enum Stop {
            Done(WorkflowResult<ResearchResult>),
            TimedOut,
            Cancelled,
        }
        let outcome = {
            let work = run_research(ctx, &run_id, fanout, review_limit).fuse();
            futures::pin_mut!(work);
            temporalio_sdk::workflows::select! {
                result = work => Stop::Done(result),
                _ = ctx.timer(budget) => Stop::TimedOut,
                result = ctx.wait_condition(|s| s.cancelled) => { result?; Stop::Cancelled },
            }
        };
        match outcome {
            Stop::Done(Ok(result)) => Ok(result),
            other => {
                let phase = request(ctx, &run_id, Phase::Cancel, None, None);
                // This returns only once the service has confirmed all remote tasks terminal.
                ctx.execute_activity(ResearchActivities::call, phase, activity_options())
                    .await?;
                match other {
                    Stop::Done(Err(error)) if terminal_failure_status(&error).is_some() => Ok(
                        result(ctx, terminal_failure_status(&error).unwrap(), None, None),
                    ),
                    Stop::Done(Err(error)) => Err(error),
                    Stop::TimedOut => Ok(result(ctx, "timed_out", None, None)),
                    Stop::Cancelled => Ok(result(ctx, "cancelled", None, None)),
                    Stop::Done(Ok(_)) => unreachable!(),
                }
            }
        }
    }
    #[signal]
    pub fn revise_brief(&mut self, _ctx: &mut SyncWorkflowContext<Self>, brief: Brief) {
        if valid_revision(self.brief.as_ref(), &brief) {
            self.brief = Some(brief);
        }
    }
    #[signal]
    pub fn pause(&mut self, _ctx: &mut SyncWorkflowContext<Self>) {
        self.paused = true;
    }
    #[signal]
    pub fn resume(&mut self, _ctx: &mut SyncWorkflowContext<Self>) {
        self.paused = false;
    }
    #[signal]
    pub fn cancel(&mut self, _ctx: &mut SyncWorkflowContext<Self>) {
        self.cancelled = true;
    }
    #[query]
    pub fn status(&self, _ctx: &WorkflowContextView) -> (Option<Brief>, bool, bool) {
        (self.brief.clone(), self.paused, self.cancelled)
    }
}
fn result(
    ctx: &WorkflowContext<ResearchWorkflow>,
    status: &str,
    artifact_id: Option<String>,
    approved_digest: Option<String>,
) -> ResearchResult {
    ctx.state(|s| ResearchResult {
        status: status.into(),
        brief: s.brief.clone().expect("initialized"),
        cycles: s.cycles,
        findings: s.findings.clone(),
        artifact_id,
        approved_digest,
    })
}
fn request(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    phase: Phase,
    task: Option<String>,
    draft_id: Option<String>,
) -> PhaseRequest {
    ctx.state(|s| PhaseRequest {
        run_id: run_id.to_owned(),
        phase,
        brief: s.brief.clone().expect("initialized"),
        cycle: s.cycles + 1,
        task,
        findings: s.findings.clone(),
        feedback: s.feedback.clone(),
        draft_id,
    })
}
async fn checkpoint(
    ctx: &WorkflowContext<ResearchWorkflow>,
    revision: u64,
) -> WorkflowResult<bool> {
    ctx.wait_condition(|s| {
        !s.paused || s.cancelled || s.brief.as_ref().is_some_and(|b| b.revision != revision)
    })
    .await?;
    Ok(ctx.state(|s| {
        !s.paused && !s.cancelled && s.brief.as_ref().is_some_and(|b| b.revision == revision)
    }))
}
async fn run_research(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    fanout: usize,
    review_limit: u8,
) -> WorkflowResult<ResearchResult> {
    let mut active_revision = None;
    loop {
        ctx.wait_condition(|s| !s.paused || s.cancelled).await?;
        // Let the outer select observe cancellation and run cleanup.
        if ctx.state(|s| s.cancelled) {
            futures::future::pending::<()>().await;
        }
        let revision = ctx.state(|s| s.brief.as_ref().unwrap().revision);
        if active_revision != Some(revision) {
            ctx.state_mut(|s| {
                s.findings.clear();
                s.feedback.clear();
            });
            active_revision = Some(revision);
        }
        let cycle = run_cycle(ctx, run_id, fanout, review_limit, revision).fuse();
        futures::pin_mut!(cycle);
        let result = temporalio_sdk::workflows::select! {
            changed = ctx.wait_condition(|s| s.brief.as_ref().is_some_and(|b| b.revision != revision)) => { changed?; None },
            result = cycle => Some(result?),
        };
        if let Some(Some(done)) = result {
            return Ok(done);
        }
    }
}
async fn run_cycle(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    fanout: usize,
    review_limit: u8,
    revision: u64,
) -> WorkflowResult<Option<ResearchResult>> {
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    let plan = ctx
        .execute_activity(
            ResearchActivities::call,
            request(ctx, run_id, Phase::Plan, None, None),
            activity_options(),
        )
        .await?;
    for batch in plan.tasks.chunks(fanout) {
        if !checkpoint(ctx, revision).await? {
            return Ok(None);
        }
        let fail_fast = ctx.patched("invalid-output-fail-fast-v1");
        let futures = batch.iter().map(|task| {
            ctx.execute_activity(
                ResearchActivities::call,
                request(ctx, run_id, Phase::Research, Some(task.clone()), None),
                activity_options(),
            )
        });
        let responses = if fail_fast {
            futures::future::try_join_all(futures).await?
        } else {
            futures::future::join_all(futures)
                .await
                .into_iter()
                .collect::<Result<Vec<_>, _>>()?
        };
        for response in responses {
            if let Some(finding) = response.finding {
                ctx.state_mut(|s| s.findings.push(finding));
            }
        }
    }
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    let draft = ctx
        .execute_activity(
            ResearchActivities::call,
            request(ctx, run_id, Phase::Draft, None, None),
            activity_options(),
        )
        .await?;
    let draft_id = draft.draft_id.expect("validated activity response");
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    let review = ctx
        .execute_activity(
            ResearchActivities::call,
            request(ctx, run_id, Phase::Review, None, Some(draft_id.clone())),
            activity_options(),
        )
        .await?;
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    ctx.state_mut(|s| s.cycles += 1);
    if !review.approved {
        if ctx.state(|s| s.cycles >= review_limit) {
            return Ok(Some(result(ctx, "review_limit", None, None)));
        }
        ctx.state_mut(|s| s.feedback.extend(review.feedback));
        return Ok(None);
    }
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    let approved_digest = review
        .approved_digest
        .clone()
        .expect("validated review digest");
    let mut publish = request(ctx, run_id, Phase::Publish, None, Some(draft_id));
    publish.cycle -= 1;
    let published = ctx
        .execute_activity(ResearchActivities::call, publish, activity_options())
        .await?;
    if published.approved_digest.as_deref() != Some(approved_digest.as_str()) {
        return Err(
            temporalio_common::error::ApplicationFailure::new(std::io::Error::other(
                "published digest differs from approval",
            ))
            .into(),
        );
    }
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    Ok(Some(result(
        ctx,
        "completed",
        published.artifact_id,
        Some(approved_digest),
    )))
}
fn terminal_failure_status(error: &temporalio_sdk::WorkflowTermination) -> Option<&'static str> {
    if let temporalio_sdk::WorkflowTermination::Failed(OutgoingWorkflowError::ActivityExecution(
        activity,
    )) = error
    {
        if let Some(IncomingError::Application(failure)) = activity.reason() {
            if failure.is_non_retryable() {
                return match failure.type_name() {
                    Some("INVALID_AGENT_OUTPUT") => Some("invalid_agent_output"),
                    Some("INVALID_ACTIVITY_RESPONSE") => Some("invalid_activity_response"),
                    _ => None,
                };
            }
        }
    }
    None
}
fn terminal_activity_error(kind: &str, message: &'static str) -> ActivityError {
    ApplicationFailure::builder(std::io::Error::other(message))
        .type_name(kind.to_owned())
        .non_retryable(true)
        .build()
        .into()
}
fn invalid_output_response(status: reqwest::StatusCode, body: &[u8]) -> bool {
    if status != reqwest::StatusCode::UNPROCESSABLE_ENTITY {
        return false;
    }
    let Ok(value) = serde_json::from_slice::<serde_json::Value>(body) else {
        return false;
    };
    value
        .get("error")
        .and_then(|v| v.get("code"))
        .and_then(|v| v.as_str())
        == Some("INVALID_AGENT_OUTPUT")
        && value
            .get("error")
            .and_then(|v| v.get("retryable"))
            .and_then(|v| v.as_bool())
            == Some(false)
}
fn activity_options() -> ActivityOptions {
    ActivityOptions::start_to_close_timeout(Duration::from_secs(120))
}

pub struct ResearchActivities;
#[activities]
impl ResearchActivities {
    #[activity]
    pub async fn call(
        ctx: ActivityContext,
        request: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        let url = std::env::var("RESEARCH_ACTIVITY_URL").map_err(ActivityError::from)?;
        let token = std::env::var("RESEARCH_ACTIVITY_TOKEN").map_err(ActivityError::from)?;
        if token.len() < 32 {
            return Err(std::io::Error::other("invalid activity token").into());
        }
        let info = ctx.info();
        let run_id = info
            .workflow_run_id
            .as_deref()
            .ok_or_else(|| std::io::Error::other("missing workflow run id"))?;
        let idempotency_key = format!("{}:{}", run_id, info.activity_id);
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(90))
            .build()
            .map_err(ActivityError::from)?;
        let response = client
            .post(url)
            .bearer_auth(token)
            .header("Idempotency-Key", idempotency_key)
            .json(&request)
            .send()
            .await
            .map_err(ActivityError::from)?;
        let status = response.status();
        const LIMIT: usize = 1_048_576;
        let mut body = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(ActivityError::from)?;
            if body.len().saturating_add(chunk.len()) > LIMIT {
                if status.is_success() {
                    return Err(terminal_activity_error(
                        "INVALID_ACTIVITY_RESPONSE",
                        "Research activity returned an invalid response",
                    ));
                }
                return Err(std::io::Error::other("activity response too large").into());
            }
            body.extend_from_slice(&chunk);
        }
        decode_activity_response(status, &request.phase, &body)
    }
}
fn decode_activity_response(
    status: reqwest::StatusCode,
    phase: &Phase,
    body: &[u8],
) -> Result<PhaseResponse, ActivityError> {
    if invalid_output_response(status, body) {
        return Err(terminal_activity_error(
            "INVALID_AGENT_OUTPUT",
            "Research agent returned invalid output",
        ));
    }
    if !status.is_success() {
        return Err(
            std::io::Error::other(format!("Research activity returned HTTP {status}")).into(),
        );
    }
    decode_activity_success(phase, body)
}
fn decode_activity_success(phase: &Phase, body: &[u8]) -> Result<PhaseResponse, ActivityError> {
    let invalid = || {
        terminal_activity_error(
            "INVALID_ACTIVITY_RESPONSE",
            "Research activity returned an invalid response",
        )
    };
    let result: PhaseResponse = serde_json::from_slice(body).map_err(|_| invalid())?;
    if !valid_response(phase, &result) {
        return Err(invalid());
    }
    Ok(result)
}
fn valid_revision(current: Option<&Brief>, incoming: &Brief) -> bool {
    incoming.revision == incoming.instructions.len() as u64
        && incoming.instructions.iter().all(|s| !s.trim().is_empty())
        && current.is_none_or(|old| {
            incoming.revision > old.revision && incoming.instructions.starts_with(&old.instructions)
        })
}
fn valid_response(phase: &Phase, value: &PhaseResponse) -> bool {
    let present = |v: &Option<String>| v.as_ref().is_some_and(|s| !s.trim().is_empty());
    match phase {
        Phase::Plan => {
            !value.tasks.is_empty()
                && value.tasks.len() <= MAX_FANOUT
                && value.tasks.iter().all(|s| !s.trim().is_empty())
        }
        Phase::Research => present(&value.finding),
        Phase::Draft => present(&value.draft_id),
        Phase::Review => {
            (value.approved && valid_digest(&value.approved_digest))
                || (!value.approved && !value.feedback.is_empty())
        }
        Phase::Publish => present(&value.artifact_id) && valid_digest(&value.approved_digest),
        Phase::Cancel => value.approved,
    }
}

fn valid_digest(value: &Option<String>) -> bool {
    value
        .as_ref()
        .is_some_and(|s| s.len() == 64 && s.bytes().all(|c| c.is_ascii_hexdigit()))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ordered_revisions_cannot_rewrite_history() {
        let first = Brief {
            revision: 1,
            instructions: vec!["first".into()],
        };
        let next = Brief {
            revision: 2,
            instructions: vec!["first".into(), "correction".into()],
        };
        assert!(valid_revision(Some(&first), &next));
        assert!(!valid_revision(Some(&next), &next));
        let rewritten = Brief {
            revision: 2,
            instructions: vec!["changed".into(), "correction".into()],
        };
        assert!(!valid_revision(Some(&first), &rewritten));
    }
    #[test]
    fn only_explicit_invalid_agent_output_is_non_retryable() {
        let expected = br#"{"error":{"code":"INVALID_AGENT_OUTPUT","retryable":false}}"#;
        assert!(invalid_output_response(
            reqwest::StatusCode::UNPROCESSABLE_ENTITY,
            expected
        ));
        for body in [
            br#"{"error":{"code":"OTHER","retryable":false}}"#.as_slice(),
            br#"{"error":{"code":"INVALID_AGENT_OUTPUT","retryable":true}}"#,
            b"not json",
        ] {
            assert!(!invalid_output_response(
                reqwest::StatusCode::UNPROCESSABLE_ENTITY,
                body
            ));
        }
        assert!(!invalid_output_response(
            reqwest::StatusCode::BAD_GATEWAY,
            expected
        ));
        assert!(!invalid_output_response(reqwest::StatusCode::OK, expected));
    }
    #[test]
    fn response_mapping_retries_transient_http_failures() {
        let body = br#"{"error":{"code":"INVALID_AGENT_OUTPUT","retryable":false}}"#;
        for status in [
            reqwest::StatusCode::BAD_GATEWAY,
            reqwest::StatusCode::SERVICE_UNAVAILABLE,
        ] {
            match decode_activity_response(status, &Phase::Plan, body).unwrap_err() {
                ActivityError::Application(failure) => assert!(!failure.is_non_retryable()),
                _ => panic!("expected retryable application error"),
            }
        }
        match decode_activity_response(
            reqwest::StatusCode::UNPROCESSABLE_ENTITY,
            &Phase::Plan,
            body,
        )
        .unwrap_err()
        {
            ActivityError::Application(failure) => {
                assert_eq!(failure.type_name(), Some("INVALID_AGENT_OUTPUT"));
                assert!(failure.is_non_retryable());
            }
            _ => panic!("expected non-retryable application error"),
        }
    }
    #[test]
    fn malformed_success_has_typed_nonretryable_error() {
        for body in [b"broken".as_slice(), br#"{}"#] {
            let error = decode_activity_success(&Phase::Plan, body).unwrap_err();
            match error {
                ActivityError::Application(failure) => {
                    assert_eq!(failure.type_name(), Some("INVALID_ACTIVITY_RESPONSE"));
                    assert!(failure.is_non_retryable());
                }
                _ => panic!("expected application failure"),
            }
        }
    }
    #[test]
    fn no_phase_accepts_an_empty_or_unconfirmed_success() {
        let empty = PhaseResponse::default();
        for phase in [
            Phase::Plan,
            Phase::Research,
            Phase::Draft,
            Phase::Review,
            Phase::Publish,
            Phase::Cancel,
        ] {
            assert!(!valid_response(&phase, &empty));
        }
        let digest = "a".repeat(64);
        let review = PhaseResponse {
            approved: true,
            approved_digest: Some(digest.clone()),
            ..Default::default()
        };
        assert!(valid_response(&Phase::Review, &review));
        let publication = PhaseResponse {
            artifact_id: Some("artifact".into()),
            approved_digest: Some(digest),
            ..Default::default()
        };
        assert!(valid_response(&Phase::Publish, &publication));
        assert!(valid_response(
            &Phase::Cancel,
            &PhaseResponse {
                approved: true,
                ..Default::default()
            }
        ));
    }
}
