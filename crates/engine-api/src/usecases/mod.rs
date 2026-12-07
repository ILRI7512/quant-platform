//! Use cases: one module per business capability.
//!
//! A use case is a plain function or method that takes a [`RequestContext`]
//! plus plain values and returns plain values. Nothing in this module may
//! mention a transport type.
//!
//! M0 ships exactly three capabilities, matching what the platform can honestly
//! do at this milestone: describe itself, negotiate a protocol revision, and
//! report its health. Order handling, market data and plugins arrive with the
//! milestones that implement them.

use std::sync::Arc;

use quant_engine::error::{BuildInfo, EngineError, ProtocolRevision};
use quant_engine::health::{Health, HealthSnapshot};
use quant_engine::protocol;

use crate::context::RequestContext;
use crate::redact;

/// Outcome of a successful negotiation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Negotiation {
    /// Revision both sides will speak.
    pub revision: ProtocolRevision,
}

/// Result of an echo round trip.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Echo {
    /// Payload the caller sent.
    pub payload: String,
    /// Request id actually used.
    pub request_id: String,
    /// Server processing time in microseconds.
    pub processing_micros: u64,
    /// Server semantic version, so a client can log what it talked to.
    pub server_version: String,
}

/// Everything the use cases need, injected rather than looked up globally.
///
/// `HealthProbe` is a trait object so tests can simulate degraded and down
/// states without running real dependencies.
pub struct SystemUseCases {
    build: BuildInfo,
    health: Arc<dyn HealthProbe>,
}

/// Supplies the current health snapshot.
///
/// Separate from the transport's `HealthSource` on purpose: that one is a
/// *adapter* concern (it may read from a cache), this one is the business
/// capability. Keeping them apart is what lets the transport be replaced.
pub trait HealthProbe: Send + Sync + 'static {
    /// Returns the current health of every wired component.
    fn snapshot(&self) -> HealthSnapshot;
}

impl SystemUseCases {
    /// Builds the use cases with an injected health probe.
    #[must_use]
    pub fn new(build: BuildInfo, health: Arc<dyn HealthProbe>) -> Self {
        Self { build, health }
    }

    /// Returns the identity of this build.
    #[must_use]
    pub fn describe(&self) -> &BuildInfo {
        &self.build
    }

    /// Negotiates a protocol revision.
    ///
    /// A blank client identity is an error because an anonymous caller cannot
    /// be audited. An unsupported revision is *not* an error at this layer: it
    /// is a legitimate answer the caller must be able to read.
    pub fn negotiate(
        &self,
        context: &RequestContext,
        client_revision: ProtocolRevision,
    ) -> Result<Negotiation, EngineError> {
        context.ensure_not_expired()?;

        // The engine owns the compatibility rule; this layer only forwards the
        // caller's identity and maps the outcome into its own value type so
        // the transport never sees a domain struct it could mistake for its
        // own.
        let agreed =
            protocol::negotiate(ProtocolRevision::CURRENT, client_revision, &context.client)?;
        Ok(Negotiation {
            revision: agreed.revision,
        })
    }

    /// Returns the current health snapshot.
    #[must_use]
    pub fn health(&self) -> HealthSnapshot {
        self.health.snapshot()
    }

    /// Round-trip probe used by the cross-language test suites.
    pub fn echo(&self, context: &RequestContext, payload: String) -> Result<Echo, EngineError> {
        context.ensure_not_expired()?;

        let started = std::time::Instant::now();
        // The payload is echoed, but scrubbed: a client that accidentally puts
        // a credential in a probe must not get it written to the log of the
        // other side.
        let echoed = redact::redact(&payload);

        // M0 has no business work to do here, but the field must stay honest:
        // it reports the time actually spent, not a placeholder.
        let processing_micros = u64::try_from(started.elapsed().as_micros()).unwrap_or(u64::MAX);

        Ok(Echo {
            payload: echoed,
            request_id: context.request_id.clone(),
            processing_micros,
            server_version: self.build.version.to_string(),
        })
    }
}

/// Health probe that reports only what M0 actually wires.
///
/// A dependency that was never contacted is never listed. Reporting it as
/// serving would be a fabricated health report, which SECURITY.md and the
/// project's no-mock-data rule both forbid.
#[derive(Debug, Default, Clone, Copy)]
pub struct CoreOnlyProbe;

impl HealthProbe for CoreOnlyProbe {
    fn snapshot(&self) -> HealthSnapshot {
        let mut snapshot = HealthSnapshot::new();
        snapshot.set(
            "core-engine",
            Health::Serving,
            "control plane accepting requests",
        );
        snapshot
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ctx() -> RequestContext {
        RequestContext::new(Some("r-1".to_owned()), "test/1.0").expect("valid")
    }

    fn cases() -> SystemUseCases {
        SystemUseCases::new(BuildInfo::current(), Arc::new(CoreOnlyProbe))
    }

    #[test]
    fn describe_reports_the_crate_version() {
        let cases = cases();
        assert_eq!(
            cases.describe().version.to_string(),
            env!("CARGO_PKG_VERSION")
        );
    }

    #[test]
    fn negotiate_accepts_current_revision() {
        let negotiation = cases()
            .negotiate(&ctx(), ProtocolRevision::CURRENT)
            .expect("current revision must be accepted");
        assert_eq!(negotiation.revision, ProtocolRevision::CURRENT);
    }

    #[test]
    fn negotiate_refuses_a_future_major() {
        let error = cases()
            .negotiate(
                &ctx(),
                ProtocolRevision {
                    major: 99,
                    minor: 0,
                },
            )
            .expect_err("future major must be refused");
        assert_eq!(error.error_code(), 3);
    }

    #[test]
    fn negotiate_refuses_an_expired_context() {
        let expired = ctx().with_deadline(Some(std::time::Duration::ZERO));
        let error = cases()
            .negotiate(&expired, ProtocolRevision::CURRENT)
            .expect_err("expired context must be refused");
        assert!(matches!(error, EngineError::DeadlineExceeded));
    }

    #[test]
    fn health_lists_only_core_engine() {
        let snapshot = cases().health();
        let names: Vec<String> = snapshot
            .components()
            .into_iter()
            .map(|component| component.component.clone())
            .collect();
        assert_eq!(names, ["core-engine"]);
    }

    #[test]
    fn echo_returns_the_payload_and_request_id() {
        let echoed = cases()
            .echo(&ctx(), "ping".to_owned())
            .expect("echo must succeed");
        assert_eq!(echoed.payload, "ping");
        assert_eq!(echoed.request_id, "r-1");
        assert_eq!(echoed.server_version, env!("CARGO_PKG_VERSION"));
    }

    #[test]
    fn echo_scrubs_credentials_from_the_payload() {
        let echoed = cases()
            .echo(&ctx(), "password=hunter2".to_owned())
            .expect("echo must succeed");
        assert!(!echoed.payload.contains("hunter2"));
        assert!(echoed.payload.contains(redact::REDACTED));
    }

    #[test]
    fn echo_preserves_non_ascii_payloads() {
        let echoed = cases()
            .echo(&ctx(), "行情正常".to_owned())
            .expect("echo must succeed");
        assert_eq!(echoed.payload, "行情正常");
    }
}
