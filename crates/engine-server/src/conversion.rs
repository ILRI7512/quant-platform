//! Translation between domain types and generated protobuf types.
//!
//! All wire-shape knowledge lives here so that neither the domain nor the
//! service implementation has to know proto field numbers.

use quant_engine::error::{BuildInfo, ProtocolRevision};
use quant_engine::health::{Health, HealthSnapshot};
use quant_engine::version::SemVer;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::system as pb_system;
use time::OffsetDateTime;

/// Current UTC instant as a protobuf timestamp.
pub fn now_timestamp() -> prost_types::Timestamp {
    let now = OffsetDateTime::now_utc();
    prost_types::Timestamp {
        seconds: now.unix_timestamp(),
        nanos: i32::try_from(now.nanosecond()).unwrap_or(0),
    }
}

/// Converts a domain version into its wire form.
#[must_use]
pub fn version_to_proto(version: &SemVer) -> pb_common::Version {
    pb_common::Version {
        major: version.major,
        minor: version.minor,
        patch: version.patch,
        pre: version.pre.clone().unwrap_or_default(),
        git_sha: String::new(),
        build_time: None,
    }
}

/// Converts a protocol revision into its wire form.
#[must_use]
pub fn protocol_to_proto(revision: ProtocolRevision) -> pb_common::ProtocolVersion {
    pb_common::ProtocolVersion {
        major: revision.major,
        minor: revision.minor,
    }
}

/// Converts a wire protocol revision into the domain form.
#[must_use]
pub fn protocol_from_proto(revision: Option<&pb_common::ProtocolVersion>) -> ProtocolRevision {
    match revision {
        Some(raw) => ProtocolRevision {
            major: raw.major,
            minor: raw.minor,
        },
        None => ProtocolRevision { major: 0, minor: 0 },
    }
}

/// Converts a health verdict into its wire enum number.
#[must_use]
pub fn health_status_to_proto(health: Health) -> i32 {
    health.wire_code()
}

/// Builds `ServerInfo` from build metadata.
#[must_use]
pub fn server_info(build: &BuildInfo, started_at: OffsetDateTime) -> pb_system::ServerInfo {
    let mut version = version_to_proto(&build.version);
    version.git_sha = build.git_sha.clone().unwrap_or_default();
    version.build_time = Some(prost_types::Timestamp {
        seconds: started_at.unix_timestamp(),
        nanos: 0,
    });
    pb_system::ServerInfo {
        version: Some(version),
        protocol: Some(protocol_to_proto(ProtocolRevision::CURRENT)),
        started_at: Some(prost_types::Timestamp {
            seconds: started_at.unix_timestamp(),
            nanos: i32::try_from(started_at.nanosecond()).unwrap_or(0),
        }),
        platform: build.platform.to_owned(),
        edition: build.edition.to_owned(),
    }
}

/// Converts a health snapshot into the wire component list.
///
/// Split out from [`health_to_proto`] because a streamed health event carries
/// the components without the surrounding response envelope.
#[must_use]
pub fn components_to_proto(snapshot: &HealthSnapshot) -> Vec<pb_common::ComponentHealth> {
    snapshot
        .components()
        .into_iter()
        .map(|report| pb_common::ComponentHealth {
            component: report.component.clone(),
            status: health_status_to_proto(report.health),
            detail: report.detail.clone(),
            changed_at: Some(now_timestamp()),
        })
        .collect()
}

/// Converts a health snapshot into wire components plus overall verdict.
#[must_use]
pub fn health_to_proto(snapshot: &HealthSnapshot) -> pb_system::GetHealthResponse {
    pb_system::GetHealthResponse {
        status: health_status_to_proto(snapshot.overall()),
        components: components_to_proto(snapshot),
        checked_at: Some(now_timestamp()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use quant_engine::health::Health;

    #[test]
    fn version_round_trips_numeric_fields() {
        let version = SemVer::with_pre(2, 3, 4, "rc.1");
        let proto = version_to_proto(&version);
        assert_eq!((proto.major, proto.minor, proto.patch), (2, 3, 4));
        assert_eq!(proto.pre, "rc.1");
    }

    #[test]
    fn missing_protocol_becomes_zero_revision() {
        let revision = protocol_from_proto(None);
        assert_eq!((revision.major, revision.minor), (0, 0));
    }

    #[test]
    fn health_codes_are_stable() {
        assert_eq!(health_status_to_proto(Health::Serving), 1);
        assert_eq!(health_status_to_proto(Health::Degraded), 2);
        assert_eq!(health_status_to_proto(Health::Down), 3);
    }

    #[test]
    fn snapshot_maps_every_component_in_order() {
        let mut snapshot = HealthSnapshot::new();
        snapshot.set("metadata-db", Health::Serving, "");
        snapshot.set("python-runtime", Health::Degraded, "starting");

        let response = health_to_proto(&snapshot);
        assert_eq!(response.status, 2, "overall must be DEGRADED");
        let names: Vec<&str> = response
            .components
            .iter()
            .map(|c| c.component.as_str())
            .collect();
        assert_eq!(names, ["metadata-db", "python-runtime"]);
        assert!(response.checked_at.is_some());
    }
}
