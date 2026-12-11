// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! WebSocket push-channel interface tests.
//!
//! Every test talks to a real engine over a real TCP socket using the same
//! protobuf frames a browser will send, so the handshake, the subscription
//! filter and the shutdown sequence are exercised end to end rather than
//! through a mock.

mod common;

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::Duration;

use common::TestEngine;
use futures_util::{SinkExt, StreamExt};
use prost::Message;
use quant_engine::config::Config;
use quant_engine_api::EngineApp;
use quant_engine_api::RequestContext;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::events as pb_events;
use tokio::task::JoinHandle;
use tokio_tungstenite::tungstenite::Message as WsMessage;
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

/// Connection to the push channel.
type Socket = WebSocketStream<MaybeTlsStream<tokio::net::TcpStream>>;

/// Opens a connection to the push channel.
async fn connect(engine: &TestEngine) -> Socket {
    let (socket, _response) = tokio_tungstenite::connect_async(engine.push_url())
        .await
        .expect("the push channel must accept the connection");
    socket
}

/// Sends one protobuf message as a binary frame.
async fn send(socket: &mut Socket, message: pb_events::ClientMessage) {
    socket
        .send(WsMessage::Binary(message.encode_to_vec().into()))
        .await
        .expect("frame must be sent");
}

/// Receives the next binary frame, skipping the transport's own control frames.
///
/// Returns `None` when the server closes the connection or the read fails.
async fn next_binary(socket: &mut Socket) -> Option<pb_events::ServerMessage> {
    loop {
        let frame = tokio::time::timeout(Duration::from_secs(5), socket.next())
            .await
            .expect("the server must answer within 5s")
            .expect("the socket must not fail") // transport error
            .expect("the frame must be valid");
        match frame {
            WsMessage::Binary(bytes) => {
                return Some(
                    <pb_events::ServerMessage as Message>::decode(&bytes[..])
                        .expect("every frame must decode"),
                );
            }
            WsMessage::Close(_) => return None,
            // Ping/Pong/Text are not part of the application protocol.
            _ => continue,
        }
    }
}

/// Sends `Hello` and returns the `Welcome` body.
async fn handshake(socket: &mut Socket, subscribe: Vec<pb_events::Channel>) -> pb_events::Welcome {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "hello-1".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: subscribe.iter().map(|c| *c as i32).collect(),
                resume_after: 0,
                epoch: String::new(),
                features: None,
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;

    match next_binary(socket)
        .await
        .expect("a Welcome is required")
        .body
    {
        Some(pb_events::server_message::Body::Welcome(welcome)) => welcome,
        other => panic!("expected Welcome, got {other:?}"),
    }
}

/// Sends `Hello` resuming with an explicit `resume_scope`.
///
/// A real client echoes the channels from the previous `Welcome`; a client that
/// cannot prove the older scope leaves it empty and is told its history is
/// incomplete instead of being advanced silently.
async fn handshake_resuming_with_scope(
    socket: &mut Socket,
    subscribe: Vec<pb_events::Channel>,
    resume_after: u64,
    epoch: &str,
    resume_scope: Vec<pb_events::Channel>,
) -> pb_events::Welcome {
    hello_resuming(
        socket,
        subscribe,
        resume_after,
        epoch,
        resume_scope.iter().map(|c| *c as i32).collect(),
    )
    .await
}

/// Resumes a connection that also declares the `gap-frames` capability.
///
/// A client that wants the server to replay a recorded `Gap` must negotiate
/// the capability first; the scope it sends is the one it was granted before
/// the disconnect, which is what makes `history_complete` meaningful.
async fn handshake_resuming_with_features(
    socket: &mut Socket,
    subscribe: Vec<pb_events::Channel>,
    resume_after: u64,
    epoch: &str,
    features: Vec<&str>,
) -> pb_events::Welcome {
    let resume_scope = subscribe.iter().map(|c| *c as i32).collect();
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "hello-resume-features".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: subscribe.iter().map(|c| *c as i32).collect(),
                resume_after,
                epoch: epoch.to_owned(),
                features: Some(pb_events::Features {
                    supported: features.into_iter().map(str::to_owned).collect(),
                }),
                resume_scope,
            })),
        },
    )
    .await;

    match next_binary(socket)
        .await
        .expect("a Welcome is required")
        .body
    {
        Some(pb_events::server_message::Body::Welcome(welcome)) => welcome,
        other => panic!("expected Welcome, got {other:?}"),
    }
}

/// Same as [`handshake_resuming_with_scope`], but the scope is raw wire values.
///
/// Needed to send a channel this server does not know: a newer client may name
/// one, and the reply must not treat it as proof of anything.
async fn handshake_resuming_with_raw_scope(
    socket: &mut Socket,
    subscribe: Vec<pb_events::Channel>,
    resume_after: u64,
    epoch: &str,
    resume_scope: Vec<i32>,
) -> pb_events::Welcome {
    hello_resuming(socket, subscribe, resume_after, epoch, resume_scope).await
}

async fn hello_resuming(
    socket: &mut Socket,
    subscribe: Vec<pb_events::Channel>,
    resume_after: u64,
    epoch: &str,
    resume_scope: Vec<i32>,
) -> pb_events::Welcome {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "hello-3".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: subscribe.iter().map(|c| *c as i32).collect(),
                resume_after,
                epoch: epoch.to_owned(),
                features: None,
                resume_scope,
            })),
        },
    )
    .await;

    match next_binary(socket)
        .await
        .expect("a Welcome is required")
        .body
    {
        Some(pb_events::server_message::Body::Welcome(welcome)) => welcome,
        other => panic!("expected Welcome, got {other:?}"),
    }
}

/// Sends `Hello` resuming after `resume_after` in `epoch` and returns the
/// `Welcome` body.
///
/// `epoch` is what a real client copies out of the `Welcome` it received when
/// it processed `resume_after`. An empty value means "a position with no known
/// process", which the server must refuse to replay.
async fn handshake_resuming(
    socket: &mut Socket,
    subscribe: Vec<pb_events::Channel>,
    resume_after: u64,
    epoch: &str,
) -> pb_events::Welcome {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "hello-2".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: subscribe.iter().map(|c| *c as i32).collect(),
                resume_after,
                epoch: epoch.to_owned(),
                features: None,
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;

    match next_binary(socket)
        .await
        .expect("a Welcome is required")
        .body
    {
        Some(pb_events::server_message::Body::Welcome(welcome)) => welcome,
        other => panic!("expected Welcome, got {other:?}"),
    }
}

/// Reads the next frame that is not the recovery terminator.
///
/// A successful recovery now ends with `ReplayComplete`, which carries no
/// stream position and answers no request. Tests that assert on the next
/// *functional* frame skip it here rather than each spelling out the same
/// filter.
async fn next_after_recovery(socket: &mut Socket) -> Option<pb_events::ServerMessage> {
    loop {
        let frame = next_binary(socket).await?;
        if let Some(pb_events::server_message::Body::ReplayComplete(_)) = frame.body {
            continue;
        }
        return Some(frame);
    }
}

/// Drains frames until a log record with `message` arrives, or gives up.
async fn wait_for_log(socket: &mut Socket, message: &str) -> bool {
    for _ in 0..20 {
        match next_binary(socket).await {
            Some(frame) => {
                if let Some(pb_events::server_message::Body::Log(log)) = frame.body {
                    if log.message == message {
                        return true;
                    }
                }
            }
            None => return false,
        }
    }
    false
}

/// Sends a `Subscribe` for one channel and returns the sequence of the `Ack`.
async fn subscribe(socket: &mut Socket, channel: pb_events::Channel) {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "sub-1".to_owned(),
            body: Some(pb_events::client_message::Body::Subscribe(
                pb_events::Subscribe {
                    channels: vec![channel as i32],
                },
            )),
        },
    )
    .await;

    let ack = next_after_recovery(socket)
        .await
        .expect("an Ack is required");
    match ack.body {
        Some(pb_events::server_message::Body::Ack(ack)) => {
            assert!(ack.accepted, "the subscription must be accepted");
            assert_eq!(ack.request_id, "sub-1");
        }
        other => panic!("expected an Ack, got {other:?}"),
    }
}

/// Correlation context for events a test publishes itself.
fn context() -> RequestContext {
    RequestContext::new(Some("req-it-1".to_owned()), "integration-test/1.0")
        .expect("a named client and a request id are always valid")
}

#[tokio::test]
async fn hello_negotiates_a_session() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;

    let welcome = handshake(&mut socket, vec![pb_events::Channel::System]).await;

    assert!(
        !welcome.connection_id.is_empty(),
        "a connection id is what makes server logs correlatable"
    );
    assert_eq!(
        welcome.channels,
        vec![pb_events::Channel::System as i32],
        "the server echoes the channels it granted"
    );
    assert!(!welcome.resync_required, "a fresh session needs no resync");
    assert_eq!(
        welcome
            .protocol
            .expect("the revision is always echoed")
            .major,
        1
    );
}

