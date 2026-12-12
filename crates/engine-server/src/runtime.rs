//! The engine process lifecycle, shared by `main` and the integration tests.
//!
//! `main` used to own every startup and shutdown step inline. Keeping that
//! sequence in one type instead gives the worker integration tests exactly the
//! same path the binary uses: start both listeners, start the workers, serve,
//! then stop the workers and listeners in a defined order. A test that only
//! constructed the pieces itself would not prove that the shipped sequence is
//! correct.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::Context;
use quant_engine::config::Config;
use quant_engine::error::BuildInfo;
use quant_engine::health::HealthSnapshot;
use quant_engine_api::EngineApp;
use quant_engine_api::events::EventBus;
use tokio::task::JoinHandle;
use tracing::{error, info};

use crate::server::{
    PushHandle, Serving, bind, bind_address, push_bind_address, serve_on_until, serve_push_on,
};
use crate::workers::{
    EngineHealthProbe, WorkerHealthRegistry, WorkerManager, WorkerShutdownReport,
};

/// How long engine shutdown waits for the gRPC accept loop to end.
const GRPC_JOIN_TIMEOUT: Duration = Duration::from_secs(10);

/// What a shutdown actually observed.
#[derive(Debug, Clone)]
pub struct EngineShutdownReport {
    /// Per-worker stop outcomes.
    pub workers: WorkerShutdownReport,
    /// True when the push channel was running and its join was attempted.
    pub push_stopped: bool,
    /// A gRPC server that failed or did not stop in time, if any.
    pub grpc_error: Option<String>,
    /// Wall-clock duration of the shutdown sequence.
    pub elapsed: Duration,
}

impl EngineShutdownReport {
    /// True only when every worker was reaped and the gRPC loop ended cleanly.
    #[must_use]
    pub fn clean(&self) -> bool {
        self.workers.all_stopped() && self.grpc_error.is_none()
    }
}

/// A fully started engine: listeners accepting and every worker ready.
///
/// Construction is the point at which startup can still fail. Once a value
/// exists, all owned resources have a single owner and `shutdown` can report
/// their real terminal state.
pub struct RunningEngine {
    /// The application layer shared by both transports.
    app: EngineApp,
    /// gRPC listener address (the configured port may have been 0).
    addr: SocketAddr,
    /// Push-channel address when enabled.
    push_addr: Option<SocketAddr>,
    /// The only worker owner.
    workers: WorkerManager,
    /// Accept loop; resolves to an optional error string.
    grpc: Option<JoinHandle<Option<String>>>,
    /// Push channel when enabled.
    push: Option<PushHandle>,
    /// Signals the gRPC accept loop to stop.
    stop: Option<tokio::sync::oneshot::Sender<()>>,
    /// Cached first report, making repeated shutdown idempotent.
    report: Option<EngineShutdownReport>,
    /// Resolves with the accept-loop error if gRPC dies before a stop signal.
    grpc_failure: Option<tokio::sync::oneshot::Receiver<String>>,
}

impl RunningEngine {
    /// Starts both listeners and every enabled worker.
    ///
    /// Ordering matters. The listeners are bound first so a port conflict fails
    /// before any child is spawned; workers then start and must reach a valid
    /// hello; only then does the gRPC accept loop start. The WebSocket channel
    /// starts after the workers, so no push client can observe a half-started
    /// engine.
    pub async fn start(config: &Config) -> anyhow::Result<Self> {
        let registry = Arc::new(WorkerHealthRegistry::new());
        let app = EngineApp::with_health_probe(
            BuildInfo::current(),
            Arc::new(EngineHealthProbe::new(registry.clone())),
        );
        // The bus exists before any listener, so an early subscriber sees the
        // same lifecycle vocabulary the previous inline startup emitted.
        app.events()
            .lifecycle("starting", "control plane is binding its listeners");
        let serving =
            Serving::from_config(config, app.clone()).context("invalid TLS configuration")?;

        let addr = bind_address(config).map_err(anyhow::Error::msg)?;
        let listener = bind(addr)
            .await
            .with_context(|| format!("failed to bind {addr}"))?;
        let local_addr = listener
            .local_addr()
            .context("bound gRPC listener has no address")?;

        let mut workers = WorkerManager::start_all(&config.workers, registry)
            .await
            .map_err(anyhow::Error::new)
            .context("failed to start supervised workers")?;

        let push = if config.websocket.enabled {
            let push_addr = push_bind_address(config).map_err(anyhow::Error::msg)?;
            let push_listener = match bind(push_addr)
                .await
                .with_context(|| format!("failed to bind websocket channel on {push_addr}"))
            {
                Ok(listener) => listener,
                Err(error) => {
                    let cleanup = workers.shutdown().await;
                    return Err(error.context(format!(
                        "workers cleaned up before failing startup: all_stopped={}",
                        cleanup.all_stopped()
                    )));
                }
            };
            match serve_push_on(push_listener, serving.clone()).await {
                Ok(handle) => Some(handle),
                Err(error) => {
                    let cleanup = workers.shutdown().await;
                    return Err(anyhow::Error::new(error).context(format!(
                        "websocket push channel failed to start; workers cleaned up: all_stopped={}",
                        cleanup.all_stopped()
                    )));
                }
            }
        } else {
            None
        };

        let push_addr = push.as_ref().map(|handle| handle.addr);
        app.events()
            .lifecycle("running", "control plane is accepting requests");
        info!(addr = %local_addr, push = ?push_addr, "control plane listening (gRPC + gRPC-Web)");

        let (stop, stop_rx) = tokio::sync::oneshot::channel::<()>();
        // An accept-loop failure is fatal for the listener but, unlike the old
        // inline `main`, it must not silently leave the process running with
        // workers and no control plane. Report it to the owner, which performs
        // the normal bounded shutdown and then exits non-zero.
        let (grpc_failure_tx, grpc_failure_rx) = tokio::sync::oneshot::channel::<String>();
        let grpc = tokio::spawn(async move {
            let result = serve_on_until(listener, serving, async move {
                let _ = stop_rx.await;
            })
            .await;
            match result {
                Ok(()) => None,
                Err(error) => {
                    let message = error.to_string();
                    let _ = grpc_failure_tx.send(message.clone());
                    Some(message)
                }
            }
        });

        Ok(Self {
            app,
            addr: local_addr,
            push_addr,
            workers,
            grpc: Some(grpc),
            push,
            stop: Some(stop),
            report: None,
            grpc_failure: Some(grpc_failure_rx),
        })
    }

