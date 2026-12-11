// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! Transport-security tests: a real engine, real certificates, real handshakes.
//!
//! The unit tests in `src/tls.rs` prove that material is *validated*. These
//! prove that it is actually *used*: a client that trusts the test CA can call
//! both transports over TLS, and a client that does not is refused. Without
//! this, a configuration bug that silently fell back to plaintext would still
//! pass every unit test.

mod common;

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use common::TestEngine;
use futures_util::{SinkExt, StreamExt};
use prost::Message;
use quant_engine::config::Config;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::events as pb_events;
use quant_proto::v1::system as pb_system;
use quant_proto::v1::system::system_service_client::SystemServiceClient;
use rcgen::{
    BasicConstraints, CertificateParams, DnType, ExtendedKeyUsagePurpose, IsCa, Issuer, KeyPair,
    KeyUsagePurpose,
};
use rustls::pki_types::CertificateDer;
use tokio::io::AsyncWriteExt;
use tokio_tungstenite::tungstenite::Message as WsMessage;

/// Paths to the generated test PKI.
struct Pki {
    ca_pem: String,
    cert_path: String,
    key_path: String,
}

/// Writes a CA plus a server leaf certificate it signs.
///
/// The leaf carries both `localhost` and `127.0.0.1` as SANs so a test can
/// connect to the loopback address while presenting the name the client
/// expects. A real deployment does not need this, but a test that had to pick
/// one would either skip SNI verification or skip loopback.
///
/// `leaf_validity` overrides the leaf's validity window. `rcgen` defaults to
/// 1975–4096, which makes it impossible to express "the certificate expired
/// last week" without reaching into the params; taking an explicit
/// `(not_before, not_after)` is how the expiry test exists at all. Pass `None`
/// for the default window.
fn write_pki_with_validity(
    dir: &Path,
    leaf_validity: Option<(time::OffsetDateTime, time::OffsetDateTime)>,
) -> Pki {
    // The CA must be able to sign, which `WebPkiClientVerifier` and the server
    // chain builder both check via basic constraints, not by convention.
    let ca_key = KeyPair::generate().expect("CA key");
    let mut ca_params = CertificateParams::new(Vec::new()).expect("CA params");
    ca_params.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
    ca_params.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
    ca_params
        .distinguished_name
        .push(DnType::CommonName, "quant-platform test CA");
    let ca_cert = ca_params.self_signed(&ca_key).expect("CA certificate");

    let leaf_key = KeyPair::generate().expect("leaf key");
    let mut leaf_params =
        CertificateParams::new(vec!["localhost".to_owned(), "127.0.0.1".to_owned()])
            .expect("leaf params");
    leaf_params.is_ca = IsCa::ExplicitNoCa;
    leaf_params.key_usages = vec![KeyUsagePurpose::DigitalSignature];
    leaf_params.extended_key_usages = vec![ExtendedKeyUsagePurpose::ServerAuth];
    leaf_params
        .distinguished_name
        .push(DnType::CommonName, "quant-platform test server");
    if let Some((not_before, not_after)) = leaf_validity {
        leaf_params.not_before = not_before;
        leaf_params.not_after = not_after;
    }
    let leaf_cert = leaf_params
        .signed_by(&leaf_key, &Issuer::from_params(&ca_params, &ca_key))
        .expect("signed leaf");

    let cert_path = dir.join("server.crt");
    let key_path = dir.join("server.key");
    std::fs::write(&cert_path, leaf_cert.pem()).expect("write leaf certificate");
    std::fs::write(&key_path, leaf_key.serialize_pem()).expect("write leaf key");

    Pki {
        ca_pem: ca_cert.pem(),
        cert_path: cert_path.to_string_lossy().into_owned(),
        key_path: key_path.to_string_lossy().into_owned(),
    }
}

/// Installs the process-wide crypto provider.
///
/// The engine installs it on first load, but a test client may build its own
/// configuration before the engine starts, and `rustls` panics rather than
/// guesses when a workspace compiles in more than one provider.
fn install_crypto_provider() {
    static ONCE: std::sync::Once = std::sync::Once::new();
    ONCE.call_once(|| {
        #[allow(deprecated)]
        let provider = rustls::crypto::ring::default_provider();
        let _ = provider.install_default();
    });
}

/// Boots an engine whose both listeners speak TLS with the generated material.
async fn start_tls_engine() -> (TestEngine, Pki) {
    start_tls_engine_with(None).await
}

