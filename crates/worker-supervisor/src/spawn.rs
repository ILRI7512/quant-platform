//! Minimal real-process start and hello handshake for one worker.
//!
//! This module deliberately stops at "the child exists and spoke protocol 1
//! hello". It does not own a restart budget, a heartbeat loop, a stderr drain
//! or a shutdown state machine; those arrive in M3.4-B/C. What it does own is
//! every failure path between a configured command and a live, handshaken
//! child, including reaping that child when the handshake fails.
//!
//! Security properties are structural rather than advisory:
//!
//! * a command is a resolved path plus an argument vector, never a shell
//!   string;
//! * the child starts from a cleared environment with a small reviewed
//!   allowlist, plus explicit WorkerConfig.env entries;
//! * Windows batch files are refused before CreateProcess;
//! * a failed handshake kills and waits for the child instead of relying on
//!   Drop, which cannot await.

use std::collections::BTreeMap;
use std::fmt;
use std::io;
use std::path::{Path, PathBuf};
use std::process::{ExitStatus, Stdio};
use std::time::{Duration, Instant};

use serde::Deserialize;
use tokio::io::{AsyncReadExt, BufReader};
use tokio::process::{Child, ChildStderr, ChildStdin, ChildStdout, Command};

use quant_engine::config::workers::{
    WorkerConfig, is_unsupported_worker_executable, resolve_worker_command,
    worker_working_directory,
};

use crate::error::SpawnError;

/// Maximum bytes accepted for the first stdout line.
///
/// A worker that never emits a newline must not make the supervisor allocate
/// without bound before the start timeout. M3.4-C replaces this one-line cap
/// with the full bounded stdout reader.
pub const MAX_HELLO_BYTES: usize = 16 * 1024;

/// Upper bound on the configured handshake window.
///
/// The value is clamped before it reaches a timer: a configuration with an
/// absurd `start_timeout_ms` must not turn into an overflowing instant
/// arithmetic panic. One day is far beyond any real interpreter start.
pub const MAX_HANDSHAKE_TIMEOUT_MS: u64 = 24 * 60 * 60 * 1_000;

/// Which standard streams are piped to the supervisor.
///
/// A false value maps to the operating system's null device. M3.4-A always
/// uses the defaults; the fields exist so the spawn contract is explicit and
/// the later stdout/stderr work does not have to change the signature.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PipeConfig {
    /// Pipe the child's stdin.
    pub stdin: bool,
    /// Pipe the child's stdout. The hello handshake requires this.
    pub stdout: bool,
    /// Pipe the child's stderr. M3.4-A does not drain it yet.
    pub stderr: bool,
}

impl Default for PipeConfig {
    fn default() -> Self {
        Self {
            stdin: true,
            stdout: true,
            stderr: true,
        }
    }
}

/// A fully resolved, shell-free description of one process start.
#[derive(Clone)]
pub struct SpawnSpec {
    /// Absolute path to the executable.
    pub program: PathBuf,
    /// Arguments passed verbatim, one array element per argument.
    pub args: Vec<String>,
    /// Absolute directory the child starts in.
    pub working_directory: PathBuf,
    /// The complete child environment (allowlist plus explicit overrides).
    pub environment: BTreeMap<String, String>,
    /// How long to wait for the first stdout line.
    pub start_timeout_ms: u64,
    /// Which streams are piped.
    pub pipes: PipeConfig,
}

impl fmt::Debug for SpawnSpec {
    /// Renders the structure without argument or environment values.
    ///
    /// Both can carry credentials supplied through configuration; a debug log
    /// of the spec must still be safe to publish.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("SpawnSpec")
            .field("program", &self.program)
            .field("argument_count", &self.args.len())
            .field("working_directory", &self.working_directory)
            .field("environment_count", &self.environment.len())
            .field("start_timeout_ms", &self.start_timeout_ms)
            .field("pipes", &self.pipes)
            .finish()
    }
}

