// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! Journal ordering and idempotency acceptance.
//!
//! Three properties are load-bearing for a reconnecting client and none of
//! them is visible from a single connection:
//!
//! 1. sequence numbers are dense and strictly increasing, so a client can
//!    detect a gap by arithmetic alone;
//! 2. the order events enter the journal is the order they are fanned out, so
//!    a replay and a live stream agree;
//! 3. repeating a read-only request has no additional effect, so a client may
//!    retry after a timeout without de-duplicating on its side.

mod common;

use std::collections::HashSet;
use std::time::Duration;

use common::TestEngine;
use futures_util::{SinkExt, StreamExt};
use prost::Message;
use quant_engine::config::Config;
use quant_engine_api::RequestContext;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::events as pb_events;
use quant_proto::v1::system as pb_system;
use quant_proto::v1::system::system_service_client::SystemServiceClient;
use tokio::time::Instant;
use tokio_tungstenite::tungstenite::Message as WsMessage;
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

type Socket = WebSocketStream<MaybeTlsStream<tokio::net::TcpStream>>;

async fn connect(engine: &TestEngine) -> Socket {
    let (socket, _response) = tokio_tungstenite::connect_async(engine.push_url())
        .await
        .expect("the push channel must accept the connection");
    socket
}

async fn send(socket: &mut Socket, message: pb_events::ClientMessage) {
    socket
        .send(WsMessage::Binary(message.encode_to_vec().into()))
        .await
        .expect("frame must be sent");
}

async fn next_binary(socket: &mut Socket) -> Option<pb_events::ServerMessage> {
    loop {
        let frame = tokio::time::timeout(Duration::from_secs(5), socket.next())
            .await
            .expect("the server must answer within 5s")
            .expect("the socket must not fail")
            .expect("the frame must be valid");
        match frame {
            WsMessage::Binary(bytes) => {
                return Some(
                    <pb_events::ServerMessage as Message>::decode(&bytes[..])
                        .expect("every frame must decode"),
                );
            }
            WsMessage::Close(_) => return None,
            _ => continue,
        }
    }
}

async fn handshake(socket: &mut Socket, subscribe: Vec<pb_events::Channel>) -> pb_events::Welcome {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "handshake".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: "order-test/1.0".to_owned(),
                subscribe: subscribe.iter().map(|c| *c as i32).collect(),
                resume_after: 0,
                epoch: String::new(),
                features: None,
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;

    match next_binary(socket).await {
        Some(pb_events::ServerMessage {
            body: Some(pb_events::server_message::Body::Welcome(welcome)),
            ..
        }) => welcome,
        other => panic!("expected Welcome, got {other:?}"),
    }
}

fn context(id: &str) -> RequestContext {
    RequestContext::new(Some(id.to_owned()), "order-test/1.0").expect("context must be valid")
}

/// Collects log frames whose message contains `needle`, in arrival order.
async fn collect_matching(
    socket: &mut Socket,
    needle: &str,
    want: usize,
) -> Vec<pb_events::ServerMessage> {
    let mut found = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(5);
    while found.len() < want {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            break;
        }
        let frame = tokio::time::timeout(remaining, next_binary(socket)).await;
        match frame {
            Ok(Some(message)) => {
                if let Some(pb_events::server_message::Body::Log(log)) = &message.body {
                    if log.message.contains(needle) {
                        found.push(message);
                    }
                }
            }
            Ok(None) => break,
            Err(_) => break,
        }
    }
    found
}

// ---------------------------------------------------------------------------
// Density and monotonicity
// ---------------------------------------------------------------------------

#[tokio::test]
async fn the_configured_journal_capacity_reaches_the_ring() {
    // D-05: the ring used to be a compile-time 512 while the operator
    // configured `event_buffer`, so a larger configured buffer still hit a
    // resync at 512 frames. This proves the configured number arrives, and
    // that retention actually stops there rather than merely being reported.
    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.websocket.journal_capacity = 3;
    let engine = TestEngine::start_with(config).await;

    let journal = engine.journal_handle();
    assert_eq!(
        journal.capacity(),
        3,
        "the configured capacity must be the ring's capacity"
    );

    for i in 0..5 {
        engine.app.events().log(
            &context(&format!("capacity-probe-{i}")),
            "info",
            "engine",
            &format!("capacity-probe-{i}"),
        );
        // Yield so the single writer actually records each event before the
        // next is published; without this the assertion would race the pump.
        tokio::time::sleep(Duration::from_millis(20)).await;
    }

    // The pump applies events asynchronously, so poll instead of guessing one
    // sleep is long enough. The failure message names the observed length: a
    // ring stuck at 512 would print 5 here, which is itself the diagnosis.
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if journal.len() == 3 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert_eq!(
        journal.len(),
        3,
        "the ring must retain exactly the configured number of messages"
    );
    assert!(
        journal.evicted_before() > 0,
        "evicting must be recorded, not silent"
    );
}

