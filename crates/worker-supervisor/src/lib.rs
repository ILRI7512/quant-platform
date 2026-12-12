//! Supervised child processes for the Quant Platform.
//!
//! This crate owns the lifecycle of the worker processes the engine depends
//! on, and nothing else. It is the only place that knows a child process'
//! state; every other component sees that state through the ordinary health
//! snapshot, as one more [`quant_engine::health::ComponentReport`].
//!
//! # Layering
//!
//! ```text
//!   quant-engine-server (wiring, transport)
//!            |
//!            v
//!   quant-worker-supervisor (this crate: process lifecycle)
//!            |
//!            v
//!      quant-engine (state value objects, no I/O)
//! ```
//!
//! The dependency arrow never points back: this crate does not talk gRPC, does
//! not import a transport, and does not know what a worker *does*. It knows
//! how to start one, how to notice it stopped, and how to say so in health
//! terms.
//!
//! # Scope of M3.4-C
//!
//! The state machine and its health mapping live here, the minimal real process
//! start from M3.4-A, and the single-worker lifecycle added in M3.4-B: heartbeat
//! liveness, staleness, natural exit, graceful stop, forced termination and
//! reaping. M3.4-C adds bounded stdout/stderr draining and a non-blocking log
//! queue. The state projection remains a pure function of a state value, a name
//! and a caller-supplied instant; only [`spawn`] and [`lifecycle`] touch the
//! operating system.
//!
//! A restart loop, multi-worker scheduling, durable log forwarding and the
//! engine-server wiring remain later M3 steps.

// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]
#![deny(missing_docs)]

pub mod error;
pub mod lifecycle;
pub mod logging;
pub mod spawn;
pub mod state;

pub use error::{FailureReason, SpawnError, StopFailure, StopFailureReason};
pub use lifecycle::{MAX_LINE_BYTES, StopReport, WorkerHandle};
pub use logging::{
    LOG_QUEUE_CAPACITY, LogEvent, LogKind, LogStream, MAX_LOG_TEXT_BYTES, MAX_READER_DETAIL_BYTES,
    ReaderStatus, WorkerLogStats,
};
pub use spawn::{
    Hello, MAX_HANDSHAKE_TIMEOUT_MS, MAX_HELLO_BYTES, PipeConfig, SpawnSpec, StartedWorker, spawn,
};
pub use state::{MAX_DETAIL_BYTES, WorkerState};
