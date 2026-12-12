//! D-40: supervisor lifetime must not depend on the caller's Tokio runtime.
//!
//! Every test below starts a real fixture process and then destroys the runtime
//! that called WorkerHandle::start. A dedicated supervisor thread owns the
//! Child and its own runtime, so cancellation of the caller's runtime must not
//! orphan the process.
//!
//! All waits are bounded. "Gone" is proven with the operating system's process
//! table, not with an internal state flag.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command as StdCommand, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use quant_engine::config::workers::{RestartConfig, WorkerConfig};
use quant_worker_supervisor::{StopReport, WorkerHandle, WorkerState};
use tokio::runtime::Runtime;
use tokio::sync::Mutex;
use tokio::time::{sleep, timeout};

const HARD_TEST_TIMEOUT: Duration = Duration::from_secs(10);

fn temp_dir(label: &str) -> PathBuf {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let directory = std::env::temp_dir().join(format!(
        "quant-worker-runtime-{}-{}-{}",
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

fn config(mode: &str, pidfile: &Path, extra: &[&str], grace_shutdown_ms: u64) -> WorkerConfig {
    let fixture = fixture_path();
    let directory = fixture.parent().expect("fixture directory");
    let mut args = vec![
        fixture.display().to_string(),
        mode.to_owned(),
        pidfile.display().to_string(),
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
        heartbeat_timeout_ms: 2_000,
        grace_shutdown_ms,
        grace_terminate_ms: 1_000,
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

fn wait_until_gone(pid: u32) {
    let deadline = Instant::now() + Duration::from_secs(8);
    while Instant::now() < deadline {
        if !process_alive(pid) {
            return;
        }
        std::thread::sleep(Duration::from_millis(30));
    }
    panic!("fixture process {pid} survived the destroyed caller runtime");
}

fn runtime() -> Runtime {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("build a caller runtime")
}

fn start(rt: &Runtime, worker: &WorkerConfig) -> WorkerHandle {
    rt.block_on(WorkerHandle::start(worker))
        .expect("start fixture")
}

fn assert_stopped(report: &StopReport) {
    assert_eq!(report.state, WorkerState::Stopped, "{report:?}");
    assert!(report.failure.is_none(), "{report:?}");
}

#[test]
fn d40_01_normal_shutdown_then_runtime_destroyed() {
    let directory = temp_dir("d40-01");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["0", "0"], 1_000);
    let rt = runtime();
    let mut handle = start(&rt, &worker);
    let pid = read_pid(&pidfile);
    let report = rt.block_on(handle.shutdown());
    assert_stopped(&report);
    drop(rt);
    wait_until_gone(pid);
}

#[test]
fn d40_02_shutdown_in_progress_when_runtime_is_destroyed() {
    let directory = temp_dir("d40-02");
    let pidfile = directory.join("pid");
    let worker = config("ignore-stop", &pidfile, &[], 300);
    let rt = runtime();
    let handle = start(&rt, &worker);
    let pid = read_pid(&pidfile);
    let _task = rt.spawn(async move {
        let mut handle = handle;
        handle.shutdown().await
    });
    std::thread::sleep(Duration::from_millis(30));
    drop(rt);
    wait_until_gone(pid);
}

#[test]
fn d40_03_handle_dropped_while_runtime_stays_alive() {
    let directory = temp_dir("d40-03");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["0", "0"], 1_000);
    let rt = runtime();
    let handle = start(&rt, &worker);
    let pid = read_pid(&pidfile);
    drop(handle);
    wait_until_gone(pid);
    drop(rt);
}

#[test]
fn d40_04_handle_dropped_then_runtime_destroyed() {
    let directory = temp_dir("d40-04");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["0", "0"], 1_000);
    let rt = runtime();
    let handle = start(&rt, &worker);
    let pid = read_pid(&pidfile);
    drop(handle);
    drop(rt);
    wait_until_gone(pid);
}

#[test]
fn d40_05_cancelled_shutdown_observer_then_runtime_destroyed() {
    let directory = temp_dir("d40-05");
    let pidfile = directory.join("pid");
    let worker = config("ignore-stop", &pidfile, &[], 300);
    let rt = runtime();
    let mut handle = start(&rt, &worker);
    let pid = read_pid(&pidfile);
    let cancelled =
        rt.block_on(async { timeout(Duration::from_millis(5), handle.shutdown()).await });
    assert!(cancelled.is_err(), "the observer must be cancelled");
    drop(rt);
    wait_until_gone(pid);
    drop(handle);
}

#[test]
fn d40_06_multiple_shutdown_requests_share_one_outcome() {
    let directory = temp_dir("d40-06");
    let pidfile = directory.join("pid");
    let worker = config("heartbeat", &pidfile, &["0", "0"], 1_000);
    let rt = runtime();
    let handle = Arc::new(Mutex::new(start(&rt, &worker)));
    let pid = read_pid(&pidfile);
    let first = handle.clone();
    let second = handle.clone();
    let (a, b) = rt.block_on(async {
        tokio::join!(
            async move { timeout(HARD_TEST_TIMEOUT, first.lock().await.shutdown()).await },
            async move { timeout(HARD_TEST_TIMEOUT, second.lock().await.shutdown()).await },
        )
    });
    let a = a.expect("first shutdown is bounded");
    let b = b.expect("second shutdown is bounded");
    assert_eq!(a, b);
    assert_stopped(&b);
    drop(rt);
    wait_until_gone(pid);
}

#[test]
fn d40_07_natural_exit_then_runtime_destroyed() {
    let directory = temp_dir("d40-07");
    let worker = config("exit-after", &directory.join("none"), &["30", "0"], 1_000);
    let rt = runtime();
    let handle = start(&rt, &worker);
    let pid = handle.pid();
    rt.block_on(async {
        let deadline = Instant::now() + Duration::from_secs(5);
        while !matches!(handle.current_state(), WorkerState::Exited { .. }) {
            assert!(Instant::now() < deadline, "fixture did not exit");
            sleep(Duration::from_millis(10)).await;
        }
    });
    assert!(matches!(
        handle.current_state(),
        WorkerState::Exited { code: Some(0), .. }
    ));
    drop(rt);
    wait_until_gone(pid);
    assert!(matches!(
        handle.current_state(),
        WorkerState::Exited { code: Some(0), .. }
    ));
}

#[test]
fn d40_08_forced_termination_outlives_runtime_destroyed() {
    let directory = temp_dir("d40-08");
    let pidfile = directory.join("pid");
    let worker = config("ignore-stop", &pidfile, &[], 50);
    let rt = runtime();
    let mut handle = start(&rt, &worker);
    let pid = read_pid(&pidfile);
    // Move the handle into a task so destroying the runtime cancels the
    // observer while the supervisor thread is inside forced termination.
    let _task = rt.spawn(async move {
        let _ = handle.shutdown().await;
    });
    std::thread::sleep(Duration::from_millis(100));
    drop(rt);
    wait_until_gone(pid);
}
