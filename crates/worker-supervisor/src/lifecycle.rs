//! Lifecycle of one real worker process after a successful hello handshake.
//!
//! M3.4-A owns the path from configuration to a live child that has spoken
//! protocol 1 hello. This module starts there and owns the rest of that single
//! child's life: heartbeat arrival, staleness, natural exit, graceful stop,
//! forced termination and reaping.
//!
//! # One authority, two helpers
//!
//! Exactly one lifecycle task mutates the child state and is the only owner of
//! the Child handle. Its stdout reader and its command receiver are helper
//! channels, not a second supervisor. Keeping the child in one task is what
//! makes duplicate wait/reap and duplicate kill impossible by construction.
//!
//! # Cancellation
//!
//! The lifecycle task is deliberately not exposed as an abortable handle. If a
//! caller cancels the future returned by WorkerHandle::shutdown, only the
//! observer is cancelled; the lifecycle task still performs the bounded stop and
//! reap. Dropping a WorkerHandle requests the same stop and detaches a bounded
//! drain task. A caller that needs to know the outcome must call
//! WorkerHandle::shutdown and await it.
//!
//! # Scope
//!
//! This is still one worker. Restart budgets, crash loops, multi-worker
//! scheduling and engine-server wiring are later M3 steps. M3.4-C adds the
//! bounded stdout/stderr draining layer: lifecycle control messages stay on
//! their own bounded channel, ordinary logs go to a separate bounded queue, and
//! both pipe readers are owned and settled by this coordinator.

use std::io;
use std::process::ExitStatus;
use std::sync::Arc;
use std::time::{Duration, Instant};

use tokio::io::{AsyncBufRead, AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin};
use tokio::sync::{mpsc, watch};
use tokio::task::JoinHandle;
use tokio::time::{sleep, timeout};

use quant_engine::config::workers::WorkerConfig;
use quant_engine::health::ComponentReport;

use crate::error::SpawnError;
use crate::error::{FailureReason, StopFailure, StopFailureReason};
use crate::logging::{LogEvent, LogSink, LogStatus, LogStream, WorkerLogStats, bounded_line_text};
use crate::spawn::{SpawnSpec, StartedWorker, spawn};
use crate::state::WorkerState;

/// Maximum bytes accepted for one protocol or stderr line.
///
/// This mirrors ADR-0015 section 4. A line over the bound is drained up to its
/// newline and reported as truncated; it is never buffered without bound.
pub const MAX_LINE_BYTES: usize = 8 * 1024;

/// How long the coordinator waits for both pipe readers to reach their own end.
///
/// After the child has exited, both pipes should close promptly. A reader that
/// is still running after this grace is aborted and marked Cancelled rather than
/// being allowed to keep the supervisor alive forever.
const READER_SETTLE_GRACE: Duration = Duration::from_secs(2);

/// How often the lifecycle task checks for a natural child exit.
///
/// try_wait is synchronous and reaps the child, so polling it avoids a second
/// wait future that would have to be cancelled whenever a stop request arrives.
/// The interval is the cost of a single waitpid(WNOHANG)-style check and keeps
/// exit detection well below the configured heartbeat window.
const EXIT_POLL_INTERVAL: Duration = Duration::from_millis(10);

/// How long an EOF on stdout is allowed to coincide with a natural exit.
///
/// A normal bye is followed by process exit almost immediately, and stdout EOF
/// is therefore not by itself a protocol failure. If the child is still alive
/// after this grace, the supervisor can no longer observe it and stops it with
/// an explicit protocol failure.
const EOF_EXIT_GRACE: Duration = Duration::from_millis(100);

/// Upper bound for one configured lifecycle window.
///
/// Configuration is expected to be validated, but this is a public API and an
/// absurd duration must not become an instant-arithmetic panic. One day is far
/// beyond any real shutdown.
const MAX_WINDOW_MS: u64 = 24 * 60 * 60 * 1_000;

/// The fixed, non-configurable grace after dropping a handle.
const DROP_REAP_GRACE: Duration = Duration::from_secs(1);

/// How the lifecycle task observed the end of the process.
enum EndReason {
    /// The child had already exited; the status is reaped.
    Exited(ExitStatus),
    /// An operator asked the child to stop.
    StopRequested,
    /// The stdout protocol failed while the child was alive.
    Protocol(String),
    /// Reading or waiting on the child failed.
    Io(String),
}

