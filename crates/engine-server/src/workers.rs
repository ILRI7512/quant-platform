//! Engine-server ownership of the supervised worker processes.
//!
//! The supervisor crate knows how to start and stop one worker. This module is
//! the single owner that joins those handles to the server lifecycle:
//!
//! * it starts every enabled worker, in configuration order, before the
//!   listeners begin accepting;
//! * it registers each worker's state watch with one health probe, so a stale,
//!   exited or stop-failed child is visible in the ordinary health snapshot;
//! * it owns the only `WorkerHandle` values, so request tasks can neither stop
//!   nor outlive a worker accidentally;
//! * it performs a bounded, concurrent shutdown and reports exactly which
//!   children were reaped and which were not.
//!
//! Any enabled worker that cannot reach a protocol-1 hello fails engine startup.
//! A failed worker state is terminal (this phase has no restart loop), and the
//! health aggregator is worst-case biased: starting the server while one worker
//! is dead would therefore produce a server that is permanently unhealthy. The
//! explicit failure is the honest outcome. Workers that already started are
//! stopped and reaped before the error is returned.

use std::fmt;
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};

use quant_engine::config::WorkerConfig;
use quant_engine::health::{ComponentReport, HealthSnapshot};
use quant_engine_api::usecases::{CoreOnlyProbe, HealthProbe};
use quant_worker_supervisor::{
    SpawnError, StopFailure, StopFailureReason, StopReport, WorkerHandle, WorkerState,
};
use tokio::sync::watch;

/// Extra observation time granted beyond the configured graceful and forced
/// windows before the engine stops waiting for a child.
const SHUTDOWN_OBSERVE_MARGIN: Duration = Duration::from_secs(5);

/// Hard upper bound on how long engine shutdown may wait for one worker.
///
/// The configured windows are bounded by the supervisor too, but a deployment
/// that asks for an hour of grace must not turn process exit into an hour-long
/// hang. When this bound expires the report says "timed out", never "stopped".
const MAX_SHUTDOWN_OBSERVE: Duration = Duration::from_secs(60);

/// The shutdown deadline derived from one worker's configuration.
fn configured_shutdown_deadline(worker: &WorkerConfig) -> Duration {
    let millis = worker
        .grace_shutdown_ms
        .saturating_add(worker.grace_terminate_ms)
        .saturating_add(SHUTDOWN_OBSERVE_MARGIN.as_millis() as u64);
    Duration::from_millis(millis).min(MAX_SHUTDOWN_OBSERVE)
}

/// One started worker plus the deadline its owner observes.
struct ManagedWorker {
    /// The only lifecycle handle in the engine.
    handle: WorkerHandle,
    /// How long shutdown may wait for this child.
    deadline: Duration,
}

/// One worker's outcome from an engine shutdown.
#[derive(Debug, Clone)]
pub struct WorkerShutdownEntry {
    /// Stable worker name, matching its health component.
    pub component: String,
    /// Process id the supervisor started.
    pub pid: u32,
    /// The supervisor's real stop report, or `None` when the observation
    /// deadline expired before it could prove an outcome.
    pub report: Option<StopReport>,
    /// True when this engine stopped waiting; never implies the child stopped.
    pub timed_out: bool,
}

/// Aggregate result of stopping every worker owned by the engine.
#[derive(Debug, Clone)]
pub struct WorkerShutdownReport {
    /// One entry per enabled worker, in configuration order.
    pub entries: Vec<WorkerShutdownEntry>,
    /// Longest configured observation deadline used by this shutdown.
    pub timeout: Duration,
}

impl WorkerShutdownReport {
    /// True when there is no child left unstopped.
    ///
    /// An empty set has nothing unstopped, so it is vacuously clean. Requiring
    /// a non-empty set would make "shutdown succeeded" depend on whether any
    /// worker happened to be configured, and an engine with zero workers could
    /// never report a clean shutdown.
    #[must_use]
    pub fn all_stopped(&self) -> bool {
        self.entries
            .iter()
            .all(|entry| entry.report.as_ref().is_some_and(StopReport::stopped))
    }

    /// True when any existing child was not observed reaped.
    ///
    /// The empty set has no failures. For reports produced by shutdown this is
    /// the complement of all_stopped, so a zero-worker shutdown is clean.
    #[must_use]
    pub fn any_failed(&self) -> bool {
        self.entries.iter().any(|entry| {
            entry.timed_out
                || entry
                    .report
                    .as_ref()
                    .is_some_and(|report| !report.stopped())
        })
    }
}

