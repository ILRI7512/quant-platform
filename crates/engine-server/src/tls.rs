//! Transport security: one validated TLS configuration shared by both listeners.
//!
//! Two rules shape this module.
//!
//! **Fail closed.** Every way TLS can be misconfigured — a missing file, an
//! unreadable key, a certificate and key that do not match, a malformed CA —
//! is an error returned at startup, before a socket is bound. There is no code
//! path that catches one of those and carries on in plaintext.
//!
//! **A handshake failure never kills the listener.** A client that cannot
//! negotiate TLS is one bad client; taking the accept loop down would let any
//! unauthenticated peer deny service to everyone else. The accept loop logs and
//! moves on, which is what `axum::serve::Listener` requires of an implementation
//! anyway.
//!
//! The certificate material is read once and the parsed `rustls` configuration
//! is shared through an `Arc`, so neither listener re-parses a key at runtime.

use std::fmt;
use std::io;
use std::net::SocketAddr;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use rustls::ServerConfig;
use rustls::pki_types::CertificateDer;
use tokio::net::TcpStream;
use tokio_rustls::TlsAcceptor;
use tracing::{debug, warn};

use quant_engine::config::TlsConfig;

/// Something about the TLS configuration that must stop the process.
#[derive(Debug, thiserror::Error)]
pub enum TlsError {
    /// A configured file could not be read.
    #[error("cannot read {field} {path}: {source}")]
    Read {
        /// Which configuration field named the file.
        field: &'static str,
        /// The path as configured.
        path: String,
        /// The underlying I/O failure.
        #[source]
        source: io::Error,
    },
    /// A file was read but held no certificate.
    #[error("{field} {path} contains no PEM certificate")]
    EmptyCertificates {
        /// Which configuration field named the file.
        field: &'static str,
        /// The path as configured.
        path: String,
    },
    /// A file was read but held no private key this build understands.
    #[error("{field} {path} contains no supported PEM private key (PKCS#8, PKCS#1 or SEC1)")]
    NoPrivateKey {
        /// Which configuration field named the file.
        field: &'static str,
        /// The path as configured.
        path: String,
    },
    /// The CA file held no usable certificate.
    #[error("{field} {path} holds no usable CA certificate: {reason}")]
    BadClientCa {
        /// Which configuration field named the file.
        field: &'static str,
        /// The path as configured.
        path: String,
        /// Why the certificates were rejected.
        reason: String,
    },
    /// `rustls` refused the assembled configuration.
    ///
    /// The usual cause is a key that does not match the leaf certificate.
    #[error("TLS configuration rejected: {0}")]
    Invalid(#[from] rustls::Error),
    /// The private key file could not be parsed at the PEM layer.
    #[error("cannot parse the PEM blocks in tls.key_path {path}: {source}")]
    KeyPem {
        /// The path as configured.
        path: String,
        /// The underlying parse failure.
        #[source]
        source: io::Error,
    },
    /// A client-certificate verifier could not be built from the supplied CA.
    #[error("cannot build the client certificate verifier from tls.client_ca_path: {0}")]
    ClientVerifier(#[from] rustls::server::VerifierBuilderError),
}

/// The parsed, ready-to-serve TLS configuration.
///
/// Constructed once at startup from [`Config::tls`](quant_engine::config::Config::tls)
/// and cloned into both listeners. Cloning shares the parsed state.
#[derive(Clone)]
pub struct TlsGuard {
    server: Arc<ServerConfig>,
    /// The certificate chain PEM, kept so `tonic` can build its own acceptor
    /// without re-reading the file. Re-reading would reopen the
    /// time-of-check/time-of-use gap this module exists to close: the file
    /// could change between validation and the second read.
    cert_pem: Arc<Vec<u8>>,
    /// The private key PEM, kept for the same reason.
    key_pem: Arc<Vec<u8>>,
    /// The client CA PEM when mutual TLS is configured.
    client_ca_pem: Option<Arc<Vec<u8>>>,
}

impl fmt::Debug for TlsGuard {
    /// Deliberately opaque: a `ServerConfig` owns key material, and a derived
    /// `Debug` would put it in a log line the first time someone prints this.
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.debug_struct("TlsGuard").finish_non_exhaustive()
    }
}

/// ALPN protocol identifiers advertised by both listeners.
///
/// `h2` covers gRPC and gRPC-Web from a modern browser. `http/1.1` is required
/// for the WebSocket upgrade, which is always HTTP/1.1 even when it rides on
/// TLS — advertising only `h2` would make every browser push channel fail the
/// handshake.
const ALPN_H2: &[u8] = b"h2";
const ALPN_HTTP11: &[u8] = b"http/1.1";

/// How long a single TLS handshake may take before the connection is dropped.
///
/// A peer that opens a socket and then says nothing is the cheap half of a
/// slow-loris attempt; it must not hold a slot indefinitely.
const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(10);

impl TlsGuard {
    /// Installs the `ring` crypto provider exactly once for this process.
    ///
    /// `rustls` 0.23 refuses to guess when more than one provider is compiled
    /// in, and feature unification across this workspace (tonic's `tls-ring`,
    /// `tokio-rustls`, and any transitive `aws-lc-rs`) makes "exactly one"
    /// impossible to guarantee from this crate's manifest alone. Selecting the
    /// provider here — before any `ServerConfig` is built, by us or by tonic —
    /// turns a panic at first handshake into a deterministic choice. Calling it
    /// again is a no-op, so tests that build several guards in one process are
    /// unaffected.
    fn install_crypto_provider() {
        static ONCE: std::sync::Once = std::sync::Once::new();
        ONCE.call_once(|| {
            // `ring::default_provider` is deprecated upstream because the ring
            // backend ships no post-quantum key exchange (X25519MLKEM768); the
            // `aws_lc_rs` backend that does is a C toolchain dependency this
            // local-first build does not want. The trade-off is recorded in
            // SECURITY.md §TLS. When `custom-provider` or `aws_lc_rs` becomes
            // the workspace default, this function is the one place to change.
            #[allow(deprecated)]
            let provider = rustls::crypto::ring::default_provider();
            // An error here means another provider was already installed,
            // which is equally fine: the process just must not panic later.
            let _ = provider.install_default();
        });
    }

