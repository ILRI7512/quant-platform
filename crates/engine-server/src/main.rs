//! Entry point of the Rust core engine.
//!
//! M0 starts the control plane and the push channel. No market data, no
//! trading, no plugin loading: those arrive in M1 and later.

// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

use anyhow::Context;
use quant_engine::config::Config;
use quant_engine_server::runtime::RunningEngine;
use tracing::{info, warn};

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let config_path = resolve_config_path();
    let config = Config::load(&config_path)
        .with_context(|| format!("failed to load configuration from {config_path}"))?;

    init_tracing(&config.logging.level, config.logging.json);

    info!(
        config = %config_path,
        mode = ?config.mode,
        bind = %config.bind_address(),
        websocket_enabled = config.websocket.enabled,
        workers = config.workers.iter().filter(|worker| worker.enabled).count(),
        live_trading = config.safety.live_trading_enabled,
        "starting quant engine control plane"
    );

    // One shared implementation with the integration tests: bind, start the
    // workers, announce readiness, serve.
    let mut engine = RunningEngine::start(&config).await?;
    let events = engine.events().clone();

    // `RunningEngine::start` already announced `starting` before binding and
    // `running` once both listeners and workers were ready.
    info!(
        addr = %engine.addr(),
        push = ?engine.push_addr(),
        workers = engine.worker_count(),
        "control plane listening (gRPC + gRPC-Web)"
    );

    // Stop on Ctrl+C (and SIGTERM on Unix) so a restart does not require a
    // kill. Without this every shutdown is a crash, which makes the difference
    // between a graceful restart and a hard kill impossible to test.
    let (stop_tx, stop_rx) = tokio::sync::oneshot::channel::<()>();
    spawn_signal_watcher(stop_tx);
    // The accept loop normally ends only because the stop signal fired. If it
    // dies first, shut the rest of the process down the same way and exit
    // non-zero instead of lingering with workers and no listener.
    let grpc_failure = engine.take_grpc_failure();
    let grpc_failure = tokio::select! {
        _ = stop_rx => None,
        message = async {
            match grpc_failure {
                Some(receiver) => receiver.await.ok(),
                None => None,
            }
        } => message,
    };

    events.lifecycle("stopping", "control plane is shutting down");
    let report = engine.shutdown().await;
    if !report.workers.any_failed() {
        info!(
            workers = report.workers.entries.len(),
            elapsed = ?report.elapsed,
            "all supervised workers stopped"
        );
    } else {
        warn!(
            workers = ?report.workers.entries,
            elapsed = ?report.elapsed,
            "shutdown completed without confirming every worker stopped"
        );
    }
    if let Some(error) = &report.grpc_error {
        warn!(%error, "gRPC accept loop did not stop cleanly");
    }
    events.lifecycle("stopped", "control plane has stopped");
    if let Some(error) = grpc_failure {
        return Err(anyhow::anyhow!("gRPC accept loop terminated: {error}"));
    }
    Ok(())
}

/// Resolves when the process is asked to stop.
///
/// A failing `ctrl_c` (no console, restricted signals) is not fatal: the
/// process then behaves as before and a kill remains the way out.
fn spawn_signal_watcher(stop: tokio::sync::oneshot::Sender<()>) {
    tokio::spawn(async move {
        let interrupt = tokio::signal::ctrl_c();
        #[cfg(unix)]
        {
            let mut terminate =
                match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
                    Ok(stream) => stream,
                    Err(error) => {
                        info!(%error, "SIGTERM handler unavailable; only Ctrl+C stops the engine");
                        let _ = interrupt.await;
                        let _ = stop.send(());
                        return;
                    }
                };
            tokio::select! {
                _ = interrupt => info!("interrupt received; shutting down"),
                _ = terminate.recv() => info!("SIGTERM received; shutting down"),
            }
        }
        #[cfg(not(unix))]
        {
            let _ = interrupt.await;
            info!("interrupt received; shutting down");
        }
        let _ = stop.send(());
    });
}

/// Resolves the configuration file path from `--config`, `$QUANT_CONFIG`, or
/// the development default.
fn resolve_config_path() -> String {
    let mut args = std::env::args().skip(1);
    let mut path = std::env::var("QUANT_CONFIG").ok();
    while let Some(arg) = args.next() {
        if arg == "--config" {
            path = args.next();
        }
    }
    path.unwrap_or_else(|| "config/dev.toml".to_owned())
}

/// Installs the global tracing subscriber once.
fn init_tracing(level: &str, json: bool) {
    use tracing_subscriber::EnvFilter;

    let filter = EnvFilter::try_new(level).unwrap_or_else(|_| EnvFilter::new("info"));
    let builder = tracing_subscriber::fmt().with_env_filter(filter);
    if json {
        builder.json().init();
    } else {
        builder.init();
    }
}
