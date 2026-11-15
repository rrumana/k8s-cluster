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

pub const DEFAULT_FANOUT: usize = 14;
pub const MAX_FANOUT: usize = 14;
pub const MAX_PLANNED_TASKS: usize = 56;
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
    soft_due: bool,
    partial: bool,
    gaps: Vec<String>,
    finalized_cycle: Option<u8>,
    base_draft_id: Option<String>,
    base_digest: Option<String>,
    base_proposals: Vec<String>,
    scoped: bool,
    search_cap: u16,
    searches_used: u16,
    clarified_revision: Option<u64>,
    noninteractive: bool,
    incremental: bool,
    snapshot_id: Option<String>,
    snapshot_digest: Option<String>,
    answer_contract: Option<agent_core::protocol::AnswerContract>,
    review_issues: Vec<agent_core::protocol::ReviewIssue>,
    review_action: Option<agent_core::protocol::ReviewAction>,
    early_approval: Option<EarlyApproval>,
    provisional_cycle: Option<u8>,
    planning_spent: Duration,
    planning_started: Option<std::time::SystemTime>,
}

#[derive(Clone)]
struct EarlyApproval {
    draft: String,
    digest: String,
    snapshot: String,
    snapshot_digest: String,
    findings: Vec<String>,
    gaps: Vec<String>,
    cycle: u8,
    revision: u64,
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
        let adaptive = ctx.patched("adaptive-partial-research-v1");
        let scoped = adaptive && ctx.patched("clarified-scoped-research-v1");
        let incremental = scoped && input.incremental && ctx.patched("incremental-evidence-v1");
        if scoped {
            ctx.state_mut(|s| {
                s.scoped = true;
                s.incremental = incremental;
                s.noninteractive = input.noninteractive;
                s.search_cap = (input.profile.budget_seconds / 12).clamp(16, 512) as u16;
            });
            let preflight = clarification_preflight(ctx, &run_id, input.noninteractive).fuse();
            futures::pin_mut!(preflight);
            let preflight_result = temporalio_sdk::workflows::select! {
                result = preflight => Some(result),
                cancelled = ctx.wait_condition(|s| s.cancelled) => { cancelled?; None },
            };
            match preflight_result {
                Some(Ok(true)) => (),
                Some(Ok(false)) => return Ok(result(ctx, "clarification_required", None, None)),
                other => {
                    ctx.execute_activity(
                        ResearchActivities::call,
                        cleanup_request(&run_id),
                        activity_options(),
                    )
                    .await?;
                    return match other {
                        None => Ok(result(ctx, "cancelled", None, None)),
                        Some(Err(error)) if terminal_failure_status(&error).is_some() => Ok(
                            result(ctx, terminal_failure_status(&error).unwrap(), None, None),
                        ),
                        Some(Err(error)) => Err(error),
                        Some(Ok(_)) => unreachable!(),
                    };
                }
            }
        }
        let outcome = {
            let work = async {
                if adaptive {
                    let reserve = Duration::from_secs(1200).min(budget / 2);
                    let clock = async {
                        let _ = ctx.timer(budget - reserve).await;
                        ctx.state_mut(|s| s.soft_due = true);
                        futures::future::pending::<()>().await;
                    }
                    .fuse();
                    let research = run_research_v2(ctx, &run_id, fanout, review_limit).fuse();
                    futures::pin_mut!(clock, research);
                    if incremental {
                        let fallback = async {
                            let _ = ctx.timer(budget.saturating_sub(Duration::from_secs(120))).await;
                            ctx.wait_condition(|s| s.early_approval.is_some() && !s.paused).await
                        }.fuse();
                        futures::pin_mut!(fallback);
                        temporalio_sdk::workflows::select! {
                            result = research => match result {
                                Err(error) if terminal_failure_status(&error) != Some("planning_budget_exhausted") && ctx.state(|s| s.early_approval.is_some()) => fallback_early(ctx, &run_id).await.or(Err(error)),
                                Ok(value) if matches!(value.status.as_str(), "review_limit" | "review_unresolved") && ctx.state(|s| s.early_approval.is_some()) => {
                                    fallback_early(ctx, &run_id).await.or(Ok(value))
                                },
                                other => other,
                            },
                            _ = clock => unreachable!(),
                            ready = fallback => { ready?; fallback_early(ctx, &run_id).await },
                        }
                    } else {
                        temporalio_sdk::workflows::select! {
                            result = research => result,
                            _ = clock => unreachable!(),
                        }
                    }
                } else {
                    run_research(ctx, &run_id, fanout, review_limit).await
                }
            }
            .fuse();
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
                let phase = if adaptive {
                    cleanup_request(&run_id)
                } else {
                    request(ctx, &run_id, Phase::Cancel, None, None)
                };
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

async fn fallback_early(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
) -> WorkflowResult<ResearchResult> {
    let early = ctx.state(|s| s.early_approval.clone()).ok_or_else(|| {
        terminal_workflow_error("INVALID_ACTIVITY_RESPONSE", "approved fallback missing")
    })?;
    let mut finalize = request_v2(
        ctx,
        run_id,
        Phase::Finalize,
        None,
        Some(early.draft.clone()),
    )?;
    finalize.fallback = true;
    finalize.partial = true;
    finalize.cycle = early.cycle;
    finalize.base_digest = Some(early.digest.clone());
    finalize.snapshot_id = Some(early.snapshot.clone());
    finalize.snapshot_digest = Some(early.snapshot_digest.clone());
    finalize.findings = early.findings.clone();
    finalize.gaps = early.gaps.clone();
    ensure_v2_request_size(&finalize)?;
    let sealed = ctx
        .execute_activity(ResearchActivities::call, finalize, activity_options())
        .await?;
    if sealed.snapshot_id.as_deref() != Some(early.snapshot.as_str())
        || sealed.snapshot_digest.as_deref() != Some(early.snapshot_digest.as_str())
        || sealed.findings != early.findings
        || sealed.gaps != early.gaps
    {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "fallback seal differs from approval",
        ));
    }
    if !checkpoint(ctx, early.revision).await? {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "fallback revision changed",
        ));
    }
    ctx.state_mut(|s| {
        s.findings = early.findings;
        s.gaps = early.gaps;
        s.partial = true;
        s.snapshot_id = Some(early.snapshot);
        s.snapshot_digest = Some(early.snapshot_digest);
        s.base_draft_id = Some(early.draft.clone());
        s.base_digest = Some(early.digest.clone());
        s.finalized_cycle = Some(early.cycle);
    });
    let published = ctx
        .execute_activity(
            ResearchActivities::call,
            request_v2(ctx, run_id, Phase::Publish, None, Some(early.draft))?,
            activity_options(),
        )
        .await?;
    if published.approved_digest.as_deref() != Some(early.digest.as_str()) {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "fallback publication differs from approval",
        ));
    }
    if !checkpoint(ctx, early.revision).await? {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "fallback revision changed",
        ));
    }
    Ok(result(
        ctx,
        "completed",
        published.artifact_id,
        Some(early.digest),
    ))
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
        partial: s.partial,
        gaps: s.gaps.clone(),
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
        partial: false,
        gaps: Vec::new(),
        max_tasks: None,
        evidence_refs: false,
        wrapping_up: false,
        scoped_planning: false,
        work: None,
        search_budget_remaining: None,
        incremental: false,
        fallback: false,
        slice: 0,
        checkpoint: None,
        snapshot_id: None,
        snapshot_digest: None,
        answer_contract: None,
        review_issues: Vec::new(),
        review_action: None,
        next_action: None,
        proposals: Vec::new(),
        base_digest: None,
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
// New schedules are isolated behind a single replay marker in `run`.
fn request_v2(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    phase: Phase,
    task: Option<String>,
    draft_id: Option<String>,
) -> WorkflowResult<PhaseRequest> {
    let mut value = request(ctx, run_id, phase, task, draft_id);
    value.evidence_refs = true;
    value.max_tasks = (phase == Phase::Plan).then_some(MAX_PLANNED_TASKS as u8);
    ctx.state(|s| {
        value.partial = s.partial;
        if s.scoped {
            value.scoped_planning = true;
            let remaining = s.search_cap.saturating_sub(s.searches_used);
            value.search_budget_remaining = Some(if phase == Phase::Plan && s.cycles == 0 {
                remaining.min((s.search_cap * 3 / 4).saturating_sub(s.searches_used))
            } else {
                remaining
            });
        }
        value.wrapping_up = s.soft_due;
        value.incremental = s.incremental;
        value.snapshot_id = s.snapshot_id.clone();
        value.snapshot_digest = s.snapshot_digest.clone();
        value.answer_contract = s.answer_contract.clone();
        value.review_issues = s.review_issues.clone();
        value.review_action = s.review_action;
        value.gaps = s.gaps.clone();
        if matches!(phase, Phase::Review | Phase::Publish) {
            value.proposals = s.base_proposals.clone();
        }
        if value.draft_id.is_none()
            && matches!(
                phase,
                Phase::Plan | Phase::Draft | Phase::Edit | Phase::Assemble
            )
        {
            value.draft_id = s.base_draft_id.clone();
        }
        if value.draft_id.is_some() {
            value.base_digest = s.base_digest.clone();
        }
        if matches!(
            phase,
            Phase::Draft | Phase::Edit | Phase::Assemble | Phase::Review | Phase::Publish
        ) && let Some(cycle) = s.finalized_cycle
        {
            value.cycle = cycle;
        }
    });
    ensure_v2_request_size(&value)?;
    Ok(value)
}