/// As [`start_tls_engine`], but the leaf certificate's validity is overridden.
async fn start_tls_engine_with(
    leaf_validity: Option<(time::OffsetDateTime, time::OffsetDateTime)>,
) -> (TestEngine, Pki) {
    install_crypto_provider();
    let dir = tempfile::tempdir().expect("tempdir");
    // The PKI must outlive the engine, so the directory is leaked into the
    // process. A `TempDir` dropped here would delete the certificate files
    // while the listener still points at them — a reload would then fail for a
    // reason unrelated to what the test measures.
    let dir = dir.keep();
    let pki = write_pki_with_validity(&dir, leaf_validity);

    let mut config =
        Config::from_toml_str(include_str!("../../../config/test.toml")).expect("test config");
    config.tls.enabled = true;
    config.tls.cert_path = pki.cert_path.clone();
    config.tls.key_path = pki.key_path.clone();

    let engine = TestEngine::start_with(config).await;
    (engine, pki)
}

/// A gRPC client that trusts only the test CA.
async fn tls_grpc_client(
    engine: &TestEngine,
    pki: &Pki,
) -> SystemServiceClient<tonic::transport::Channel> {
    let tls = tonic::transport::ClientTlsConfig::new()
        .ca_certificate(tonic::transport::Certificate::from_pem(pki.ca_pem.clone()))
        // The TCP connection goes to the loopback IP; the name is what the
        // certificate is checked against, exactly as a browser would.
        .domain_name("localhost");
    let channel =
        tonic::transport::Channel::from_shared(format!("https://127.0.0.1:{}", engine.addr.port()))
            .expect("endpoint")
            .tls_config(tls)
            .expect("client tls config")
            .connect()
            .await
            .expect("TLS client must connect");
    SystemServiceClient::new(channel)
}

/// A `rustls` client configuration that trusts only the test CA.
fn ws_client_config(pki: &Pki) -> Arc<rustls::ClientConfig> {
    install_crypto_provider();
    let mut roots = rustls::RootCertStore::empty();
    let ca_der = CertificateDer::from(
        pem_body(&pki.ca_pem).expect("the CA PEM must contain one certificate"),
    );
    roots.add(ca_der).expect("the CA must be usable as a root");
    Arc::new(
        rustls::ClientConfig::builder()
            .with_root_certificates(roots)
            .with_no_client_auth(),
    )
}

/// Extracts the DER body of the first PEM certificate.
fn pem_body(pem: &str) -> Option<Vec<u8>> {
    const BEGIN: &str = "-----BEGIN CERTIFICATE-----";
    const END: &str = "-----END CERTIFICATE-----";
    let start = pem.find(BEGIN)? + BEGIN.len();
    let end = pem[start..].find(END)? + start;
    let body: String = pem[start..end].split_whitespace().collect();
    let mut out = Vec::with_capacity(body.len() / 4 * 3);
    let raw = body.as_bytes();
    let mut buffer: u32 = 0;
    let mut bits = 0;
    for &byte in raw {
        let value = match byte {
            b'A'..=b'Z' => byte - b'A',
            b'a'..=b'z' => byte - b'a' + 26,
            b'0'..=b'9' => byte - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            b'=' => break,
            _ => return None,
        };
        buffer = (buffer << 6) | u32::from(value);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buffer >> bits) as u8);
        }
    }
    Some(out)
}

#[tokio::test]
async fn grpc_over_tls_serves_the_system_service() {
    let (engine, pki) = start_tls_engine().await;
    let mut client = tls_grpc_client(&engine, &pki).await;

    let response = client
        .get_version(pb_system::GetVersionRequest {})
        .await
        .expect("GetVersion must succeed over TLS")
        .into_inner();

    let server = response.server.expect("server info must be present");
    assert_eq!(server.version.expect("version").major, 0);
    assert!(!server.platform.is_empty(), "platform must be reported");
}

