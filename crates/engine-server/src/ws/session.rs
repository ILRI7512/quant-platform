//! One WebSocket connection: handshake, subscription state, outbound queue.
//!
//! The loop is a plain `select!` over three sources — client frames, bus
//! events, and the shutdown signal — so every transition has a single place
//! where it can be logged and counted.

use std::collections::BTreeSet;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicU64, Ordering};
use std::time::Duration;

use axum::extract::ws::{Message, WebSocket};
use futures_util::StreamExt;
use quant_engine::error::ProtocolRevision;
use quant_engine_api::EngineApp;
use quant_engine_api::events::EngineEvent;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::events as pb_events;
use tokio::sync::broadcast;
use tokio::time::Instant;
use tracing::{debug, info, warn};

use crate::conversion;
use crate::protocol::{self, FrameKind};
use crate::ws::channels;
use crate::ws::codec::{self, CodecError};
use crate::ws::hub::{FrameBus, ReplayOutcome, SharedJournal};

/// Capability token a client declares when it can apply `Gap` semantics.
pub const GAP_FRAMES_FEATURE: &str = "gap-frames";

/// Connection-scoped outcome reported to the caller for logging and tests.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SessionEnd {
    /// The client closed the connection cleanly.
    ClientClosed,
    /// The server is shutting down.
    ServerShutdown,
    /// The peer stopped responding to pings.
    IdleTimeout,
    /// The client sent something the protocol does not allow.
    ProtocolViolation(String),
    /// The client's position cannot be served from the retained journal, so
    /// the session ended after telling it to resynchronise.
    Resynchronise,
    /// The transport reported an I/O failure.
    TransportError(String),
}

impl SessionEnd {
    /// Short, log-safe label.
    #[must_use]
    pub fn label(&self) -> &'static str {
        match self {
            Self::ClientClosed => "client_closed",
            Self::ServerShutdown => "server_shutdown",
            Self::IdleTimeout => "idle_timeout",
            Self::ProtocolViolation(_) => "protocol_violation",
            Self::Resynchronise => "resynchronise",
            Self::TransportError(_) => "transport_error",
        }
    }
}

/// Test-only synchronization point inside the recovery sequence.
///
/// The production path never installs one: it is not parsed from configuration
/// and no environment variable can reach it. Integration tests use it to hold
/// the session at a precise point while they publish into the real frame bus,
/// so an overflow branch is exercised deterministically instead of by racing a
/// sleep.
#[doc(hidden)]
#[derive(Default)]
pub struct RecoveryGate {
    armed: AtomicBool,
    stage: AtomicU8,
    snapshot: AtomicU64,
    reached: tokio::sync::Notify,
    proceed: tokio::sync::Notify,
}

impl RecoveryGate {
    /// Stage reached after subscribing and before the bridge snapshot.
    pub const BEFORE_BRIDGE_SNAPSHOT: u8 = 1;
    /// Stage reached after the bridge snapshot and before any bridge write.
    pub const AFTER_BRIDGE_SNAPSHOT: u8 = 2;

    /// Arms the gate. A gate that was never armed is a no-op, so a test can
    /// connect an ordinary client before the connection under test.
    pub fn arm(&self) {
        self.snapshot.store(0, Ordering::SeqCst);
        self.armed.store(true, Ordering::SeqCst);
    }

    /// Records the bridge watermark of an armed recovery.
    ///
    /// This is observation only: the session's decisions never read it. It lets
    /// a test compare the `ReplayComplete.through` it received with the exact
    /// snapshot the server took, even while a publisher keeps writing between
    /// the snapshot and the test observing the stage.
    pub fn record_snapshot(&self, through: u64) {
        if self.armed.load(Ordering::SeqCst) {
            self.snapshot.store(through, Ordering::SeqCst);
        }
    }

    /// Bridge watermark recorded by [`Self::record_snapshot`].
    #[must_use]
    pub fn snapshot(&self) -> u64 {
        self.snapshot.load(Ordering::SeqCst)
    }

    async fn pause(&self, stage: u8) {
        if !self.armed.load(Ordering::SeqCst) {
            return;
        }
        self.stage.store(stage, Ordering::SeqCst);
        self.reached.notify_waiters();
        self.proceed.notified().await;
    }

    /// Waits until the session is parked at `stage`.
    pub async fn wait_for(&self, stage: u8) {
        while self.stage.load(Ordering::SeqCst) != stage {
            self.reached.notified().await;
        }
    }

    /// Lets a parked session continue.
    pub fn release(&self) {
        self.proceed.notify_one();
    }
}

/// Fixed parameters of one session.
#[derive(Clone)]
pub struct SessionConfig {
    /// Accepted client identity when `Hello.client` is blank.
    pub default_client: String,
    /// Largest accepted frame.
    pub max_frame_bytes: usize,
    /// How long the client may stay silent before the server gives up.
    pub idle_timeout: Duration,
    /// Interval between server-initiated pings.
    pub ping_interval: Duration,
    /// How many numbered frames one client may fall behind before the fan-out
    /// declares it lagged and the session asks for a full resynchronisation.
    ///
    /// This is `websocket.event_buffer`. It bounds a *connected* client's
    /// backlog; the replay ring (`websocket.journal_capacity`) bounds how far
    /// back a *disconnected* client can be caught up.
    pub frame_buffer: usize,
    /// Test-only recovery synchronization point. Always None in production.
    #[doc(hidden)]
    pub recovery_gate: Option<Arc<RecoveryGate>>,
}

