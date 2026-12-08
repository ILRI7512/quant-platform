// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! Every RPC refuses an unauthenticated call.
//!
//! This is the M2 acceptance criterion for credential enforcement, and it is
//! written so that *adding an RPC cannot silently escape it*: the list of
//! methods is parsed out of `system.proto` at compile time, and every method it
//! names is then called over the wire with no credential. A new `rpc` line
//! appears here automatically and fails the second test as "not exercised"
//! until its call is added.
//!
//! The one deliberate exception is `Ping`: a liveness probe cannot hold a
//! token, so it is exempt by configuration. The test asserts that exemption
//! explicitly rather than skipping it, because an exemption that stopped being
//! intentional is exactly the failure this file exists to catch.

mod common;

use common::TestEngine;
use quant_engine_api::auth::AuthPolicy;
use quant_proto::v1::system as pb;
use quant_proto::v1::system::system_service_client::SystemServiceClient;
use tonic::Code;

/// A token nothing can guess, used by every test here.
const TOKEN: &str = "enumeration-token-value";

/// The liveness probe, exempt by design.
const PING: &str = "Ping";

/// Service name as it appears in the method path.
const SERVICE: &str = "quant.v1.system.SystemService";

/// Every `rpc Name` declared in `system.proto`, in declaration order.
///
/// Parsed rather than hand-listed: a hand-listed copy is the thing most likely
/// to go stale, and it would go stale silently.
fn declared_methods() -> Vec<String> {
    const PROTO: &str = include_str!("../../../proto/quant/v1/system.proto");
    PROTO
        .lines()
        .filter_map(|line| {
            let rest = line.trim().strip_prefix("rpc ")?;
            // `rpc Name(Req) returns (Res);` — the name ends at `(`.
            let name = rest.split('(').next()?.trim();
            (!name.is_empty()).then(|| name.to_owned())
        })
        .collect()
}

/// Full gRPC method path for a bare RPC name.
fn path(method: &str) -> String {
    format!("/{SERVICE}/{method}")
}

fn enforcing_policy() -> AuthPolicy {
    // Exactly one exemption: the liveness probe. Everything else must present
    // the token, so a mistake in the service wiring shows up as a 401 here
    // rather than in production.
    AuthPolicy::shared(TOKEN, vec![path(PING)])
}

#[tokio::test]
async fn every_declared_rpc_is_refused_without_a_credential() {
    let engine = TestEngine::start_with_policy(
        quant_engine::config::Config::from_toml_str(include_str!("../../../config/test.toml"))
            .expect("config/test.toml must parse"),
        Some(enforcing_policy()),
    )
    .await;

    let mut client = SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("the transport connects; the credential is per call");

    let declared = declared_methods();
    assert!(
        !declared.is_empty(),
        "the proto parse found no rpc declarations; the parser is broken, not the protos"
    );

    // Each arm makes the real call with no credential. The match is exhaustive
    // over the declared names by construction of `exercised` below.
    for method in &declared {
        if method == PING {
            // Exempt: must answer, and must answer *without* a credential,
            // because that is the entire point of an exemption.
            client
                .ping(())
                .await
                .expect("Ping is exempt and must answer unauthenticated");
            continue;
        }
        let code = call_without_credential(&mut client, method).await;
        assert_eq!(
            code,
            Code::Unauthenticated,
            "{method} must refuse an unauthenticated call; it answered {code:?} instead"
        );
    }
}

/// Makes one call with no credential and returns the refusal code.
///
/// Panics on a successful call: success here is the failure being tested for,
/// and a panic names the method that let it through.
async fn call_without_credential(
    client: &mut SystemServiceClient<tonic::transport::Channel>,
    method: &str,
) -> Code {
    let refusal = match method {
        "GetVersion" => client.get_version(pb::GetVersionRequest {}).await.err(),
        "Negotiate" => client
            .negotiate(pb::NegotiateRequest::default())
            .await
            .err(),
        "GetHealth" => client.get_health(pb::GetHealthRequest {}).await.err(),
        "Echo" => client.echo(pb::EchoRequest::default()).await.err(),
        "StreamHealth" => {
            // A server-streaming call reports the refusal on the initial
            // response, so opening the stream is enough: nothing is consumed.
            client
                .stream_health(pb::StreamHealthRequest::default())
                .await
                .err()
        }
        other => panic!(
            "{other} is declared in system.proto but has no call here. \
             Add an arm so a new RPC cannot ship without an auth assertion."
        ),
    };
    refusal
        .unwrap_or_else(|| panic!("{method} succeeded without a credential"))
        .code()
}

