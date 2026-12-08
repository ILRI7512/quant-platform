//! gRPC adapter: protobuf in, `EngineApp` calls out.
//!
//! This is the *only* place where a tonic type is allowed to meet business
//! logic. The service implements the generated trait, translates the request
//! into plain values, delegates to [`quant_engine_api::EngineApp`], and
//! translates the answer back. Swapping tonic for another gRPC stack means
//! rewriting this directory and nothing else.

pub mod auth_layer;
pub mod service;
pub mod status;

pub use auth_layer::{AuthLayer, AuthService};
pub use service::{SystemGrpcService, SystemServiceAdapter};
pub use status::to_status;