#[tokio::test]
async fn a_connection_must_start_with_hello() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;

    send(
        &mut socket,
        pb_events::ClientMessage {
            request_id: "bad-1".to_owned(),
            body: Some(pb_events::client_message::Body::Ping(pb_events::Ping {})),
        },
    )
    .await;

    // A Ping first is a protocol violation; the server must say so rather than
    // silently treating it as a session.
    let message = next_binary(&mut socket).await;
    match message.map(|m| m.body) {
        Some(Some(pb_events::server_message::Body::GoingAway(reason))) => {
            assert_eq!(
                reason.reason,
                pb_events::CloseReason::ProtocolError as i32,
                "the client is told why the connection is ending"
            );
        }
        None => panic!("the server closed without explaining why"),
        other => panic!("expected GoingAway, got {other:?}"),
    }
}

#[tokio::test]
async fn ping_is_answered_with_pong_echoing_the_request_id() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::System]).await;

    send(
        &mut socket,
        pb_events::ClientMessage {
            request_id: "ping-1".to_owned(),
            body: Some(pb_events::client_message::Body::Ping(pb_events::Ping {})),
        },
    )
    .await;

    let message = next_after_recovery(&mut socket)
        .await
        .expect("a Pong is required");
    assert_eq!(
        message.request_id, "ping-1",
        "the correlation id must come back untouched"
    );
    assert!(matches!(
        message.body,
        Some(pb_events::server_message::Body::Pong(_))
    ));
}

/// S-02: connection-private control frames carry no stream position.
///
/// `sequence = 0` is what keeps the journal's numbering dense: a control frame
/// neither advances a client's replay position nor leaves a hole that would
/// later look like data loss. The decisive assertion is the last one — two
/// published events separated by a full `Ping`/`Pong` round trip are exactly
/// one apart, so the control frame consumed nothing.
///
/// `ReplayComplete` is the sixth control frame and does not exist yet (D-13-B),
/// so it is not claimed here.
#[tokio::test]
async fn s02_control_frames_carry_no_stream_position() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;

    // Welcome.
    send(
        &mut socket,
        pb_events::ClientMessage {
            request_id: "hello-s02".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: vec![pb_events::Channel::Log as i32],
                resume_after: 0,
                epoch: String::new(),
                features: None,
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;
    let welcome = next_binary(&mut socket)
        .await
        .expect("a Welcome is required");
    assert!(
        matches!(
            welcome.body,
            Some(pb_events::server_message::Body::Welcome(_))
        ),
        "the first frame must be a Welcome, got {:?}",
        welcome.body
    );
    assert_eq!(welcome.sequence, 0, "Welcome is connection-private");

    // Ack.
    send(
        &mut socket,
        pb_events::ClientMessage {
            request_id: "sub-s02".to_owned(),
            body: Some(pb_events::client_message::Body::Subscribe(
                pb_events::Subscribe {
                    channels: vec![pb_events::Channel::Log as i32],
                },
            )),
        },
    )
    .await;
    let ack = next_after_recovery(&mut socket)
        .await
        .expect("an Ack is required");
    assert!(
        matches!(ack.body, Some(pb_events::server_message::Body::Ack(_))),
        "expected an Ack, got {:?}",
        ack.body
    );
    assert_eq!(ack.sequence, 0, "Ack is connection-private");

    /// Reads frames until one carries `wanted`, returning its sequence.
    async fn sequence_of(socket: &mut Socket, wanted: &str) -> u64 {
        for _ in 0..20 {
            match next_binary(socket).await {
                Some(message) => {
                    if let Some(pb_events::server_message::Body::Log(log)) = &message.body {
                        if log.message == wanted {
                            return message.sequence;
                        }
                    }
                }
                None => break,
            }
        }
        panic!("no frame carrying {wanted:?} arrived");
    }

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "before-ping");
    let before = sequence_of(&mut socket, "before-ping").await;
    assert!(
        before >= 1,
        "a recorded frame must have a positive position"
    );

    // Pong.
    send(
        &mut socket,
        pb_events::ClientMessage {
            request_id: "ping-s02".to_owned(),
            body: Some(pb_events::client_message::Body::Ping(pb_events::Ping {})),
        },
    )
    .await;
    loop {
        let frame = next_binary(&mut socket).await.expect("a Pong is required");
        if matches!(frame.body, Some(pb_events::server_message::Body::Pong(_))) {
            assert_eq!(frame.sequence, 0, "Pong is connection-private");
            break;
        }
    }

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "after-ping");
    let after = sequence_of(&mut socket, "after-ping").await;

    assert_eq!(
        after,
        before + 1,
        "a control frame between two recorded frames must not consume a sequence"
    );
}

/// S-02: the `Error` that ends an incompatible-protocol session is
/// connection-private too.
///
/// This is the one control frame that cannot be reached from a healthy
/// session: it only exists on the `Hello`-refused path. It therefore needs its
/// own connection rather than reusing `handshake`.
#[tokio::test]
async fn s02b_an_incompatible_protocol_ends_with_a_sequence_free_error() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;

    send(
        &mut socket,
        pb_events::ClientMessage {
            request_id: "hello-s02b".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                // One major ahead: the server refuses the session but still
                // says which revision it speaks.
                protocol: Some(pb_common::ProtocolVersion { major: 2, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: vec![pb_events::Channel::Log as i32],
                resume_after: 0,
                epoch: String::new(),
                features: None,
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;

    let welcome = next_binary(&mut socket)
        .await
        .expect("a Welcome is still required on the refusal path");
    assert!(
        matches!(
            welcome.body,
            Some(pb_events::server_message::Body::Welcome(_))
        ),
        "the first frame must be a Welcome, got {:?}",
        welcome.body
    );
    assert_eq!(welcome.sequence, 0, "Welcome is connection-private");

    let error = next_binary(&mut socket)
        .await
        .expect("an Error frame must follow the Welcome");
    match &error.body {
        Some(pb_events::server_message::Body::Error(detail)) => {
            assert_eq!(detail.code, 3, "a protocol violation is code 3");
            assert!(
                detail.message.contains("not compatible"),
                "the reason must be readable, got {:?}",
                detail.message
            );
        }
        other => panic!("expected an Error frame, got {other:?}"),
    }
    assert_eq!(
        error.sequence, 0,
        "an Error frame is connection-private and must not consume a sequence"
    );

    // The refusal ends the session. Only a rejected `Hello` gets a `GoingAway`;
    // this path closes the socket right after the `Error`, so the tail read may
    // surface a clean close or an abrupt reset. Either is acceptable here —
    // what must not happen is another *application* frame, because anything
    // after the refusal would be a frame the client can no longer act on.
    // A close frame, a transport reset, or an ended stream all mean the same
    // thing to the client: the session is over.
    if let Ok(Some(Ok(WsMessage::Binary(bytes)))) =
        tokio::time::timeout(Duration::from_secs(5), socket.next()).await
    {
        let unexpected = <pb_events::ServerMessage as Message>::decode(&bytes[..])
            .expect("every frame must decode");
        panic!("nothing may follow the Error, got {:?}", unexpected.body);
    }
}

#[tokio::test]
async fn a_published_event_reaches_a_subscribed_client() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::Log]).await;

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "hello");

    let mut record = None;
    for _ in 0..10 {
        match next_binary(&mut socket).await {
            Some(message) => {
                if let Some(pb_events::server_message::Body::Log(log)) = message.body {
                    record = Some(log);
                    break;
                }
            }
            None => break,
        }
    }

    let record = record.expect("a subscribed client must receive the log record");
    assert_eq!(record.message, "hello");
    assert_eq!(record.target, "integration-test");
}

#[tokio::test]
async fn an_unsubscribed_channel_is_filtered_out() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    // System only: log records must not be delivered.
    handshake(&mut socket, vec![pb_events::Channel::System]).await;

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "must-not-arrive");

    let outcome = tokio::time::timeout(Duration::from_millis(300), async {
        while let Some(message) = next_binary(&mut socket).await {
            if matches!(message.body, Some(pb_events::server_message::Body::Log(_))) {
                return;
            }
        }
    })
    .await;

    assert!(
        outcome.is_err(),
        "a log record must not reach a client that never subscribed to logs"
    );
}

#[tokio::test]
async fn a_subscription_takes_effect_after_the_acknowledgement() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::System]).await;

    subscribe(&mut socket, pb_events::Channel::Log).await;

    engine
        .app
        .events()
        .log(&context(), "warn", "integration-test", "after-subscribe");

    let mut delivered = false;
    for _ in 0..10 {
        match next_binary(&mut socket).await {
            Some(message) => {
                if let Some(pb_events::server_message::Body::Log(log)) = message.body {
                    assert_eq!(log.message, "after-subscribe");
                    delivered = true;
                    break;
                }
            }
            None => break,
        }
    }
    assert!(delivered, "the channel must be live once subscribed");
}

