//! M2 performance baseline harness.
//!
//! # What this is
//!
//! A repeatable measurement of the control plane, run against the **shipped
//! binary** over real sockets. It exists because M2's last open item was a
//! number nobody could reproduce: any claim that "the core is fast enough" is
//! worthless without a command that produces the claim and the machine it was
//! produced on.
//!
//! # What this is not
//!
//! It is not a test and not a gate. It asserts nothing about the numbers it
//! prints. Adding it to the suite would fail CI whenever a latency moved, and a
//! latency moving is not by itself a defect — a shared runner is entitled to be
//! slow. The baseline is a starting point for a human comparing two runs on the
//! same hardware.
//!
//! # Usage
//!
//! ```text
//! cargo build --release --bin quant-engine
//! cargo run --release -p quant-bench -- --iterations 2000
//! ```
//!
//! Options: `--iterations N` (unary calls), `--payload-bytes N` (request size),
//! `--stream-frames N`, `--stream-interval-ms N`, `--push-window-secs N`,
//! `--format markdown|json`, `--out PATH`, `--label TEXT`.

#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

mod process;
mod report;
mod stats;
mod workloads;

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result};
use serde::Serialize;

use crate::process::{Engine, ResourceSample, ResourceSampler};
use crate::report::{
    LatencyRow, OverheadRow, Report, ResourceRow, RunIdentity, StartupRow, ThroughputRow,
    console_line,
};
use crate::stats::Summary;

/// Default number of unary calls.
const DEFAULT_ITERATIONS: usize = 1_000;
/// Default `Echo` payload size, in bytes. Small on purpose: this measures the
/// call path, not bandwidth.
const DEFAULT_PAYLOAD_BYTES: usize = 64;
/// Default number of streamed frames.
const DEFAULT_STREAM_FRAMES: u32 = 50;
/// Default inter-frame interval requested from the server.
const DEFAULT_STREAM_INTERVAL_MS: u64 = 20;
/// Default push-channel observation window.
const DEFAULT_PUSH_WINDOW_SECS: u64 = 5;
/// How often the resource sampler reads the child.
/// How often the engine's process is sampled.
///
/// `sysinfo` derives CPU from the delta between two refreshes and ignores a
/// refresh that arrives sooner than its platform minimum (200 ms on Windows and
/// Linux). Sampling faster than that does not produce a finer series — it
/// produces a column of zeros.
const SAMPLE_INTERVAL: Duration = sysinfo::MINIMUM_CPU_UPDATE_INTERVAL;

/// How many audited `GetHealth` calls fill the push window.
///
/// Enough that the subscriber is continuously busy rather than receiving an
/// occasional frame: a rate measured from a handful of sparse arrivals is
/// dominated by the window's own granularity.
const PUSH_PROBE_CALLS: usize = 2_000;

/// Parsed command line.
#[derive(Debug, Clone, Copy, Serialize)]
struct Options {
    iterations: usize,
    payload_bytes: usize,
    stream_frames: u32,
    stream_interval_ms: u64,
    push_window_secs: u64,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            iterations: DEFAULT_ITERATIONS,
            payload_bytes: DEFAULT_PAYLOAD_BYTES,
            stream_frames: DEFAULT_STREAM_FRAMES,
            stream_interval_ms: DEFAULT_STREAM_INTERVAL_MS,
            push_window_secs: DEFAULT_PUSH_WINDOW_SECS,
        }
    }
}

/// Output format.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Format {
    Markdown,
    Json,
}