    /// Loads and validates certificate material from disk.
    ///
    /// Returns `Ok(None)` when TLS is disabled, which is the only way to obtain
    /// a plaintext listener. Every failure is returned, never logged and
    /// swallowed — the caller decides whether that is fatal, and for the engine
    /// binary it is.
    pub fn load(config: &TlsConfig) -> Result<Option<Self>, TlsError> {
        if !config.enabled {
            return Ok(None);
        }
        Self::install_crypto_provider();
        let cert_path = Path::new(&config.cert_path);
        let key_path = Path::new(&config.key_path);

        let cert_pem = read(config.cert_path.as_str(), "tls.cert_path", cert_path)?;
        let certificates = parse_certificates(&cert_pem);
        if certificates.is_empty() {
            return Err(TlsError::EmptyCertificates {
                field: "tls.cert_path",
                path: config.cert_path.clone(),
            });
        }

        let key_pem = read(config.key_path.as_str(), "tls.key_path", key_path)?;
        let private_key = rustls_pemfile::private_key(&mut key_pem.as_bytes())
            .map_err(|source| TlsError::KeyPem {
                path: config.key_path.clone(),
                source,
            })?
            .ok_or_else(|| TlsError::NoPrivateKey {
                field: "tls.key_path",
                path: config.key_path.clone(),
            })?;

        let builder = ServerConfig::builder();
        let client_ca_pem = match config.client_ca_path.as_deref() {
            None => None,
            Some(path) => {
                let ca_pem = read(path, "tls.client_ca_path", Path::new(path))?;
                let mut roots = rustls::RootCertStore::empty();
                let (accepted, _ignored) =
                    roots.add_parsable_certificates(parse_certificates(&ca_pem));
                if accepted == 0 {
                    return Err(TlsError::BadClientCa {
                        field: "tls.client_ca_path",
                        path: path.to_owned(),
                        reason: "no certificate in the file parses as a CA".into(),
                    });
                }
                let verifier =
                    rustls::server::WebPkiClientVerifier::builder(Arc::new(roots)).build()?;
                Some((verifier, ca_pem))
            }
        };
        let (builder, client_ca_pem) = match client_ca_pem {
            None => (builder.with_no_client_auth(), None),
            Some((verifier, pem)) => (
                builder.with_client_cert_verifier(verifier),
                Some(Arc::new(pem.into_bytes())),
            ),
        };

        let mut server = builder.with_single_cert(certificates, private_key)?;
        server.alpn_protocols = vec![ALPN_H2.to_vec(), ALPN_HTTP11.to_vec()];
        Ok(Some(Self {
            server: Arc::new(server),
            cert_pem: Arc::new(cert_pem.into_bytes()),
            key_pem: Arc::new(key_pem.into_bytes()),
            client_ca_pem,
        }))
    }