    /// The application layer, including its event bus.
    #[must_use]
    pub fn app(&self) -> &EngineApp {
        &self.app
    }

    /// Shared event bus; cheap to clone and safe after shutdown.
    #[must_use]
    pub fn events(&self) -> &EventBus {
        self.app.events()
    }

    /// Address the gRPC listener actually bound.
    #[must_use]
    pub fn addr(&self) -> SocketAddr {
        self.addr
    }

    /// Address the push channel actually bound, when enabled.
    #[must_use]
    pub fn push_addr(&self) -> Option<SocketAddr> {
        self.push_addr
    }

    /// Current merged health snapshot.
    #[must_use]
    pub fn health(&self) -> HealthSnapshot {
        self.app.system().health()
    }

    /// Child process ids, in configuration order.
    #[must_use]
    pub fn worker_pids(&self) -> Vec<u32> {
        self.workers.pids()
    }

    /// Number of workers started.
    #[must_use]
    pub fn worker_count(&self) -> usize {
        self.workers.len()
    }

    /// Takes the accept-loop failure notification, if it is still armed.
    ///
    /// The caller selects on this receiver together with its stop signal. A
    /// completed listener leaves it unarmed; a failed one yields the error.
    pub fn take_grpc_failure(&mut self) -> Option<tokio::sync::oneshot::Receiver<String>> {
        self.grpc_failure.take()
    }

    /// Stops the workers and both listeners in a fixed order.
    ///
    /// The gRPC accept loop is told to stop and joined before the push channel;
    /// workers are stopped last so no request path can try to use a worker
    /// while it is being reaped. Every step is bounded and its real outcome is
    /// reported: a timed-out worker is `report: None, timed_out: true`, never a
    /// synthetic `Stopped`.
    pub async fn shutdown(&mut self) -> EngineShutdownReport {
        self.shutdown_with_deadline(None).await
    }

    /// Shutdown with an explicit worker observation deadline, for tests.
    pub async fn shutdown_with_deadline(
        &mut self,
        worker_deadline: Option<Duration>,
    ) -> EngineShutdownReport {
        if let Some(report) = &self.report {
            return report.clone();
        }
        let started = Instant::now();

        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }

        let grpc_error = match self.grpc.take() {
            Some(handle) => match tokio::time::timeout(GRPC_JOIN_TIMEOUT, handle).await {
                Ok(Ok(error)) => error,
                Ok(Err(join)) => Some(format!("gRPC task failed: {join}")),
                Err(_) => Some(format!(
                    "gRPC task did not stop within {GRPC_JOIN_TIMEOUT:?}"
                )),
            },
            None => None,
        };

        let push_stopped = if let Some(push) = self.push.take() {
            push.shutdown();
            push.join().await;
            true
        } else {
            false
        };

        let workers = match worker_deadline {
            Some(deadline) => self.workers.shutdown_with_deadline(deadline).await,
            None => self.workers.shutdown().await,
        };
        if workers.any_failed() {
            error!(
                entries = ?workers.entries,
                "one or more supervised workers were not confirmed stopped"
            );
        }

        let report = EngineShutdownReport {
            workers,
            push_stopped,
            grpc_error,
            elapsed: started.elapsed(),
        };
        self.report = Some(report.clone());
        report
    }
}

impl Drop for RunningEngine {
    fn drop(&mut self) {
        // Drop is not shutdown: it can only request a stop. WorkerHandle's Drop
        // does the same for the remaining handles; the dedicated supervisor
        // thread still owns the child and finishes the stop sequence.
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
        if let Some(push) = self.push.take() {
            push.shutdown();
        }
    }
}
