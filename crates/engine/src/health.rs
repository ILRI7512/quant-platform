//! Health aggregation across platform dependencies.
//!
//! The core engine never talks to a broker directly; it aggregates the
//! reports of the processes that do. This module owns the aggregation rule
//! so that every caller renders the same overall verdict.

use std::collections::BTreeMap;
use std::fmt;

/// Health of a single dependency.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Health {
    /// Dependency is fully operational.
    Serving,
    /// Dependency works but is impaired; the platform stays up.
    Degraded,
    /// Dependency is unreachable; dependent features are disabled.
    Down,
}

impl Health {
    /// Wire enum number matching `quant.v1.common.HealthStatus`.
    #[must_use]
    pub const fn wire_code(self) -> i32 {
        match self {
            Self::Serving => 1,
            Self::Degraded => 2,
            Self::Down => 3,
        }
    }
}

impl fmt::Display for Health {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let label = match self {
            Self::Serving => "serving",
            Self::Degraded => "degraded",
            Self::Down => "down",
        };
        f.write_str(label)
    }
}

/// One dependency report.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentReport {
    /// Stable component name, unique within a snapshot.
    pub component: String,
    /// Current health.
    pub health: Health,
    /// Human readable detail; empty when serving normally.
    pub detail: String,
}

/// A point-in-time health snapshot.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct HealthSnapshot {
    components: BTreeMap<String, ComponentReport>,
}

impl HealthSnapshot {
    /// An empty snapshot: every dependency missing.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Records a report, replacing any previous report for the same component.
    pub fn record(&mut self, report: ComponentReport) {
        self.components.insert(report.component.clone(), report);
    }

    /// Convenience constructor for recording a component in one call.
    pub fn set(
        &mut self,
        component: impl Into<String>,
        health: Health,
        detail: impl Into<String>,
    ) {
        self.record(ComponentReport {
            component: component.into(),
            health,
            detail: detail.into(),
        });
    }

    /// Reports are returned ordered by component name for stable output.
    #[must_use]
    pub fn components(&self) -> Vec<&ComponentReport> {
        self.components.values().collect()
    }

    /// True when no dependency has reported yet.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.components.is_empty()
    }

    /// Aggregates the snapshot into one verdict.
    ///
    /// The rule is worst-case biased: any `Down` dependency makes the whole
    /// platform `Down`, because a partially dead platform must not be
    /// presented as usable. An empty snapshot is `Down` rather than
    /// `Serving`, so a misconfigured process cannot claim health it never
    /// verified.
    #[must_use]
    pub fn overall(&self) -> Health {
        if self.components.is_empty() {
            return Health::Down;
        }
        if self
            .components
            .values()
            .any(|report| report.health == Health::Down)
        {
            return Health::Down;
        }
        if self
            .components
            .values()
            .any(|report| report.health == Health::Degraded)
        {
            return Health::Degraded;
        }
        Health::Serving
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_snapshot_is_down() {
        let snapshot = HealthSnapshot::new();
        assert!(snapshot.is_empty());
        assert_eq!(snapshot.overall(), Health::Down);
    }

    #[test]
    fn all_serving_is_serving() {
        let mut snapshot = HealthSnapshot::new();
        snapshot.set("metadata-db", Health::Serving, "");
        snapshot.set("python-runtime", Health::Serving, "");
        assert_eq!(snapshot.overall(), Health::Serving);
    }

    #[test]
    fn degraded_beats_serving() {
        let mut snapshot = HealthSnapshot::new();
        snapshot.set("metadata-db", Health::Serving, "");
        snapshot.set("python-runtime", Health::Degraded, "slow");
        assert_eq!(snapshot.overall(), Health::Degraded);
    }

    #[test]
    fn down_beats_degraded() {
        let mut snapshot = HealthSnapshot::new();
        snapshot.set("metadata-db", Health::Degraded, "slow");
        snapshot.set("python-runtime", Health::Down, "unreachable");
        assert_eq!(snapshot.overall(), Health::Down);
    }

    #[test]
    fn components_are_ordered_by_name() {
        let mut snapshot = HealthSnapshot::new();
        snapshot.set("zeta", Health::Serving, "");
        snapshot.set("alpha", Health::Serving, "");
        let names: Vec<&str> = snapshot
            .components()
            .iter()
            .map(|report| report.component.as_str())
            .collect();
        assert_eq!(names, ["alpha", "zeta"]);
    }

    #[test]
    fn recording_twice_replaces_the_previous_report() {
        let mut snapshot = HealthSnapshot::new();
        snapshot.set("metadata-db", Health::Down, "locked");
        snapshot.set("metadata-db", Health::Serving, "");
        assert_eq!(snapshot.components().len(), 1);
        assert_eq!(snapshot.overall(), Health::Serving);
    }

    #[test]
    fn wire_codes_match_proto_enum() {
        assert_eq!(Health::Serving.wire_code(), 1);
        assert_eq!(Health::Degraded.wire_code(), 2);
        assert_eq!(Health::Down.wire_code(), 3);
    }
}