/// An enabled worker failed to reach its ready state.
#[derive(Debug)]
pub struct WorkerStartError {
    /// Worker that failed.
    pub component: String,
    /// Why it failed.
    pub source: SpawnError,
    /// Cleanup result for workers that had already started.
    pub cleanup: WorkerShutdownReport,
}

impl fmt::Display for WorkerStartError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "worker {:?} failed to start: {}; {} previously started worker(s) cleaned up",
            self.component,
            self.source,
            self.cleanup.entries.len()
        )
    }
}

impl std::error::Error for WorkerStartError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(&self.source)
    }
}

/// Health probe that merges the core-engine report with every worker's state.
///
/// The worker side is a set of `watch` receivers rather than a second state
/// machine: the supervisor publishes transitions, and health reads the latest
/// value and projects it with the same pure function the supervisor uses.
pub struct EngineHealthProbe {
    registry: Arc<WorkerHealthRegistry>,
    core: CoreOnlyProbe,
}

impl EngineHealthProbe {
    /// Builds a probe over the registry the engine-server owns.
    #[must_use]
    pub fn new(registry: Arc<WorkerHealthRegistry>) -> Self {
        Self {
            registry,
            core: CoreOnlyProbe,
        }
    }
}

impl HealthProbe for EngineHealthProbe {
    fn snapshot(&self) -> HealthSnapshot {
        let mut snapshot = self.core.snapshot();
        for report in self.registry.reports() {
            snapshot.record(report);
        }
        snapshot
    }
}

/// One worker's state subscription.
#[derive(Debug)]
struct WorkerHealthEntry {
    /// Stable health component name.
    component: String,
    /// Latest state published by the supervisor thread.
    state: watch::Receiver<WorkerState>,
}

/// Shared registry of worker state subscriptions.
///
/// Reads are synchronous because `HealthProbe::snapshot` is synchronous and
/// must never block a gRPC handler on an async lock. Writers run only during
/// startup, so contention is nil.
#[derive(Debug, Default)]
pub struct WorkerHealthRegistry {
    entries: RwLock<Vec<WorkerHealthEntry>>,
}

impl WorkerHealthRegistry {
    /// Creates an empty registry.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Registers one started worker.
    fn register(&self, handle: &WorkerHandle) {
        self.insert(handle.component().to_owned(), handle.subscribe());
    }

    /// Inserts a receiver; separated so a unit test can install a crafted state.
    fn insert(&self, component: String, state: watch::Receiver<WorkerState>) {
        let mut entries = match self.entries.write() {
            Ok(entries) => entries,
            Err(_) => return,
        };
        entries.push(WorkerHealthEntry { component, state });
    }

    /// Projects every registered state at one instant.
    fn reports(&self) -> Vec<ComponentReport> {
        let now = Instant::now();
        let entries = match self.entries.read() {
            Ok(entries) => entries,
            Err(_) => {
                let mut snapshot = HealthSnapshot::new();
                snapshot.set(
                    "worker-registry",
                    quant_engine::health::Health::Down,
                    "worker registry lock poisoned",
                );
                return snapshot.components().into_iter().cloned().collect();
            }
        };

        entries
            .iter()
            .filter_map(|entry| {
                let state = entry.state.borrow().clone();
                // A closed state channel means the supervisor thread ended
                // without publishing a terminal transition (panic or process
                // teardown). Keeping the last `Ready` value would be a lie;
                // report it as an unproven stop instead.
                let state = if matches!(
                    state,
                    WorkerState::Starting { .. }
                        | WorkerState::Ready { .. }
                        | WorkerState::Stale { .. }
                        | WorkerState::Stopping { .. }
                ) && entry.state.has_changed().is_err()
                {
                    WorkerState::StopFailed {
                        failure: StopFailure::new(
                            StopFailureReason::SupervisorGone,
                            "supervisor thread ended while the worker was active",
                        ),
                    }
                } else {
                    state
                };
                state.report(&entry.component, now)
            })
            .collect()
    }

    /// Number of registered workers; used by tests and diagnostics.
    #[must_use]
    pub fn len(&self) -> usize {
        self.entries
            .read()
            .map(|entries| entries.len())
            .unwrap_or(0)
    }