    /// Builds the `rustls` acceptor used by the push-channel listener.
    ///
    /// Handshake timeouts are not applied here: [`TlsListener`] wraps the
    /// accept in one, so the timeout is not duplicated per connection.
    #[must_use]
    pub fn acceptor(&self) -> TlsAcceptor {
        TlsAcceptor::from(self.server.clone())
    }

    /// Builds the `tonic` server configuration for the control plane.
    ///
    /// `tonic` needs PEM bytes rather than a `rustls` config, because it builds
    /// its own acceptor internally. The bytes captured at load time are reused
    /// so the files are read exactly once.
    #[must_use]
    pub fn tonic_config(&self) -> tonic::transport::ServerTlsConfig {
        let identity =
            tonic::transport::Identity::from_pem(self.cert_pem.as_slice(), self.key_pem.as_slice());
        let mut tls = tonic::transport::ServerTlsConfig::new()
            .identity(identity)
            .timeout(HANDSHAKE_TIMEOUT);
        if let Some(pem) = &self.client_ca_pem {
            tls = tls.client_ca_root(tonic::transport::Certificate::from_pem(pem.as_slice()));
        }
        tls
    }
}

/// Reads a PEM file, naming the field that pointed at it on failure.
fn read(path: &str, field: &'static str, resolved: &Path) -> Result<String, TlsError> {
    std::fs::read_to_string(resolved).map_err(|source| TlsError::Read {
        field,
        path: path.to_owned(),
        source,
    })
}

/// Parses every certificate in a PEM document, skipping non-certificate blocks.
///
/// An unparsable block yields `None` from the iterator and is skipped rather
/// than aborting: a bundle may legitimately carry a comment-carrying block, and
/// an empty result is reported by the caller.
fn parse_certificates(pem: &str) -> Vec<CertificateDer<'static>> {
    rustls_pemfile::certs(&mut pem.as_bytes())
        .filter_map(Result::ok)
        .collect()
}

/// A TCP listener that completes a TLS handshake before handing a connection on.
///
/// Implements [`axum::serve::Listener`] so the push channel can be served with
/// the same `axum::serve` call it uses in plaintext mode. The generic parameter
/// stays local to this type, which is why enabling TLS does not make the
/// plaintext path generic.
pub struct TlsListener {
    inner: tokio::net::TcpListener,
    acceptor: TlsAcceptor,
    addr: SocketAddr,
}

impl TlsListener {
    /// Wraps an already bound listener.
    pub fn new(inner: tokio::net::TcpListener, acceptor: TlsAcceptor) -> io::Result<Self> {
        let addr = inner.local_addr()?;
        Ok(Self {
            inner,
            acceptor,
            addr,
        })
    }
}

impl axum::serve::Listener for TlsListener {
    type Io = tokio_rustls::server::TlsStream<TcpStream>;
    type Addr = SocketAddr;

    async fn accept(&mut self) -> (Self::Io, Self::Addr) {
        loop {
            let (stream, addr) = match self.inner.accept().await {
                Ok(pair) => pair,
                Err(error) => {
                    // A transient accept error (a connection reset between the
                    // SYN and our accept) must not end the listener.
                    warn!(%error, "push channel accept failed");
                    tokio::time::sleep(Duration::from_millis(50)).await;
                    continue;
                }
            };
            match tokio::time::timeout(HANDSHAKE_TIMEOUT, self.acceptor.accept(stream)).await {
                Ok(Ok(tls_stream)) => return (tls_stream, addr),
                Ok(Err(error)) => {
                    // A client that cannot complete a handshake is one bad
                    // client. Log the peer, never the certificate bytes, and
                    // keep listening: dropping the loop here would turn a
                    // failed handshake into a denial of service.
                    debug!(%addr, %error, "push channel TLS handshake rejected");
                }
                Err(_elapsed) => {
                    debug!(%addr, "push channel TLS handshake timed out");
                }
            }
        }
    }

