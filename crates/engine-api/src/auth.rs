//! Authentication policy shared by every transport.
//!
//! The policy lives here, not in the adapters, because there must be exactly
//! one answer to "may this caller proceed". A gRPC interceptor and a WebSocket
//! handshake that each implemented their own check would drift, and the drift
//! would show up as a hole on whichever transport got the weaker copy.
//!
//! This module knows nothing about `tonic` or `axum`: it takes a method name
//! and a presented credential and returns allow/deny. Translating that into a
//! `Status` or an HTTP rejection is the adapter's job.

use crate::context::RequestContext;
use quant_engine::error::EngineError;

/// Header carrying the shared token on both transports.
///
/// One name for gRPC metadata and the WebSocket handshake: a client library
/// can then set the same key regardless of which channel it uses.
pub const AUTH_HEADER: &str = "x-quant-token";

/// Scheme prefix accepted in an `authorization`-style header.
const BEARER_PREFIX: &str = "Bearer ";

/// Decides whether a call may proceed.
///
/// Cloning is cheap: the token is behind an `Arc<str>` and the exempt list is
/// shared, so the interceptor can hold one policy for the listener's lifetime
/// without copying the secret per request.
#[derive(Clone)]
pub struct AuthPolicy {
    /// The shared token, or `None` when authentication is disabled.
    token: Option<SharedSecret>,
    /// Methods reachable without a token.
    exempt: Vec<String>,
}

/// A secret that never appears in `Debug` output.
///
/// A token reaching a log line via a derived `Debug` is the classic way a
/// credential escapes, and it happens without anyone writing the token into a
/// log call. Implementing `Debug` by hand removes that possibility
/// structurally instead of relying on review.
#[derive(Clone)]
struct SharedSecret(std::sync::Arc<str>);

impl std::fmt::Debug for SharedSecret {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("SharedSecret(***)")
    }
}

impl SharedSecret {
    /// Compares against a presented value without leaking where it diverges.
    ///
    /// A byte-by-byte `==` returns as soon as it finds a difference, which
    /// makes the comparison time proportional to the length of the shared
    /// prefix. Over a local socket that timing channel is measurable, so the
    /// comparison is constant-time and length-independent.
    fn matches(&self, presented: &str) -> bool {
        let expected = self.0.as_bytes();
        let actual = presented.as_bytes();
        // Length is compared first: it is public information (the caller chose
        // how much to send), so branching on it leaks nothing. When the
        // lengths differ the byte loop still runs over the shorter of the two
        // so that work is not cut short in a way an observer could time.
        let length_matches = expected.len() == actual.len();
        let span = expected.len().max(actual.len());
        let mut difference: u8 = 0;
        for index in 0..span {
            let left = expected.get(index).copied().unwrap_or(0);
            let right = actual.get(index).copied().unwrap_or(0);
            difference |= left ^ right;
        }
        // Fold both conditions in one expression so the compiler cannot turn
        // this into an early-return that depends on the content.
        length_matches & (difference == 0)
    }
}

impl AuthPolicy {
    /// A policy that admits everyone.
    ///
    /// Used when authentication is disabled. It is still a policy object
    /// rather than an `Option` so that callers never branch on "is there a
    /// gate": the gate always exists, it just admits.
    #[must_use]
    pub fn open() -> Self {
        Self {
            token: None,
            exempt: Vec::new(),
        }
    }

    /// A policy requiring `token` on every method not in `exempt`.
    #[must_use]
    pub fn shared(token: impl Into<String>, exempt: Vec<String>) -> Self {
        Self {
            token: Some(SharedSecret(std::sync::Arc::from(token.into()))),
            exempt,
        }
    }

    /// True when a credential is actually required.
    #[must_use]
    pub fn is_enforcing(&self) -> bool {
        self.token.is_some()
    }

    /// Whether `method` is reachable without a credential.
    #[must_use]
    pub fn is_exempt(&self, method: &str) -> bool {
        self.exempt.iter().any(|allowed| allowed == method)
    }

    /// Admits or refuses one call.
    ///
    /// Returns the identity to record on the request context. An admitted
    /// authenticated caller is named so that its audit records are
    /// distinguishable from an exempt probe's.
    pub fn authorize(
        &self,
        method: &str,
        presented: Option<&str>,
    ) -> Result<Authenticated, EngineError> {
        let Some(expected) = &self.token else {
            return Ok(Authenticated::Open);
        };
        if self.is_exempt(method) {
            return Ok(Authenticated::Exempt);
        }
        let Some(presented) = presented else {
            return Err(EngineError::Unauthenticated {
                reason: "no credential presented",
            });
        };
        if expected.matches(normalize(presented)) {
            Ok(Authenticated::Verified)
        } else {
            Err(EngineError::Unauthenticated {
                reason: "credential rejected",
            })
        }
    }