const MAX_V2_REQUEST_BYTES: usize = 1024 * 1024;
fn ensure_v2_request_size(value: &PhaseRequest) -> WorkflowResult<()> {
    let bytes = serde_json::to_vec(value).map_err(|_| {
        terminal_workflow_error(
            "EVIDENCE_CONTEXT_LIMIT",
            "research request cannot be serialized",
        )
    })?;
    if bytes.len() > MAX_V2_REQUEST_BYTES {
        return Err(terminal_workflow_error(
            "EVIDENCE_CONTEXT_LIMIT",
            "research request exceeds the evidence context limit",
        ));
    }
    Ok(())
}

// Cancel is authorized by run ID and intentionally skips brief matching in the
// service. Keep it small even when the run's accumulated state is oversized.
fn cleanup_request(run_id: &str) -> PhaseRequest {
    PhaseRequest {
        run_id: run_id.to_owned(),
        phase: Phase::Cancel,
        brief: Brief {
            revision: 1,
            instructions: vec!["confirmed cleanup".into()],
        },
        cycle: 1,
        task: None,
        findings: Vec::new(),
        feedback: Vec::new(),
        draft_id: None,
        partial: false,
        gaps: Vec::new(),
        max_tasks: None,
        evidence_refs: false,
        wrapping_up: false,
        scoped_planning: false,
        work: None,
        search_budget_remaining: None,
        incremental: false,
        fallback: false,
        slice: 0,
        checkpoint: None,
        snapshot_id: None,
        snapshot_digest: None,
        answer_contract: None,
        review_issues: Vec::new(),
        review_action: None,
        next_action: None,
        proposals: Vec::new(),
        base_digest: None,
    }
}

fn start_planning_clock(
    ctx: &WorkflowContext<ResearchWorkflow>,
    cap: Duration,
) -> WorkflowResult<Duration> {
    let now = ctx.workflow_time().ok_or_else(|| {
        terminal_workflow_error("INVALID_ACTIVITY_RESPONSE", "workflow clock unavailable")
    })?;
    let remaining = ctx.state(|s| Duration::from_secs(300).saturating_sub(s.planning_spent));
    if remaining.is_zero() {
        return Err(terminal_workflow_error(
            "PLANNING_BUDGET_EXHAUSTED",
            "planning budget exhausted",
        ));
    }
    ctx.state_mut(|s| s.planning_started = Some(now));
    Ok(remaining.min(cap))
}

fn stop_planning_clock(ctx: &WorkflowContext<ResearchWorkflow>) -> WorkflowResult<()> {
    let now = ctx.workflow_time().ok_or_else(|| {
        terminal_workflow_error("INVALID_ACTIVITY_RESPONSE", "workflow clock unavailable")
    })?;
    ctx.state_mut(|s| {
        if let Some(start) = s.planning_started.take() {
            s.planning_spent = s
                .planning_spent
                .saturating_add(now.duration_since(start).unwrap_or_default());
        }
    });
    Ok(())
}

async fn clarification_preflight(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    noninteractive: bool,
) -> WorkflowResult<bool> {
    loop {
        ctx.wait_condition(|s| !s.paused || s.cancelled).await?;
        if ctx.state(|s| s.cancelled) {
            futures::future::pending::<()>().await;
        }
        let revision = ctx.state(|s| s.brief.as_ref().unwrap().revision);
        let incremental = ctx.state(|s| s.incremental);
        let limit = if incremental {
            start_planning_clock(ctx, Duration::from_secs(120))?
        } else {
            Duration::from_secs(1200)
        };
        let clarify = ctx
            .execute_activity(
                ResearchActivities::call,
                request_v2(ctx, run_id, Phase::Clarify, None, None)?,
                activity_options(),
            )
            .fuse();
        futures::pin_mut!(clarify);
        let response = temporalio_sdk::workflows::select! {
            changed = ctx.wait_condition(|s| s.brief.as_ref().is_some_and(|b| b.revision != revision)) => { changed?; None },
            response = clarify => Some(response?),
            _ = ctx.timer(limit) => {
                if incremental { stop_planning_clock(ctx)?; return Err(terminal_workflow_error("PLANNING_BUDGET_EXHAUSTED", "planning budget exhausted")); }
                return Err(terminal_workflow_error("CLARIFICATION_TIMEOUT", "clarification did not complete within its activity budget"));
            },
        };
        if incremental {
            stop_planning_clock(ctx)?;
        }
        let Some(response) = response else { continue };
        let Some(used) = response.searches_used else {
            return Err(terminal_workflow_error(
                "INVALID_ACTIVITY_RESPONSE",
                "clarification omitted search accounting",
            ));
        };
        if ctx.state(|s| used < s.searches_used || used > s.search_cap) {
            return Err(terminal_workflow_error(
                "INVALID_ACTIVITY_RESPONSE",
                "invalid cumulative search accounting",
            ));
        }
        ctx.state_mut(|s| s.searches_used = used);
        if response.questions.is_empty() {
            ctx.state_mut(|s| s.clarified_revision = Some(revision));
            return Ok(true);
        }
        if noninteractive {
            return Ok(false);
        }
        ctx.wait_condition(|s| {
            s.cancelled || s.brief.as_ref().is_some_and(|b| b.revision != revision)
        })
        .await?;
    }
}