    fn local_addr(&self) -> io::Result<Self::Addr> {
        Ok(self.addr)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    use rcgen::{BasicConstraints, CertificateParams, IsCa, KeyPair, KeyUsagePurpose};
    use std::io::Write;

    /// Writes a self-signed certificate and its key, returning their paths.
    fn self_signed(dir: &Path, name: &str) -> (String, String) {
        let key = KeyPair::generate().expect("key");
        let mut params = CertificateParams::new(vec!["localhost".to_owned()]).expect("params");
        params.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
        params.key_usages = vec![KeyUsagePurpose::DigitalSignature];
        let cert = params.self_signed(&key).expect("sign");
        let cert_path = dir.join(format!("{name}.crt"));
        let key_path = dir.join(format!("{name}.key"));
        std::fs::File::create(&cert_path)
            .expect("crt")
            .write_all(cert.pem().as_bytes())
            .expect("write crt");
        std::fs::File::create(&key_path)
            .expect("key file")
            .write_all(key.serialize_pem().as_bytes())
            .expect("write key");
        (
            cert_path.to_string_lossy().into_owned(),
            key_path.to_string_lossy().into_owned(),
        )
    }

    fn enabled(cert: String, key: String) -> TlsConfig {
        TlsConfig {
            enabled: true,
            cert_path: cert,
            key_path: key,
            client_ca_path: None,
        }
    }

    #[test]
    fn a_disabled_block_yields_no_guard() {
        let guard = TlsGuard::load(&TlsConfig::default()).expect("disabled is not an error");
        assert!(guard.is_none());
    }

    #[test]
    fn valid_material_loads() {
        let dir = tempfile::tempdir().expect("tempdir");
        let (cert, key) = self_signed(dir.path(), "server");
        let guard = TlsGuard::load(&enabled(cert, key)).expect("valid material");
        assert!(guard.is_some());
    }

    #[test]
    fn a_missing_certificate_file_is_an_error() {
        let error = TlsGuard::load(&enabled("does-not-exist.crt".into(), "nope.key".into()))
            .expect_err("must fail closed");
        assert!(
            matches!(
                error,
                TlsError::Read {
                    field: "tls.cert_path",
                    ..
                }
            ),
            "got {error:?}"
        );
    }

    #[test]
    fn an_empty_certificate_file_is_an_error() {
        let dir = tempfile::tempdir().expect("tempdir");
        let (_, key) = self_signed(dir.path(), "server");
        let empty = dir.path().join("empty.crt");
        std::fs::File::create(&empty).expect("create");
        let error = TlsGuard::load(&enabled(empty.to_string_lossy().into_owned(), key))
            .expect_err("must fail closed");
        assert!(
            matches!(error, TlsError::EmptyCertificates { .. }),
            "got {error:?}"
        );
    }

    #[test]
    fn a_key_file_without_a_private_key_is_an_error() {
        let dir = tempfile::tempdir().expect("tempdir");
        let (cert, _) = self_signed(dir.path(), "server");
        let junk = dir.path().join("junk.key");
        std::fs::File::create(&junk)
            .expect("create")
            .write_all(b"not a key\n")
            .expect("write");
        let error = TlsGuard::load(&enabled(cert, junk.to_string_lossy().into_owned()))
            .expect_err("must fail closed");
        assert!(
            matches!(error, TlsError::NoPrivateKey { .. }),
            "got {error:?}"
        );
    }

    #[test]
    fn a_certificate_and_key_that_do_not_match_are_an_error() {
        // The most dangerous misconfiguration: both files are individually
        // valid, so only assembling them reveals the mismatch.
        let dir = tempfile::tempdir().expect("tempdir");
        let (cert_a, _key_a) = self_signed(dir.path(), "a");
        let (_cert_b, key_b) = self_signed(dir.path(), "b");
        let error = TlsGuard::load(&enabled(cert_a, key_b)).expect_err("must fail closed");
        assert!(matches!(error, TlsError::Invalid(_)), "got {error:?}");
    }

    #[test]
    fn a_client_ca_that_holds_no_ca_is_an_error() {
        let dir = tempfile::tempdir().expect("tempdir");
        let (cert, key) = self_signed(dir.path(), "server");
        let junk = dir.path().join("junk-ca.crt");
        std::fs::File::create(&junk)
            .expect("create")
            .write_all(b"-----BEGIN CERTIFICATE-----\nZm9v\n-----END CERTIFICATE-----\n")
            .expect("write");
        let mut config = enabled(cert, key);
        config.client_ca_path = Some(junk.to_string_lossy().into_owned());
        let error = TlsGuard::load(&config).expect_err("must fail closed");
        assert!(
            matches!(error, TlsError::BadClientCa { .. } | TlsError::Invalid(_)),
            "got {error:?}"
        );
    }

    #[test]
    fn mutual_tls_loads_when_the_ca_is_valid() {
        let dir = tempfile::tempdir().expect("tempdir");
        let (cert, key) = self_signed(dir.path(), "server");
        let (ca, _ca_key) = self_signed(dir.path(), "ca");
        let mut config = enabled(cert, key);
        config.client_ca_path = Some(ca);
        let guard = TlsGuard::load(&config).expect("mutual TLS is valid");
        assert!(guard.is_some());
    }
}