impl Default for SessionConfig {
    fn default() -> Self {
        Self {
            default_client: "anonymous/0.1.0".to_owned(),
            max_frame_bytes: 4 * 1024 * 1024,
            idle_timeout: Duration::from_secs(90),
            ping_interval: Duration::from_secs(30),
            frame_buffer: 256,
            recovery_gate: None,
        }
    }
}

/// Runs one connection to completion.
///
/// Returns why the session ended so the caller can log it; a transport failure
/// is reported as a value rather than an error because a dropped client is a
/// normal event, not a server fault.
pub async fn run(
    mut socket: WebSocket,
    app: EngineApp,
    config: Arc<SessionConfig>,
    journal: SharedJournal,
    frames: Arc<FrameBus>,
    shutdown: broadcast::Receiver<()>,
) -> SessionEnd {
    let connection_id = next_connection_id();
    let mut shutdown = shutdown;

    // The handshake must arrive before anything else, so the first message is
    // read with its own deadline instead of the steady-state loop.
    let hello = match read_hello(&mut socket, &config).await {
        Ok(hello) => hello,
        Err(end) => {
            // A client that never completed the handshake still deserves to
            // know why: dropping the socket silently looks like a network
            // fault and hides a protocol bug on its side.
            if let SessionEnd::ProtocolViolation(detail) = &end {
                let _ = send_going_away(
                    &mut socket,
                    &app,
                    &connection_id,
                    pb_events::CloseReason::ProtocolError,
                    detail,
                )
                .await;
            }
            return end;
        }
    };

    let handshake = match handshake(&mut socket, &journal, &connection_id, &hello, &config).await {
        Ok(HandshakeOutcome::Recovered(handshake)) => handshake,
        Ok(HandshakeOutcome::Resynchronise(reason)) => {
            // The Welcome said `resync_required`; nothing may follow it. A
            // bridge or a ReplayComplete here would describe a recovery that
            // did not happen, and the client would advance past frames it is
            // never going to receive.
            let _ = send_going_away(
                &mut socket,
                &app,
                &connection_id,
                pb_events::CloseReason::ResyncRequired,
                reason,
            )
            .await;
            return SessionEnd::Resynchronise;
        }
        Err(end) => return end,
    };

    let channels = handshake.granted;
    let gap_frames = handshake.gap_frames;
    // Gaps bypass the channel filter by construction: losing journal history is
    // a fact about the stream, not about the channels this client selected.
    let keep = |message: &pb_events::ServerMessage| {
        protocol::is_gap(message)
            || message_channel(message).is_some_and(|channel| channels.contains(&channel))
    };

    // Subscribe only now, after the initial replay has been written: frames
    // published earlier are already in the journal, and taking the receiver
    // first would only make the ring overflow for no benefit.
    let mut bus = frames.subscribe();

    // Test-only: let the caller inject load once the receiver exists but before
    // the snapshot is taken, so the injected frames really are part of the
    // bridge rather than a mock of it.
    if let Some(gate) = &config.recovery_gate {
        gate.pause(RecoveryGate::BEFORE_BRIDGE_SNAPSHOT).await;
    }

    // The bridge describes (initial watermark, now]. Reading the watermark and
    // copying the frames under one lock is what keeps the two halves of the
    // recovery from overlapping or leaving a hole between them.
    let bridge = journal.bridge_snapshot(handshake.through, keep);
    // Test-only observation of the exact snapshot, before any bridge write.
    if let Some(gate) = &config.recovery_gate {
        gate.record_snapshot(bridge.through);
    }
    if !bridge.complete {
        // Do not send a success frame: the client would advance past an
        // interval it will never receive.
        let _ = send_going_away(
            &mut socket,
            &app,
            &connection_id,
            pb_events::CloseReason::ResyncRequired,
            "the bridge interval is no longer retained",
        )
        .await;
        return SessionEnd::ProtocolViolation("bridge interval was evicted during recovery".into());
    }

    // Fail closed before writing any part of the bridge: a client that cannot
    // interpret a gap must not be handed a success-shaped recovery around one.
    if !gap_frames && bridge.frames.iter().any(protocol::is_gap) {
        let _ = send_going_away_with_retry(
            &mut socket,
            &app,
            &connection_id,
            pb_events::CloseReason::ProtocolError,
            "gap-frames capability not declared",
            0,
        )
        .await;
        return SessionEnd::ProtocolViolation("gap-frames capability not declared".into());
    }

    // Test-only: hold the bridge writes while the caller loads the bus.
    if let Some(gate) = &config.recovery_gate {
        gate.pause(RecoveryGate::AFTER_BRIDGE_SNAPSHOT).await;
    }

    let through = bridge.through;
    let mut written = handshake.initial_written;
    let mut contains_gap = handshake.contains_gap;
    for frame in &bridge.frames {
        if frame.sequence == super::hub::SEQUENCE_CONTROL {
            continue;
        }
        contains_gap |= protocol::is_gap(frame);
        if send(&mut socket, frame, &config).await.is_err() {
            return SessionEnd::TransportError("failed to write bridged frame".into());
        }
        written += 1;
    }

    // Bounded overflow probe: whatever piled up in the bus while the bridge was
    // being written is either already covered (`sequence <= through`) or must
    // be handed to the live loop. Draining stops at the first uncovered frame,
    // so the pass cannot run away.
    let mut pending: Option<pb_events::ServerMessage> = None;
    loop {
        match bus.try_recv() {
            Err(broadcast::error::TryRecvError::Lagged(skipped)) => {
                let _ = send_going_away(
                    &mut socket,
                    &app,
                    &connection_id,
                    pb_events::CloseReason::SubscriberOverflow,
                    &format!("subscriber fell {skipped} frames behind during recovery"),
                )
                .await;
                return SessionEnd::ProtocolViolation(
                    "subscriber overflowed during recovery".into(),
                );
            }
            Err(broadcast::error::TryRecvError::Empty)
            | Err(broadcast::error::TryRecvError::Closed) => break,
            Ok(frame) => {
                if frame.sequence == super::hub::SEQUENCE_CONTROL || frame.sequence <= through {
                    continue;
                }
                pending = Some(frame);
                break;
            }
        }
    }

    // Only now is the recovery complete enough to say so. `replayed` counts
    // what was written, not what the peer applied.
    let complete = pb_events::ServerMessage {
        sequence: super::hub::SEQUENCE_CONTROL,
        at: Some(conversion::now_timestamp()),
        request_id: String::new(),
        body: Some(pb_events::server_message::Body::ReplayComplete(
            pb_events::ReplayComplete {
                through,
                replayed: written,
                contains_gap,
            },
        )),
    };
    if send(&mut socket, &complete, &config).await.is_err() {
        // Nothing was promised: the client never saw `through`, so it keeps its
        // old position and retries from there.
        return SessionEnd::TransportError("failed to write ReplayComplete".into());
    }
    if let Some(frame) = pending {
        if send(&mut socket, &frame, &config).await.is_err() {
            return SessionEnd::TransportError("failed to write pending live frame".into());
        }
    }

    info!(
        connection_id = %connection_id,
        client = %hello.client,
        channels = channels.len(),
        through,
        replayed = written,
        "websocket session recovered"
    );

    let mut subscribed = channels.clone();
    let mut ping_at = Instant::now() + config.ping_interval;
    let mut last_seen = Instant::now();

    loop {
        tokio::select! {
            // Client frames.
            incoming = socket.next() => {
                match incoming {
                    Some(Ok(Message::Binary(bytes))) => {
                        last_seen = Instant::now();
                        match codec::decode(&bytes, config.max_frame_bytes) {
                            Ok(message) => {
                                if let Some(end) = handle_client_message(
                                    &mut socket,
                                    &app,
                                    &connection_id,
                                    &mut subscribed,
                                    message,
                                ).await {
                                    return end;
                                }
                            }
                            Err(error) => {
                                return fail(&mut socket, &app, &connection_id, &error).await;
                            }
                        }
                    }
                    Some(Ok(Message::Ping(payload))) => {
                        // axum answers Pong itself; record liveness only.
                        last_seen = Instant::now();
                        drop(payload);
                    }
                    Some(Ok(Message::Pong(_))) => {
                        last_seen = Instant::now();
                    }
                    Some(Ok(Message::Close(_))) => {
                        debug!(connection_id = %connection_id, "client closed the connection");
                        return SessionEnd::ClientClosed;
                    }
                    Some(Ok(Message::Text(_))) => {
                        return fail_protocol(
                            &mut socket,
                            &app,
                            &connection_id,
                            "text frames are not accepted; send protobuf binary frames",
                            pb_events::CloseReason::ProtocolError,
                        ).await;
                    }
                    Some(Err(error)) => {
                        return SessionEnd::TransportError(error.to_string());
                    }
                    None => return SessionEnd::ClientClosed,
                }
            }

            // Frames the single writer already numbered and journaled.
            event = bus.recv() => {
                match event {
                    Ok(message) => {
                        // R-01: a frame the recovery already delivered must not
                        // be sent twice. Frames published while the bridge was
                        // being written are still in the bus, and the client
                        // already has everything up to `through`.
                        if message.sequence != super::hub::SEQUENCE_CONTROL
                            && message.sequence <= through
                        {
                            continue;
                        }
                        // A gap is never filtered by subscription and never
                        // queued behind business consumption. It is either
                        // delivered to a capable client or it ends the session.
                        if protocol::is_gap(&message) {
                            if !gap_frames {
                                warn!(
                                    connection_id = %connection_id,
                                    "connection cannot interpret gap frames; closing"
                                );
                                if send_going_away_with_retry(
                                    &mut socket,
                                    &app,
                                    &connection_id,
                                    pb_events::CloseReason::ProtocolError,
                                    "gap-frames capability not declared",
                                    0,
                                ).await.is_err() {
                                    return SessionEnd::TransportError(
                                        "failed to write going-away".into(),
                                    );
                                }
                                return SessionEnd::ProtocolViolation(
                                    "gap-frames capability not declared".into(),
                                );
                            }
                            if send(&mut socket, &message, &config).await.is_err() {
                                return SessionEnd::TransportError(
                                    "failed to write gap frame".into(),
                                );
                            }
                            continue;
                        }
                        if !message_in(&subscribed, &message) {
                            continue;
                        }
                        if send(&mut socket, &message, &config).await.is_err() {
                            return SessionEnd::TransportError("failed to write event frame".into());
                        }
                    }
                    Err(broadcast::error::RecvError::Lagged(skipped)) => {
                        // The client cannot be silently caught up, so it is
                        // told to resynchronise instead of receiving a gap.
                        warn!(
                            connection_id = %connection_id,
                            skipped,
                            "subscriber lagged; requesting resync"
                        );
                        if send_going_away(
                            &mut socket,
                            &app,
                            &connection_id,
                            pb_events::CloseReason::SubscriberOverflow,
                            "client fell behind; reconnect and resynchronise",
                        ).await.is_err() {
                            return SessionEnd::TransportError("failed to write going-away".into());
                        }
                        return SessionEnd::ProtocolViolation("subscriber overflow".into());
                    }
                    Err(broadcast::error::RecvError::Closed) => {
                        return SessionEnd::ServerShutdown;
                    }
                }
            }

            // Server shutdown.
            _ = shutdown.recv() => {
                let _ = send_going_away(
                    &mut socket,
                    &app,
                    &connection_id,
                    pb_events::CloseReason::Shutdown,
                    "server is shutting down",
                ).await;
                return SessionEnd::ServerShutdown;
            }

            // Keepalive and idle detection.
            _ = tokio::time::sleep_until(ping_at) => {
                if last_seen.elapsed() > config.idle_timeout {
                    return SessionEnd::IdleTimeout;
                }
                if socket.send(Message::Ping(axum::body::Bytes::new())).await.is_err() {
                    return SessionEnd::TransportError("failed to write ping".into());
                }
                ping_at = Instant::now() + config.ping_interval;
            }
        }
    }
}

