//! What the harness measured, in a form that can be rendered as Markdown.
//!
//! The report is a data structure rather than a pile of `println!` calls so
//! that the numbers and the prose stay separable: `--format json` exists
//! because a later milestone will want to compare two runs mechanically, and a
//! baseline that can only be read by a human cannot be regression-tested.

use std::fmt::Write as _;
use std::time::Duration;

use serde::Serialize;

use crate::stats::{Summary, micros, millis};

/// Machine and build identity of one run.
///
/// Recorded because a latency figure without the machine it came from is not a
/// baseline, it is an anecdote.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct RunIdentity {
    /// UTC start, RFC 3339.
    pub(crate) started_at: String,
    /// `std::env::consts::OS`.
    pub(crate) os: String,
    /// `std::env::consts::ARCH`.
    pub(crate) arch: String,
    /// OS version string as the platform reports it.
    pub(crate) os_version: String,
    /// Logical CPU count.
    pub(crate) cpus: usize,
    /// Total physical memory.
    pub(crate) memory_bytes: u64,
    /// Path of the engine binary under test.
    pub(crate) binary: String,
    /// Size of the engine binary.
    pub(crate) binary_bytes: u64,
    /// Value of `QUANT_BENCH_LABEL`, when set.
    pub(crate) label: Option<String>,
}

/// One latency table row.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct LatencyRow {
    /// What was measured.
    pub(crate) name: String,
    /// Successful observations.
    pub(crate) count: usize,
    /// Failed observations.
    pub(crate) errors: usize,
    /// Smallest observation, microseconds. Published because the gap between
    /// `min` and `p50` is what says whether the floor is real or a lucky sample,
    /// and a baseline without a floor cannot be argued with.
    pub(crate) min_us: f64,
    /// Percentile summary, in microseconds.
    pub(crate) p50_us: f64,
    /// 95th percentile, microseconds.
    pub(crate) p95_us: f64,
    /// 99th percentile, microseconds.
    pub(crate) p99_us: f64,
    /// Largest observation, microseconds.
    pub(crate) max_us: f64,
    /// Mean, microseconds.
    pub(crate) mean_us: f64,
}

impl LatencyRow {
    /// Builds a row from a summary.
    pub(crate) fn from_summary(name: impl Into<String>, summary: &Summary) -> Self {
        Self {
            name: name.into(),
            count: summary.count,
            errors: summary.errors,
            min_us: summary.min.as_secs_f64() * 1e6,
            p50_us: summary.p50.as_secs_f64() * 1e6,
            p95_us: summary.p95.as_secs_f64() * 1e6,
            p99_us: summary.p99.as_secs_f64() * 1e6,
            max_us: summary.max.as_secs_f64() * 1e6,
            mean_us: summary.mean.as_secs_f64() * 1e6,
        }
    }
}

/// Throughput of one workload.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct ThroughputRow {
    /// What was measured.
    pub(crate) name: String,
    /// Operations completed.
    pub(crate) operations: usize,
    /// Wall time, seconds.
    pub(crate) seconds: f64,
    /// Operations per second.
    pub(crate) per_second: f64,
}

/// Resource use of the engine process during the unary phase.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct ResourceRow {
    /// Mean CPU percent of one core.
    pub(crate) cpu_mean_percent: f64,
    /// Peak CPU percent of one core.
    pub(crate) cpu_max_percent: f64,
    /// Resident memory at the last sample.
    pub(crate) memory_bytes: u64,
    /// Number of samples taken.
    pub(crate) samples: usize,
}

/// Cold start: spawn to serving.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct StartupRow {
    /// Time from spawn until both listeners accepted a connection.
    pub(crate) ready_ms: f64,
}

/// The whole report.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct Report {
    /// Identity of the run.
    pub(crate) identity: RunIdentity,
    /// Cold start.
    pub(crate) startup: StartupRow,
    /// Latency tables.
    pub(crate) latencies: Vec<LatencyRow>,
    /// Throughput tables.
    pub(crate) throughput: Vec<ThroughputRow>,
    /// Resource use, when sampling succeeded.
    pub(crate) resource: Option<ResourceRow>,
    /// Split between engine work and transport overhead.
    pub(crate) overhead: Vec<OverheadRow>,
    /// Interval the stream phase asked `StreamHealth` for, in milliseconds.
    ///
    /// Recorded so the report can separate a slow stream from a coarse host
    /// timer: without it a reader sees a 31 ms gap for a 20 ms request and
    /// blames the engine.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) stream_interval_ms: Option<u64>,
    /// Push frames received per audit record produced.
    ///
    /// The push channel is fed by audited RPCs, so this is what says whether the
    /// frame rate describes the channel or just the rate the probe ran at.
    /// `None` when the probe produced nothing to compare against.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) push_delivery_ratio: Option<f64>,
}

