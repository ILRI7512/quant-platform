//! Control-plane transport for the Quant Platform core engine.
//!
//! Three layers, each replaceable on its own:
//!
//! * [`quant_engine_api`] holds the use cases. It knows nothing about
//!   sockets, protobuf or tonic.
//! * [`grpc`] adapts those use cases to the generated `quant.v1` services and
//!   maps domain errors onto transport statuses.
//! * [`ws`] exposes the same vocabulary over a WebSocket for server-initiated
//!   push (live quotes, order state, logs, events), which gRPC-Web cannot do.
//!
//! [`server`] wires the two transports to their listeners. Swapping tonic for
//! another gRPC stack replaces [`grpc`] only; the use cases and their tests
//! stay untouched.

// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]
#![deny(missing_docs)]

pub mod conversion;
pub mod grpc;
pub mod protocol;
pub mod runtime;
pub mod server;
pub mod tls;
pub mod workers;
pub mod ws;
