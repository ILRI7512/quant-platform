//! Latency and throughput statistics.
//!
//! Every number this harness publishes comes out of [`Summary`]. Keeping the
//! arithmetic in one place is what makes the baseline comparable across runs:
//! a reader can check one function and know how `p99` was derived, instead of
//! trusting five call sites to have rounded the same way.

use std::time::Duration;

/// How a measured quantity is summarised.
///
/// Percentiles are **nearest-rank** (the smallest observation at or above the
/// requested quantile), not interpolated. Interpolation invents a value no
/// request ever took, which is the wrong thing to publish as a baseline: the
/// point of the exercise is what the system *did*, not what a smooth curve
/// through it would have done.
#[derive(Debug, Clone)]
pub(crate) struct Summary {
    /// Number of observations that completed successfully.
    pub(crate) count: usize,
    /// Number of observations that failed and were excluded from the
    /// percentiles.
    pub(crate) errors: usize,
    /// Smallest observation.
    pub(crate) min: Duration,
    /// Arithmetic mean.
    pub(crate) mean: Duration,
    /// 50th percentile.
    pub(crate) p50: Duration,
    /// 95th percentile.
    pub(crate) p95: Duration,
    /// 99th percentile.
    pub(crate) p99: Duration,
    /// Largest observation.
    pub(crate) max: Duration,
}

impl Summary {
    /// Summarises a set of observations.
    ///
    /// `observations` is consumed and sorted; an empty slice yields a summary
    /// of zeroes with `count == 0`, which callers must render as "no data"
    /// rather than as a suspiciously fast result.
    pub(crate) fn new(mut observations: Vec<Duration>, errors: usize) -> Self {
        observations.sort_unstable();
        let count = observations.len();
        if count == 0 {
            let zero = Duration::ZERO;
            return Self {
                count: 0,
                errors,
                min: zero,
                mean: zero,
                p50: zero,
                p95: zero,
                p99: zero,
                max: zero,
            };
        }

        let total: Duration = observations.iter().sum();
        let mean = total / u32::try_from(count).unwrap_or(u32::MAX);

        Self {
            count,
            errors,
            min: observations.first().copied().unwrap_or_default(),
            mean,
            p50: percentile(&observations, 50.0).unwrap_or_default(),
            p95: percentile(&observations, 95.0).unwrap_or_default(),
            p99: percentile(&observations, 99.0).unwrap_or_default(),
            max: observations.last().copied().unwrap_or_default(),
        }
    }

    /// Observations per second, given the wall time the batch took.
    pub(crate) fn rate(&self, elapsed: Duration) -> f64 {
        let seconds = elapsed.as_secs_f64();
        if seconds <= 0.0 {
            return 0.0;
        }
        #[allow(clippy::cast_precision_loss)]
        let count = self.count as f64;
        count / seconds
    }
}

/// Nearest-rank percentile of an ascending slice.
fn percentile(sorted: &[Duration], percent: f64) -> Option<Duration> {
    if sorted.is_empty() {
        return None;
    }
    let len = sorted.len();
    #[allow(
        clippy::cast_precision_loss,
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss
    )]
    let rank = (percent / 100.0 * len as f64).ceil() as usize;
    let index = rank.saturating_sub(1).min(len - 1);
    sorted.get(index).copied()
}

/// Renders a duration as microseconds with one decimal.
///
/// One unit for every latency column keeps a table readable: a reader compares
/// `812.4` against `1903.0` without converting in their head.
pub(crate) fn micros(value: Duration) -> String {
    format!("{:.1}", value.as_secs_f64() * 1_000_000.0)
}

/// Renders a duration as milliseconds with one decimal.
pub(crate) fn millis(value: Duration) -> String {
    format!("{:.1}", value.as_secs_f64() * 1_000.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ms(values: &[u64]) -> Vec<Duration> {
        values.iter().map(|v| Duration::from_millis(*v)).collect()
    }

    #[test]
    fn nearest_rank_picks_a_real_observation() {
        // 1..=100 ms: the 99th nearest-rank observation is the 99th, not an
        // interpolation between the 99th and the 100th.
        let values = ms(&(1..=100).collect::<Vec<_>>());
        let summary = Summary::new(values, 0);
        assert_eq!(summary.p99, Duration::from_millis(99));
        assert_eq!(summary.max, Duration::from_millis(100));
        assert_eq!(summary.min, Duration::from_millis(1));
        assert_eq!(summary.p50, Duration::from_millis(50));
    }

    #[test]
    fn a_single_observation_is_every_percentile() {
        let summary = Summary::new(ms(&[7]), 0);
        assert_eq!(summary.p50, Duration::from_millis(7));
        assert_eq!(summary.p99, Duration::from_millis(7));
        assert_eq!(summary.mean, Duration::from_millis(7));
    }

    #[test]
    fn an_empty_set_is_not_a_fast_result() {
        let summary = Summary::new(Vec::new(), 3);
        assert_eq!(summary.count, 0);
        assert_eq!(summary.errors, 3);
        assert_eq!(summary.p99, Duration::ZERO);
    }

    #[test]
    fn rate_is_zero_without_elapsed_time() {
        let summary = Summary::new(ms(&[1, 2, 3]), 0);
        assert!((summary.rate(Duration::ZERO) - 0.0).abs() < f64::EPSILON);
        let measured = summary.rate(Duration::from_secs(3));
        assert!((measured - 1.0).abs() < 1e-9);
    }
}
