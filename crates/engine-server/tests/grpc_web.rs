// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! gRPC-Web interface tests.
//!
//! These exercise the exact wire shape a browser sees: an HTTP/1.1 POST with
//! `content-type: application/grpc-web+proto`, a length-prefixed body, and a
//! trailer frame at the end of the response. Going through `hyper` rather than
//! a `tonic` client is the point — a tonic client would speak HTTP/2 gRPC and
//! never touch the `GrpcWebLayer` under test.

mod common;

use common::TestEngine;
use http::{Request, StatusCode};
use http_body_util::{BodyExt, Full};
use hyper::body::Bytes;
use hyper_util::client::legacy::Client;
use hyper_util::rt::TokioExecutor;
use prost::Message;
use quant_proto::v1::system as pb_system;

/// gRPC-Web frame flag for a data frame.
const FLAG_DATA: u8 = 0x00;
/// gRPC-Web frame flag for the trailing metadata frame.
const FLAG_TRAILER: u8 = 0x80;

/// Encodes one protobuf message as a gRPC-Web data frame.
fn frame(message: &impl Message) -> Vec<u8> {
    let payload = message.encode_to_vec();
    let mut out = Vec::with_capacity(payload.len() + 5);
    out.push(FLAG_DATA);
    out.extend_from_slice(
        &u32::try_from(payload.len())
            .expect("payload fits u32")
            .to_be_bytes(),
    );
    out.extend_from_slice(&payload);
    out
}

/// One decoded frame from a gRPC-Web response.
struct Frame {
    flag: u8,
    payload: Vec<u8>,
}

/// Splits a gRPC-Web response body into frames.
fn split_frames(mut raw: &[u8]) -> Vec<Frame> {
    let mut frames = Vec::new();
    while raw.len() >= 5 {
        let flag = raw[0];
        let len = u32::from_be_bytes([raw[1], raw[2], raw[3], raw[4]]) as usize;
        if raw.len() < 5 + len {
            break;
        }
        frames.push(Frame {
            flag,
            payload: raw[5..5 + len].to_vec(),
        });
        raw = &raw[5 + len..];
    }
    frames
}

/// Posts a gRPC-Web request and returns the status plus the raw body.
async fn call(
    engine: &TestEngine,
    path: &str,
    body: Vec<u8>,
    extra_headers: &[(&str, &str)],
) -> (StatusCode, Vec<u8>, http::HeaderMap) {
    let client: Client<_, Full<Bytes>> = Client::builder(TokioExecutor::new()).build_http();

    let mut builder = Request::builder()
        .method("POST")
        .uri(format!("{}{}", engine.endpoint(), path))
        .header("content-type", "application/grpc-web+proto")
        .header("x-grpc-web", "1")
        .header("x-request-id", "web-test-1");
    for (name, value) in extra_headers {
        builder = builder.header(*name, *value);
    }

    let request = builder
        .body(Full::new(Bytes::from(body)))
        .expect("request must build");

    let response = client
        .request(request)
        .await
        .expect("call must reach the server");
    let status = response.status();
    let headers = response.headers().clone();
    let collected = response
        .into_body()
        .collect()
        .await
        .expect("body must be readable")
        .to_bytes();
    (status, collected.to_vec(), headers)
}

#[tokio::test]
async fn unary_call_returns_a_data_frame_and_a_trailer() {
    let engine = TestEngine::start().await;

    let (status, body, headers) = call(
        &engine,
        "/quant.v1.system.SystemService/GetVersion",
        frame(&pb_system::GetVersionRequest {}),
        &[],
    )
    .await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        headers
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .unwrap_or_default(),
        "application/grpc-web+proto"
    );

    let frames = split_frames(&body);
    assert!(
        frames.len() >= 2,
        "a unary response is one data frame plus one trailer, got {} frames",
        frames.len()
    );
    assert_eq!(frames[0].flag, FLAG_DATA);
    assert_eq!(
        frames.last().expect("trailer frame").flag,
        FLAG_TRAILER,
        "the response must end with a trailer frame"
    );

    let response = <pb_system::GetVersionResponse as Message>::decode(&frames[0].payload[..])
        .expect("data frame must decode");
    let server = response.server.expect("server info must be present");
    assert_eq!(server.protocol.expect("revision").major, 1);
}

#[tokio::test]
async fn unary_error_carries_grpc_status_in_the_trailer() {
    let engine = TestEngine::start().await;

    // A blank client identity is a real error (the audit trail needs an
    // identity), unlike an incompatible revision, which is a successful answer
    // carrying `compatible = false`.
    let (status, body, headers) = call(
        &engine,
        "/quant.v1.system.SystemService/Negotiate",
        frame(&pb_system::NegotiateRequest {
            protocol: Some(quant_proto::v1::common::ProtocolVersion { major: 1, minor: 0 }),
            client: "   ".to_owned(),
            context: None,
        }),
        &[],
    )
    .await;

    assert_eq!(
        status,
        StatusCode::OK,
        "gRPC-Web reports errors out of band"
    );

    // A failed unary call has no message to deliver, so the browser transport
    // reads the status from the response headers. A successful call puts the
    // same fields in a trailer frame instead.
    let header_status = headers
        .get("grpc-status")
        .and_then(|value| value.to_str().ok())
        .map(str::to_owned);
    let trailer_status = split_frames(&body)
        .into_iter()
        .find(|frame| frame.flag == FLAG_TRAILER)
        .and_then(|frame| {
            let text = String::from_utf8_lossy(&frame.payload).into_owned();
            text.strip_prefix("grpc-status:")
                .map(|rest| rest.trim().to_owned())
        });

    let reported = header_status.or(trailer_status).unwrap_or_else(|| {
        panic!(
            "the failure must be reported, headers {:?} body {:?}",
            headers,
            String::from_utf8_lossy(&body)
        )
    });
    assert_eq!(
        reported, "3",
        "a blank identity must map to INVALID_ARGUMENT"
    );

    let message = headers
        .get("grpc-message")
        .and_then(|value| value.to_str().ok())
        .unwrap_or_default();
    assert!(
        !message.is_empty(),
        "the failure must carry a human readable message"
    );
}

