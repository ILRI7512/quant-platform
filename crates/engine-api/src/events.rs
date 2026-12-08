//! Event bus: the single fan-out point for every push channel.
//!
//! The bus is transport-neutral. The gRPC adapter never touches it; the
//! WebSocket adapter subscribes to it. A future plugin-supervision channel
//! would subscribe here too, without changing a single line of business code.
//!
//! Backpressure policy: a slow subscriber loses events and is told so through
//! a [`BusError::Lagged`] item rather than blocking the producer. Dropping is
//! the correct trade-off for a local-first tool — a stalled UI must never
//! stall the engine.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use tokio::sync::broadcast;

use quant_engine::health::HealthSnapshot;

use crate::context::RequestContext;

/// Capacity of the broadcast ring per subscriber.
///
/// Sized so that a client that misses a few seconds of log traffic can still
/// be caught up instead of being force-resynchronised.
pub const BUS_CAPACITY: usize = 1024;

/// A platform event delivered to push clients.
///
/// `#[non_exhaustive]` on purpose. The event vocabulary is the one part of the
/// bus that is expected to grow — market data, order status, strategy signals
/// and backtest progress all become event kinds as their milestones land, and a
/// participant in another process may be built against a newer vocabulary than
/// the one it is talking to. Without this attribute a new variant is a breaking
/// change for every downstream `match`, so an out-of-process bus implementation
/// could never add one; with it, downstream code must name its fallback
/// explicitly. Matches inside this crate stay exhaustive, so the definition
/// itself still has to account for every variant.
#[derive(Debug, Clone, PartialEq)]
#[non_exhaustive]
pub enum EngineEvent {
    /// One runtime log record.
    Log(LogEvent),
    /// A health observation.
    Health(HealthEvent),
    /// Platform lifecycle transition (start, shutdown).
    Lifecycle(LifecycleEvent),
}

/// Structured log event.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LogEvent {
    /// Emitting subsystem.
    pub target: String,
    /// `trace` | `debug` | `info` | `warn` | `error`.
    pub level: String,
    /// Human readable text. Redacted before it reaches here.
    pub message: String,
    /// Correlation id of the request that produced it, when applicable.
    pub request_id: String,
}

/// Health observation.
#[derive(Debug, Clone, PartialEq)]
pub struct HealthEvent {
    /// Snapshot the event reports.
    pub snapshot: HealthSnapshot,
}

/// Lifecycle transition.
///
/// `phase` is an open string rather than an enum so a new lifecycle stage does
/// not force a protocol revision. The vocabulary the server actually emits is
/// `starting` | `running` | `stopping` | `stopped` (`crates/engine-server/src/main.rs`);
/// a consumer must render an unknown phase rather than drop the event.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LifecycleEvent {
    /// `starting` | `running` | `stopping` | `stopped`, or a future stage.
    pub phase: String,
    /// Human readable detail.
    pub detail: String,
}

/// Failure a subscriber can observe.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BusError {
    /// The subscriber fell behind and missed `skipped` events.
    Lagged {
        /// Number of events that were dropped for this subscriber.
        skipped: u64,
    },
    /// The bus was closed because the engine is shutting down.
    Closed,
}

/// Fan-out bus.
#[derive(Debug, Clone)]
pub struct EventBus {
    sender: broadcast::Sender<EngineEvent>,
    published: Arc<AtomicU64>,
}

impl EventBus {
    /// Creates a bus with the default capacity.
    #[must_use]
    pub fn new() -> Self {
        Self::with_capacity(BUS_CAPACITY)
    }

    /// Creates a bus with an explicit capacity. Used by tests.
    #[must_use]
    pub fn with_capacity(capacity: usize) -> Self {
        let (sender, _rx) = broadcast::channel(capacity);
        Self {
            sender,
            published: Arc::new(AtomicU64::new(0)),
        }
    }

    /// Publishes an event. Returns `false` when no subscriber was listening.
    #[must_use]
    pub fn publish(&self, event: EngineEvent) -> bool {
        self.published.fetch_add(1, Ordering::Relaxed);
        self.sender.send(event).is_ok()
    }

    /// Publishes a log line, redacting credential-shaped fields first.
    pub fn log(&self, context: &RequestContext, level: &str, target: &str, message: &str) {
        let _ = self.publish(EngineEvent::Log(LogEvent {
            target: target.to_owned(),
            level: level.to_owned(),
            message: crate::redact::redact(message),
            request_id: context.request_id.clone(),
        }));
    }