impl SpawnSpec {
    /// Converts a validated worker configuration into a spawn description.
    ///
    /// This repeats the checks that matter for direct process creation even
    /// though configuration loading already ran them: the supervisor is a
    /// public API, and an enabled worker with a missing cwd or a batch file
    /// must be refused here too, not only through the config loader.
    pub fn from_config(worker: &WorkerConfig) -> Result<Self, SpawnError> {
        if !worker.enabled {
            return Err(SpawnError::Disabled);
        }
        if worker.command.trim().is_empty() {
            return Err(SpawnError::InvalidExecutable {
                program: PathBuf::new(),
                reason: "command is empty".to_owned(),
            });
        }
        let resolved =
            resolve_worker_command(worker).ok_or_else(|| SpawnError::ExecutableNotFound {
                program: PathBuf::from(&worker.command),
            })?;
        if is_unsupported_worker_executable(&resolved) {
            return Err(SpawnError::UnsupportedExecutableFormat { program: resolved });
        }
        let program = absolute(&resolved)?;
        if program.is_dir() {
            return Err(SpawnError::InvalidExecutable {
                program,
                reason: "path is a directory".to_owned(),
            });
        }

        let current = std::env::current_dir().map_err(|source| SpawnError::Io {
            context: "read the engine working directory",
            source,
        })?;
        let working_directory = match worker_working_directory(worker) {
            Some(directory) => absolute(&directory)?,
            None => current,
        };
        if !working_directory.is_dir() {
            return Err(SpawnError::InvalidWorkingDirectory {
                directory: working_directory,
            });
        }

        Ok(Self {
            program,
            args: worker.args.clone(),
            working_directory,
            environment: build_environment(&worker.env),
            start_timeout_ms: worker.start_timeout_ms.clamp(1, MAX_HANDSHAKE_TIMEOUT_MS),
            pipes: PipeConfig::default(),
        })
    }
}

/// The subset of a worker's hello line that the supervisor relies on.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Hello {
    /// Protocol version; this supervisor accepts exactly 1.
    pub protocol: u16,
    /// Worker name reported by the child, if any.
    pub worker: Option<String>,
    /// Worker version reported by the child, if any.
    pub version: Option<String>,
    /// Child's own pid report, if any; the OS pid is authoritative.
    pub pid: Option<u32>,
}

/// A real child process that has completed the hello handshake.
///
/// Its stdout reader is positioned after the hello line, so the next read sees
/// the first heartbeat rather than the greeting. The child is not reaped by
/// Drop; callers must use wait or kill_and_wait.
pub struct StartedWorker {
    pid: u32,
    hello: Hello,
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
    stderr: ChildStderr,
}

impl StartedWorker {
    /// Operating-system process id.
    #[must_use]
    pub fn pid(&self) -> u32 {
        self.pid
    }

    /// The parsed hello line.
    #[must_use]
    pub fn hello(&self) -> &Hello {
        &self.hello
    }

    /// The child's stdin pipe.
    pub fn stdin(&mut self) -> &mut ChildStdin {
        &mut self.stdin
    }

    /// The child's stdout reader, positioned after the hello line.
    pub fn stdout(&mut self) -> &mut BufReader<ChildStdout> {
        &mut self.stdout
    }

    /// The child's stderr pipe. M3.4-A does not drain it yet.
    pub fn stderr(&mut self) -> &mut ChildStderr {
        &mut self.stderr
    }

    /// Waits for the child to exit and reaps it.
    pub async fn wait(&mut self) -> io::Result<ExitStatus> {
        self.child.wait().await
    }

    /// Kills the child and waits for it, reaping it deterministically.
    pub async fn kill_and_wait(mut self) -> io::Result<ExitStatus> {
        let _ = self.child.start_kill();
        self.child.wait().await
    }

    /// Hands the owned process and pipes to the lifecycle manager.
    ///
    /// Only the supervisor crate's lifecycle module may take ownership this
    /// way: it becomes the single authority that waits for or terminates the
    /// child, which is what prevents duplicate reaping.
    pub(crate) fn into_parts(
        self,
    ) -> (u32, Child, ChildStdin, BufReader<ChildStdout>, ChildStderr) {
        (self.pid, self.child, self.stdin, self.stdout, self.stderr)
    }
}

#[derive(Deserialize)]
struct HelloLine {
    #[serde(rename = "type")]
    kind: String,
    protocol: u16,
    #[serde(default)]
    worker: Option<String>,
    #[serde(default)]
    version: Option<String>,
    #[serde(default)]
    pid: Option<u32>,
}

