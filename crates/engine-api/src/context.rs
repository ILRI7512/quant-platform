//! Per-request correlation, identity and deadline.
//!
//! A `RequestContext` is the only thing a transport adapter must build before
//! calling a use case. It carries no transport types, so the same value is
//! produced by the gRPC adapter and by the WebSocket adapter.

use std::time::Duration;

use quant_engine::error::EngineError;

/// Correlation and deadline information for one request.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RequestContext {
    /// Correlation id, always present after construction.
    pub request_id: String,
    /// Client identity, e.g. `python-runtime/0.1.0`.
    pub client: String,
    /// Absolute deadline on the monotonic clock; `None` means none was supplied.
    ///
    /// Stored absolute, not as a remaining budget. Budgets arrive from
    /// transports as "you have N seconds" and were previously stored verbatim,
    /// then compared against the whole process uptime — so a request carrying a
    /// 5 s budget was considered expired by any engine that had been running
    /// longer than 5 s. Anchoring at construction removes the ambiguity.
    deadline_at: Option<Duration>,
}

/// Identity used when a caller cannot present one.
///
/// Read-only calls may arrive without a client name at all, and an audit
/// record still has to be written, so the platform records them under this
/// fixed identity instead of dropping the record.
pub const ANONYMOUS_CLIENT: &str = "anonymous/0.1.0";

impl RequestContext {
    /// Builds the context for a caller that presented no identity.
    ///
    /// Unlike [`Self::new`] this cannot fail: the identity is the platform
    /// constant above, so there is no blank-client case to report. Using it
    /// keeps callers from writing an `expect()` around a condition that is
    /// true by construction.
    #[must_use]
    pub fn anonymous(request_id: Option<String>) -> Self {
        let request_id = match request_id {
            Some(id) if !id.trim().is_empty() => id,
            _ => generate_request_id(),
        };

        Self {
            request_id,
            client: ANONYMOUS_CLIENT.to_owned(),
            deadline_at: None,
        }
    }

    /// Builds a context, generating a request id when the caller omitted one.
    ///
    /// A blank client identity is rejected: an anonymous caller would defeat
    /// the audit trail that every mutating operation must write.
    pub fn new(request_id: Option<String>, client: impl Into<String>) -> Result<Self, EngineError> {
        let client = client.into();
        if client.trim().is_empty() {
            return Err(EngineError::Config(
                "client identity must not be empty".into(),
            ));
        }

        let request_id = match request_id {
            Some(id) if !id.trim().is_empty() => id,
            _ => generate_request_id(),
        };

        Ok(Self {
            request_id,
            client,
            deadline_at: None,
        })
    }

    /// Attaches a deadline expressed as a budget from now.
    ///
    /// `Some(Duration::ZERO)` means "already expired", which is how a
    /// transport signals a request that arrived past its own deadline.
    #[must_use]
    pub fn with_deadline(mut self, budget: Option<Duration>) -> Self {
        self.deadline_at = deadline_at(now_monotonic(), budget);
        self
    }

    /// Replaces the client identity.
    ///
    /// Used by the authentication gate to record that a call arrived with a
    /// verified credential rather than anonymously, so an audit reader can
    /// tell the two apart without the token ever being logged.
    #[must_use]
    pub fn with_client(mut self, client: impl Into<String>) -> Self {
        let client = client.into();
        if !client.trim().is_empty() {
            self.client = client;
        }
        self
    }

    /// Returns the remaining budget, or `None` when no deadline is set.
    ///
    /// Never negative: an expired request reports `Some(Duration::ZERO)`.
    pub fn remaining(&self) -> Option<Duration> {
        remaining_at(now_monotonic(), self.deadline_at)
    }

    /// Absolute deadline on the monotonic clock, for transports that must
    /// re-arm a timer instead of polling [`Self::remaining`].
    #[must_use]
    pub fn deadline_at(&self) -> Option<Duration> {
        self.deadline_at
    }

    /// Fails when the deadline has passed.
    pub fn ensure_not_expired(&self) -> Result<(), EngineError> {
        match self.remaining() {
            Some(remaining) if remaining.is_zero() => Err(EngineError::DeadlineExceeded),
            _ => Ok(()),
        }
    }

    /// Short prefix used in log lines so a request can be grepped end to end.
    pub fn log_prefix(&self) -> String {
        format!("request_id={} client={}", self.request_id, self.client)
    }
}

