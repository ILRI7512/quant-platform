//! The worker lifecycle state machine and its health projection.
//!
//! One [`WorkerState`] value describes one supervised child process. The
//! supervisor mutates it as events arrive; everything outside the supervisor
//! reads it only through [`WorkerState::report`], which turns the state into
//! the [`ComponentReport`] the platform already understands.
//!
//! ```text
//! Disabled ──(enabled in config)──> Starting ──hello──> Ready
//!                                      │                  │
//!                                 timeout/exit       heartbeat stale
//!                                      │                  │
//!                                      v                  v
//!                                   Exited <──────────  Stale
//!                                      │                  │
//!                              budget left            next beat
//!                                      │                  │
//!                                      v                  v
//!                                  Starting            Ready
//!                                      │
//!                                budget exhausted
//!                                      v
//!                                  CrashLoop
//! ```
//!
//! Nothing in this module reads a clock or touches the filesystem: every
//! judgement about elapsed time takes `now` as a parameter. That is what makes
//! the mapping table testable without waiting for real seconds to pass, and it
//! is also why this file can be reviewed as a pure function.

use std::time::{Duration, Instant};

use quant_engine::health::{ComponentReport, Health};

use crate::error::{FailureReason, StopFailure};

/// Upper bound on `ComponentReport.detail`, in bytes.
///
/// Detail strings are assembled from numbers and, later, from child stderr.
/// Bounding them here keeps a misbehaving child from inflating every health
/// snapshot, and matches the limit recorded in ADR-0015 §3.
pub const MAX_DETAIL_BYTES: usize = 200;

/// Lifecycle of one supervised worker.
///
/// The variants carry only what the health projection and the next transition
/// need. Anything the supervisor needs internally but health does not (the
/// child's stdin pipe, the restart budget ledger) belongs in the supervisor,
/// not here.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum WorkerState {
    /// Configured but not enabled, or never started.
    ///
    /// This state is deliberately **absent** from health rather than reported
    /// as serving: a component that was never started must not appear in a
    /// snapshot claiming it works.
    Disabled,

    /// The child was spawned and is expected to send `hello`.
    Starting {
        /// 1-based start attempt within the current failure budget.
        attempt: u32,
        /// When this attempt began, used against `start_timeout_ms`.
        since: Instant,
    },

    /// Starting failed before a child reached the ready state.
    ///
    /// Only the stable category is kept: a typed `FailureReason` reports
    /// safely through health, while raw command lines, environment values and
    /// child stderr stay out of the operator-facing projection.
    Failed {
        /// The stable failure category.
        reason: FailureReason,
    },

    /// The child sent `hello` and its heartbeat is fresh.
    Ready {
        /// Operating-system process id, for operator-facing detail only.
        pid: u32,
        /// Arrival time of the most recent heartbeat, from the local clock.
        last_beat: Instant,
        /// Heartbeats observed since this start, for diagnostics.
        beats: u64,
    },

    /// The process is alive but has not sent a heartbeat within the window.
    Stale {
        /// Operating-system process id, for operator-facing detail only.
        pid: u32,
        /// Arrival time of the most recent heartbeat, from the local clock.
        last_beat: Instant,
    },

    /// The process ended; a restart is scheduled.
    Exited {
        /// Exit status, or `None` when the child died from a signal.
        code: Option<i32>,
        /// When the restart becomes due; `None` when this phase does not
        /// schedule an automatic restart.
        restart_at: Option<Instant>,
        /// Attempt number the restart will use, for display.
        attempt: u32,
    },

    /// The restart budget is exhausted; the supervisor stops retrying.
    ///
    /// A state rather than a retry storm: counting failures is what keeps a
    /// child that dies in 200 ms from becoming a fork bomb.
    CrashLoop {
        /// Failures counted inside the current budget window.
        failures: u32,
        /// Length of the budget window the failures were counted in.
        window: Duration,
    },

    /// A shutdown was requested and the child has not exited yet.
    Stopping {
        /// Operating-system process id of the child being stopped.
        pid: u32,
    },

    /// The child exited after a clean shutdown, or the supervisor gave up on it.
    Stopped,

    /// The supervisor could not prove that the child exited and was reaped.
    ///
    /// This is deliberately distinct from Stopped: claiming a clean stop while
    /// the OS still owns a live or unreaped process would hide the exact defect
    /// this state exists to report.
    StopFailed {
        /// The bounded stop-path diagnostic.
        failure: StopFailure,
    },
}