async fn run_research_v2(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    fanout: usize,
    review_limit: u8,
) -> WorkflowResult<ResearchResult> {
    let mut active_revision = None;
    loop {
        ctx.wait_condition(|s| !s.paused || s.cancelled || s.soft_due)
            .await?;
        if ctx.state(|s| s.cancelled) {
            futures::future::pending::<()>().await;
        }
        let revision = ctx.state(|s| s.brief.as_ref().unwrap().revision);
        if active_revision != Some(revision) {
            ctx.state_mut(|s| {
                s.findings.clear();
                s.feedback.clear();
                s.partial = false;
                s.gaps.clear();
                s.finalized_cycle = None;
                s.base_draft_id = None;
                s.base_digest = None;
                s.base_proposals.clear();
                s.snapshot_id = None;
                s.snapshot_digest = None;
                s.answer_contract = None;
                s.review_issues.clear();
                s.review_action = None;
                s.early_approval = None;
                s.provisional_cycle = None;
            });
            active_revision = Some(revision);
        }
        if ctx.state(|s| s.scoped && s.clarified_revision != Some(revision)) {
            if !clarification_preflight(ctx, run_id, ctx.state(|s| s.noninteractive)).await? {
                return Ok(result(ctx, "clarification_required", None, None));
            }
            // A clarification answer advances the revision; restart the loop so
            // stale findings and draft state are reset for that exact revision.
            if ctx.state(|s| s.brief.as_ref().unwrap().revision != revision) {
                continue;
            }
        }
        let cycle = run_cycle_v2(ctx, run_id, fanout, review_limit, revision).fuse();
        futures::pin_mut!(cycle);
        let done = temporalio_sdk::workflows::select! {
            changed = ctx.wait_condition(|s| s.brief.as_ref().is_some_and(|b| b.revision != revision)) => { changed?; if ctx.state(|s| s.incremental && s.planning_started.is_some()) { stop_planning_clock(ctx)?; } None },
            result = cycle => Some(result?),
        };
        if let Some(Some(done)) = done {
            return Ok(done);
        }
    }
}

async fn run_scoped_packets(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    fanout: usize,
    revision: u64,
    mut pending: Vec<agent_core::protocol::WorkPacket>,
) -> WorkflowResult<Vec<String>> {
    use std::collections::{BTreeMap, BTreeSet};
    let allocated: u32 = pending
        .iter()
        .map(|w| u32::from(w.effort.search_limit()))
        .sum();
    let allowed = ctx.state(|s| {
        let remaining = s.search_cap.saturating_sub(s.searches_used);
        if s.cycles == 0 {
            remaining.min((s.search_cap * 3 / 4).saturating_sub(s.searches_used))
        } else {
            remaining
        }
    });
    if pending.len() > MAX_PLANNED_TASKS || allocated > u32::from(allowed) {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "scoped plan exceeds the search budget",
        ));
    }
    let ids: BTreeSet<String> = pending.iter().map(|w| w.id.clone()).collect();
    if ids.len() != pending.len()
        || pending
            .iter()
            .any(|w| w.id.is_empty() || w.depends_on.iter().any(|d| !ids.contains(d) || d == &w.id))
    {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "invalid scoped dependency graph",
        ));
    }
    let mut done = BTreeMap::<String, String>::new();
    let mut failed = BTreeSet::<String>::new();
    let mut gaps = Vec::new();
    let mut running = Vec::new();
    loop {
        let mut i = 0;
        while i < pending.len() {
            if pending[i].depends_on.iter().any(|d| failed.contains(d)) {
                let packet = pending.remove(i);
                gaps.push(format!(
                    "Skipped {}: prerequisite evidence was unavailable",
                    packet.task
                ));
                failed.insert(packet.id);
            } else {
                i += 1;
            }
        }
        while running.len() < fanout && !ctx.state(|s| s.soft_due || s.paused || s.cancelled) {
            let Some(index) = pending
                .iter()
                .position(|w| w.depends_on.iter().all(|d| done.contains_key(d)))
            else {
                break;
            };
            let packet = pending.remove(index);
            let mut req = request_v2(
                ctx,
                run_id,
                Phase::Research,
                Some(packet.task.clone()),
                None,
            )?;
            for dependency in &packet.depends_on {
                if let Some(reference) = done.get(dependency)
                    && !req.findings.contains(reference)
                {
                    req.findings.push(reference.clone());
                }
            }
            req.work = Some(packet.clone());
            ensure_v2_request_size(&req)?;
            running.push((
                packet,
                Box::pin(ctx.execute_activity(ResearchActivities::call, req, activity_options())),
            ));
        }
        if ctx.state(|s| s.soft_due) {
            for packet in pending.drain(..) {
                gaps.push(format!(
                    "Not started before synthesis reserve: {}",
                    packet.task
                ));
            }
            break;
        }
        if running.is_empty() {
            if pending.is_empty() {
                break;
            }
            if ctx.state(|s| s.paused) {
                if !checkpoint(ctx, revision).await? {
                    return Ok(gaps);
                }
                continue;
            }
            return Err(terminal_workflow_error(
                "INVALID_ACTIVITY_RESPONSE",
                "scoped dependency graph has a cycle",
            ));
        }
        let next = std::future::poll_fn(|cx| {
            for (i, (_, future)) in running.iter_mut().enumerate() {
                if let std::task::Poll::Ready(value) = future.as_mut().poll(cx) {
                    let (packet, _) = running.remove(i);
                    return std::task::Poll::Ready((packet, value));
                }
            }
            std::task::Poll::Pending
        })
        .fuse();
        futures::pin_mut!(next);
        let response = temporalio_sdk::workflows::select! {
            due = ctx.wait_condition(|s| s.soft_due) => { due?; None },
            response = next => Some(response),
        };
        match response {
            None => {
                for packet in pending.drain(..) {
                    gaps.push(format!(
                        "Not started before synthesis reserve: {}",
                        packet.task
                    ));
                }
                break;
            }
            Some((packet, Ok(value))) => {
                done.insert(packet.id, value.finding.expect("validated finding"));
            }
            Some((packet, Err(error))) if matches!(error.reason(), Some(IncomingError::Application(f)) if f.is_non_retryable() && f.type_name() == Some("INVALID_AGENT_OUTPUT")) =>
            {
                // Finalize records this operation's authoritative failure gap.
                failed.insert(packet.id);
            }
            Some((_, Err(error))) => return Err(error.into()),
        }
    }
    Ok(gaps)
}

