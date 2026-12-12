//! Engine-server integration with real supervised worker processes.
//!
//! Every test below starts the same `RunningEngine` the binary uses and spawns
//! `worker_fixture.py` as a real operating-system child. The fixture is the one
//! the supervisor suite already uses; nothing here mocks process creation,
//! handshakes, heartbeats, stopping or reaping.
//!
//! E-15 (existing `real_process`) and E-16 (A/B/C/D suites) live in their own
//! binaries. E-08's `StopFailed` mapping has no real injection point in this
//! configuration (D-41); the mapping itself is covered by
//! `crate::workers::tests::stop_failed_keeps_its_diagnostic`.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

use std::fs;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Command as StdCommand, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use quant_engine::config::Config;
use quant_engine::health::Health;
use quant_engine_server::runtime::RunningEngine;
use tokio::time::{sleep, timeout};

const START_TIMEOUT: Duration = Duration::from_secs(15);
const STOP_TIMEOUT: Duration = Duration::from_secs(15);

fn fixture_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../worker-supervisor/tests/fixtures/worker_fixture.py")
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

struct Scratch {
    directory: PathBuf,
}

impl Scratch {
    fn new(label: &str) -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let directory = std::env::temp_dir().join(format!(
            "quant-engine-worker-{}-{}-{}",
            std::process::id(),
            label,
            NEXT.fetch_add(1, Ordering::SeqCst)
        ));
        fs::create_dir_all(&directory).expect("create a temporary directory");
        Self { directory }
    }

    fn pid_file(&self, name: &str) -> PathBuf {
        self.directory.join(format!("{name}.pid"))
    }
}

/// One worker entry rendered into the engine configuration.
struct WorkerSpec {
    name: String,
    mode: String,
    extra: Vec<String>,
    heartbeat_timeout_ms: u64,
    grace_shutdown_ms: u64,
    grace_terminate_ms: u64,
}

impl WorkerSpec {
    fn simple(name: &str, mode: &str) -> Self {
        Self {
            name: name.to_owned(),
            mode: mode.to_owned(),
            extra: Vec::new(),
            heartbeat_timeout_ms: 2_000,
            grace_shutdown_ms: 500,
            grace_terminate_ms: 500,
        }
    }

    fn toml(&self, scratch: &Scratch) -> String {
        let fixture = fixture_path();
        let output = scratch.pid_file(&self.name);
        let mut args = vec![
            literal(&fixture.display().to_string()),
            literal(&self.mode),
            literal(&output.display().to_string()),
        ];
        args.extend(self.extra.iter().map(|value| literal(value)));
        format!(
            "[[workers]]\n\
             name = {name}\n\
             enabled = true\n\
             command = {command}\n\
             args = [{args}]\n\
             start_timeout_ms = 5000\n\
             heartbeat_interval_ms = 100\n\
             heartbeat_timeout_ms = {heartbeat}\n\
             grace_shutdown_ms = {grace_shutdown}\n\
             grace_terminate_ms = {grace_terminate}\n",
            name = literal(&self.name),
            command = literal(&python_program().display().to_string()),
            args = args.join(", "),
            heartbeat = self.heartbeat_timeout_ms,
            grace_shutdown = self.grace_shutdown_ms,
            grace_terminate = self.grace_terminate_ms,
        )
    }
}

fn literal(value: &str) -> String {
    let escaped = value.replace('\\', "\\\\").replace('"', "\\\"");
    format!("\"{escaped}\"")
}

fn free_port() -> u16 {
    let listener = TcpListener::bind("127.0.0.1:0").expect("bind an ephemeral port");
    listener.local_addr().expect("local_addr").port()
}

fn engine_toml(workers: &[WorkerSpec], scratch: &Scratch) -> String {
    engine_toml_with_websocket(workers, scratch, false, "127.0.0.1")
}

