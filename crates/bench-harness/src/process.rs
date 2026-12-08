//! Spawning, sampling and stopping the engine under measurement.
//!
//! The harness never links the engine: it starts the binary that ships, on a
//! loopback port, with a generated configuration. That is the only way to
//! measure cold start, the cost of the process boundary, and the cost of the
//! real socket stack — all of which the in-process test harness deliberately
//! avoids.
//!
//! Every child is killed on drop, including after a panic, so an aborted run
//! cannot leave a daemon holding a port.

use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow, bail};
use sysinfo::{Pid, ProcessRefreshKind, ProcessesToUpdate, System, UpdateKind};

/// How long a freshly spawned engine is given to bind both listeners.
const READY_TIMEOUT: Duration = Duration::from_secs(30);

/// Environment variable that tells the harness where the engine binary is.
///
/// A plain `cargo run -p quant-bench` does not build `quant-engine`, so the
/// path cannot be assumed. `env!("CARGO_BIN_EXE_...")` is unavailable in a
/// `[[bin]]` target of a crate that does not declare the engine as a
/// binary dependency, which is exactly the isolation this crate wants.
const BINARY_ENV: &str = "QUANT_ENGINE_BIN";

/// Default relative path of a debug build, used when the variable is unset.
/// The engine binary a plain `cargo build` produces.
///
/// Cargo appends the platform's executable suffix, so a path without it is not
/// a file on Windows even though it is on Unix.
fn default_binary() -> PathBuf {
    let name = format!("quant-engine{}", std::env::consts::EXE_SUFFIX);
    PathBuf::from("target").join("debug").join(name)
}

/// A running engine process, bound and ready to serve.
pub(crate) struct Engine {
    child: Child,
    pid: Pid,
    grpc: SocketAddr,
    push: SocketAddr,
    binary: PathBuf,
    log: PathBuf,
    // Held so the generated configuration and log outlive the process.
    _dir: tempfile::TempDir,
}

impl Engine {
    /// Starts an engine on a fresh port pair and waits until it serves.
    pub(crate) async fn start() -> Result<Self> {
        let mut last = String::new();
        // A port can be taken between the probe and the child's bind. A few
        // attempts turn that race into a non-event rather than a flaky run.
        for _ in 0..5 {
            let (grpc, push) = distinct_free_ports()?;
            match Self::spawn(grpc, push).await {
                Ok(engine) => return Ok(engine),
                Err(error) => last = format!("{error:#}"),
            }
        }
        Err(anyhow!(
            "the engine never came up on five port pairs; last failure:\n{last}"
        ))
    }

    /// gRPC endpoint, in the form tonic expects.
    pub(crate) fn grpc_endpoint(&self) -> String {
        format!("http://{}", self.grpc)
    }

    /// Push-channel URL.
    pub(crate) fn push_url(&self) -> String {
        format!("ws://{}/ws", self.push)
    }

    /// OS process id, for resource sampling.
    pub(crate) fn pid(&self) -> Pid {
        self.pid
    }

    /// Resolved path of the binary that is running.
    pub(crate) fn binary(&self) -> &Path {
        &self.binary
    }

    /// Tail of the engine log, for a failure message.
    pub(crate) fn log_tail(&self) -> String {
        tail(&self.log)
    }

    /// Asks the process to exit and waits for it.
    pub(crate) fn stop(&mut self) -> Result<Duration> {
        let started = Instant::now();
        // `kill` is the portable "terminate now". A graceful shutdown needs a
        // platform signal, and the baseline is not about shutdown latency, so
        // the simple, reliable path is the right one here.
        let _ = self.child.kill();
        let _ = self.child.wait();
        Ok(started.elapsed())
    }

    /// Spawns the binary and waits until both listeners accept connections.
    async fn spawn(grpc: u16, push: u16) -> Result<Self> {
        let binary = engine_binary()?;
        let dir = tempfile::TempDir::new().context("creating a scratch directory")?;
        let config = dir.path().join("engine.toml");
        std::fs::write(&config, config_toml(grpc, push))
            .with_context(|| format!("writing {}", config.display()))?;

        let log_path = dir.path().join("engine.log");
        let stdout = std::fs::File::create(&log_path)
            .with_context(|| format!("creating {}", log_path.display()))?;
        let stderr = stdout.try_clone().context("cloning the log handle")?;

        let mut child = Command::new(&binary)
            .arg("--config")
            .arg(&config)
            .stdin(Stdio::null())
            .stdout(Stdio::from(stdout))
            .stderr(Stdio::from(stderr))
            .spawn()
            .with_context(|| format!("spawning {}", binary.display()))?;

        let pid = Pid::from_u32(child.id());
        let grpc_addr = SocketAddr::from(([127, 0, 0, 1], grpc));
        let push_addr = SocketAddr::from(([127, 0, 0, 1], push));

        match wait_until_ready(&mut child, grpc_addr, push_addr, &log_path).await {
            Ok(()) => Ok(Self {
                child,
                pid,
                grpc: grpc_addr,
                push: push_addr,
                binary,
                log: log_path,
                _dir: dir,
            }),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                Err(error)
            }
        }
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        // A panicking run must not leave a daemon behind holding a port.
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// Samples CPU and resident memory of the engine child.
///
/// `sysinfo` reports CPU as a percentage of one core, so a busy multi-threaded
/// process can exceed 100. That is reported as measured rather than rescaled:
/// a reader comparing against `nproc` should see the raw figure.
pub(crate) struct ResourceSampler {
    system: System,
    pid: Pid,
    /// `sysinfo` needs two samples to compute a CPU delta; the first refresh
    /// therefore only primes the counters.
    primed: bool,
}

/// One resource observation.
#[derive(Debug, Clone, Copy)]
pub(crate) struct ResourceSample {
    /// Instantaneous CPU use, percent of one core.
    pub(crate) cpu_percent: f32,
    /// Resident set size.
    pub(crate) memory_bytes: u64,
}

impl ResourceSampler {
    /// Binds a sampler to a process.
    ///
    /// Returns `None` when the platform refuses to enumerate processes. That is
    /// a missing measurement, not a failed run: the latencies are still valid
    /// and the report simply omits the resource table.
    pub(crate) fn new(pid: Pid) -> Option<Self> {
        let mut sampler = Self {
            system: System::new().ok()?,
            pid,
            primed: false,
        };
        // Prime here rather than on the first `sample()`: `sysinfo` reports CPU
        // as a delta between two refreshes, so a refresh taken at the moment
        // load starts would attribute the process's whole idle past to that
        // instant. Priming at construction means every later sample is a delta
        // over a window that contains only work.
        let _ = sampler.sample();
        Some(sampler)
    }