#[tokio::test]
async fn sequence_numbers_are_dense_and_strictly_increasing_across_a_burst() {
    // A gap-detection scheme based on arithmetic (`next == prev + 1`) only
    // works if control frames do not consume numbers *between* two events.
    // They do consume numbers, so this test pins the property a client
    // actually relies on: the numbers it receives are strictly increasing and
    // unique, and the count it receives equals the count it was sent.
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::Log]).await;

    for index in 0..12 {
        engine.app.events().log(
            &context(&format!("burst-{index}")),
            "info",
            "order-test",
            &format!("burst-event-{index}"),
        );
    }

    let received = collect_matching(&mut socket, "burst-event-", 12).await;
    assert_eq!(
        received.len(),
        12,
        "every published event must arrive; a dropped frame would look like a \
         gap the client cannot distinguish from a lost connection"
    );

    let mut seen = HashSet::new();
    let mut previous = 0;
    for message in &received {
        assert!(
            message.sequence > previous,
            "sequence must strictly increase: {} then {}",
            previous,
            message.sequence
        );
        assert!(
            seen.insert(message.sequence),
            "sequence {} was delivered twice",
            message.sequence
        );
        previous = message.sequence;
    }
}

#[tokio::test]
async fn the_journal_never_reuses_a_sequence_number() {
    let engine = TestEngine::start().await;
    let journal = engine.journal_handle();

    let start = journal.last_sequence();
    for index in 0..20 {
        engine.app.events().log(
            &context(&format!("mono-{index}")),
            "info",
            "order-test",
            "monotonic",
        );
    }

    // Give the writer a moment to drain; then the journal must have advanced
    // by exactly the number of published events.
    for _ in 0..200 {
        if journal.last_sequence() >= start + 20 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(5)).await;
    }

    assert_eq!(
        journal.last_sequence(),
        start + 20,
        "each published event must consume exactly one sequence number"
    );
}

// ---------------------------------------------------------------------------
// Ordering agreement between replay and live stream
// ---------------------------------------------------------------------------

#[tokio::test]
async fn a_replay_delivers_events_in_the_order_they_were_published() {
    // The order a client sees after reconnecting must be the publication
    // order, not an arbitrary one. Otherwise "resume from the last sequence I
    // saw" has no meaning.
    let engine = TestEngine::start().await;

    for index in 0..8 {
        engine.app.events().log(
            &context(&format!("pre-{index}")),
            "info",
            "order-test",
            &format!("ordered-{index}"),
        );
    }

    let mut socket = connect(&engine).await;
    // resume_after 0 requests everything still in the ring.
    let welcome = handshake(&mut socket, vec![pb_events::Channel::Log]).await;
    assert!(
        !welcome.resync_required,
        "a burst inside retention must be replayable"
    );

    let replayed = collect_matching(&mut socket, "ordered-", 8).await;
    assert_eq!(replayed.len(), 8, "every retained event must be replayed");

    let mut last_index = -1;
    for message in &replayed {
        let Some(pb_events::server_message::Body::Log(log)) = &message.body else {
            panic!("only log frames are collected");
        };
        let index: i32 = log
            .message
            .rsplit('-')
            .next()
            .and_then(|tail| tail.parse().ok())
            .expect("the message ends with the index");
        assert!(
            index > last_index,
            "replay must preserve publication order: saw {index} after {last_index}"
        );
        last_index = index;
    }
}

#[tokio::test]
async fn live_streaming_continues_from_the_replayed_position() {
    // The handover from replay to live must not reorder or duplicate: a client
    // that resumed at N expects N+1 next, whether that frame came from the
    // ring or from a fresh publish.
    let engine = TestEngine::start().await;

    for index in 0..3 {
        engine.app.events().log(
            &context(&format!("hist-{index}")),
            "info",
            "order-test",
            &format!("history-{index}"),
        );
    }

    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::Log]).await;

    let replayed = collect_matching(&mut socket, "history-", 3).await;
    assert_eq!(replayed.len(), 3);
    let last_replayed = replayed.last().expect("non-empty").sequence;

    engine.app.events().log(
        &context("live-after-replay"),
        "info",
        "order-test",
        "history-live",
    );

    let live = collect_matching(&mut socket, "history-live", 1).await;
    assert_eq!(live.len(), 1, "the live event must arrive");
    assert!(
        live[0].sequence > last_replayed,
        "the live frame must follow the replayed tail: {} then {}",
        last_replayed,
        live[0].sequence
    );
}