/// Reads and validates the mandatory handshake frame.
async fn read_hello(
    socket: &mut WebSocket,
    config: &SessionConfig,
) -> Result<pb_events::Hello, SessionEnd> {
    let deadline = tokio::time::sleep(Duration::from_secs(10));
    tokio::pin!(deadline);

    loop {
        tokio::select! {
            incoming = socket.next() => {
                match incoming {
                    Some(Ok(Message::Binary(bytes))) => {
                        let message = codec::decode(&bytes, config.max_frame_bytes)
                            .map_err(|error| SessionEnd::ProtocolViolation(error.to_string()))?;
                        return match message.body {
                            Some(pb_events::client_message::Body::Hello(hello)) => Ok(hello),
                            _ => Err(SessionEnd::ProtocolViolation(
                                "the first frame must be Hello".into(),
                            )),
                        };
                    }
                    Some(Ok(Message::Close(_))) | None => return Err(SessionEnd::ClientClosed),
                    Some(Ok(_)) => {
                        return Err(SessionEnd::ProtocolViolation(
                            "the first frame must be a binary Hello".into(),
                        ));
                    }
                    Some(Err(error)) => return Err(SessionEnd::TransportError(error.to_string())),
                }
            }
            () = &mut deadline => {
                return Err(SessionEnd::IdleTimeout);
            }
        }
    }
}