    /// Samples every `interval` until `stop` is set, then returns what it read.
    ///
    /// The window is owned by the caller's measurement phase rather than by a
    /// single workload: a short unary batch finishes before one polling interval
    /// elapses, so sampling only that batch would return nothing at all on a fast
    /// machine — while the engine stays busy through the push and stream phases
    /// that follow it.
    pub(crate) async fn run(
        mut self,
        stop: std::sync::Arc<std::sync::atomic::AtomicBool>,
        interval: std::time::Duration,
    ) -> Vec<ResourceSample> {
        use std::sync::atomic::Ordering;
        let mut samples = Vec::new();
        loop {
            if stop.load(Ordering::Relaxed) {
                break;
            }
            if let Some(sample) = self.sample() {
                samples.push(sample);
            }
            tokio::time::sleep(interval).await;
        }
        samples
    }

    /// Takes one observation.
    pub(crate) fn sample(&mut self) -> Option<ResourceSample> {
        let kind = ProcessRefreshKind::nothing()
            .with_cpu()
            .with_memory()
            .with_exe(UpdateKind::OnlyIfNotSet);
        self.system
            .refresh_processes_specifics(ProcessesToUpdate::Some(&[self.pid]), true, kind);
        let process = self.system.process(self.pid)?;

        // The first refresh establishes the CPU baseline; reporting it would
        // attribute the whole preceding uptime to one instant.
        if !self.primed {
            self.primed = true;
            return None;
        }

        Some(ResourceSample {
            cpu_percent: process.cpu_usage(),
            memory_bytes: process.memory(),
        })
    }
}

/// Resolves the engine binary to run.
fn engine_binary() -> Result<PathBuf> {
    let configured = std::env::var_os(BINARY_ENV).map(PathBuf::from);
    let candidate = configured.unwrap_or_else(default_binary);
    if !candidate.is_file() {
        bail!(
            "engine binary {} does not exist; build it with \
             `cargo build --bin quant-engine` or set {BINARY_ENV}",
            candidate.display()
        );
    }
    candidate
        .canonicalize()
        .with_context(|| format!("resolving {}", candidate.display()))
}

/// Reserves two distinct ephemeral ports by binding both at once.
fn distinct_free_ports() -> Result<(u16, u16)> {
    loop {
        let first =
            std::net::TcpListener::bind(("127.0.0.1", 0)).context("reserving an ephemeral port")?;
        let second = std::net::TcpListener::bind(("127.0.0.1", 0))
            .context("reserving a second ephemeral port")?;
        let grpc = first
            .local_addr()
            .context("reading the bound address")?
            .port();
        let push = second
            .local_addr()
            .context("reading the bound address")?
            .port();
        if grpc != push {
            return Ok((grpc, push));
        }
    }
}

/// Renders the configuration the engine is started with.
///
/// Kept byte-identical in shape to the one `real_process.rs` uses, so that the
/// baseline measures the same deployment the acceptance suite proves.
fn config_toml(grpc: u16, push: u16) -> String {
    format!(
        "\
mode = \"core\"

[server]
host = \"127.0.0.1\"
port = {grpc}
allowed_origins = []
max_message_bytes = 4194304

[websocket]
enabled = true
host = \"127.0.0.1\"
port = {push}
path = \"/ws\"
allowed_origins = []
max_frame_bytes = 4194304
event_buffer = 256
journal_capacity = 512
heartbeat_ms = 5000

[logging]
level = \"info\"
json = false

[safety]
live_trading_enabled = false
read_only_account = true
"
    )
}

/// Polls until both listeners accept a TCP connection, or the child exits.
async fn wait_until_ready(
    child: &mut Child,
    grpc: SocketAddr,
    push: SocketAddr,
    log: &Path,
) -> Result<()> {
    let deadline = Instant::now() + READY_TIMEOUT;
    loop {
        if let Ok(Some(status)) = child.try_wait() {
            bail!(
                "the engine exited during startup with {status};\ncaptured output:\n{}",
                tail(log)
            );
        }
        if tokio::net::TcpStream::connect(grpc).await.is_ok()
            && tokio::net::TcpStream::connect(push).await.is_ok()
        {
            return Ok(());
        }
        if Instant::now() >= deadline {
            bail!(
                "the engine did not bind {grpc}/{push} within {READY_TIMEOUT:?};\n\
                 captured output:\n{}",
                tail(log)
            );
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
}

/// Returns the last few kilobytes of a log file.
fn tail(path: &Path) -> String {
    let Ok(content) = std::fs::read_to_string(path) else {
        return "<no output captured>".to_owned();
    };
    let start = content.len().saturating_sub(4_000);
    let start = (start..content.len())
        .find(|index| content.is_char_boundary(*index))
        .unwrap_or(content.len());
    content[start..].to_owned()
}
