//! Versioned internal activity protocol. Only authenticated workers may invoke it.
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Brief {
    pub revision: u64,
    pub instructions: Vec<String>,
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Phase {
    Clarify,
    Plan,
    Research,
    Extract,
    Snapshot,
    Draft,
    Edit,
    Assemble,
    Review,
    Publish,
    Finalize,
    Cancel,
}
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct PhaseRequest {
    /// Stable application run UUID, not the Temporal execution UUID.
    pub run_id: String,
    pub phase: Phase,
    pub brief: Brief,
    pub cycle: u8,
    pub task: Option<String>,
    pub findings: Vec<String>,
    /// Critic guidance is not source evidence.
    #[serde(default)]
    pub feedback: Vec<String>,
    pub draft_id: Option<String>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub partial: bool,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub gaps: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_tasks: Option<u8>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub evidence_refs: bool,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub proposals: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub base_digest: Option<String>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub wrapping_up: bool,
    #[serde(default, skip_serializing_if = "is_false")]
    pub scoped_planning: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub work: Option<WorkPacket>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub search_budget_remaining: Option<u16>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub incremental: bool,
    #[serde(default, skip_serializing_if = "is_false")]
    pub adaptive_research: bool,
    #[serde(default, skip_serializing_if = "is_false")]
    pub normalize_constraint_sources: bool,
    #[serde(default, skip_serializing_if = "is_false")]
    pub extraction_recovery: bool,
    #[serde(default, skip_serializing_if = "is_false")]
    pub single_clarification: bool,
    #[serde(default, skip_serializing_if = "is_false")]
    pub fallback: bool,
    #[serde(default, skip_serializing_if = "is_false")]
    pub coverage_wrapup: bool,
    #[serde(default, skip_serializing_if = "is_zero")]
    pub slice: u16,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub checkpoint: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub snapshot_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub snapshot_digest: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answer_contract: Option<AnswerContract>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub review_issues: Vec<ReviewIssue>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub review_action: Option<ReviewAction>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub next_action: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct AnswerContract {
    pub requirements: Vec<Requirement>,
    pub constraints: Vec<Constraint>,
    pub unknowns: Vec<Unknown>,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Requirement {
    pub id: String,
    pub question: String,
    pub priority: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Constraint {
    pub text: String,
    pub source_instruction: u64,
    pub quote: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Unknown {
    pub id: String,
    pub description: String,
    pub blocks: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct ReviewIssue {
    pub id: String,
    pub kind: ReviewIssueKind,
    pub severity: ReviewSeverity,
    pub target: String,
    pub description: String,
    pub repair: String,
    pub acceptance: String,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ReviewIssueKind {
    UnsupportedClaim,
    ScopeViolation,
    DoubleCount,
    MissingCoreAnswer,
    CitationMismatch,
    OptionalImprovement,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ReviewSeverity {
    Blocking,
    Advisory,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct RequirementCoverage {
    pub requirement_id: String,
    pub status: CoverageStatus,
    pub evidence_claim_ids: Vec<String>,
    pub explanation: String,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CoverageStatus {
    Answered,
    Partial,
    Unanswered,
    BlockedByOwner,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ResearchStopReason {
    CoverageComplete,
    SearchBudgetExhausted,
    TurnBudgetExhausted,
    TokenBudgetExhausted,
    SynthesisReserve,
    ReviewLimit,
    BlockedByOwner,
    NoActionableWork,
    CoverageBudgetExhausted,
    FallbackAfterFailure,
    PlanningBudgetExhausted,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum SliceState {
    Complete,
    Continue,
    NoProgress,
    Blocked,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ReviewAction {
    Accept,
    Investigate,
    Edit,
    Unresolved,
}

/// A bounded evidence-gathering job. Dependencies are packet IDs in this plan;
/// synthesis belongs to the writer, not an independent investigator.
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct WorkPacket {
    pub id: String,
    pub task: String,
    pub scope: String,
    pub exclusions: Vec<String>,
    pub depends_on: Vec<String>,
    pub effort: Effort,
    pub stop_when: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub requirement_ids: Vec<String>,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Effort {
    Quick,
    Standard,
    Deep,
}
impl Effort {
    pub fn search_limit(self) -> u16 {
        match self {
            Self::Quick => 8,
            Self::Standard => 24,
            Self::Deep => 48,
        }
    }
}
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(default, deny_unknown_fields)]
pub struct PhaseResponse {
    /// Surface-only transformations applied before full contract validation.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub normalizations: Vec<String>,
    pub tasks: Vec<String>,
    pub finding: Option<String>,
    pub draft_id: Option<String>,
    /// Review: exact immutable draft approved. Cancel: all remote operations have
    /// reached confirmed terminal states; a timeout is never confirmation.
    pub approved: bool,
    pub feedback: Vec<String>,
    pub artifact_id: Option<String>,
    pub approved_digest: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub findings: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub gaps: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub edit_tasks: Vec<String>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub rewrite_required: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub proposal_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub draft_digest: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub clarification_id: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub questions: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub work_packets: Vec<WorkPacket>,
    /// Cumulative searches charged to this run across all revisions and cycles.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub searches_used: Option<u16>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub searches_available: Option<u16>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub turns_used: Option<u16>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tokens_available: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub slice_state: Option<SliceState>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub checkpoint: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub snapshot_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub snapshot_digest: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub review_action: Option<ReviewAction>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answer_contract: Option<AnswerContract>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub review_issues: Vec<ReviewIssue>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub coverage: Vec<RequirementCoverage>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stop_reason: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub next_action: Option<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct ResearchResult {
    pub status: String,
    pub brief: Brief,
    pub cycles: u8,
    pub findings: Vec<String>,
    pub artifact_id: Option<String>,
    pub approved_digest: Option<String>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub partial: bool,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub gaps: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stop_reason: Option<ResearchStopReason>,
}

fn is_false(value: &bool) -> bool {
    !*value
}

fn is_zero(value: &u16) -> bool {
    *value == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_requests_keep_their_serialized_identity() {
        let legacy = r#"{"run_id":"run","phase":"plan","brief":{"revision":1,"instructions":["public brief"]},"cycle":1,"task":null,"findings":[],"feedback":[],"draft_id":null}"#;
        let request: PhaseRequest = serde_json::from_str(legacy).unwrap();
        assert!(!request.normalize_constraint_sources);
        assert!(!request.extraction_recovery);
        assert!(!request.evidence_refs && !request.partial);
        assert!(request.gaps.is_empty() && request.max_tasks.is_none());
        assert_eq!(serde_json::to_string(&request).unwrap(), legacy);
        let mut enabled = request;
        enabled.normalize_constraint_sources = true;
        enabled.extraction_recovery = true;
        let value = serde_json::to_value(&enabled).unwrap();
        assert_eq!(value["normalize_constraint_sources"], true);
        assert_eq!(value["extraction_recovery"], true);
        assert_eq!(
            serde_json::from_value::<PhaseRequest>(value).unwrap(),
            enabled
        );
    }

    #[test]
    fn finalization_metadata_round_trips_without_changing_legacy_defaults() {
        let value = serde_json::json!({
            "run_id":"run", "phase":"finalize",
            "brief":{"revision":1,"instructions":["public brief"]},
            "cycle":2, "task":null, "findings":["finding:operation"],
            "feedback":[], "draft_id":null, "partial":true,
            "gaps":["Unfinished task"], "max_tasks":56, "evidence_refs":true
        });
        let request: PhaseRequest = serde_json::from_value(value.clone()).unwrap();
        assert_eq!(request.phase, Phase::Finalize);
        assert_eq!(serde_json::to_value(request).unwrap(), value);
    }

    #[test]
    fn prior_adaptive_request_keeps_its_serialized_identity() {
        let prior = r#"{"run_id":"run","phase":"plan","brief":{"revision":2,"instructions":["brief"]},"cycle":1,"task":null,"findings":[],"feedback":[],"draft_id":null,"incremental":true,"adaptive_research":true}"#;
        let request: PhaseRequest = serde_json::from_str(prior).unwrap();
        assert!(request.adaptive_research);
        assert!(!request.normalize_constraint_sources);
        assert_eq!(serde_json::to_string(&request).unwrap(), prior);
    }
}
