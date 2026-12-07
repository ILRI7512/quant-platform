// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! Interface tests: the generated tonic client against a real listening
//! engine. These are the closest thing to "call it the way a Python or Web
//! client will" that can run inside `cargo test`.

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

#[tokio::test]
async fn get_version_reports_protocol_and_build() {
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    let response = client
        .get_version(pb_system::GetVersionRequest {})
        .await
        .expect("GetVersion must succeed")
        .into_inner();

    let server = response.server.expect("server info must be present");
    let version = server.version.expect("version must be present");
    assert_eq!(version.major, 0);
    assert_eq!(version.minor, 1);
    assert_eq!(version.patch, 0);

    let protocol = server.protocol.expect("protocol must be present");
    assert_eq!((protocol.major, protocol.minor), (1, 0));

    assert!(server.started_at.is_some(), "started_at must be set");
    assert!(!server.platform.is_empty(), "platform must be reported");
}

#[tokio::test]
async fn negotiate_accepts_the_current_protocol() {
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    let response = client
        .negotiate(pb_system::NegotiateRequest {
            protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
            client: "integration-test/1.0".to_owned(),
            context: None,
        })
        .await
        .expect("Negotiate must succeed")
        .into_inner();

    assert!(response.compatible);
    assert!(response.error.is_none());
    let protocol = response.protocol.expect("protocol must be echoed");
    assert_eq!((protocol.major, protocol.minor), (1, 0));
}

#[tokio::test]
async fn negotiate_rejects_a_future_major_version() {
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    let response = client
        .negotiate(pb_system::NegotiateRequest {
            protocol: Some(pb_common::ProtocolVersion { major: 2, minor: 0 }),
            client: "integration-test/1.0".to_owned(),
            context: None,
        })
        .await
        .expect("a version mismatch is a payload, not a transport error")
        .into_inner();

    assert!(!response.compatible);
    let error = response.error.expect("mismatch must carry an explanation");
    assert_eq!(error.code, 3, "PROTOCOL_MISMATCH");
    assert!(
        error.message.contains("protocol"),
        "message should explain the mismatch, got {:?}",
        error.message
    );
}

#[tokio::test]
async fn negotiate_rejects_a_blank_client_identity() {
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    let status = client
        .negotiate(pb_system::NegotiateRequest {
            protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
            client: "   ".to_owned(),
            context: None,
        })
        .await
        .expect_err("blank identity must be rejected");

    assert_eq!(status.code(), tonic::Code::InvalidArgument);
    let decoded = <pb_common::ErrorDetail as prost::Message>::decode(status.details())
        .expect("status must carry an ErrorDetail");
    assert!(!decoded.message.is_empty());
}

#[tokio::test]
async fn get_health_reports_only_wired_components() {
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    let response = client
        .get_health(pb_system::GetHealthRequest {})
        .await
        .expect("GetHealth must succeed")
        .into_inner();

    assert_eq!(response.status, 1, "overall must be SERVING");
    assert!(response.checked_at.is_some());

    let names: Vec<&str> = response
        .components
        .iter()
        .map(|c| c.component.as_str())
        .collect();
    assert_eq!(
        names,
        ["core-engine"],
        "M0 must not report components it never contacted"
    );
    assert!(response.components.iter().all(|c| c.status == 1));
}

#[tokio::test]
async fn ping_is_cheap_and_succeeds() {
    let engine = TestEngine::start().await;
    let mut client = client(&engine).await;

    client
        .ping(())
        .await
        .expect("Ping must succeed without a payload");
}