/// One event from the bounded stdout reader.
enum LifecycleEvent {
    /// A valid heartbeat; liveness is judged by its arrival.
    Heartbeat,
    /// The worker said bye; the exit is still awaited.
    Bye,
    /// A line whose type this supervisor does not know. Ignored by design.
    UnknownType,
    /// A line over MAX_LINE_BYTES; discarded and counted.
    Oversize,
    /// A line that is not a valid protocol object, or a malformed heartbeat.
    Protocol(String),
    /// The pipe closed. Whether this is normal is decided by the coordinator.
    Eof,
    /// Reading stdout failed for an operating-system reason.
    ReadFailed(io::Error),
}

/// Bounded line shape from a child pipe.
enum ReadLine {
    /// One complete line, newline excluded.
    Line(Vec<u8>),
    /// A line over the bound; it was drained to its newline. The byte count
    /// includes everything consumed for the line.
    Oversize { bytes: u64 },
    /// The stream ended.
    Eof,
}

/// One parsed stdout line.
enum ParsedLine {
    /// A lifecycle control message for the coordinator.
    Control(LifecycleEvent),
    /// A protocol log line, already reduced to bounded text.
    Log(String),
}

/// The observable result of a stop, including a failure to reap.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StopReport {
    /// Final lifecycle state.
    pub state: WorkerState,
    /// Whether forced termination was required after the graceful window.
    pub forced: bool,
    /// Details of a graceful-write, terminate or wait failure, if any.
    pub failure: Option<StopFailure>,
}

impl StopReport {
    /// True only when the child was actually stopped and reaped.
    ///
    /// A natural exit reports false here even though the process is gone: the
    /// operator did not stop it, and claiming a clean shutdown would hide the
    /// distinction between "we asked it to stop" and "it died on its own".
    #[must_use]
    pub fn stopped(&self) -> bool {
        matches!(self.state, WorkerState::Stopped)
    }
}

/// One supervised worker after a successful hello handshake.
///
/// The handle is both the only API for stopping the worker and the observer of
/// its state. It does not implement retries or restarts.
pub struct WorkerHandle {
    /// Stable component name used in health reports.
    component: String,
    /// Operating-system process id.
    pid: u32,
    /// Latest state, published by the lifecycle task.
    state: watch::Receiver<WorkerState>,
    /// Commands to the single lifecycle coordinator.
    commands: mpsc::Sender<LifecycleCommand>,
    /// Join handle for the coordinator, taken by shutdown.
    lifecycle: Option<JoinHandle<LifecycleOutcome>>,
    /// Cached terminal outcome, making repeated shutdown idempotent.
    report: Option<StopReport>,
    /// Upper bound for the drop-time drain task.
    cleanup_budget: Duration,
    /// Bounded log queue. Taken at most once by the caller; if it is never
    /// taken, the queue fills and later events are counted as dropped.
    logs: Option<mpsc::Receiver<LogEvent>>,
    /// Shared counters and reader states, readable after logs are taken.
    log_status: Arc<LogStatus>,
}

/// The only command a handle can send to its coordinator.
enum LifecycleCommand {
    /// Request the bounded graceful/forced stop sequence.
    Stop,
}

/// What the lifecycle task returns to its owner.
struct LifecycleOutcome {
    /// Final state.
    state: WorkerState,
    /// Whether forced termination was required.
    forced: bool,
    /// A stop-path failure, if any.
    failure: Option<StopFailure>,
}

impl LifecycleOutcome {
    fn report(self) -> StopReport {
        StopReport {
            state: self.state,
            forced: self.forced,
            failure: self.failure,
        }
    }
}

impl WorkerHandle {
    /// Starts one configured worker and supervises it.
    ///
    /// The returned handle is created only after spawn has received a valid
    /// protocol-1 hello. Every failure before that point is returned as a
    /// SpawnError and leaves no child behind. On success the lifecycle starts in
    /// WorkerState::Ready, with the hello arrival as the initial heartbeat
    /// timestamp.
    pub async fn start(worker: &WorkerConfig) -> Result<Self, SpawnError> {
        let spec = SpawnSpec::from_config(worker)?;
        let options = LifecycleOptions::from_config(worker);
        let started = spawn(&spec).await?;
        Ok(Self::from_started(started, options))
    }