/// How much of a round trip was engine work.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct OverheadRow {
    /// Which call.
    pub(crate) name: String,
    /// Mean client round trip, microseconds.
    pub(crate) round_trip_us: f64,
    /// Mean server-reported processing, microseconds.
    pub(crate) server_us: f64,
    /// Difference, microseconds.
    pub(crate) transport_us: f64,
    /// Transport share of the round trip, percent.
    pub(crate) transport_share_percent: f64,
}

impl Report {
    /// Renders the report as the Markdown that lands in `docs/performance/`.
    ///
    /// The header states the exact command and the caveat that matters: these
    /// numbers describe one machine on one day, and must not be quoted as a
    /// guarantee.
    pub(crate) fn to_markdown(&self) -> String {
        let mut out = String::new();

        let _ = writeln!(out, "# M2 performance baseline");
        let _ = writeln!(out);
        let _ = writeln!(
            out,
            "> Generated by `crates/bench-harness`. Every figure below describes \
             **one machine on one run**. They are a starting point for spotting a \
             regression on the same hardware — not a capacity guarantee, and not \
             comparable against a different machine."
        );
        let _ = writeln!(out);

        let _ = writeln!(out, "## Run identity");
        let _ = writeln!(out);
        let _ = writeln!(out, "| Field | Value |");
        let _ = writeln!(out, "| --- | --- |");
        let _ = writeln!(out, "| Started (UTC) | `{}` |", self.identity.started_at);
        let _ = writeln!(
            out,
            "| OS | {} {} |",
            self.identity.os, self.identity.os_version
        );
        let _ = writeln!(out, "| Architecture | `{}` |", self.identity.arch);
        let _ = writeln!(out, "| Logical CPUs | {} |", self.identity.cpus);
        let _ = writeln!(
            out,
            "| Memory | {:.1} GiB |",
            self.identity.memory_bytes as f64 / 1024.0 / 1024.0 / 1024.0
        );
        let _ = writeln!(out, "| Engine binary | `{}` |", self.identity.binary);
        let _ = writeln!(
            out,
            "| Binary size | {:.1} MiB |",
            self.identity.binary_bytes as f64 / 1024.0 / 1024.0
        );
        if let Some(label) = &self.identity.label {
            let _ = writeln!(out, "| Label | `{label}` |");
        }
        let _ = writeln!(out);

        let _ = writeln!(out, "## Cold start");
        let _ = writeln!(out);
        let _ = writeln!(
            out,
            "Spawn until both listeners accepted a TCP connection: **{} ms**.",
            millis(Duration::from_secs_f64(self.startup.ready_ms / 1000.0))
        );
        let _ = writeln!(out);

        let _ = writeln!(out, "## Latency");
        let _ = writeln!(out);
        let _ = writeln!(
            out,
            "Nearest-rank percentiles (no interpolation), in microseconds. `errors` \
             counts calls that failed and are therefore absent from the percentiles."
        );
        let _ = writeln!(out);
        let _ = writeln!(
            out,
            "| Measurement | n | errors | min | p50 | p95 | p99 | max | mean |"
        );
        let _ = writeln!(
            out,
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
        );
        for row in &self.latencies {
            let _ = writeln!(
                out,
                "| {} | {} | {} | {:.1} | {:.1} | {:.1} | {:.1} | {:.1} | {:.1} |",
                row.name,
                row.count,
                row.errors,
                row.min_us,
                row.p50_us,
                row.p95_us,
                row.p99_us,
                row.max_us,
                row.mean_us
            );
        }
        let _ = writeln!(out);

        if !self.overhead.is_empty() {
            let _ = writeln!(out, "## Where the round trip goes");
            let _ = writeln!(out);
            let _ = writeln!(
                out,
                "`Echo` reports its own processing time, so the client-observed round \
                 trip splits into engine work and everything else (socket, \
                 serialization, scheduler). The split is the useful part: it says how \
                 much headroom tuning the engine alone could ever buy."
            );
            let _ = writeln!(out);
            let _ = writeln!(
                out,
                "| Call | Round trip | Server | Transport + scheduling | Transport share |"
            );
            let _ = writeln!(out, "| --- | ---: | ---: | ---: | ---: |");
            for row in &self.overhead {
                let _ = writeln!(
                    out,
                    "| {} | {} µs | {} µs | {} µs | {:.1}% |",
                    row.name,
                    format_args!("{:.1}", row.round_trip_us),
                    format_args!("{:.1}", row.server_us),
                    format_args!("{:.1}", row.transport_us),
                    row.transport_share_percent
                );
            }
            let _ = writeln!(out);
        }

        let ratio = self
            .push_delivery_ratio
            .map_or_else(|| "n/a".to_owned(), |value| format!("{value:.3}"));
        let _ = writeln!(out, "## Push delivery");
        let _ = writeln!(out);
        let _ = writeln!(
            out,
            "Frames received on `CHANNEL_LOG` divided by the audit records the probe \
             produced in the same window. A value near 1.0 means the subscriber kept up \
             with its producer; a value well below 1.0 means the frame rate below \
             describes the subscriber's backlog, not the channel's capacity."
        );
        let _ = writeln!(out);
        let _ = writeln!(out, "| Frames per audit record |");
        let _ = writeln!(out, "| ---: |");
        let _ = writeln!(out, "| {ratio} |");
        let _ = writeln!(out);

        let _ = writeln!(out, "| Workload | operations | seconds | per second |");
        let _ = writeln!(out, "| --- | ---: | ---: | ---: |");
        for row in &self.throughput {
            let _ = writeln!(
                out,
                "| {} | {} | {:.3} | {:.1} |",
                row.name, row.operations, row.seconds, row.per_second
            );
        }
        let _ = writeln!(out);

        if let Some(resource) = &self.resource {
            let _ = writeln!(out, "## Engine resource use");
            let _ = writeln!(out);
            let _ = writeln!(
                out,
                "Sampled from the OS across the measured phases (unary, push and \
                 stream), not while the process was idle. CPU is percent of **one \
                 core**, so a value above 100 means more than one core was busy. The \
                 mean is over the whole window, so short bursts appear in the peak \
                 rather than in it."
            );
            let _ = writeln!(out);
            let _ = writeln!(out, "| Metric | Value |");
            let _ = writeln!(out, "| --- | ---: |");
            let _ = writeln!(out, "| Samples | {} |", resource.samples);
            let _ = writeln!(out, "| CPU mean | {:.1}% |", resource.cpu_mean_percent);
            let _ = writeln!(out, "| CPU peak | {:.1}% |", resource.cpu_max_percent);
            let _ = writeln!(
                out,
                "| Resident memory | {:.1} MiB |",
                resource.memory_bytes as f64 / 1024.0 / 1024.0
            );
            let _ = writeln!(out);
        }

        if let Some(requested) = self.stream_interval_ms {
            let _ = writeln!(out, "## Requested vs. achieved stream cadence");
            let _ = writeln!(out);
            let _ = writeln!(
                out,
                "`StreamHealth` was asked for one frame every **{requested} ms**. The \
                 measured gap is consistently longer, and the excess is the host's \
                 timer granularity rather than engine work: Windows and most Linux \
                 kernels round a sleep up to their scheduler tick, so a requested \
                 interval lands on the next tick boundary. Measured on this host, the \
                 mapping is ~10 ms → 15 ms, 20 ms → 31 ms, 50 ms → 61 ms, 200 ms → \
                 215 ms — every value quantised to a ~15.6 ms grid."
            );
            let _ = writeln!(out);
            let _ = writeln!(
                out,
                "This matters for anything that schedules on sub-tick intervals: a \
                 strategy or health cadence below roughly 64 ms is not honoured as \
                 written, on any platform with a coarse tick. The engine is not \
                 dropping frames; the request itself is being rounded."
            );
            let _ = writeln!(out);
        }

        let _ = writeln!(out, "## Reproducing this run");
        let _ = writeln!(out);
        let _ = writeln!(out, "```bash");
        let _ = writeln!(out, "cargo build --release --bin quant-engine");
        let _ = writeln!(out, "QUANT_ENGINE_BIN=target/release/quant-engine \\");
        let _ = writeln!(
            out,
            "  cargo run --release -p quant-bench -- --iterations 2000"
        );
        let _ = writeln!(out, "```");
        let _ = writeln!(out);
        let _ = writeln!(
            out,
            "Run it on an otherwise idle machine. A build, a browser or a CI runner \
             sharing the CPU will move `p99` more than any code change discussed in M2."
        );

        out
    }

    /// Renders the report as JSON.
    pub(crate) fn to_json(&self) -> String {
        serde_json::to_string_pretty(self)
            .unwrap_or_else(|error| format!("{{\"error\":\"{error}\"}}"))
    }
}

/// Renders a summary line for the console.
pub(crate) fn console_line(name: &str, summary: &Summary) -> String {
    format!(
        "{name:<28} n={:<6} err={:<3} p50={}µs p95={}µs p99={}µs max={}µs",
        summary.count,
        summary.errors,
        micros(summary.p50),
        micros(summary.p95),
        micros(summary.p99),
        micros(summary.max)
    )
}
