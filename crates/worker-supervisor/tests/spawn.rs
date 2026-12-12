//! Real-process tests for the minimal worker spawn path.
//!
//! A-01 and A-06 through A-11 create an actual operating-system child running
//! tests/fixtures/worker_fixture.py; none of them substitutes a mock for
//! process creation. Every test that can block has a hard timeout in the
//! supervisor or in its own poll loop.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command as StdCommand, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use quant_engine::config::workers::{RestartConfig, WorkerConfig};
use quant_worker_supervisor::{SpawnError, SpawnSpec, spawn};

fn temp_dir(label: &str) -> PathBuf {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let directory = std::env::temp_dir().join(format!(
        "quant-worker-supervisor-{}-{}-{}",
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

fn worker_config(
    program: &Path,
    args: Vec<String>,
    cwd: &Path,
    start_timeout_ms: u64,
) -> WorkerConfig {
    WorkerConfig {
        name: "python-runtime".to_owned(),
        enabled: true,
        command: program.display().to_string(),
        args,
        cwd: Some(cwd.to_path_buf()),
        env: BTreeMap::new(),
        start_timeout_ms,
        heartbeat_interval_ms: 1_000,
        heartbeat_timeout_ms: 3_000,
        grace_shutdown_ms: 5_000,
        grace_terminate_ms: 2_000,
        restart: RestartConfig::default(),
    }
}

fn fixture_config(mode: &str, output: &Path, timeout_ms: u64) -> WorkerConfig {
    let fixture = fixture_path();
    let directory = fixture.parent().expect("fixture directory");
    worker_config(
        &python_program(),
        vec![
            fixture_path().display().to_string(),
            mode.to_owned(),
            output.display().to_string(),
        ],
        directory,
        timeout_ms,
    )
}

async fn spawn_error(spec: &SpawnSpec) -> SpawnError {
    match spawn(spec).await {
        Ok(worker) => {
            let _ = worker.kill_and_wait().await;
            panic!("expected the spawn to fail");
        }
        Err(error) => error,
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
        std::thread::sleep(Duration::from_millis(50));
    }
}

fn assert_process_gone(pid: u32) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if !process_alive(pid) {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("fixture process {pid} was not reaped");
}

#[cfg(windows)]
fn process_alive(pid: u32) -> bool {
    let filter = format!("PID eq {pid}");
    match StdCommand::new("tasklist")
        .args(["/FI", &filter, "/NH"])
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

#[tokio::test]
async fn a01_a_real_child_starts_and_completes_the_hello_handshake() {
    let directory = temp_dir("a01");
    let config = fixture_config("hello", &directory.join("unused"), 5_000);
    let spec = SpawnSpec::from_config(&config).expect("build a spawn spec");

    let worker = spawn(&spec).await.expect("spawn the fixture");
    let pid = worker.pid();
    assert!(pid > 0, "the OS pid must be reported");
    assert_eq!(worker.hello().protocol, 1);
    assert_eq!(worker.hello().worker.as_deref(), Some("fixture"));

    let _ = worker.kill_and_wait().await;
    assert_process_gone(pid);
}

#[test]
fn a02_a_missing_executable_is_a_typed_error_without_a_child() {
    let directory = temp_dir("a02");
    let config = worker_config(
        Path::new("quant-no-such-worker-binary"),
        Vec::new(),
        &directory,
        5_000,
    );
    let error = SpawnSpec::from_config(&config).expect_err("must not resolve");
    assert!(
        matches!(error, SpawnError::ExecutableNotFound { .. }),
        "{error}"
    );
}

#[cfg(windows)]
#[tokio::test]
async fn a03_a_non_executable_file_is_refused_by_the_os() {
    let directory = temp_dir("a03");
    let program = directory.join("not-a-windows-program.bin");
    fs::write(&program, b"not a PE image").expect("write a non-executable file");
    let config = worker_config(&program, Vec::new(), &directory, 5_000);
    let spec = SpawnSpec::from_config(&config).expect("build a spawn spec");
    let error = spawn_error(&spec).await;
    assert!(
        matches!(
            error,
            SpawnError::InvalidExecutable { .. }
                | SpawnError::PermissionDenied { .. }
                | SpawnError::SpawnFailed { .. }
        ),
        "{error}"
    );
}

#[cfg(unix)]
#[tokio::test]
async fn a03_a_non_executable_file_is_refused_by_the_os() {
    use std::os::unix::fs::PermissionsExt;

    let directory = temp_dir("a03");
    let program = directory.join("not-an-executable.bin");
    fs::write(&program, b"not an executable").expect("write a non-executable file");
    fs::set_permissions(&program, fs::Permissions::from_mode(0o644))
        .expect("remove execute permission");
    let config = worker_config(&program, Vec::new(), &directory, 5_000);
    let spec = SpawnSpec::from_config(&config).expect("build a spawn spec");
    let error = spawn_error(&spec).await;
    assert!(
        matches!(
            error,
            SpawnError::InvalidExecutable { .. }
                | SpawnError::PermissionDenied { .. }
                | SpawnError::SpawnFailed { .. }
        ),
        "{error}"
    );
}

#[test]
fn a04_a_missing_working_directory_is_refused_before_spawn() {
    let directory = temp_dir("a04");
    let missing = directory.join("missing-subdirectory");
    let config = worker_config(&python_program(), Vec::new(), &missing, 5_000);
    let error = SpawnSpec::from_config(&config).expect_err("must reject the cwd");
    assert!(
        matches!(error, SpawnError::InvalidWorkingDirectory { .. }),
        "{error}"
    );
}

#[test]
fn a05_a_file_working_directory_is_refused_before_spawn() {
    let directory = temp_dir("a05");
    let file = directory.join("not-a-directory");
    fs::write(&file, b"x").expect("write a file");
    let config = worker_config(&python_program(), Vec::new(), &file, 5_000);
    let error = SpawnSpec::from_config(&config).expect_err("must reject the cwd");
    assert!(
        matches!(error, SpawnError::InvalidWorkingDirectory { .. }),
        "{error}"
    );
}

#[tokio::test]
async fn a06_a_silent_child_times_out_and_is_reaped() {
    let directory = temp_dir("a06");
    let pidfile = directory.join("pid");
    let spec = SpawnSpec::from_config(&fixture_config("silent", &pidfile, 1_000))
        .expect("build a spawn spec");
    let started = Instant::now();
    let error = spawn_error(&spec).await;
    assert!(
        matches!(error, SpawnError::HandshakeTimeout { .. }),
        "{error}"
    );
    assert!(started.elapsed() >= Duration::from_millis(900));
    assert_process_gone(read_pid(&pidfile));
}

#[tokio::test]
async fn a07_malformed_json_is_a_protocol_error_and_is_reaped() {
    let directory = temp_dir("a07");
    let pidfile = directory.join("pid");
    let spec = SpawnSpec::from_config(&fixture_config("malformed", &pidfile, 5_000))
        .expect("build a spawn spec");
    let error = spawn_error(&spec).await;
    assert!(matches!(error, SpawnError::ProtocolError { .. }), "{error}");
    assert_process_gone(read_pid(&pidfile));
}

#[tokio::test]
async fn a08_a_non_hello_type_is_a_protocol_error_and_is_reaped() {
    let directory = temp_dir("a08");
    let pidfile = directory.join("pid");
    let spec = SpawnSpec::from_config(&fixture_config("wrong_type", &pidfile, 5_000))
        .expect("build a spawn spec");
    let error = spawn_error(&spec).await;
    assert!(matches!(error, SpawnError::ProtocolError { .. }), "{error}");
    assert_process_gone(read_pid(&pidfile));
}

#[tokio::test]
async fn a09_an_unsupported_protocol_is_a_protocol_error_and_is_reaped() {
    let directory = temp_dir("a09");
    let pidfile = directory.join("pid");
    let spec = SpawnSpec::from_config(&fixture_config("wrong_protocol", &pidfile, 5_000))
        .expect("build a spawn spec");
    let error = spawn_error(&spec).await;
    assert!(matches!(error, SpawnError::ProtocolError { .. }), "{error}");
    assert_process_gone(read_pid(&pidfile));
}

#[test]
fn a10_parent_environment_is_not_inherited() {
    if std::env::var_os("QUANT_A10_CHILD").is_some() {
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .expect("build a runtime");
        runtime.block_on(a10_body());
        println!("A10_CHILD_PASS");
        return;
    }

    // Run this same test in a child test binary with a secret in its
    // environment. The worker fixture is started by that child, so the file it
    // writes proves what crossed the spawn boundary.
    let executable = std::env::current_exe().expect("test binary path");
    let output = StdCommand::new(executable)
        .arg("a10_parent_environment_is_not_inherited")
        .arg("--exact")
        .arg("--nocapture")
        .env("QUANT_A10_CHILD", "1")
        .env("QUANT_TEST_PARENT_SECRET", "correct horse battery staple")
        .output()
        .expect("run the child test binary");
    assert!(
        output.status.success(),
        "child test failed: status {}\nstdout:\n{}\nstderr:\n{}",
        output.status,
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(
        String::from_utf8_lossy(&output.stdout).contains("A10_CHILD_PASS"),
        "child test did not complete"
    );
}

async fn a10_body() {
    let directory = temp_dir("a10");
    let environment_file = directory.join("environment.json");
    let spec = SpawnSpec::from_config(&fixture_config("env", &environment_file, 5_000))
        .expect("build a spawn spec");
    let worker = spawn(&spec).await.expect("spawn the fixture");
    let _ = worker.kill_and_wait().await;
    let environment: BTreeMap<String, String> = serde_json::from_str(
        &fs::read_to_string(&environment_file).expect("fixture wrote its environment"),
    )
    .expect("environment json");

    assert!(
        !environment.contains_key("QUANT_TEST_PARENT_SECRET"),
        "a parent secret must not cross env_clear"
    );
    assert!(
        !environment.contains_key("QUANT_A10_CHILD"),
        "the test marker must not cross env_clear"
    );
    assert!(
        environment.contains_key("PATH"),
        "the allowlist must keep PATH"
    );
}

#[tokio::test]
async fn a11_shell_metacharacter_arguments_are_passed_verbatim() {
    let directory = temp_dir("a11");
    let arguments_file = directory.join("arguments.json");
    let expected = vec![
        "a b".to_owned(),
        "&".to_owned(),
        "|".to_owned(),
        "; rm -rf /".to_owned(),
        "$HOME".to_owned(),
    ];
    let mut config = fixture_config("args", &arguments_file, 5_000);
    config.args.extend(expected.clone());
    let spec = SpawnSpec::from_config(&config).expect("build a spawn spec");
    let worker = spawn(&spec).await.expect("spawn the fixture");
    let _ = worker.kill_and_wait().await;

    let written: Vec<String> = serde_json::from_str(
        &fs::read_to_string(&arguments_file).expect("fixture wrote its arguments"),
    )
    .expect("arguments json");
    assert_eq!(written, expected, "arguments must not be shell-interpreted");
}

#[cfg(windows)]
#[test]
fn a12_a_windows_batch_file_is_refused_before_spawn() {
    let directory = temp_dir("a12");
    for extension in ["cmd", "bat"] {
        let program = directory.join(format!("worker.{extension}"));
        fs::write(&program, b"@echo off\r\nexit /b 0\r\n").expect("write a batch file");
        let config = worker_config(&program, Vec::new(), &directory, 5_000);
        let error = SpawnSpec::from_config(&config).expect_err("a batch file must be refused");
        assert!(
            matches!(error, SpawnError::UnsupportedExecutableFormat { .. }),
            "{error}"
        );
    }
}
