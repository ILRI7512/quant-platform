//! WebSocket push channel.
//!
//! gRPC and gRPC-Web cover request/response and server streaming, but neither
//! gives a browser a channel the server can push on at any time with
//! client-to-server messages interleaved. Live quotes, order state, runtime
//! logs and platform events all need exactly that, so they get a dedicated
//! WebSocket listener with its own port and its own router.
//!
//! The wire vocabulary is `quant.v1.events`, defined in the same protobuf
//! package tree as the gRPC services: one definition per message, no
//! hand-written JSON schema kept in sync by discipline.
//!
//! Layout:
//!
//! * [`codec`] — binary frame in, protobuf out and back;
//! * [`channels`] — which subscriber receives which event;
//! * [`hub`] — the sequenced ring used to replay after a reconnect;
//! * [`session`] — one connection's lifecycle.

pub mod channels;
pub mod codec;
pub mod hub;
pub mod pump;
pub mod session;

pub use codec::CodecError;
pub use hub::{EventJournal, FrameBus, Replay, SharedJournal};
pub use session::{SessionConfig, SessionEnd};

use std::sync::Arc;

use axum::Router;
use axum::extract::{State, WebSocketUpgrade};
use axum::http::{HeaderMap, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::any;
use quant_engine_api::EngineApp;
use tokio::sync::broadcast;

/// Shared state handed to the upgrade handler.
#[derive(Clone)]
pub struct WsState {
    app: EngineApp,
    config: Arc<SessionConfig>,
    /// Process-wide replay ring shared by every session.
    journal: SharedJournal,
    /// Numbered frames fanned out to live sessions.
    frames: Arc<FrameBus>,
    shutdown: broadcast::Sender<()>,
}

impl WsState {
    /// Builds the state for one listener.
    #[must_use]
    pub fn new(app: EngineApp, config: SessionConfig) -> Self {
        let (shutdown, _) = broadcast::channel(8);
        Self {
            app,
            config: Arc::new(config),
            journal: SharedJournal::new(),
            frames: Arc::new(FrameBus::default()),
            shutdown,
        }
    }

    /// Sequence of the most recent frame this process has published.
    #[must_use]
    pub fn last_sequence(&self) -> u64 {
        self.journal.last_sequence()
    }

    /// The journal shared by every session, for tests and diagnostics.
    #[must_use]
    pub fn journal(&self) -> &SharedJournal {
        &self.journal
    }

    /// The fan-out of already-numbered frames.
    #[must_use]
    pub fn frames(&self) -> Arc<FrameBus> {
        Arc::clone(&self.frames)
    }

    /// A clone of the application handle.
    #[must_use]
    pub fn app_clone(&self) -> EngineApp {
        self.app.clone()
    }

    /// A new receiver for the shutdown signal.
    #[must_use]
    pub fn shutdown_subscribe(&self) -> broadcast::Receiver<()> {
        self.shutdown.subscribe()
    }

    /// Signal every live session to send `GoingAway` and stop.
    pub fn shutdown(&self) {
        // A send error only means no session is connected.
        let _ = self.shutdown.send(());
    }

    /// Number of sessions currently able to receive the shutdown signal.
    #[must_use]
    pub fn session_count(&self) -> usize {
        self.shutdown.receiver_count()
    }
}

/// Builds the router serving the push channel.
///
/// The upgrade is mounted on `path` and answers on any method so that a
/// misconfigured client gets a clear rejection instead of a bare 404.
pub fn router(state: WsState, path: &str, allowed_origins: &[String]) -> Router {
    let origins = Arc::new(allowed_origins.to_vec());
    Router::new()
        .route(path, any(upgrade))
        .with_state((state, origins))
}

/// Upgrade handler.
async fn upgrade(
    State((state, origins)): State<(WsState, Arc<Vec<String>>)>,
    headers: HeaderMap,
    upgrade: WebSocketUpgrade,
) -> Response {
    if let Err(reason) = check_origin(&headers, &origins) {
        return (StatusCode::FORBIDDEN, reason).into_response();
    }

    let config = Arc::clone(&state.config);
    let shutdown = state.shutdown.subscribe();
    let app = state.app.clone();
    let journal = state.journal.clone();
    let frames = Arc::clone(&state.frames);

    upgrade
        .max_message_size(config.max_frame_bytes)
        .max_frame_size(config.max_frame_bytes)
        .on_upgrade(move |socket| async move {
            let end = session::run(socket, app, config, journal, frames, shutdown).await;
            tracing::debug!(outcome = end.label(), "websocket session ended");
        })
}

/// Rejects an origin that is not on the allow-list.
///
/// An empty allow-list disables the check, which is the local-first default:
/// the listener binds loopback, and a browser on the same machine is the
/// intended client. A deployment that exposes the port must configure the
/// list.
fn check_origin(headers: &HeaderMap, allowed: &[String]) -> Result<(), String> {
    if allowed.is_empty() {
        return Ok(());
    }
    let Some(origin) = headers.get(header::ORIGIN).and_then(|v| v.to_str().ok()) else {
        // A non-browser client sends no Origin; the allow-list is about
        // browsers, so its absence is not a reason to refuse.
        return Ok(());
    };
    if allowed.iter().any(|candidate| candidate == origin) {
        Ok(())
    } else {
        Err(format!("origin {origin} is not allowed"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_empty_allow_list_accepts_any_origin() {
        let mut headers = HeaderMap::new();
        headers.insert(header::ORIGIN, "http://evil.example".parse().expect("valid"));
        assert!(check_origin(&headers, &[]).is_ok());
    }

    #[test]
    fn a_configured_allow_list_rejects_unknown_origins() {
        let mut headers = HeaderMap::new();
        headers.insert(
            header::ORIGIN,
            "http://localhost:5173".parse().expect("valid"),
        );
        assert!(check_origin(&headers, &["http://localhost:5173".into()]).is_ok());
        assert!(check_origin(&headers, &["http://localhost:3000".into()]).is_err());
    }

    #[test]
    fn a_request_without_origin_is_allowed() {
        let headers = HeaderMap::new();
        assert!(check_origin(&headers, &["http://localhost:5173".into()]).is_ok());
    }

    #[test]
    fn shutdown_is_a_no_op_without_sessions() {
        let state = WsState::new(EngineApp::new(quant_engine::error::BuildInfo::current()), SessionConfig::default());
        assert_eq!(state.session_count(), 0);
        state.shutdown();
    }
}