/// Starts a real child and waits for its protocol-1 hello.
///
/// On every error after the process exists, the child is killed and waited for
/// before the error is returned. A caller never receives a half-started worker
/// it has to clean up.
pub async fn spawn(spec: &SpawnSpec) -> Result<StartedWorker, SpawnError> {
    if !spec.program.is_absolute() {
        return Err(SpawnError::InvalidExecutable {
            program: spec.program.clone(),
            reason: "the program path must be absolute; the supervisor never searches PATH again"
                .to_owned(),
        });
    }
    if is_unsupported_worker_executable(&spec.program) {
        return Err(SpawnError::UnsupportedExecutableFormat {
            program: spec.program.clone(),
        });
    }
    if spec.program.is_dir() {
        return Err(SpawnError::InvalidExecutable {
            program: spec.program.clone(),
            reason: "path is a directory".to_owned(),
        });
    }
    if !spec.working_directory.is_dir() {
        return Err(SpawnError::InvalidWorkingDirectory {
            directory: spec.working_directory.clone(),
        });
    }
    if !spec.pipes.stdout {
        return Err(SpawnError::InvalidPipeConfig {
            reason: "the hello handshake requires piped stdout".to_owned(),
        });
    }

    let mut command = Command::new(&spec.program);
    command
        .args(&spec.args)
        .current_dir(&spec.working_directory)
        .env_clear()
        .envs(&spec.environment)
        .stdin(pipe(spec.pipes.stdin))
        .stdout(pipe(spec.pipes.stdout))
        .stderr(pipe(spec.pipes.stderr))
        // Last-resort defence for a supervisor panic: dropping the Child must
        // never leave a live worker behind. The normal stop path still owns
        // kill+wait; kill_on_drop only covers the unwinding case, where no
        // async wait is possible.
        .kill_on_drop(true);

    let mut child = command
        .spawn()
        .map_err(|source| spawn_error(&spec.program, source))?;
    let pid = match child.id() {
        Some(pid) => pid,
        None => {
            terminate(&mut child).await;
            return Err(SpawnError::SpawnFailed {
                program: spec.program.clone(),
                source: io::Error::other("the child exited before its pid was read"),
            });
        }
    };

    let stdin = match child.stdin.take() {
        Some(stdin) => stdin,
        None => {
            terminate(&mut child).await;
            return Err(SpawnError::InvalidPipeConfig {
                reason: "child stdin pipe is missing".to_owned(),
            });
        }
    };
    let stdout = match child.stdout.take() {
        Some(stdout) => stdout,
        None => {
            terminate(&mut child).await;
            return Err(SpawnError::InvalidPipeConfig {
                reason: "child stdout pipe is missing".to_owned(),
            });
        }
    };
    let stderr = match child.stderr.take() {
        Some(stderr) => stderr,
        None => {
            terminate(&mut child).await;
            return Err(SpawnError::InvalidPipeConfig {
                reason: "child stderr pipe is missing".to_owned(),
            });
        }
    };

    match read_handshake(stdout, spec.start_timeout_ms).await {
        Ok((hello, stdout)) => Ok(StartedWorker {
            pid,
            hello,
            child,
            stdin,
            stdout,
            stderr,
        }),
        Err(error) => {
            terminate(&mut child).await;
            Err(error)
        }
    }
}

/// Reads the first line within the start timeout and validates protocol 1.
async fn read_handshake(
    stdout: ChildStdout,
    timeout_ms: u64,
) -> Result<(Hello, BufReader<ChildStdout>), SpawnError> {
    let timeout_ms = timeout_ms.clamp(1, MAX_HANDSHAKE_TIMEOUT_MS);
    let mut reader = BufReader::new(stdout);
    let deadline = Instant::now() + Duration::from_millis(timeout_ms);
    let mut line = Vec::new();

    loop {
        if line.len() >= MAX_HELLO_BYTES {
            return Err(SpawnError::ProtocolError {
                reason: format!("hello line exceeds {MAX_HELLO_BYTES} bytes"),
            });
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(SpawnError::HandshakeTimeout { timeout_ms });
        }
        let byte = match tokio::time::timeout(remaining, reader.read_u8()).await {
            Err(_) => return Err(SpawnError::HandshakeTimeout { timeout_ms }),
            Ok(Err(source)) => {
                return Err(SpawnError::Io {
                    context: "read the worker hello line",
                    source,
                });
            }
            Ok(Ok(0)) => {
                return Err(SpawnError::ProtocolError {
                    reason: "stdout closed before hello".to_owned(),
                });
            }
            Ok(Ok(byte)) => byte,
        };
        if byte == b'\n' {
            break;
        }
        line.push(byte);
    }

    let hello = parse_hello(&line)?;
    Ok((hello, reader))
}