/// Poll durable packet slices without treating a timeout as a completed remote task.
async fn run_incremental_packets(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    fanout: usize,
    revision: u64,
    packets: Vec<agent_core::protocol::WorkPacket>,
) -> WorkflowResult<Vec<String>> {
    use agent_core::protocol::{SliceState, WorkPacket};
    use std::collections::{BTreeMap, BTreeSet, VecDeque};

    type Slice = (WorkPacket, u16, Option<String>, Option<String>);
    let allowed = ctx.state(|s| {
        let remaining = s.search_cap.saturating_sub(s.searches_used);
        if s.cycles == 0 {
            remaining.min((s.search_cap * 3 / 4).saturating_sub(s.searches_used))
        } else {
            remaining
        }
    });
    let ids: BTreeSet<_> = packets.iter().map(|p| p.id.clone()).collect();
    if packets.len() > MAX_PLANNED_TASKS
        || ids.len() != packets.len()
        || packets
            .iter()
            .map(|p| u32::from(p.effort.search_limit()))
            .sum::<u32>()
            > u32::from(allowed)
        || packets
            .iter()
            .any(|p| p.id.is_empty() || p.depends_on.iter().any(|d| d == &p.id || !ids.contains(d)))
    {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "invalid scoped plan",
        ));
    }
    let mut pending: VecDeque<Slice> = packets.into_iter().map(|p| (p, 0, None, None)).collect();
    let mut done = BTreeMap::<String, String>::new();
    let mut failed = BTreeSet::<String>::new();
    let mut gaps = Vec::new();
    let mut running = Vec::new();
    let mut provisional = false;
    loop {
        let mut i = 0;
        while i < pending.len() {
            if pending[i].0.depends_on.iter().any(|d| failed.contains(d)) {
                let (packet, _, _, _) = pending.remove(i).expect("valid index");
                gaps.push(format!(
                    "Skipped {}: prerequisite evidence was unavailable",
                    packet.task
                ));
                failed.insert(packet.id);
            } else {
                i += 1;
            }
        }
        while running.len() < fanout && !ctx.state(|s| s.soft_due || s.paused || s.cancelled) {
            let Some(index) = pending
                .iter()
                .position(|(p, _, _, _)| p.depends_on.iter().all(|d| done.contains_key(d)))
            else {
                break;
            };
            let (packet, slice, prior, next_action) = pending.remove(index).expect("valid index");
            let mut req = request_v2(
                ctx,
                run_id,
                Phase::Research,
                Some(packet.task.clone()),
                None,
            )?;
            for dependency in &packet.depends_on {
                if let Some(reference) = done.get(dependency)
                    && !req.findings.contains(reference)
                {
                    req.findings.push(reference.clone());
                }
            }
            req.work = Some(packet.clone());
            req.slice = slice;
            req.checkpoint = prior.clone();
            req.next_action = next_action;
            ensure_v2_request_size(&req)?;
            running.push((
                packet,
                slice,
                prior,
                Box::pin(ctx.execute_activity(ResearchActivities::call, req, activity_options())),
            ));
        }
        if ctx.state(|s| s.soft_due) {
            for (packet, _, _, _) in pending.drain(..) {
                gaps.push(format!(
                    "Not started before synthesis reserve: {}",
                    packet.task
                ));
            }
            break;
        }
        if running.is_empty() {
            if pending.is_empty() {
                break;
            }
            if ctx.state(|s| s.paused) {
                if !checkpoint(ctx, revision).await? {
                    return Ok(gaps);
                }
                continue;
            }
            return Err(terminal_workflow_error(
                "INVALID_ACTIVITY_RESPONSE",
                "scoped dependency graph has a cycle",
            ));
        }
        let next = std::future::poll_fn(|cx| {
            for (i, (_, _, _, future)) in running.iter_mut().enumerate() {
                if let std::task::Poll::Ready(value) = future.as_mut().poll(cx) {
                    let (packet, slice, prior, _) = running.remove(i);
                    return std::task::Poll::Ready((packet, slice, prior, value));
                }
            }
            std::task::Poll::Pending
        })
        .fuse();
        let timer = ctx.timer(Duration::from_secs(300)).fuse();
        futures::pin_mut!(next, timer);
        enum Event<T> {
            Due,
            Snapshot,
            Finished(T),
        }
        let event = temporalio_sdk::workflows::select! {
            due = ctx.wait_condition(|s| s.soft_due) => { due?; Event::Due },
            _ = timer => Event::Snapshot,
            value = next => Event::Finished(value),
        };
        let mut refresh_snapshot = false;
        match event {
            Event::Due => continue,
            Event::Snapshot => {}
            Event::Finished((packet, slice, prior, Ok(value))) => match value.slice_state {
                Some(SliceState::Complete) => {
                    let finding = value
                        .checkpoint
                        .or(value.finding)
                        .filter(|f| !f.trim().is_empty() && f.len() <= 128)
                        .ok_or_else(|| {
                            terminal_workflow_error(
                                "INVALID_ACTIVITY_RESPONSE",
                                "completed packet has no accepted evidence",
                            )
                        })?;
                    refresh_snapshot = finding.starts_with("checkpoint:")
                        && pending
                            .iter()
                            .any(|(p, _, _, _)| p.depends_on.contains(&packet.id));
                    done.insert(packet.id, finding);
                }
                Some(SliceState::Continue) if slice < 2 => {
                    let next_checkpoint = value
                        .checkpoint
                        .filter(|c| !c.trim().is_empty())
                        .ok_or_else(|| {
                            terminal_workflow_error(
                                "INVALID_ACTIVITY_RESPONSE",
                                "continuation checkpoint missing",
                            )
                        })?;
                    if next_checkpoint.len() > 128 {
                        return Err(terminal_workflow_error(
                            "INVALID_ACTIVITY_RESPONSE",
                            "continuation checkpoint too large",
                        ));
                    }
                    if prior.as_deref() == Some(next_checkpoint.as_str()) {
                        return Err(terminal_workflow_error(
                            "INVALID_ACTIVITY_RESPONSE",
                            "continuation checkpoint did not advance",
                        ));
                    }
                    let next_action = value
                        .next_action
                        .filter(|v| !v.trim().is_empty())
                        .ok_or_else(|| {
                            terminal_workflow_error(
                                "INVALID_ACTIVITY_RESPONSE",
                                "continuation action missing",
                            )
                        })?;
                    if next_action.len() > 2048 {
                        return Err(terminal_workflow_error(
                            "INVALID_ACTIVITY_RESPONSE",
                            "continuation action too large",
                        ));
                    }
                    pending.push_back((
                        packet,
                        slice + 1,
                        Some(next_checkpoint),
                        Some(next_action),
                    ));
                }
                Some(SliceState::Continue | SliceState::NoProgress | SliceState::Blocked) => {
                    gaps.push(format!(
                        "Research stopped before completing: {}",
                        packet.task
                    ));
                    failed.insert(packet.id);
                }
                None => {
                    return Err(terminal_workflow_error(
                        "INVALID_ACTIVITY_RESPONSE",
                        "slice status missing",
                    ));
                }
            },
            Event::Finished((packet, _, _, Err(error))) if matches!(error.reason(), Some(IncomingError::Application(f)) if f.is_non_retryable() && matches!(f.type_name(), Some("INVALID_AGENT_OUTPUT" | "SLICE_TIME_LIMIT"))) =>
            {
                let reason = if matches!(error.reason(), Some(IncomingError::Application(f)) if f.type_name() == Some("SLICE_TIME_LIMIT"))
                {
                    "Research reached its slice deadline; saved evidence was retained"
                } else {
                    "Research could not produce valid evidence"
                };
                gaps.push(format!("{reason}: {}", packet.task));
                failed.insert(packet.id);
            }
            Event::Finished((_, _, _, Err(error))) => return Err(error.into()),
        }
        if (refresh_snapshot || (!provisional && (!running.is_empty() || !pending.is_empty())))
            && !ctx.state(|s| s.soft_due)
        {
            let snapshot = ctx
                .execute_activity(
                    ResearchActivities::call,
                    request_v2(ctx, run_id, Phase::Snapshot, None, None)?,
                    activity_options(),
                )
                .await?;
            if !checkpoint(ctx, revision).await? {
                return Ok(gaps);
            }
            if refresh_snapshot && snapshot.findings.is_empty() {
                return Err(terminal_workflow_error(
                    "INVALID_ACTIVITY_RESPONSE",
                    "snapshot omitted dependency checkpoint",
                ));
            }
            if !snapshot.findings.is_empty() {
                if refresh_snapshot
                    && done
                        .values()
                        .filter(|v| v.starts_with("checkpoint:"))
                        .any(|v| !snapshot.findings.contains(v))
                {
                    return Err(terminal_workflow_error(
                        "INVALID_ACTIVITY_RESPONSE",
                        "snapshot omitted dependency checkpoint",
                    ));
                }
                ctx.state_mut(|s| {
                    s.findings = snapshot.findings;
                    s.gaps = snapshot.gaps;
                    s.partial = true;
                    s.snapshot_id = snapshot.snapshot_id;
                    s.snapshot_digest = snapshot.snapshot_digest;
                });
                if provisional {
                    continue;
                }
                let draft = ctx
                    .execute_activity(
                        ResearchActivities::call,
                        request_v2(ctx, run_id, Phase::Draft, None, None)?,
                        activity_options(),
                    )
                    .await?;
                if !checkpoint(ctx, revision).await? {
                    return Ok(gaps);
                }
                ctx.state_mut(|s| {
                    s.base_draft_id = draft.draft_id;
                    s.base_digest = draft.draft_digest;
                    s.provisional_cycle = Some(s.cycles + 1);
                });
                let draft_id = ctx.state(|s| s.base_draft_id.clone()).ok_or_else(|| {
                    terminal_workflow_error(
                        "INVALID_ACTIVITY_RESPONSE",
                        "provisional draft missing",
                    )
                })?;
                let review = ctx
                    .execute_activity(
                        ResearchActivities::call,
                        request_v2(ctx, run_id, Phase::Review, None, Some(draft_id.clone()))?,
                        activity_options(),
                    )
                    .await?;
                if !checkpoint(ctx, revision).await? {
                    return Ok(gaps);
                }
                if !valid_incremental_review(&review) {
                    return Err(terminal_workflow_error(
                        "INVALID_ACTIVITY_RESPONSE",
                        "invalid provisional review",
                    ));
                }
                ctx.state_mut(|s| {
                    if review.approved && review.approved_digest == s.base_digest {
                        if let (Some(digest), Some(snapshot), Some(snapshot_digest)) = (
                            s.base_digest.clone(),
                            s.snapshot_id.clone(),
                            s.snapshot_digest.clone(),
                        ) && s.partial
                            && !s.gaps.is_empty()
                        {
                            s.early_approval = Some(EarlyApproval {
                                draft: draft_id,
                                digest,
                                snapshot,
                                snapshot_digest,
                                findings: s.findings.clone(),
                                gaps: s.gaps.clone(),
                                cycle: s.cycles + 1,
                                revision: s.brief.as_ref().expect("initialized").revision,
                            });
                        }
                    } else if !review.approved {
                        s.feedback.extend(review.feedback);
                        s.review_issues = review.review_issues;
                        s.review_action = review.review_action;
                    }
                });
                provisional = true;
            }
        }
    }
    Ok(gaps)
}

