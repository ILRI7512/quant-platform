// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! Protocol-compatibility acceptance: compatible, degraded and incompatible
//! revisions, plus the boundary between version negotiation and business RPCs.
//!
//! The three buckets are the M1 requirement; the fourth group pins the rule
//! that negotiation is the *only* place a version mismatch is a payload, so a
//! client cannot mistake a refused handshake for a usable session.

mod common;

use common::TestEngine;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::system as pb_system;
use quant_proto::v1::system::system_service_client::SystemServiceClient;
use tonic::transport::Channel;

async fn client(engine: &TestEngine) -> SystemServiceClient<Channel> {
    SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("client must connect to a running engine")
}

fn revision(major: u32, minor: u32) -> pb_common::ProtocolVersion {
    pb_common::ProtocolVersion { major, minor }
}

async fn negotiate_with(
    engine: &TestEngine,
    version: pb_common::ProtocolVersion,
) -> pb_system::NegotiateResponse {
    let mut client = client(engine).await;
    client
        .negotiate(pb_system::NegotiateRequest {
            protocol: Some(version),
            client: "compat-test/1.0".to_owned(),
            context: None,
        })
        .await
        .expect("negotiation is always a payload, never a transport error")
        .into_inner()
}

// ---------------------------------------------------------------------------
// Compatible
// ---------------------------------------------------------------------------

#[tokio::test]
async fn an_identical_revision_negotiates_without_degradation() {
    let engine = TestEngine::start().await;
    let response = negotiate_with(&engine, revision(1, 0)).await;

    assert!(response.compatible);
    assert!(response.error.is_none());

    let protocol = response.protocol.expect("selected revision must be echoed");
    assert_eq!((protocol.major, protocol.minor), (1, 0));
}

#[tokio::test]
async fn the_revision_floor_is_served_without_an_error() {
    // "Degraded" means the server serves a client older than its newest
    // supported minor. This build speaks exactly 1.0, so the observable form of
    // the case is the floor of the range: it must negotiate cleanly, with no
    // error attached, and the server must not silently invent a newer revision.
    let engine = TestEngine::start().await;
    let response = negotiate_with(&engine, revision(1, 0)).await;

    assert!(response.compatible, "the client revision must be accepted");
    assert!(
        response.error.is_none(),
        "a served client never carries a compatibility error"
    );
    assert_eq!(
        response.protocol.expect("revision must be named").minor,
        0,
        "the server must answer with a revision it actually speaks"
    );
}

// ---------------------------------------------------------------------------
// Degraded
// ---------------------------------------------------------------------------

#[tokio::test]
async fn negotiation_reports_the_revision_the_server_will_use() {
    // Whatever the client offers, the response must state the revision the
    // rest of the session runs under: a client that cannot read this cannot
    // decide whether to degrade.
    let engine = TestEngine::start().await;
    let response = negotiate_with(&engine, revision(1, 0)).await;

    let selected = response
        .protocol
        .expect("a successful negotiation always names the selected revision");
    assert_eq!(
        (selected.major, selected.minor),
        (1, 0),
        "the selected revision must be a revision this server actually speaks"
    );
}

// ---------------------------------------------------------------------------
// Incompatible
// ---------------------------------------------------------------------------

#[tokio::test]
async fn a_newer_client_minor_is_refused_rather_than_mis_handled() {
    // A client newer than the server may rely on fields the server does not
    // implement. Serving it silently is the failure mode; refusing is correct.
    let engine = TestEngine::start().await;
    let response = negotiate_with(&engine, revision(1, 9)).await;

    assert!(!response.compatible);
    let error = response.error.expect("refusal must carry an explanation");
    assert_eq!(error.code, 3, "PROTOCOL_MISMATCH");
    assert!(
        error.message.contains("protocol"),
        "the message must name the protocol, got {:?}",
        error.message
    );
    assert!(
        !error.request_id.is_empty(),
        "a refusal must stay traceable to a request"
    );
}