#[tokio::test]
async fn a_reconnecting_client_receives_the_same_frames_and_can_continue() {
    let engine = TestEngine::start().await;

    let mut first = connect(&engine).await;
    handshake(&mut first, vec![pb_events::Channel::Log]).await;
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "before-drop");

    let mut before_drop = Vec::new();
    for _ in 0..10 {
        if let Some(message) = next_binary(&mut first).await {
            let is_log = matches!(message.body, Some(pb_events::server_message::Body::Log(_)));
            before_drop.push(message);
            if is_log {
                break;
            }
        } else {
            break;
        }
    }
    assert!(
        before_drop
            .iter()
            .any(|m| matches!(m.body, Some(pb_events::server_message::Body::Log(_)))),
        "the first session must have received its log record"
    );

    // Dropping the socket is what a network failure looks like to the server.
    drop(first);

    // The client reconnects with the same logical identity and subscribes to
    // the same channel again; the platform must keep working, not carry state
    // from the dead session.
    let mut second = connect(&engine).await;
    let welcome = handshake(&mut second, vec![pb_events::Channel::Log]).await;
    assert!(
        !welcome.connection_id.is_empty(),
        "the new session gets its own id"
    );

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "after-reconnect");

    let mut delivered = false;
    for _ in 0..10 {
        match next_binary(&mut second).await {
            Some(message) => {
                if let Some(pb_events::server_message::Body::Log(log)) = message.body {
                    if log.message == "after-reconnect" {
                        delivered = true;
                        break;
                    }
                }
            }
            None => break,
        }
    }
    assert!(delivered, "the reconnected session must receive new events");
}

#[tokio::test]
async fn a_server_shutdown_sends_going_away_before_closing() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::System]).await;

    engine.shutdown_push_channel();

    let mut saw_going_away = false;
    while let Ok(Some(message)) =
        tokio::time::timeout(Duration::from_secs(2), next_binary(&mut socket)).await
    {
        if let Some(pb_events::server_message::Body::GoingAway(away)) = message.body {
            assert_eq!(away.reason, pb_events::CloseReason::Shutdown as i32);
            assert!(!away.message.is_empty(), "the reason must be readable");
            // S-02: GoingAway is connection-private, so it carries no position.
            assert_eq!(message.sequence, 0, "GoingAway must not consume a sequence");
            saw_going_away = true;
        }
    }

    assert!(
        saw_going_away,
        "the server must announce a shutdown so the client can retry deliberately"
    );
}

#[tokio::test]
async fn a_shutdown_closes_the_listening_port() {
    // Announcing `GoingAway` is only half a shutdown. A listener that says
    // goodbye and then keeps accepting leaves the process alive forever, which
    // is precisely how a signalled engine used to hang on Unix: the accept
    // loop was never told to stop, so `handle.join()` never returned.
    let engine = TestEngine::start().await;
    let push_addr = engine.push_addr;

    engine.shutdown_push_channel();

    let closed = tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            if tokio::net::TcpStream::connect(push_addr).await.is_err() {
                return true;
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
    })
    .await;

    assert!(
        matches!(closed, Ok(true)),
        "a stopped push channel must stop accepting connections, not just announce the stop"
    );
}

#[tokio::test]
async fn an_idle_connection_is_reaped() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::System]).await;

    // The harness shortens the idle timeout to 600ms while the server pings
    // every 150ms. A transport only answers a ping while it is being polled,
    // so sleeping here is exactly what a frozen tab looks like to the server.
    tokio::time::sleep(Duration::from_millis(1_200)).await;

    let closed = tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            match socket.next().await {
                Some(Ok(WsMessage::Close(_))) | None => return true,
                Some(Ok(_)) => continue,
                Some(Err(_)) => return true,
            }
        }
    })
    .await;

    assert!(
        matches!(closed, Ok(true)),
        "a silent client must eventually be disconnected"
    );
}

#[tokio::test]
async fn a_text_frame_is_rejected_as_a_protocol_violation() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::System]).await;

    socket
        .send(WsMessage::Text("not protobuf".into()))
        .await
        .expect("the frame must be sent");

    // The server answers with GoingAway(PROTOCOL_ERROR); a bare close is also
    // an acceptable refusal, but silence is not.
    let mut saw_refusal = false;
    while let Ok(Some(message)) =
        tokio::time::timeout(Duration::from_secs(2), next_binary(&mut socket)).await
    {
        if let Some(pb_events::server_message::Body::GoingAway(away)) = message.body {
            assert_eq!(away.reason, pb_events::CloseReason::ProtocolError as i32);
            saw_refusal = true;
        }
    }
    assert!(saw_refusal, "a text frame must be refused explicitly");
}

#[tokio::test]
async fn a_reconnect_during_a_gap_replays_the_missed_events() {
    // The regression this guards: with a per-session journal, a reconnecting
    // client is told "up to date" because the new session's ring is empty, so
    // every event published while it was away is silently lost. Retention has
    // to span connections or the resume protocol is decorative.
    let engine = TestEngine::start().await;

    let mut first = connect(&engine).await;
    handshake(&mut first, vec![pb_events::Channel::Log]).await;
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "seen-before-drop");
    assert!(
        wait_for_log(&mut first, "seen-before-drop").await,
        "the first session must receive a live event"
    );

    // While no session is connected, the engine keeps working and keeps
    // publishing. These are exactly the events a naive implementation drops.
    drop(first);
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "missed-one");
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "missed-two");

    let last_seen = 0;
    let mut second = connect(&engine).await;
    let welcome =
        handshake_resuming(&mut second, vec![pb_events::Channel::Log], last_seen, "").await;
    assert!(
        !welcome.resync_required,
        "a gap inside the retention window is replayable, not a resync"
    );

    assert!(
        wait_for_log(&mut second, "missed-one").await,
        "the first event published during the gap must be replayed"
    );
    assert!(
        wait_for_log(&mut second, "missed-two").await,
        "the second event published during the gap must be replayed"
    );
}

#[tokio::test]
async fn a_resume_beyond_retention_asks_for_a_full_resync() {
    let engine = TestEngine::start().await;

    // Ask for a position this process never issued, while quoting its own
    // epoch. That isolates the "corrupt or foreign position" branch from the
    // "different process" branch, which the next test covers.
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;
    let welcome = handshake_resuming(
        &mut socket,
        vec![pb_events::Channel::Log],
        1_000_000,
        &epoch,
    )
    .await;
    assert!(
        welcome.resync_required,
        "an unbridgeable gap must be reported so the client can refetch state"
    );
}

#[tokio::test]
async fn a_welcome_carries_the_process_epoch() {
    // A client cannot send an epoch it was never given, so the handshake is
    // where resumption starts working at all.
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    let welcome = handshake(&mut socket, vec![pb_events::Channel::Log]).await;

    assert!(
        !welcome.epoch.is_empty(),
        "every Welcome must identify the process whose sequence numbers it hands out"
    );
    assert_eq!(welcome.epoch, engine.journal_handle().epoch());
}

#[tokio::test]
async fn a_resume_from_a_previous_process_forces_a_resync() {
    // The bug this guards is silent, which is why it needs a test: a restarted
    // server reuses sequence numbers from 1, so a client resuming after "7"
    // can fall *inside* the new server's range and be handed frames 8, 9 as if
    // they continued the old stream. Nothing about the number reveals the
    // restart — only the epoch does.
    let engine = TestEngine::start().await;

    // Publish enough events that the new process has plausibly passed any
    // position a client could quote. The journal is fed by a pump task, so the
    // sequence only advances once that pump has drained the bus — polling is
    // the honest way to wait for it instead of assuming it already happened.
    for i in 0..8 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("event-{i}"),
        );
    }
    let mut current = engine.journal_handle().last_sequence();
    for _ in 0..200 {
        if current >= 8 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
        current = engine.journal_handle().last_sequence();
    }
    assert!(current > 0, "the engine must have published something");

    let mut socket = connect(&engine).await;
    let welcome = handshake_resuming(
        &mut socket,
        vec![pb_events::Channel::Log],
        current,
        "an-epoch-from-a-previous-process",
    )
    .await;

    assert!(
        welcome.resync_required,
        "a position from another process must never be treated as resumable"
    );
    assert_eq!(
        welcome.replayed_from, 0,
        "nothing may be replayed when the client's cached state is stale"
    );
}

