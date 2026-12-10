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
pub use hub::{
    BridgeSnapshot, DEFAULT_JOURNAL_CAPACITY, EventJournal, FrameBus, Replay, ReplayOutcome,
    ReplaySnapshot, SharedJournal,
};
pub use session::{SessionConfig, SessionEnd};

use std::sync::Arc;

use axum::Router;
use axum::extract::{State, WebSocketUpgrade};
use axum::http::{HeaderMap, HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::any;
use quant_engine_api::EngineApp;
use quant_engine_api::auth::{AUTH_HEADER, AuthPolicy};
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
    /// The same policy the gRPC listener enforces.
    auth: AuthPolicy,
    shutdown: broadcast::Sender<()>,
}

impl WsState {
    /// Builds the state for one listener.
    ///
    /// `journal_capacity` is the replay ring size. It is passed in rather than
    /// read from `SessionConfig` because the ring is process-wide: every
    /// session writes into the same sequence space, so one session's buffer
    /// settings must not resize it.
    ///
    /// # Errors
    ///
    /// Returns the operating system error when the secure epoch cannot be
    /// generated.
    pub fn new(
        app: EngineApp,
        config: SessionConfig,
        auth: AuthPolicy,
        journal_capacity: usize,
    ) -> std::io::Result<Self> {
        let (shutdown, _) = broadcast::channel(8);
        // One fan-out for every session, so the per-subscriber capacity is the
        // configured backlog. `FrameBus::default()` would pin it to 1024 and
        // leave `websocket.event_buffer` as a number nobody reads.
        let frames = Arc::new(FrameBus::with_capacity(config.frame_buffer));
        Ok(Self {
            app,
            config: Arc::new(config),
            journal: SharedJournal::with_capacity(journal_capacity)?,
            frames,
            auth,
            shutdown,
        })
    }

