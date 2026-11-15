//! Durable application contracts. No I/O or wall-clock access in state transitions.
pub mod protocol;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use thiserror::Error;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum RunKind {
    Research,
    PublicMonitor,
    ClusterMonitor,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Profile {
    pub fanout: u8,
    pub budget_seconds: u32,
    pub review_cycles: u8,
}
impl Default for Profile {
    fn default() -> Self {
        Self {
            fanout: 14,
            budget_seconds: 7200,
            review_cycles: 3,
        }
    }
}
impl Profile {
    pub fn validate(&self) -> Result<(), Error> {
        if !(1..=14).contains(&self.fanout)
            || !(60..=7200).contains(&self.budget_seconds)
            || !(1..=3).contains(&self.review_cycles)
        {
            return Err(Error::InvalidProfile);
        }
        Ok(())
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct NewRun {
    pub kind: RunKind,
    pub brief: String,
    #[serde(default)]
    pub profile: Profile,
    #[serde(default, skip_serializing_if = "not_enabled")]
    pub noninteractive: bool,
    #[serde(default, skip_serializing_if = "not_enabled")]
    pub incremental: bool,
}
fn not_enabled(value: &bool) -> bool {
    !*value
}
impl NewRun {
    pub fn validate(&self) -> Result<(), Error> {
        self.profile.validate()?;
        validate_instruction(&self.brief)
    }
}
fn validate_instruction(text: &str) -> Result<(), Error> {
    if text.trim().is_empty() || text.len() > 65536 {
        Err(Error::InvalidBrief)
    } else {
        Ok(())
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Queued,
    Running,
    Paused,
    Uncertain,
    Cancelling,
    Cancelled,
    Completed,
    Failed,
}
impl Status {
    pub fn terminal(self) -> bool {
        matches!(self, Self::Cancelled | Self::Completed | Self::Failed)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Run {
    pub request: NewRun,
    pub status: Status,
    pub revision: u64,
    pub instructions: Vec<String>,
    pub approved_digest: Option<String>,
    #[serde(default)]
    pub artifact_id: Option<String>,
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum Command {
    Start,
    Instruct { text: String },
    Pause,
    Resume,
    MarkUncertain,
    Cancel,
    ConfirmCancelled,
    Approve { digest: String, revision: u64 },
    Publish { digest: String, revision: u64 },
    Fail,
}
#[derive(Debug, Error, PartialEq, Eq)]
pub enum Error {
    #[error("invalid profile bounds")]
    InvalidProfile,
    #[error("brief must contain 1 through 65536 bytes")]
    InvalidBrief,
    #[error("operation not allowed in current state")]
    InvalidTransition,
    #[error("review does not match the current brief and draft")]
    StaleReview,
}
impl Run {
    pub fn new(request: NewRun) -> Result<Self, Error> {
        request.validate()?;
        Ok(Self {
            instructions: vec![request.brief.clone()],
            request,
            status: Status::Queued,
            revision: 1,
            approved_digest: None,
            artifact_id: None,
        })
    }
    pub fn apply(&mut self, command: Command) -> Result<(), Error> {
        if self.status.terminal() {
            return Err(Error::InvalidTransition);
        }
        match command {
            Command::Start if self.status == Status::Queued => self.status = Status::Running,
            Command::Instruct { text } if self.status != Status::Cancelling => {
                validate_instruction(&text)?;
                self.instructions.push(text);
                self.revision += 1;
                self.approved_digest = None;
            }
            Command::Pause if matches!(self.status, Status::Queued | Status::Running) => {
                self.status = Status::Paused
            }
            Command::Resume if self.status == Status::Paused => self.status = Status::Running,
            Command::MarkUncertain if self.status != Status::Cancelling => {
                self.status = Status::Uncertain
            }
            Command::Cancel => {
                self.status = Status::Cancelling;
                self.approved_digest = None;
            }
            Command::ConfirmCancelled if self.status == Status::Cancelling => {
                self.status = Status::Cancelled
            }
            Command::Approve { digest, revision } if self.status == Status::Running => {
                if revision != self.revision || !valid_digest(&digest) {
                    return Err(Error::StaleReview);
                }
                self.approved_digest = Some(digest);
            }
            Command::Publish { digest, revision } if self.status == Status::Running => {
                if revision != self.revision || self.approved_digest.as_ref() != Some(&digest) {
                    return Err(Error::StaleReview);
                }
                self.status = Status::Completed;
            }
            Command::Fail if self.status != Status::Cancelling => self.status = Status::Failed,
            _ => return Err(Error::InvalidTransition),
        }
        Ok(())
    }
    /// Bind review to ordered instructions, exact draft bytes and resolved evidence.
    pub fn review_digest(&self, draft: &[u8], evidence: &[u8]) -> String {
        let instructions = serde_json::to_vec(&self.instructions).expect("strings serialize");
        let mut hash = Sha256::new();
        for value in [instructions.as_slice(), draft, evidence] {
            hash.update((value.len() as u64).to_be_bytes());
            hash.update(value);
        }
        format!("{:x}", hash.finalize())
    }
}
fn valid_digest(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn run() -> Run {
        Run::new(NewRun {
            noninteractive: false,
            incremental: false,
            kind: RunKind::Research,
            brief: "Compare sources".into(),
            profile: Profile::default(),
        })
        .unwrap()
    }
    #[test]
    fn correction_invalidates_review_even_after_pause() {
        let mut r = run();
        r.apply(Command::Start).unwrap();
        let digest = r.review_digest(b"draft", b"passages");
        r.apply(Command::Approve {
            digest: digest.clone(),
            revision: 1,
        })
        .unwrap();
        r.apply(Command::Pause).unwrap();
        r.apply(Command::Instruct {
            text: "Include limitations".into(),
        })
        .unwrap();
        r.apply(Command::Resume).unwrap();
        assert_eq!(
            r.apply(Command::Publish {
                digest,
                revision: 1
            }),
            Err(Error::StaleReview)
        );
        assert_eq!(r.instructions.len(), 2);
    }
    #[test]
    fn cancellation_requires_confirmation() {
        let mut r = run();
        r.apply(Command::Cancel).unwrap();
        assert!(!r.status.terminal());
        assert_eq!(r.apply(Command::Resume), Err(Error::InvalidTransition));
        r.apply(Command::ConfirmCancelled).unwrap();
        assert!(r.status.terminal());
        assert_eq!(r.apply(Command::Start), Err(Error::InvalidTransition));
    }
    #[test]
    fn uncertainty_cannot_be_blindly_resumed() {
        let mut r = run();
        r.apply(Command::MarkUncertain).unwrap();
        assert_eq!(r.apply(Command::Resume), Err(Error::InvalidTransition));
    }
    #[test]
    fn changed_evidence_cannot_reuse_approval() {
        let mut r = run();
        r.apply(Command::Start).unwrap();
        let digest = r.review_digest(b"draft", b"original");
        r.apply(Command::Approve {
            digest,
            revision: 1,
        })
        .unwrap();
        let digest = r.review_digest(b"draft", b"corrected");
        assert_eq!(
            r.apply(Command::Publish {
                digest,
                revision: 1
            }),
            Err(Error::StaleReview)
        );
    }
    #[test]
    fn profile_rejects_capacity_overcommit() {
        assert_eq!(
            Profile {
                fanout: 16,
                ..Profile::default()
            }
            .validate(),
            Err(Error::InvalidProfile)
        );
    }
}
