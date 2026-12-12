//! Real-process tests for the single-worker lifecycle.
//!
//! Every test below spawns tests/fixtures/worker_fixture.py as an actual
//! operating-system child. None of them substitutes a mock for process
//! creation, heartbeat arrival, killing or reaping. Blocking waits are bounded
//! by explicit timeouts so a regression cannot hang the suite.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command as StdCommand, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use quant_engine::config::workers::{RestartConfig, WorkerConfig};
use quant_engine::health::Health;
use quant_worker_supervisor::{
    MAX_DETAIL_BYTES, ReaderStatus, StopFailure, StopFailureReason, WorkerHandle, WorkerState,
};
use tokio::time::{sleep, timeout};

const HARD_TEST_TIMEOUT: Duration = Duration::from_secs(10);

fn temp_dir(label: &str) -> PathBuf {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let directory = std::env::temp_dir().join(format!(
        "quant-worker-lifecycle-{}-{}-{}",
        std::process::id(),
        label,
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    fs::create_dir_all(&directory).expect("create a temporary directory");
    directory
}

fn fixture_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/worker_fixture.py")
}

fn python_program() -> PathBuf {
    if let Some(path) = std::env::var_os("QUANT_TEST_PYTHON") {
        return PathBuf::from(path);
    }
    let candidates: &[&str] = if cfg!(windows) {
        &["python", "py"]
    } else {
        &["python3", "python"]
    };
    for candidate in candidates {
        let ok = StdCommand::new(candidate)
            .arg("--version")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map(|status| status.success())
            .unwrap_or(false);
        if ok {
            return PathBuf::from(candidate);
        }
    }
    panic!("no Python interpreter found; set QUANT_TEST_PYTHON");
}

fn config(
    mode: &str,
    output: &Path,
    extra: &[&str],
    heartbeat_timeout_ms: u64,
    grace_shutdown_ms: u64,
    grace_terminate_ms: u64,
) -> WorkerConfig {
    let fixture = fixture_path();
    let directory = fixture.parent().expect("fixture directory");
    let mut args = vec![
        fixture.display().to_string(),
        mode.to_owned(),
        output.display().to_string(),
    ];
    args.extend(extra.iter().map(|value| (*value).to_owned()));
    WorkerConfig {
        name: "python-runtime".to_owned(),
        enabled: true,
        command: python_program().display().to_string(),
        args,
        cwd: Some(directory.to_path_buf()),
        env: BTreeMap::new(),
        start_timeout_ms: 5_000,
        heartbeat_interval_ms: 100,
        heartbeat_timeout_ms,
        grace_shutdown_ms,
        grace_terminate_ms,
        restart: RestartConfig::default(),
    }
}

fn read_pid(path: &Path) -> u32 {
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        if let Ok(text) = fs::read_to_string(path) {
            if let Ok(pid) = text.trim().parse::<u32>() {
                return pid;
            }
        }
        assert!(
            Instant::now() < deadline,
            "fixture did not write its pid to {}",
            path.display()
        );
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[cfg(windows)]
fn process_alive(pid: u32) -> bool {
    match StdCommand::new("tasklist")
        .args(["/FI", &format!("PID eq {pid}"), "/NH"])
        .output()
    {
        Ok(output) => String::from_utf8_lossy(&output.stdout).contains(&pid.to_string()),
        Err(_) => true,
    }
}

#[cfg(unix)]
fn process_alive(pid: u32) -> bool {
    StdCommand::new("kill")
        .args(["-0", &pid.to_string()])
        .status()
        .map(|status| status.success())
        .unwrap_or(true)
}

/// Kills a fixture grandchild that deliberately outlives its parent.
///
/// Only the D-43 real-pipe test uses this: the grandchild inherits the worker's
/// stdout/stderr so the pipes stay open after the protocol child is reaped.
#[cfg(windows)]
fn kill_pipe_holder(pid: u32) {
    let _ = StdCommand::new("taskkill")
        .args(["/PID", &pid.to_string(), "/F"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
}

#[cfg(unix)]
fn kill_pipe_holder(pid: u32) {
    let _ = StdCommand::new("kill")
        .args(["-9", &pid.to_string()])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
}

async fn assert_process_gone(pid: u32) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if !process_alive(pid) {
            return;
        }
        sleep(Duration::from_millis(30)).await;
    }
    panic!("fixture process {pid} was not reaped");
}

async fn wait_for(
    handle: &WorkerHandle,
    label: &str,
    check: impl Fn(&WorkerState) -> bool,
) -> WorkerState {
    let deadline = Instant::now() + Duration::from_secs(8);
    loop {
        let state = handle.current_state();
        if check(&state) {
            return state;
        }
        assert!(
            Instant::now() < deadline,
            "state did not become {label}; last state was {state:?}"
        );
        sleep(Duration::from_millis(10)).await;
    }
}

async fn shutdown_bounded(handle: &mut WorkerHandle) -> quant_worker_supervisor::StopReport {
    timeout(HARD_TEST_TIMEOUT, handle.shutdown())
        .await
        .expect("the stop sequence is bounded")
}

#[tokio::test]
async fn d43_a_pipe_holder_outliving_the_child_is_aborted() {
    // D-43 real-pipe injection: the protocol child exits, but a grandchild
    // inherits both pipes and keeps them open past READER_SETTLE_GRACE. Both
    // readers therefore take the real abort path, and the coordinator must
    // still finish and attribute the cancellation.
    let directory = temp_dir("d43");
    let pidfile = directory.join("pid");
    let worker = config("orphan-pipes", &pidfile, &[], 2_000, 500, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let holder = read_pid(&pidfile);
    // The supervisor publishes Exited only after it has settled both readers,
    // so this wait spans the whole READER_SETTLE_GRACE window.
    let started = Instant::now();
    let state = wait_for(&handle, "natural exit", |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    assert!(
        matches!(state, WorkerState::Exited { code: Some(0), .. }),
        "{state:?}"
    );
    assert!(
        started.elapsed() >= Duration::from_secs(1),
        "readers settled before the grace: {:?}",
        started.elapsed()
    );

    let report = shutdown_bounded(&mut handle).await;
    assert!(
        matches!(report.state, WorkerState::Exited { .. }),
        "{report:?}"
    );

    let stats = handle.log_stats();
    assert_eq!(
        stats.stdout_reader,
        ReaderStatus::Cancelled,
        "stdout reader did not take the abort path: {stats:?}"
    );
    assert_eq!(
        stats.stderr_reader,
        ReaderStatus::Cancelled,
        "stderr reader did not take the abort path: {stats:?}"
    );

    kill_pipe_holder(holder);
    assert_process_gone(holder).await;
}

#[tokio::test]
async fn b01_heartbeats_keep_a_live_child_ready() {
    let directory = temp_dir("b01");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["0", "0"], 2_000, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let state = wait_for(
        &handle,
        "ready with heartbeats",
        |state| matches!(state, WorkerState::Ready { beats, .. } if *beats >= 2),
    )
    .await;
    assert!(matches!(state, WorkerState::Ready { pid: actual, .. } if actual == pid));
    assert_eq!(
        handle
            .current_state()
            .report("python-runtime", Instant::now())
            .expect("report")
            .health,
        Health::Serving
    );

    let report = shutdown_bounded(&mut handle).await;
    assert!(!report.forced, "{report:?}");
    assert_eq!(report.state, WorkerState::Stopped);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b02_missing_heartbeats_make_the_worker_stale() {
    let directory = temp_dir("b02");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["2", "2500"], 600, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    wait_for(
        &handle,
        "ready",
        |state| matches!(state, WorkerState::Ready { beats, .. } if *beats >= 1),
    )
    .await;
    let state = wait_for(&handle, "stale", |state| {
        matches!(state, WorkerState::Stale { .. })
    })
    .await;
    assert!(matches!(state, WorkerState::Stale { pid: actual, .. } if actual == pid));
    assert_eq!(
        handle
            .current_state()
            .report("python-runtime", Instant::now())
            .expect("report")
            .health,
        Health::Degraded
    );

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b03_a_recovered_heartbeat_returns_stale_to_ready() {
    let directory = temp_dir("b03");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["2", "2000"], 500, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    wait_for(&handle, "stale", |state| {
        matches!(state, WorkerState::Stale { .. })
    })
    .await;
    wait_for(&handle, "ready after recovery", |state| {
        matches!(state, WorkerState::Ready { .. })
    })
    .await;

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b04_a_natural_exit_is_reported_with_its_code() {
    let directory = temp_dir("b04");
    let pidfile = directory.join("none");
    let worker = config("exit-after", &pidfile, &["50", "7"], 2_000, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = handle.pid();

    let state = wait_for(&handle, "exited", |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    assert!(
        matches!(state, WorkerState::Exited { code: Some(7), .. }),
        "{state:?}"
    );
    let report = shutdown_bounded(&mut handle).await;
    assert!(
        matches!(report.state, WorkerState::Exited { code: Some(7), .. }),
        "{report:?}"
    );
    assert!(!report.stopped());
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b05_eof_from_a_child_that_exits_is_a_normal_exit() {
    let directory = temp_dir("b05");
    let pidfile = directory.join("pid");
    let worker = config("eof-exit", &pidfile, &[], 2_000, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let state = wait_for(&handle, "exited after EOF", |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    assert!(
        matches!(state, WorkerState::Exited { code: Some(0), .. }),
        "{state:?}"
    );
    let report = shutdown_bounded(&mut handle).await;
    assert!(
        report.stopped() || matches!(report.state, WorkerState::Exited { .. }),
        "{report:?}"
    );
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b05b_eof_with_a_live_child_is_reported_and_stopped() {
    let directory = temp_dir("b05b");
    let pidfile = directory.join("pid");
    let worker = config("eof-live", &pidfile, &[], 2_000, 1_000, 2_000);
    let handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let state = wait_for(&handle, "protocol failure", |state| {
        matches!(state, WorkerState::Failed { .. })
    })
    .await;
    assert!(matches!(state, WorkerState::Failed { .. }), "{state:?}");
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b06_graceful_stop_writes_the_protocol_command_and_reaps() {
    let directory = temp_dir("b06");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["0", "0"], 2_000, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);
    wait_for(&handle, "ready", |state| {
        matches!(state, WorkerState::Ready { .. })
    })
    .await;

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped);
    assert!(!report.forced, "{report:?}");
    assert!(report.failure.is_none(), "{report:?}");
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b07_a_child_that_ignores_stop_is_force_terminated() {
    let directory = temp_dir("b07");
    let pidfile = directory.join("pid");
    let worker = config("ignore-stop", &pidfile, &[], 2_000, 300, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let report = shutdown_bounded(&mut handle).await;
    assert!(report.forced, "{report:?}");
    assert_eq!(report.state, WorkerState::Stopped);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b08_forced_termination_is_reaped_inside_the_terminate_window() {
    let directory = temp_dir("b08");
    let pidfile = directory.join("pid");
    let worker = config("ignore-stop", &pidfile, &[], 2_000, 100, 1_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let started = Instant::now();
    let report = shutdown_bounded(&mut handle).await;
    assert!(report.forced);
    assert!(
        started.elapsed() < Duration::from_secs(4),
        "stop took {:?}",
        started.elapsed()
    );
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b09_a_child_that_exits_during_stop_is_not_double_killed() {
    let directory = temp_dir("b09");
    let pidfile = directory.join("pid");
    let worker = config("exit-on-stop", &pidfile, &["50"], 2_000, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert!(!report.forced, "{report:?}");
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b10_late_heartbeats_never_undo_stopping() {
    let directory = temp_dir("b10");
    let pidfile = directory.join("pid");
    let worker = config("beat-during-stop", &pidfile, &["300"], 2_000, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);
    wait_for(&handle, "ready", |state| {
        matches!(state, WorkerState::Ready { .. })
    })
    .await;

    let mut observer = handle.subscribe();
    let states = tokio::spawn(async move {
        let mut seen = vec![observer.borrow().clone()];
        while observer.changed().await.is_ok() {
            seen.push(observer.borrow().clone());
        }
        seen
    });

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped);
    assert_process_gone(pid).await;
    let seen = states.await.expect("observer task");
    let mut stopping_seen = false;
    for state in &seen {
        if matches!(state, WorkerState::Stopping { .. }) {
            stopping_seen = true;
        }
        if stopping_seen {
            assert!(
                !matches!(state, WorkerState::Ready { .. }),
                "late heartbeat revived a stopping worker: {seen:?}"
            );
        }
    }
    assert!(stopping_seen, "{seen:?}");
}

#[tokio::test]
async fn b11_repeated_stop_requests_return_one_terminal_state() {
    let directory = temp_dir("b11");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["0", "0"], 2_000, 2_000, 2_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let first = shutdown_bounded(&mut handle).await;
    let second = shutdown_bounded(&mut handle).await;
    assert_eq!(first, second);
    assert_eq!(second.state, WorkerState::Stopped);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn b12_an_abnormal_exit_leaves_no_running_child() {
    let directory = temp_dir("b12");
    let worker = config(
        "exit-after",
        &directory.join("none"),
        &["10", "9"],
        2_000,
        2_000,
        2_000,
    );
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = handle.pid();

    let state = wait_for(&handle, "exited", |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    assert!(
        matches!(state, WorkerState::Exited { code: Some(9), .. }),
        "{state:?}"
    );
    let report = shutdown_bounded(&mut handle).await;
    assert!(
        matches!(report.state, WorkerState::Exited { code: Some(9), .. }),
        "{report:?}"
    );
    assert_process_gone(pid).await;
}

#[test]
fn b13_a_reap_failure_is_down_and_bounded() {
    // The operating system does not offer a portable way to make kill/wait
    // fail for a real child without unsafe production hooks. The typed path is
    // therefore exercised directly: this is the value shutdown reports when the
    // supervisor cannot prove reaping. It is never reported as Stopped.
    let failure = StopFailure::new(
        StopFailureReason::WaitTimedOut,
        "x".repeat(MAX_DETAIL_BYTES * 2),
    );
    assert!(failure.detail.len() <= 200);
    let state = WorkerState::StopFailed { failure };
    let report = state
        .report("python-runtime", Instant::now())
        .expect("report");
    assert_eq!(report.health, Health::Down);
    assert!(
        report
            .detail
            .starts_with("stop failed: child did not exit in time")
    );
    assert!(!matches!(state, WorkerState::Stopped));
}

#[tokio::test]
async fn b14_cancelling_the_stop_observer_does_not_orphan_the_child() {
    let directory = temp_dir("b14");
    let pidfile = directory.join("pid");
    let worker = config("ignore-stop", &pidfile, &[], 2_000, 200, 1_000);
    let mut handle = WorkerHandle::start(&worker)
        .await
        .expect("start the fixture");
    let pid = read_pid(&pidfile);

    let cancelled = timeout(Duration::from_millis(5), handle.shutdown()).await;
    assert!(
        cancelled.is_err(),
        "the observation must be cancelled before the stop completes"
    );

    // Cancelling the observer did not leave an unmanaged child: the same
    // handle can still join the one coordinator and report the real outcome.
    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert_process_gone(pid).await;
    drop(handle);
    assert_process_gone(pid).await;
}