fn engine_toml_with_websocket(
    workers: &[WorkerSpec],
    scratch: &Scratch,
    websocket_enabled: bool,
    websocket_host: &str,
) -> String {
    let grpc_port = free_port();
    let mut ws_port = free_port();
    while ws_port == grpc_port {
        ws_port = free_port();
    }
    let mut text = format!(
        r#"mode = "core"

[server]
host = "127.0.0.1"
port = {grpc_port}
allowed_origins = []
max_message_bytes = 4194304

[websocket]
enabled = {websocket_enabled}
host = {websocket_host}
port = {ws_port}
path = "/ws"
allowed_origins = []
max_frame_bytes = 4194304
event_buffer = 64
journal_capacity = 64
heartbeat_ms = 5000

[logging]
level = "warn"
json = false

[safety]
live_trading_enabled = false
read_only_account = true

[tls]
enabled = false
cert_path = ""
key_path = ""

"#,
        websocket_enabled = websocket_enabled,
        websocket_host = literal(websocket_host),
        ws_port = ws_port,
        grpc_port = grpc_port,
    );
    for worker in workers {
        text.push_str(&worker.toml(scratch));
        text.push('\n');
    }
    text
}

async fn start_engine_from_raw(raw: &str) -> RunningEngine {
    let config = Config::from_toml_str(raw).unwrap_or_else(|error| {
        panic!("generated configuration must validate: {error}; raw={raw}")
    });
    timeout(START_TIMEOUT, RunningEngine::start(&config))
        .await
        .expect("engine startup is bounded")
        .expect("engine startup must succeed")
}

async fn start_engine(workers: &[WorkerSpec], scratch: &Scratch) -> RunningEngine {
    start_engine_from_raw(&engine_toml(workers, scratch)).await
}

async fn start_error_from_raw(raw: &str) -> String {
    let config = Config::from_toml_str(raw).expect("generated configuration must validate");
    match timeout(START_TIMEOUT, RunningEngine::start(&config)).await {
        Ok(Err(error)) => format!("{error:#}"),
        Ok(Ok(_engine)) => panic!("engine startup must fail"),
        Err(_) => panic!("engine startup is bounded"),
    }
}

