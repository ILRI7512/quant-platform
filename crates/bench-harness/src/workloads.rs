//! The traffic generator: what the harness asks the engine to do, and how it
//! times the answer.
//!
//! Three workloads, deliberately chosen so each one isolates a different cost:
//!
//! * **unary** — `Echo`, because the response already carries the server's own
//!   processing time. Comparing the client-observed round trip against that
//!   number splits the total into "engine work" and "transport plus
//!   scheduling", which is the single most useful fact a baseline can carry.
//! * **stream** — `StreamHealth`, which is server-streaming: it measures the
//!   cost of pushing frames the client did not ask for one at a time.
//! * **push** — a real WebSocket subscriber on `CHANNEL_LOG`, fed by the audit
//!   line that audited RPCs emit. The frames are genuine: the harness does not
//!   fabricate events to fill the pipe.
//!
//!   The traffic that fills it must be an RPC that actually audits. `Echo` does
//!   not — it is the hot-path probe and deliberately skips the audit branch — so
//!   driving `Echo` and then reading the log channel measures one handshake
//!   frame and nothing else. `GetHealth` audits on every call and is what
//!   [`run_audited_probe`] uses.
//!
//! Nothing here manufactures traffic the platform cannot produce on its own.

use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use futures_util::{SinkExt, StreamExt};
use prost::Message;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::events as pb_events;
use quant_proto::v1::system as pb_system;
use quant_proto::v1::system::system_service_client::SystemServiceClient;
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::Message as WsMessage;
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

/// Client identity this harness presents.
pub(crate) const CLIENT: &str = "bench-harness/0.1.0";

/// One completed unary call.
#[derive(Debug, Clone, Copy)]
pub(crate) struct UnaryObservation {
    /// Client-observed round trip.
    pub(crate) round_trip: Duration,
    /// Server-reported processing time.
    pub(crate) server_processing: Duration,
}

/// Result of a unary batch.
pub(crate) struct UnaryBatch {
    /// Successful observations.
    pub(crate) observations: Vec<UnaryObservation>,
    /// Calls that returned an error.
    pub(crate) errors: usize,
    /// Wall time the whole batch took.
    pub(crate) elapsed: Duration,
}

/// Connects a system-service client.
pub(crate) async fn connect_unary(
    endpoint: &str,
) -> Result<SystemServiceClient<tonic::transport::Channel>> {
    SystemServiceClient::connect(endpoint.to_owned())
        .await
        .with_context(|| format!("connecting a gRPC client to {endpoint}"))
}

/// Runs `iterations` `Echo` calls back to back over one channel.
///
/// Sequential on purpose: concurrent calls would measure the scheduler, not the
/// call path, and the throughput figure a reader wants here is "one client, one
/// request at a time", which is what a single-threaded strategy runtime
/// actually produces.
pub(crate) async fn run_unary(
    client: &mut SystemServiceClient<tonic::transport::Channel>,
    iterations: usize,
    payload_bytes: usize,
) -> UnaryBatch {
    let payload = "x".repeat(payload_bytes);
    let mut observations = Vec::with_capacity(iterations);
    let mut errors = 0usize;

    let started = Instant::now();
    for index in 0..iterations {
        let request = pb_system::EchoRequest {
            context: Some(pb_common::RequestContext {
                request_id: format!("bench-{index}"),
                client: CLIENT.to_owned(),
                deadline_unix_ms: 0,
                labels: Default::default(),
            }),
            payload: payload.clone(),
        };

        let observed = Instant::now();
        match client.echo(request).await {
            Ok(response) => {
                let round_trip = observed.elapsed();
                let inner = response.into_inner();
                observations.push(UnaryObservation {
                    round_trip,
                    server_processing: Duration::from_micros(inner.processing_micros),
                });
            }
            Err(_) => errors += 1,
        }
    }

    UnaryBatch {
        observations,
        errors,
        elapsed: started.elapsed(),
    }
}

/// Drives a batch of `GetHealth` calls.
///
/// Chosen over `Echo` purely because it audits: each call emits one log event,
/// which is what the push subscriber downstream has to receive. Timing is
/// irrelevant here, so this returns only the count that succeeded.
pub(crate) async fn run_audited_probe(
    client: &mut SystemServiceClient<tonic::transport::Channel>,
    iterations: usize,
) -> Result<usize> {
    let mut succeeded = 0usize;
    for _ in 0..iterations {
        if client
            .get_health(pb_system::GetHealthRequest {})
            .await
            .is_ok()
        {
            succeeded += 1;
        }
    }
    Ok(succeeded)
}

/// Times one server-streaming call.
pub(crate) struct StreamMeasurement {
    /// Inter-frame gaps, excluding the first frame (which includes setup).
    pub(crate) gaps: Vec<Duration>,
    /// Frames received.
    pub(crate) frames: usize,
    /// Time from call to the last frame.
    pub(crate) elapsed: Duration,
}