    /// Builds the handle around a child that has already completed hello.
    fn from_started(started: StartedWorker, options: LifecycleOptions) -> Self {
        let pid = started.pid();
        let now = Instant::now();
        let initial = WorkerState::Ready {
            pid,
            last_beat: now,
            beats: 0,
        };
        let (state_tx, state_rx) = watch::channel(initial);
        let (commands_tx, commands_rx) = mpsc::channel(4);
        let (log_sink, log_rx, log_status) = LogSink::new();
        let component = options.component.clone();
        let cleanup_budget = options
            .grace_shutdown
            .saturating_add(options.grace_terminate)
            .saturating_add(READER_SETTLE_GRACE)
            .saturating_add(DROP_REAP_GRACE);
        let lifecycle = tokio::spawn(supervise(started, options, state_tx, commands_rx, log_sink));

        Self {
            component,
            pid,
            state: state_rx,
            commands: commands_tx,
            lifecycle: Some(lifecycle),
            report: None,
            cleanup_budget,
            logs: Some(log_rx),
            log_status,
        }
    }

    /// Operating-system process id of the supervised child.
    #[must_use]
    pub fn pid(&self) -> u32 {
        self.pid
    }

    /// Stable component name used in health reports.
    #[must_use]
    pub fn component(&self) -> &str {
        &self.component
    }

    /// A subscription to every future state transition.
    ///
    /// The receiver already holds the current state; call borrow for a snapshot,
    /// or changed().await to wait for the next transition.
    #[must_use]
    pub fn subscribe(&self) -> watch::Receiver<WorkerState> {
        self.state.clone()
    }

    /// The current lifecycle state.
    #[must_use]
    pub fn current_state(&self) -> WorkerState {
        self.state.borrow().clone()
    }

    /// Projects the current state onto the platform health model.
    ///
    /// This is a convenience for callers that only need one report; the
    /// supervisor's health probe will call the same projection.
    #[must_use]
    pub fn report(&self, now: Instant) -> Option<ComponentReport> {
        self.current_state().report(&self.component, now)
    }

    /// Takes the bounded log queue, or None when it was already taken.
    ///
    /// The receiver is backed by LOG_QUEUE_CAPACITY events and never blocks a
    /// pipe reader. After both readers end the receiver yields the queued
    /// events and then None. Dropping it is supported: readers keep draining
    /// the pipes and count each undeliverable event as dropped_closed.
    pub fn take_logs(&mut self) -> Option<mpsc::Receiver<LogEvent>> {
        self.logs.take()
    }

    /// A snapshot of line counts, dropped counters and reader states.
    ///
    /// Reader failure and EOF are observable here even when the log queue was
    /// full and the corresponding LogEvent could not be queued.
    #[must_use]
    pub fn log_stats(&self) -> WorkerLogStats {
        self.log_status.snapshot()
    }

    /// Requests a bounded graceful stop and waits for the child to be reaped.
    ///
    /// Repeated calls are idempotent and return the same terminal report. If
    /// this future is cancelled, the lifecycle task keeps running and still
    /// performs the stop sequence; the cancelled observer simply does not learn
    /// the result.
    pub async fn shutdown(&mut self) -> StopReport {
        if let Some(report) = &self.report {
            return report.clone();
        }

        self.request_stop();
        // Await through the stored handle rather than taking it first. If this
        // observer future is cancelled, the coordinator stays joinable and a
        // later shutdown still reports the real stop outcome instead of
        // claiming the supervisor vanished.
        let joined = match self.lifecycle.as_mut() {
            Some(lifecycle) => lifecycle.await,
            None => return self.finish_without_task(),
        };
        self.lifecycle.take();

        match joined {
            Ok(outcome) => {
                let report = outcome.report();
                self.report = Some(report.clone());
                report
            }
            Err(_) => {
                let failure = StopFailure::new(
                    StopFailureReason::SupervisorGone,
                    "the lifecycle task ended before reporting",
                );
                let report = StopReport {
                    state: WorkerState::StopFailed {
                        failure: failure.clone(),
                    },
                    forced: false,
                    failure: Some(failure),
                };
                self.report = Some(report.clone());
                report
            }
        }
    }

    /// Sends the stop command without awaiting the coordinator.
    fn request_stop(&self) {
        // The channel has capacity four. A full channel already contains a stop
        // request: dropping the duplicate here is exactly the idempotence the
        // public API promises. A closed channel means the coordinator has
        // already finished.
        let _ = self.commands.try_send(LifecycleCommand::Stop);
    }

