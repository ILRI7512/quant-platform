//! Generated Rust bindings for the Quant Platform protobuf contracts.
//!
//! The `.proto` files under `proto/` are the single source of truth for every
//! cross-language message. This crate only re-exports what `build.rs`
//! generated; it contains no hand-written protocol logic, so there is exactly
//! one definition of each message for Rust, Python and TypeScript alike.


// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

#![deny(missing_docs)]

/// Major version of the wire protocol implemented by this build.
pub const PROTOCOL_MAJOR: u32 = 1;
/// Minor version of the wire protocol implemented by this build.
pub const PROTOCOL_MINOR: u32 = 0;

/// Protocol package `quant.v1`.
pub mod v1 {
    /// Shared primitives (`quant.v1.common`).
    pub mod common {
        #![allow(missing_docs)]
        tonic::include_proto!("quant.v1.common");
    }

    /// Control-plane services (`quant.v1.system`).
    pub mod system {
        #![allow(missing_docs)]
        tonic::include_proto!("quant.v1.system");
    }

    /// WebSocket event protocol (`quant.v1.events`).
    pub mod events {
        #![allow(missing_docs)]
        tonic::include_proto!("quant.v1.events");
    }
}

/// Re-export so dependents can encode/decode without adding their own `prost`.
pub use prost;
/// Re-export of the protobuf well-known types used by the generated code.
pub use prost_types;
/// Re-export so dependents can build clients/servers without version skew.
pub use tonic;
