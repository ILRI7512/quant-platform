//! Real-process tests for bounded stdout/stderr draining and log backpressure.
//!
//! Every test starts tests/fixtures/worker_fixture.py as an operating-system
//! child and manipulates its real pipes. No test replaces a pipe with a mock.
//! Blocking waits are bounded so a reader regression cannot hang the suite.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;
use std::process::{Command as StdCommand, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use quant_engine::config::workers::{RestartConfig, WorkerConfig};
use quant_worker_supervisor::{
    LOG_QUEUE_CAPACITY, LogEvent, LogKind, LogStream, MAX_LOG_TEXT_BYTES, ReaderStatus,
    WorkerHandle, WorkerLogStats, WorkerState,
};
use tokio::sync::mpsc::{Receiver, error::TryRecvError};
use tokio::time::{sleep, timeout};

const HARD_TEST_TIMEOUT: Duration = Duration::from_secs(15);
const STRESS_TEST_TIMEOUT: Duration = Duration::from_secs(120);
const TEN_MEBIBYTES: u64 = 10 * 1024 * 1024;

fn temp_dir(label: &str) -> PathBuf {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let directory = std::env::temp_dir().join(format!(
        "quant-worker-logging-{}-{}-{}",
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

fn config(mode: &str, extra: &[&str]) -> WorkerConfig {
    let fixture = fixture_path();
    let directory = fixture.parent().expect("fixture directory").to_path_buf();
    let output = temp_dir("output").join("pid");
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
        cwd: Some(directory),
        env: BTreeMap::new(),
        start_timeout_ms: 5_000,
        heartbeat_interval_ms: 100,
        heartbeat_timeout_ms: 30_000,
        grace_shutdown_ms: 2_000,
        grace_terminate_ms: 2_000,
        restart: RestartConfig::default(),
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

async fn wait_for_state(
    handle: &WorkerHandle,
    label: &str,
    limit: Duration,
    check: impl Fn(&WorkerState) -> bool,
) -> WorkerState {
    let deadline = Instant::now() + limit;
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

async fn wait_for_stats(
    handle: &WorkerHandle,
    label: &str,
    limit: Duration,
    check: impl Fn(&WorkerLogStats) -> bool,
) -> WorkerLogStats {
    let deadline = Instant::now() + limit;
    loop {
        let stats = handle.log_stats();
        if check(&stats) {
            return stats;
        }
        assert!(
            Instant::now() < deadline,
            "log stats did not satisfy {label}; last stats were {stats:?}"
        );
        sleep(Duration::from_millis(10)).await;
    }
}

async fn shutdown_bounded(handle: &mut WorkerHandle) -> quant_worker_supervisor::StopReport {
    timeout(HARD_TEST_TIMEOUT, handle.shutdown())
        .await
        .expect("the stop sequence is bounded")
}

fn drain(receiver: &mut Receiver<LogEvent>) -> Vec<LogEvent> {
    let mut events = Vec::new();
    loop {
        match receiver.try_recv() {
            Ok(event) => events.push(event),
            Err(TryRecvError::Empty | TryRecvError::Disconnected) => return events,
        }
    }
}

fn assert_readers_ended(stats: &WorkerLogStats) {
    assert!(
        !matches!(stats.stdout_reader, ReaderStatus::Running),
        "stdout reader is still running: {stats:?}"
    );
    assert!(
        !matches!(stats.stderr_reader, ReaderStatus::Running),
        "stderr reader is still running: {stats:?}"
    );
}

#[tokio::test]
async fn c01_stdout_is_continuously_drained() {
    let worker = config("log-stream", &["stdout", "262144", "512", "beat"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    wait_for_state(
        &handle,
        "ready with a beat",
        Duration::from_secs(8),
        |state| matches!(state, WorkerState::Ready { beats, .. } if *beats >= 1),
    )
    .await;
    let stats = wait_for_stats(
        &handle,
        "a full stdout log queue",
        Duration::from_secs(8),
        |stats| stats.stdout_lines > LOG_QUEUE_CAPACITY as u64,
    )
    .await;
    assert!(stats.stdout_lines > LOG_QUEUE_CAPACITY as u64, "{stats:?}");

    let mut logs = handle.take_logs().expect("the log queue is available");
    let found = timeout(Duration::from_secs(5), async {
        while let Some(event) = logs.recv().await {
            if event.stream == LogStream::Stdout && event.kind == LogKind::Line {
                return true;
            }
        }
        false
    })
    .await
    .expect("a log line arrives");
    assert!(found);

    let report = shutdown_bounded(&mut handle).await;
    assert!(matches!(
        report.state,
        WorkerState::Exited { .. } | WorkerState::Stopped
    ));
    assert_process_gone(pid).await;
    assert_readers_ended(&handle.log_stats());
}

#[tokio::test]
async fn c02_stderr_is_continuously_drained() {
    let worker = config("log-stream", &["stderr", "32768", "512"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    let stats = wait_for_stats(&handle, "stderr lines", Duration::from_secs(8), |stats| {
        stats.stderr_lines > 0
    })
    .await;
    assert!(stats.stderr_bytes > 0, "{stats:?}");

    let mut logs = handle.take_logs().expect("the log queue is available");
    let found = timeout(Duration::from_secs(5), async {
        while let Some(event) = logs.recv().await {
            if event.stream == LogStream::Stderr && event.kind == LogKind::Line {
                return true;
            }
        }
        false
    })
    .await
    .expect("a stderr line arrives");
    assert!(found);

    let report = shutdown_bounded(&mut handle).await;
    assert_process_gone(pid).await;
    assert_readers_ended(&handle.log_stats());
    assert!(matches!(
        report.state,
        WorkerState::Exited { .. } | WorkerState::Stopped
    ));
}

#[tokio::test]
async fn c03_stdout_and_stderr_are_drained_concurrently() {
    let worker = config("log-flood", &["both", "1024", "beat"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    wait_for_state(
        &handle,
        "ready with a beat",
        Duration::from_secs(8),
        |state| matches!(state, WorkerState::Ready { beats, .. } if *beats >= 1),
    )
    .await;
    wait_for_stats(&handle, "both streams", Duration::from_secs(8), |stats| {
        stats.stdout_lines > 0 && stats.stderr_lines > 0
    })
    .await;

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert!(!report.forced, "{report:?}");
    assert_process_gone(pid).await;
    assert_readers_ended(&handle.log_stats());
}

#[tokio::test]
async fn c04_a_full_queue_keeps_draining_the_pipe() {
    let worker = config("log-flood", &["stdout", "1024"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();
    let hold = handle.take_logs().expect("the log queue is available");

    let stats = wait_for_stats(&handle, "overflow", Duration::from_secs(8), |stats| {
        stats.dropped_overflow > 0
    })
    .await;
    assert!(stats.stdout_lines >= LOG_QUEUE_CAPACITY as u64, "{stats:?}");
    assert!(matches!(handle.current_state(), WorkerState::Ready { .. }));

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert_process_gone(pid).await;
    assert_readers_ended(&handle.log_stats());
    drop(hold);
}

#[tokio::test]
async fn c05_dropped_counter_is_accurate() {
    let worker = config("log-stream", &["stdout", "128000", "128"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();
    let hold = handle.take_logs().expect("the log queue is available");

    wait_for_state(&handle, "exited", Duration::from_secs(10), |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    let report = shutdown_bounded(&mut handle).await;
    assert_process_gone(pid).await;

    let stats = handle.log_stats();
    let mut receiver = hold;
    let delivered = drain(&mut receiver);
    assert_eq!(delivered.len(), LOG_QUEUE_CAPACITY, "{stats:?}");
    assert!(stats.stdout_lines > LOG_QUEUE_CAPACITY as u64, "{stats:?}");
    assert!(stats.dropped_overflow > 0, "{stats:?}");
    let queued_lines = delivered
        .iter()
        .filter(|event| event.kind == LogKind::Line)
        .count();
    // One EOF event per stream may also occupy (or be rejected by) the shared
    // queue, so the line accounting allows at most those two events.
    assert!(
        stats.dropped_overflow + queued_lines as u64 >= stats.stdout_lines,
        "{stats:?}"
    );
    assert!(
        stats.dropped_overflow + queued_lines as u64 <= stats.stdout_lines + 2,
        "{stats:?}"
    );
    println!(
        "c05 lines={} queued_lines={} queued_events={} dropped_overflow={} dropped_closed={}",
        stats.stdout_lines,
        queued_lines,
        delivered.len(),
        stats.dropped_overflow,
        stats.dropped_closed
    );
    assert!(matches!(
        report.state,
        WorkerState::Exited { .. } | WorkerState::Stopped
    ));
}

#[tokio::test]
async fn c06_a_closed_log_consumer_does_not_stop_draining() {
    let worker = config("log-flood", &["stdout", "1024"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();
    drop(handle.take_logs().expect("the log queue is available"));

    let stats = wait_for_stats(
        &handle,
        "closed consumer",
        Duration::from_secs(8),
        |stats| stats.dropped_closed > 0,
    )
    .await;
    assert!(stats.stdout_lines > 0, "{stats:?}");

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert_process_gone(pid).await;
    assert_readers_ended(&handle.log_stats());
}

#[tokio::test]
async fn c09_an_overlong_line_is_bounded() {
    let worker = config("log-long-line", &["stdout", "65536"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    wait_for_state(
        &handle,
        "ready after overlong line",
        Duration::from_secs(8),
        |state| matches!(state, WorkerState::Ready { beats, .. } if *beats >= 1),
    )
    .await;
    let stats = wait_for_stats(&handle, "truncated line", Duration::from_secs(8), |stats| {
        stats.truncated_lines >= 1
    })
    .await;
    assert!(stats.stdout_lines >= 1, "{stats:?}");

    let mut logs = handle.take_logs().expect("the log queue is available");
    let events = drain(&mut logs);
    assert!(
        events
            .iter()
            .any(|event| event.stream == LogStream::Stdout && event.kind == LogKind::Truncated),
        "{events:?}"
    );

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn c10_heartbeat_is_recognized_after_an_overlong_line() {
    let worker = config("log-long-line", &["stdout", "65536"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    let state = wait_for_state(
        &handle,
        "ready with a beat",
        Duration::from_secs(8),
        |state| matches!(state, WorkerState::Ready { beats, .. } if *beats >= 2),
    )
    .await;
    assert!(matches!(state, WorkerState::Ready { .. }));
    assert!(handle.log_stats().truncated_lines >= 1);

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn c11_stdout_ten_mebibytes_are_drained() {
    let started = Instant::now();
    let worker = config("log-stream", &["stdout", "10485760", "4096"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    wait_for_state(&handle, "exited", STRESS_TEST_TIMEOUT, |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    let stats = handle.log_stats();
    assert!(stats.stdout_bytes >= TEN_MEBIBYTES, "{stats:?}");
    assert!(stats.dropped_overflow > 0, "{stats:?}");

    let report = shutdown_bounded(&mut handle).await;
    assert_process_gone(pid).await;
    let final_stats = handle.log_stats();
    assert_readers_ended(&final_stats);
    assert!(matches!(
        report.state,
        WorkerState::Exited { .. } | WorkerState::Stopped
    ));
    let mut logs = handle.take_logs().expect("the log queue is available");
    let events = drain(&mut logs);
    let longest_text = events
        .iter()
        .map(|event| event.text.len())
        .max()
        .unwrap_or(0);
    assert!(
        events
            .iter()
            .any(|event| event.kind == LogKind::Line && event.truncated),
        "a shortened log event is expected"
    );
    assert!(longest_text <= MAX_LOG_TEXT_BYTES, "{longest_text}");
    println!(
        "c11 elapsed={:?} stdout_bytes={} lines={} truncated={} dropped_overflow={} dropped_closed={} reader={:?} state={:?} longest_event_text={}",
        started.elapsed(),
        final_stats.stdout_bytes,
        final_stats.stdout_lines,
        final_stats.truncated_lines,
        final_stats.dropped_overflow,
        final_stats.dropped_closed,
        final_stats.stdout_reader,
        report.state,
        longest_text
    );
}

#[tokio::test]
async fn c12_stderr_ten_mebibytes_are_drained() {
    let started = Instant::now();
    let worker = config("log-stream", &["stderr", "10485760", "4096"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    wait_for_state(&handle, "exited", STRESS_TEST_TIMEOUT, |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    let stats = handle.log_stats();
    assert!(stats.stderr_bytes >= TEN_MEBIBYTES, "{stats:?}");
    assert!(stats.dropped_overflow > 0, "{stats:?}");

    let report = shutdown_bounded(&mut handle).await;
    assert_process_gone(pid).await;
    let final_stats = handle.log_stats();
    assert_readers_ended(&final_stats);
    assert!(matches!(
        report.state,
        WorkerState::Exited { .. } | WorkerState::Stopped
    ));
    println!(
        "c12 elapsed={:?} stderr_bytes={} lines={} truncated={} dropped_overflow={} dropped_closed={} reader={:?} state={:?}",
        started.elapsed(),
        final_stats.stderr_bytes,
        final_stats.stderr_lines,
        final_stats.truncated_lines,
        final_stats.dropped_overflow,
        final_stats.dropped_closed,
        final_stats.stderr_reader,
        report.state
    );
}

#[tokio::test]
async fn c13_both_pipes_drain_ten_mebibytes_without_deadlock() {
    let started = Instant::now();
    let worker = config("log-stream", &["both", "10485760", "4096"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    wait_for_state(&handle, "exited", STRESS_TEST_TIMEOUT, |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    let stats = handle.log_stats();
    assert!(stats.stdout_bytes >= TEN_MEBIBYTES, "{stats:?}");
    assert!(stats.stderr_bytes >= TEN_MEBIBYTES, "{stats:?}");

    let report = shutdown_bounded(&mut handle).await;
    assert_process_gone(pid).await;
    let final_stats = handle.log_stats();
    assert_readers_ended(&final_stats);
    assert!(matches!(
        report.state,
        WorkerState::Exited { .. } | WorkerState::Stopped
    ));
    println!(
        "c13 elapsed={:?} stdout_bytes={} stderr_bytes={} stdout_lines={} stderr_lines={} dropped_overflow={} dropped_closed={} stdout_reader={:?} stderr_reader={:?} state={:?}",
        started.elapsed(),
        final_stats.stdout_bytes,
        final_stats.stderr_bytes,
        final_stats.stdout_lines,
        final_stats.stderr_lines,
        final_stats.dropped_overflow,
        final_stats.dropped_closed,
        final_stats.stdout_reader,
        final_stats.stderr_reader,
        report.state
    );
}

#[tokio::test]
async fn c14_shutdown_is_independent_of_log_consumption() {
    let worker = config("log-flood", &["stdout", "1024"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();
    let hold = handle.take_logs().expect("the log queue is available");
    wait_for_stats(&handle, "overflow", Duration::from_secs(8), |stats| {
        stats.dropped_overflow > 0
    })
    .await;

    let started = Instant::now();
    let report = shutdown_bounded(&mut handle).await;
    let elapsed = started.elapsed();
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert!(!report.forced, "{report:?}");
    assert!(
        elapsed < Duration::from_secs(6),
        "shutdown took {elapsed:?}"
    );
    println!("c14 shutdown_elapsed={elapsed:?}");
    assert_process_gone(pid).await;
    assert_readers_ended(&handle.log_stats());
    drop(hold);
}

#[tokio::test]
async fn c15_both_readers_exit() {
    let worker = config("log-stream", &["stdout", "32768", "512"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();

    wait_for_state(&handle, "exited", Duration::from_secs(10), |state| {
        matches!(state, WorkerState::Exited { .. })
    })
    .await;
    let report = shutdown_bounded(&mut handle).await;
    assert_process_gone(pid).await;

    let stats = handle.log_stats();
    assert_eq!(stats.stdout_reader, ReaderStatus::Eof, "{stats:?}");
    assert_eq!(stats.stderr_reader, ReaderStatus::Eof, "{stats:?}");
    assert!(matches!(
        report.state,
        WorkerState::Exited { .. } | WorkerState::Stopped
    ));
}

#[tokio::test]
async fn c16_a_full_queue_still_stops_and_reaps() {
    let worker = config("log-flood", &["stdout", "1024"]);
    let mut handle = WorkerHandle::start(&worker).await.expect("start fixture");
    let pid = handle.pid();
    let hold = handle.take_logs().expect("the log queue is available");
    wait_for_stats(&handle, "overflow", Duration::from_secs(8), |stats| {
        stats.dropped_overflow > 0
    })
    .await;

    let report = shutdown_bounded(&mut handle).await;
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert_process_gone(pid).await;
    assert_readers_ended(&handle.log_stats());
    drop(hold);
}