    /// Publishes a health observation.
    pub fn health(&self, snapshot: HealthSnapshot) {
        let _ = self.publish(EngineEvent::Health(HealthEvent { snapshot }));
    }

    /// Publishes a lifecycle transition.
    pub fn lifecycle(&self, phase: &str, detail: &str) {
        let _ = self.publish(EngineEvent::Lifecycle(LifecycleEvent {
            phase: phase.to_owned(),
            detail: detail.to_owned(),
        }));
    }

    /// Subscribes a new consumer.
    #[must_use]
    pub fn subscribe(&self) -> EventStream {
        EventStream {
            receiver: self.sender.subscribe(),
        }
    }

    /// Total number of events ever published to this bus.
    #[must_use]
    pub fn published(&self) -> u64 {
        self.published.load(Ordering::Relaxed)
    }

    /// Number of live subscribers.
    #[must_use]
    pub fn subscriber_count(&self) -> usize {
        self.sender.receiver_count()
    }
}

impl Default for EventBus {
    fn default() -> Self {
        Self::new()
    }
}

/// One subscriber's view of the bus.
pub struct EventStream {
    receiver: broadcast::Receiver<EngineEvent>,
}

impl EventStream {
    /// Waits for the next event.
    ///
    /// A lagging subscriber receives [`BusError::Lagged`] and may keep calling
    /// `recv`; the stream is only permanently finished on [`BusError::Closed`].
    pub async fn recv(&mut self) -> Result<EngineEvent, BusError> {
        loop {
            match self.receiver.recv().await {
                Ok(event) => return Ok(event),
                Err(broadcast::error::RecvError::Lagged(skipped)) => {
                    return Err(BusError::Lagged { skipped });
                }
                Err(broadcast::error::RecvError::Closed) => return Err(BusError::Closed),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ctx() -> RequestContext {
        RequestContext::new(Some("r1".to_owned()), "test/1.0").expect("valid context")
    }

    #[tokio::test]
    async fn subscribers_receive_published_events() {
        let bus = EventBus::new();
        let mut stream = bus.subscribe();
        bus.lifecycle("ready", "started");

        let event = stream.recv().await.expect("event must arrive");
        match event {
            EngineEvent::Lifecycle(lifecycle) => assert_eq!(lifecycle.phase, "ready"),
            other => panic!("unexpected event: {other:?}"),
        }
    }

    #[tokio::test]
    async fn every_subscriber_gets_the_same_event() {
        let bus = EventBus::new();
        let mut a = bus.subscribe();
        let mut b = bus.subscribe();
        bus.lifecycle("ready", "fan-out");

        assert_eq!(a.recv().await, b.recv().await);
    }

    #[test]
    fn publish_without_subscribers_is_not_an_error() {
        let bus = EventBus::new();
        assert!(!bus.publish(EngineEvent::Lifecycle(LifecycleEvent {
            phase: "ready".into(),
            detail: String::new(),
        })));
        assert_eq!(bus.published(), 1);
    }

    #[tokio::test]
    async fn slow_subscriber_reports_lag_instead_of_blocking() {
        let bus = EventBus::with_capacity(2);
        let mut stream = bus.subscribe();
        for i in 0..10 {
            bus.lifecycle("ready", &format!("event-{i}"));
        }

        let error = stream
            .recv()
            .await
            .expect_err("subscriber must observe the lag");
        match error {
            BusError::Lagged { skipped } => assert!(skipped > 0, "skipped must be counted"),
            BusError::Closed => panic!("bus is still open"),
        }
    }

    #[tokio::test]
    async fn subscriber_count_tracks_subscribers() {
        let bus = EventBus::new();
        assert_eq!(bus.subscriber_count(), 0);
        let _a = bus.subscribe();
        let _b = bus.subscribe();
        assert_eq!(bus.subscriber_count(), 2);
    }

    #[tokio::test]
    async fn log_events_carry_correlation_id() {
        let bus = EventBus::new();
        let mut stream = bus.subscribe();
        bus.log(&ctx(), "info", "engine", "hello");

        match stream.recv().await.expect("event") {
            EngineEvent::Log(log) => {
                assert_eq!(log.request_id, "r1");
                assert_eq!(log.message, "hello");
            }
            other => panic!("unexpected event: {other:?}"),
        }
    }
}