    /// Applies the policy to a context, refusing an unauthenticated call.
    ///
    /// Convenience for the adapters, which hold a context already.
    pub fn authorize_context(
        &self,
        method: &str,
        presented: Option<&str>,
        context: RequestContext,
    ) -> Result<RequestContext, EngineError> {
        match self.authorize(method, presented)? {
            Authenticated::Verified => Ok(context.with_client("verified/1.0.0")),
            Authenticated::Open | Authenticated::Exempt => Ok(context),
        }
    }
}

impl std::fmt::Debug for AuthPolicy {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AuthPolicy")
            .field("enforcing", &self.is_enforcing())
            .field("exempt_methods", &self.exempt.len())
            .finish()
    }
}

/// How a call was admitted.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Authenticated {
    /// No credential was required.
    Open,
    /// The method is exempt from authentication.
    Exempt,
    /// A valid credential was presented.
    Verified,
}

/// Strips an optional `Bearer ` prefix.
///
/// Browser clients cannot set arbitrary headers on a WebSocket handshake in
/// every environment, so some will pass `Authorization: Bearer <token>`
/// instead. Accepting both spellings of the same secret avoids a second
/// authentication path just for browsers.
fn normalize(presented: &str) -> &str {
    presented
        .strip_prefix(BEARER_PREFIX)
        .unwrap_or(presented)
        .trim()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> AuthPolicy {
        AuthPolicy::shared(
            "s3cret-token-with-length",
            vec!["/quant.v1.system.SystemService/Ping".into()],
        )
    }

    #[test]
    fn open_policy_admits_everything() {
        let policy = AuthPolicy::open();
        assert!(!policy.is_enforcing());
        assert!(policy.authorize("/any/Method", None).is_ok());
    }

    #[test]
    fn enforcing_policy_refuses_a_missing_credential() {
        let error = policy()
            .authorize("/quant.v1.system.SystemService/GetHealth", None)
            .expect_err("must refuse");
        assert!(matches!(error, EngineError::Unauthenticated { .. }));
        assert_eq!(error.error_code(), 9);
    }

    #[test]
    fn a_wrong_credential_is_refused() {
        let error = policy()
            .authorize("/quant.v1.system.SystemService/GetHealth", Some("nope"))
            .expect_err("must refuse");
        assert!(matches!(error, EngineError::Unauthenticated { .. }));
    }

    #[test]
    fn the_right_credential_is_admitted() {
        let outcome = policy()
            .authorize(
                "/quant.v1.system.SystemService/GetHealth",
                Some("s3cret-token-with-length"),
            )
            .expect("must admit");
        assert_eq!(outcome, Authenticated::Verified);
    }

    #[test]
    fn a_bearer_prefix_is_accepted() {
        let outcome = policy()
            .authorize(
                "/quant.v1.system.SystemService/GetHealth",
                Some("Bearer s3cret-token-with-length"),
            )
            .expect("must admit");
        assert_eq!(outcome, Authenticated::Verified);
    }

    #[test]
    fn an_exempt_method_needs_no_credential() {
        let outcome = policy()
            .authorize("/quant.v1.system.SystemService/Ping", None)
            .expect("must admit");
        assert_eq!(outcome, Authenticated::Exempt);
    }

    #[test]
    fn an_exempt_method_still_rejects_a_wrong_credential_only_when_not_listed() {
        // The exemption is per method, not per credential: a listed method is
        // admitted even with a bad token, because the probe cannot be expected
        // to hold one.
        assert!(
            policy()
                .authorize("/quant.v1.system.SystemService/Ping", Some("bad"))
                .is_ok()
        );
        assert!(
            policy()
                .authorize("/quant.v1.system.SystemService/Echo", Some("bad"))
                .is_err()
        );
    }

    #[test]
    fn debug_never_prints_the_token() {
        let rendered = format!("{:?}", policy());
        assert!(!rendered.contains("s3cret"), "token leaked: {rendered}");
    }

    #[test]
    fn a_shorter_credential_is_refused_without_panicking() {
        // Length mismatch must be a clean `false`, not an index panic: the
        // caller controls the length of what it sends.
        assert!(policy().authorize("/m", Some("s3cret")).is_err());
        assert!(policy().authorize("/m", Some("")).is_err());
    }
}
