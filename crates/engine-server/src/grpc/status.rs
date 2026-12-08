//! Mapping from domain errors to gRPC statuses.
//!
//! Two rules, both deliberate:
//!
//! * the status code follows the transport's own taxonomy (`INVALID_ARGUMENT`,
//!   `UNAVAILABLE`, ...) because that is what a generic gRPC client switches
//!   on;
//! * the structured `ErrorDetail` rides along in `grpc-status-details-bin` so
//!   a Quant client can still read the platform error code, the correlation id
//!   and any metadata.
//!
//! One mapping table, one place to change when a variant is added.

use quant_engine::error::EngineError;
use quant_proto::v1::common as pb_common;
use tonic::{Code, Status};

/// Builds the wire `ErrorDetail` for a domain error.
#[must_use]
pub fn to_error_detail(error: &EngineError, request_id: &str) -> pb_common::ErrorDetail {
    pb_common::ErrorDetail {
        code: error.error_code(),
        message: error.to_string(),
        request_id: request_id.to_owned(),
        metadata: Default::default(),
    }
}

/// Maps a domain error onto a `Status` carrying its structured detail.
#[must_use]
pub fn to_status(error: &EngineError) -> Status {
    to_status_with_id(error, "")
}

/// Maps a domain error onto a `Status`, attaching the correlation id.
#[must_use]
pub fn to_status_with_id(error: &EngineError, request_id: &str) -> Status {
    // The `ErrorDetail` is encoded with prost directly rather than through a
    // `Status::with_details` helper type, because tonic stores the bytes
    // verbatim and every language expects the same wire format.
    prost::Message::encode_to_vec(&to_error_detail(error, request_id))
        .pipe(|details| Status::with_details(code_for(error), error.to_string(), details.into()))
}

/// Transport status code for a domain error.
#[must_use]
pub fn code_for(error: &EngineError) -> Code {
    match error {
        EngineError::InvalidVersion { .. } | EngineError::Config(_) => Code::InvalidArgument,
        EngineError::NotFound { .. } => Code::NotFound,
        EngineError::ProtocolMismatch { .. } => Code::FailedPrecondition,
        EngineError::Forbidden { .. } => Code::PermissionDenied,
        // Missing or wrong credentials: `UNAUTHENTICATED` means "who are you?",
        // while `Forbidden`/`PERMISSION_DENIED` means "I know you, and no".
        EngineError::Unauthenticated { .. } => Code::Unauthenticated,
        EngineError::ComponentUnavailable { .. } => Code::Unavailable,
        EngineError::DeadlineExceeded => Code::DeadlineExceeded,
        EngineError::Internal(_) => Code::Internal,
    }
}

/// Small piping helper so the mapping reads as one expression.
trait Pipe: Sized {
    fn pipe<R>(self, f: impl FnOnce(Self) -> R) -> R {
        f(self)
    }
}

impl<T> Pipe for T {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_variant_maps_to_a_distinct_status() {
        let samples = [
            (EngineError::Config("x".into()), Code::InvalidArgument),
            (
                EngineError::NotFound {
                    entity: "session",
                    id: "s1".into(),
                },
                Code::NotFound,
            ),
            (
                EngineError::ProtocolMismatch {
                    client_major: 2,
                    client_minor: 0,
                    server_major: 1,
                    server_minor: 0,
                },
                Code::FailedPrecondition,
            ),
            (
                EngineError::Forbidden {
                    operation: "withdraw",
                    reason: "read-only".into(),
                },
                Code::PermissionDenied,
            ),
            (
                EngineError::ComponentUnavailable {
                    component: "db".into(),
                    detail: "down".into(),
                },
                Code::Unavailable,
            ),
            (EngineError::DeadlineExceeded, Code::DeadlineExceeded),
            (
                EngineError::Unauthenticated {
                    reason: "missing credential",
                },
                Code::Unauthenticated,
            ),
            (EngineError::Internal("boom".into()), Code::Internal),
        ];

        for (error, expected) in samples {
            assert_eq!(code_for(&error), expected, "wrong code for {error:?}");
        }
    }

    /// The platform `ErrorCode` and the gRPC status are two different numeric
    /// spaces, and a client that conflates them reads the wrong error.
    ///
    /// `RISK_REJECTED` is `6` on the platform and `ALREADY_EXISTS` in gRPC —
    /// the same integer meaning two unrelated things. This test pins the
    /// property that makes the distinction usable: the numeric platform code
    /// never travels as the status code, it travels inside `ErrorDetail`.
    #[test]
    fn the_platform_code_never_travels_as_the_status_number() {
        let cases = [
            EngineError::Config("bad input".into()),
            EngineError::NotFound {
                entity: "session",
                id: "s1".into(),
            },
            EngineError::Forbidden {
                operation: "withdraw",
                reason: "read-only".into(),
            },
            EngineError::ComponentUnavailable {
                component: "db".into(),
                detail: "down".into(),
            },
            EngineError::Unauthenticated {
                reason: "missing credential",
            },
            EngineError::DeadlineExceeded,
            EngineError::Internal("boom".into()),
        ];

        for error in cases {
            let status = to_status(&error);
            let detail = <pb_common::ErrorDetail as prost::Message>::decode(status.details())
                .expect("details must decode");

            // The platform code survives on the wire...
            assert_eq!(
                detail.code,
                error.error_code(),
                "the detail must carry the platform code for {error:?}"
            );

            // ...but no client may read it off the status number. `6` is the
            // one value where both spaces have a defined meaning and they
            // disagree, so it must never be emitted as a status code here.
            assert_ne!(
                status.code() as i32,
                6,
                "ALREADY_EXISTS must not stand in for RISK_REJECTED: {error:?}"
            );
            assert_ne!(
                status.code() as i32,
                error.error_code(),
                "the status number must not be the platform code: {error:?}"
            );
        }
    }

    #[test]
    fn status_carries_decodable_detail_with_request_id() {
        let error = EngineError::Config("bad input".into());
        let status = to_status_with_id(&error, "req-42");

        let detail = <pb_common::ErrorDetail as prost::Message>::decode(status.details())
            .expect("details must decode");
        assert_eq!(detail.code, 1);
        assert_eq!(detail.request_id, "req-42");
        // The human message is the domain `Display`, which carries its own
        // category prefix; the machine-readable part is `code`.
        assert!(
            detail.message.contains("bad input"),
            "detail must keep the cause, got {:?}",
            detail.message
        );
    }

    #[test]
    fn message_is_preserved_for_humans() {
        let error = EngineError::NotFound {
            entity: "order",
            id: "o-9".into(),
        };
        let status = to_status(&error);
        assert!(status.message().contains("o-9"));
    }
}