    /// Builds a typed report when the lifecycle task is unexpectedly absent.
    fn finish_without_task(&mut self) -> StopReport {
        let failure = StopFailure::new(
            StopFailureReason::SupervisorGone,
            "the lifecycle task was already taken",
        );
        let report = StopReport {
            state: WorkerState::StopFailed {
                failure: failure.clone(),
            },
            forced: false,
            failure: Some(failure),
        };
        self.report = Some(report.clone());
        report
    }
}

impl Drop for WorkerHandle {
    /// Requests a stop and detaches a bounded drain task.
    ///
    /// Drop cannot await. It does not abort the lifecycle task: aborting would
    /// be the one way to leave a child unmanaged. The drain task is bounded by
    /// the configured stop windows plus DROP_REAP_GRACE. If the runtime is
    /// already gone, no new task can be scheduled; that is the only case this
    /// emergency path cannot cover, and it is documented rather than claimed
    /// impossible.
    fn drop(&mut self) {
        if self.report.is_some() {
            return;
        }
        self.request_stop();
        let Some(lifecycle) = self.lifecycle.take() else {
            return;
        };
        let budget = self.cleanup_budget;
        if let Ok(runtime) = tokio::runtime::Handle::try_current() {
            runtime.spawn(async move {
                let _ = timeout(budget, lifecycle).await;
            });
        }
    }
}

/// Lifecycle timing derived from a validated worker configuration.
struct LifecycleOptions {
    component: String,
    heartbeat_timeout: Duration,
    grace_shutdown: Duration,
    grace_terminate: Duration,
}

impl LifecycleOptions {
    fn from_config(worker: &WorkerConfig) -> Self {
        Self {
            component: worker.name.clone(),
            heartbeat_timeout: window(worker.heartbeat_timeout_ms),
            grace_shutdown: window(worker.grace_shutdown_ms),
            grace_terminate: window(worker.grace_terminate_ms),
        }
    }
}

/// Converts a configured millisecond window to a non-zero duration.
fn window(milliseconds: u64) -> Duration {
    Duration::from_millis(milliseconds.clamp(1, MAX_WINDOW_MS))
}

