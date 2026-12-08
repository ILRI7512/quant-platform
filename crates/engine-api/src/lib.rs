//! Application layer of the Quant Platform core engine.
//!
//! This crate is deliberately transport-agnostic: it contains no `tonic`,
//! `axum`, `hyper` or protobuf types. Every entry point takes and returns plain
//! Rust domain values, so replacing gRPC with another transport (or adding a
//! new one) is a change in the adapter crate only.
//!
//! Layout:
//!
//! * [`context`] — per-request correlation and deadline plumbing;
//! * [`auth`] — the single gate every transport asks before serving a call;
//! * [`events`] — the broadcast bus every push channel subscribes to;
//! * [`usecases`] — one module per business capability;
//! * [`app`] — wiring that owns the shared state adapters hand to use cases.

// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]
#![deny(missing_docs)]

pub mod app;
pub mod auth;
pub mod context;
pub mod events;
pub mod redact;
pub mod usecases;

pub use app::EngineApp;
pub use auth::{AUTH_HEADER, AuthPolicy};
pub use context::{ANONYMOUS_CLIENT, RequestContext};
