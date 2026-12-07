//! Protocol negotiation rules.
//!
//! Version negotiation is the first thing every client does, so the rules
//! live in the domain layer and are unit tested here rather than buried in
//! the gRPC adapter.

use crate::error::{EngineError, ProtocolRevision};

/// Result of a negotiation, independent of transport.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Negotiation {
    /// Revision selected for the rest of the connection.
    pub revision: ProtocolRevision,
    /// Client identity supplied during the handshake, for logs.
    pub client: String,
}

/// Negotiates a revision with a client.
///
/// An empty client identity is rejected: anonymous clients cannot be
/// correlated with audit records, and every platform client knows its name.
pub fn negotiate(
    server: ProtocolRevision,
    client: ProtocolRevision,
    client_name: &str,
) -> Result<Negotiation, EngineError> {
    let name = client_name.trim();
    if name.is_empty() {
        return Err(EngineError::Config(
            "negotiation requires a non-empty client identity".into(),
        ));
    }
    server.check(client)?;
    Ok(Negotiation {
        revision: server,
        client: name.to_owned(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const SERVER: ProtocolRevision = ProtocolRevision { major: 1, minor: 2 };

    #[test]
    fn accepts_identical_revision() {
        let outcome = negotiate(SERVER, SERVER, "python-runtime/0.1.0").expect("compatible");
        assert_eq!(outcome.revision, SERVER);
        assert_eq!(outcome.client, "python-runtime/0.1.0");
    }

    #[test]
    fn accepts_older_client_minor() {
        let client = ProtocolRevision { major: 1, minor: 0 };
        assert!(negotiate(SERVER, client, "web/0.1.0").is_ok());
    }

    #[test]
    fn rejects_newer_client_minor() {
        let client = ProtocolRevision { major: 1, minor: 9 };
        let err = negotiate(SERVER, client, "web/0.1.0").expect_err("incompatible");
        assert_eq!(err.error_code(), 3);
    }

    #[test]
    fn rejects_foreign_major() {
        let client = ProtocolRevision { major: 7, minor: 0 };
        assert!(negotiate(SERVER, client, "web/0.1.0").is_err());
    }

    #[test]
    fn rejects_blank_client_identity() {
        let err = negotiate(SERVER, SERVER, "   ").expect_err("blank identity");
        assert_eq!(err.error_code(), 1);
    }

    #[test]
    fn trims_client_identity() {
        let outcome = negotiate(SERVER, SERVER, "  cli  ").expect("compatible");
        assert_eq!(outcome.client, "cli");
    }
}
