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
            Phase::Plan => response.tasks = vec!["look up".into()],
            Phase::Research => {
                if request.brief.revision == 1 {
                    tokio::time::sleep(Duration::from_secs(2)).await;
                }
                response.finding = Some(format!("revision-{}", request.brief.revision));
            }
            Phase::Draft => response.draft_id = Some(format!("draft-{}", request.brief.revision)),
            Phase::Review => {
                response.approved = true;
                response.approved_digest = Some("a".repeat(64));
            }
            Phase::Publish => {
                response.artifact_id = Some("report".into());
                response.approved_digest = Some("a".repeat(64));
            }
            Phase::Cancel => response.approved = true,
        }
        Ok(response)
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
        match request.phase {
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
            Phase::Cancel => Ok(PhaseResponse {
                approved: true,
                ..Default::default()
            }),
            _ => Err(std::io::Error::other("unexpected phase").into()),
        }
    }
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "requires a local Temporal CLI; run with TEMPORAL_CLI set"]
async fn invalid_output_stops_batch_and_confirms_cleanup() -> Result<(), Box<dyn std::error::Error>>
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
                        kind: RunKind::Research,
                        brief: "test".into(),
                        profile: Profile::default(),
                    },
                    WorkflowStartOptions::new(&queue, uuid::Uuid::new_v4().to_string()).build(),
                )
                .await?;
            let result = tokio::time::timeout(
                Duration::from_secs(6),
                handle.get_result(Default::default()),
            )
            .await??;
            assert_eq!(result.status, "invalid_agent_output");
            let history = requests.lock().unwrap().clone();
            assert_eq!(
                history
                    .iter()
                    .filter(|s| s.as_str() == "Research:bad")
                    .count(),
                1
            );
            assert_eq!(
                history.iter().filter(|s| s.as_str() == "Cancel:").count(),
                1
            );
            shutdown();
            tokio::time::timeout(Duration::from_secs(10), task).await???;
            env.shutdown().await?;
            Ok(())
        })
        .await
}