#[tokio::test]
async fn the_push_channel_upgrades_over_tls() {
    // This also proves the ALPN advertisement is right: the WebSocket upgrade
    // is HTTP/1.1, so a server advertising only `h2` fails this handshake.
    let (engine, pki) = start_tls_engine().await;

    let connector = tokio_tungstenite::Connector::Rustls(ws_client_config(&pki));
    let url = format!("wss://localhost:{}/ws", engine.push_addr.port());
    let (mut socket, _response) =
        tokio_tungstenite::connect_async_tls_with_config(url, None, false, Some(connector))
            .await
            .expect("the push channel must complete a TLS handshake and upgrade");

    socket
        .send(WsMessage::Binary(
            pb_events::ClientMessage {
                request_id: "hello-tls".to_owned(),
                body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                    protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                    client: "tls-integration-test/1.0".to_owned(),
                    subscribe: vec![pb_events::Channel::Log as i32],
                    resume_after: 0,
                    epoch: String::new(),
                    features: None,
                    resume_scope: Vec::new(),
                })),
            }
            .encode_to_vec()
            .into(),
        ))
        .await
        .expect("frame must be sent");

    let frame = tokio::time::timeout(Duration::from_secs(5), socket.next())
        .await
        .expect("the server must answer within 5s")
        .expect("the socket must not fail")
        .expect("the frame must be valid");
    let body = match frame {
        WsMessage::Binary(bytes) => {
            <pb_events::ServerMessage as Message>::decode(&bytes[..])
                .expect("every frame must decode")
                .body
        }
        other => panic!("expected a binary Welcome frame, got {other:?}"),
    };
    assert!(
        matches!(body, Some(pb_events::server_message::Body::Welcome(_))),
        "a TLS client must be greeted like any other"
    );
}

#[tokio::test]
async fn a_plaintext_client_cannot_use_a_tls_listener() {
    let (engine, _pki) = start_tls_engine().await;

    // Raw TCP: send an HTTP/2 preface, the first bytes a plaintext gRPC client
    // would send. TLS reads the leading `P` (0x50) as a record content type,
    // finds it invalid, and answers with a TLS alert.
    //
    // The assertion is on *what* came back, not merely that the read ended: a
    // server that had quietly fallen back to plaintext would instead have
    // replied with a connection preface / SETTINGS frame, whose first byte is
    // not an alert.
    let mut stream = tokio::net::TcpStream::connect(engine.addr)
        .await
        .expect("TCP connect must succeed: the listener is bound");
    stream
        .write_all(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
        .await
        .expect("write must reach the socket");

    let mut buffer = [0_u8; 8];
    let read = tokio::time::timeout(
        Duration::from_secs(5),
        tokio::io::AsyncReadExt::read(&mut stream, &mut buffer),
    )
    .await
    .expect("the server must react within 5s")
    .expect("the read must not fail at the transport level");

    assert!(
        read > 0,
        "the listener must reject the handshake, not hang silently"
    );
    // TLS record content types: 20 change_cipher_spec, 21 alert, 22 handshake,
    // 23 application_data. An alert is the only correct answer to a preface.
    assert_eq!(
        buffer[0], 21,
        "expected a TLS alert (content type 21), got byte {:#04x} — \
         a plaintext HTTP/2 reply would mean the listener is not terminating TLS",
        buffer[0]
    );
}

#[tokio::test]
async fn a_client_that_distrusts_the_ca_is_refused() {
    let (engine, _pki) = start_tls_engine().await;

    // No custom root store: the default one does not contain the test CA, so
    // verification must fail. If this connected, the server would be running
    // with verification disabled somewhere.
    let tls = tonic::transport::ClientTlsConfig::new().domain_name("localhost");
    let attempt =
        tonic::transport::Channel::from_shared(format!("https://127.0.0.1:{}", engine.addr.port()))
            .expect("endpoint")
            .tls_config(tls)
            .expect("client tls config")
            .connect()
            .await;

    assert!(
        attempt.is_err(),
        "an untrusted certificate must not be accepted"
    );
}

#[tokio::test]
async fn an_expired_certificate_is_refused() {
    // A leaf that stopped being valid a week ago. The CA and the hostname are
    // both correct, so the *only* reason verification may fail is the validity
    // window — which is what makes this test about expiry rather than about
    // trust.
    let expired_from = time::OffsetDateTime::now_utc() - time::Duration::days(14);
    let expired_to = time::OffsetDateTime::now_utc() - time::Duration::days(7);
    let (engine, pki) = start_tls_engine_with(Some((expired_from, expired_to))).await;

    // `TlsGuard::load` does not check validity dates: it parses the chain and
    // the key and hands them to `rustls`, which validates *peers*, not itself.
    // So the engine binds and listens as usual, and the refusal has to come
    // from the client — that is the real deployment shape too, since the client
    // is the party whose verification decides whether the channel opens.
    let tls = tonic::transport::ClientTlsConfig::new()
        .ca_certificate(tonic::transport::Certificate::from_pem(pki.ca_pem.clone()))
        .domain_name("localhost");
    let attempt =
        tonic::transport::Channel::from_shared(format!("https://127.0.0.1:{}", engine.addr.port()))
            .expect("endpoint")
            .tls_config(tls)
            .expect("client tls config")
            .connect()
            .await;

    assert!(
        attempt.is_err(),
        "a certificate outside its validity window must not be accepted, \\
         even when its chain and name are correct"
    );
}
