//! Composition root of the application layer.
//!
//! Adapters receive one `EngineApp` and never construct use cases themselves.
//! That keeps wiring in exactly one place: adding a transport means calling
//! `EngineApp`, not repeating the construction graph.

use std::sync::Arc;

use quant_engine::error::BuildInfo;

use crate::events::EventBus;
use crate::usecases::{CoreOnlyProbe, HealthProbe, SystemUseCases};

/// Everything an adapter needs, owned by the composition root.
#[derive(Clone)]
pub struct EngineApp {
    system: Arc<SystemUseCases>,
    events: EventBus,
}

impl EngineApp {
    /// Builds the application with the process build identity.
    #[must_use]
    pub fn new(build: BuildInfo) -> Self {
        Self::with_health_probe(build, Arc::new(CoreOnlyProbe))
    }

    /// Builds the application with an explicit health probe.
    ///
    /// Used by tests that need a degraded or down dependency, and by later
    /// milestones that wire real probes.
    #[must_use]
    pub fn with_health_probe(build: BuildInfo, probe: Arc<dyn HealthProbe>) -> Self {
        Self {
            system: Arc::new(SystemUseCases::new(build, probe)),
            events: EventBus::new(),
        }
    }

    /// System capability.
    #[must_use]
    pub fn system(&self) -> &SystemUseCases {
        &self.system
    }

    /// Shared event bus.
    #[must_use]
    pub fn events(&self) -> &EventBus {
        &self.events
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn new_app_exposes_system_capability() {
        let app = EngineApp::new(BuildInfo::current());
        assert_eq!(
            app.system().describe().version.to_string(),
            env!("CARGO_PKG_VERSION")
        );
    }

    #[test]
    fn clones_share_one_event_bus() {
        let app = EngineApp::new(BuildInfo::current());
        let clone = app.clone();
        let _subscriber = app.events().subscribe();
        assert_eq!(clone.events().subscriber_count(), 1);
    }

    #[test]
    fn health_probe_can_be_injected() {
        struct Degraded;
        impl HealthProbe for Degraded {
            fn snapshot(&self) -> quant_engine::health::HealthSnapshot {
                let mut snapshot = quant_engine::health::HealthSnapshot::new();
                snapshot.set("fake", quant_engine::health::Health::Degraded, "slow");
                snapshot
            }
        }

        let app = EngineApp::with_health_probe(BuildInfo::current(), Arc::new(Degraded));
        assert_eq!(
            app.system().health().overall(),
            quant_engine::health::Health::Degraded
        );
    }
}
