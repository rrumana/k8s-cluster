use agent_core::{NewRun, Profile, RunKind};
use agent_workflow::{Brief, Phase, PhaseRequest, PhaseResponse, ResearchWorkflow};
use std::time::Duration;
use temporalio_client::{WorkflowQueryOptions, WorkflowSignalOptions, WorkflowStartOptions};
use temporalio_macros::activities;
use temporalio_sdk::activities::{ActivityContext, ActivityError};
use temporalio_sdk::{
    Runtime, Worker, WorkerOptions,
    testing::{EphemeralExe, LocalWorkflowEnvironmentOptions, WorkflowEnvironment},
};

fn scoped_fixture(request: &PhaseRequest, mut response: PhaseResponse) -> PhaseResponse {
    use agent_core::protocol::{Effort, WorkPacket};
    if request.scoped_planning {
        if request.phase == Phase::Plan {
            response.work_packets = response
                .tasks
                .iter()
                .enumerate()
                .map(|(index, task)| WorkPacket {
                    id: format!("packet-{index}"),
                    task: task.clone(),
                    scope: format!("Evidence for {task}"),
                    exclusions: vec![],
                    depends_on: vec![],
                    effort: Effort::Quick,
                    stop_when: "One relevant source".into(),
                    requirement_ids: vec![],
                })
                .collect();
        }
        if matches!(request.phase, Phase::Clarify | Phase::Finalize) {
            response.searches_used = Some(0);
        }
    }
    response
}