/// The single authoritative lifecycle task.
async fn supervise(
    started: StartedWorker,
    options: LifecycleOptions,
    state: watch::Sender<WorkerState>,
    mut commands: mpsc::Receiver<LifecycleCommand>,
    logs: LogSink,
) -> LifecycleOutcome {
    let (pid, mut child, mut stdin, stdout, stderr) = started.into_parts();
    let (events_tx, mut events) = mpsc::channel(64);
    let stdout_reader = tokio::spawn(read_stdout(stdout, events_tx, logs.clone()));
    let stderr_reader = tokio::spawn(read_stderr(BufReader::new(stderr), logs.clone()));
    let mut events_open = true;

    let mut last_beat = Instant::now();
    let mut beats = 0_u64;
    let mut stale_deadline = Some(last_beat + options.heartbeat_timeout);

    let reason: EndReason = loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                break EndReason::Exited(status);
            }
            Ok(None) => {}
            Err(source) => {
                break EndReason::Io(format!("wait for child: {source}"));
            }
        }

        let now = Instant::now();
        let stale_sleep = match stale_deadline {
            Some(deadline) => sleep(deadline.saturating_duration_since(now).max(window(1))),
            None => sleep(Duration::from_secs(3_600)),
        };

        tokio::select! {
            command = commands.recv() => {
                if matches!(command, Some(LifecycleCommand::Stop) | None) {
                    break EndReason::StopRequested;
                }
            }
            event = events.recv(), if events_open => {
                match event {
                    Some(LifecycleEvent::Heartbeat) => {
                        last_beat = Instant::now();
                        beats = beats.saturating_add(1);
                        stale_deadline = Some(last_beat + options.heartbeat_timeout);
                        // A late heartbeat may revive Stale, but it may never
                        // overwrite Stopping, Stopped, Exited or a failure.
                        let current = state.borrow().clone();
                        if matches!(current, WorkerState::Ready { .. } | WorkerState::Stale { .. }) {
                            state.send_replace(WorkerState::Ready {
                                pid,
                                last_beat,
                                beats,
                            });
                        }
                    }
                    Some(LifecycleEvent::Bye) => {
                        // A well-formed farewell is accepted, but it does not
                        // replace the exit status: the coordinator still waits
                        // for the child to be reaped.
                    }
                    Some(LifecycleEvent::UnknownType) | Some(LifecycleEvent::Oversize) => {
                        // ADR-0015 section 4: unknown types and overlong lines
                        // are ignored, never buffered. The line counter itself
                        // is not exposed as health state.
                    }
                    Some(LifecycleEvent::Protocol(reason)) => {
                        break EndReason::Protocol(reason);
                    }
                    Some(LifecycleEvent::ReadFailed(source)) => {
                        break EndReason::Io(format!("read stdout: {source}"));
                    }
                    Some(LifecycleEvent::Eof) => {
                        // A normal worker sends bye and exits immediately. Give
                        // the process a short window to do that before calling
                        // an EOF-with-live-child a protocol failure.
                        match wait_for_exit_after_eof(&mut child).await {
                            Ok(Some(status)) => break EndReason::Exited(status),
                            Ok(None) => {
                                break EndReason::Protocol(
                                    "stdout closed while the worker is still running".to_owned(),
                                );
                            }
                            Err(source) => {
                                break EndReason::Io(format!(
                                    "wait for child after stdout EOF: {source}"
                                ));
                            }
                        }
                    }
                    None => {
                        events_open = false;
                    }
                }
            }
            () = stale_sleep => {
                let current = state.borrow().clone();
                if matches!(current, WorkerState::Ready { .. }) {
                    state.send_replace(WorkerState::Stale { pid, last_beat });
                }
                // While Stale there is no deadline to wake for: a heartbeat
                // wakes this select, and an exit is caught by the poll arm.
                stale_deadline = None;
            }
            () = sleep(EXIT_POLL_INTERVAL) => {}
        }
    };

    let outcome = match reason {
        EndReason::Exited(status) => LifecycleOutcome {
            state: WorkerState::Exited {
                code: status.code(),
                restart_at: None,
                attempt: 1,
            },
            forced: false,
            failure: None,
        },
        EndReason::StopRequested => {
            let attempt = stop_worker(&mut child, &mut stdin, &options, &state, pid).await;
            outcome_from_stop(attempt, None)
        }
        EndReason::Protocol(reason) => {
            let attempt = stop_worker(&mut child, &mut stdin, &options, &state, pid).await;
            outcome_from_stop(attempt, Some(reason))
        }
        EndReason::Io(reason) => {
            let attempt = stop_worker(&mut child, &mut stdin, &options, &state, pid).await;
            outcome_from_stop(attempt, Some(reason))
        }
    };

    // Let both readers observe the closed pipes on their own first. If a reader
    // is still alive after the bounded settle grace (for example because the
    // child could not be reaped and its pipe never closed), close the control
    // channel to unblock it, then abort it and report that distinct outcome.
    let deadline = Instant::now() + READER_SETTLE_GRACE;
    while Instant::now() < deadline && !(stdout_reader.is_finished() && stderr_reader.is_finished())
    {
        sleep(Duration::from_millis(5)).await;
    }

    let stdout_finished = stdout_reader.is_finished();
    let stderr_finished = stderr_reader.is_finished();
    if !stdout_finished || !stderr_finished {
        drop(events);
    }
    if !stdout_finished {
        stdout_reader.abort();
    }
    if !stderr_finished {
        stderr_reader.abort();
    }
    // A reader that completed on its own has already published its own status
    // (EOF, stopped, or failed). Only an actually cancelled task is reported as
    // cancelled; a panic is reported as a task failure.
    match stdout_reader.await {
        Ok(()) => {}
        Err(error) if error.is_cancelled() => logs.reader_cancelled(LogStream::Stdout),
        Err(error) => logs.reader_failed(
            LogStream::Stdout,
            &format!("stdout reader task failed: {error}"),
        ),
    }
    match stderr_reader.await {
        Ok(()) => {}
        Err(error) if error.is_cancelled() => logs.reader_cancelled(LogStream::Stderr),
        Err(error) => logs.reader_failed(
            LogStream::Stderr,
            &format!("stderr reader task failed: {error}"),
        ),
    }

    state.send_replace(outcome.state.clone());
    outcome
}

/// Resolves the EOF-to-exit race without reaping the child twice.
///
/// Ok(Some(status)) means the child exited inside the grace. Ok(None) means it
/// is still running and therefore no longer observable; the caller turns that
/// into one bounded protocol stop. An operating-system failure is returned so
/// it can be reported as an I/O path rather than disguised as a protocol error.
async fn wait_for_exit_after_eof(child: &mut Child) -> io::Result<Option<ExitStatus>> {
    let deadline = Instant::now() + EOF_EXIT_GRACE;
    while Instant::now() < deadline {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(status));
        }
        sleep(Duration::from_millis(5)).await;
    }
    Ok(None)
}

