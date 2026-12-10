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
use quant_engine_api::auth::AuthPolicy;
use quant_proto::v1::system::system_service_server::SystemServiceServer;
use tokio::net::TcpListener;
use tokio::sync::broadcast;
use tokio_stream::wrappers::TcpListenerStream;
use tonic::transport::Server;
use tower_http::trace::TraceLayer;
use tracing::info;

use crate::grpc::SystemGrpcService;
use crate::tls::TlsGuard;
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
    /// How many numbered frames the replay journal retains.
    ///
    /// Process-wide, unlike [`SessionConfig`]: one ring serves every session,
    /// because sequence numbers only mean something across connections.
    pub journal_capacity: usize,
    /// The one gate both transports consult.
    pub auth: AuthPolicy,
    /// Parsed TLS material, or `None` for a plaintext listener.
    ///
    /// Shared by both transports rather than parsed twice: one validation point
    /// means a misconfiguration cannot be reported by one listener and ignored
    /// by the other.
    pub tls: Option<TlsGuard>,
}

impl Serving {
    /// Derives serving parameters from a configuration.
    ///
    /// Loading TLS material can fail, so this returns a `Result`: a certificate
    /// that cannot be read must stop startup, not leave a listener that silently
    /// falls back to plaintext.
    pub fn from_config(config: &Config, app: EngineApp) -> Result<Self, crate::tls::TlsError> {
        let auth = if let Some(token) = config.auth.token() {
            AuthPolicy::shared(token, config.auth.exempt_methods.clone())
        } else {
            AuthPolicy::open()
        };
        let tls = TlsGuard::load(&config.tls)?;
        Ok(Self {
            app,
            session: SessionConfig {
                max_frame_bytes: config.websocket.max_frame_bytes,
                frame_buffer: config.websocket.event_buffer,
                ..SessionConfig::default()
            },
            allowed_origins: config.websocket.allowed_origins.clone(),
            push_path: config.websocket.path.clone(),
            journal_capacity: config.websocket.journal_capacity,
            auth,
            tls,
        })
    }
}

/// Serves the control plane (gRPC + gRPC-Web) on an already bound listener.
pub async fn serve_on(
    listener: TcpListener,
    serving: Serving,
) -> Result<(), tonic::transport::Error> {
    serve_on_until(listener, serving, std::future::pending()).await
}

/// Serves the control plane until `shutdown` resolves.
///
/// Split from [`serve_on`] so the process can react to a termination signal:
/// without it the server only stops by being killed, and "graceful shutdown
/// then restart" — which every client reconnection test depends on — is not
/// exercisable. Passing `pending()` keeps the original unbounded behaviour.
pub async fn serve_on_until<F>(
    listener: TcpListener,
    serving: Serving,
    shutdown: F,
) -> Result<(), tonic::transport::Error>
where
    F: std::future::Future<Output = ()> + Send + 'static,
{
    let service = SystemGrpcService::new(serving.app);
    let auth = crate::grpc::AuthLayer::new(serving.auth);

    let mut builder = Server::builder();
    if let Some(tls) = &serving.tls {
        // `tls_config` parses the identity and can still fail: an unusable key
        // must abort startup rather than quietly serve plaintext. The error is
        // surfaced through tonic's own type, which the caller already handles.
        builder = builder.tls_config(tls.tonic_config())?;
    }

    builder
        // gRPC-Web needs HTTP/1.1 for browsers; native clients keep using h2.
        .accept_http1(true)
        // Order matters and is the reverse of reading order: `tonic` treats the
        // last `.layer()` as the outermost. Authentication must be outermost so
        // it sees the original `/package.Service/Method` path — `GrpcWebLayer`
        // preserves the URI but rewrites the body framing, and a layer inside
        // it would be checking a request that has already been transformed.
        .layer(auth)
        .layer(TraceLayer::new_for_grpc())
        .layer(tonic_web::GrpcWebLayer::new())
        .add_service(SystemServiceServer::new(service))
        .serve_with_incoming_shutdown(TcpListenerStream::new(listener), shutdown)
        .await
}

/// How long a stopped push channel may take to wind down before it is
/// abandoned.
///
/// A graceful stop needs the accept loop to notice the signal and every live
/// session to finish writing its goodbye frame. That is milliseconds; the
/// bound exists so one stuck session cannot turn a clean process exit into a
/// hang, which is a deployment failure rather than a slow shutdown.
const PUSH_JOIN_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(5);

/// Handle to a running push-channel listener.
pub struct PushHandle {
    /// Address the listener is bound to.
    pub addr: SocketAddr,
    /// State used to signal shutdown.
    pub state: WsState,
    join: tokio::task::JoinHandle<()>,
    /// Resolves when the accept loop has been told to stop.
    stop: tokio::sync::watch::Sender<bool>,
}

