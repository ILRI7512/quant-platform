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

/// Converts an instant into a protobuf timestamp.
///
/// Centralised because three call sites built timestamps by hand and one of
/// them silently substituted the wrong instant. Nanoseconds come from
/// `nanosecond()`, which is the offset *within* the second and therefore stays
/// in `0..1e9` even for instants before the epoch.
#[must_use]
pub fn timestamp_to_proto(at: OffsetDateTime) -> prost_types::Timestamp {
    prost_types::Timestamp {
        seconds: at.unix_timestamp(),
        nanos: i32::try_from(at.nanosecond()).unwrap_or(0),
    }
}

/// Current UTC instant as a protobuf timestamp.
#[must_use]
pub fn now_timestamp() -> prost_types::Timestamp {
    timestamp_to_proto(OffsetDateTime::now_utc())
}

/// Converts a bare semantic version into its wire form.
///
/// `git_sha` and `build_time` are left empty on purpose: a `SemVer` carries no
/// build stamp, so a caller holding only a version has nothing to put there.
/// Use [`build_to_proto`] when the build identity is available — inventing a
/// substitute (a process start time, for instance) publishes a lie that reads
/// like an ordinary value.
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

/// Converts a build identity into its wire form.
///
/// The only place that fills `git_sha` and `build_time`. Anything else that
/// wants a fully stamped version calls this, so the stamp cannot be forgotten
/// or filled from an unrelated instant.
#[must_use]
pub fn build_to_proto(build: &BuildInfo) -> pb_common::Version {
    pb_common::Version {
        git_sha: build.git_sha.clone().unwrap_or_default(),
        build_time: build.build_time.map(timestamp_to_proto),
        ..version_to_proto(&build.version)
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
///
/// `started_at` describes *this process*; the build stamp belongs to the
/// binary that was compiled. They are separate fields on the wire for that
/// reason, and they are never sourced from each other.
#[must_use]
pub fn server_info(build: &BuildInfo, started_at: OffsetDateTime) -> pb_system::ServerInfo {
    pb_system::ServerInfo {
        version: Some(build_to_proto(build)),
        protocol: Some(protocol_to_proto(ProtocolRevision::CURRENT)),
        started_at: Some(timestamp_to_proto(started_at)),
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
    use time::macros::datetime;

    /// A build identity whose stamp is distinguishable from any process start
    /// time, so a test can tell the two apart.
    fn stamped_build() -> BuildInfo {
        BuildInfo {
            version: SemVer::with_pre(2, 3, 4, "rc.1"),
            git_sha: Some("abc1234".to_owned()),
            build_time: Some(datetime!(2026-01-02 03:04:05 UTC)),
            platform: "windows/x86_64".to_owned(),
            edition: "debug".to_owned(),
        }
    }

    #[test]
    fn version_round_trips_numeric_fields() {
        let version = SemVer::with_pre(2, 3, 4, "rc.1");
        let proto = version_to_proto(&version);
        assert_eq!((proto.major, proto.minor, proto.patch), (2, 3, 4));
        assert_eq!(proto.pre, "rc.1");
    }

    #[test]
    fn a_bare_version_carries_no_build_stamp() {
        let proto = version_to_proto(&SemVer::new(1, 2, 3));
        assert!(proto.git_sha.is_empty());
        assert!(proto.build_time.is_none());
    }

    #[test]
    fn build_identity_reaches_the_wire() {
        let proto = build_to_proto(&stamped_build());
        assert_eq!((proto.major, proto.minor, proto.patch), (2, 3, 4));
        assert_eq!(proto.git_sha, "abc1234");
        assert_eq!(
            proto.build_time,
            Some(timestamp_to_proto(datetime!(2026-01-02 03:04:05 UTC)))
        );
    }

    #[test]
    fn an_unstamped_build_stays_empty_rather_than_inventing_a_time() {
        let build = BuildInfo {
            version: SemVer::new(0, 1, 0),
            git_sha: None,
            build_time: None,
            platform: "windows/x86_64".to_owned(),
            edition: "debug".to_owned(),
        };
        let proto = build_to_proto(&build);
        assert!(proto.git_sha.is_empty());
        assert!(
            proto.build_time.is_none(),
            "a build with no timestamp must not report one"
        );
    }

    #[test]
    fn server_info_keeps_build_time_apart_from_start_time() {
        let build = stamped_build();
        let started_at = datetime!(2026-06-07 08:09:10 UTC);
        let info = server_info(&build, started_at);
        let version = info.version.expect("version is always present");

        assert_eq!(
            version.build_time,
            Some(timestamp_to_proto(datetime!(2026-01-02 03:04:05 UTC))),
            "build_time must describe the binary, not this process"
        );
        assert_eq!(
            info.started_at,
            Some(timestamp_to_proto(started_at)),
            "started_at must describe this process"
        );
        assert_ne!(version.build_time, info.started_at);
        assert_eq!(version.git_sha, "abc1234");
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