/// Requests a graceful stop, then force-terminates and reaps if needed.
async fn stop_worker(
    child: &mut Child,
    stdin: &mut ChildStdin,
    options: &LifecycleOptions,
    state: &watch::Sender<WorkerState>,
    pid: u32,
) -> StopAttempt {
    if let Ok(Some(status)) = child.try_wait() {
        return StopAttempt {
            status: Some(status),
            already_exited: true,
            forced: false,
            failure: None,
        };
    }

    state.send_replace(WorkerState::Stopping { pid });
    let mut failure = write_stop(stdin, options.grace_shutdown).await;
    let deadline = Instant::now() + options.grace_shutdown;

    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(status)) => {
                return StopAttempt {
                    status: Some(status),
                    already_exited: false,
                    forced: false,
                    failure,
                };
            }
            Ok(None) => {}
            Err(source) => {
                failure = Some(StopFailure::from_io(StopFailureReason::WaitFailed, &source));
                break;
            }
        }
        sleep(EXIT_POLL_INTERVAL).await;
    }

    match force_terminate(child, options.grace_terminate).await {
        Ok(status) => StopAttempt {
            status: Some(status),
            already_exited: false,
            forced: true,
            failure,
        },
        Err(forced_failure) => StopAttempt {
            status: None,
            already_exited: false,
            forced: true,
            failure: Some(forced_failure),
        },
    }
}

/// Writes the protocol's only command with a bound.
async fn write_stop(stdin: &mut ChildStdin, grace: Duration) -> Option<StopFailure> {
    let write = async {
        stdin.write_all(b"{\"type\":\"stop\"}\n").await?;
        stdin.flush().await
    };
    match timeout(grace, write).await {
        Ok(Ok(())) => None,
        Ok(Err(source)) => Some(StopFailure::from_io(
            StopFailureReason::StopWriteFailed,
            &source,
        )),
        Err(_) => Some(StopFailure::new(
            StopFailureReason::StopWriteFailed,
            "timed out writing the stop command",
        )),
    }
}

/// Force-terminates and waits, bounded by the configured terminate window.
async fn force_terminate(child: &mut Child, grace: Duration) -> Result<ExitStatus, StopFailure> {
    if let Ok(Some(status)) = child.try_wait() {
        return Ok(status);
    }
    match child.start_kill() {
        Ok(()) => {}
        Err(source) => {
            if let Ok(Some(status)) = child.try_wait() {
                return Ok(status);
            }
            return Err(StopFailure::from_io(
                StopFailureReason::TerminateFailed,
                &source,
            ));
        }
    }
    match timeout(grace, child.wait()).await {
        Ok(Ok(status)) => Ok(status),
        Ok(Err(source)) => Err(StopFailure::from_io(StopFailureReason::WaitFailed, &source)),
        Err(_) => Err(StopFailure::new(
            StopFailureReason::WaitTimedOut,
            "child did not exit within grace_terminate_ms after forced termination",
        )),
    }
}

/// The result of one bounded stop attempt.
struct StopAttempt {
    status: Option<ExitStatus>,
    already_exited: bool,
    forced: bool,
    failure: Option<StopFailure>,
}

/// Converts a stop attempt and an optional terminal-failure reason into the
/// final observable outcome.
fn outcome_from_stop(attempt: StopAttempt, failure_reason: Option<String>) -> LifecycleOutcome {
    if attempt.already_exited {
        let code = attempt.status.and_then(|status| status.code());
        return LifecycleOutcome {
            state: WorkerState::Exited {
                code,
                restart_at: None,
                attempt: 1,
            },
            forced: false,
            failure: attempt.failure,
        };
    }

    if attempt.status.is_some() {
        if failure_reason.is_some() {
            return LifecycleOutcome {
                state: WorkerState::Failed {
                    reason: FailureReason::ProtocolError,
                },
                forced: attempt.forced,
                failure: attempt.failure,
            };
        }
        return LifecycleOutcome {
            state: WorkerState::Stopped,
            forced: attempt.forced,
            failure: attempt.failure,
        };
    }

    let failure = attempt.failure.unwrap_or_else(|| {
        StopFailure::new(
            StopFailureReason::WaitTimedOut,
            "the child was not reaped and no failure detail was recorded",
        )
    });
    LifecycleOutcome {
        state: WorkerState::StopFailed {
            failure: failure.clone(),
        },
        forced: attempt.forced,
        failure: Some(failure),
    }
}

