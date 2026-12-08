//! Error taxonomy for the domain layer.
//!
//! Every variant maps to exactly one `quant.v1.common.ErrorCode` on the
//! wire (see [`EngineError::error_code`]). Keeping the mapping in one
//! place means a new error cannot silently become `INTERNAL` on clients.

use std::fmt;

use time::OffsetDateTime;
use time::format_description::well_known::Rfc3339;

use crate::version::SemVer;

/// Errors produced by domain rules, before any transport concerns.
#[derive(Debug, thiserror::Error)]
pub enum EngineError {
    /// A version string could not be parsed.
    #[error("invalid version {value:?}: {reason}")]
    InvalidVersion {
        /// The offending input.
        value: String,
        /// Why it was rejected.
        reason: &'static str,
    },

    /// A configuration file was missing, unreadable or semantically invalid.
    #[error("invalid configuration: {0}")]
    Config(String),

    /// The client speaks a protocol revision this build cannot serve.
    #[error(
        "protocol mismatch: client {client_major}.{client_minor}, server {server_major}.{server_minor}"
    )]
    ProtocolMismatch {
        /// Major revision requested by the client.
        client_major: u32,
        /// Minor revision requested by the client.
        client_minor: u32,
        /// Major revision supported by this build.
        server_major: u32,
        /// Minor revision supported by this build.
        server_minor: u32,
    },

    /// A required dependency of the platform is not healthy.
    #[error("component {component:?} is unavailable: {detail}")]
    ComponentUnavailable {
        /// Stable dependency name.
        component: String,
        /// Human readable explanation.
        detail: String,
    },

    /// The addressed entity does not exist.
    #[error("{entity} {id:?} was not found")]
    NotFound {
        /// Entity kind, e.g. `session`.
        entity: &'static str,
        /// Identifier that was looked up.
        id: String,
    },

    /// The caller is not allowed to perform the operation.
    #[error("operation {operation:?} is forbidden: {reason}")]
    Forbidden {
        /// Operation name.
        operation: &'static str,
        /// Why it was refused.
        reason: String,
    },

    /// The caller's deadline elapsed before the work finished.
    #[error("deadline exceeded")]
    DeadlineExceeded,

    /// The caller did not present an acceptable credential.
    ///
    /// Kept distinct from [`EngineError::Forbidden`]: a forbidden caller is
    /// identified but lacks a permission, while an unauthenticated one was
    /// never identified at all. Retrying with the same credential cannot
    /// help; the client must authenticate.
    #[error("unauthenticated: {reason}")]
    Unauthenticated {
        /// Why the credential was refused. Never echoes the credential.
        reason: &'static str,
    },

    /// An invariant that should never break did break. Always a bug.
    #[error("internal error: {0}")]
    Internal(String),
}

impl EngineError {
    /// Numeric identifier of the matching `quant.v1.common.ErrorCode`.
    ///
    /// Returns the proto enum number so that the gRPC layer can map without
    /// depending on generated types.
    #[must_use]
    pub const fn error_code(&self) -> i32 {
        match self {
            Self::InvalidVersion { .. } | Self::Config(_) => 1, // INVALID_ARGUMENT
            Self::NotFound { .. } => 2,                         // NOT_FOUND
            Self::ProtocolMismatch { .. } => 3,                 // PROTOCOL_MISMATCH
            Self::Forbidden { .. } => 4,                        // FORBIDDEN
            Self::ComponentUnavailable { .. } => 5,             // UNAVAILABLE
            Self::Internal(_) => 7,                             // INTERNAL
            Self::DeadlineExceeded => 8,                        // DEADLINE_EXCEEDED
            Self::Unauthenticated { .. } => 9,                  // UNAUTHENTICATED
        }
    }
}

/// Protocol revision understood by this build.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ProtocolRevision {
    /// Breaking-change counter.
    pub major: u32,
    /// Backwards compatible counter.
    pub minor: u32,
}

impl ProtocolRevision {
    /// The revision this build speaks.
    pub const CURRENT: Self = Self { major: 1, minor: 0 };

    /// Checks a client revision against this build.
    ///
    /// A client is compatible when majors match and the client's minor is
    /// not newer than the server's: an older client is always served, a
    /// newer one is refused rather than silently mis-handled.
    pub fn check(&self, client: Self) -> Result<(), EngineError> {
        if client.major == self.major && client.minor <= self.minor {
            Ok(())
        } else {
            Err(EngineError::ProtocolMismatch {
                client_major: client.major,
                client_minor: client.minor,
                server_major: self.major,
                server_minor: self.minor,
            })
        }
    }
}

/// Identity of a build, rendered into `ServerInfo`.
///
/// Every field here answers "which binary is running", which is why the two
/// optional fields are carried on the struct rather than patched into the wire
/// message by whoever remembers to. A build stamp that only one conversion path
/// fills in is a build stamp that disappears the moment a second caller appears.
#[derive(Debug, Clone)]
pub struct BuildInfo {
    /// Semantic version of this binary.
    pub version: SemVer,
    /// Git commit the binary was built from, when known.
    pub git_sha: Option<String>,
    /// When the binary was built, when known. Absent for a plain
    /// `cargo build`, which stamps neither variable.
    pub build_time: Option<OffsetDateTime>,
    /// Platform label as `os/arch`, e.g. `windows/x86_64`.
    pub platform: String,
    /// Cargo profile this binary was built with, e.g. `debug` or `release`.
    pub edition: String,
}

