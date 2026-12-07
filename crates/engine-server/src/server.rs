//! Server wiring: gRPC + gRPC-Web on one listener, WebSocket push on another.
//!
//! Serving is exposed as `serve_on(listener, ...)` rather than `serve(addr, ...)`
//! so that integration tests can bind port 0, read the assigned port, and then
//! drive a real socket.
//!
//! Why two listeners instead of one: a browser cannot upgrade an HTTP/2 gRPC
//! connection to a WebSocket, and a single port carrying both protocols forces
//! every request through a protocol probe that behaves differently behind
//! proxies. Two ports, two protocols, no ambiguity.
//!
//! CORS is delegated to `tonic_web`: it answers gRPC-Web preflight itself, and
//! wrapping it in `tower_http::cors` would require the response body to
//! implement `Default`, which tonic's body does not. The WebSocket router keeps
//! its own origin allow-list in [`crate::ws`].

use std::net::SocketAddr;
use std::sync::Arc;

use quant_engine::config::Config;
use quant_engine_api::EngineApp;
use quant_proto::v1::system::system_service_server::SystemServiceServer;
use tokio::net::TcpListener;
use tokio::sync::broadcast;
use tokio_stream::wrappers::TcpListenerStream;
use tonic::transport::Server;
use tower_http::trace::TraceLayer;
use tracing::info;

use crate::grpc::SystemGrpcService;
use crate::ws::{SessionConfig, WsState};

/// Everything a listener needs to start.
///
/// Cloned between transports on purpose: `EngineApp` is a handle whose `Clone`
/// shares one event bus, so a message published by the gRPC path reaches a
/// WebSocket subscriber. Constructing a second `EngineApp` would silently give
/// each transport its own bus.
#[derive(Clone)]
pub struct Serving {
    /// Application layer shared by both transports.
    pub app: EngineApp,
    /// Session parameters of the push channel.
    pub session: SessionConfig,
    /// Origin allow-list of the push channel.
    pub allowed_origins: Vec<String>,
    /// Path the upgrade handler answers on.
    pub push_path: String,
}

impl Serving {
    /// Derives serving parameters from a configuration.
    #[must_use]
    pub fn from_config(config: &Config, app: EngineApp) -> Self {
        Self {
            app,
            session: SessionConfig {
                max_frame_bytes: config.websocket.max_frame_bytes,
                ..SessionConfig::default()
            },
            allowed_origins: config.websocket.allowed_origins.clone(),
            push_path: config.websocket.path.clone(),
        }
    }
}

/// Serves the control plane (gRPC + gRPC-Web) on an already bound listener.
pub async fn serve_on(
    listener: TcpListener,
    serving: Serving,
) -> Result<(), tonic::transport::Error> {
    let service = SystemGrpcService::new(serving.app);

    Server::builder()
        // gRPC-Web needs HTTP/1.1 for browsers; native clients keep using h2.
        .accept_http1(true)
        .layer(TraceLayer::new_for_grpc())
        .layer(tonic_web::GrpcWebLayer::new())
        .add_service(SystemServiceServer::new(service))
        .serve_with_incoming(TcpListenerStream::new(listener))
        .await
}

/// Handle to a running push-channel listener.
pub struct PushHandle {
    /// Address the listener is bound to.
    pub addr: SocketAddr,
    /// State used to signal shutdown.
    pub state: WsState,
    join: tokio::task::JoinHandle<()>,
}

impl PushHandle {
    /// Stops accepting new connections and tells live sessions to go away.
    pub fn shutdown(&self) {
        self.state.shutdown();
    }

    /// Waits for the listener task to finish.
    ///
    /// The task ends on its own once `shutdown` has been signalled; aborting
    /// here instead would cut the goodbye frame off mid-write.
    pub async fn join(self) {
        let _ = self.join.await;
    }

    /// Hands the accept-loop task to the caller, for a harness that aborts it
    /// on drop instead of shutting it down politely.
    ///
    /// The state is returned alongside it so the caller keeps the ability to
    /// signal a shutdown: taking the task must not mean losing the handle.
    #[must_use]
    pub fn into_parts(self) -> (tokio::task::JoinHandle<()>, WsState) {
        (self.join, self.state)
    }
}

/// Starts the WebSocket push channel on an already bound listener.
///
/// Returning a handle instead of blocking lets `main` run both transports and
/// lets tests shut the push channel down independently of the gRPC one.
pub async fn serve_push_on(listener: TcpListener, serving: Serving) -> std::io::Result<PushHandle> {
    let addr = listener.local_addr()?;
    let state = WsState::new(serving.app, serving.session);
    let origins = serving.allowed_origins;
    let path = serving.push_path;

    let router = crate::ws::router(state.clone(), &path, &origins);
    let join = tokio::spawn(async move {
        // `axum::serve` reports bind/accept failures; a failure here ends the
        // push channel only, never the control plane.
        if let Err(error) = axum::serve(listener, router).await {
            tracing::error!(%error, "websocket listener stopped");
        }
    });

    info!(%addr, path = %path, "websocket push channel listening");
    Ok(PushHandle { addr, state, join })
}

/// Binds the configured address, mapping the failure onto a readable message.
pub async fn bind(addr: SocketAddr) -> std::io::Result<TcpListener> {
    TcpListener::bind(addr).await
}

/// Parses the configured bind address into a socket address.
pub fn bind_address(config: &Config) -> Result<SocketAddr, String> {
    config.bind_address().parse().map_err(|err| {
        format!(
            "invalid bind address {:?}: {err}",
            config.bind_address()
        )
    })
}

/// Parses the push-channel bind address.
pub fn push_bind_address(config: &Config) -> Result<SocketAddr, String> {
    config.websocket.bind_address().parse().map_err(|err| {
        format!(
            "invalid websocket bind address {:?}: {err}",
            config.websocket.bind_address()
        )
    })
}

/// Creates the shutdown broadcast both transports observe.
#[must_use]
pub fn shutdown_channel() -> broadcast::Sender<()> {
    let (sender, _) = broadcast::channel(1);
    sender
}

/// Keeps the `Arc` import meaningful for downstream users of this module.
pub type SharedServing = Arc<Serving>;