#[tokio::main]
async fn main() -> Result<()> {
    let mut options = Options::default();
    let mut format = Format::Markdown;
    let mut out: Option<PathBuf> = None;
    let mut label = std::env::var("QUANT_BENCH_LABEL").ok();

    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--iterations" => options.iterations = next_usize(&mut args, "--iterations")?,
            "--payload-bytes" => options.payload_bytes = next_usize(&mut args, "--payload-bytes")?,
            "--stream-frames" => {
                let value = next_usize(&mut args, "--stream-frames")?;
                options.stream_frames =
                    u32::try_from(value).context("--stream-frames is too large")?;
            }
            "--stream-interval-ms" => {
                options.stream_interval_ms = next_u64(&mut args, "--stream-interval-ms")?;
            }
            "--push-window-secs" => {
                options.push_window_secs = next_u64(&mut args, "--push-window-secs")?;
            }
            "--format" => {
                let value = args.next().context("--format needs a value")?;
                format = match value.as_str() {
                    "markdown" | "md" => Format::Markdown,
                    "json" => Format::Json,
                    other => anyhow::bail!("--format must be markdown or json, not {other}"),
                };
            }
            "--out" => out = Some(PathBuf::from(args.next().context("--out needs a path")?)),
            "--label" => label = args.next(),
            "-h" | "--help" => {
                print_help();
                return Ok(());
            }
            other => anyhow::bail!("unknown argument {other}; try --help"),
        }
    }

    if options.iterations == 0 {
        anyhow::bail!("--iterations must be greater than zero");
    }

    let report = measure(options, label).await?;

    let rendered = match format {
        Format::Markdown => report.to_markdown(),
        Format::Json => report.to_json(),
    };

    match out {
        Some(path) => {
            if let Some(parent) = path.parent() {
                if !parent.as_os_str().is_empty() {
                    std::fs::create_dir_all(parent)
                        .with_context(|| format!("creating {}", parent.display()))?;
                }
            }
            std::fs::write(&path, &rendered)
                .with_context(|| format!("writing {}", path.display()))?;
            println!("wrote {}", path.display());
        }
        None => println!("{rendered}"),
    }

    Ok(())
}

