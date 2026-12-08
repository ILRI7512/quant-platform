//! Entry point of the Rust core engine.
//!
//! M0 starts the control plane and the push channel. No market data, no
//! trading, no plugin loading: those arrive in M1 and later.

// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

use anyhow::Context;
use quant_engine::config::Config;
use quant_engine_api::EngineApp;
use quant_engine_server::server::{
    Serving, bind, bind_address, push_bind_address, serve_on_until, serve_push_on,
};
use tracing::info;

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
        live_trading = config.safety.live_trading_enabled,
        "starting quant engine control plane"
    );

    let app = EngineApp::new(quant_engine::error::BuildInfo::current());

    // Announce the start on the lifecycle channel. A subscriber that connects
    // later still learns the state from `Welcome`/health, but anything already
    // attached to the push channel sees the transition as it happens.
    app.events()
        .lifecycle("starting", "control plane is binding its listeners");

    // Loading TLS material happens before any port is bound: a broken
    // certificate must fail startup, never produce a listener that quietly
    // serves plaintext.
    let serving = Serving::from_config(&config, app).context("invalid TLS configuration")?;
    let events = serving.app.events().clone();

    let addr = bind_address(&config).map_err(anyhow::Error::msg)?;
    let listener = bind(addr)
        .await
        .with_context(|| format!("failed to bind {addr}"))?;

    // The push channel is optional: a headless deployment leaves it off and
    // still gets the full gRPC surface.
    let push = if config.websocket.enabled {
        let push_addr = push_bind_address(&config).map_err(anyhow::Error::msg)?;
        let push_listener = bind(push_addr)
            .await
            .with_context(|| format!("failed to bind websocket channel on {push_addr}"))?;
        let handle = serve_push_on(push_listener, serving.clone())
            .await
            .context("failed to start websocket push channel")?;
        Some(handle)
    } else {
        None
    };

    info!(%addr, "control plane listening (gRPC + gRPC-Web)");
    events.lifecycle("running", "control plane is accepting requests");

    // Stop on Ctrl+C (and SIGTERM on Unix) so a restart does not require a
    // kill. Without this every shutdown is a crash, which makes the difference
    // between a graceful restart and a hard kill impossible to test.
    let (stop_tx, stop_rx) = tokio::sync::oneshot::channel::<()>();
    spawn_signal_watcher(stop_tx);

    serve_on_until(listener, serving, async move {
        let _ = stop_rx.await;
    })
    .await
    .context("server terminated")?;

    events.lifecycle("stopping", "control plane is shutting down");
    if let Some(handle) = push {
        handle.shutdown();
        handle.join().await;
    }
    events.lifecycle("stopped", "control plane has stopped");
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
