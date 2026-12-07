//! Core domain of the Quant Platform.
//!
//! This crate is deliberately **transport-agnostic and side-effect free**:
//! it contains the types and rules that every other component agrees on,
//! but performs no I/O of its own. The gRPC server, the Python runtime and
//! the web UI are all adapters around what lives here.
//!
//! # Layering
//!
//! ```text
//!   quant-engine-server (tonic transport, wiring)
//!            |
//!            v
//!      quant-engine (this crate: domain rules, no I/O)
//!            |
//!            v
//!       quant-proto (generated wire types)
//! ```
//!
//! Keeping the domain free of transport details is what allows the same
//! rules to run inside a test harness, a CLI or the gRPC server without
//! change.


// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

#![deny(missing_docs)]

pub mod config;
pub mod error;
pub mod health;
pub mod protocol;
pub mod version;
