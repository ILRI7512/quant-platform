//! Stamps build identity into the domain crate.
//!
//! `BuildInfo::current()` reads `QUANT_GIT_SHA` and `QUANT_BUILD_TIME` with
//! `option_env!`, which means the values are baked in at compile time — the
//! binary reports the tree it was built from, not the tree it happens to run
//! on. Without this script both variables are absent and every binary claims
//! to be an anonymous build, which is exactly the state this script exists to
//! end.
//!
//! A build script may abort the build by panicking, but it must not fail for
//! an *unknown* value: a source tarball has no `.git`, and a CI runner may not
//! set a commit. Those cases emit nothing and let the build succeed.

#![allow(clippy::expect_used)]

use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

fn main() {
    let sha = resolve_git_sha();
    let built_at = resolve_build_time();

    match sha {
        Some(sha) => {
            println!("cargo:rustc-env=QUANT_GIT_SHA={sha}");
            // The commit can change without any tracked file changing (a
            // rebuild after `git commit --amend`, for instance), so the stamp
            // is refreshed whenever HEAD moves.
            println!("cargo:rerun-if-changed=../../.git/HEAD");
            println!("cargo:rerun-if-changed=../../.git/refs/heads");
        }
        None => println!("cargo:warning=git commit unknown; the binary will report no git_sha"),
    }

    match built_at {
        Some(stamp) => println!("cargo:rustc-env=QUANT_BUILD_TIME={stamp}"),
        None => println!("cargo:warning=build time unavailable; the binary will report none"),
    }

    // The profile is already known to cargo, so it is never guessed.
    let profile = std::env::var("PROFILE").unwrap_or_else(|_| "unknown".to_owned());
    println!("cargo:rustc-env=QUANT_PROFILE={profile}");
}

/// The commit of the tree being compiled, or `None` outside a git checkout.
///
/// `SOURCE_DATE_EPOCH`-style reproducibility is not attempted: the short SHA
/// is metadata, not an input to anything the platform computes.
fn resolve_git_sha() -> Option<String> {
    if let Ok(sha) = std::env::var("QUANT_GIT_SHA") {
        let sha = sha.trim().to_owned();
        if !sha.is_empty() {
            return Some(sha);
        }
    }

    let manifest_dir = std::env::var("CARGO_MANIFEST_DIR").ok()?;
    let output = Command::new("git")
        .args(["rev-parse", "--short=12", "HEAD"])
        .current_dir(manifest_dir)
        .output()
        .ok()?;

    if !output.status.success() {
        return None;
    }

    let sha = String::from_utf8(output.stdout).ok()?.trim().to_owned();
    if sha.is_empty() { None } else { Some(sha) }
}

/// The compile instant as RFC 3339 in UTC, or `None` if the clock is unusable.
///
/// Hand-formatted rather than pulling `time` into a build dependency: the
/// format is fixed and a single civil-date conversion does not justify a
/// second dependency tree.
fn resolve_build_time() -> Option<String> {
    if let Ok(stamp) = std::env::var("QUANT_BUILD_TIME") {
        let stamp = stamp.trim().to_owned();
        if !stamp.is_empty() {
            return Some(stamp);
        }
    }

    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
    let secs = i64::try_from(now.as_secs()).ok()?;
    let (year, month, day, hour, minute, second) = civil_from_unix(secs)?;
    Some(format!(
        "{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z"
    ))
}

/// Converts a Unix timestamp to a UTC civil date and time.
///
/// Howard Hinnant's `civil_from_days`, which is exact for every proleptic
/// Gregorian date and needs no lookup tables.
fn civil_from_unix(secs: i64) -> Option<(i64, u32, u32, u32, u32, u32)> {
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let hour = u32::try_from(rem / 3_600).ok()?;
    let minute = u32::try_from((rem % 3_600) / 60).ok()?;
    let second = u32::try_from(rem % 60).ok()?;

    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = u32::try_from(doy - (153 * mp + 2) / 5 + 1).ok()?;
    let month = u32::try_from(if mp < 10 { mp + 3 } else { mp - 9 }).ok()?;
    let year = if month <= 2 { y + 1 } else { y };

    Some((year, month, day, hour, minute, second))
}