#[tokio::test]
async fn an_rpc_call_is_announced_on_the_log_channel() {
    // Auditability is a stated requirement, and the log channel is the only
    // surface a running client can watch. This checks the wiring end to end:
    // a gRPC request on one port becomes a frame on the push channel, carrying
    // the request id that lets an operator correlate the two.
    let engine = TestEngine::start().await;

    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::Log]).await;

    let mut client = quant_proto::v1::system::system_service_client::SystemServiceClient::connect(
        engine.endpoint(),
    )
    .await
    .expect("the control plane must accept a gRPC client");

    let mut request = tonic::Request::new(quant_proto::v1::system::GetHealthRequest::default());
    request.metadata_mut().insert(
        "x-request-id",
        "audit-correlation-1".parse().expect("valid header"),
    );
    client
        .get_health(request)
        .await
        .expect("GetHealth must succeed");

    let mut audit = None;
    for _ in 0..20 {
        match next_binary(&mut socket).await {
            Some(frame) => {
                if let Some(pb_events::server_message::Body::Log(log)) = frame.body {
                    if log.target == "rpc" && log.message.contains("GetHealth") {
                        audit = Some(log);
                        break;
                    }
                }
            }
            None => break,
        }
    }

    let audit = audit.expect("an RPC must produce an audit record on the log channel");
    assert_eq!(
        audit.request_id, "audit-correlation-1",
        "the audit record must carry the caller's request id"
    );
    assert_eq!(audit.level, "info");
}

/// Collects the next log frames until `want` records with `message` arrive.
async fn collect_matching(
    socket: &mut Socket,
    message: &str,
    want: usize,
) -> Vec<pb_events::ServerMessage> {
    let mut out = Vec::new();
    for _ in 0..40 {
        match next_binary(socket).await {
            Some(frame) => {
                if let Some(pb_events::server_message::Body::Log(log)) = &frame.body {
                    if log.message == message {
                        out.push(frame);
                        if out.len() == want {
                            return out;
                        }
                    }
                }
            }
            None => break,
        }
    }
    out
}

#[tokio::test]
async fn two_subscribers_do_not_duplicate_one_event_in_the_journal() {
    // Each session writes every event it forwards into the shared journal. With
    // two subscribers listening, a naive implementation records the same logical
    // event twice, consuming two sequence numbers and handing reconnecting
    // clients duplicates. The journal must hold one entry per published event.
    let engine = TestEngine::start().await;

    let mut first = connect(&engine).await;
    handshake(&mut first, vec![pb_events::Channel::Log]).await;
    let mut second = connect(&engine).await;
    handshake(&mut second, vec![pb_events::Channel::Log]).await;

    let journal = engine.journal_handle();
    let before = journal.last_sequence();
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "one-event");

    let a = collect_matching(&mut first, "one-event", 1).await;
    let b = collect_matching(&mut second, "one-event", 1).await;
    assert_eq!(a.len(), 1, "the first subscriber must see the event once");
    assert_eq!(b.len(), 1, "the second subscriber must see the event once");

    let after = journal.last_sequence();
    assert_eq!(
        after - before,
        1,
        "one published event must consume exactly one journal sequence, \
         but the journal advanced by {}",
        after - before
    );
}

// ---- D-13-B: the recovery terminator --------------------------------

/// Reads frames until `ReplayComplete`, returning it and every frame before it.
async fn recover(
    socket: &mut Socket,
) -> (pb_events::ReplayComplete, Vec<pb_events::ServerMessage>) {
    recover_bounded(socket, 32).await
}

/// Like [`recover`], but allows a larger pre-terminator window.
///
/// A test that runs a continuous publisher across the bridge can have more
/// than 32 genuinely bridged frames; the fixed limit in `recover` is a guard
/// against a non-terminating recovery, not a protocol maximum.
async fn recover_bounded(
    socket: &mut Socket,
    limit: usize,
) -> (pb_events::ReplayComplete, Vec<pb_events::ServerMessage>) {
    let mut before = Vec::new();
    for _ in 0..limit {
        let frame = next_binary(socket).await.expect("recovery must terminate");
        if let Some(pb_events::server_message::Body::ReplayComplete(complete)) = &frame.body {
            return (*complete, before);
        }
        before.push(frame);
    }
    panic!("no ReplayComplete arrived");
}

/// S-06 / S-07: the terminator carries no stream position and reports the
/// watermark the frames before it stayed within.
#[tokio::test]
async fn a_recovery_ends_with_a_sequence_free_replay_complete() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "before-recovery");

    let welcome = handshake(&mut socket, vec![pb_events::Channel::Log]).await;
    assert!(welcome.history_complete, "nothing has been evicted yet");

    let (complete, before) = recover(&mut socket).await;
    assert!(
        !complete.contains_gap,
        "no gap is reported for a clean window"
    );
    assert_eq!(
        complete.replayed,
        before.len() as u64,
        "the count must describe the frames actually written"
    );
    let highest = before.iter().map(|m| m.sequence).max().unwrap_or(0);
    assert_eq!(
        complete.through, highest,
        "the watermark must be the last sequence the recovery covered"
    );
    for frame in &before {
        assert!(
            frame.sequence <= complete.through,
            "a frame above the watermark was written before the terminator"
        );
    }
}

/// S-08: the terminator is not journalled, so it is never replayed and never
/// becomes part of the window it describes.
#[tokio::test]
async fn the_replay_complete_frame_never_enters_the_journal() {
    let engine = TestEngine::start().await;

    let mut first = connect(&engine).await;
    let first_welcome = handshake(&mut first, vec![pb_events::Channel::Log]).await;
    let (first_complete, _) = recover(&mut first).await;
    drop(first);

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "after-recovery");

    let mut second = connect(&engine).await;
    let welcome = handshake_resuming_with_scope(
        &mut second,
        vec![pb_events::Channel::Log],
        first_complete.through,
        &first_welcome.epoch,
        vec![pb_events::Channel::Log],
    )
    .await;
    assert!(
        !welcome.resync_required,
        "a position inside the retained window must be honoured"
    );

    let (complete, before) = recover(&mut second).await;
    assert!(
        complete.through > first_complete.through,
        "the new log record must extend the watermark"
    );
    for frame in &before {
        assert!(
            frame.sequence > first_complete.through,
            "the replayed window must not contain the previous terminator"
        );
        assert!(
            !matches!(
                frame.body,
                Some(pb_events::server_message::Body::ReplayComplete(_))
            ),
            "a terminator must never be replayed"
        );
    }
}

/// S-10: resuming without naming the previous scope is reported as incomplete
/// history rather than silently trusted.
#[tokio::test]
async fn a_resume_without_a_scope_reports_incomplete_history() {
    let engine = TestEngine::start().await;

    // A position only exists once the journal has numbered something, so the
    // event is published before the handshake the test resumes from.
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "one");

    let mut first = connect(&engine).await;
    let welcome = handshake(&mut first, vec![pb_events::Channel::Log]).await;
    let (complete, _) = recover(&mut first).await;
    assert!(
        complete.through > 0,
        "the test needs a non-zero position to resume from"
    );
    let epoch = welcome.epoch;
    drop(first);

    let mut blind = connect(&engine).await;
    let blind_welcome = handshake_resuming(
        &mut blind,
        vec![pb_events::Channel::Log],
        complete.through,
        &epoch,
    )
    .await;
    assert!(
        !blind_welcome.history_complete,
        "a resume that cannot prove the older scope must not claim a complete window"
    );

    let mut scoped = connect(&engine).await;
    let scoped_welcome = handshake_resuming_with_scope(
        &mut scoped,
        vec![pb_events::Channel::Log],
        complete.through,
        &epoch,
        vec![pb_events::Channel::Log],
    )
    .await;
    assert!(
        scoped_welcome.history_complete,
        "a resume that names the previous scope has a complete window"
    );
}

/// R-01: frames published while the recovery is being written must be
/// delivered exactly once, in order.
#[tokio::test]
async fn the_recovery_boundary_does_not_duplicate_live_frames() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::Log]).await;
    recover(&mut socket).await;

    for index in 0..5 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("live-{index}"),
        );
    }

    let mut sequences = Vec::new();
    for _ in 0..20 {
        let Some(frame) = next_binary(&mut socket).await else {
            break;
        };
        if matches!(frame.body, Some(pb_events::server_message::Body::Log(_))) {
            sequences.push(frame.sequence);
            if sequences.len() == 5 {
                break;
            }
        }
    }

    assert_eq!(sequences.len(), 5, "every live frame must arrive");
    let mut sorted = sequences.clone();
    sorted.sort_unstable();
    sorted.dedup();
    assert_eq!(
        sequences, sorted,
        "the recovery boundary must not duplicate or reorder frames"
    );
}

// ---------------------------------------------------------------------------
// Recovery rejection and scope coverage (D-13-B blockers)
// ---------------------------------------------------------------------------