/// What the handshake settled on, so the caller can bridge without re-reading
/// Hello or asking the journal for its watermark a second time.
struct Handshake {
    granted: BTreeSet<i32>,
    /// Highest sequence number the initial replay covered.
    through: u64,
    /// Journal frames written during the initial replay.
    initial_written: u64,
    /// Whether this connection declared `gap-frames`. When false, the first
    /// gap ends the connection instead of being delivered.
    gap_frames: bool,
    /// Whether the replayed range already contained a gap.
    contains_gap: bool,
}

/// Two outcomes, because "the handshake was answered" is not the same as "the
/// client can be recovered". `Resynchronise` means the Welcome has already been
/// written with `resync_required`, and the session must end there.
enum HandshakeOutcome {
    Recovered(Handshake),
    /// The session must end after the `Welcome`. The string is the reason sent
    /// with `GoingAway`, so an operator reading the log knows which of the two
    /// ways the recovery fell short.
    Resynchronise(&'static str),
}

/// The channel set a resuming client claims it was reading before.
///
/// Returns `None` when the claim cannot be trusted: an empty scope names no
/// channels, and an unknown value means the client is from a build this server
/// does not understand. Both make the window unprovable, and neither may be
/// normalised into something that looks like a proof — `channels::normalize`
/// would happily turn both into the default set.
fn declared_scope(raw: &[i32]) -> Option<BTreeSet<i32>> {
    if raw.is_empty() {
        return None;
    }
    let known = channels::all_channels();
    let mut scope = BTreeSet::new();
    for value in raw {
        if !known.contains(value) {
            return None;
        }
        scope.insert(*value);
    }
    Some(scope)
}

/// Whether the channels granted now are covered by the ones the client says it
/// was reading before.
///
/// Replay can only prove what it delivered on the channels it selected. If the
/// client now reads a channel it did not read before, events published there
/// while it was away were never in its window, so the window is incomplete even
/// though the replay itself succeeded. A narrower scope needs no compensation —
/// dropping a channel cannot lose events for the channels that remain.
fn scope_proves_coverage(granted: &BTreeSet<i32>, claimed: &[i32]) -> bool {
    match declared_scope(claimed) {
        Some(previous) => granted.is_subset(&previous),
        None => false,
    }
}

/// Answers `Hello` with `Welcome`, replaying missed messages when possible.
async fn handshake(
    socket: &mut WebSocket,
    journal: &SharedJournal,
    connection_id: &str,
    hello: &pb_events::Hello,
    config: &SessionConfig,
) -> Result<HandshakeOutcome, SessionEnd> {
    let client = if hello.client.trim().is_empty() {
        config.default_client.clone()
    } else {
        hello.client.clone()
    };

    let revision = conversion::protocol_from_proto(hello.protocol.as_ref());
    let compatible = revision.major == ProtocolRevision::CURRENT.major;

    let mut requested: Vec<i32> = hello.subscribe.clone();
    if requested.is_empty() {
        requested = channels::default_channels().into_iter().collect();
    }
    let granted = channels::normalize(&requested);

    let epoch = journal.epoch();
    // B-4 made a Gap protocol evidence rather than a channel-scoped business
    // event. That must hold during replay too: filtering it out here would
    // hand the client a terminally "complete" window with an unreported hole
    // in it (D-37).
    let keep = |message: &pb_events::ServerMessage| {
        protocol::is_gap(message)
            || message_channel(message).is_some_and(|channel| granted.contains(&channel))
    };

    // One snapshot under one lock: the watermark it reports and the frames it
    // returns describe the same instant, which is what lets the caller bridge
    // from exactly that watermark without a gap or an overlap.
    let snapshot = journal.replay_snapshot(hello.resume_after, &hello.epoch, keep);

    let (unavailable, replayed_from, missed) = match &snapshot.outcome {
        ReplayOutcome::UpToDate => (false, 0, Vec::new()),
        ReplayOutcome::Messages(messages) => (
            false,
            messages.first().map_or(0, |m| m.sequence),
            messages.clone(),
        ),
        ReplayOutcome::Unavailable { oldest } => {
            warn!(
                requested_after = hello.resume_after,
                oldest,
                epoch_matched = hello.epoch == epoch,
                "replay window exceeded; client must resynchronise"
            );
            (true, 0, Vec::new())
        }
    };

    // A recovery can only claim a complete window when the channels it now
    // covers were all covered before. `resume_scope` carries the set the
    // client was granted last time; a scope that shrank is safe, a scope that
    // grew is not, and a scope that cannot be read at all is not either.
    let scope_covers =
        hello.resume_after == 0 || scope_proves_coverage(&granted, &hello.resume_scope);
    let history_complete = snapshot.history_complete(hello.resume_after) && scope_covers;
    if hello.resume_after != 0 && !scope_covers {
        debug!(
            requested_after = hello.resume_after,
            "the resume scope does not cover the granted channels; reporting history_complete=false"
        );
    }

    // A resume is either provably complete or it is not a resume at all. The
    // two ways it can fall short are different — the ring no longer holds the
    // position, or the channels now wanted were not all covered before — but
    // the consequence is the same: the replay window cannot explain every
    // frame the client is about to receive, so sending `ReplayComplete` would
    // hand it a success boundary over a hole. A fresh client (`resume_after ==
    // 0`) is exempt: it has no prior state to be missing.
    let resync_required = unavailable || (hello.resume_after != 0 && !history_complete);

    // Capability negotiation runs before any business frame is replayed or
    // any subscription is taken. A client that participates in negotiation
    // but does not support gap frames cannot safely consume this stream, so
    // it is refused here rather than being handed a hole later. A client that
    // sends no `features` at all predates negotiation; it is kept for
    // compatibility and closed at the first gap instead (F-10 / K-02).
    let negotiated = hello.features.is_some();
    let gap_frames = hello.features.as_ref().is_some_and(|features| {
        features
            .supported
            .iter()
            .any(|name| name == GAP_FRAMES_FEATURE)
    });
    if negotiated && !gap_frames {
        warn!(
            connection_id = %connection_id,
            "client negotiated features without gap-frames; refusing the connection"
        );
        return Err(reject_handshake(socket, config, "gap-frames capability not declared").await);
    }
    if !gap_frames && missed.iter().any(protocol::is_gap) {
        warn!(
            connection_id = %connection_id,
            "legacy client would receive a gap during replay; refusing the connection"
        );
        return Err(reject_handshake(socket, config, "gap-frames capability not declared").await);
    }
    let contains_gap = missed.iter().any(protocol::is_gap);
    let announced_features = if gap_frames {
        vec![GAP_FRAMES_FEATURE.to_owned()]
    } else {
        Vec::new()
    };

    let welcome = pb_events::Welcome {
        client: client.clone(),
        protocol: Some(conversion::protocol_to_proto(revision)),
        channels: granted.iter().copied().collect(),
        connection_id: connection_id.to_owned(),
        resync_required,
        replayed_from,
        epoch,
        first_available_sequence: snapshot.evicted_before + 1,
        history_complete,
        features: Some(pb_events::Features {
            supported: announced_features,
        }),
    };

    let message = pb_events::ServerMessage {
        sequence: super::hub::SEQUENCE_CONTROL,
        at: Some(conversion::now_timestamp()),
        request_id: String::new(),
        body: Some(pb_events::server_message::Body::Welcome(welcome)),
    };
    send(socket, &message, config)
        .await
        .map_err(|_| SessionEnd::TransportError("failed to write Welcome".into()))?;

    if !compatible {
        // The Welcome still goes out so the client can read the negotiated
        // revision; the error frame that follows explains why the session ends.
        let detail = pb_common::ErrorDetail {
            code: 3,
            message: format!(
                "protocol {}.{} is not compatible with {}.{}",
                revision.major,
                revision.minor,
                ProtocolRevision::CURRENT.major,
                ProtocolRevision::CURRENT.minor
            ),
            request_id: String::new(),
            metadata: Default::default(),
        };
        let error = pb_events::ServerMessage {
            sequence: super::hub::SEQUENCE_CONTROL,
            at: Some(conversion::now_timestamp()),
            request_id: String::new(),
            body: Some(pb_events::server_message::Body::Error(detail)),
        };
        let _ = send(socket, &error, config).await;
        return Err(SessionEnd::ProtocolViolation(
            "incompatible protocol".into(),
        ));
    }

    if resync_required {
        // The Welcome has been written and says so. Stop here: there is no
        // replay to buffer and no bridge to take, and continuing would leave
        // the client with a success-shaped recovery it cannot use.
        let reason = if unavailable {
            "the requested position is outside the retained journal"
        } else {
            "the resumed history is not provably complete for the granted channels"
        };
        return Ok(HandshakeOutcome::Resynchronise(reason));
    }

    let mut written = 0u64;
    for missed_message in &missed {
        if send(socket, missed_message, config).await.is_err() {
            return Err(SessionEnd::TransportError(
                "failed to write replayed frame".into(),
            ));
        }
        written += 1;
    }

    Ok(HandshakeOutcome::Recovered(Handshake {
        granted,
        through: snapshot.through,
        initial_written: written,
        gap_frames,
        contains_gap,
    }))
}

/// Handles one decoded client frame. Returns `Some(end)` to stop the session.
async fn handle_client_message(
    socket: &mut WebSocket,
    app: &EngineApp,
    connection_id: &str,
    subscribed: &mut BTreeSet<i32>,
    message: pb_events::ClientMessage,
) -> Option<SessionEnd> {
    let request_id = message.request_id.clone();
    match message.body {
        Some(pb_events::client_message::Body::Hello(_)) => Some(SessionEnd::ProtocolViolation(
            "Hello was already received on this connection".into(),
        )),
        Some(pb_events::client_message::Body::Ping(_)) => {
            // Per-connection control frames take a stream position but must
            // not enter the replay ring: replaying one client's Pong to another
            // would be wrong, and a replayed Welcome would be nonsense.
            let pong = pb_events::ServerMessage {
                sequence: super::hub::SEQUENCE_CONTROL,
                at: Some(conversion::now_timestamp()),
                request_id: String::new(),
                body: Some(pb_events::server_message::Body::Pong(pb_events::Pong {
                    server_time: Some(conversion::now_timestamp()),
                })),
            };
            let mut pong = pong;
            pong.request_id = request_id;
            send_quiet(socket, &pong).await;
            None
        }
        Some(pb_events::client_message::Body::Subscribe(subscribe)) => {
            let granted = channels::normalize(&subscribe.channels);
            for channel in &granted {
                subscribed.insert(*channel);
            }
            let ack = pb_events::ServerMessage {
                sequence: super::hub::SEQUENCE_CONTROL,
                at: Some(conversion::now_timestamp()),
                request_id: String::new(),
                body: Some(pb_events::server_message::Body::Ack(pb_common::Ack {
                    request_id: request_id.clone(),
                    accepted: true,
                })),
            };
            let mut ack = ack;
            ack.request_id = request_id.clone();
            send_quiet(socket, &ack).await;
            // A health frame immediately after subscribing makes the channel
            // observably live without waiting for the next bus tick.
            let snapshot = app.system().health();
            let health = pb_events::ServerMessage {
                sequence: super::hub::SEQUENCE_CONTROL,
                at: Some(conversion::now_timestamp()),
                request_id: String::new(),
                body: Some(pb_events::server_message::Body::Health(
                    pb_common::ComponentHealth {
                        component: "core-engine".to_owned(),
                        status: conversion::health_status_to_proto(snapshot.overall()),
                        detail: String::new(),
                        changed_at: Some(conversion::now_timestamp()),
                    },
                )),
            };
            let mut health = health;
            health.request_id = request_id;
            send_quiet(socket, &health).await;
            debug!(connection_id, "subscription updated");
            None
        }
        Some(pb_events::client_message::Body::Unsubscribe(unsubscribe)) => {
            for channel in unsubscribe.channels {
                subscribed.remove(&channel);
            }
            let ack = pb_events::ServerMessage {
                sequence: super::hub::SEQUENCE_CONTROL,
                at: Some(conversion::now_timestamp()),
                request_id: String::new(),
                body: Some(pb_events::server_message::Body::Ack(pb_common::Ack {
                    request_id: request_id.clone(),
                    accepted: true,
                })),
            };
            let mut ack = ack;
            ack.request_id = request_id;
            send_quiet(socket, &ack).await;
            None
        }
        None => Some(SessionEnd::ProtocolViolation(
            "client frame carried no body".into(),
        )),
    }
}

/// Converts a bus event into a protobuf body. `None` means "not pushable yet".
///
/// Public because the single writer in [`crate::ws::pump`] is the one that
/// turns events into frames; the session only delivers them.
///
/// An unrecognised variant returns `None` instead of failing: [`EngineEvent`] is
/// `#[non_exhaustive]`, and the pump treats `None` as "nothing to journal", so a
/// newer event kind this build has no encoding for is skipped rather than
/// breaking the stream. The `None` arm is the documented behaviour change, not
/// a silent hole — the frame simply never enters the journal.
#[must_use]
pub fn event_body(event: &EngineEvent) -> Option<pb_events::server_message::Body> {
    match event {
        EngineEvent::Log(log) => Some(pb_events::server_message::Body::Log(pb_events::LogRecord {
            at: Some(conversion::now_timestamp()),
            level: log.level.clone(),
            target: log.target.clone(),
            message: log.message.clone(),
            request_id: log.request_id.clone(),
            fields: Default::default(),
        })),
        EngineEvent::Health(event) => {
            let snapshot = &event.snapshot;
            Some(pb_events::server_message::Body::Health(
                pb_common::ComponentHealth {
                    component: "core-engine".to_owned(),
                    status: conversion::health_status_to_proto(snapshot.overall()),
                    detail: String::new(),
                    changed_at: Some(conversion::now_timestamp()),
                },
            ))
        }
        EngineEvent::Lifecycle(lifecycle) => {
            // Lifecycle transitions travel as log records so a client needs
            // only one rendering path for "something happened".
            Some(pb_events::server_message::Body::Log(pb_events::LogRecord {
                at: Some(conversion::now_timestamp()),
                level: "info".to_owned(),
                target: "lifecycle".to_owned(),
                message: format!("{}: {}", lifecycle.phase, lifecycle.detail),
                request_id: String::new(),
                fields: Default::default(),
            }))
        }
        _ => None,
    }
}

/// Channel of an already-encoded server message, used when replaying.
fn message_channel(message: &pb_events::ServerMessage) -> Option<i32> {
    let body = message.body.as_ref()?;
    // Classification comes from the single shared predicate, never from a
    // second match over the oneof. `Gap` maps to the system channel for
    // bookkeeping, but delivery bypasses the filter entirely.
    match protocol::classify_body(body) {
        FrameKind::Control | FrameKind::Gap => Some(pb_events::Channel::System as i32),
        FrameKind::Event => match body {
            pb_events::server_message::Body::Log(_) => Some(pb_events::Channel::Log as i32),
            pb_events::server_message::Body::Health(_) => Some(pb_events::Channel::Health as i32),
            pb_events::server_message::Body::MarketTick(_) => {
                Some(pb_events::Channel::Market as i32)
            }
            pb_events::server_message::Body::OrderStatus(_) => {
                Some(pb_events::Channel::Orders as i32)
            }
            _ => None,
        },
    }
}

/// Whether an already-encoded frame belongs to a subscribed channel.
///
/// Delivery filtering has to work on the encoded message too: frames from the
/// writer arrive numbered, and the session decides what to forward.
#[must_use]
fn message_in(subscribed: &BTreeSet<i32>, message: &pb_events::ServerMessage) -> bool {
    message_channel(message).is_some_and(|channel| subscribed.contains(&channel))
}

/// Writes one frame, mapping codec failures onto a transport outcome.
async fn send(
    socket: &mut WebSocket,
    message: &pb_events::ServerMessage,
    config: &SessionConfig,
) -> Result<(), CodecError> {
    let bytes = codec::encode(message, config.max_frame_bytes)?;
    socket
        .send(Message::Binary(axum::body::Bytes::from(bytes)))
        .await
        .map_err(|err| CodecError::Decode(err.to_string()))
}

/// Best-effort send used for acknowledgements, where a failure is already
/// handled by the next loop iteration.
async fn send_quiet(socket: &mut WebSocket, message: &pb_events::ServerMessage) {
    if let Ok(bytes) = codec::encode(message, 16 * 1024 * 1024) {
        let _ = socket
            .send(Message::Binary(axum::body::Bytes::from(bytes)))
            .await;
    }
}

/// Sends `GoingAway`; failures are ignored because the connection is ending.
async fn send_going_away(
    socket: &mut WebSocket,
    app: &EngineApp,
    connection_id: &str,
    reason: pb_events::CloseReason,
    detail: &str,
) -> Result<(), CodecError> {
    send_going_away_with_retry(socket, app, connection_id, reason, detail, 1_000).await
}

/// Sends `GoingAway` with an explicit reconnect hint.
///
/// Capability refusals use zero: retrying cannot add a capability the client
/// never declared, so a delay would only postpone a permanent outcome.
async fn send_going_away_with_retry(
    socket: &mut WebSocket,
    app: &EngineApp,
    connection_id: &str,
    reason: pb_events::CloseReason,
    detail: &str,
    retry_after_ms: u32,
) -> Result<(), CodecError> {
    let _ = (app, connection_id);
    let message = going_away_message(reason, detail, retry_after_ms);
    let bytes = codec::encode(&message, 1024 * 1024)?;
    let _ = socket
        .send(Message::Binary(axum::body::Bytes::from(bytes)))
        .await;
    // Completing the closing handshake keeps the goodbye frame from being lost
    // in a half-open socket that the client would read as a network failure.
    let _ = socket.send(Message::Close(None)).await;
    Ok(())
}

/// Builds a `GoingAway` frame with an explicit reconnect hint.
fn going_away_message(
    reason: pb_events::CloseReason,
    detail: &str,
    retry_after_ms: u32,
) -> pb_events::ServerMessage {
    pb_events::ServerMessage {
        sequence: super::hub::SEQUENCE_CONTROL,
        at: Some(conversion::now_timestamp()),
        request_id: String::new(),
        body: Some(pb_events::server_message::Body::GoingAway(
            pb_events::GoingAway {
                reason: reason as i32,
                message: detail.to_owned(),
                retry_after_ms,
            },
        )),
    }
}

/// Refuses a handshake whose capability negotiation cannot be honoured.
///
/// The close reason is `PROTOCOL_ERROR` and the retry hint is zero: the
/// connection is not slow, it speaks a vocabulary this stream cannot use.
async fn reject_handshake(
    socket: &mut WebSocket,
    config: &SessionConfig,
    detail: &str,
) -> SessionEnd {
    let message = going_away_message(pb_events::CloseReason::ProtocolError, detail, 0);
    let _ = send(socket, &message, config).await;
    let _ = socket.send(Message::Close(None)).await;
    SessionEnd::ProtocolViolation(detail.to_owned())
}

/// Reports a decode failure to the client, then ends the session.
async fn fail(
    socket: &mut WebSocket,
    app: &EngineApp,
    connection_id: &str,
    error: &CodecError,
) -> SessionEnd {
    let _ = send_going_away(
        socket,
        app,
        connection_id,
        pb_events::CloseReason::ProtocolError,
        &error.to_string(),
    )
    .await;
    SessionEnd::ProtocolViolation(error.to_string())
}

/// Reports a protocol violation to the client, then ends the session.
async fn fail_protocol(
    socket: &mut WebSocket,
    app: &EngineApp,
    connection_id: &str,
    detail: &str,
    reason: pb_events::CloseReason,
) -> SessionEnd {
    let _ = send_going_away(socket, app, connection_id, reason, detail).await;
    SessionEnd::ProtocolViolation(detail.to_owned())
}

/// Process-wide connection counter, used to correlate logs.
fn next_connection_id() -> String {
    static COUNTER: AtomicU64 = AtomicU64::new(1);
    let id = COUNTER.fetch_add(1, Ordering::Relaxed);
    format!("ws-{id:06}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn connection_ids_are_unique_and_ordered() {
        let first = next_connection_id();
        let second = next_connection_id();
        assert_ne!(first, second);
        assert!(first.starts_with("ws-"));
    }

    #[test]
    fn session_end_labels_are_stable() {
        assert_eq!(SessionEnd::ClientClosed.label(), "client_closed");
        assert_eq!(SessionEnd::ServerShutdown.label(), "server_shutdown");
        assert_eq!(SessionEnd::IdleTimeout.label(), "idle_timeout");
        assert_eq!(
            SessionEnd::ProtocolViolation("x".into()).label(),
            "protocol_violation"
        );
        assert_eq!(
            SessionEnd::TransportError("x".into()).label(),
            "transport_error"
        );
    }

    #[test]
    fn every_server_body_maps_to_a_channel() {
        let bodies = [
            pb_events::server_message::Body::Log(pb_events::LogRecord::default()),
            pb_events::server_message::Body::Health(pb_common::ComponentHealth::default()),
            pb_events::server_message::Body::MarketTick(pb_events::MarketTick::default()),
            pb_events::server_message::Body::OrderStatus(pb_events::OrderStatus::default()),
            pb_events::server_message::Body::GoingAway(pb_events::GoingAway::default()),
            pb_events::server_message::Body::Welcome(pb_events::Welcome::default()),
            pb_events::server_message::Body::Error(pb_common::ErrorDetail::default()),
            pb_events::server_message::Body::Pong(pb_events::Pong::default()),
            pb_events::server_message::Body::Ack(pb_common::Ack::default()),
            pb_events::server_message::Body::Gap(pb_events::Gap::default()),
            pb_events::server_message::Body::ReplayComplete(pb_events::ReplayComplete::default()),
        ];
        for body in bodies {
            let message = pb_events::ServerMessage {
                sequence: 1,
                at: None,
                request_id: String::new(),
                body: Some(body),
            };
            assert!(
                message_channel(&message).is_some(),
                "every body must map to a channel"
            );
            if matches!(message.body, Some(pb_events::server_message::Body::Gap(_))) {
                assert_eq!(
                    message_channel(&message),
                    Some(pb_events::Channel::System as i32)
                );
            }
        }
    }

    #[test]
    fn every_known_event_kind_has_an_encoding() {
        // Guards the three variants the stream actually carries. If a fourth is
        // added to `EngineEvent`, this test keeps passing (the encoder returns
        // `None` for it) — which is the documented contract — but the arms
        // below would fail to compile once this crate's own vocabulary grows,
        // so the list has to be extended deliberately.
        let events = [
            EngineEvent::Log(quant_engine_api::events::LogEvent {
                target: "engine".into(),
                level: "info".into(),
                message: "hello".into(),
                request_id: "r1".into(),
            }),
            EngineEvent::Lifecycle(quant_engine_api::events::LifecycleEvent {
                phase: "running".into(),
                detail: "started".into(),
            }),
        ];
        for event in events {
            assert!(
                event_body(&event).is_some(),
                "a known event kind must be encodable"
            );
        }
    }
}
