// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! Authentication across both transports, against a real listening engine.
//!
//! The policy object has its own unit tests; what these cover is the wiring —
//! that the layer is actually mounted outside the gRPC-Web layer, that the
//! WebSocket handshake consults the same policy, and that a refusal reaches the
//! client as `UNAUTHENTICATED` rather than as a transport error.
//!
//! The policy is injected through the harness instead of `std::env`: the
//! environment is process-wide, so two tests setting a token variable would
//! race on parallel threads. `config/tests` still covers the environment path
//! (`AuthConfig::token`) directly; here the interest is the transport wiring.

mod common;

use common::TestEngine;
use quant_engine_api::auth::{AUTH_HEADER, AuthPolicy};
use quant_proto::v1::system as pb_system;
use quant_proto::v1::system::system_service_client::SystemServiceClient;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tonic::Code;
use tonic::Request;

const TOKEN: &str = "integration-test-token-value";
/// Exempt so the probe test below has something to call without a credential.
const PING_METHOD: &str = "/quant.v1.system.SystemService/Ping";

fn policy() -> AuthPolicy {
    AuthPolicy::shared(TOKEN, vec![PING_METHOD.to_owned()])
}

#[tokio::test]
async fn credentials_are_required_and_honoured_on_both_transports() {
    let engine = TestEngine::start_with_policy(
        quant_engine::config::Config::from_toml_str(include_str!("../../../config/test.toml"))
            .expect("config/test.toml must parse"),
        Some(policy()),
    )
    .await;

    let mut client = SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("the transport connects regardless; the credential is per call");

    // 1. No credential: refused as a gRPC status the client can branch on,
    //    not as a dropped connection.
    let refused = client
        .get_version(pb_system::GetVersionRequest {})
        .await
        .expect_err("a bare call must be refused");
    assert_eq!(refused.code(), Code::Unauthenticated);

    // 2. The exempt probe still answers: a load balancer cannot hold a token.
    client
        .ping(())
        .await
        .expect("Ping is exempt and must answer without a credential");

    // 3. The credential is accepted and the handler really runs.
    let mut request = Request::new(pb_system::GetVersionRequest {});
    request
        .metadata_mut()
        .insert(AUTH_HEADER, TOKEN.parse().expect("valid metadata"));
    let response = client
        .get_version(request)
        .await
        .expect("an authenticated call must succeed")
        .into_inner();
    assert!(response.server.is_some(), "the handler must have run");

    // 4. A wrong credential is refused the same way as a missing one: the
    //    client learns "no", never "almost".
    let mut wrong = Request::new(pb_system::GetVersionRequest {});
    wrong.metadata_mut().insert(
        AUTH_HEADER,
        "not-the-token".parse().expect("valid metadata"),
    );
    let refused = client
        .get_version(wrong)
        .await
        .expect_err("a wrong credential must be refused");
    assert_eq!(refused.code(), Code::Unauthenticated);
}

#[tokio::test]
async fn the_websocket_handshake_is_guarded_by_the_same_policy() {
    let engine = TestEngine::start_with_policy(
        quant_engine::config::Config::from_toml_str(include_str!("../../../config/test.toml"))
            .expect("config/test.toml must parse"),
        Some(policy()),
    )
    .await;

    // A handshake is a plain HTTP request, so the refusal is an HTTP status
    // rather than a gRPC one.
    let refused = tokio_tungstenite::connect_async(engine.push_url()).await;
    let reason = refused.expect_err("a handshake without a credential must not upgrade");
    let rendered = reason.to_string();
    assert!(
        rendered.contains("401"),
        "the refusal must be a 401, got: {rendered}"
    );

    // The same handshake with the credential upgrades, then behaves like any
    // other session.
    let mut handshake = engine
        .push_url()
        .into_client_request()
        .expect("a ws url is a valid client request");
    handshake
        .headers_mut()
        .insert(AUTH_HEADER, TOKEN.parse().expect("valid header value"));
    let (_socket, response) = tokio_tungstenite::connect_async(handshake)
        .await
        .expect("an authenticated handshake must upgrade");
    assert_eq!(response.status().as_u16(), 101, "switching protocols");
}

#[tokio::test]
async fn a_browser_presents_its_token_as_a_subprotocol_and_gets_no_echo() {
    // A browser cannot set a header on `new WebSocket(...)`, so the token rides
    // in `Sec-WebSocket-Protocol` and the server answers with the constant
    // protocol only (ADR-0013). Both halves of that sentence are assertions
    // here: the credential must be *read*, and it must not be *reflected*.
    let engine = TestEngine::start_with_policy(
        quant_engine::config::Config::from_toml_str(include_str!("../../../config/test.toml"))
            .expect("config/test.toml must parse"),
        Some(policy()),
    )
    .await;

    // Hex, because RFC 7230 token characters exclude base64's `=`/`+`/`/`.
    let offered = format!(
        "quant.v1, quant.token.{}",
        TOKEN
            .bytes()
            .map(|byte| format!("{byte:02x}"))
            .collect::<String>()
    );

    let mut handshake = engine
        .push_url()
        .into_client_request()
        .expect("a ws url is a valid client request");
    handshake.headers_mut().insert(
        "sec-websocket-protocol",
        offered.parse().expect("valid header value"),
    );

    let (_socket, response) = tokio_tungstenite::connect_async(handshake)
        .await
        .expect("a subprotocol credential must upgrade the handshake");
    assert_eq!(response.status().as_u16(), 101, "switching protocols");

    // The response must name the constant, and nothing else. Asserting on the
    // absence of the token as a substring is not enough on its own — a server
    // could echo a *different* secret — so the value is compared exactly.
    let selected: Vec<&str> = response
        .headers()
        .get_all("sec-websocket-protocol")
        .iter()
        .filter_map(|value| value.to_str().ok())
        .collect();
    assert_eq!(
        selected,
        vec!["quant.v1"],
        "the handshake must echo the constant protocol and only that"
    );
    let rendered = format!("{response:?}");
    assert!(
        !rendered.contains(TOKEN),
        "the token must not appear anywhere in the response: {rendered}"
    );
}

#[tokio::test]
async fn a_subprotocol_without_a_token_is_still_refused() {
    // Offering the constant alone must not authenticate: otherwise any page
    // could open a push channel by naming the protocol it already knows.
    let engine = TestEngine::start_with_policy(
        quant_engine::config::Config::from_toml_str(include_str!("../../../config/test.toml"))
            .expect("config/test.toml must parse"),
        Some(policy()),
    )
    .await;

    let mut handshake = engine
        .push_url()
        .into_client_request()
        .expect("a ws url is a valid client request");
    handshake.headers_mut().insert(
        "sec-websocket-protocol",
        "quant.v1".parse().expect("valid header value"),
    );

    let refused = tokio_tungstenite::connect_async(handshake).await;
    let reason = refused.expect_err("a bare protocol offer must not upgrade");
    assert!(
        reason.to_string().contains("401"),
        "the refusal must be a 401, got: {reason}"
    );
}

#[tokio::test]
async fn an_open_configuration_still_admits_every_call() {
    // `config/test.toml` has no `[auth]` block. This pins that absence as
    // "open", so the layer cannot silently start refusing local calls.
    let engine = TestEngine::start().await;
    let mut client = SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("connect");
    client
        .get_version(pb_system::GetVersionRequest {})
        .await
        .expect("no authentication configured means no credential required");
}