#[tokio::test]
async fn server_streaming_yields_multiple_data_frames_then_a_trailer() {
    let engine = TestEngine::start().await;

    let (status, body, _headers) = call(
        &engine,
        "/quant.v1.system.SystemService/StreamHealth",
        frame(&pb_system::StreamHealthRequest {
            context: None,
            max_events: 3,
            interval_ms: 10,
        }),
        &[],
    )
    .await;

    assert_eq!(status, StatusCode::OK);

    let frames = split_frames(&body);
    assert!(
        !frames.is_empty(),
        "no frames parsed; raw body was {:?}",
        String::from_utf8_lossy(&body)
    );
    let data: Vec<&Frame> = frames.iter().filter(|f| f.flag == FLAG_DATA).collect();
    assert_eq!(
        data.len(),
        3,
        "max_events must bound the stream, got {} frames",
        data.len()
    );
    assert_eq!(frames.last().expect("trailer").flag, FLAG_TRAILER);

    for (index, frame) in data.iter().enumerate() {
        let event = <pb_system::HealthEvent as Message>::decode(&frame.payload[..])
            .expect("stream frame must decode");
        assert_eq!(
            event.sequence,
            u64::try_from(index + 1).expect("index fits"),
            "stream frames are numbered from 1"
        );
        assert!(
            !event.components.is_empty(),
            "every frame reports the wired components"
        );
    }
}

#[tokio::test]
async fn an_expired_wire_deadline_is_refused_with_deadline_exceeded() {
    // A browser sets `grpc-timeout`; it has no protobuf envelope in hand. The
    // server must honour that header on the same path as an envelope deadline.
    // This cannot go through a tonic client — tonic consumes the header
    // locally and reports Cancelled without ever sending the request — so the
    // check is made on the raw grpc-web wire.
    let engine = TestEngine::start().await;

    let (status, body, headers) = call(
        &engine,
        "/quant.v1.system.SystemService/GetVersion",
        frame(&pb_system::GetVersionRequest {}),
        &[("grpc-timeout", "1n")],
    )
    .await;

    assert_eq!(
        status,
        StatusCode::OK,
        "gRPC-Web reports errors out of band"
    );

    let reported = headers
        .get("grpc-status")
        .and_then(|value| value.to_str().ok())
        .map(str::to_owned)
        .or_else(|| {
            split_frames(&body)
                .into_iter()
                .find(|frame| frame.flag == FLAG_TRAILER)
                .and_then(|frame| {
                    let text = String::from_utf8_lossy(&frame.payload).into_owned();
                    text.strip_prefix("grpc-status:")
                        .map(|rest| rest.trim().to_owned())
                })
        })
        .unwrap_or_else(|| {
            panic!(
                "a refused call must report a status; headers {:?} body {:?}",
                headers,
                String::from_utf8_lossy(&body)
            )
        });

    assert_eq!(
        reported, "4",
        "an elapsed grpc-timeout must map to DEADLINE_EXCEEDED, not to a served call"
    );
}

#[tokio::test]
async fn a_binary_grpc_post_is_rejected_on_the_web_layer() {
    let engine = TestEngine::start().await;

    // Plain gRPC framing (`application/grpc`) over the web endpoint must not be
    // silently accepted: the web layer only speaks grpc-web.
    let client: Client<_, Full<Bytes>> = Client::builder(TokioExecutor::new()).build_http();
    let request = Request::builder()
        .method("POST")
        .uri(format!(
            "{}/quant.v1.system.SystemService/GetVersion",
            engine.endpoint()
        ))
        .header("content-type", "application/grpc")
        .body(Full::new(Bytes::from(frame(
            &pb_system::GetVersionRequest {},
        ))))
        .expect("request must build");

    // HTTP/1.1 is accepted by the server (that is what the web layer needs),
    // so a plain gRPC body arrives without the trailing frame and the handler
    // must fail rather than answer with a bogus message.
    let response = client.request(request).await;
    match response {
        Ok(response) => {
            let status = response.status();
            let body = response
                .into_body()
                .collect()
                .await
                .map(|b| b.to_bytes())
                .unwrap_or_default();
            assert!(
                !status.is_success() || split_frames(&body).iter().any(|f| f.flag == FLAG_TRAILER),
                "a non-web request must not get a plain unary answer"
            );
        }
        Err(_) => {
            // A transport-level refusal is also an acceptable outcome: the
            // requirement is only that no bogus success escapes.
        }
    }
}