impl PushHandle {
    /// Stops accepting new connections and tells live sessions to go away.
    pub fn shutdown(&self) {
        // Both halves matter. The broadcast tells every live session to send
        // `GoingAway`; the watch tells `axum::serve` to stop accepting. Without
        // the second the accept loop keeps waiting for a connection that will
        // never come, and `join` below never returns — which is exactly how a
        // signalled engine used to hang on Unix.
        self.state.shutdown();
        let _ = self.stop.send(true);
    }

    /// Waits for the listener task to finish.
    ///
    /// The task ends on its own once `shutdown` has been signalled; aborting
    /// here instead would cut the goodbye frame off mid-write. The bound keeps
    /// a misbehaving session from turning a clean stop into a hang.
    pub async fn join(self) {
        match tokio::time::timeout(PUSH_JOIN_TIMEOUT, self.join).await {
            Ok(_) => {}
            Err(_) => tracing::warn!(
                "websocket listener did not stop within {PUSH_JOIN_TIMEOUT:?}; abandoning it"
            ),
        }
    }

    /// Hands the accept-loop task to the caller, for a harness that aborts it
    /// on drop instead of shutting it down politely.
    ///
    /// The state is returned alongside it so the caller keeps the ability to
    /// signal a shutdown: taking the task must not mean losing the handle.
    ///
    /// The stop sender comes back too, and it must be kept alive: dropping it
    /// closes the watch channel, and a closed channel is read as "stop" by the
    /// accept loop. A harness that wants the listener to keep serving has to
    /// hold on to it.
    #[must_use]
    pub fn into_parts(
        self,
    ) -> (
        tokio::task::JoinHandle<()>,
        WsState,
        tokio::sync::watch::Sender<bool>,
    ) {
        (self.join, self.state, self.stop)
    }
}

/// Starts the WebSocket push channel on an already bound listener.
///
/// Returning a handle instead of blocking lets `main` run both transports and
/// lets tests shut the push channel down independently of the gRPC one.
pub async fn serve_push_on(listener: TcpListener, serving: Serving) -> std::io::Result<PushHandle> {
    let addr = listener.local_addr()?;
    let state = WsState::new(
        serving.app,
        serving.session,
        serving.auth,
        serving.journal_capacity,
    )?;
    let origins = serving.allowed_origins;
    let path = serving.push_path;
    let tls = serving.tls;

    let router = crate::ws::router(state.clone(), &path, &origins);

    // One writer owns the replay journal. Started before the listener so no
    // event published after the port opens can miss the ring.
    let pump_shutdown = state.shutdown_subscribe();
    let pump = tokio::spawn(crate::ws::pump::run(
        state.app_clone(),
        state.journal().clone(),
        state.frames(),
        pump_shutdown,
    ));

    // `axum::serve` runs until told to stop; a dropped `Router` does not end
    // it. This channel is how `PushHandle::shutdown` reaches the accept loop.
    let (stop, stop_rx) = tokio::sync::watch::channel(false);
    let mut stop_rx = stop_rx;

    let join = tokio::spawn(async move {
        // The two arms exist because `axum::serve` is generic over the listener
        // and a `match` cannot unify `TcpListener` with `TlsListener` into one
        // `impl Listener`. Duplicating four lines is cheaper than boxing a
        // future for a choice made once at startup.
        //
        // `axum::serve` reports bind/accept failures; a failure here ends the
        // push channel only, never the control plane.
        //
        // `with_graceful_shutdown` is what makes the stop observable: without
        // it the loop keeps accepting after a shutdown request and the process
        // never exits.
        let shutdown = async move {
            // A closed sender means the handle was dropped; that is a stop too.
            let _ = stop_rx.wait_for(|stopping| *stopping).await;
        };
        let result = match tls {
            Some(guard) => match crate::tls::TlsListener::new(listener, guard.acceptor()) {
                Ok(tls_listener) => {
                    axum::serve(tls_listener, router)
                        .with_graceful_shutdown(shutdown)
                        .await
                }
                Err(error) => {
                    tracing::error!(%error, "websocket TLS listener could not start");
                    Ok(())
                }
            },
            None => {
                axum::serve(listener, router)
                    .with_graceful_shutdown(shutdown)
                    .await
            }
        };
        if let Err(error) = result {
            tracing::error!(%error, "websocket listener stopped");
        }
        // The listener is gone, so the pump has no audience left.
        pump.abort();
    });

    info!(%addr, path = %path, "websocket push channel listening");
    Ok(PushHandle {
        addr,
        state,
        join,
        stop,
    })
}

/// Binds the configured address, mapping the failure onto a readable message.
pub async fn bind(addr: SocketAddr) -> std::io::Result<TcpListener> {
    TcpListener::bind(addr).await
}

/// Parses the configured bind address into a socket address.
pub fn bind_address(config: &Config) -> Result<SocketAddr, String> {
    config
        .bind_address()
        .parse()
        .map_err(|err| format!("invalid bind address {:?}: {err}", config.bind_address()))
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