/// Starts an engine whose journal already holds `at_least` events.
///
/// A resume needs a position that actually exists: `resume_after = 1` is only
/// meaningful once sequence 1 was issued, and the pump applies events
/// asynchronously, so the fixture polls instead of assuming a sleep sufficed.
async fn engine_with_journal(at_least: u64) -> TestEngine {
    let engine = TestEngine::start().await;
    for index in 0..at_least {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("resume-probe-{index}"),
        );
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    let deadline = std::time::Instant::now() + Duration::from_secs(5);
    while std::time::Instant::now() < deadline {
        if engine.journal_handle().last_sequence() >= at_least {
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(
        engine.journal_handle().last_sequence() >= at_least,
        "the fixture must publish the position it is about to resume from"
    );
    assert_eq!(
        engine.journal_handle().evicted_before(),
        0,
        "this fixture must not evict, or the resume would be refused for an unrelated reason"
    );
    engine
}

/// Starts an engine whose ring has evicted at least two events.
///
/// A small capacity is the only way to reach the eviction branch: retention is
/// a ring behaviour, not something a caller can request in a handshake.
async fn engine_with_evicted_journal() -> TestEngine {
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.websocket.journal_capacity = 3;
    let engine = TestEngine::start_with(config).await;

    for index in 0..8 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("evict-probe-{index}"),
        );
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    let deadline = std::time::Instant::now() + Duration::from_secs(5);
    while std::time::Instant::now() < deadline {
        if engine.journal_handle().evicted_before() >= 2 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(
        engine.journal_handle().evicted_before() >= 2,
        "the fixture must evict before it can ask for an evicted position"
    );
    engine
}

/// Reads frames until the session ends and fails unless the ending is a
/// resync request with no success boundary.
///
/// This is the half the `Welcome` cannot prove. A server that says
/// `resync_required` and then goes on to bridge and complete looks correct to
/// a client that only inspected the flag, while it has in fact told the client
/// to refetch and then advanced it anyway.
async fn expect_resync_close(socket: &mut Socket) {
    for _ in 0..12 {
        match next_binary(socket).await {
            Some(message) => match message.body {
                Some(pb_events::server_message::Body::ReplayComplete(_)) => panic!(
                    "an unavailable recovery must never report completion: the client would treat \
                     a position it never reached as a resynchronised one"
                ),
                Some(pb_events::server_message::Body::GoingAway(away)) => {
                    assert_eq!(
                        away.reason,
                        pb_events::CloseReason::ResyncRequired as i32,
                        "the session must end asking for a resync, not with code {}",
                        away.reason
                    );
                    return;
                }
                _ => continue,
            },
            None => break,
        }
    }
    panic!("the session must end with GoingAway(ResyncRequired) and no ReplayComplete");
}

#[tokio::test]
async fn a_position_beyond_the_journal_ends_the_session_with_a_resync() {
    // `resume_after` ahead of the server means the client is talking to a
    // process that never issued that number. Replaying nothing and then
    // bridging would hand it a stream it believes continues its old one.
    let engine = TestEngine::start().await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming(
        &mut socket,
        vec![pb_events::Channel::Log],
        1_000_000,
        &epoch,
    )
    .await;
    assert!(
        welcome.resync_required,
        "the Welcome must say the recovery failed"
    );
    assert_eq!(welcome.replayed_from, 0, "nothing may be replayed");

    expect_resync_close(&mut socket).await;
}

#[tokio::test]
async fn a_position_from_another_epoch_ends_the_session_with_a_resync() {
    // The epoch is the only thing that distinguishes "same position, new
    // process" from "same position". Sequence numbers restart at 1, so a stale
    // position can fall inside the new range and look perfectly resumable.
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming(
        &mut socket,
        vec![pb_events::Channel::Log],
        1,
        "an-epoch-from-a-previous-process",
    )
    .await;
    assert!(
        welcome.resync_required,
        "a foreign epoch is never resumable"
    );
    assert_eq!(welcome.replayed_from, 0, "nothing may be replayed");

    expect_resync_close(&mut socket).await;
}

#[tokio::test]
async fn a_position_the_ring_has_evicted_ends_the_session_with_a_resync() {
    // Retention is the third way a recovery fails, and the one that grows more
    // likely the longer a client stays away.
    let engine = engine_with_evicted_journal().await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming(&mut socket, vec![pb_events::Channel::Log], 1, &epoch).await;
    assert!(
        welcome.resync_required,
        "a position the ring no longer holds cannot be replayed"
    );
    assert_eq!(
        welcome.first_available_sequence,
        engine.journal_handle().evicted_before() + 1,
        "the Welcome must tell the client where the retained window begins"
    );

    expect_resync_close(&mut socket).await;
}

#[tokio::test]
async fn an_equal_resume_scope_keeps_the_history_complete() {
    let engine = engine_with_journal(2).await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log],
        1,
        &epoch,
        vec![pb_events::Channel::Log],
    )
    .await;
    assert!(
        !welcome.resync_required,
        "an unchanged scope proves nothing was missed"
    );
    assert!(
        welcome.history_complete,
        "an unchanged scope must report a complete history"
    );
}

#[tokio::test]
async fn a_narrowed_resume_scope_keeps_the_history_complete() {
    // Fewer channels than last time can only lose coverage the client chose to
    // drop, so the retained window still explains every frame being replayed.
    let engine = engine_with_journal(2).await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log],
        1,
        &epoch,
        vec![pb_events::Channel::Log, pb_events::Channel::Health],
    )
    .await;
    assert!(
        !welcome.resync_required,
        "a scope that only shrank must still be resumable"
    );
    assert!(
        welcome.history_complete,
        "the replay window covers the channels being consumed"
    );
}

#[tokio::test]
async fn a_widened_resume_scope_reports_incomplete_history() {
    // This is the silent-loss case: the client now wants Market frames but did
    // not want them before, so nothing in the journal can tell it what it
    // missed while it was not subscribed.
    let engine = engine_with_journal(2).await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log, pb_events::Channel::Market],
        1,
        &epoch,
        vec![pb_events::Channel::Log],
    )
    .await;
    assert!(
        !welcome.history_complete,
        "a widened scope cannot claim completeness"
    );
    assert!(
        welcome.resync_required,
        "and it must ask for a refetch rather than resume silently"
    );

    expect_resync_close(&mut socket).await;
}

#[tokio::test]
async fn a_partially_overlapping_resume_scope_reports_incomplete_history() {
    // Neither set contains the other: the old scope had Health, the new one
    // wants Market, so the previous grant proves nothing about either.
    let engine = engine_with_journal(2).await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log, pb_events::Channel::Market],
        1,
        &epoch,
        vec![pb_events::Channel::Log, pb_events::Channel::Health],
    )
    .await;
    assert!(
        !welcome.history_complete,
        "overlap is not coverage: every granted channel must have been covered"
    );

    expect_resync_close(&mut socket).await;
}

#[tokio::test]
async fn an_empty_resume_scope_reports_incomplete_history() {
    // A client that cannot remember what it was granted must not be treated as
    // having been granted everything.
    let engine = engine_with_journal(2).await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log],
        1,
        &epoch,
        Vec::new(),
    )
    .await;
    assert!(
        !welcome.history_complete,
        "an absent scope is not a complete scope"
    );

    expect_resync_close(&mut socket).await;
}

#[tokio::test]
async fn an_unknown_channel_in_the_resume_scope_reports_incomplete_history() {
    // A newer client may name a channel this server does not know. Silently
    // filtering it would turn an unreadable set into a readable one and
    // manufacture a proof of coverage.
    let engine = engine_with_journal(2).await;
    let epoch = engine.journal_handle().epoch();
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming_with_raw_scope(
        &mut socket,
        vec![pb_events::Channel::Log],
        1,
        &epoch,
        vec![pb_events::Channel::Log as i32, 99],
    )
    .await;
    assert!(
        !welcome.history_complete,
        "a scope this server cannot read must not be treated as covering everything"
    );

    expect_resync_close(&mut socket).await;
}

#[tokio::test]
async fn a_fresh_client_is_not_bound_by_a_previous_scope() {
    // `resume_after == 0` means "nothing to prove": the client is starting
    // over, so it may subscribe to whatever it likes.
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;

    let welcome = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log, pb_events::Channel::Market],
        0,
        "",
        Vec::new(),
    )
    .await;
    assert!(
        !welcome.resync_required,
        "a fresh client has no previous scope to violate"
    );
}