    /// The authentication policy enforced at the handshake.
    #[must_use]
    pub fn auth(&self) -> &AuthPolicy {
        &self.auth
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

    // The handshake is the only point where a credential can still be read:
    // after the upgrade the protocol carries only frames, and a browser cannot
    // add headers to them. Checking `Ping` here too keeps the policy's own
    // exemption list the single source of truth, rather than a second one that
    // says "the push channel is always open".
    let Some(presented) = handshake_credential(&headers, &upgrade) else {
        if state.auth.is_enforcing() {
            tracing::debug!("websocket handshake refused: no credential");
            return unauthorized().into_response();
        }
        return finish_upgrade(upgrade, state);
    };
    if let Err(error) = state.auth.authorize(PUSH_METHOD, Some(presented.as_str())) {
        tracing::debug!(reason = %error, "websocket handshake refused");
        return unauthorized().into_response();
    }

    finish_upgrade(upgrade, state)
}

/// Upgrades the connection and runs the session.
///
/// Selecting the protocol is part of the upgrade, and it is done here rather
/// than at every call site so there is exactly one place that decides what the
/// response header says.
fn finish_upgrade(mut upgrade: WebSocketUpgrade, state: WsState) -> Response {
    // The *only* value this server ever echoes. It is selected only when the
    // client offered it — RFC 6455 §4.2.2 forbids answering with a protocol the
    // client did not request, and a strict client rejects such a handshake.
    // Since the value is a compile-time constant, selecting it reveals nothing:
    // the token entry is still never echoed (ADR-0013).
    let offered_by_client = upgrade
        .requested_protocols()
        .any(|candidate| candidate == WS_PROTOCOL);
    if offered_by_client {
        upgrade.set_selected_protocol(HeaderValue::from_static(WS_PROTOCOL));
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

/// Pseudo-method naming the push channel for the shared policy.
///
/// It is not a gRPC path, and deliberately so: authentication is by credential,
/// not by method name, and this namespace cannot collide with a real service.
const PUSH_METHOD: &str = "/quant.v1.push/PushChannel";

/// Subprotocol the server always echoes.
///
/// A constant, not a negotiation result: the response header must not depend on
/// what the client sent, or a credential offered as a subprotocol could be
/// reflected back (ADR-0013).
const WS_PROTOCOL: &str = "quant.v1";

/// Prefix marking the subprotocol entry that carries a credential.
///
/// Browsers cannot set a header on `new WebSocket(...)`, so this is the only
/// channel a page has. The server reads it and echoes [`WS_PROTOCOL`] instead.
const TOKEN_PROTOCOL_PREFIX: &str = "quant.token.";

/// Reads the credential out of a handshake.
///
/// Three sources, in order of preference:
///
/// 1. `x-quant-token` — the canonical header, used by native clients;
/// 2. `authorization` — the standard spelling a proxy may normalise to;
/// 3. a `quant.token.<hex>` subprotocol entry — the only one a browser can set.
///
/// The subprotocol value is never echoed: see [`finish_upgrade`].
fn handshake_credential(headers: &HeaderMap, upgrade: &WebSocketUpgrade) -> Option<String> {
    if let Some(value) = header_credential(headers) {
        return Some(value);
    }
    upgrade
        .requested_protocols()
        .filter_map(|value| value.to_str().ok())
        .find_map(|offered| {
            offered
                .strip_prefix(TOKEN_PROTOCOL_PREFIX)
                .and_then(decode_hex)
        })
}

/// Reads a credential from the headers a native client sets.
fn header_credential(headers: &HeaderMap) -> Option<String> {
    headers
        .get(AUTH_HEADER)
        .or_else(|| headers.get(header::AUTHORIZATION))
        .and_then(|value| value.to_str().ok())
        .map(str::to_owned)
}

/// Decodes a lowercase-or-uppercase hex string into text.
///
/// Hex rather than base64 because RFC 7230 `tchar` excludes `=`, `+`, `/` and
/// `"`: a base64 token would be an invalid subprotocol, and a strict client
/// would refuse to send it. Decoding by hand keeps this crate free of a base64
/// dependency for six lines of arithmetic.
fn decode_hex(encoded: &str) -> Option<String> {
    if encoded.is_empty() || encoded.len() % 2 != 0 {
        return None;
    }
    let bytes = encoded.as_bytes();
    let mut out = Vec::with_capacity(bytes.len() / 2);
    for pair in bytes.chunks_exact(2) {
        let high = hex_digit(pair[0])?;
        let low = hex_digit(pair[1])?;
        out.push(high * 16 + low);
    }
    // A credential is text by construction; rejecting invalid UTF-8 here means
    // a malformed entry is "no credential offered" rather than a failed compare.
    String::from_utf8(out).ok()
}

/// One hex digit, or `None` if the byte is not one.
fn hex_digit(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

/// A 401 that reveals nothing about why the handshake failed.
fn unauthorized() -> Response {
    (
        StatusCode::UNAUTHORIZED,
        [(header::WWW_AUTHENTICATE, "Token")],
        "authentication required",
    )
        .into_response()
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

    /// A policy in front of the handshake, so the refusal test below cannot
    /// pass by accident on an open policy.
    fn enforcing() -> AuthPolicy {
        AuthPolicy::shared("a-token-long-enough", Vec::new())
    }

    #[test]
    fn an_enforcing_policy_refuses_a_handshake_without_a_credential() {
        let mut headers = HeaderMap::new();
        assert!(
            enforcing()
                .authorize(PUSH_METHOD, header_credential(&headers).as_deref())
                .is_err()
        );
        headers.insert(AUTH_HEADER, "a-token-long-enough".parse().expect("valid"));
        assert!(
            enforcing()
                .authorize(PUSH_METHOD, header_credential(&headers).as_deref())
                .is_ok()
        );
    }

    #[test]
    fn an_empty_allow_list_accepts_any_origin() {
        let mut headers = HeaderMap::new();
        headers.insert(
            header::ORIGIN,
            "http://evil.example".parse().expect("valid"),
        );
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
        let state = WsState::new(
            EngineApp::new(quant_engine::error::BuildInfo::current()),
            SessionConfig::default(),
            AuthPolicy::open(),
            DEFAULT_JOURNAL_CAPACITY,
        )
        .expect("epoch generation uses the OS random source");
        assert_eq!(state.session_count(), 0);
        state.shutdown();
    }

    #[test]
    fn the_push_channel_is_not_an_exempt_method_by_default() {
        // The pseudo-method must not slip into an exemption list: a deployment
        // that exempts every gRPC method still has to present a token here, or
        // the push channel would be the open door next to a locked one.
        let policy = AuthPolicy::shared("a-token-long-enough", vec!["/anything/Else".into()]);
        assert!(policy.authorize(PUSH_METHOD, None).is_err());
        assert!(
            policy
                .authorize(PUSH_METHOD, Some("a-token-long-enough"))
                .is_ok()
        );
    }
    #[test]
    fn a_handshake_credential_is_read_from_either_header() {
        let mut headers = HeaderMap::new();
        headers.insert(AUTH_HEADER, "a-token".parse().expect("valid"));
        assert_eq!(header_credential(&headers).as_deref(), Some("a-token"));

        let mut headers = HeaderMap::new();
        headers.insert(
            header::AUTHORIZATION,
            "Bearer a-token".parse().expect("valid"),
        );
        assert_eq!(
            header_credential(&headers).as_deref(),
            Some("Bearer a-token")
        );

        assert!(header_credential(&HeaderMap::new()).is_none());
    }

    #[test]
    fn a_hex_subprotocol_round_trips_into_the_token() {
        // "s3cret" in lowercase hex — the shape a browser sends.
        assert_eq!(decode_hex("733363726574").as_deref(), Some("s3cret"));
        assert_eq!(
            decode_hex("733363726574".to_uppercase().as_str()).as_deref(),
            Some("s3cret")
        );
        // An empty token is not a credential, and a truncated byte is not hex.
        assert!(decode_hex("").is_none());
        assert!(decode_hex("733").is_none());
        assert!(decode_hex("7").is_none());
        // A non-hex character rejects the whole entry rather than truncating it.
        assert!(decode_hex("7333637265zz").is_none());
    }

    #[test]
    fn the_token_prefix_is_not_a_protocol_the_server_would_echo() {
        // The echo is a constant, so nothing a client offers can appear in the
        // response. This pins that relationship rather than the constant's value.
        assert_ne!(WS_PROTOCOL, TOKEN_PROTOCOL_PREFIX);
        assert!(!WS_PROTOCOL.starts_with(TOKEN_PROTOCOL_PREFIX));
        assert!(format!("{TOKEN_PROTOCOL_PREFIX}733363726574").starts_with(TOKEN_PROTOCOL_PREFIX));
    }
}