/// Runs `StreamHealth` and records the cadence it achieved.
///
/// The interesting number is the *gap* between frames against the requested
/// `interval_ms`: a stream whose gaps drift far above the interval is telling
/// you the scheduler is contended, which a frame count alone would hide.
pub(crate) async fn run_stream(
    client: &mut SystemServiceClient<tonic::transport::Channel>,
    frames: u32,
    interval: Duration,
) -> Result<StreamMeasurement> {
    let request = pb_system::StreamHealthRequest {
        context: Some(pb_common::RequestContext {
            request_id: "bench-stream".to_owned(),
            client: CLIENT.to_owned(),
            deadline_unix_ms: 0,
            labels: Default::default(),
        }),
        max_events: frames,
        #[allow(clippy::cast_possible_truncation)]
        interval_ms: interval.as_millis() as u32,
    };

    let started = Instant::now();
    let mut stream = client
        .stream_health(request)
        .await
        .context("opening the health stream")?
        .into_inner();

    let mut gaps = Vec::new();
    let mut received = 0usize;
    let mut previous: Option<Instant> = None;

    while let Some(frame) = stream.next().await {
        frame.context("a health frame failed")?;
        received += 1;
        let now = Instant::now();
        if let Some(last) = previous {
            gaps.push(now.duration_since(last));
        }
        previous = Some(now);
    }

    Ok(StreamMeasurement {
        gaps,
        frames: received,
        elapsed: started.elapsed(),
    })
}

/// A connected push-channel subscriber.
pub(crate) struct PushSubscriber {
    socket: WebSocketStream<MaybeTlsStream<TcpStream>>,
    /// Frames that arrived and were decoded.
    pub(crate) received: usize,
    /// Bytes of framed payload (the protobuf body, not the WS framing).
    pub(crate) payload_bytes: usize,
}

impl PushSubscriber {
    /// Opens the push channel and subscribes to the log channel.
    pub(crate) async fn connect(url: &str) -> Result<Self> {
        let (mut socket, _response) = tokio_tungstenite::connect_async(url)
            .await
            .with_context(|| format!("connecting the push channel at {url}"))?;

        let hello = pb_events::ClientMessage {
            request_id: "hello-bench".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: CLIENT.to_owned(),
                subscribe: vec![pb_events::Channel::Log as i32],
                resume_after: 0,
                epoch: String::new(),
                features: Some(pb_events::Features {
                    supported: vec!["gap-frames".to_owned()],
                }),
                resume_scope: Vec::new(),
            })),
        };

        socket
            .send(WsMessage::Binary(hello.encode_to_vec().into()))
            .await
            .context("sending Hello")?;

        // The Welcome is the proof the subscription was granted; without it the
        // harness would silently measure an empty pipe.
        loop {
            match socket.next().await {
                Some(Ok(WsMessage::Binary(bytes))) => {
                    let message = pb_events::ServerMessage::decode(bytes.as_ref())
                        .context("decoding the first server frame")?;
                    match message.body {
                        Some(pb_events::server_message::Body::Welcome(welcome)) => {
                            if welcome.channels.is_empty() {
                                anyhow::bail!("the server granted no channels");
                            }
                            break;
                        }
                        Some(pb_events::server_message::Body::Error(error)) => {
                            anyhow::bail!("the server refused the subscription: {}", error.message);
                        }
                        _ => {}
                    }
                }
                Some(Ok(WsMessage::Close(_))) | None => {
                    anyhow::bail!("the push channel closed before Welcome");
                }
                Some(Ok(_)) => {}
                Some(Err(error)) => {
                    return Err(error).context("reading the handshake");
                }
            }
        }

        Ok(Self {
            socket,
            received: 0,
            payload_bytes: 0,
        })
    }

    /// Drains frames for `duration`, counting what arrives.
    ///
    /// Returns the number of frames and the elapsed time, because a count
    /// without a window says nothing about rate.
    pub(crate) async fn drain(&mut self, duration: Duration) -> Result<(usize, Duration)> {
        let deadline = Instant::now() + duration;
        let mut count = 0usize;
        let started = Instant::now();

        loop {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break;
            }
            match tokio::time::timeout(remaining, self.socket.next()).await {
                Ok(Some(Ok(WsMessage::Binary(bytes)))) => {
                    // Decoding is part of the cost a real subscriber pays, so a
                    // frame that arrives but cannot be decoded is a failure, not
                    // a free one.
                    let message = pb_events::ServerMessage::decode(bytes.as_ref())
                        .context("decoding a push frame")?;
                    if matches!(message.body, Some(pb_events::server_message::Body::Log(_))) {
                        count += 1;
                        self.payload_bytes += bytes.len();
                    }
                }
                Ok(Some(Ok(WsMessage::Close(_)))) | Ok(None) => break,
                // Ping/Pong/Text are transport chatter, not payload.
                Ok(Some(Ok(_))) => {}
                Ok(Some(Err(error))) => return Err(error).context("reading a push frame"),
                // The timeout elapsed: the window is over.
                Err(_) => break,
            }
        }

        self.received += count;
        Ok((count, started.elapsed()))
    }
}