async fn run_cycle_v2(
    ctx: &WorkflowContext<ResearchWorkflow>,
    run_id: &str,
    fanout: usize,
    review_limit: u8,
    revision: u64,
) -> WorkflowResult<Option<ResearchResult>> {
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    ctx.state_mut(|s| {
        if s.incremental && s.finalized_cycle.is_some_and(|cycle| cycle <= s.cycles) {
            s.finalized_cycle = None;
        }
    });
    let mut edit_tasks = Vec::new();
    let mut rewrite_required = ctx.state(|s| s.soft_due && s.base_draft_id.is_some());
    if !ctx.state(|s| s.soft_due) {
        let incremental = ctx.state(|s| s.incremental);
        let planning_limit = if incremental {
            Some(start_planning_clock(ctx, Duration::from_secs(180))?)
        } else {
            None
        };
        let plan = ctx
            .execute_activity(
                ResearchActivities::call,
                request_v2(ctx, run_id, Phase::Plan, None, None)?,
                activity_options(),
            )
            .fuse();
        futures::pin_mut!(plan);
        let plan = if let Some(limit) = planning_limit {
            let result = temporalio_sdk::workflows::select! {
                due = ctx.wait_condition(|s| s.soft_due) => { due?; None },
                result = plan => Some(result?),
                _ = ctx.timer(limit) => { stop_planning_clock(ctx)?; return Err(terminal_workflow_error("PLANNING_BUDGET_EXHAUSTED", "planning budget exhausted")); },
            };
            stop_planning_clock(ctx)?;
            result
        } else {
            temporalio_sdk::workflows::select! {
                due = ctx.wait_condition(|s| s.soft_due) => { due?; None },
                result = plan => Some(result?),
            }
        };
        if ctx.state(|s| s.scoped) {
            if let Some(plan) = plan {
                if !plan.questions.is_empty() {
                    if ctx.state(|s| s.noninteractive) {
                        return Ok(Some(result(ctx, "clarification_required", None, None)));
                    }
                    ctx.wait_condition(|s| {
                        s.cancelled || s.brief.as_ref().is_some_and(|b| b.revision != revision)
                    })
                    .await?;
                    return Ok(None);
                }
                edit_tasks = plan.edit_tasks.clone();
                rewrite_required = plan.rewrite_required;
                if ctx.state(|s| s.incremental) {
                    if ctx.state(|s| s.cycles == 0) && plan.work_packets.len() > 6 {
                        return Err(terminal_workflow_error(
                            "INVALID_ACTIVITY_RESPONSE",
                            "initial plan exceeds workstream limit",
                        ));
                    }
                    let contract = plan.answer_contract.clone().ok_or_else(|| {
                        terminal_workflow_error(
                            "INVALID_ACTIVITY_RESPONSE",
                            "answer contract missing",
                        )
                    })?;
                    ctx.state_mut(|s| s.answer_contract = Some(contract));
                }
                let dependency_gaps = if ctx.state(|s| s.incremental) {
                    run_incremental_packets(ctx, run_id, fanout, revision, plan.work_packets)
                        .await?
                } else {
                    run_scoped_packets(ctx, run_id, fanout, revision, plan.work_packets).await?
                };
                ctx.state_mut(|s| s.gaps.extend(dependency_gaps));
            } else {
                rewrite_required = ctx.state(|s| s.base_draft_id.is_some());
            }
        } else {
            let mut tasks = if let Some(plan) = plan {
                edit_tasks = plan.edit_tasks;
                rewrite_required = plan.rewrite_required;
                plan.tasks.into_iter()
            } else {
                // A planner interrupted at the reserve cannot prescribe targeted edits.
                rewrite_required = ctx.state(|s| s.base_draft_id.is_some());
                Vec::new().into_iter()
            };
            // Poll SDK futures directly: FuturesUnordered installs its own waker,
            // which the Temporal deterministic executor correctly rejects.
            let mut running = Vec::new();
            loop {
                while running.len() < fanout
                    && !ctx.state(|s| s.soft_due || s.paused || s.cancelled)
                {
                    let Some(task) = tasks.next() else {
                        break;
                    };
                    running.push(Box::pin(ctx.execute_activity(
                        ResearchActivities::call,
                        request_v2(ctx, run_id, Phase::Research, Some(task), None)?,
                        activity_options(),
                    )));
                }
                if ctx.state(|s| s.soft_due) || (running.is_empty() && tasks.len() == 0) {
                    break;
                }
                if running.is_empty() {
                    if !checkpoint(ctx, revision).await? {
                        return Ok(None);
                    }
                    continue;
                }
                let next = std::future::poll_fn(|cx| {
                    for (index, activity) in running.iter_mut().enumerate() {
                        if let std::task::Poll::Ready(value) = activity.as_mut().poll(cx) {
                            drop(running.remove(index));
                            return std::task::Poll::Ready(Some(value));
                        }
                    }
                    std::task::Poll::Pending
                })
                .fuse();
                futures::pin_mut!(next);
                let response = temporalio_sdk::workflows::select! {
                    due = ctx.wait_condition(|s| s.soft_due) => { due?; None },
                    response = next => response,
                };
                match response {
                    None => break,
                    Some(Ok(_)) => (), // Finalize reads the authoritative durable receipts.
                    Some(Err(error)) => {
                        if !matches!(error.reason(), Some(IncomingError::Application(f)) if f.is_non_retryable() && f.type_name() == Some("INVALID_AGENT_OUTPUT"))
                        {
                            return Err(error.into());
                        }
                    }
                }
            }
            drop(running);
        }
    }
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    let finalized = ctx
        .execute_activity(
            ResearchActivities::call,
            request_v2(ctx, run_id, Phase::Finalize, None, None)?,
            activity_options(),
        )
        .await?;
    if ctx.state(|s| s.scoped)
        && !ctx.state(|s| {
            finalized
                .searches_used
                .is_some_and(|used| used >= s.searches_used && used <= s.search_cap)
        })
    {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "invalid cumulative search accounting",
        ));
    }
    ctx.state_mut(|s| {
        if let Some(used) = finalized.searches_used {
            s.searches_used = used;
        }
        s.findings = finalized.findings;
        s.gaps = finalized.gaps;
        s.partial = !s.gaps.is_empty();
        s.finalized_cycle = Some(s.cycles + 1);
        if s.incremental {
            s.snapshot_id = finalized.snapshot_id;
            s.snapshot_digest = finalized.snapshot_digest;
        }
    });
    if ctx
        .state(|s| s.incremental && (s.snapshot_id.is_none() || !valid_digest(&s.snapshot_digest)))
    {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "sealed snapshot missing",
        ));
    }
    if ctx.state(|s| s.findings.is_empty()) {
        ctx.execute_activity(
            ResearchActivities::call,
            cleanup_request(run_id),
            activity_options(),
        )
        .await?;
        return Ok(Some(result(ctx, "insufficient_evidence", None, None)));
    }

    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    let reusable = ctx.state(|s| {
        s.early_approval.clone().filter(|early| {
            s.incremental
                && s.snapshot_id.as_deref() == Some(early.snapshot.as_str())
                && s.snapshot_digest.as_deref() == Some(early.snapshot_digest.as_str())
        })
    });
    if let Some(early) = reusable {
        let published = ctx
            .execute_activity(
                ResearchActivities::call,
                request_v2(ctx, run_id, Phase::Publish, None, Some(early.draft))?,
                activity_options(),
            )
            .await?;
        if published.approved_digest.as_deref() != Some(early.digest.as_str()) {
            return Err(terminal_workflow_error(
                "INVALID_ACTIVITY_RESPONSE",
                "published digest differs from approval",
            ));
        }
        if !checkpoint(ctx, revision).await? {
            return Ok(None);
        }
        return Ok(Some(result(
            ctx,
            "completed",
            published.artifact_id,
            Some(early.digest),
        )));
    }
    let has_base = ctx.state(|s| s.base_draft_id.is_some());
    // A provisional draft was written against an earlier, unsealed snapshot.
    // Re-synthesize it against the sealed manifest before final review.
    if ctx.state(|s| s.incremental && s.provisional_cycle == Some(s.cycles + 1)) && has_base {
        rewrite_required = true;
    }
    if !has_base && !edit_tasks.is_empty() {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "initial plan requested edits without a draft",
        ));
    }
    let mut proposals = Vec::new();
    let mut failed_edits = Vec::new();
    if has_base {
        let mut tasks = edit_tasks.into_iter();
        let mut running = Vec::new();
        loop {
            while running.len() < fanout && !ctx.state(|s| s.paused || s.cancelled) {
                let Some(task) = tasks.next() else {
                    break;
                };
                running.push((
                    task.clone(),
                    Box::pin(ctx.execute_activity(
                        ResearchActivities::call,
                        request_v2(ctx, run_id, Phase::Edit, Some(task), None)?,
                        activity_options(),
                    )),
                ));
            }
            if running.is_empty() && tasks.len() == 0 {
                break;
            }
            if running.is_empty() {
                if !checkpoint(ctx, revision).await? {
                    return Ok(None);
                }
                continue;
            }
            let next = std::future::poll_fn(|cx| {
                for (index, (_, activity)) in running.iter_mut().enumerate() {
                    if let std::task::Poll::Ready(value) = activity.as_mut().poll(cx) {
                        let (task, _) = running.remove(index);
                        return std::task::Poll::Ready((task, value));
                    }
                }
                std::task::Poll::Pending
            })
            .await;
            match next {
                (_, Ok(value)) => {
                    proposals.push(value.proposal_id.expect("validated edit response"))
                }
                (task, Err(error)) if matches!(error.reason(), Some(IncomingError::Application(f)) if f.is_non_retryable() && matches!(f.type_name(), Some("EDIT_CONFLICT" | "INVALID_AGENT_OUTPUT"))) => {
                    failed_edits.push(task)
                }
                (_, Err(error)) => return Err(error.into()),
            }
        }
    }
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    if !failed_edits.is_empty() {
        rewrite_required = true;
        // Preserve every failed scope without exceeding the feedback limits.
        let note = format!(
            "Targeted editors could not produce valid proposals; address all these scopes in the coherent revision:\n{}",
            failed_edits.join("\n")
        );
        let fits = ctx.state_mut(|s| {
            if s.feedback.len() < 42 && note.len() <= 65536 {
                s.feedback.push(note);
                true
            } else if let Some(last) = s.feedback.last_mut() {
                if last.len() + 1 + note.len() <= 65536 {
                    last.push('\n');
                    last.push_str(&note);
                    true
                } else {
                    false
                }
            } else {
                false
            }
        });
        if !fits {
            return Err(terminal_workflow_error(
                "EVIDENCE_CONTEXT_LIMIT",
                "editor feedback exceeds the evidence context limit",
            ));
        }
    }
    let mut phase_request = request_v2(
        ctx,
        run_id,
        if has_base && !rewrite_required {
            Phase::Assemble
        } else {
            Phase::Draft
        },
        None,
        None,
    )?;
    phase_request.proposals = proposals.clone();
    ensure_v2_request_size(&phase_request)?;
    let draft = match ctx
        .execute_activity(ResearchActivities::call, phase_request, activity_options())
        .await
    {
        Ok(value) => value,
        Err(error)
            if matches!(error.reason(), Some(IncomingError::Application(f)) if f.is_non_retryable() && f.type_name() == Some("EDIT_CONFLICT"))
                && has_base
                && !rewrite_required =>
        {
            let mut fallback = request_v2(ctx, run_id, Phase::Draft, None, None)?;
            fallback.proposals = proposals.clone();
            ensure_v2_request_size(&fallback)?;
            ctx.execute_activity(ResearchActivities::call, fallback, activity_options())
                .await?
        }
        Err(error) => return Err(error.into()),
    };
    let draft_id = draft.draft_id.expect("validated activity response");
    let Some(draft_digest) = draft
        .draft_digest
        .filter(|v| valid_digest(&Some(v.clone())))
    else {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "draft digest missing",
        ));
    };
    ctx.state_mut(|s| {
        s.base_draft_id = Some(draft_id.clone());
        s.base_digest = Some(draft_digest);
        s.base_proposals = proposals;
    });
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    let review = ctx
        .execute_activity(
            ResearchActivities::call,
            request_v2(ctx, run_id, Phase::Review, None, Some(draft_id.clone()))?,
            activity_options(),
        )
        .await?;
    if ctx.state(|s| s.incremental) {
        if !valid_incremental_review(&review) {
            return Err(terminal_workflow_error(
                "INVALID_ACTIVITY_RESPONSE",
                "invalid typed review",
            ));
        }
        if review.review_action == Some(agent_core::protocol::ReviewAction::Unresolved) {
            return Ok(Some(result(ctx, "review_unresolved", None, None)));
        }
    }
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    ctx.state_mut(|s| s.cycles += 1);
    if !review.approved {
        if ctx.state(|s| s.cycles >= review_limit) {
            return Ok(Some(result(ctx, "review_limit", None, None)));
        }
        ctx.state_mut(|s| {
            s.feedback.extend(review.feedback);
            if s.incremental {
                s.review_issues = review.review_issues;
                s.review_action = review.review_action;
            }
        });
        return Ok(None);
    }
    let digest = review.approved_digest.expect("validated review digest");
    if ctx.state(|s| s.base_digest.as_deref() != Some(digest.as_str())) {
        return Err(terminal_workflow_error(
            "INVALID_ACTIVITY_RESPONSE",
            "review digest differs from draft",
        ));
    }
    let publish = request_v2(ctx, run_id, Phase::Publish, None, Some(draft_id))?;
    let published = ctx
        .execute_activity(ResearchActivities::call, publish, activity_options())
        .await?;
    if published.approved_digest.as_deref() != Some(digest.as_str()) {
        return Err(ApplicationFailure::new(std::io::Error::other(
            "published digest differs from approval",
        ))
        .into());
    }
    if !checkpoint(ctx, revision).await? {
        return Ok(None);
    }
    Ok(Some(result(
        ctx,
        "completed",
        published.artifact_id,
        Some(digest),
    )))
}
fn valid_incremental_review(review: &PhaseResponse) -> bool {
    use agent_core::protocol::{ReviewAction, ReviewSeverity};
    let blocking = review
        .review_issues
        .iter()
        .any(|i| i.severity == ReviewSeverity::Blocking);
    review.review_issues.len() <= 42
        && review.review_issues.iter().all(|i| {
            !i.id.trim().is_empty()
                && !i.target.trim().is_empty()
                && !i.description.trim().is_empty()
                && !i.repair.trim().is_empty()
                && !i.acceptance.trim().is_empty()
        })
        && match review.review_action {
            Some(ReviewAction::Accept) => review.approved && !blocking,
            Some(ReviewAction::Investigate | ReviewAction::Edit | ReviewAction::Unresolved) => {
                !review.approved && !review.feedback.is_empty()
            }
            None => false,
        }
}
fn terminal_workflow_error(
    kind: &str,
    message: &'static str,
) -> temporalio_sdk::WorkflowTermination {
    ApplicationFailure::builder(std::io::Error::other(message))
        .type_name(kind.to_owned())
        .non_retryable(true)
        .build()
        .into()
}
fn terminal_failure_status(error: &temporalio_sdk::WorkflowTermination) -> Option<&'static str> {
    let failure = match error {
        temporalio_sdk::WorkflowTermination::Failed(OutgoingWorkflowError::ActivityExecution(
            activity,
        )) => match activity.reason() {
            Some(IncomingError::Application(failure)) => failure,
            _ => return None,
        },
        temporalio_sdk::WorkflowTermination::Failed(OutgoingWorkflowError::Application(
            failure,
        )) => failure,
        _ => return None,
    };
    if !failure.is_non_retryable() {
        return None;
    }
    match failure.type_name() {
        Some("INVALID_AGENT_OUTPUT") => Some("invalid_agent_output"),
        Some("INVALID_ACTIVITY_RESPONSE") => Some("invalid_activity_response"),
        Some("EVIDENCE_CONTEXT_LIMIT") => Some("evidence_context_limit"),
        Some("EDIT_CONFLICT") => Some("edit_conflict"),
        Some("CLARIFICATION_TIMEOUT") => Some("clarification_timeout"),
        Some("PLANNING_BUDGET_EXHAUSTED") => Some("planning_budget_exhausted"),
        _ => None,
    }
}
fn terminal_activity_error(kind: &str, message: &'static str) -> ActivityError {
    ApplicationFailure::builder(std::io::Error::other(message))
        .type_name(kind.to_owned())
        .non_retryable(true)
        .build()
        .into()
}
fn terminal_service_error(status: reqwest::StatusCode, body: &[u8]) -> Option<&'static str> {
    if status != reqwest::StatusCode::UNPROCESSABLE_ENTITY {
        return None;
    }
    let Ok(value) = serde_json::from_slice::<serde_json::Value>(body) else {
        return None;
    };
    let code = value
        .get("error")
        .and_then(|v| v.get("code"))
        .and_then(|v| v.as_str());
    if value
        .get("error")
        .and_then(|v| v.get("retryable"))
        .and_then(|v| v.as_bool())
        != Some(false)
    {
        return None;
    }
    match code {
        Some("INVALID_AGENT_OUTPUT") => Some("INVALID_AGENT_OUTPUT"),
        Some("EVIDENCE_CONTEXT_LIMIT") => Some("EVIDENCE_CONTEXT_LIMIT"),
        Some("EDIT_CONFLICT") => Some("EDIT_CONFLICT"),
        Some("PLANNING_BUDGET_EXHAUSTED") => Some("PLANNING_BUDGET_EXHAUSTED"),
        Some("SLICE_TIME_LIMIT") => Some("SLICE_TIME_LIMIT"),
        _ => None,
    }
}
#[cfg(test)]
fn invalid_output_response(status: reqwest::StatusCode, body: &[u8]) -> bool {
    terminal_service_error(status, body) == Some("INVALID_AGENT_OUTPUT")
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
        let result = decode_activity_response_inner(
            status,
            &request.phase,
            &body,
            request.evidence_refs && request.draft_id.is_some(),
            request.evidence_refs,
            request.incremental,
        )?;
        if request.phase == Phase::Research && !request.incremental && result.finding.is_none() {
            return Err(terminal_activity_error(
                "INVALID_ACTIVITY_RESPONSE",
                "Research activity returned an invalid response",
            ));
        }
        Ok(result)
    }
}
#[cfg(test)]
fn decode_activity_response(
    status: reqwest::StatusCode,
    phase: &Phase,
    body: &[u8],
) -> Result<PhaseResponse, ActivityError> {
    decode_activity_response_inner(status, phase, body, false, false, false)
}
fn decode_activity_response_inner(
    status: reqwest::StatusCode,
    phase: &Phase,
    body: &[u8],
    allow_empty_plan: bool,
    require_digest: bool,
    incremental: bool,
) -> Result<PhaseResponse, ActivityError> {
    if let Some(code) = terminal_service_error(status, body) {
        return Err(terminal_activity_error(
            code,
            "Research service reported a terminal error",
        ));
    }
    if !status.is_success() {
        return Err(
            std::io::Error::other(format!("Research activity returned HTTP {status}")).into(),
        );
    }
    decode_activity_success_inner(phase, body, allow_empty_plan, require_digest, incremental)
}
#[cfg(test)]
fn decode_activity_success(phase: &Phase, body: &[u8]) -> Result<PhaseResponse, ActivityError> {
    decode_activity_success_inner(phase, body, false, false, false)
}
fn decode_activity_success_inner(
    phase: &Phase,
    body: &[u8],
    allow_empty_plan: bool,
    require_digest: bool,
    incremental: bool,
) -> Result<PhaseResponse, ActivityError> {
    let invalid = || {
        terminal_activity_error(
            "INVALID_ACTIVITY_RESPONSE",
            "Research activity returned an invalid response",
        )
    };
    let result: PhaseResponse = serde_json::from_slice(body).map_err(|_| invalid())?;
    if !valid_response_inner(
        phase,
        &result,
        allow_empty_plan,
        require_digest,
        incremental,
    ) {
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
#[cfg(test)]
fn valid_response(phase: &Phase, value: &PhaseResponse) -> bool {
    valid_response_inner(phase, value, false, false, false)
}
fn valid_response_inner(
    phase: &Phase,
    value: &PhaseResponse,
    allow_empty_plan: bool,
    require_digest: bool,
    incremental: bool,
) -> bool {
    let present = |v: &Option<String>| v.as_ref().is_some_and(|s| !s.trim().is_empty());
    match phase {
        Phase::Clarify => {
            value.questions.len() <= if incremental { 8 } else { 4 }
                && value
                    .questions
                    .iter()
                    .all(|q| !q.trim().is_empty() && q.len() <= 1000)
                && (value.questions.is_empty() || present(&value.clarification_id))
        }
        Phase::Plan => {
            let questions = !value.questions.is_empty()
                && value.questions.len() <= if incremental { 8 } else { 4 }
                && value
                    .questions
                    .iter()
                    .all(|q| !q.trim().is_empty() && q.len() <= 1000)
                && present(&value.clarification_id)
                && value.tasks.is_empty()
                && value.work_packets.is_empty()
                && value.edit_tasks.is_empty();
            (questions
                || (value.questions.is_empty()
                    && (allow_empty_plan
                        || !value.tasks.is_empty()
                        || !value.work_packets.is_empty())))
                && value.tasks.len().max(value.work_packets.len()) + value.edit_tasks.len()
                    <= MAX_PLANNED_TASKS
                && value.tasks.iter().chain(value.edit_tasks.iter()).all(|s| {
                    !s.trim().is_empty() && s.len() <= 512 && !s.chars().any(char::is_control)
                })
        }
        Phase::Research => present(&value.finding) || value.slice_state.is_some(),
        Phase::Snapshot => present(&value.snapshot_id) && valid_digest(&value.snapshot_digest),
        Phase::Draft | Phase::Assemble => {
            present(&value.draft_id) && (!require_digest || valid_digest(&value.draft_digest))
        }
        Phase::Edit => present(&value.proposal_id),
        Phase::Review => {
            value.feedback.len() <= 42
                && value
                    .feedback
                    .iter()
                    .all(|s| !s.trim().is_empty() && s.len() <= 65536)
                && ((value.approved && valid_digest(&value.approved_digest))
                    || (!value.approved && !value.feedback.is_empty()))
        }
        Phase::Publish => present(&value.artifact_id) && valid_digest(&value.approved_digest),
        Phase::Cancel => value.approved,
        Phase::Finalize => {
            value.approved
                && value.findings.len() <= 168
                && value.gaps.len() <= 168
                && value
                    .findings
                    .iter()
                    .all(|s| !s.trim().is_empty() && s.len() <= 128)
                && value
                    .gaps
                    .iter()
                    .all(|s| !s.trim().is_empty() && s.len() <= 600)
        }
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
    fn legacy_request_serialization_omits_new_fields() {
        let value = PhaseRequest {
            run_id: "run".into(),
            phase: Phase::Research,
            brief: Brief {
                revision: 1,
                instructions: vec!["brief".into()],
            },
            cycle: 1,
            task: Some("task".into()),
            findings: vec![],
            feedback: vec![],
            draft_id: None,
            partial: false,
            gaps: vec![],
            max_tasks: None,
            evidence_refs: false,
            wrapping_up: false,
            scoped_planning: false,
            work: None,
            search_budget_remaining: None,
            incremental: false,
            fallback: false,
            slice: 0,
            checkpoint: None,
            snapshot_id: None,
            snapshot_digest: None,
            answer_contract: None,
            review_issues: Vec::new(),
            review_action: None,
            next_action: None,
            proposals: vec![],
            base_digest: None,
        };
        assert_eq!(
            serde_json::to_value(value).unwrap(),
            serde_json::json!({
                "run_id":"run", "phase":"research", "brief":{"revision":1,"instructions":["brief"]},
                "cycle":1,"task":"task","findings":[],"feedback":[],"draft_id":null
            })
        );
    }
    #[test]
    fn evidence_context_limit_is_nonretryable_only_when_explicit() {
        assert_eq!(
            terminal_service_error(
                reqwest::StatusCode::UNPROCESSABLE_ENTITY,
                br#"{"error":{"code":"EVIDENCE_CONTEXT_LIMIT","retryable":false}}"#
            ),
            Some("EVIDENCE_CONTEXT_LIMIT")
        );
        assert_eq!(
            terminal_service_error(
                reqwest::StatusCode::SERVICE_UNAVAILABLE,
                br#"{"error":{"code":"EVIDENCE_CONTEXT_LIMIT","retryable":false}}"#
            ),
            None
        );
    }
    #[test]
    fn slice_deadline_is_terminal_only_after_explicit_confirmation() {
        let confirmed = br#"{"error":{"code":"SLICE_TIME_LIMIT","retryable":false}}"#;
        assert_eq!(
            terminal_service_error(reqwest::StatusCode::UNPROCESSABLE_ENTITY, confirmed),
            Some("SLICE_TIME_LIMIT")
        );
        assert_eq!(
            terminal_service_error(reqwest::StatusCode::SERVICE_UNAVAILABLE, confirmed),
            None
        );
        assert_eq!(
            terminal_service_error(
                reqwest::StatusCode::UNPROCESSABLE_ENTITY,
                br#"{"error":{"code":"SLICE_TIME_LIMIT","retryable":true}}"#
            ),
            None
        );
    }
    #[test]
    fn adaptive_request_guard_counts_serialized_payload_and_cleanup_is_compact() {
        let mut request = cleanup_request("run-id");
        assert!(ensure_v2_request_size(&request).is_ok());
        request.feedback = vec!["x".repeat(60_000); 18];
        assert!(ensure_v2_request_size(&request).is_err());
        let cleanup = cleanup_request("run-id");
        assert!(
            cleanup.feedback.is_empty()
                && cleanup.findings.is_empty()
                && cleanup.proposals.is_empty()
        );
        assert!(serde_json::to_vec(&cleanup).unwrap().len() < 1024);
    }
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

    #[test]
    fn incremental_review_and_clarification_are_strict_and_versioned() {
        use agent_core::protocol::{ReviewAction, ReviewIssue, ReviewIssueKind, ReviewSeverity};
        let clarification = PhaseResponse {
            questions: (0..8).map(|i| format!("question {i}")).collect(),
            clarification_id: Some("id".into()),
            ..Default::default()
        };
        assert!(!valid_response_inner(
            &Phase::Clarify,
            &clarification,
            false,
            false,
            false
        ));
        assert!(valid_response_inner(
            &Phase::Clarify,
            &clarification,
            false,
            false,
            true
        ));
        let mut review = PhaseResponse {
            approved: true,
            approved_digest: Some("a".repeat(64)),
            review_action: Some(ReviewAction::Accept),
            ..Default::default()
        };
        assert!(valid_incremental_review(&review));
        review.review_issues.push(ReviewIssue {
            id: "i".into(),
            kind: ReviewIssueKind::ScopeViolation,
            severity: ReviewSeverity::Blocking,
            target: "draft".into(),
            description: "wrong scope".into(),
            repair: "fix".into(),
            acceptance: "matches brief".into(),
        });
        assert!(!valid_incremental_review(&review));
        review.approved = false;
        review.review_action = Some(ReviewAction::Investigate);
        assert!(!valid_incremental_review(&review));
        review.feedback.push("investigate scope".into());
        assert!(valid_incremental_review(&review));
    }
}