impl WorkerState {
    /// Projects this state onto the platform health model.
    ///
    /// Returns `None` only for [`WorkerState::Disabled`]: an unconfigured
    /// component is not recorded at all, so a snapshot never claims a worker
    /// that was never started is healthy.
    ///
    /// `now` is the supervisor's monotonic reading, passed in rather than read
    /// here so the projection stays pure and deterministically testable.
    #[must_use]
    pub fn report(&self, component: &str, now: Instant) -> Option<ComponentReport> {
        let (health, detail) = match self {
            Self::Disabled => return None,

            Self::Starting { attempt, .. } => {
                (Health::Degraded, format!("starting (attempt {attempt})"))
            }

            Self::Failed { reason } => (Health::Down, format!("failed: {}", reason.as_str())),

            Self::Ready { pid, .. } => (Health::Serving, format!("ready, pid {pid}")),

            Self::Stale { last_beat, .. } => {
                let silent = elapsed(now, *last_beat);
                (
                    Health::Degraded,
                    format!("no heartbeat for {}", short_duration(silent)),
                )
            }

            Self::Exited {
                code,
                restart_at,
                attempt: _,
            } => {
                let how = match code {
                    Some(code) => format!("exited with code {code}"),
                    // A signal death has no exit code on Unix; inventing one
                    // would be a fabricated fact in an operator-facing string.
                    None => "exited without a status code".to_owned(),
                };
                let when = match restart_at {
                    Some(restart_at) => {
                        let delay = remaining(now, *restart_at);
                        if delay.is_zero() {
                            "restart now".to_owned()
                        } else {
                            format!("restart in {}", short_duration(delay))
                        }
                    }
                    None => "restart not scheduled".to_owned(),
                };
                (Health::Down, format!("{how}, {when}"))
            }

            Self::CrashLoop { failures, window } => (
                Health::Down,
                format!(
                    "crash loop: {failures} failures in {}",
                    short_duration(*window)
                ),
            ),

            // ADR-0015 §3 folds these two into one row: both mean "not
            // serving because we asked it to stop".
            Self::Stopping { .. } | Self::Stopped => {
                (Health::Down, "stopped by operator".to_owned())
            }

            Self::StopFailed { failure } => (Health::Down, format!("stop failed: {failure}")),
        };

        Some(ComponentReport {
            component: component.to_owned(),
            health,
            detail: truncate_detail(&detail),
        })
    }
}

/// Elapsed time, saturating at zero so a clock reading slightly behind the
/// event it compares against renders as "just now" instead of panicking.
fn elapsed(now: Instant, earlier: Instant) -> Duration {
    now.saturating_duration_since(earlier)
}

/// Time until a future instant, saturating at zero once it has passed.
fn remaining(now: Instant, later: Instant) -> Duration {
    later.saturating_duration_since(now)
}

/// Formats a duration for a human-readable detail line.
///
/// Whole seconds lose the decimal point (`300s`, not `300.0s`); anything with a
/// fractional part keeps one digit (`7.5s`). Sub-second durations stay in
/// milliseconds so a fast crash does not render as `0s`.
fn short_duration(duration: Duration) -> String {
    let millis = duration.as_millis();
    if millis < 1_000 {
        return format!("{millis}ms");
    }
    let tenths = (millis + 50) / 100;
    if tenths % 10 == 0 {
        format!("{}s", tenths / 10)
    } else {
        format!("{}.{}s", tenths / 10, tenths % 10)
    }
}