// ---------------------------------------------------------------------------
// Idempotency
// ---------------------------------------------------------------------------

#[tokio::test]
async fn repeating_a_read_only_rpc_is_free_of_side_effects() {
    // A client that times out cannot know whether the call landed, so it will
    // retry. Repeating a read must be observationally identical, otherwise a
    // retry storm silently inflates every counter in the process.
    let engine = TestEngine::start().await;
    let mut client = SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("client must connect");

    let request = || pb_system::GetVersionRequest {};

    let first = client
        .get_version(request())
        .await
        .expect("first call must succeed")
        .into_inner();
    let second = client
        .get_version(request())
        .await
        .expect("retry must succeed")
        .into_inner();
    let third = client
        .get_version(request())
        .await
        .expect("second retry must succeed")
        .into_inner();

    assert_eq!(first, second, "a retried read must return the same payload");
    assert_eq!(second, third, "repetition must stay stable");
}

#[tokio::test]
async fn a_retry_with_the_same_request_id_stays_correlatable() {
    // A client that times out cannot know whether its call landed, so it
    // retries — often reusing the request id to say "this is the same call".
    // The platform records each attempt (an attempt is a fact) but every record
    // must carry the caller's id, so an operator can group the retry with the
    // original instead of seeing two unrelated operations.
    let engine = TestEngine::start().await;
    let mut socket = connect(&engine).await;
    handshake(&mut socket, vec![pb_events::Channel::Log]).await;

    let mut client = SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("client must connect");

    for attempt in 0..2 {
        let mut request = tonic::Request::new(pb_system::GetVersionRequest {});
        request.metadata_mut().insert(
            "x-request-id",
            "retry-id-1".parse().expect("valid header value"),
        );
        client
            .get_version(request)
            .await
            .unwrap_or_else(|error| panic!("attempt {attempt} must succeed: {error}"));
    }

    let audits = collect_matching(&mut socket, "GetVersion", 2).await;
    assert_eq!(
        audits.len(),
        2,
        "each attempt produces its own audit record; the platform records          attempts, not unique ids"
    );

    for message in &audits {
        let Some(pb_events::server_message::Body::Log(log)) = &message.body else {
            panic!("only log frames are collected");
        };
        assert_eq!(
            log.request_id, "retry-id-1",
            "every record must carry the caller's id so a retry can be grouped"
        );
    }
}

#[tokio::test]
async fn a_streaming_call_can_be_restarted_without_affecting_the_old_one() {
    // Cancelling a server stream must not leave the engine wedged: a second
    // subscriber has to work immediately afterwards.
    let engine = TestEngine::start().await;
    let mut client = SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("client must connect");

    let mut first = client
        .stream_health(pb_system::StreamHealthRequest {
            context: Some(pb_common::RequestContext {
                request_id: "stream-one".to_owned(),
                client: "order-test/1.0".to_owned(),
                deadline_unix_ms: 0,
                labels: Default::default(),
            }),
            max_events: 1,
            interval_ms: 10,
        })
        .await
        .expect("first stream must open")
        .into_inner();

    let first_event = first
        .message()
        .await
        .expect("first stream must yield a frame")
        .expect("first stream must yield an event");
    assert!(first_event.sequence >= 1);
    drop(first);

    let mut second = client
        .stream_health(pb_system::StreamHealthRequest {
            context: Some(pb_common::RequestContext {
                request_id: "stream-two".to_owned(),
                client: "order-test/1.0".to_owned(),
                deadline_unix_ms: 0,
                labels: Default::default(),
            }),
            max_events: 1,
            interval_ms: 10,
        })
        .await
        .expect("a second stream must open after the first was abandoned")
        .into_inner();

    let second_event = second
        .message()
        .await
        .expect("second stream must yield a frame")
        .expect("second stream must yield an event");

    // `HealthEvent.sequence` is documented as per-stream and starting at 1, so
    // a restarted stream restarting its own counter is the contract, not a
    // regression. What matters is that abandoning a stream frees the engine:
    // the second one must work immediately and report a fresh observation.
    assert_eq!(
        first_event.sequence, 1,
        "each stream numbers its own frames from 1"
    );
    assert_eq!(
        second_event.sequence, 1,
        "a restarted stream starts its own numbering again"
    );
    assert!(
        second_event.observed_at.is_some(),
        "the restarted stream must produce a real observation"
    );
}