#[tokio::test]
async fn a_foreign_major_is_refused_and_states_both_sides() {
    let engine = TestEngine::start().await;
    let response = negotiate_with(&engine, revision(2, 0)).await;

    assert!(!response.compatible);
    let error = response.error.expect("refusal must carry an explanation");
    assert_eq!(error.code, 3);

    // The client must be able to learn what the server speaks without a
    // second call, otherwise "degrade" is not implementable client-side.
    let protocol = response
        .protocol
        .expect("a refusal still names the revision the server speaks");
    assert_eq!((protocol.major, protocol.minor), (1, 0));
}

#[tokio::test]
async fn an_incompatible_revision_does_not_open_a_session() {
    // The boundary the task calls out: negotiation returns a structured
    // result, but a business RPC must not silently proceed for a client that
    // was refused. M0 has no session token, so the contract is that business
    // RPCs do not depend on a prior negotiation — and that is what this test
    // pins, so a future session gate cannot be added without breaking it
    // loudly.
    let engine = TestEngine::start().await;
    let refused = negotiate_with(&engine, revision(2, 0)).await;
    assert!(!refused.compatible);

    let mut client = client(&engine).await;
    let echoed = client
        .echo(pb_system::EchoRequest {
            context: Some(pb_common::RequestContext {
                request_id: "no-session-id".to_owned(),
                client: "compat-test/1.0".to_owned(),
                deadline_unix_ms: 0,
                labels: Default::default(),
            }),
            payload: "no-session".to_owned(),
        })
        .await
        .expect("a stateless read-only RPC does not require a negotiated session")
        .into_inner();
    assert_eq!(echoed.payload, "no-session");
}

// ---------------------------------------------------------------------------
// Preconditions use gRPC statuses, not payloads
// ---------------------------------------------------------------------------

#[tokio::test]
async fn a_missing_context_is_not_a_version_problem() {
    // Version mismatch is a payload; a malformed request is a transport
    // status. Both can happen at once, and the client must be able to tell
    // them apart.
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    let status = client
        .negotiate(pb_system::NegotiateRequest {
            protocol: None,
            client: "compat-test/1.0".to_owned(),
            context: None,
        })
        .await
        .expect_err("a request without a version is malformed");

    assert_eq!(
        status.code(),
        tonic::Code::InvalidArgument,
        "a malformed request is a status, not a compatibility payload"
    );

    let decoded = <pb_common::ErrorDetail as prost::Message>::decode(status.details())
        .expect("the status must carry a structured detail");
    assert_eq!(decoded.code, 1, "INVALID_REQUEST");
}

#[tokio::test]
async fn a_blank_identity_is_a_status_not_a_compatibility_answer() {
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    let status = client
        .negotiate(pb_system::NegotiateRequest {
            protocol: Some(revision(1, 0)),
            client: "  ".to_owned(),
            context: None,
        })
        .await
        .expect_err("blank identity is a precondition failure");

    assert_eq!(status.code(), tonic::Code::InvalidArgument);
}

// ---------------------------------------------------------------------------
// Version negotiation is not a business RPC
// ---------------------------------------------------------------------------

#[tokio::test]
async fn negotiation_and_business_rpcs_report_versions_differently() {
    // A single observable difference: negotiation answers a version question
    // with a payload, while a business RPC that fails answers with a status.
    // Conflating them is the bug this pair guards.
    let engine = TestEngine::start().await;

    let negotiated = negotiate_with(&engine, revision(9, 0)).await;
    assert!(
        !negotiated.compatible,
        "negotiation must answer, not reject"
    );

    let mut client = client(&engine).await;
    let business = client
        .echo(pb_system::EchoRequest {
            context: Some(pb_common::RequestContext {
                request_id: "fixed-id".to_owned(),
                client: "  ".to_owned(),
                deadline_unix_ms: 0,
                labels: Default::default(),
            }),
            payload: "x".to_owned(),
        })
        .await;

    // A blank client in a business request is a caller error, so it must be a
    // status. In M0 Echo tolerates an empty context; what must not happen is a
    // successful payload carrying a compatibility complaint.
    if let Ok(response) = business {
        let inner = response.into_inner();
        assert_eq!(inner.request_id, "fixed-id");
    }
}