async fn start_error(workers: &[WorkerSpec], scratch: &Scratch) -> String {
    start_error_from_raw(&engine_toml(workers, scratch)).await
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
    let deadline = Instant::now() + Duration::from_secs(8);
    while Instant::now() < deadline {
        if !process_alive(pid) {
            return;
        }
        sleep(Duration::from_millis(30)).await;
    }
    panic!("worker process {pid} was not reaped");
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

fn component(engine: &RunningEngine, name: &str) -> (Health, String) {
    engine
        .health()
        .components()
        .into_iter()
        .find(|report| report.component == name)
        .map(|report| (report.health, report.detail.clone()))
        .unwrap_or_else(|| panic!("health has no component {name}"))
}

async fn wait_for_health(
    engine: &RunningEngine,
    name: &str,
    label: &str,
    check: impl Fn(Health, &str) -> bool,
) -> (Health, String) {
    let deadline = Instant::now() + Duration::from_secs(8);
    loop {
        let (health, detail) = component(engine, name);
        if check(health, &detail) {
            return (health, detail);
        }
        assert!(
            Instant::now() < deadline,
            "health for {name} did not become {label}; last was {health:?} {detail:?}"
        );
        sleep(Duration::from_millis(20)).await;
    }
}

#[tokio::test]
async fn e01_engine_starts_and_waits_for_worker_ready() {
    let scratch = Scratch::new("e01");
    let worker = WorkerSpec::simple("python-runtime", "heartbeat");
    let engine = start_engine(&[worker], &scratch).await;

    assert_eq!(engine.worker_count(), 1);
    let pid = engine.worker_pids()[0];
    let (health, detail) = component(&engine, "python-runtime");
    assert_eq!(health, Health::Serving, "detail: {detail}");
    assert!(detail.contains("ready"), "detail: {detail}");
    assert_eq!(engine.health().overall(), Health::Serving);

    // The listener started by this harness is really accepting, not just bound.
    let addr = engine.addr();
    timeout(Duration::from_secs(5), tokio::net::TcpStream::connect(addr))
        .await
        .expect("gRPC listener accepts")
        .expect("connect to the gRPC listener");

    let mut engine = engine;
    let report = engine.shutdown().await;
    assert!(report.workers.all_stopped(), "report: {:?}", report.workers);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e02_worker_start_failure_is_an_explicit_startup_error() {
    let scratch = Scratch::new("e02");
    let worker = WorkerSpec::simple("python-runtime", "silent");
    let error = start_error(&[worker], &scratch).await;
    assert!(
        error.contains("handshake timed out") || error.contains("did not send hello"),
        "unexpected startup error: {error}"
    );
    assert!(
        error.contains("python-runtime"),
        "the failing worker must be named: {error}"
    );
    // The failed worker wrote its pid before hanging; startup must not leave it.
    let pid = read_pid(&scratch.pid_file("python-runtime"));
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e03_malformed_handshake_never_reports_ready() {
    let scratch = Scratch::new("e03");
    let worker = WorkerSpec::simple("python-runtime", "malformed");
    let error = start_error(&[worker], &scratch).await;
    assert!(
        error.contains("protocol error"),
        "unexpected startup error: {error}"
    );
    let pid = read_pid(&scratch.pid_file("python-runtime"));
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e04_workers_already_started_are_cleaned_up_on_partial_failure() {
    let scratch = Scratch::new("e04");
    let healthy = WorkerSpec::simple("alpha-hello", "heartbeat");
    let broken = WorkerSpec::simple("beta-silent", "silent");
    let error = start_error(&[healthy, broken], &scratch).await;
    assert!(error.contains("beta-silent"), "unexpected error: {error}");
    assert!(
        error.contains("previously started worker"),
        "cleanup must be reported: {error}"
    );
    // Both the worker that failed and the one that had already reached Ready
    // must be gone; a reported cleanup count alone is not evidence.
    for component in ["alpha-hello", "beta-silent"] {
        let pid = read_pid(&scratch.pid_file(component));
        assert_process_gone(pid).await;
    }
}

#[tokio::test]
async fn e05_healthy_heartbeat_reports_serving() {
    let scratch = Scratch::new("e05");
    let worker = WorkerSpec::simple("python-runtime", "heartbeat");
    let mut engine = start_engine(&[worker], &scratch).await;

    let pid = engine.worker_pids()[0];
    sleep(Duration::from_millis(250)).await;
    let (health, detail) = wait_for_health(&engine, "python-runtime", "serving", |health, _| {
        health == Health::Serving
    })
    .await;
    assert_eq!(health, Health::Serving, "detail: {detail}");

    let report = engine.shutdown().await;
    assert!(report.workers.all_stopped(), "report: {:?}", report.workers);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e06_missing_heartbeat_reports_degraded_not_ready() {
    let scratch = Scratch::new("e06");
    let mut worker = WorkerSpec::simple("python-runtime", "heartbeat");
    worker.extra = vec!["2".to_owned(), "700".to_owned()];
    worker.heartbeat_timeout_ms = 200;
    let mut engine = start_engine(&[worker], &scratch).await;

    let pid = engine.worker_pids()[0];
    let (health, detail) =
        wait_for_health(&engine, "python-runtime", "degraded", |health, detail| {
            health != Health::Serving && detail.contains("no heartbeat")
        })
        .await;
    assert_eq!(health, Health::Degraded, "detail: {detail}");
    assert_eq!(engine.health().overall(), Health::Degraded);

    let report = engine.shutdown().await;
    assert!(report.workers.all_stopped(), "report: {:?}", report.workers);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e07_natural_exit_is_not_reported_healthy() {
    let scratch = Scratch::new("e07");
    let mut worker = WorkerSpec::simple("python-runtime", "exit-after");
    worker.extra = vec!["300".to_owned(), "0".to_owned()];
    let mut engine = start_engine(&[worker], &scratch).await;

    let pid = engine.worker_pids()[0];
    let (health, detail) = wait_for_health(&engine, "python-runtime", "down", |health, detail| {
        health == Health::Down && detail.contains("exited")
    })
    .await;
    assert_eq!(health, Health::Down, "detail: {detail}");
    assert_eq!(engine.health().overall(), Health::Down);
    assert_process_gone(pid).await;

    let report = engine.shutdown().await;
    // A child that died on its own is not "stopped by the operator"; the report
    // must keep that distinction rather than claim a clean stop.
    assert_eq!(report.workers.entries.len(), 1);
    assert!(!report.workers.entries[0].timed_out);
}

#[tokio::test]
async fn e09_graceful_shutdown_stops_and_reaps_the_worker() {
    let scratch = Scratch::new("e09");
    let mut worker = WorkerSpec::simple("python-runtime", "heartbeat");
    worker.grace_shutdown_ms = 1_000;
    worker.grace_terminate_ms = 1_000;
    let mut engine = start_engine(&[worker], &scratch).await;

    let pid = engine.worker_pids()[0];
    let report = timeout(STOP_TIMEOUT, engine.shutdown())
        .await
        .expect("shutdown is bounded");
    let entry = &report.workers.entries[0];
    assert!(entry.report.as_ref().is_some_and(|report| report.stopped()));
    assert!(!entry.timed_out, "entry: {entry:?}");
    assert!(!entry.report.as_ref().expect("report").forced);
    assert!(report.workers.all_stopped());
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e10_worker_ignoring_graceful_stop_is_force_terminated() {
    let scratch = Scratch::new("e10");
    let mut worker = WorkerSpec::simple("python-runtime", "ignore-stop");
    worker.grace_shutdown_ms = 100;
    worker.grace_terminate_ms = 100;
    let mut engine = start_engine(&[worker], &scratch).await;

    let pid = engine.worker_pids()[0];
    let report = timeout(STOP_TIMEOUT, engine.shutdown())
        .await
        .expect("shutdown is bounded");
    let entry = &report.workers.entries[0];
    let stop = entry.report.as_ref().expect("a real stop report");
    assert!(stop.stopped(), "stop: {stop:?}");
    assert!(stop.forced, "the fixture ignores the stop request");
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e11_one_slow_worker_does_not_block_the_others_cleanup() {
    let scratch = Scratch::new("e11");
    let mut slow = WorkerSpec::simple("alpha-slow", "ignore-stop");
    slow.grace_shutdown_ms = 100;
    slow.grace_terminate_ms = 100;
    let mut quick = WorkerSpec::simple("beta-quick", "heartbeat");
    quick.grace_shutdown_ms = 100;
    quick.grace_terminate_ms = 100;

    let mut engine = start_engine(&[slow, quick], &scratch).await;
    let pids = engine.worker_pids();

    let report = timeout(STOP_TIMEOUT, engine.shutdown())
        .await
        .expect("shutdown is bounded");
    assert_eq!(report.workers.entries.len(), 2);
    for entry in &report.workers.entries {
        assert!(
            entry.report.as_ref().is_some_and(|report| report.stopped()),
            "worker {} was not stopped: {entry:?}",
            entry.component
        );
    }
    let slow_entry = report
        .workers
        .entries
        .iter()
        .find(|entry| entry.component == "alpha-slow")
        .expect("slow worker entry");
    assert!(slow_entry.report.as_ref().expect("report").forced);
    for pid in pids {
        assert_process_gone(pid).await;
    }
}

#[tokio::test]
async fn e12_cancelled_shutdown_does_not_abandon_the_worker() {
    let scratch = Scratch::new("e12");
    let mut worker = WorkerSpec::simple("python-runtime", "ignore-stop");
    worker.grace_shutdown_ms = 1_000;
    worker.grace_terminate_ms = 1_000;
    let mut engine = start_engine(&[worker], &scratch).await;
    let pid = engine.worker_pids()[0];

    // Cancelling the caller's shutdown future must not leave the child owned by
    // a dead stack frame. Dropping RunningEngine can only request a stop; the
    // supervisor's own OS thread must still finish the reap.
    let cancelled = timeout(Duration::from_millis(1), engine.shutdown()).await;
    assert!(cancelled.is_err(), "a 1ms shutdown cannot have finished");
    drop(engine);

    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e13_repeated_shutdown_is_idempotent() {
    let scratch = Scratch::new("e13");
    let worker = WorkerSpec::simple("python-runtime", "heartbeat");
    let mut engine = start_engine(&[worker], &scratch).await;
    let pid = engine.worker_pids()[0];

    let first = engine.shutdown().await;
    assert!(first.workers.all_stopped());
    let second = engine.shutdown().await;
    assert_eq!(first.workers.entries.len(), second.workers.entries.len());
    assert_eq!(first.elapsed, second.elapsed);
    assert_eq!(
        first.workers.entries[0]
            .report
            .as_ref()
            .map(|r| r.stopped()),
        second.workers.entries[0]
            .report
            .as_ref()
            .map(|r| r.stopped())
    );
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e14_expired_deadline_reports_timeout_not_stopped() {
    let scratch = Scratch::new("e14");
    let mut worker = WorkerSpec::simple("python-runtime", "ignore-stop");
    worker.grace_shutdown_ms = 1_000;
    worker.grace_terminate_ms = 1_000;
    let mut engine = start_engine(&[worker], &scratch).await;
    let pid = engine.worker_pids()[0];

    let report = engine
        .shutdown_with_deadline(Some(Duration::from_millis(1)))
        .await;
    assert_eq!(report.workers.entries.len(), 1);
    let entry = &report.workers.entries[0];
    assert!(entry.timed_out, "entry: {entry:?}");
    assert!(entry.report.is_none(), "a timeout is not a stop report");
    assert!(report.workers.any_failed());
    assert!(!report.workers.all_stopped());
    assert!(
        process_alive(pid),
        "a 1ms deadline must not have stopped the child yet"
    );

    drop(engine);
    assert_process_gone(pid).await;
}

#[tokio::test]
async fn e17_invalid_websocket_address_is_rejected_before_any_worker_spawns() {
    let scratch = Scratch::new("e17");
    let worker = WorkerSpec::simple("python-runtime", "heartbeat");
    // localhost:port is a valid loopback host for configuration validation but
    // is not a SocketAddr. Startup must reject it before spawning a child.
    let raw = engine_toml_with_websocket(&[worker], &scratch, true, "localhost");
    let error = start_error_from_raw(&raw).await;

    assert!(
        error.contains("invalid websocket bind address"),
        "unexpected startup error: {error}"
    );
    assert!(
        error.contains("localhost"),
        "error must name the address: {error}"
    );
    assert!(
        !scratch.pid_file("python-runtime").exists(),
        "no worker may have been spawned for an invalid WebSocket address"
    );
    sleep(Duration::from_millis(200)).await;
    assert!(
        !scratch.pid_file("python-runtime").exists(),
        "a rejected startup must not spawn a worker later"
    );
}

#[tokio::test]
async fn e18_websocket_and_worker_start_and_stop_together() {
    let scratch = Scratch::new("e18");
    let worker = WorkerSpec::simple("python-runtime", "heartbeat");
    let raw = engine_toml_with_websocket(&[worker], &scratch, true, "127.0.0.1");
    let mut engine = start_engine_from_raw(&raw).await;

    let push_addr = engine.push_addr().expect("WebSocket listener is bound");
    let pid = engine.worker_pids()[0];
    assert_eq!(engine.worker_count(), 1);
    timeout(
        Duration::from_secs(5),
        tokio::net::TcpStream::connect(push_addr),
    )
    .await
    .expect("WebSocket listener accepts")
    .expect("connect to the WebSocket listener");

    let report = engine.shutdown().await;
    assert!(report.push_stopped, "report: {report:?}");
    assert!(report.workers.all_stopped(), "report: {:?}", report.workers);
    assert!(report.clean(), "report: {report:?}");
    assert_process_gone(pid).await;
}