/// Runs the whole measurement and assembles the report.
async fn measure(options: Options, label: Option<String>) -> Result<Report> {
    let started_at = Utc::now_rfc3339();

    // Cold start is measured first, on the process that will then be reused for
    // every other phase: spawning a second engine would pay the cost twice and
    // leave the first one idle behind the measurement.
    let spawn_started = Instant::now();
    let mut engine = Engine::start().await?;
    let startup = StartupRow {
        ready_ms: spawn_started.elapsed().as_secs_f64() * 1000.0,
    };

    // The path the child actually ran from: reporting the configured value
    // instead would be wrong the moment the two diverge (a symlink, a copied
    // binary, a `QUANT_ENGINE_BIN` pointing at a release build).
    let binary = engine.binary().display().to_string();
    let binary_bytes = std::fs::metadata(engine.binary())
        .map(|meta| meta.len())
        .unwrap_or(0);

    let identity = RunIdentity {
        started_at,
        os: std::env::consts::OS.to_owned(),
        arch: std::env::consts::ARCH.to_owned(),
        os_version: os_version(),
        cpus: std::thread::available_parallelism()
            .map(std::num::NonZeroUsize::get)
            .unwrap_or(0),
        memory_bytes: total_memory(),
        binary,
        binary_bytes,
        label,
    };

    println!("engine ready in {:.1} ms", startup.ready_ms);

    let mut client = workloads::connect_unary(&engine.grpc_endpoint()).await?;

    // Warm-up: the first calls pay for lazy channel setup, the connection
    // handshake and the allocator's first touch of the request path. Measuring
    // them would put one large outlier in a thousand-sample set and move `p99`
    // more than any real behaviour.
    let warmup = workloads::run_unary(&mut client, 20, options.payload_bytes).await;
    println!(
        "warm-up: {} calls in {:?}",
        warmup.observations.len(),
        warmup.elapsed
    );
    // Dropped so the unary phase opens its own connection inside the spawned
    // task; a channel is a handle, not a stream, but keeping one only in the
    // task makes the sampling window unambiguous.
    drop(client);

    // The push subscriber is opened *before* the unary phase so that the audit
    // lines those calls emit land in its window instead of before it.
    let mut subscriber = workloads::PushSubscriber::connect(&engine.push_url()).await?;

    // Resource sampling runs concurrently with the unary phase: measuring CPU
    // while the process is idle would report a number unrelated to load. The
    // unary batch runs on its own task so the sampler can read the child while
    // that task is working.
    let (sampler, stop_sampling) = spawn_sampler(sampler_of(engine.pid()));

    let iterations = options.iterations;
    let payload_bytes = options.payload_bytes;
    let mut unary_client = workloads::connect_unary(&engine.grpc_endpoint()).await?;
    let unary_task = tokio::spawn(async move {
        workloads::run_unary(&mut unary_client, iterations, payload_bytes).await
    });

    let unary = unary_task.await.context("the unary workload panicked")?;

    // The log channel carries audit records, and only audited RPCs produce
    // them, so the pipe is filled with `GetHealth` calls made *inside* the
    // drain window. Both sides run concurrently: driving them in sequence would
    // measure a subscriber that is idle because its producer already stopped.
    let push_probe_calls = PUSH_PROBE_CALLS;
    let push_probe = {
        let endpoint = engine.grpc_endpoint();
        tokio::spawn(async move {
            let mut client = workloads::connect_unary(&endpoint).await?;
            workloads::run_audited_probe(&mut client, push_probe_calls).await
        })
    };
    let (push_frames, push_elapsed) = subscriber
        .drain(Duration::from_secs(options.push_window_secs))
        .await?;
    let audited = push_probe
        .await
        .context("the audited probe panicked")?
        .context("the audited probe failed")?;

    let stream = workloads::run_stream(
        &mut workloads::connect_unary(&engine.grpc_endpoint()).await?,
        options.stream_frames,
        Duration::from_millis(options.stream_interval_ms),
    )
    .await?;

    // The last measured phase is over, so the sampling window closes here
    // rather than at process exit: shutdown work is not part of what was timed.
    stop_sampling.store(true, Ordering::Relaxed);
    let resources = match sampler {
        Some(handle) => handle.await.ok(),
        None => None,
    };

    let shutdown = engine.stop()?;
    println!(
        "engine stopped in {:.1} ms",
        shutdown.as_secs_f64() * 1000.0
    );

    if !engine.log_tail().trim().is_empty() {
        // The tail is only interesting on failure; a successful run should not
        // dump a daemon's whole log into the report.
        println!("engine log tail:\n{}", first_lines(&engine.log_tail(), 5));
    }

    // ---- assemble -------------------------------------------------------

    let mut latencies = Vec::new();
    let mut overhead = Vec::new();
    let mut throughput = Vec::new();

    let round_trips: Vec<Duration> = unary.observations.iter().map(|o| o.round_trip).collect();
    let round_trip_summary = Summary::new(round_trips.clone(), unary.errors);
    latencies.push(LatencyRow::from_summary(
        format!("Echo unary ({} B payload)", options.payload_bytes),
        &round_trip_summary,
    ));

    if !unary.observations.is_empty() {
        let server: Vec<Duration> = unary
            .observations
            .iter()
            .map(|o| o.server_processing)
            .collect();
        let server_summary = Summary::new(server, 0);
        let round_trip_mean = round_trip_summary.mean.as_secs_f64();
        let server_mean = server_summary.mean.as_secs_f64();
        let transport = (round_trip_mean - server_mean).max(0.0);
        overhead.push(OverheadRow {
            name: "Echo".to_owned(),
            round_trip_us: round_trip_mean * 1e6,
            server_us: server_mean * 1e6,
            transport_us: transport * 1e6,
            transport_share_percent: if round_trip_mean > 0.0 {
                transport / round_trip_mean * 100.0
            } else {
                0.0
            },
        });
    }

    throughput.push(ThroughputRow {
        name: "Echo unary, sequential".to_owned(),
        operations: round_trip_summary.count,
        seconds: unary.elapsed.as_secs_f64(),
        per_second: round_trip_summary.rate(unary.elapsed),
    });

    if !stream.gaps.is_empty() {
        let gap_summary = Summary::new(stream.gaps.clone(), 0);
        latencies.push(LatencyRow::from_summary(
            "StreamHealth inter-frame gap",
            &gap_summary,
        ));
    }
    throughput.push(ThroughputRow {
        name: "StreamHealth frames".to_owned(),
        operations: stream.frames,
        seconds: stream.elapsed.as_secs_f64(),
        per_second: if stream.elapsed.as_secs_f64() > 0.0 {
            #[allow(clippy::cast_precision_loss)]
            let frames = stream.frames as f64;
            frames / stream.elapsed.as_secs_f64()
        } else {
            0.0
        },
    });

    throughput.push(ThroughputRow {
        name: "WebSocket push frames (CHANNEL_LOG)".to_owned(),
        operations: push_frames,
        seconds: push_elapsed.as_secs_f64(),
        per_second: if push_elapsed.as_secs_f64() > 0.0 {
            #[allow(clippy::cast_precision_loss)]
            let frames = push_frames as f64;
            frames / push_elapsed.as_secs_f64()
        } else {
            0.0
        },
    });
    // Frames received against audit records produced. A ratio near one is what
    // makes the push figure trustworthy; far below one means the subscriber is
    // not keeping up with its producer, which is a different (and worse)
    // finding than a low frame rate.
    let delivered_ratio = if audited > 0 {
        #[allow(clippy::cast_precision_loss)]
        let ratio = push_frames as f64 / audited as f64;
        Some(ratio)
    } else {
        None
    };

    let resource = resources.map(|samples| {
        let cpus: Vec<f64> = samples.iter().map(|s| f64::from(s.cpu_percent)).collect();
        let mean = if cpus.is_empty() {
            0.0
        } else {
            cpus.iter().sum::<f64>() / cpus.len() as f64
        };
        ResourceRow {
            cpu_mean_percent: mean,
            cpu_max_percent: cpus.iter().copied().fold(0.0_f64, f64::max),
            memory_bytes: samples.last().map_or(0, |s| s.memory_bytes),
            samples: samples.len(),
        }
    });

    for row in &latencies {
        println!("{}", row.name);
        println!(
            "  n={} err={} p50={:.1}µs p95={:.1}µs p99={:.1}µs max={:.1}µs",
            row.count, row.errors, row.p50_us, row.p95_us, row.p99_us, row.max_us
        );
    }
    let _ = console_line;

    Ok(Report {
        identity,
        startup,
        latencies,
        throughput,
        resource,
        overhead,
        push_delivery_ratio: delivered_ratio,
        stream_interval_ms: Some(options.stream_interval_ms),
    })
}