/// Bounded stdout reader. It owns stdout, parses protocol messages and emits
/// ordinary log lines to the bounded log queue. It never touches WorkerState or
/// the Child.
async fn read_stdout<R>(mut stdout: R, events: mpsc::Sender<LifecycleEvent>, logs: LogSink)
where
    R: AsyncBufRead + Unpin,
{
    loop {
        match read_line(&mut stdout).await {
            Ok(ReadLine::Line(line)) => {
                let bytes = line.len() as u64 + 1;
                match parse_line(&line) {
                    Ok(Some(ParsedLine::Control(event))) => {
                        if events.send(event).await.is_err() {
                            logs.reader_stopped(LogStream::Stdout);
                            return;
                        }
                    }
                    Ok(Some(ParsedLine::Log(message))) => {
                        logs.stdout_line(bytes, &message);
                    }
                    Ok(None) => {}
                    Err(reason) => {
                        logs.reader_failed(LogStream::Stdout, &reason);
                        let _ = events.send(LifecycleEvent::Protocol(reason)).await;
                        return;
                    }
                }
            }
            Ok(ReadLine::Oversize { bytes }) => {
                logs.stdout_truncated(bytes);
                if events.send(LifecycleEvent::Oversize).await.is_err() {
                    logs.reader_stopped(LogStream::Stdout);
                    return;
                }
            }
            Ok(ReadLine::Eof) => {
                logs.reader_eof(LogStream::Stdout);
                let _ = events.send(LifecycleEvent::Eof).await;
                return;
            }
            Err(source) => {
                logs.reader_failed(LogStream::Stdout, &format!("read stdout: {source}"));
                let _ = events.send(LifecycleEvent::ReadFailed(source)).await;
                return;
            }
        }
    }
}

/// Bounded stderr reader. stderr is never treated as protocol input.
async fn read_stderr<R>(mut stderr: R, logs: LogSink)
where
    R: AsyncBufRead + Unpin,
{
    loop {
        match read_line(&mut stderr).await {
            Ok(ReadLine::Line(line)) => {
                let bytes = line.len() as u64 + 1;
                let (text, truncated) = bounded_line_text(&line);
                logs.stderr_line(bytes, &text, truncated);
            }
            Ok(ReadLine::Oversize { bytes }) => {
                logs.stderr_truncated(bytes);
            }
            Ok(ReadLine::Eof) => {
                logs.reader_eof(LogStream::Stderr);
                return;
            }
            Err(source) => {
                logs.reader_failed(LogStream::Stderr, &format!("read stderr: {source}"));
                return;
            }
        }
    }
}

/// Reads one newline-terminated line without unbounded growth.
///
/// fill_buf() gives a bounded BufReader chunk, so this never asks the kernel for
/// one byte at a time and never accumulates more than MAX_LINE_BYTES plus one
/// chunk. An overlong line is counted and drained to its newline without keeping
/// its contents.
async fn read_line<R>(reader: &mut R) -> io::Result<ReadLine>
where
    R: AsyncBufRead + Unpin,
{
    let mut line = Vec::new();
    let mut bytes = 0_u64;
    let mut oversized = false;

    loop {
        let available = reader.fill_buf().await?;
        if available.is_empty() {
            return if oversized {
                Ok(ReadLine::Oversize { bytes })
            } else if line.is_empty() {
                Ok(ReadLine::Eof)
            } else {
                Ok(ReadLine::Line(line))
            };
        }

        let newline = available.iter().position(|byte| *byte == b'\n');
        let consumed = newline.map_or(available.len(), |position| position + 1);
        bytes = bytes.saturating_add(consumed as u64);

        if !oversized {
            let content = newline.map_or(available.len(), |position| position);
            if line.len().saturating_add(content) > MAX_LINE_BYTES {
                oversized = true;
                line.clear();
            } else {
                line.extend_from_slice(&available[..content]);
            }
        }
        reader.consume(consumed);

        if newline.is_some() {
            return if oversized {
                Ok(ReadLine::Oversize { bytes })
            } else {
                Ok(ReadLine::Line(line))
            };
        }
    }
}