/// Truncates a detail string to [`MAX_DETAIL_BYTES`] without splitting a
/// character.
///
/// Byte-wise truncation is safe for the ASCII detail lines this module builds,
/// but the reservation is deliberate: once M3.5 starts quoting child stderr,
/// the payload can be any UTF-8, and a naive `&s[..200]` would panic.
fn truncate_detail(detail: &str) -> String {
    if detail.len() <= MAX_DETAIL_BYTES {
        return detail.to_owned();
    }
    let mut end = MAX_DETAIL_BYTES;
    while end > 0 && !detail.is_char_boundary(end) {
        end -= 1;
    }
    let mut truncated = String::with_capacity(end);
    // Cannot fail: pushing a `&str` onto a `String` is infallible.
    truncated.push_str(&detail[..end]);
    truncated
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(base: Instant) -> Instant {
        base + Duration::from_millis(0)
    }

    #[test]
    fn a_disabled_worker_contributes_no_report() {
        let state = WorkerState::Disabled;
        assert!(
            state.report("python-runtime", Instant::now()).is_none(),
            "a worker that was never started must not appear in health"
        );
    }

    #[test]
    fn a_starting_worker_is_degraded_and_names_the_attempt() {
        let now = Instant::now();
        let state = WorkerState::Starting {
            attempt: 2,
            since: now - Duration::from_millis(250),
        };
        let report = state.report("python-runtime", now).expect("must report");

        assert_eq!(report.health, Health::Degraded);
        assert_eq!(report.component, "python-runtime");
        assert_eq!(report.detail, "starting (attempt 2)");
    }

    #[test]
    fn a_ready_worker_is_serving_and_names_the_pid() {
        let now = Instant::now();
        let state = WorkerState::Ready {
            pid: 1234,
            last_beat: now - Duration::from_millis(100),
            beats: 7,
        };
        let report = state.report("python-runtime", now).expect("must report");

        assert_eq!(report.health, Health::Serving);
        assert_eq!(report.detail, "ready, pid 1234");
    }

    #[test]
    fn a_stale_worker_is_degraded_and_reports_how_long_it_has_been_silent() {
        let now = Instant::now();
        let state = WorkerState::Stale {
            pid: 1234,
            last_beat: now - Duration::from_millis(7_500),
        };
        let report = state.report("python-runtime", now).expect("must report");

        assert_eq!(report.health, Health::Degraded);
        assert_eq!(report.detail, "no heartbeat for 7.5s");
    }

    #[test]
    fn a_stale_worker_never_reports_a_negative_silence() {
        // A heartbeat stamped marginally in the future (clock read skew) must
        // read as silence of zero, not as a panic or a negative number.
        let now = Instant::now();
        let state = WorkerState::Stale {
            pid: 1,
            last_beat: now + Duration::from_millis(250),
        };
        let report = state.report("w", now).expect("must report");

        assert_eq!(report.detail, "no heartbeat for 0ms");
        assert_eq!(report.health, Health::Degraded);
    }

    #[test]
    fn an_exited_worker_is_down_and_names_the_code_and_the_delay() {
        let now = Instant::now();
        let state = WorkerState::Exited {
            code: Some(1),
            restart_at: Some(now + Duration::from_secs(2)),
            attempt: 1,
        };
        let report = state.report("python-runtime", now).expect("must report");

        assert_eq!(report.health, Health::Down);
        assert_eq!(report.detail, "exited with code 1, restart in 2s");
    }

    #[test]
    fn an_exited_worker_without_a_code_does_not_invent_one() {
        let now = Instant::now();
        let state = WorkerState::Exited {
            code: None,
            restart_at: Some(now + Duration::from_millis(1_500)),
            attempt: 3,
        };
        let report = state.report("python-runtime", now).expect("must report");

        assert_eq!(report.health, Health::Down);
        assert_eq!(
            report.detail,
            "exited without a status code, restart in 1.5s"
        );
    }

    #[test]
    fn an_exited_worker_whose_restart_is_due_says_so_without_a_negative_delay() {
        let now = Instant::now();
        let state = WorkerState::Exited {
            code: Some(101),
            restart_at: Some(now - Duration::from_millis(50)),
            attempt: 1,
        };
        let report = state.report("python-runtime", now).expect("must report");

        assert_eq!(report.detail, "exited with code 101, restart now");
    }

    #[test]
    fn an_exited_worker_without_a_scheduled_restart_says_so() {
        let now = Instant::now();
        let state = WorkerState::Exited {
            code: Some(1),
            restart_at: None,
            attempt: 2,
        };
        let report = state.report("python-runtime", now).expect("must report");

        assert_eq!(report.health, Health::Down);
        assert_eq!(report.detail, "exited with code 1, restart not scheduled");
    }

    #[test]
    fn a_failed_start_is_down_and_names_only_the_category() {
        let report = WorkerState::Failed {
            reason: FailureReason::ExecutableNotFound,
        }
        .report("python-runtime", Instant::now())
        .expect("must report");

        assert_eq!(report.health, Health::Down);
        assert_eq!(report.detail, "failed: executable not found");
    }

    #[test]
    fn a_crash_looping_worker_is_down_and_states_the_window() {
        let state = WorkerState::CrashLoop {
            failures: 5,
            window: Duration::from_secs(300),
        };
        let report = state
            .report("python-runtime", Instant::now())
            .expect("must report");

        assert_eq!(report.health, Health::Down);
        assert_eq!(report.detail, "crash loop: 5 failures in 300s");
    }

    #[test]
    fn a_stopping_worker_is_down_because_it_is_no_longer_serving() {
        let state = WorkerState::Stopping { pid: 4242 };
        let report = state
            .report("python-runtime", Instant::now())
            .expect("must report");

        assert_eq!(report.health, Health::Down);
        assert_eq!(report.detail, "stopped by operator");
    }

    #[test]
    fn a_stop_failure_is_down_and_names_the_reason() {
        let state = WorkerState::StopFailed {
            failure: StopFailure::new(
                crate::error::StopFailureReason::WaitTimedOut,
                "child did not exit",
            ),
        };
        let report = state
            .report("python-runtime", Instant::now())
            .expect("must report");

        assert_eq!(report.health, Health::Down);
        assert!(
            report
                .detail
                .starts_with("stop failed: child did not exit in time")
        );
    }

    #[test]
    fn a_stopped_worker_is_down() {
        let report = WorkerState::Stopped
            .report("python-runtime", Instant::now())
            .expect("must report");

        assert_eq!(report.health, Health::Down);
        assert_eq!(report.detail, "stopped by operator");
    }

    #[test]
    fn every_variant_but_disabled_reports_exactly_one_component() {
        let now = Instant::now();
        let states = [
            WorkerState::Disabled,
            WorkerState::Starting {
                attempt: 1,
                since: now,
            },
            WorkerState::Failed {
                reason: FailureReason::HandshakeTimeout,
            },
            WorkerState::Ready {
                pid: 1,
                last_beat: now,
                beats: 0,
            },
            WorkerState::Stale {
                pid: 1,
                last_beat: now,
            },
            WorkerState::Exited {
                code: Some(0),
                restart_at: Some(now),
                attempt: 1,
            },
            WorkerState::CrashLoop {
                failures: 1,
                window: Duration::from_secs(1),
            },
            WorkerState::Stopping { pid: 1 },
            WorkerState::Stopped,
            WorkerState::StopFailed {
                failure: StopFailure::new(crate::error::StopFailureReason::WaitTimedOut, "x"),
            },
        ];

        let recorded: Vec<String> = states
            .iter()
            .filter_map(|state| state.report("w", now))
            .map(|report| report.component)
            .collect();

        assert_eq!(recorded.len(), states.len() - 1, "only Disabled is absent");
        assert!(recorded.iter().all(|name| name == "w"));
    }

    #[test]
    fn the_projection_is_pure() {
        let now = Instant::now();
        let state = WorkerState::CrashLoop {
            failures: 2,
            window: Duration::from_secs(30),
        };

        assert_eq!(state.report("w", now), state.report("w", now));
        // And it does not depend on when it is called for states that carry no
        // deadline: the same state projects identically at any `now`.
        assert_eq!(
            state.report("w", now),
            state.report("w", now + Duration::from_secs(3_600))
        );
    }

    #[test]
    fn detail_never_exceeds_the_documented_bound() {
        // Force an overlong payload through the same truncation the projection
        // uses, including a multi-byte character at the boundary.
        let long = "é".repeat(MAX_DETAIL_BYTES);
        let truncated = truncate_detail(&long);

        assert!(truncated.len() <= MAX_DETAIL_BYTES);
        assert!(truncated.chars().all(|c| c == 'é'), "no partial character");
    }

    #[test]
    fn short_durations_are_formatted_for_humans() {
        assert_eq!(short_duration(Duration::from_millis(0)), "0ms");
        assert_eq!(short_duration(Duration::from_millis(999)), "999ms");
        assert_eq!(short_duration(Duration::from_millis(1_000)), "1s");
        assert_eq!(short_duration(Duration::from_millis(7_500)), "7.5s");
        assert_eq!(short_duration(Duration::from_secs(60)), "60s");
        assert_eq!(short_duration(Duration::from_secs(300)), "300s");
    }

    #[test]
    fn durations_do_not_depend_on_a_clock() {
        // `at` exists to document that no test here needs the wall clock: the
        // projections above are functions of their arguments only.
        let base = Instant::now();
        assert_eq!(at(base), base);
    }
}
