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
    Plan,
    Research,
    Draft,
    Review,
    Publish,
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
}
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(default, deny_unknown_fields)]
pub struct PhaseResponse {
    pub tasks: Vec<String>,
    pub finding: Option<String>,
    pub draft_id: Option<String>,
    /// Review: exact immutable draft approved. Cancel: all remote operations have
    /// reached confirmed terminal states; a timeout is never confirmation.
    pub approved: bool,
    pub feedback: Vec<String>,
    pub artifact_id: Option<String>,
    pub approved_digest: Option<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct ResearchResult {
    pub status: String,
    pub brief: Brief,
    pub cycles: u8,
    pub findings: Vec<String>,
    pub artifact_id: Option<String>,
    pub approved_digest: Option<String>,
}