/// Parses one protocol line. Unknown types are deliberately ignored.
fn parse_line(line: &[u8]) -> Result<Option<ParsedLine>, String> {
    let text = std::str::from_utf8(line)
        .map_err(|_| "stdout line is not UTF-8".to_owned())?
        .trim_end_matches('\r');
    if text.is_empty() {
        return Ok(None);
    }
    let value: serde_json::Value =
        serde_json::from_str(text).map_err(|_| "stdout line is not valid JSON".to_owned())?;
    let object = value
        .as_object()
        .ok_or_else(|| "stdout line is not a JSON object".to_owned())?;
    let kind = object
        .get("type")
        .and_then(serde_json::Value::as_str)
        .ok_or_else(|| "stdout line has no string type".to_owned())?;

    match kind {
        "heartbeat" => {
            let seq = object.get("seq").and_then(serde_json::Value::as_u64);
            let at = object.get("at").and_then(serde_json::Value::as_str);
            let status = object.get("status").and_then(serde_json::Value::as_str);
            if seq.is_none() || at.is_none() || status.is_none_or(str::is_empty) {
                return Err("heartbeat is missing seq, at or status".to_owned());
            }
            if let Some(detail) = object.get("detail") {
                if !detail.is_string() {
                    return Err("heartbeat detail is not a string".to_owned());
                }
            }
            Ok(Some(ParsedLine::Control(LifecycleEvent::Heartbeat)))
        }
        "bye" => Ok(Some(ParsedLine::Control(LifecycleEvent::Bye))),
        "log" => {
            // A log line is untrusted data. Only its message is retained, and
            // the bounded sink truncates even that; it is never interpreted as
            // a control command.
            let message = object
                .get("message")
                .and_then(serde_json::Value::as_str)
                .map_or_else(|| text.to_owned(), str::to_owned);
            Ok(Some(ParsedLine::Log(message)))
        }
        "hello" => Err("a second hello line is not valid after the handshake".to_owned()),
        _ => Ok(Some(ParsedLine::Control(LifecycleEvent::UnknownType))),
    }
}

#[cfg(test)]
mod tests {
    use std::pin::Pin;
    use std::task::{Context, Poll};

    use tokio::io::{AsyncBufRead, AsyncRead, ReadBuf};

    use super::{LifecycleEvent, read_stderr, read_stdout};
    use crate::logging::{LogKind, LogSink, LogStream, ReaderStatus};

    struct FailingReader;

    impl AsyncRead for FailingReader {
        fn poll_read(
            self: Pin<&mut Self>,
            _cx: &mut Context<'_>,
            _buf: &mut ReadBuf<'_>,
        ) -> Poll<std::io::Result<()>> {
            Poll::Ready(Err(std::io::Error::other("synthetic read failure")))
        }
    }

    impl AsyncBufRead for FailingReader {
        fn poll_fill_buf(
            self: Pin<&mut Self>,
            _cx: &mut Context<'_>,
        ) -> Poll<std::io::Result<&[u8]>> {
            Poll::Ready(Err(std::io::Error::other("synthetic read failure")))
        }

        fn consume(self: Pin<&mut Self>, _amount: usize) {}
    }

    #[tokio::test]
    async fn c07_stdout_reader_error_is_reported() {
        let (sink, mut logs, status) = LogSink::new();
        let (events, mut control) = tokio::sync::mpsc::channel(4);
        let reader = tokio::spawn(read_stdout(FailingReader, events, sink));
        reader.await.expect("reader returns");

        assert!(matches!(
            control.recv().await,
            Some(LifecycleEvent::ReadFailed(_))
        ));
        assert!(matches!(
            status.snapshot().stdout_reader,
            ReaderStatus::Failed(detail) if detail.contains("read stdout")
        ));
        let event = logs.try_recv().expect("a diagnostic log event");
        assert_eq!(event.stream, LogStream::Stdout);
        assert_eq!(event.kind, LogKind::ReaderError);
    }

    #[tokio::test]
    async fn c08_stderr_reader_error_is_reported() {
        let (sink, mut logs, status) = LogSink::new();
        let reader = tokio::spawn(read_stderr(FailingReader, sink));
        reader.await.expect("reader returns");

        assert!(matches!(
            status.snapshot().stderr_reader,
            ReaderStatus::Failed(detail) if detail.contains("read stderr")
        ));
        let event = logs.try_recv().expect("a diagnostic log event");
        assert_eq!(event.stream, LogStream::Stderr);
        assert_eq!(event.kind, LogKind::ReaderError);
    }
}