/// Sends `Hello` declaring exactly `features` and returns the `Welcome`.
async fn handshake_with_features(
    socket: &mut Socket,
    subscribe: Vec<pb_events::Channel>,
    features: Vec<&str>,
) -> pb_events::Welcome {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "hello-features".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: subscribe.iter().map(|c| *c as i32).collect(),
                resume_after: 0,
                epoch: String::new(),
                features: Some(pb_events::Features {
                    supported: features.into_iter().map(str::to_owned).collect(),
                }),
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;

    match next_binary(socket)
        .await
        .expect("a Welcome is required")
        .body
    {
        Some(pb_events::server_message::Body::Welcome(welcome)) => welcome,
        other => panic!("expected Welcome, got {other:?}"),
    }
}

/// Sends a `Hello` that declares capabilities but expects no `Welcome`.
async fn hello_declaring(socket: &mut Socket, features: Vec<&str>) {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "hello-declaring".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "integration-test/1.0".to_owned(),
                subscribe: vec![pb_events::Channel::Log as i32],
                resume_after: 0,
                epoch: String::new(),
                features: Some(pb_events::Features {
                    supported: features.into_iter().map(str::to_owned).collect(),
                }),
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;
}

/// G-02: a Gap is protocol evidence, not a channel-scoped business event.
///
/// A client subscribed only to LOG must still receive it; filtering it by
/// channel would leave that client believing its history is contiguous.
#[tokio::test]
async fn g02_a_gap_reaches_a_client_subscribed_only_to_logs() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    // The capability is orthogonal to the channel filter under test.
    handshake_with_features(
        &mut socket,
        vec![pb_events::Channel::Log],
        vec!["gap-frames"],
    )
    .await;

    let gap = engine.journal_handle().push_gap(None, 0, 2);
    assert!(engine.frames_handle().publish(gap));

    let message = next_after_recovery(&mut socket)
        .await
        .expect("a LOG-only subscriber must still receive a Gap");
    assert!(
        message.sequence > 0,
        "a Gap is journalled and therefore carries a stream position"
    );
    match message.body {
        Some(pb_events::server_message::Body::Gap(gap)) => {
            assert_eq!(gap.after_sequence, 0);
            assert_eq!(gap.lost_count, 2);
        }
        other => panic!("expected a Gap, got {other:?}"),
    }
}

/// D-37: a replay window that contains a Gap must say so. The terminator is
/// the client's only evidence that the replayed window is complete, so a hole
/// inside it cannot be reported as `contains_gap = false`.
#[tokio::test]
async fn d37_a_replayed_gap_makes_the_terminator_report_an_incomplete_window() {
    let engine = TestEngine::start().await;
    // Journalled before any subscriber exists: the client must encounter it in
    // the replay, not on the live bus.
    engine.journal_handle().push_gap(None, 0, 2);

    let mut socket = connect(&engine).await;
    handshake_with_features(
        &mut socket,
        vec![pb_events::Channel::Log],
        vec!["gap-frames"],
    )
    .await;

    let (complete, before) = recover(&mut socket).await;
    assert!(
        complete.contains_gap,
        "a Gap inside the replayed window must be reported"
    );
    assert!(
        before
            .iter()
            .any(|frame| matches!(frame.body, Some(pb_events::server_message::Body::Gap(_)))),
        "the Gap itself must be replayed before the terminator"
    );
}

/// G-05: a Gap that has already been evicted is still missing history.
///
/// A fresh client starts at zero, so the ring's retained window cannot explain
/// what came before it. Reporting a complete history here would let the client
/// treat an unknown prefix as contiguous.
#[tokio::test]
async fn g05_an_evicted_gap_makes_a_fresh_history_incomplete() {
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.websocket.journal_capacity = 3;
    let engine = TestEngine::start_with(config).await;

    // Put a Gap at sequence 1, then push enough events to evict it.
    engine.journal_handle().push_gap(None, 0, 1);
    for index in 0..6 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("gap-evict-probe-{index}"),
        );
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    let deadline = std::time::Instant::now() + Duration::from_secs(5);
    while std::time::Instant::now() < deadline {
        if engine.journal_handle().evicted_before() >= 1 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    let evicted = engine.journal_handle().evicted_before();
    assert!(evicted >= 1, "the fixture must evict the Gap");

    let mut socket = connect(&engine).await;
    let welcome = handshake(&mut socket, vec![pb_events::Channel::Log]).await;
    assert!(
        !welcome.history_complete,
        "history is not complete when the Gap that explains the hole was evicted"
    );
    assert_eq!(
        welcome.first_available_sequence,
        evicted + 1,
        "the Welcome must anchor the client at the retained window"
    );
    // Dropping the socket is enough: G-05 is about what the Welcome admits,
    // not about how a session that will never reach zero is later reclaimed.
}

/// P-6 / D-13: a real pump lag must not be reported to a resuming client as
/// a complete history.
///
/// The current-thread runtime is the load generator: while this test publishes
/// more events than the bus retains, the pump cannot run and necessarily sees
/// `Lagged`. The journal therefore records a real `Gap`, not an injected one.
/// A client resuming at the pre-lag position must either be told to resync or
/// receive that Gap before a terminator that admits the hole; a clean
/// completion would be the original D-13 false-sync.
#[tokio::test(flavor = "current_thread")]
async fn p6_a_real_pump_lag_is_never_reported_as_a_complete_resume() {
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    // Keep the baseline and the post-lag suffix in the ring: the client must
    // encounter the Gap, not an eviction that would mask it with a resync.
    config.websocket.journal_capacity = 4096;
    let engine = TestEngine::start_with(config).await;
    let journal = engine.journal_handle();

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "before-pump-lag");
    wait_for_journal_at_least(&journal, 1).await;
    let baseline = journal.last_sequence();
    let epoch = journal.epoch();

    // No await in this loop: on a current-thread runtime the pump cannot drain
    // the bus, so publishing more than `BUS_CAPACITY` events forces a real
    // `Lagged` rather than a unit-test call to `record_gap`.
    for index in 0..3_000 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("pump-lag-{index}"),
        );
    }

    let mut gap = None;
    for _ in 0..500 {
        if let quant_engine_server::ws::Replay::Messages { messages, .. } =
            journal.replay_after(0, &epoch, |_| true)
        {
            if let Some(message) = messages.iter().find(|message| {
                matches!(message.body, Some(pb_events::server_message::Body::Gap(_)))
            }) {
                gap = Some(message.clone());
                break;
            }
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    let gap = gap.expect("a real Lagged must journal a Gap");
    assert!(
        gap.sequence > baseline,
        "the Gap must occupy a position after the client's last applied frame"
    );

    let mut socket = connect(&engine).await;
    let welcome = handshake_resuming_with_features(
        &mut socket,
        vec![pb_events::Channel::Log],
        baseline,
        &epoch,
        vec!["gap-frames"],
    )
    .await;

    // The window is retained in this scenario (4096 slots for ~1,025 frames),
    // so the server must take the replay path and expose the Gap. A resync
    // here would make the test vacuous: it would no longer prove that a
    // resuming client sees the hole before any successful terminator.
    assert!(
        welcome.history_complete && !welcome.resync_required,
        "this scenario must exercise the retained-window replay path"
    );

    let (complete, before) = recover_bounded(&mut socket, 4096).await;
    assert!(
        complete.contains_gap,
        "P-6: a replay across a real pump lag must not report a clean window"
    );
    assert!(
        before
            .iter()
            .any(|message| matches!(message.body, Some(pb_events::server_message::Body::Gap(_)))),
        "the Gap itself must be replayed before the terminator"
    );
    assert!(
        complete.through >= gap.sequence,
        "the terminator must cover the Gap position"
    );
    assert_eq!(
        complete.replayed,
        before.len() as u64,
        "the count must describe the frames actually written"
    );
}

/// G-06: a session that lags the fan-out ends; it must not invent a Gap.
///
/// The journal is written by the pump, not by readers. A slow session can only
/// disconnect (SubscriberOverflow); recording its own Gap would misattribute a
/// consumer backlog to a producer-side loss and corrupt the recovery contract.
#[tokio::test]
async fn g06_a_lagged_session_disconnects_without_writing_a_gap() {
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.websocket.event_buffer = 1;
    let engine = TestEngine::start_with(config).await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::Log]).await;

    let before = engine.journal_handle().last_sequence();
    let frames = engine.frames_handle();
    // Publish straight to the fan-out: these frames are deliberately not
    // journalled, so any journal growth would have to come from the session.
    for index in 0..600_u64 {
        let message = pb_events::ServerMessage {
            sequence: before + 1 + index,
            at: None,
            request_id: String::new(),
            body: Some(pb_events::server_message::Body::Log(pb_events::LogRecord {
                level: "info".to_owned(),
                target: "integration-test".to_owned(),
                message: "x".repeat(32 * 1024),
                ..Default::default()
            })),
        };
        let _ = frames.publish(message);
    }

    let deadline = std::time::Instant::now() + Duration::from_secs(15);
    let mut away = None;
    while std::time::Instant::now() < deadline {
        match next_binary(&mut socket).await {
            Some(message) => {
                if let Some(pb_events::server_message::Body::GoingAway(reason)) = message.body {
                    away = Some(reason);
                    break;
                }
            }
            None => break,
        }
    }
    let away = away.expect("a session that cannot keep up must be told why it is ending");
    assert_eq!(
        away.reason,
        pb_events::CloseReason::SubscriberOverflow as i32,
        "a consumer backlog is reported as SubscriberOverflow, not as a journal gap"
    );
    assert_eq!(
        engine.journal_handle().last_sequence(),
        before,
        "the session must not journal any frame in response to its own lag"
    );
}

