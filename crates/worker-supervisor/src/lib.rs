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
//! # Scope of M3.4-A
//!
//! The state machine and its health mapping live here, plus the minimal real
//! process start: resolve a configured command, spawn it without a shell, wait
//! for a protocol-1 hello on stdout, and reap it on every failure path. The
//! state projection remains a pure function of a state value, a name and a
//! caller-supplied instant; only [`spawn`] touches the operating system.
//!
//! Heartbeats, a supervised restart loop, full stdout/stderr draining and the
//! engine-server wiring remain later M3 steps.

// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]
#![deny(missing_docs)]

pub mod error;
pub mod spawn;
pub mod state;

pub use error::{FailureReason, SpawnError};
pub use spawn::{
    Hello, MAX_HANDSHAKE_TIMEOUT_MS, MAX_HELLO_BYTES, PipeConfig, SpawnSpec, StartedWorker, spawn,
};
pub use state::{MAX_DETAIL_BYTES, WorkerState};