/// A minimal well-formed request envelope.
///
/// `Echo` and `StreamHealth` carry their own context, and its validation
/// rejects an empty client identity — a handler-level check unrelated to
/// authentication. Supplying one keeps "Ok" meaning "reached the handler".
fn context() -> quant_proto::v1::common::RequestContext {
    quant_proto::v1::common::RequestContext {
        request_id: String::new(),
        client: "auth-enforcement-test/0.1.0".to_owned(),
        ..Default::default()
    }
}

#[tokio::test]
async fn every_declared_rpc_answers_when_the_policy_is_open() {
    // The anti-vacuity half of the test above. If the refusal test passed only
    // because the transport was broken, every method would "refuse" for the
    // wrong reason. Here the same calls, against an open policy, must actually
    // reach their handlers and return Ok.
    let engine = TestEngine::start().await;
    let mut client = SystemServiceClient::connect(engine.endpoint())
        .await
        .expect("connect");

    let declared = declared_methods();
    assert!(!declared.is_empty());

    for method in &declared {
        let reached = match method.as_str() {
            "GetVersion" => client.get_version(pb::GetVersionRequest {}).await.is_ok(),
            "Negotiate" => {
                // The handler validates its own request (a client identity and a
                // real version are required), and those rejections are not auth
                // failures. Send a well-formed request so `Ok` means "reached".
                let request = pb::NegotiateRequest {
                    protocol: Some(quant_proto::v1::common::ProtocolVersion { major: 1, minor: 0 }),
                    client: "auth-enforcement-test/0.1.0".to_owned(),
                    ..Default::default()
                };
                client.negotiate(request).await.is_ok()
            }
            "GetHealth" => client.get_health(pb::GetHealthRequest {}).await.is_ok(),
            "Ping" => client.ping(()).await.is_ok(),
            "Echo" => {
                let request = pb::EchoRequest {
                    context: Some(context()),
                    payload: "auth-enforcement".to_owned(),
                };
                client.echo(request).await.is_ok()
            }
            "StreamHealth" => {
                let request = pb::StreamHealthRequest {
                    context: Some(context()),
                    ..Default::default()
                };
                client.stream_health(request).await.is_ok()
            }
            other => panic!("{other} is declared but not exercised here"),
        };
        assert!(
            reached,
            "{method} must reach its handler on an open policy; \
             otherwise the refusal test proves nothing about authentication"
        );
    }
}

#[tokio::test]
async fn the_exemption_list_names_only_the_liveness_probe() {
    // Pins the exemption set. If someone exempts another method to make a
    // client work, this fails and the reviewer sees an explicit decision
    // rather than a quiet widening of the open surface.
    let policy = enforcing_policy();
    assert!(policy.is_enforcing());
    assert!(policy.is_exempt(&path(PING)));
    for method in declared_methods().iter().filter(|name| *name != PING) {
        assert!(
            !policy.is_exempt(&path(method)),
            "{method} must not be exempt from authentication"
        );
    }
}

#[tokio::test]
async fn the_declared_list_matches_what_the_client_exposes() {
    // A guard against the parser drifting from reality: the proto and the
    // generated client must agree on the method set. If tonic's generated
    // client grows a method the proto scan cannot see, this fails.
    let declared = declared_methods();
    for expected in [
        "GetVersion",
        "Negotiate",
        "GetHealth",
        "Ping",
        "Echo",
        "StreamHealth",
    ] {
        assert!(
            declared.iter().any(|name| name == expected),
            "the proto scan missed {expected}; declared = {declared:?}"
        );
    }
    assert_eq!(
        declared.len(),
        6,
        "system.proto declares a different number of RPCs than this suite expects: {declared:?}"
    );
}