impl BuildInfo {
    /// Version compiled into the crate from `CARGO_PKG_VERSION`.
    ///
    /// The commit and build timestamp come from `QUANT_GIT_SHA` and
    /// `QUANT_BUILD_TIME` read at compile time, so a binary carries the values
    /// that were true when it was built, not those of the machine that runs it.
    /// An unparsable timestamp is dropped rather than failing the process: a
    /// missing build stamp must not stop the engine from starting.
    #[must_use]
    pub fn current() -> Self {
        let version = env!("CARGO_PKG_VERSION")
            .parse()
            .unwrap_or_else(|_| SemVer::new(0, 0, 0));
        Self {
            version,
            git_sha: option_env!("QUANT_GIT_SHA").map(ToOwned::to_owned),
            build_time: option_env!("QUANT_BUILD_TIME")
                .and_then(|raw| OffsetDateTime::parse(raw, &Rfc3339).ok()),
            platform: format!("{}/{}", std::env::consts::OS, std::env::consts::ARCH),
            edition: option_env!("QUANT_PROFILE").unwrap_or("unknown").to_owned(),
        }
    }
}

impl fmt::Display for ProtocolRevision {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}.{}", self.major, self.minor)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_build_script_stamps_identity_into_the_binary() {
        let build = BuildInfo::current();
        let sha = build
            .git_sha
            .as_deref()
            .expect("build.rs must inject QUANT_GIT_SHA");
        assert!(!sha.is_empty(), "an injected commit must not be blank");
        assert!(
            sha.chars().all(|c| c.is_ascii_hexdigit()),
            "a git sha is hex, got {sha:?}"
        );

        let built_at = build
            .build_time
            .expect("build.rs must inject QUANT_BUILD_TIME");
        assert!(
            built_at.year() >= 2020,
            "a build timestamp in the past means the stamp is not real: {built_at:?}"
        );
        assert!(
            built_at.offset().is_utc(),
            "build timestamps are published as UTC, got {built_at:?}"
        );
    }

    #[test]
    fn identical_revisions_are_compatible() {
        let current = ProtocolRevision::CURRENT;
        assert!(current.check(current).is_ok());
    }

    #[test]
    fn older_minor_is_served() {
        let server = ProtocolRevision { major: 1, minor: 3 };
        let client = ProtocolRevision { major: 1, minor: 1 };
        assert!(server.check(client).is_ok());
    }

    #[test]
    fn newer_minor_is_refused() {
        let server = ProtocolRevision { major: 1, minor: 1 };
        let client = ProtocolRevision { major: 1, minor: 2 };
        assert!(server.check(client).is_err());
    }

    #[test]
    fn different_major_is_refused() {
        let server = ProtocolRevision::CURRENT;
        let client = ProtocolRevision { major: 2, minor: 0 };
        let err = server.check(client).expect_err("must be refused");
        assert_eq!(err.error_code(), 3);
    }

    #[test]
    fn error_codes_match_proto_enum() {
        assert_eq!(
            EngineError::Config("x".into()).error_code(),
            1,
            "INVALID_ARGUMENT"
        );
        assert_eq!(
            EngineError::ComponentUnavailable {
                component: "db".into(),
                detail: "down".into()
            }
            .error_code(),
            5,
            "UNAVAILABLE"
        );
    }

    #[test]
    fn every_variant_has_a_distinct_wire_code() {
        let samples = [
            EngineError::Config("x".into()),
            EngineError::NotFound {
                entity: "session",
                id: "s1".into(),
            },
            EngineError::ProtocolMismatch {
                client_major: 1,
                client_minor: 0,
                server_major: 2,
                server_minor: 0,
            },
            EngineError::Forbidden {
                operation: "withdraw",
                reason: "read-only".into(),
            },
            EngineError::ComponentUnavailable {
                component: "db".into(),
                detail: "down".into(),
            },
            EngineError::Internal("boom".into()),
            EngineError::DeadlineExceeded,
            EngineError::Unauthenticated {
                reason: "missing credential",
            },
        ];
        let codes: Vec<i32> = samples.iter().map(EngineError::error_code).collect();
        assert!(
            codes.iter().all(|c| *c != 0),
            "no variant may map to UNSPECIFIED"
        );
        for (i, a) in codes.iter().enumerate() {
            for b in &codes[i + 1..] {
                assert_ne!(a, b, "wire codes must be distinct: {codes:?}");
            }
        }
    }

    #[test]
    fn build_info_has_a_parsable_version() {
        let info = BuildInfo::current();
        assert_eq!(info.version.to_string(), env!("CARGO_PKG_VERSION"));
        assert!(!info.platform.is_empty());
    }
}