/// Creates a resource sampler for a process.
fn sampler_of(pid: sysinfo::Pid) -> Option<ResourceSampler> {
    ResourceSampler::new(pid)
}

/// Runs the sampler for the whole measurement phase.
///
/// The returned flag stops it. Sampling is scoped to the phase rather than to
/// the unary batch because a batch of a few hundred calls can finish inside one
/// polling interval, which leaves the sampler with zero observations and the
/// report with no resource row at all — while the engine keeps working through
/// the push and stream phases that follow.
fn spawn_sampler(
    sampler: Option<ResourceSampler>,
) -> (
    Option<tokio::task::JoinHandle<Vec<ResourceSample>>>,
    Arc<AtomicBool>,
) {
    let stop = Arc::new(AtomicBool::new(false));
    let handle = sampler.map(|sampler| {
        let stop = Arc::clone(&stop);
        tokio::spawn(async move { sampler.run(stop, SAMPLE_INTERVAL).await })
    });
    (handle, stop)
}

fn total_memory() -> u64 {
    let Ok(mut system) = sysinfo::System::new() else {
        return 0;
    };
    system.refresh_memory();
    system.total_memory()
}

/// A human-readable OS version, best effort.
fn os_version() -> String {
    format!(
        "{} {}",
        sysinfo::System::name().unwrap_or_default(),
        sysinfo::System::os_version().unwrap_or_default()
    )
}

/// Minimal RFC 3339 timestamp without pulling a date library in for one field.
struct Utc;