struct CancellationOnly;
#[activities]
impl CancellationOnly {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        _ctx: ActivityContext,
        request: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        if request.phase != Phase::Cancel {
            return Err(std::io::Error::other("unexpected phase").into());
        }
        Ok(PhaseResponse {
            approved: true,
            ..Default::default()
        })
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn signals_survive_worker_restart() -> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let exe = std::env::var("TEMPORAL_CLI")?;
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(exe))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("test-{}", uuid::Uuid::new_v4());
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        noninteractive: false,
                        incremental: false,
                        kind: RunKind::Research,
                        brief: "first".into(),
                        profile: Profile::default(),
                    },
                    WorkflowStartOptions::new(&queue, format!("workflow-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            let signal_options = || {
                WorkflowSignalOptions::builder()
                    .request_id("pause-request".to_owned())
                    .build()
            };
            handle
                .signal(ResearchWorkflow::pause, (), signal_options())
                .await?;
            handle
                .signal(ResearchWorkflow::pause, (), signal_options())
                .await?;
            handle
                .signal(
                    ResearchWorkflow::resume,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            handle
                .signal(
                    ResearchWorkflow::pause,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let worker_options = || {
                WorkerOptions::new(&queue)
                    .register_workflow::<ResearchWorkflow>()
                    .unwrap()
                    .register_activities(CancellationOnly)
                    .build()
            };
            let mut worker = Worker::new(&runtime, client.clone(), worker_options())?;
            let shutdown = worker.shutdown_handle();
            let worker_task = tokio::task::spawn_local(async move { worker.run().await });
            tokio::time::sleep(Duration::from_secs(2)).await;
            let (brief, paused, cancelled) = handle
                .query(
                    ResearchWorkflow::status,
                    (),
                    WorkflowQueryOptions::default(),
                )
                .await?;
            assert!(paused && !cancelled);
            assert_eq!(brief.unwrap().instructions, vec!["first"]);
            let revised = Brief {
                revision: 2,
                instructions: vec!["first".into(), "correction".into()],
            };
            handle
                .signal(
                    ResearchWorkflow::revise_brief,
                    revised,
                    WorkflowSignalOptions::default(),
                )
                .await?;
            tokio::time::sleep(Duration::from_millis(500)).await;
            shutdown();
            worker_task.await??;
            let mut worker = Worker::new(&runtime, client.clone(), worker_options())?;
            let shutdown = worker.shutdown_handle();
            let worker_task = tokio::task::spawn_local(async move { worker.run().await });
            tokio::time::sleep(Duration::from_secs(2)).await;
            let (brief, paused, _) = handle
                .query(
                    ResearchWorkflow::status,
                    (),
                    WorkflowQueryOptions::default(),
                )
                .await?;
            assert!(paused);
            assert_eq!(brief.unwrap().instructions, vec!["first", "correction"]);
            handle
                .signal(
                    ResearchWorkflow::cancel,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(10),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "cancelled");
            shutdown();
            worker_task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[derive(Clone, Default)]
struct RevisionActivities(std::sync::Arc<std::sync::Mutex<Vec<PhaseRequest>>>);
#[activities]
impl RevisionActivities {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        self: std::sync::Arc<Self>,
        _ctx: ActivityContext,
        request: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        self.0.lock().unwrap().push(request.clone());
        let mut response = PhaseResponse::default();
        match request.phase {
            Phase::Snapshot | Phase::Extract => panic!("legacy fixture received incremental phase"),
            Phase::Clarify => (),
            Phase::Plan => response.tasks = vec!["look up".into()],
            Phase::Research => {
                if request.brief.revision == 1 {
                    tokio::time::sleep(Duration::from_secs(2)).await;
                }
                response.finding = Some(format!("revision-{}", request.brief.revision));
            }
            Phase::Draft | Phase::Assemble => {
                response.draft_id = Some(format!("draft-{}", request.brief.revision));
                response.draft_digest = Some("a".repeat(64));
            }
            Phase::Edit => response.proposal_id = Some("proposal".into()),
            Phase::Review => {
                response.approved = true;
                response.approved_digest = Some("a".repeat(64));
            }
            Phase::Publish => {
                response.artifact_id = Some("report".into());
                response.approved_digest = Some("a".repeat(64));
            }
            Phase::Cancel => response.approved = true,
            Phase::Finalize => {
                response.approved = true;
                response.findings = vec![format!("revision-{}", request.brief.revision)];
            }
        }
        Ok(scoped_fixture(&request, response))
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn correction_during_research_discards_stale_work() -> Result<(), Box<dyn std::error::Error>>
{
    tokio::task::LocalSet::new()
        .run_until(async {
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("test-{}", uuid::Uuid::new_v4());
            let activity = RevisionActivities::default();
            let requests = activity.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activity)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let worker_task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        noninteractive: false,
                        incremental: false,
                        kind: RunKind::Research,
                        brief: "initial".into(),
                        profile: Profile::default(),
                    },
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(10), async {
                loop {
                    if requests
                        .lock()
                        .unwrap()
                        .iter()
                        .any(|r| r.phase == Phase::Research && r.brief.revision == 1)
                    {
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(25)).await;
                }
            })
            .await?;
            handle
                .signal(
                    ResearchWorkflow::revise_brief,
                    Brief {
                        revision: 2,
                        instructions: vec!["initial".into(), "corrected".into()],
                    },
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let output = tokio::time::timeout(
                Duration::from_secs(15),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(output.status, "completed");
            assert_eq!(output.brief.revision, 2);
            assert_eq!(output.findings, vec!["revision-2"]);
            assert!(
                requests
                    .lock()
                    .unwrap()
                    .iter()
                    .all(|r| r.phase != Phase::Publish
                        || (r.brief.revision == 2 && r.draft_id.as_deref() == Some("draft-2")))
            );
            shutdown();
            tokio::time::timeout(Duration::from_secs(10), worker_task).await???;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[derive(Clone, Default)]
struct InvalidOutputActivities(std::sync::Arc<std::sync::Mutex<Vec<String>>>);
#[activities]
impl InvalidOutputActivities {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        self: std::sync::Arc<Self>,
        _ctx: ActivityContext,
        request: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        let step = format!(
            "{:?}:{}",
            request.phase,
            request.task.as_deref().unwrap_or("")
        );
        self.0.lock().unwrap().push(step);
        let result = match request.phase {
            Phase::Snapshot | Phase::Extract => panic!("legacy fixture received incremental phase"),
            Phase::Clarify => Ok(PhaseResponse::default()),
            Phase::Plan => Ok(PhaseResponse {
                tasks: vec!["bad".into(), "slow".into()],
                ..Default::default()
            }),
            Phase::Research if request.task.as_deref() == Some("bad") => Err(
                temporalio_common::error::ApplicationFailure::builder(std::io::Error::other(
                    "invalid output",
                ))
                .type_name("INVALID_AGENT_OUTPUT".to_owned())
                .non_retryable(true)
                .build()
                .into(),
            ),
            Phase::Research => {
                tokio::time::sleep(Duration::from_secs(8)).await;
                Ok(PhaseResponse {
                    finding: Some("late".into()),
                    ..Default::default()
                })
            }
            Phase::Finalize => Ok(PhaseResponse {
                approved: true,
                findings: vec!["late".into()],
                gaps: vec!["bad".into()],
                ..Default::default()
            }),
            Phase::Draft | Phase::Assemble => Ok(PhaseResponse {
                draft_id: Some("draft".into()),
                draft_digest: Some("a".repeat(64)),
                ..Default::default()
            }),
            Phase::Review => Ok(PhaseResponse {
                approved: true,
                approved_digest: Some("a".repeat(64)),
                ..Default::default()
            }),
            Phase::Publish => Ok(PhaseResponse {
                artifact_id: Some("report".into()),
                approved_digest: Some("a".repeat(64)),
                ..Default::default()
            }),
            Phase::Cancel => Ok(PhaseResponse {
                approved: true,
                ..Default::default()
            }),
            Phase::Edit => Ok(PhaseResponse {
                proposal_id: Some("proposal".into()),
                ..Default::default()
            }),
        };
        result.map(|response| scoped_fixture(&request, response))
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn invalid_output_becomes_an_explicit_partial_gap() -> Result<(), Box<dyn std::error::Error>>
{
    tokio::task::LocalSet::new()
        .run_until(async {
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("test-{}", uuid::Uuid::new_v4());
            let activity = InvalidOutputActivities::default();
            let requests = activity.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activity)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        noninteractive: false,
                        incremental: false,
                        kind: RunKind::Research,
                        brief: "test".into(),
                        profile: Profile::default(),
                    },
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(15),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "completed");
            assert!(result.partial);
            assert_eq!(result.gaps, vec!["bad"]);
            let history = requests.lock().unwrap().clone();
            assert_eq!(
                history
                    .iter()
                    .filter(|s| s.as_str() == "Research:bad")
                    .count(),
                1
            );
            assert_eq!(
                history.iter().filter(|s| s.as_str() == "Finalize:").count(),
                1
            );
            shutdown();
            tokio::time::timeout(Duration::from_secs(10), task).await???;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[derive(Clone, Default)]
struct AdaptiveActivities {
    events: std::sync::Arc<std::sync::Mutex<Vec<String>>>,
    released: std::sync::Arc<std::sync::Mutex<std::collections::HashSet<String>>>,
    cancelled: std::sync::Arc<std::sync::Mutex<std::collections::HashSet<String>>>,
    modes: std::sync::Arc<std::sync::Mutex<std::collections::HashMap<String, String>>>,
}
#[activities]
impl AdaptiveActivities {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        self: std::sync::Arc<Self>,
        _ctx: ActivityContext,
        req: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        let mode = if req.phase == Phase::Cancel {
            self.modes
                .lock()
                .unwrap()
                .get(&req.run_id)
                .cloned()
                .expect("known run")
        } else {
            let mode = req.brief.instructions[0].clone();
            self.modes
                .lock()
                .unwrap()
                .insert(req.run_id.clone(), mode.clone());
            mode
        };
        let task = req.task.clone().unwrap_or_default();
        self.events
            .lock()
            .unwrap()
            .push(format!("{mode}:{:?}:{task}:start", req.phase));
        let mut out = PhaseResponse::default();
        match req.phase {
            Phase::Snapshot | Phase::Extract => panic!("legacy fixture received incremental phase"),
            Phase::Clarify => (),
            Phase::Plan => {
                if mode == "review-followup" && req.draft_id.is_some() {
                    while !self.released.lock().unwrap().contains(&mode) {
                        tokio::time::sleep(Duration::from_millis(50)).await;
                    }
                }
                out.tasks = if mode == "review-followup" {
                    vec!["ready".into()]
                } else if mode == "rolling" {
                    vec!["first".into(), "two".into(), "three".into(), "four".into()]
                } else {
                    vec!["late".into()]
                }
            }
            Phase::Research => {
                if mode == "rolling" {
                    tokio::time::sleep(Duration::from_millis(if task == "first" {
                        1800
                    } else {
                        100
                    }))
                    .await;
                } else if task == "late" {
                    while !self.released.lock().unwrap().contains(&mode) {
                        tokio::time::sleep(Duration::from_millis(50)).await;
                    }
                }
                out.finding = Some(format!("finding:{task}"));
            }
            Phase::Finalize => {
                assert_eq!(
                    req.wrapping_up,
                    mode != "rolling" && (mode != "review-followup" || req.cycle > 1)
                );
                if mode != "review-followup" || req.cycle > 1 {
                    self.released.lock().unwrap().insert(mode.clone());
                }
                if mode == "hard" || mode == "cancel" {
                    while !self.cancelled.lock().unwrap().contains(&mode) {
                        tokio::time::sleep(Duration::from_millis(50)).await;
                    }
                }
                out.approved = true;
                if mode == "rolling" {
                    out.findings = vec![
                        "finding:first".into(),
                        "finding:two".into(),
                        "finding:three".into(),
                        "finding:four".into(),
                    ];
                } else {
                    if mode == "review-followup" {
                        out.findings = vec!["finding:ready".into()];
                        if req.cycle > 1 {
                            assert!(!req.feedback.is_empty());
                            out.gaps = vec!["review follow-up not researched".into()];
                        }
                    } else {
                        out.gaps = vec!["late".into()];
                    }
                }
            }
            Phase::Draft | Phase::Assemble => {
                out.draft_id = Some("draft".into());
                out.draft_digest = Some("a".repeat(64));
            }
            Phase::Edit => out.proposal_id = Some("proposal".into()),
            Phase::Review => {
                if mode == "review-followup" && req.cycle == 1 {
                    out.feedback = vec!["needs new evidence".into()];
                } else {
                    out.approved = true;
                    out.approved_digest = Some("a".repeat(64));
                }
            }
            Phase::Publish => {
                out.artifact_id = Some("report".into());
                out.approved_digest = Some("a".repeat(64));
            }
            Phase::Cancel => {
                self.released.lock().unwrap().insert(mode.clone());
                self.cancelled.lock().unwrap().insert(mode.clone());
                out.approved = true;
            }
        }
        self.events
            .lock()
            .unwrap()
            .push(format!("{mode}:{:?}:{task}:done", req.phase));
        Ok(scoped_fixture(&req, out))
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; runs 60 seconds to exercise the hard deadline"]
async fn adaptive_rolling_soft_partial_hard_and_owner_cancel()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("test-{}", uuid::Uuid::new_v4());
            let activities = AdaptiveActivities::default();
            let events = activities.events.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let worker_task = tokio::task::spawn_local(async move { worker.run().await });
            let start = |mode: &str| NewRun {
                noninteractive: false,
                incremental: false,
                kind: RunKind::Research,
                brief: mode.into(),
                profile: Profile {
                    fanout: 2,
                    budget_seconds: if mode == "rolling" { 600 } else { 60 },
                    review_cycles: 1,
                },
            };
            let rolling = client
                .start_workflow(
                    ResearchWorkflow::run,
                    start("rolling"),
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let soft = client
                .start_workflow(
                    ResearchWorkflow::run,
                    start("soft"),
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let hard = client
                .start_workflow(
                    ResearchWorkflow::run,
                    start("hard"),
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let cancel = client
                .start_workflow(
                    ResearchWorkflow::run,
                    start("cancel"),
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let paused = client
                .start_workflow(
                    ResearchWorkflow::run,
                    start("paused"),
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(10), async {
                while !events
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|v| v == "paused:Research:late:start")
                {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            })
            .await?;
            paused
                .signal(
                    ResearchWorkflow::pause,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let mut followup_run = start("review-followup");
            followup_run.profile.review_cycles = 2;
            let followup = client
                .start_workflow(
                    ResearchWorkflow::run,
                    followup_run,
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let rolling_result = tokio::time::timeout(
                Duration::from_secs(10),
                rolling.get_result(Default::default()),
            )
            .await??;
            assert_eq!(rolling_result.status, "completed");
            assert!(!rolling_result.partial);
            {
                let log = events.lock().unwrap();
                let third = log
                    .iter()
                    .position(|v| v == "rolling:Research:three:start")
                    .unwrap();
                let first_done = log
                    .iter()
                    .position(|v| v == "rolling:Research:first:done")
                    .unwrap();
                assert!(
                    third < first_done,
                    "a free slot should start the next task before the slow first task finishes"
                );
            }
            tokio::time::timeout(Duration::from_secs(40), async {
                loop {
                    if events
                        .lock()
                        .unwrap()
                        .iter()
                        .any(|v| v == "cancel:Finalize::start")
                    {
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            })
            .await?;
            tokio::time::sleep(Duration::from_millis(500)).await;
            assert!(
                !events
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|v| v == "paused:Finalize::start"),
                "paused run must not finalize automatically"
            );
            paused
                .signal(
                    ResearchWorkflow::resume,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            cancel
                .signal(
                    ResearchWorkflow::cancel,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let soft_result =
                tokio::time::timeout(Duration::from_secs(10), soft.get_result(Default::default()))
                    .await??;
            assert_eq!(soft_result.status, "insufficient_evidence");
            assert!(soft_result.partial);
            assert_eq!(soft_result.gaps, vec!["late"]);
            let resumed = tokio::time::timeout(
                Duration::from_secs(10),
                paused.get_result(Default::default()),
            )
            .await??;
            assert_eq!(resumed.status, "insufficient_evidence");
            assert!(resumed.partial);
            let followup_result = tokio::time::timeout(
                Duration::from_secs(10),
                followup.get_result(Default::default()),
            )
            .await??;
            assert_eq!(followup_result.status, "completed");
            assert!(followup_result.partial);
            assert_eq!(
                followup_result.gaps,
                vec!["review follow-up not researched"]
            );
            assert_eq!(followup_result.cycles, 2);
            let cancelled = tokio::time::timeout(
                Duration::from_secs(10),
                cancel.get_result(Default::default()),
            )
            .await??;
            assert_eq!(cancelled.status, "cancelled");
            assert!(cancelled.artifact_id.is_none());
            let timed_out =
                tokio::time::timeout(Duration::from_secs(45), hard.get_result(Default::default()))
                    .await??;
            assert_eq!(timed_out.status, "timed_out");
            assert!(timed_out.artifact_id.is_none());
            let log = events.lock().unwrap().clone();
            assert!(log.iter().any(|v| v == "hard:Cancel::done"));
            assert!(log.iter().any(|v| v == "cancel:Cancel::done"));
            assert!(!log.iter().any(|v| v.starts_with("hard:Publish:")));
            assert!(!log.iter().any(|v| v.starts_with("cancel:Publish:")));
            shutdown();
            tokio::time::timeout(Duration::from_secs(10), worker_task).await???;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[derive(Clone, Default)]
struct RefinementActivities(std::sync::Arc<std::sync::Mutex<Vec<PhaseRequest>>>);
#[activities]
impl RefinementActivities {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        self: std::sync::Arc<Self>,
        _ctx: ActivityContext,
        req: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        self.0.lock().unwrap().push(req.clone());
        let mut out = PhaseResponse::default();
        match req.phase {
            Phase::Snapshot | Phase::Extract => panic!("legacy fixture received incremental phase"),
            Phase::Clarify => (),
            Phase::Plan if req.draft_id.is_none() => out.tasks = vec!["initial".into()],
            Phase::Plan => {
                out.tasks = vec!["followup".into()];
                out.edit_tasks = vec!["first-section".into(), "second-section".into()];
            }
            Phase::Research => {
                out.finding = Some(format!("finding:{}", req.task.as_deref().unwrap()))
            }
            Phase::Finalize => {
                out.approved = true;
                out.findings = if req.cycle == 1 {
                    vec!["finding:initial".into()]
                } else {
                    vec!["finding:initial".into(), "finding:followup".into()]
                };
            }
            Phase::Edit
                if req.brief.instructions[0] == "edit-conflict"
                    && req.task.as_deref() == Some("second-section") =>
            {
                return Err(temporalio_common::error::ApplicationFailure::builder(
                    std::io::Error::other("invalid editor output"),
                )
                .type_name("INVALID_AGENT_OUTPUT".into())
                .non_retryable(true)
                .build()
                .into());
            }
            Phase::Edit => {
                out.proposal_id = Some(format!("proposal:{}", req.task.as_deref().unwrap()))
            }
            Phase::Assemble if req.brief.instructions[0] == "conflict" => {
                return Err(temporalio_common::error::ApplicationFailure::builder(
                    std::io::Error::other("overlap"),
                )
                .type_name("EDIT_CONFLICT".into())
                .non_retryable(true)
                .build()
                .into());
            }
            Phase::Assemble => {
                out.draft_id = Some("draft-2".into());
                out.draft_digest = Some("b".repeat(64));
            }
            Phase::Draft => {
                out.draft_id = Some(
                    if req.draft_id.is_some() {
                        "draft-2"
                    } else {
                        "draft-1"
                    }
                    .into(),
                );
                out.draft_digest = Some(if req.draft_id.is_some() { "b" } else { "a" }.repeat(64));
            }
            Phase::Review if req.draft_id.as_deref() == Some("draft-1") => {
                out.feedback = vec!["improve comparison".into()]
            }
            Phase::Review => {
                out.approved = true;
                out.approved_digest = Some("b".repeat(64));
            }
            Phase::Publish => {
                out.artifact_id = Some("report".into());
                out.approved_digest = Some("b".repeat(64));
            }
            Phase::Cancel => out.approved = true,
        }
        Ok(scoped_fixture(&req, out))
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn review_refines_existing_draft_and_conflicts_preserve_all_proposals()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("test-{}", uuid::Uuid::new_v4());
            let activities = RefinementActivities::default();
            let records = activities.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let worker_task = tokio::task::spawn_local(async move { worker.run().await });
            for mode in ["assemble", "conflict", "edit-conflict"] {
                let run = NewRun {
                    noninteractive: false,
                    incremental: false,
                    kind: RunKind::Research,
                    brief: mode.into(),
                    profile: Profile {
                        fanout: 2,
                        budget_seconds: 120,
                        review_cycles: 2,
                    },
                };
                let handle = client
                    .start_workflow(
                        ResearchWorkflow::run,
                        run,
                        WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                    )
                    .await?;
                let result = tokio::time::timeout(
                    Duration::from_secs(15),
                    handle.get_result(Default::default()),
                )
                .await??;
                assert_eq!(result.status, "completed");
                assert_eq!(result.cycles, 2);
                let history: Vec<_> = records
                    .lock()
                    .unwrap()
                    .iter()
                    .filter(|r| r.brief.instructions[0] == mode)
                    .cloned()
                    .collect();
                let next_plan = history
                    .iter()
                    .find(|r| r.phase == Phase::Plan && r.draft_id.is_some())
                    .unwrap();
                assert_eq!(next_plan.draft_id.as_deref(), Some("draft-1"));
                assert_eq!(
                    next_plan.base_digest.as_deref(),
                    Some("a".repeat(64).as_str())
                );
                assert_eq!(next_plan.feedback, vec!["improve comparison"]);
                assert_eq!(next_plan.findings, vec!["finding:initial"]);
                let last_research = history
                    .iter()
                    .rposition(|r| r.phase == Phase::Research)
                    .unwrap();
                let first_edit = history.iter().position(|r| r.phase == Phase::Edit).unwrap();
                assert!(first_edit > last_research);
                let Some(assembled) = history.iter().find(|r| r.phase == Phase::Assemble) else {
                    assert_eq!(mode, "edit-conflict");
                    let fallback: Vec<_> = history
                        .iter()
                        .filter(|r| r.phase == Phase::Draft && r.draft_id.is_some())
                        .collect();
                    assert_eq!(fallback.len(), 1);
                    assert_eq!(fallback[0].proposals, vec!["proposal:first-section"]);
                    assert!(
                        fallback[0]
                            .feedback
                            .iter()
                            .any(|f| f.contains("second-section"))
                    );
                    assert_eq!(
                        history
                            .iter()
                            .filter(|r| r.phase == Phase::Research)
                            .count(),
                        2
                    );
                    continue;
                };
                assert_eq!(assembled.proposals.len(), 2);
                assert_eq!(assembled.findings.len(), 2);
                let second_review = history
                    .iter()
                    .find(|r| r.phase == Phase::Review && r.draft_id.as_deref() == Some("draft-2"))
                    .unwrap();
                assert_eq!(second_review.proposals, assembled.proposals);
                assert_eq!(
                    second_review.base_digest.as_deref(),
                    Some("b".repeat(64).as_str())
                );
                let publication = history.iter().find(|r| r.phase == Phase::Publish).unwrap();
                assert_eq!(publication.proposals, assembled.proposals);
                let followup_drafts: Vec<_> = history
                    .iter()
                    .filter(|r| r.phase == Phase::Draft && r.draft_id.is_some())
                    .collect();
                if mode == "conflict" {
                    assert_eq!(followup_drafts.len(), 1);
                    assert_eq!(followup_drafts[0].proposals, assembled.proposals);
                } else {
                    assert!(followup_drafts.is_empty());
                }
            }
            shutdown();
            tokio::time::timeout(Duration::from_secs(10), worker_task).await???;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires read-only Temporal connection and REPLAY_WORKFLOW_ID"]
async fn legacy_history_replays_without_adaptive_marker() -> Result<(), Box<dyn std::error::Error>>
{
    let (conn, opts) = temporalio_client::ClientOptions::load_from_config(
        temporalio_client::envconfig::LoadClientConfigProfileOptions::default(),
    )?;
    let client =
        temporalio_client::Client::new(temporalio_client::Connection::connect(conn).await?, opts)?;
    let handle =
        client.get_workflow_handle::<ResearchWorkflow>(std::env::var("REPLAY_WORKFLOW_ID")?);
    let history = handle.fetch_history(temporalio_client::WorkflowFetchHistoryOptions::default());
    let options = temporalio_sdk::workflow_replayer::WorkflowReplayerOptions::new()
        .register_workflow::<ResearchWorkflow>()?
        .build();
    temporalio_sdk::workflow_replayer::WorkflowReplayer::new(options)?
        .replay_workflow(history)
        .await?;
    Ok(())
}

#[derive(Clone, Default)]
struct LargeFeedbackActivities(std::sync::Arc<std::sync::Mutex<Vec<PhaseRequest>>>);
#[activities]
impl LargeFeedbackActivities {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        self: std::sync::Arc<Self>,
        _ctx: ActivityContext,
        request: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        self.0.lock().unwrap().push(request.clone());
        let mut response = PhaseResponse::default();
        match request.phase {
            Phase::Snapshot | Phase::Extract => panic!("legacy fixture received incremental phase"),
            Phase::Clarify => (),
            Phase::Plan if request.cycle == 1 => response.tasks = vec!["initial task".into()],
            Phase::Plan => (),
            Phase::Research => response.finding = Some("finding:one".into()),
            Phase::Finalize => {
                response.approved = true;
                response.findings = vec!["finding:one".into()];
            }
            Phase::Draft | Phase::Assemble => {
                response.draft_id = Some(format!("draft-{}", request.cycle));
                response.draft_digest = Some("a".repeat(64));
            }
            Phase::Review => response.feedback = vec!["x".repeat(60_000); 10],
            Phase::Cancel => response.approved = true,
            _ => return Err(std::io::Error::other("unexpected phase").into()),
        }
        Ok(scoped_fixture(&request, response))
    }
}
#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn oversized_accumulated_feedback_fails_with_compact_confirmed_cleanup()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("test-{}", uuid::Uuid::new_v4());
            let activities = LargeFeedbackActivities::default();
            let records = activities.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let worker_task = tokio::task::spawn_local(async move { worker.run().await });
            let run = NewRun {
                noninteractive: false,
                incremental: false,
                kind: RunKind::Research,
                brief: "bounded feedback".into(),
                profile: Profile {
                    fanout: 1,
                    budget_seconds: 120,
                    review_cycles: 3,
                },
            };
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    run,
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "evidence_context_limit");
            assert!(result.artifact_id.is_none());
            let records = records.lock().unwrap().clone();
            assert_eq!(
                records.iter().filter(|r| r.phase == Phase::Review).count(),
                2
            );
            assert_eq!(records.iter().filter(|r| r.phase == Phase::Plan).count(), 2);
            let cleanup = records
                .iter()
                .find(|r| r.phase == Phase::Cancel)
                .expect("confirmed cleanup must run");
            assert_eq!(cleanup.brief.instructions, vec!["confirmed cleanup"]);
            assert!(
                cleanup.feedback.is_empty()
                    && cleanup.findings.is_empty()
                    && cleanup.gaps.is_empty()
                    && cleanup.proposals.is_empty()
            );
            assert!(serde_json::to_vec(cleanup)?.len() < 1024);
            shutdown();
            tokio::time::timeout(Duration::from_secs(10), worker_task).await???;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[derive(Clone, Default)]
struct ScopedActivities(std::sync::Arc<std::sync::Mutex<Vec<PhaseRequest>>>);
#[activities]
impl ScopedActivities {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        self: std::sync::Arc<Self>,
        _ctx: ActivityContext,
        request: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        use agent_core::protocol::{Effort, WorkPacket};
        self.0.lock().unwrap().push(request.clone());
        let mut response = PhaseResponse::default();
        if request.phase == Phase::Clarify {
            response.searches_used = Some(
                if request.brief.instructions[0] == "budget revision" && request.brief.revision > 1
                {
                    16
                } else {
                    0
                },
            );
        }
        match request.phase {
            Phase::Snapshot | Phase::Extract => panic!("legacy fixture received incremental phase"),
            Phase::Clarify
                if request.brief.revision == 1
                    && request.brief.instructions[0] != "over budget"
                    && request.brief.instructions[0] != "budget revision"
                    && request.brief.instructions[0] != "audit question" =>
            {
                response.clarification_id = Some("question-1".into());
                response.questions = vec!["Which location?".into()];
            }
            Phase::Clarify => (),
            Phase::Plan
                if request.brief.instructions[0] == "audit question"
                    && request.brief.revision == 1 =>
            {
                response.questions = vec!["Which baseline?".into()];
                response.clarification_id = Some("audit-question-1".into());
            }
            Phase::Plan => {
                let packet = |id: &str, deps: Vec<&str>| WorkPacket {
                    id: id.into(),
                    task: id.into(),
                    scope: format!("scope {id}"),
                    exclusions: vec![],
                    depends_on: deps.into_iter().map(str::to_owned).collect(),
                    effort: Effort::Quick,
                    stop_when: "Enough public sources".into(),
                    requirement_ids: vec![],
                };
                response.work_packets = if request.brief.instructions[0] == "budget revision" {
                    vec![packet("a", vec![])]
                } else if request.brief.instructions[0] == "over budget" {
                    (0..49).map(|i| packet(&format!("p{i}"), vec![])).collect()
                } else {
                    vec![
                        packet("a", vec![]),
                        packet("bad", vec![]),
                        packet("b", vec!["a"]),
                        packet("blocked", vec!["bad"]),
                    ]
                };
            }
            Phase::Research if request.task.as_deref() == Some("bad") => {
                return Err(temporalio_common::error::ApplicationFailure::builder(
                    std::io::Error::other("invalid"),
                )
                .type_name("INVALID_AGENT_OUTPUT".into())
                .non_retryable(true)
                .build()
                .into());
            }
            Phase::Research => {
                if request.task.as_deref() == Some("b") {
                    assert!(request.findings.contains(&"finding:a".to_string()));
                }
                response.finding = Some(format!("finding:{}", request.task.as_deref().unwrap()));
            }
            Phase::Finalize => {
                response.approved = true;
                response.findings = vec!["finding:a".into(), "finding:b".into()];
                response.gaps = request.gaps;
                response.searches_used = Some(16);
            }
            Phase::Draft => {
                response.draft_id = Some("draft".into());
                response.draft_digest = Some("a".repeat(64));
            }
            Phase::Review => {
                if request.brief.instructions[0] == "budget revision" && request.brief.revision == 1
                {
                    tokio::time::sleep(Duration::from_secs(15)).await;
                }
                response.approved = true;
                response.approved_digest = Some("a".repeat(64));
            }
            Phase::Publish => {
                response.artifact_id = Some("report".into());
                response.approved_digest = Some("a".repeat(64));
            }
            Phase::Cancel => response.approved = true,
            _ => return Err(std::io::Error::other("unexpected phase").into()),
        }
        Ok(response)
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn scoped_clarification_and_dependencies_gate_execution()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("scoped-test-{}", uuid::Uuid::new_v4());
            let activities = ScopedActivities::default();
            let records = activities.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "compare".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: false,
                    },
                    WorkflowStartOptions::new(&queue, format!("scoped-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(15), async {
                while !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.phase == Phase::Clarify)
                {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            })
            .await?;
            tokio::time::sleep(Duration::from_millis(500)).await;
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.phase == Phase::Plan)
            );
            handle
                .signal(
                    ResearchWorkflow::revise_brief,
                    Brief {
                        revision: 2,
                        instructions: vec!["compare".into(), "Seattle".into()],
                    },
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let output = tokio::time::timeout(
                Duration::from_secs(20),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(output.status, "completed");
            assert!(output.partial);
            let list = records.lock().unwrap().clone();
            assert!(!list.iter().any(|r| r.task.as_deref() == Some("blocked")));
            let initial_plan = list.iter().find(|r| r.phase == Phase::Plan).unwrap();
            assert_eq!(initial_plan.search_budget_remaining, Some(384));
            let b = list
                .iter()
                .find(|r| r.task.as_deref() == Some("b"))
                .unwrap();
            assert!(b.findings.contains(&"finding:a".to_string()));
            assert!(list.iter().any(
                |r| r.phase == Phase::Finalize && r.gaps.iter().any(|g| g.contains("blocked"))
            ));
            let scheduled_id = format!("scheduled-{}", uuid::Uuid::new_v4());
            let scheduled = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "compare".into(),
                        profile: Profile::default(),
                        noninteractive: true,
                        incremental: false,
                    },
                    WorkflowStartOptions::new(&queue, scheduled_id.clone()).build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                scheduled.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "clarification_required");
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.run_id == scheduled_id && r.phase == Phase::Plan)
            );
            let oversized_id = format!("oversized-{}", uuid::Uuid::new_v4());
            let oversized = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "over budget".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: false,
                    },
                    WorkflowStartOptions::new(&queue, oversized_id.clone()).build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                oversized.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "invalid_activity_response");
            let events = records.lock().unwrap().clone();
            assert!(
                !events
                    .iter()
                    .any(|r| r.run_id == oversized_id && r.phase == Phase::Research)
            );
            assert!(
                events
                    .iter()
                    .any(|r| r.run_id == oversized_id && r.phase == Phase::Cancel)
            );
            let budget_id = format!("budget-{}", uuid::Uuid::new_v4());
            let budget = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "budget revision".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: false,
                    },
                    WorkflowStartOptions::new(&queue, budget_id.clone()).build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(20), async {
                while !records.lock().unwrap().iter().any(|r| {
                    r.run_id == budget_id && r.phase == Phase::Review && r.brief.revision == 1
                }) {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            })
            .await?;
            budget
                .signal(
                    ResearchWorkflow::revise_brief,
                    Brief {
                        revision: 2,
                        instructions: vec!["budget revision".into(), "new scope".into()],
                    },
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                budget.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "completed");
            let plan_remaining = records
                .lock()
                .unwrap()
                .iter()
                .find(|r| r.run_id == budget_id && r.phase == Phase::Plan && r.brief.revision == 2)
                .unwrap()
                .search_budget_remaining;
            assert_eq!(
                plan_remaining,
                Some(368),
                "a revision must not reset the initial search allocation"
            );
            let audit_id = format!("audit-question-{}", uuid::Uuid::new_v4());
            let audit = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "audit question".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: false,
                    },
                    WorkflowStartOptions::new(&queue, audit_id.clone()).build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(20), async {
                while !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.run_id == audit_id && r.phase == Phase::Plan)
                {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            })
            .await?;
            tokio::time::sleep(Duration::from_millis(300)).await;
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.run_id == audit_id && r.phase == Phase::Research)
            );
            audit
                .signal(
                    ResearchWorkflow::revise_brief,
                    Brief {
                        revision: 2,
                        instructions: vec!["audit question".into(), "same baseline".into()],
                    },
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let output = tokio::time::timeout(
                Duration::from_secs(20),
                audit.get_result(Default::default()),
            )
            .await??;
            assert_eq!(output.status, "completed");
            let audit_records = records.lock().unwrap().clone();
            assert!(audit_records.iter().any(|r| r.run_id == audit_id
                && r.phase == Phase::Clarify
                && r.brief.revision == 2));
            let scheduled_audit_id = format!("scheduled-audit-{}", uuid::Uuid::new_v4());
            let scheduled_audit = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "audit question".into(),
                        profile: Profile::default(),
                        noninteractive: true,
                        incremental: false,
                    },
                    WorkflowStartOptions::new(&queue, scheduled_audit_id.clone()).build(),
                )
                .await?;
            let output = tokio::time::timeout(
                Duration::from_secs(20),
                scheduled_audit.get_result(Default::default()),
            )
            .await??;
            assert_eq!(output.status, "clarification_required");
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.run_id == scheduled_audit_id && r.phase == Phase::Research)
            );
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[derive(Clone, Default)]
struct IncrementalActivities(
    std::sync::Arc<std::sync::Mutex<Vec<PhaseRequest>>>,
    std::sync::Arc<std::sync::atomic::AtomicBool>,
    std::sync::Arc<std::sync::atomic::AtomicBool>,
);
#[activities]
impl IncrementalActivities {
    #[activity(name = "ResearchActivities::call")]
    async fn call(
        self: std::sync::Arc<Self>,
        _ctx: ActivityContext,
        request: PhaseRequest,
    ) -> Result<PhaseResponse, ActivityError> {
        use agent_core::protocol::{
            AnswerContract, Effort, Requirement, ReviewAction, SliceState, WorkPacket,
        };
        self.0.lock().unwrap().push(request.clone());
        let mut out = PhaseResponse::default();
        match request.phase {
            Phase::Clarify if request.brief.instructions[0] == "planning-timeout" => {
                use std::sync::atomic::Ordering;
                self.2.store(true, Ordering::SeqCst);
                while !self.1.load(Ordering::SeqCst) {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }
                self.2.store(false, Ordering::SeqCst);
                return Err(std::io::Error::other("confirmed remote cancellation").into());
            }
            Phase::Clarify => {
                out.searches_used = Some(0);
                if request.brief.instructions[0] == "single-question" {
                    out.questions = vec!["Which fixture?".into()];
                    out.clarification_id = Some("question-1".into());
                }
            }
            Phase::Plan => {
                if request.brief.instructions[0].starts_with("planning-exhausted")
                    && request.cycle == 2
                {
                    return Err(temporalio_common::error::ApplicationFailure::builder(
                        std::io::Error::other("fixture planning budget exhausted"),
                    )
                    .type_name("PLANNING_BUDGET_EXHAUSTED".to_owned())
                    .non_retryable(true)
                    .build()
                    .into());
                }
                out.answer_contract = Some(AnswerContract {
                    requirements: vec![Requirement {
                        id: "r1".into(),
                        question: "What is the answer?".into(),
                        priority: "core".into(),
                    }],
                    constraints: vec![],
                    unknowns: vec![],
                });
                if request.brief.instructions[0] == "coverage-followup" && request.cycle == 2 {
                    assert_eq!(request.review_action, Some(ReviewAction::Investigate));
                    assert!(request.review_issues.iter().any(|i| i.target == "r1"));
                }
                out.work_packets = vec![WorkPacket {
                    id: "p1".into(),
                    task: "first".into(),
                    scope: "sources".into(),
                    exclusions: vec![],
                    depends_on: vec![],
                    effort: Effort::Quick,
                    stop_when: "enough".into(),
                    requirement_ids: vec!["r1".into()],
                }];
                if request.brief.instructions[0].starts_with("extraction-") {
                    let mut second = out.work_packets[0].clone();
                    second.id = "p2".into();
                    second.task = "second".into();
                    out.work_packets.push(second);
                }
                if request.brief.instructions[0] == "followup-provisional" && request.cycle == 2 {
                    let mut second = out.work_packets[0].clone();
                    second.id = "p2".into();
                    second.task = "second".into();
                    out.work_packets.push(second);
                }
            }
            Phase::Research if request.brief.instructions[0].starts_with("extraction-") => {
                if request.work.as_ref().unwrap().id == "p2" {
                    tokio::time::sleep(Duration::from_secs(2)).await;
                }
                if request.brief.instructions[0] == "extraction-time-limit"
                    && request.work.as_ref().unwrap().id == "p1"
                {
                    return Err(temporalio_common::error::ApplicationFailure::builder(
                        std::io::Error::other("fixture limit"),
                    )
                    .type_name("SLICE_TIME_LIMIT".to_owned())
                    .non_retryable(true)
                    .build()
                    .into());
                }
                out.slice_state = Some(SliceState::Blocked);
                out.stop_reason = Some("model_interrupted".into());
                if matches!(
                    request.brief.instructions[0].as_str(),
                    "extraction-existing-checkpoint" | "extraction-recovery-failed"
                ) {
                    out.checkpoint = Some("checkpoint:existing".into());
                }
            }
            Phase::Extract => {
                assert!(request.extraction_recovery);
                if request.brief.instructions[0] == "extraction-nonblocking"
                    && request.work.as_ref().unwrap().id == "p1"
                {
                    // With fanout=1 an inline recovery would prevent p2 from
                    // starting and this assertion would time out.
                    tokio::time::timeout(Duration::from_secs(5), async {
                        loop {
                            if self.0.lock().unwrap().iter().any(|r| {
                                r.phase == Phase::Research
                                    && r.work.as_ref().is_some_and(|p| p.id == "p2")
                            }) {
                                break;
                            }
                            tokio::time::sleep(Duration::from_millis(20)).await;
                        }
                    })
                    .await
                    .expect("next packet must start while recovery is pending");
                }
                if request.brief.instructions[0] == "extraction-recovery-failed" {
                    return Err(temporalio_common::error::ApplicationFailure::builder(
                        std::io::Error::other("fixture recovery failed"),
                    )
                    .type_name("INVALID_ACTIVITY_RESPONSE".to_owned())
                    .non_retryable(true)
                    .build()
                    .into());
                }
                if request.brief.instructions[0].starts_with("extraction-fence-")
                    && request.brief.revision == 1
                    && request.work.as_ref().unwrap().id == "p1"
                {
                    use std::sync::atomic::Ordering;
                    self.2.store(true, Ordering::SeqCst);
                    while !self.1.load(Ordering::SeqCst) {
                        tokio::time::sleep(Duration::from_millis(20)).await;
                    }
                    self.2.store(false, Ordering::SeqCst);
                }
                out.slice_state = Some(SliceState::NoProgress);
                if request.brief.instructions[0] != "extraction-empty"
                    && request.work.as_ref().unwrap().id == "p1"
                {
                    out.checkpoint = Some(
                        if request.brief.instructions[0].starts_with("extraction-fence-")
                            && request.brief.revision == 1
                        {
                            "checkpoint:stale-extracted"
                        } else {
                            "checkpoint:extracted"
                        }
                        .into(),
                    );
                }
            }
            Phase::Research if request.slice == 0 => {
                out.slice_state = Some(SliceState::Continue);
                out.checkpoint = Some("checkpoint:one".into());
                out.next_action = Some("check comparison".into());
            }
            Phase::Research => {
                if request.brief.instructions[0] == "cancel" {
                    use std::sync::atomic::Ordering;
                    self.2.store(true, Ordering::SeqCst);
                    while !self.1.load(Ordering::SeqCst) {
                        tokio::time::sleep(Duration::from_millis(20)).await;
                    }
                    self.2.store(false, Ordering::SeqCst);
                    return Err(std::io::Error::other("confirmed remote cancellation").into());
                }
                if request.brief.instructions[0] == "fallback" {
                    tokio::time::sleep(Duration::from_secs(2)).await;
                }
                assert_eq!(request.slice, 1);
                assert_eq!(request.checkpoint.as_deref(), Some("checkpoint:one"));
                if !request.adaptive_research && request.brief.instructions[0] != "fallback" {
                    assert!(
                        request
                            .feedback
                            .iter()
                            .any(|f| f == "check a missing comparison")
                    );
                }
                out.slice_state = Some(SliceState::Complete);
                out.finding = Some("finding:one".into());
            }
            Phase::Snapshot => {
                out.snapshot_id = Some("provisional".into());
                out.snapshot_digest = Some("a".repeat(64));
                out.findings = if request.brief.instructions[0].starts_with("extraction-") {
                    if request.brief.instructions[0] == "extraction-recovery-failed" {
                        vec!["checkpoint:existing".into()]
                    } else if request.brief.instructions[0] != "extraction-empty"
                        && self.0.lock().unwrap().iter().any(|r| {
                            r.phase == Phase::Extract
                                && r.work.as_ref().is_some_and(|p| p.id == "p1")
                        })
                    {
                        vec!["checkpoint:extracted".into()]
                    } else {
                        vec![]
                    }
                } else {
                    vec!["finding:partial".into()]
                };
                if request.brief.instructions[0] == "fallback" {
                    out.gaps = vec!["Research remains in progress".into()];
                }
            }
            Phase::Finalize if request.coverage_wrapup => {
                assert!(request.partial && request.wrapping_up);
                assert_eq!(request.cycle, 1, "wrap-up must seal the reviewed cycle");
                out.approved = true;
                out.findings = request.findings.clone();
                out.gaps = request.gaps.clone();
                out.snapshot_id = Some("coverage-sealed".into());
                out.snapshot_digest = Some("d".repeat(64));
            }
            Phase::Finalize if request.fallback => {
                assert!(request.partial);
                out.approved = true;
                out.snapshot_id = request.snapshot_id.clone();
                out.snapshot_digest = request.snapshot_digest.clone();
                out.findings = request.findings.clone();
                out.gaps = request.gaps.clone();
            }
            Phase::Finalize => {
                out.approved = true;
                out.searches_used = Some(2);
                out.snapshot_id = Some("sealed".into());
                out.snapshot_digest = Some("b".repeat(64));
                out.findings = if request.brief.instructions[0].starts_with("extraction-") {
                    if request.brief.instructions[0] == "extraction-recovery-failed" {
                        vec!["checkpoint:existing".into()]
                    } else if request.brief.instructions[0] == "extraction-empty" {
                        vec![]
                    } else {
                        vec!["checkpoint:extracted".into()]
                    }
                } else {
                    vec!["finding:one".into()]
                };
                if request.brief.instructions[0].starts_with("extraction-") {
                    out.gaps = request.gaps.clone();
                }
                if request.brief.instructions[0] == "planning-exhausted-partial" {
                    out.gaps = vec!["Research remains incomplete".into()];
                }
            }
            Phase::Draft => {
                if request.brief.instructions[0] == "followup-provisional"
                    && request.snapshot_id.as_deref() == Some("provisional")
                {
                    let expected = self
                        .0
                        .lock()
                        .unwrap()
                        .iter()
                        .rev()
                        .find(|r| r.phase == Phase::Snapshot)
                        .unwrap()
                        .cycle;
                    assert_eq!(
                        request.cycle, expected,
                        "provisional draft must use its snapshot cycle"
                    );
                }
                out.draft_id = Some(format!("draft-{}", request.snapshot_id.as_deref().unwrap()));
                out.draft_digest = Some("c".repeat(64));
            }
            Phase::Review
                if request.snapshot_id.as_deref() == Some("provisional")
                    && request.brief.instructions[0] == "fallback" =>
            {
                out.review_action = Some(ReviewAction::Accept);
                out.approved = true;
                out.approved_digest = Some("c".repeat(64));
            }
            Phase::Review if request.snapshot_id.as_deref() == Some("provisional") => {
                if request.brief.instructions[0] == "revision-review" && request.brief.revision == 1
                {
                    use std::sync::atomic::Ordering;
                    self.2.store(true, Ordering::SeqCst);
                    while !self.1.load(Ordering::SeqCst) {
                        tokio::time::sleep(Duration::from_millis(20)).await;
                    }
                    self.2.store(false, Ordering::SeqCst);
                }
                if request.brief.instructions[0] == "async-review" {
                    tokio::time::timeout(Duration::from_secs(5), async {
                        while !self
                            .0
                            .lock()
                            .unwrap()
                            .iter()
                            .any(|r| r.phase == Phase::Research && r.slice == 1)
                        {
                            tokio::time::sleep(Duration::from_millis(20)).await;
                        }
                    })
                    .await
                    .map_err(|_| std::io::Error::other("continuation blocked behind review"))?;
                }
                if request.brief.instructions[0] == "followup-provisional" {
                    let expected = self
                        .0
                        .lock()
                        .unwrap()
                        .iter()
                        .rev()
                        .find(|r| r.phase == Phase::Snapshot)
                        .unwrap()
                        .cycle;
                    assert_eq!(
                        request.cycle, expected,
                        "provisional review must use its snapshot cycle"
                    );
                }
                out.review_action = Some(ReviewAction::Investigate);
                out.feedback = vec![
                    if request.brief.instructions[0] == "revision-review"
                        && request.brief.revision == 1
                    {
                        "stale feedback marker"
                    } else {
                        "check a missing comparison"
                    }
                    .into(),
                ];
            }
            Phase::Review
                if request.brief.instructions[0] == "followup-provisional"
                    && request.cycle == 1 =>
            {
                out.review_action = Some(ReviewAction::Investigate);
                out.feedback = vec!["check a missing comparison".into()];
            }
            Phase::Review => {
                assert!(matches!(
                    request.snapshot_id.as_deref(),
                    Some("sealed" | "coverage-sealed")
                ));
                out.review_action = Some(ReviewAction::Accept);
                out.approved = true;
                out.approved_digest = Some("c".repeat(64));
            }
            Phase::Publish => {
                assert_eq!(
                    request.snapshot_id.as_deref(),
                    Some(if request.brief.instructions[0] == "fallback" {
                        "provisional"
                    } else if matches!(
                        request.brief.instructions[0].as_str(),
                        "coverage-exhausted" | "planning-exhausted-full"
                    ) {
                        "coverage-sealed"
                    } else {
                        "sealed"
                    })
                );
                out.artifact_id = Some("report".into());
                out.approved_digest = Some("c".repeat(64));
            }
            Phase::Cancel => {
                use std::sync::atomic::Ordering;
                self.1.store(true, Ordering::SeqCst);
                while self.2.load(Ordering::SeqCst) {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }
                out.approved = true;
            }
            _ => return Err(std::io::Error::other("unexpected incremental phase").into()),
        }
        if request.adaptive_research && request.phase == Phase::Finalize {
            out.turns_used = Some(2);
            out.tokens_available = Some(7_900_000);
            out.searches_available = Some(
                request
                    .search_budget_remaining
                    .unwrap_or(0)
                    .saturating_sub(8),
            );
        }
        if request.adaptive_research && request.phase == Phase::Clarify {
            out.turns_used = Some(0);
            out.tokens_available = Some(8_000_000);
            out.searches_available = request.search_budget_remaining;
        }
        if request.adaptive_research && request.phase == Phase::Review {
            use agent_core::protocol::{CoverageStatus, RequirementCoverage};
            let unanswered = request.brief.instructions[0] == "coverage-exhausted"
                || request.brief.instructions[0].starts_with("planning-exhausted")
                || (request.brief.instructions[0] == "coverage-followup" && request.cycle == 1);
            out.coverage = vec![RequirementCoverage {
                requirement_id: "r1".into(),
                status: if unanswered {
                    CoverageStatus::Unanswered
                } else {
                    CoverageStatus::Answered
                },
                evidence_claim_ids: if unanswered {
                    vec![]
                } else {
                    vec!["checkpoint:00000000-0000-0000-0000-000000000001#c1".into()]
                },
                explanation: if unanswered {
                    "The comparison has not been researched.".into()
                } else {
                    "The supported fixture answers the question.".into()
                },
            }];
        }
        Ok(out)
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn incremental_slice_checkpoint_and_sealed_review() -> Result<(), Box<dyn std::error::Error>>
{
    tokio::task::LocalSet::new()
        .run_until(async {
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("incremental-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "test".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: true,
                    },
                    WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(30),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "completed");
            let requests = records.lock().unwrap().clone();
            let phase_order: Vec<_> = requests.iter().map(|r| r.phase).collect();
            assert_eq!(phase_order.first(), Some(&Phase::Clarify));
            assert_eq!(phase_order.last(), Some(&Phase::Publish));
            assert_eq!(
                requests
                    .iter()
                    .filter(|r| r.phase == Phase::Research)
                    .count(),
                2
            );
            assert!(
                phase_order.contains(&Phase::Snapshot) && phase_order.contains(&Phase::Finalize)
            );
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn incremental_fallback_seals_only_previously_reviewed_partial_snapshot()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("fallback-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "fallback".into(),
                        profile: Profile {
                            budget_seconds: 60,
                            fanout: 1,
                            review_cycles: 1,
                        },
                        noninteractive: false,
                        incremental: true,
                    },
                    WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "completed");
            assert!(result.partial);
            assert_eq!(result.gaps, vec!["Research remains in progress"]);
            let requests = records.lock().unwrap().clone();
            assert!(requests.iter().any(|r| r.phase == Phase::Finalize
                && r.fallback
                && r.snapshot_id.as_deref() == Some("provisional")));
            assert!(
                requests.iter().any(|r| r.phase == Phase::Publish
                    && r.snapshot_id.as_deref() == Some("provisional"))
            );
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn incremental_owner_cancel_waits_for_remote_terminal()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            use std::sync::atomic::Ordering;
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("cancel-incremental-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let remote_active = activities.2.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "cancel".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: true,
                    },
                    WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(20), async {
                while !remote_active.load(Ordering::SeqCst) {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }
            })
            .await?;
            handle
                .signal(
                    ResearchWorkflow::cancel,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "cancelled");
            assert!(!remote_active.load(Ordering::SeqCst));
            let requests = records.lock().unwrap().clone();
            assert!(requests.iter().any(|r| r.phase == Phase::Cancel));
            assert!(!requests.iter().any(|r| r.phase == Phase::Publish));
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn incremental_paused_run_replays_after_worker_restart()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("restart-incremental-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "restart".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: true,
                    },
                    WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            handle
                .signal(
                    ResearchWorkflow::pause,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let options = || {
                WorkerOptions::new(&queue)
                    .register_workflow::<ResearchWorkflow>()
                    .unwrap()
                    .register_activities(activities.clone())
                    .build()
            };
            let mut worker = Worker::new(&runtime, client.clone(), options())?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            tokio::time::sleep(Duration::from_millis(500)).await;
            let (_, paused, _) = handle
                .query(
                    ResearchWorkflow::status,
                    (),
                    WorkflowQueryOptions::default(),
                )
                .await?;
            assert!(paused);
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.phase == Phase::Clarify)
            );
            shutdown();
            task.await??;
            let mut worker = Worker::new(&runtime, client.clone(), options())?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            handle
                .signal(
                    ResearchWorkflow::resume,
                    (),
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "completed");
            assert_eq!(
                records
                    .lock()
                    .unwrap()
                    .iter()
                    .filter(|r| r.phase == Phase::Clarify)
                    .count(),
                1
            );
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI and 120 seconds for the planning deadline"]
async fn incremental_planning_timeout_confirms_cleanup() -> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            use std::sync::atomic::Ordering;
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("planning-timeout-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let remote_active = activities.2.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "planning-timeout".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: true,
                    },
                    WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(150),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "planning_budget_exhausted");
            assert!(!remote_active.load(Ordering::SeqCst));
            let requests = records.lock().unwrap().clone();
            assert!(requests.iter().any(|r| r.phase == Phase::Cancel));
            assert!(
                !requests
                    .iter()
                    .any(|r| r.phase == Phase::Plan || r.phase == Phase::Publish)
            );
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn incremental_followup_provisional_uses_new_cycle() -> Result<(), Box<dyn std::error::Error>>
{
    tokio::task::LocalSet::new()
        .run_until(async {
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("followup-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "followup-provisional".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: true,
                    },
                    WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(30),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "completed");
            let requests = records.lock().unwrap().clone();
            assert!(
                requests
                    .iter()
                    .any(|r| r.phase == Phase::Snapshot && r.cycle == 2)
            );
            assert!(requests.iter().any(|r| r.phase == Phase::Draft
                && r.cycle == 2
                && r.snapshot_id.as_deref() == Some("provisional")));
            assert!(requests.iter().any(|r| r.phase == Phase::Review
                && r.cycle == 2
                && r.snapshot_id.as_deref() == Some("provisional")));
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

async fn feedback_case(
    brief: &str,
    reviews: u8,
) -> Result<(agent_workflow::ResearchResult, Vec<PhaseRequest>), Box<dyn std::error::Error>> {
    let env = WorkflowEnvironment::start_local(
        LocalWorkflowEnvironmentOptions::builder()
            .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
            .startup_timeout(Duration::from_secs(30))
            .build(),
    )
    .await?;
    let client = env.client().clone();
    let runtime = Runtime::from_current_tokio(Default::default())?;
    let queue = format!("feedback-{}", uuid::Uuid::new_v4());
    let activities = IncrementalActivities::default();
    let records = activities.0.clone();
    let options = WorkerOptions::new(&queue)
        .register_workflow::<ResearchWorkflow>()?
        .register_activities(activities)
        .build();
    let mut worker = Worker::new(&runtime, client.clone(), options)?;
    let shutdown = worker.shutdown_handle();
    let task = tokio::task::spawn_local(async move { worker.run().await });
    let handle = client
        .start_workflow(
            ResearchWorkflow::run,
            NewRun {
                kind: RunKind::Research,
                brief: brief.into(),
                profile: Profile {
                    fanout: 1,
                    budget_seconds: 600,
                    review_cycles: reviews,
                },
                noninteractive: false,
                incremental: true,
            },
            WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4())).build(),
        )
        .await?;
    let output = tokio::time::timeout(
        Duration::from_secs(30),
        handle.get_result(Default::default()),
    )
    .await??;
    let requests = records.lock().unwrap().clone();
    shutdown();
    task.await??;
    env.shutdown().await?;
    Ok((output, requests))
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn adaptive_review_does_not_block_continuation() -> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let (out, requests) = feedback_case("async-review", 2).await?;
            assert_eq!(out.status, "completed");
            assert!(requests.iter().any(|r| r.phase == Phase::Plan));
            assert!(
                requests
                    .iter()
                    .filter(|r| r.adaptive_research)
                    .all(|r| r.normalize_constraint_sources)
            );
            assert!(
                requests
                    .iter()
                    .any(|r| r.phase == Phase::Research && r.slice == 1 && r.adaptive_research)
            );
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn adaptive_accepted_partial_drives_core_coverage_followup()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let (out, requests) = feedback_case("coverage-followup", 2).await?;
            assert_eq!(out.status, "completed");
            assert_eq!(
                out.stop_reason,
                Some(agent_core::protocol::ResearchStopReason::CoverageComplete)
            );
            assert!(requests.iter().any(|r| r.phase == Phase::Plan
                && r.cycle == 2
                && r.review_action == Some(agent_core::protocol::ReviewAction::Investigate)));
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn adaptive_exhausted_coverage_gets_new_partial_seal_and_review()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let (out, requests) = feedback_case("coverage-exhausted", 1).await?;
            assert_eq!(out.status, "completed");
            assert!(out.partial);
            assert_eq!(
                out.stop_reason,
                Some(agent_core::protocol::ResearchStopReason::CoverageBudgetExhausted)
            );
            assert!(out.gaps.iter().any(|g| g == "Requirement r1: unanswered"));
            assert!(
                requests
                    .iter()
                    .any(|r| r.phase == Phase::Finalize && r.coverage_wrapup)
            );
            assert!(requests.iter().any(|r| r.phase == Phase::Review
                && r.wrapping_up
                && r.snapshot_id.as_deref() == Some("coverage-sealed")));
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn adaptive_planning_exhaustion_keeps_latest_valid_partial()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let (out, requests) = feedback_case("planning-exhausted-partial", 2).await?;
            assert_eq!(out.status, "completed");
            assert!(out.partial);
            assert_eq!(
                out.stop_reason,
                Some(agent_core::protocol::ResearchStopReason::PlanningBudgetExhausted)
            );
            assert!(requests.iter().any(|r| r.phase == Phase::Finalize
                && r.fallback
                && r.snapshot_id.as_deref() == Some("sealed")));
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn adaptive_planning_exhaustion_wraps_approved_full_snapshot()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let (out, requests) = feedback_case("planning-exhausted-full", 2).await?;
            assert_eq!(out.status, "completed");
            assert!(out.partial);
            assert_eq!(
                out.stop_reason,
                Some(agent_core::protocol::ResearchStopReason::PlanningBudgetExhausted)
            );
            assert!(
                requests
                    .iter()
                    .any(|r| r.phase == Phase::Finalize && r.coverage_wrapup && r.cycle == 1)
            );
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn adaptive_revision_discards_inflight_provisional_feedback()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            use std::sync::atomic::Ordering;
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("revision-feedback-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let release = activities.1.clone();
            let reviewing = activities.2.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    NewRun {
                        kind: RunKind::Research,
                        brief: "revision-review".into(),
                        profile: Profile::default(),
                        noninteractive: false,
                        incremental: true,
                    },
                    WorkflowStartOptions::new(&queue, format!("test-{}", uuid::Uuid::new_v4()))
                        .build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(15), async {
                while !reviewing.load(Ordering::SeqCst) {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }
            })
            .await?;
            handle
                .signal(
                    ResearchWorkflow::revise_brief,
                    Brief {
                        revision: 2,
                        instructions: vec!["revision-review".into(), "owner correction".into()],
                    },
                    WorkflowSignalOptions::default(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(10), async {
                loop {
                    if let Ok((Some(brief), _, _)) = handle
                        .query(
                            ResearchWorkflow::status,
                            (),
                            WorkflowQueryOptions::default(),
                        )
                        .await
                        && brief.revision == 2
                    {
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }
            })
            .await?;
            release.store(true, Ordering::SeqCst);
            let result = tokio::time::timeout(
                Duration::from_secs(20),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "completed");
            assert_eq!(result.brief.revision, 2);
            assert!(
                records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.brief.revision == 2 && r.phase == Phase::Plan)
            );
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.brief.revision == 2 && r.phase == Phase::Clarify)
            );
            assert!(
                records
                    .lock()
                    .unwrap()
                    .iter()
                    .filter(|r| r.brief.revision == 2)
                    .all(|r| r
                        .feedback
                        .iter()
                        .all(|f| !f.contains("stale feedback marker")))
            );
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI"]
async fn adaptive_single_clarification_then_plan_and_noninteractive_stop()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            let options = LocalWorkflowEnvironmentOptions::builder()
                .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                .startup_timeout(Duration::from_secs(30))
                .build();
            let env = WorkflowEnvironment::start_local(options).await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("single-clarification-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            let start = |noninteractive| NewRun {
                kind: RunKind::Research,
                brief: "single-question".into(),
                profile: Profile::default(),
                noninteractive,
                incremental: true,
            };
            let run_id = format!("single-{}", uuid::Uuid::new_v4());
            let handle = client
                .start_workflow(
                    ResearchWorkflow::run,
                    start(false),
                    WorkflowStartOptions::new(&queue, &run_id).build(),
                )
                .await?;
            tokio::time::timeout(Duration::from_secs(15), async {
                while !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.run_id == run_id && r.phase == Phase::Clarify)
                {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }
            })
            .await?;
            tokio::time::sleep(Duration::from_millis(200)).await;
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.run_id == run_id && r.phase == Phase::Plan)
            );
            handle
                .signal(
                    ResearchWorkflow::revise_brief,
                    Brief {
                        revision: 2,
                        instructions: vec!["single-question".into(), "owner answer".into()],
                    },
                    WorkflowSignalOptions::default(),
                )
                .await?;
            let output = tokio::time::timeout(
                Duration::from_secs(20),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(output.status, "completed");
            let requests: Vec<_> = records
                .lock()
                .unwrap()
                .iter()
                .filter(|r| r.run_id == run_id)
                .cloned()
                .collect();
            assert_eq!(
                requests
                    .iter()
                    .filter(|r| r.phase == Phase::Clarify)
                    .count(),
                1
            );
            let plan = requests.iter().find(|r| r.phase == Phase::Plan).unwrap();
            assert!(plan.single_clarification);
            assert_eq!(
                plan.brief.instructions,
                vec!["single-question", "owner answer"]
            );
            let scheduled_id = format!("single-scheduled-{}", uuid::Uuid::new_v4());
            let scheduled = client
                .start_workflow(
                    ResearchWorkflow::run,
                    start(true),
                    WorkflowStartOptions::new(&queue, &scheduled_id).build(),
                )
                .await?;
            let output = tokio::time::timeout(
                Duration::from_secs(20),
                scheduled.get_result(Default::default()),
            )
            .await??;
            assert_eq!(output.status, "clarification_required");
            assert!(
                !records
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|r| r.run_id == scheduled_id && r.phase == Phase::Plan)
            );
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI"]
async fn retained_passage_extraction_preserves_gaps_and_does_not_repeat_research()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            for (case, expected) in [
                ("extraction-blocked", "completed"),
                ("extraction-time-limit", "completed"),
                ("extraction-empty", "insufficient_evidence"),
                ("extraction-nonblocking", "completed"),
                ("extraction-existing-checkpoint", "completed"),
                ("extraction-recovery-failed", "completed"),
            ] {
                let (result, requests) = feedback_case(case, 1).await?;
                assert_eq!(result.status, expected, "{case}");
                let research: Vec<_> = requests
                    .iter()
                    .filter(|r| r.phase == Phase::Research)
                    .collect();
                let extraction: Vec<_> = requests
                    .iter()
                    .filter(|r| r.phase == Phase::Extract)
                    .collect();
                assert_eq!(research.len(), 2, "no search repetition: {case}");
                assert_eq!(
                    extraction.len(),
                    2,
                    "one extraction per terminal packet: {case}"
                );
                for extract in extraction {
                    let source = research.iter().find(|r| r.work == extract.work).unwrap();
                    assert!(extract.extraction_recovery);
                    assert_eq!(
                        (
                            &extract.run_id,
                            &extract.brief,
                            extract.cycle,
                            extract.slice,
                            &extract.task
                        ),
                        (
                            &source.run_id,
                            &source.brief,
                            source.cycle,
                            source.slice,
                            &source.task
                        )
                    );
                }
                assert!(
                    requests
                        .iter()
                        .filter(|r| r.phase == Phase::Finalize)
                        .any(|r| r.gaps.iter().any(|g| g.contains("first"))),
                    "failure gap retained: {case}"
                );
                if case == "extraction-recovery-failed" {
                    assert!(
                        requests
                            .iter()
                            .filter(|r| r.phase == Phase::Finalize)
                            .any(|r| r.gaps.iter().any(|g| g.contains("recovery failed")))
                    );
                }
                if case != "extraction-empty" {
                    let expected = if case == "extraction-recovery-failed" {
                        "checkpoint:existing"
                    } else {
                        "checkpoint:extracted"
                    };
                    assert!(
                        requests.iter().any(|r| r.phase == Phase::Draft
                            && r.findings.contains(&expected.to_string())),
                        "extracted checkpoint reaches snapshot: {case}"
                    );
                } else {
                    assert!(!requests.iter().any(|r| r.phase == Phase::Draft));
                }
            }
            Ok(())
        })
        .await
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI"]
async fn retained_extraction_is_fenced_by_revision_and_owner_cancel()
-> Result<(), Box<dyn std::error::Error>> {
    tokio::task::LocalSet::new()
        .run_until(async {
            use std::sync::atomic::Ordering;
            let env = WorkflowEnvironment::start_local(
                LocalWorkflowEnvironmentOptions::builder()
                    .server_executable(EphemeralExe::ExistingPath(std::env::var("TEMPORAL_CLI")?))
                    .startup_timeout(Duration::from_secs(30))
                    .build(),
            )
            .await?;
            let client = env.client().clone();
            let runtime = Runtime::from_current_tokio(Default::default())?;
            let queue = format!("extract-fence-{}", uuid::Uuid::new_v4());
            let activities = IncrementalActivities::default();
            let records = activities.0.clone();
            let release = activities.1.clone();
            let held = activities.2.clone();
            let options = WorkerOptions::new(&queue)
                .register_workflow::<ResearchWorkflow>()?
                .register_activities(activities)
                .build();
            let mut worker = Worker::new(&runtime, client.clone(), options)?;
            let shutdown = worker.shutdown_handle();
            let task = tokio::task::spawn_local(async move { worker.run().await });
            for cancel in [false, true] {
                release.store(false, Ordering::SeqCst);
                let name = if cancel {
                    "extraction-fence-cancel"
                } else {
                    "extraction-fence-revision"
                };
                let run_id = format!("extract-fence-{}", uuid::Uuid::new_v4());
                let handle = client
                    .start_workflow(
                        ResearchWorkflow::run,
                        NewRun {
                            kind: RunKind::Research,
                            brief: name.into(),
                            profile: Profile::default(),
                            noninteractive: false,
                            incremental: true,
                        },
                        WorkflowStartOptions::new(&queue, &run_id).build(),
                    )
                    .await?;
                tokio::time::timeout(Duration::from_secs(15), async {
                    while !held.load(Ordering::SeqCst) {
                        tokio::time::sleep(Duration::from_millis(20)).await;
                    }
                })
                .await?;
                let after_fence;
                if cancel {
                    handle
                        .signal(
                            ResearchWorkflow::cancel,
                            (),
                            WorkflowSignalOptions::default(),
                        )
                        .await?;
                    tokio::time::timeout(Duration::from_secs(5), async {
                        loop {
                            if let Ok((_, _, true)) = handle
                                .query(
                                    ResearchWorkflow::status,
                                    (),
                                    WorkflowQueryOptions::default(),
                                )
                                .await
                            {
                                break;
                            }
                            tokio::time::sleep(Duration::from_millis(20)).await;
                        }
                    })
                    .await?;
                    after_fence = records.lock().unwrap().len();
                } else {
                    handle
                        .signal(
                            ResearchWorkflow::revise_brief,
                            Brief {
                                revision: 2,
                                instructions: vec![name.into(), "owner correction".into()],
                            },
                            WorkflowSignalOptions::default(),
                        )
                        .await?;
                    tokio::time::timeout(Duration::from_secs(5), async {
                        loop {
                            if let Ok((Some(brief), _, _)) = handle
                                .query(
                                    ResearchWorkflow::status,
                                    (),
                                    WorkflowQueryOptions::default(),
                                )
                                .await
                                && brief.revision == 2
                            {
                                break;
                            }
                            tokio::time::sleep(Duration::from_millis(20)).await;
                        }
                    })
                    .await?;
                    after_fence = records.lock().unwrap().len();
                    release.store(true, Ordering::SeqCst);
                }
                let result = tokio::time::timeout(
                    Duration::from_secs(30),
                    handle.get_result(Default::default()),
                )
                .await??;
                let after_signal: Vec<_> = records
                    .lock()
                    .unwrap()
                    .iter()
                    .skip(after_fence)
                    .filter(|r| r.run_id == run_id)
                    .cloned()
                    .collect();
                assert!(
                    !after_signal.iter().any(|r| r.brief.revision == 1
                        && matches!(r.phase, Phase::Draft | Phase::Finalize | Phase::Publish)),
                    "no stale synthesis after the owner fence is observed"
                );
                let reqs: Vec<_> = records
                    .lock()
                    .unwrap()
                    .iter()
                    .filter(|r| r.run_id == run_id)
                    .cloned()
                    .collect();
                if cancel {
                    assert_eq!(result.status, "cancelled");
                    // A provisional draft may precede the owner's signal while
                    // extraction is pending; it must never be finalized/published.
                    assert!(
                        !reqs
                            .iter()
                            .any(|r| matches!(r.phase, Phase::Finalize | Phase::Publish))
                    );
                } else {
                    assert_eq!(result.status, "completed");
                    assert_eq!(result.brief.revision, 2);
                    assert!(!reqs.iter().any(|r| r.brief.revision == 1
                        && matches!(r.phase, Phase::Finalize | Phase::Publish)));
                    assert!(
                        reqs.iter()
                            .any(|r| r.brief.revision == 2 && r.phase == Phase::Extract)
                    );
                    assert!(
                        reqs.iter()
                            .filter(|r| r.brief.revision == 2 && r.phase == Phase::Draft)
                            .all(|r| !r.findings.contains(&"checkpoint:stale-extracted".into()))
                    );
                }
            }
            shutdown();
            task.await??;
            env.shutdown().await?;
            Ok(())
        })
        .await
}