/// Converts a budget into an absolute deadline on the monotonic clock.
///
/// Extracted and pure so the conversion can be tested against a large `now`,
/// which is the case that used to break in production (and that a fresh test
/// process can never reproduce on its own).
fn deadline_at(now: Duration, budget: Option<Duration>) -> Option<Duration> {
    budget.map(|budget| now.saturating_add(budget))
}

/// Remaining budget until `deadline_at`, floored at zero.
fn remaining_at(now: Duration, deadline_at: Option<Duration>) -> Option<Duration> {
    deadline_at.map(|deadline| deadline.saturating_sub(now))
}

/// Monotonic clock reading, used only for deadline arithmetic so that a system
/// clock adjustment cannot resurrect an expired request.
fn now_monotonic() -> Duration {
    static START: std::sync::OnceLock<std::time::Instant> = std::sync::OnceLock::new();
    START.get_or_init(std::time::Instant::now).elapsed()
}

/// Generates a correlation id without pulling a UUID dependency.
///
/// The value only needs to be unique within one process lifetime; it is never
/// used as a security token.
fn generate_request_id() -> String {
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(0);
    let seq = COUNTER.fetch_add(1, Ordering::Relaxed);
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_nanos())
        .unwrap_or(0);
    format!("req-{nanos:09x}-{seq:06x}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blank_client_is_rejected() {
        let error = RequestContext::new(None, "   ").expect_err("blank client must fail");
        assert!(matches!(error, EngineError::Config(_)));
    }

    #[test]
    fn blank_request_id_is_replaced() {
        let ctx = RequestContext::new(Some("  ".to_owned()), "test/1.0").expect("valid client");
        assert!(!ctx.request_id.trim().is_empty());
        assert!(!ctx.request_id.starts_with("  "));
    }

    #[test]
    fn supplied_request_id_is_kept() {
        let ctx = RequestContext::new(Some("abc-123".to_owned()), "test/1.0").expect("valid");
        assert_eq!(ctx.request_id, "abc-123");
    }

    #[test]
    fn generated_ids_are_unique() {
        let a = RequestContext::new(None, "t").expect("valid");
        let b = RequestContext::new(None, "t").expect("valid");
        assert_ne!(a.request_id, b.request_id);
    }

    #[test]
    fn expired_deadline_is_detected() {
        let ctx = RequestContext::new(None, "t")
            .expect("valid")
            .with_deadline(Some(Duration::ZERO));
        assert!(matches!(
            ctx.ensure_not_expired(),
            Err(EngineError::DeadlineExceeded)
        ));
    }

    #[test]
    fn future_deadline_passes() {
        let ctx = RequestContext::new(None, "t")
            .expect("valid")
            .with_deadline(Some(Duration::from_secs(60)));
        assert!(ctx.ensure_not_expired().is_ok());
        assert!(ctx.remaining().is_some());
    }

    #[test]
    fn no_deadline_never_expires() {
        let ctx = RequestContext::new(None, "t").expect("valid");
        assert!(ctx.ensure_not_expired().is_ok());
        assert!(ctx.remaining().is_none());
    }

    #[test]
    fn a_budget_is_anchored_at_construction_not_at_process_start() {
        // The regression this guards: an engine that has been up for an hour
        // must still honour a request that arrives with a five second budget.
        // Storing the budget verbatim and subtracting uptime made such a
        // request look expired the moment it arrived.
        let uptime = Duration::from_secs(3_600);
        let budget = Duration::from_secs(5);

        let deadline = deadline_at(uptime, Some(budget)).expect("budget yields a deadline");
        assert_eq!(deadline, uptime + budget);

        // Immediately after arrival: the full budget is left.
        assert_eq!(remaining_at(uptime, Some(deadline)), Some(budget));
        // Halfway through: half of it is left, not "expired an hour ago".
        assert_eq!(
            remaining_at(uptime + Duration::from_millis(2_500), Some(deadline)),
            Some(Duration::from_millis(2_500))
        );
        // Past the deadline: floored at zero rather than wrapping.
        assert_eq!(
            remaining_at(uptime + Duration::from_secs(60), Some(deadline)),
            Some(Duration::ZERO)
        );
    }

    #[test]
    fn no_budget_means_no_deadline() {
        assert_eq!(deadline_at(Duration::from_secs(9), None), None);
        assert_eq!(remaining_at(Duration::from_secs(9), None), None);
    }

    #[test]
    fn log_prefix_carries_both_fields() {
        let ctx = RequestContext::new(Some("r1".to_owned()), "svc/1").expect("valid");
        let prefix = ctx.log_prefix();
        assert!(prefix.contains("r1"));
        assert!(prefix.contains("svc/1"));
    }
}