/// K-02 / F-10: a client that never declared `gap-frames` cannot be shown a
/// Gap it would ignore. The server ends the connection instead.
#[tokio::test]
async fn k02_an_old_client_is_disconnected_before_it_can_miss_a_gap() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    let welcome = handshake(&mut socket, vec![pb_events::Channel::Log]).await;
    assert!(
        welcome
            .features
            .as_ref()
            .is_some_and(|features| features.supported.is_empty()),
        "a client that declared nothing is not told it supports the Gap protocol"
    );

    let gap = engine.journal_handle().push_gap(None, 0, 1);
    assert!(engine.frames_handle().publish(gap));

    let message = next_after_recovery(&mut socket)
        .await
        .expect("the server must answer the unnegotiated Gap");
    match message.body {
        Some(pb_events::server_message::Body::GoingAway(reason)) => {
            assert_eq!(
                reason.reason,
                pb_events::CloseReason::ProtocolError as i32,
                "F-10 specifies PROTOCOL_ERROR for a missing Gap capability"
            );
            assert_eq!(
                reason.retry_after_ms, 0,
                "retrying cannot add a capability the client never declared"
            );
        }
        Some(pb_events::server_message::Body::Gap(_)) => {
            panic!("the Gap must not be delivered to a client that cannot handle it")
        }
        other => panic!("expected GoingAway, got {other:?}"),
    }
    assert!(
        next_binary(&mut socket).await.is_none(),
        "the connection must close after the protocol error"
    );
}

/// B4-3: negotiation succeeds only when the client requires `gap-frames`.
#[tokio::test]
async fn capability_negotiation_announces_gap_frames() {
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    let welcome = handshake_with_features(
        &mut socket,
        vec![pb_events::Channel::Log],
        vec!["gap-frames"],
    )
    .await;
    assert_eq!(
        welcome
            .features
            .expect("the server must answer with its capabilities")
            .supported,
        vec!["gap-frames".to_owned()],
        "the Welcome must advertise exactly what both sides support"
    );
}

/// B4-3: a client that negotiates but lacks `gap-frames` is refused before any
/// business frame is sent or journalled.
#[tokio::test]
async fn capability_negotiation_rejects_a_client_without_gap_frames() {
    let engine = TestEngine::start().await;
    let before = engine.journal_handle().last_sequence();
    let mut socket = connect(&engine).await;
    hello_declaring(&mut socket, vec!["some-other-feature"]).await;

    let message = next_binary(&mut socket)
        .await
        .expect("the rejected handshake must be explained");
    match message.body {
        Some(pb_events::server_message::Body::GoingAway(reason)) => {
            assert_eq!(reason.reason, pb_events::CloseReason::ProtocolError as i32);
            assert_eq!(reason.retry_after_ms, 0);
        }
        Some(pb_events::server_message::Body::Welcome(_)) => {
            panic!("a client missing a required capability must not receive a Welcome")
        }
        other => panic!("expected GoingAway, got {other:?}"),
    }
    assert!(next_binary(&mut socket).await.is_none());
    assert_eq!(
        engine.journal_handle().last_sequence(),
        before,
        "refusing a handshake must not consume a stream position"
    );
}

/// Waits until the pump has journalled every event up to `target`.
async fn wait_for_journal_at_least(journal: &quant_engine_server::ws::SharedJournal, target: u64) {
    let deadline = std::time::Instant::now() + Duration::from_secs(10);
    while journal.last_sequence() < target {
        assert!(
            std::time::Instant::now() < deadline,
            "the pump must journal the injected event within 10s"
        );
        tokio::time::sleep(Duration::from_millis(1)).await;
    }
}

/// G-07 / LB-03: a receiver that overflows during recovery must be detected
/// before the success terminator, not after it.
///
/// The gate parks the session with the bridge snapshot already taken, so the
/// frames published here cannot be part of that snapshot. They are real pump
/// output, so the only way the client can learn about them is the live loop;
/// with an event buffer of one, they are necessarily Lagged. The session must
/// end with SubscriberOverflow and must never write ReplayComplete.
#[tokio::test]
async fn a_lagged_receiver_during_the_bridge_is_detected_before_the_terminator() {
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.websocket.event_buffer = 1;
    let gate = std::sync::Arc::new(quant_engine_server::ws::session::RecoveryGate::default());
    let engine = TestEngine::start_with_recovery_gate(config, gate.clone()).await;
    let journal = engine.journal_handle();
    gate.arm();
    let mut socket = connect(&engine).await;
    handshake_with_features(
        &mut socket,
        vec![pb_events::Channel::Log],
        vec!["gap-frames"],
    )
    .await;

    gate.wait_for(quant_engine_server::ws::session::RecoveryGate::BEFORE_BRIDGE_SNAPSHOT)
        .await;
    gate.release();
    gate.wait_for(quant_engine_server::ws::session::RecoveryGate::AFTER_BRIDGE_SNAPSHOT)
        .await;

    let before = journal.last_sequence();
    for index in 0..3 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("bridge-overflow-{index}"),
        );
    }
    wait_for_journal_at_least(&journal, before + 3).await;
    gate.release();

    let mut away = None;
    let mut terminator = false;
    while let Some(message) = next_binary(&mut socket).await {
        match message.body {
            Some(pb_events::server_message::Body::ReplayComplete(_)) => terminator = true,
            Some(pb_events::server_message::Body::GoingAway(reason)) => {
                away = Some(reason);
                break;
            }
            _ => {}
        }
    }
    assert!(
        !terminator,
        "an overflowed recovery must not announce a success boundary"
    );
    let away = away.expect("an overflowed recovery must end the session");
    assert_eq!(
        away.reason,
        pb_events::CloseReason::SubscriberOverflow as i32,
        "a consumer backlog during recovery is reported as SubscriberOverflow"
    );
    assert!(
        away.message.contains("during recovery"),
        "the detail must identify the recovery window, got {:?}",
        away.message
    );
}

/// G-07 / BR-01: continuous writes across the bridge snapshot still end in a
/// terminator whose boundary is exactly the snapshot, and live frames above
/// that boundary are delivered once, after the terminator.
#[tokio::test]
async fn a_bridge_under_continuous_writes_terminates() {
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.websocket.event_buffer = 16;
    let gate = std::sync::Arc::new(quant_engine_server::ws::session::RecoveryGate::default());
    let engine = TestEngine::start_with_recovery_gate(config, gate.clone()).await;
    let journal = engine.journal_handle();

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "seed-1");
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "seed-2");
    wait_for_journal_at_least(&journal, 2).await;

    let mut first = connect(&engine).await;
    let welcome = handshake(&mut first, vec![pb_events::Channel::Log]).await;
    let (first_complete, _) = recover(&mut first).await;
    let resume_after = first_complete.through;
    drop(first);
    gate.arm();

    // These are already journalled before the resumed connection exists, so
    // they arrive in its initial replay.
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "replayed-1");
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "replayed-2");
    wait_for_journal_at_least(&journal, resume_after + 2).await;

    let mut socket = connect(&engine).await;
    let resumed = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log],
        resume_after,
        &welcome.epoch,
        vec![pb_events::Channel::Log],
    )
    .await;
    assert!(
        !resumed.resync_required,
        "the retained position must be recoverable"
    );

    gate.wait_for(quant_engine_server::ws::session::RecoveryGate::BEFORE_BRIDGE_SNAPSHOT)
        .await;
    let bridge_start = journal.last_sequence();
    for index in 0..2 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("bridge-{index}"),
        );
    }
    wait_for_journal_at_least(&journal, bridge_start + 2).await;
    gate.release();

    gate.wait_for(quant_engine_server::ws::session::RecoveryGate::AFTER_BRIDGE_SNAPSHOT)
        .await;
    let snapshot = journal.last_sequence();
    for index in 0..2 {
        engine.app.events().log(
            &context(),
            "info",
            "integration-test",
            &format!("live-{index}"),
        );
    }
    wait_for_journal_at_least(&journal, snapshot + 2).await;
    gate.release();

    let (complete, before) = recover(&mut socket).await;
    assert!(!complete.contains_gap, "this window has no holes");
    assert_eq!(
        complete.through, snapshot,
        "the terminator must name the bridge snapshot watermark"
    );
    assert_eq!(
        complete.replayed,
        before.len() as u64,
        "the count must describe the frames actually written"
    );
    let mut sequences = Vec::new();
    for frame in &before {
        assert!(
            frame.sequence > resume_after && frame.sequence <= snapshot,
            "every bridged frame must lie inside (resume_after, snapshot]"
        );
        sequences.push(frame.sequence);
    }
    assert!(
        sequences.windows(2).all(|pair| pair[0] < pair[1]),
        "the bridge must not duplicate or reorder frames: {sequences:?}"
    );

    for expected in [snapshot + 1, snapshot + 2] {
        let frame = next_binary(&mut socket)
            .await
            .expect("live frames above the bridge must follow the terminator");
        assert_eq!(
            frame.sequence, expected,
            "each live frame must arrive once and in order after the terminator"
        );
    }
}

