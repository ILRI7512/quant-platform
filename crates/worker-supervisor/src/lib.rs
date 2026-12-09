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
//! # Scope of M3.2
//!
//! Only the state machine and its health mapping live here so far. There is no
//! process spawning, no stdio protocol and no clock of any kind in this crate:
//! [`state::WorkerState::report`] is a pure function of a state value, a name
//! and a caller-supplied instant. Everything that would read a clock or touch
//! the operating system arrives in later M3 steps, which keeps this layer
//! trivially testable.

// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]
#![deny(missing_docs)]

pub mod state;

pub use state::{MAX_DETAIL_BYTES, WorkerState};