    /// True when no worker has been registered.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

/// The engine-server's single owner of every worker process.
///
/// Dropping the manager drops the `WorkerHandle` values, which only *requests*
/// a stop; it does not claim that the children were reaped. Callers that care
/// about the outcome must await `shutdown`.
pub struct WorkerManager {
    /// Started workers in configuration order.
    entries: Vec<ManagedWorker>,
}

impl WorkerManager {
    /// Starts every enabled worker, or fails and cleans up those already up.
    ///
    /// Sequential startup is deliberate: it makes the failure report
    /// deterministic, and the normal deployment has one worker.
    pub async fn start_all(
        workers: &[WorkerConfig],
        registry: Arc<WorkerHealthRegistry>,
    ) -> Result<Self, WorkerStartError> {
        let mut manager = Self {
            entries: Vec::new(),
        };

        for worker in workers.iter().filter(|worker| worker.enabled) {
            let mut handle = match WorkerHandle::start(worker).await {
                Ok(handle) => handle,
                Err(source) => {
                    let cleanup = manager.shutdown().await;
                    return Err(WorkerStartError {
                        component: worker.name.clone(),
                        source,
                        cleanup,
                    });
                }
            };

            // Drain the bounded queue. The supervisor readers keep draining the
            // pipes either way (and count undeliverable events), so a full queue
            // never stalls a child; without a consumer, however, every event
            // after the first 256 would be counted dropped for the whole run.
            if let Some(mut logs) = handle.take_logs() {
                let _drain = tokio::spawn(async move { while logs.recv().await.is_some() {} });
            }

            registry.register(&handle);
            manager.entries.push(ManagedWorker {
                handle,
                deadline: configured_shutdown_deadline(worker),
            });
        }

        Ok(manager)
    }

    /// Number of workers this manager started.
    #[must_use]
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// True when no worker was started.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Child process ids, for readiness and shutdown diagnostics.
    #[must_use]
    pub fn pids(&self) -> Vec<u32> {
        self.entries
            .iter()
            .map(|entry| entry.handle.pid())
            .collect()
    }

    /// Stops every worker concurrently with its configured deadline.
    pub async fn shutdown(&mut self) -> WorkerShutdownReport {
        self.shutdown_with_override(None).await
    }

    /// Stops every worker concurrently with one explicit deadline.
    ///
    /// Used by tests that must observe the "deadline expired" path without
    /// waiting for a real forced termination.
    pub async fn shutdown_with_deadline(&mut self, deadline: Duration) -> WorkerShutdownReport {
        self.shutdown_with_override(Some(deadline)).await
    }