/// Load generator for BR-01: one Tokio task that keeps publishing real log
/// events until the test signals it to stop.
///
/// The publisher is not a batch: it starts before the resumed handshake and
/// runs across the bridge snapshot, the bridge writes and the live phase. Each
/// event is waited on at the journal before the next one, so the test knows
/// exactly how many sequences it caused and can drain to the final one.
const CONTINUOUS_PUBLISH_INTERVAL: Duration = Duration::from_millis(20);
const CONTINUOUS_PUBLISH_MAX_EVENTS: u64 = 512;

struct ContinuousPublisher {
    stop: Arc<AtomicBool>,
    published: Arc<AtomicU64>,
    handle: JoinHandle<()>,
}

impl ContinuousPublisher {
    fn start(app: EngineApp, journal: quant_engine_server::ws::SharedJournal) -> Self {
        let stop = Arc::new(AtomicBool::new(false));
        let published = Arc::new(AtomicU64::new(0));
        let task_stop = Arc::clone(&stop);
        let task_published = Arc::clone(&published);
        let handle = tokio::spawn(async move {
            let mut index = 0u64;
            while index < CONTINUOUS_PUBLISH_MAX_EVENTS && !task_stop.load(Ordering::SeqCst) {
                let before = journal.last_sequence();
                app.events().log(
                    &context(),
                    "info",
                    "integration-test",
                    &format!("continuous-{index}"),
                );
                task_published.fetch_add(1, Ordering::SeqCst);
                wait_for_journal_at_least(&journal, before + 1).await;
                index += 1;
                if index < CONTINUOUS_PUBLISH_MAX_EVENTS && !task_stop.load(Ordering::SeqCst) {
                    tokio::time::sleep(CONTINUOUS_PUBLISH_INTERVAL).await;
                }
            }
        });
        Self {
            stop,
            published,
            handle,
        }
    }

    fn published(&self) -> u64 {
        self.published.load(Ordering::SeqCst)
    }

    fn is_running(&self) -> bool {
        !self.stop.load(Ordering::SeqCst)
    }

    fn stop(&self) {
        self.stop.store(true, Ordering::SeqCst);
    }

    async fn finish(self) -> u64 {
        let published = self.published.load(Ordering::SeqCst);
        tokio::time::timeout(Duration::from_secs(10), self.handle)
            .await
            .expect("the continuous publisher must stop within 10s")
            .expect("the continuous publisher must not panic");
        published
    }
}

/// BR-01: a publisher that runs continuously across the bridge must still end
/// in a finite, exact recovery.
///
/// Unlike the bounded two-by-two test above, this one starts an independent
/// Tokio task before the resumed handshake and never pauses it at a batch
/// boundary. The test only synchronizes on real journal watermarks and the
/// recovery gate, then stops the task with an atomic signal once live frames
/// have been observed. The assertions cover the bridge snapshot, the bridge
/// frame interval, the live continuation and the exact final sequence count.
#[tokio::test]
async fn a_bridge_terminates_while_a_continuous_publisher_is_running() {
    // 64 is small enough that a runaway bridge would overflow, and large enough
    // for the 20 ms publisher to keep the phase gates short. It is not enlarged
    // to hide an unbounded backlog.
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.websocket.event_buffer = 64;
    let gate = Arc::new(quant_engine_server::ws::session::RecoveryGate::default());
    let engine = TestEngine::start_with_recovery_gate(config, Arc::clone(&gate)).await;
    let journal = engine.journal_handle();

    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "seed-1");
    engine
        .app
        .events()
        .log(&context(), "info", "integration-test", "seed-2");
    wait_for_journal_at_least(&journal, 2).await;

    let mut first = connect(&engine).await;
    let welcome = handshake(&mut first, vec![pb_events::Channel::Log]).await;
    let (first_complete, _) = recover(&mut first).await;
    let resume_after = first_complete.through;
    drop(first);
    gate.arm();

    let publisher = ContinuousPublisher::start(engine.app.clone(), journal.clone());

    let mut socket = connect(&engine).await;
    let resumed = handshake_resuming_with_scope(
        &mut socket,
        vec![pb_events::Channel::Log],
        resume_after,
        &welcome.epoch,
        vec![pb_events::Channel::Log],
    )
    .await;
    assert!(
        !resumed.resync_required,
        "the retained position must be recoverable"
    );

    gate.wait_for(quant_engine_server::ws::session::RecoveryGate::BEFORE_BRIDGE_SNAPSHOT)
        .await;
    let bridge_base = journal.last_sequence();
    let published_at_bridge_gate = publisher.published();
    wait_for_journal_at_least(&journal, bridge_base + 3).await;
    assert!(
        publisher.published() > published_at_bridge_gate,
        "the publisher must keep writing while the bridge snapshot is held"
    );
    gate.release();

    gate.wait_for(quant_engine_server::ws::session::RecoveryGate::AFTER_BRIDGE_SNAPSHOT)
        .await;
    let through = gate.snapshot();
    assert!(
        through > 0,
        "the bridge must have a real snapshot watermark"
    );
    assert!(
        publisher.is_running(),
        "the publisher must still be running when the bridge snapshot is taken"
    );
    let published_at_snapshot_gate = publisher.published();
    let sequence_at_snapshot_gate = journal.last_sequence();
    wait_for_journal_at_least(&journal, sequence_at_snapshot_gate + 3).await;
    assert!(
        publisher.published() > published_at_snapshot_gate,
        "the publisher must keep writing after the snapshot and before release"
    );
    gate.release();

    let (complete, before) = recover_bounded(&mut socket, 128).await;
    assert!(!complete.contains_gap, "this window has no holes");
    assert_eq!(
        complete.through, through,
        "the terminator must name the exact bridge snapshot watermark"
    );
    assert_eq!(
        complete.replayed,
        before.len() as u64,
        "the count must describe the frames actually written"
    );

    let mut bridged = Vec::new();
    for frame in &before {
        assert!(
            frame.sequence > resume_after && frame.sequence <= through,
            "every bridged frame must lie inside (resume_after, through]"
        );
        bridged.push(frame.sequence);
    }
    assert!(
        bridged.windows(2).all(|pair| pair[0] < pair[1]),
        "the bridge must not duplicate or reorder frames: {bridged:?}"
    );
    assert!(
        bridged.iter().any(|sequence| *sequence > bridge_base),
        "the bridge must contain frames written by the continuous publisher \
         after the before-snapshot gate, not only the initial replay"
    );

    // Read enough live frames to prove the session reached the live phase under
    // load, then stop the publisher and drain exactly to its final sequence.
    let mut live = Vec::new();
    while live.len() < 8 {
        let frame = next_binary(&mut socket)
            .await
            .expect("live frames above the bridge must follow the terminator");
        let expected = through + 1 + live.len() as u64;
        assert_eq!(
            frame.sequence, expected,
            "each live frame must arrive once and in order after the terminator"
        );
        live.push(frame.sequence);
    }
    let published_at_live = publisher.published();
    assert!(
        published_at_live > published_at_snapshot_gate,
        "the publisher must still be producing when live frames arrive"
    );

    publisher.stop();
    let published = publisher.finish().await;
    let final_sequence = journal.last_sequence();
    assert!(
        final_sequence >= through + live.len() as u64,
        "the publisher must have caused at least the observed live frames"
    );
    assert!(
        published >= 8,
        "the continuous publisher must publish a non-trivial stream, got {published}"
    );

    while (live.len() as u64) < final_sequence - through {
        let frame = next_binary(&mut socket)
            .await
            .expect("every journalled live frame must reach the client");
        let expected = through + 1 + live.len() as u64;
        assert_eq!(
            frame.sequence, expected,
            "the live phase must be dense through the final published sequence"
        );
        live.push(frame.sequence);
    }
    assert_eq!(
        live.len() as u64,
        final_sequence - through,
        "the client must receive exactly the live frames the publisher caused"
    );
}