impl Utc {
    /// Current UTC time as `YYYY-MM-DDTHH:MM:SSZ`.
    fn now_rfc3339() -> String {
        let seconds = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| d.as_secs());
        // Days since the Unix epoch, then the civil-from-days algorithm. This is
        // the standard `days_from_civil` inverse and is exact for every date the
        // harness will ever run.
        let days = i64::try_from(seconds / 86_400).unwrap_or(0);
        let remainder = seconds % 86_400;
        let (year, month, day) = civil_from_days(days);
        let hour = remainder / 3_600;
        let minute = (remainder % 3_600) / 60;
        let second = remainder % 60;
        format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z")
    }
}

/// Converts days since 1970-01-01 to a civil date.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = u32::try_from(doy - (153 * mp + 2) / 5 + 1).unwrap_or(1);
    let month = u32::try_from(if mp < 10 { mp + 3 } else { mp - 9 }).unwrap_or(1);
    let year = if month <= 2 { year + 1 } else { year };
    (year, month, day)
}

/// Returns the first `n` lines of a string.
fn first_lines(text: &str, n: usize) -> String {
    text.lines().take(n).collect::<Vec<_>>().join("\n")
}

fn next_usize(args: &mut impl Iterator<Item = String>, flag: &str) -> Result<usize> {
    let value = args
        .next()
        .with_context(|| format!("{flag} needs a value"))?;
    value
        .parse()
        .with_context(|| format!("{flag} expects a number, got {value}"))
}

fn next_u64(args: &mut impl Iterator<Item = String>, flag: &str) -> Result<u64> {
    let value = args
        .next()
        .with_context(|| format!("{flag} needs a value"))?;
    value
        .parse()
        .with_context(|| format!("{flag} expects a number, got {value}"))
}

fn print_help() {
    println!(
        "\
quant-bench — M2 performance baseline harness

Spwans the shipped `quant-engine` binary, drives three real workloads against
it, and prints a report. Nothing here asserts a threshold: the output is a
baseline to compare against, not a pass/fail gate.

Environment:
  QUANT_ENGINE_BIN   path to the engine binary (default target/debug/quant-engine)
  QUANT_BENCH_LABEL  free-form label recorded in the report

Options:
  --iterations N          unary Echo calls (default {DEFAULT_ITERATIONS})
  --payload-bytes N       Echo request size (default {DEFAULT_PAYLOAD_BYTES})
  --stream-frames N       StreamHealth frames (default {DEFAULT_STREAM_FRAMES})
  --stream-interval-ms N  requested inter-frame delay (default {DEFAULT_STREAM_INTERVAL_MS})
  --push-window-secs N    WebSocket observation window (default {DEFAULT_PUSH_WINDOW_SECS})
  --format markdown|json  output format (default markdown)
  --out PATH              write to a file instead of stdout
  --label TEXT            label recorded in the report
  -h, --help              this text"
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn epoch_converts_to_a_known_date() {
        // 2024-01-01T00:00:00Z is 19723 days after the epoch.
        assert_eq!(civil_from_days(19_723), (2024, 1, 1));
    }

    #[test]
    fn the_epoch_itself_is_1970() {
        assert_eq!(civil_from_days(0), (1970, 1, 1));
    }

    #[test]
    fn a_leap_day_is_rendered() {
        // 2024-02-29 is 19782 days after the epoch.
        assert_eq!(civil_from_days(19_782), (2024, 2, 29));
    }

    #[test]
    fn options_default_to_a_short_run() {
        let options = Options::default();
        assert!(options.iterations > 0);
        assert!(options.payload_bytes > 0);
    }

    #[test]
    fn a_year_boundary_crosses_correctly() {
        // 2028-01-01 is 21184 days after the epoch, and 57 days later is
        // 2028-02-27 — the case that catches an off-by-one in the month
        // arithmetic.
        assert_eq!(civil_from_days(21_184), (2028, 1, 1));
        assert_eq!(civil_from_days(21_241), (2028, 2, 27));
    }

    #[test]
    fn first_lines_stops_early() {
        assert_eq!(first_lines("a\nb\nc", 2), "a\nb");
    }
}