    /// Shared implementation; `None` selects each worker's own deadline.
    async fn shutdown_with_override(
        &mut self,
        override_deadline: Option<Duration>,
    ) -> WorkerShutdownReport {
        let timeout = override_deadline.unwrap_or_else(|| {
            self.entries
                .iter()
                .map(|entry| entry.deadline)
                .max()
                .unwrap_or_default()
        });

        let stops = self.entries.iter_mut().map(|entry| {
            let component = entry.handle.component().to_owned();
            let pid = entry.handle.pid();
            let deadline = override_deadline.unwrap_or(entry.deadline);
            async move {
                match tokio::time::timeout(deadline, entry.handle.shutdown()).await {
                    Ok(report) => WorkerShutdownEntry {
                        component,
                        pid,
                        report: Some(report),
                        timed_out: false,
                    },
                    Err(_) => WorkerShutdownEntry {
                        component,
                        pid,
                        report: None,
                        timed_out: true,
                    },
                }
            }
        });
        let entries = futures_util::future::join_all(stops).await;

        WorkerShutdownReport { entries, timeout }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_closed_state_channel_is_not_reported_ready() {
        let registry = WorkerHealthRegistry::new();
        let (state, receiver) = watch::channel(WorkerState::Ready {
            pid: 4242,
            last_beat: Instant::now(),
            beats: 1,
        });
        registry.insert("python-runtime".to_owned(), receiver);
        drop(state);

        let reports = registry.reports();
        assert_eq!(reports.len(), 1);
        assert_eq!(reports[0].health, quant_engine::health::Health::Down);
        assert!(
            reports[0].detail.contains("lifecycle task ended"),
            "unexpected detail: {}",
            reports[0].detail
        );
    }

    #[test]
    fn stop_failed_keeps_its_diagnostic() {
        let registry = WorkerHealthRegistry::new();
        let failure = StopFailure::new(StopFailureReason::WaitFailed, "wait failed");
        let (_state, receiver) = watch::channel(WorkerState::StopFailed { failure });
        registry.insert("python-runtime".to_owned(), receiver);

        let reports = registry.reports();
        assert_eq!(reports.len(), 1);
        assert_eq!(reports[0].health, quant_engine::health::Health::Down);
        assert!(
            reports[0].detail.contains("stop failed"),
            "unexpected detail: {}",
            reports[0].detail
        );
    }

    #[test]
    fn the_probe_merges_core_and_workers() {
        let registry = Arc::new(WorkerHealthRegistry::new());
        let (state, receiver) = watch::channel(WorkerState::Ready {
            pid: 7,
            last_beat: Instant::now(),
            beats: 1,
        });
        registry.insert("python-runtime".to_owned(), receiver);

        let probe = EngineHealthProbe::new(registry);
        let snapshot = probe.snapshot();
        assert_eq!(snapshot.overall(), quant_engine::health::Health::Serving);
        assert!(
            snapshot
                .components()
                .iter()
                .any(|report| report.component == "core-engine")
        );
        assert!(
            snapshot
                .components()
                .iter()
                .any(|report| report.component == "python-runtime")
        );
        drop(state);
    }

    fn stop_report(state: WorkerState) -> StopReport {
        StopReport {
            state,
            forced: false,
            failure: None,
        }
    }

    fn shutdown_entry(
        component: &str,
        report: Option<StopReport>,
        timed_out: bool,
    ) -> WorkerShutdownEntry {
        WorkerShutdownEntry {
            component: component.to_owned(),
            pid: 1000,
            report,
            timed_out,
        }
    }

    fn report(entries: Vec<WorkerShutdownEntry>) -> WorkerShutdownReport {
        WorkerShutdownReport {
            entries,
            timeout: Duration::from_millis(10),
        }
    }

    #[test]
    fn an_empty_shutdown_report_is_clean() {
        let report = report(Vec::new());
        assert!(report.entries.is_empty());
        assert!(report.all_stopped(), "zero workers are all stopped");
        assert!(!report.any_failed(), "zero workers have no failures");
    }

    #[test]
    fn a_stopped_worker_keeps_the_existing_clean_semantics() {
        let report = report(vec![shutdown_entry(
            "python-runtime",
            Some(stop_report(WorkerState::Stopped)),
            false,
        )]);
        assert!(report.all_stopped());
        assert!(!report.any_failed());
    }

    #[test]
    fn a_timed_out_worker_is_still_a_failure() {
        let report = report(vec![shutdown_entry("python-runtime", None, true)]);
        assert!(!report.all_stopped());
        assert!(report.any_failed());
    }

    #[test]
    fn a_natural_exit_is_not_a_stopped_worker() {
        let exited = WorkerState::Exited {
            code: Some(0),
            restart_at: None,
            attempt: 1,
        };
        let report = report(vec![shutdown_entry(
            "python-runtime",
            Some(stop_report(exited)),
            false,
        )]);
        assert!(!report.all_stopped());
        assert!(report.any_failed());
    }

    #[test]
    fn one_failed_worker_among_several_determines_the_whole_report() {
        let report = report(vec![
            shutdown_entry("alpha", Some(stop_report(WorkerState::Stopped)), false),
            shutdown_entry("beta", None, true),
        ]);
        assert!(!report.all_stopped());
        assert!(report.any_failed());
    }

    #[test]
    fn shutdown_deadline_is_bounded() {
        let mut worker = WorkerConfig {
            name: "test".to_owned(),
            enabled: true,
            command: "unused".to_owned(),
            args: Vec::new(),
            cwd: None,
            env: std::collections::BTreeMap::new(),
            start_timeout_ms: 1_000,
            heartbeat_interval_ms: 100,
            heartbeat_timeout_ms: 300,
            grace_shutdown_ms: 60_000,
            grace_terminate_ms: 60_000,
            restart: Default::default(),
        };
        assert_eq!(configured_shutdown_deadline(&worker), MAX_SHUTDOWN_OBSERVE);
        worker.grace_shutdown_ms = 100;
        worker.grace_terminate_ms = 100;
        assert_eq!(configured_shutdown_deadline(&worker).as_millis(), 5_200);
    }
}