/// Parses and validates a hello line. Error reasons never echo child payloads.
fn parse_hello(line: &[u8]) -> Result<Hello, SpawnError> {
    let text = std::str::from_utf8(line).map_err(|_| SpawnError::ProtocolError {
        reason: "hello line is not UTF-8".to_owned(),
    })?;
    let text = text.trim_end_matches('\r');
    let parsed: HelloLine = serde_json::from_str(text).map_err(|_| SpawnError::ProtocolError {
        reason: "hello line is not valid JSON".to_owned(),
    })?;
    if parsed.kind != "hello" {
        return Err(SpawnError::ProtocolError {
            reason: "first message type is not hello".to_owned(),
        });
    }
    if parsed.protocol != 1 {
        return Err(SpawnError::ProtocolError {
            reason: format!("unsupported hello protocol {}", parsed.protocol),
        });
    }
    Ok(Hello {
        protocol: parsed.protocol,
        worker: parsed.worker,
        version: parsed.version,
        pid: parsed.pid,
    })
}

fn pipe(piped: bool) -> Stdio {
    if piped { Stdio::piped() } else { Stdio::null() }
}

async fn terminate(child: &mut Child) {
    let _ = child.start_kill();
    let _ = child.wait().await;
}

fn spawn_error(program: &Path, source: io::Error) -> SpawnError {
    match source.kind() {
        io::ErrorKind::NotFound => SpawnError::ExecutableNotFound {
            program: program.to_path_buf(),
        },
        io::ErrorKind::PermissionDenied => SpawnError::PermissionDenied {
            program: program.to_path_buf(),
        },
        io::ErrorKind::InvalidInput => SpawnError::InvalidExecutable {
            program: program.to_path_buf(),
            reason: source.to_string(),
        },
        _ => {
            #[cfg(windows)]
            if source.raw_os_error() == Some(193) {
                return SpawnError::InvalidExecutable {
                    program: program.to_path_buf(),
                    reason: source.to_string(),
                };
            }
            SpawnError::SpawnFailed {
                program: program.to_path_buf(),
                source,
            }
        }
    }
}

fn absolute(path: &Path) -> Result<PathBuf, SpawnError> {
    if path.is_absolute() {
        return Ok(path.to_path_buf());
    }
    std::env::current_dir()
        .map(|current| current.join(path))
        .map_err(|source| SpawnError::Io {
            context: "resolve a worker path against the engine working directory",
            source,
        })
}

/// The parent variables copied into a child after env_clear.
///
/// This is an allowlist, not a denylist: an unlisted variable is absent from
/// the child even if it exists in the engine's process. Config-provided
/// WorkerConfig.env entries are applied after this list and override it.
fn system_env_allowlist() -> &'static [&'static str] {
    #[cfg(windows)]
    {
        &[
            "PATH",
            "SystemRoot",
            "SYSTEMDRIVE",
            "WINDIR",
            "COMSPEC",
            "PATHEXT",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "HOMEDRIVE",
            "HOMEPATH",
            "APPDATA",
            "LOCALAPPDATA",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
            "OS",
        ]
    }
    #[cfg(not(windows))]
    {
        &["PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ"]
    }
}

fn build_environment(worker_env: &BTreeMap<String, String>) -> BTreeMap<String, String> {
    let mut environment = BTreeMap::new();
    for key in system_env_allowlist() {
        if let Ok(value) = std::env::var(key) {
            environment.insert((*key).to_owned(), value);
        }
    }
    for (key, value) in worker_env {
        environment.insert(key.clone(), value.clone());
    }
    environment
}
