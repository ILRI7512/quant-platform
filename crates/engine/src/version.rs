//! Semantic version type used for build metadata and plugin manifests.
//!
//! Kept hand-rolled rather than pulling in `semver` because the platform
//! only needs parsing, ordering and display — no range matching. Adding a
//! dependency for three dozen lines would violate the dependency policy.

use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::error::EngineError;

/// A `MAJOR.MINOR.PATCH[-pre]` version.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
pub struct SemVer {
    /// Incremented on incompatible changes.
    pub major: u32,
    /// Incremented on backwards compatible feature additions.
    pub minor: u32,
    /// Incremented on backwards compatible defect fixes.
    pub patch: u32,
    /// Optional pre-release label such as `beta.1`.
    pub pre: Option<String>,
}

impl SemVer {
    /// Builds a release version with no pre-release label.
    #[must_use]
    pub const fn new(major: u32, minor: u32, patch: u32) -> Self {
        Self {
            major,
            minor,
            patch,
            pre: None,
        }
    }

    /// Builds a version with a pre-release label.
    #[must_use]
    pub fn with_pre(major: u32, minor: u32, patch: u32, pre: impl Into<String>) -> Self {
        Self {
            major,
            minor,
            patch,
            pre: Some(pre.into()),
        }
    }

    /// True when this version is a pre-release.
    #[must_use]
    pub const fn is_prerelease(&self) -> bool {
        self.pre.is_some()
    }
}

impl fmt::Display for SemVer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}.{}.{}", self.major, self.minor, self.patch)?;
        if let Some(pre) = &self.pre {
            write!(f, "-{pre}")?;
        }
        Ok(())
    }
}

impl FromStr for SemVer {
    type Err = EngineError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        let (core, pre) = match raw.split_once('-') {
            Some((core, pre)) => (core, Some(pre)),
            None => (raw, None),
        };

        let mut parts = core.split('.');
        let major = parse_component(parts.next(), raw)?;
        let minor = parse_component(parts.next(), raw)?;
        let patch = parse_component(parts.next(), raw)?;
        if parts.next().is_some() {
            return Err(EngineError::InvalidVersion {
                value: raw.to_owned(),
                reason: "expected exactly three numeric components",
            });
        }

        if let Some(pre) = pre {
            let valid = !pre.is_empty()
                && pre
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '-');
            if !valid {
                return Err(EngineError::InvalidVersion {
                    value: raw.to_owned(),
                    reason: "pre-release label must be non-empty alphanumeric",
                });
            }
        }

        Ok(Self {
            major,
            minor,
            patch,
            pre: pre.map(ToOwned::to_owned),
        })
    }
}

fn parse_component(part: Option<&str>, raw: &str) -> Result<u32, EngineError> {
    let Some(part) = part else {
        return Err(EngineError::InvalidVersion {
            value: raw.to_owned(),
            reason: "expected three numeric components",
        });
    };
    part.parse::<u32>()
        .map_err(|_| EngineError::InvalidVersion {
            value: raw.to_owned(),
            reason: "components must be base-10 integers",
        })
}

impl TryFrom<String> for SemVer {
    type Error = EngineError;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        value.parse()
    }
}

impl From<SemVer> for String {
    fn from(value: SemVer) -> Self {
        value.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_release_version() {
        let v: SemVer = "1.2.3".parse().expect("valid version");
        assert_eq!((v.major, v.minor, v.patch), (1, 2, 3));
        assert!(!v.is_prerelease());
    }

    #[test]
    fn parses_prerelease_version() {
        let v: SemVer = "0.1.0-beta.2".parse().expect("valid version");
        assert_eq!(v.pre.as_deref(), Some("beta.2"));
        assert!(v.is_prerelease());
    }

    #[test]
    fn round_trips_through_display() {
        for raw in ["1.2.3", "0.0.1", "10.20.30-rc.1"] {
            let parsed: SemVer = raw.parse().expect("valid version");
            assert_eq!(parsed.to_string(), raw);
        }
    }

    #[test]
    fn rejects_malformed_versions() {
        for raw in ["", "1", "1.2", "1.2.3.4", "a.b.c", "1.2.-3", "1.2.3-"] {
            assert!(
                raw.parse::<SemVer>().is_err(),
                "expected {raw:?} to be rejected"
            );
        }
    }

    #[test]
    fn orders_by_major_then_minor_then_patch() {
        let mut versions: Vec<SemVer> = ["1.10.0", "0.9.9", "1.2.0"]
            .iter()
            .map(|raw| raw.parse().expect("valid version"))
            .collect();
        versions.sort();
        let rendered: Vec<String> = versions.iter().map(ToString::to_string).collect();
        assert_eq!(rendered, ["0.9.9", "1.2.0", "1.10.0"]);
    }

    #[test]
    fn deserializes_from_string() {
        let v: SemVer = serde_json::from_str("\"3.4.5\"").expect("valid version");
        assert_eq!(v, SemVer::new(3, 4, 5));
        let back = serde_json::to_string(&v).expect("serializes");
        assert_eq!(back, "\"3.4.5\"");
    }
}
