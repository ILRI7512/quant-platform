//! `SystemService` over gRPC.
//!
//! Thin by construction: every method follows the same four steps — read the
//! request, build a [`RequestContext`], call the use case, translate the
//! answer. No rule is decided here, so a bug in this file can only ever be a
//! translation bug.

use std::pin::Pin;
use std::sync::Arc;
use std::time::Duration;

use futures_core::Stream;
use quant_engine::error::{BuildInfo, EngineError};
use quant_engine_api::EngineApp;
use quant_engine_api::context::RequestContext;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::system as pb_system;
use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;
use tonic::{Request, Response, Status};
use tracing::instrument;

use crate::conversion;
use crate::grpc::status::to_status_with_id;

/// Bounds for `StreamHealth`, mirroring the documented clamps.
const MAX_STREAM_EVENTS_CEILING: u32 = 1000;
const DEFAULT_STREAM_EVENTS: u32 = 1;
const MIN_INTERVAL_MS: u32 = 10;
const MAX_INTERVAL_MS: u32 = 60_000;
const DEFAULT_INTERVAL_MS: u32 = 1_000;

/// Buffer of the outbound channel of a health stream.
const STREAM_CHANNEL_CAPACITY: usize = 8;

/// Identity recorded for a read-only call that did not declare one.
use quant_engine_api::context::ANONYMOUS_CLIENT;

/// `SystemService` implementation backed by [`EngineApp`].
pub struct SystemGrpcService {
    app: EngineApp,
    build: BuildInfo,
    started_at: time::OffsetDateTime,
}

impl SystemGrpcService {
    /// Builds the adapter around an application instance.
    #[must_use]
    pub fn new(app: EngineApp) -> Self {
        let build = app.system().describe().clone();
        Self {
            app,
            build,
            started_at: time::OffsetDateTime::now_utc(),
        }
    }

    /// Records the correlation id on the current span so that every log line
    /// emitted while handling this request can be grepped by it.
    fn record_request_id(&self, request_id: Option<&str>) {
        tracing::Span::current().record("request_id", request_id.unwrap_or("-"));
    }

    /// Publishes an audit record for one RPC onto the log channel.
    ///
    /// The push channel is the only place a running client can watch what the
    /// server is doing without polling, so an operation that is not announced
    /// here is invisible in the UI. The message carries the request id and, on
    /// failure, the platform error code — never the payload, which may hold
    /// account data.
    fn audit(&self, context: &RequestContext, method: &str, outcome: AuditOutcome) {
        let message = match outcome {
            AuditOutcome::Ok => format!("{method} succeeded"),
            AuditOutcome::Failed { code, reason } => {
                format!("{method} failed with code {code}: {reason}")
            }
        };
        let level = match outcome {
            AuditOutcome::Ok => "info",
            AuditOutcome::Failed { .. } => "warn",
        };
        self.app.events().log(context, level, "rpc", &message);
    }
}

/// Builds the context used for an audit record.
///
/// A read-only call may arrive without an identity, and an audit record still
/// has to be produced, so the anonymous identity is the fallback rather than a
/// reason to skip logging.
fn audit_context(request_id: Option<String>) -> RequestContext {
    RequestContext::anonymous(request_id)
}

/// Reads the `grpc-timeout` header, if the caller sent one.
///
/// A browser has no protobuf envelope in hand and expresses its budget only
/// this way, so the header must count as a real deadline — not a decoration
/// honoured by one RPC and ignored by the rest.
fn header_deadline<T>(request: &Request<T>) -> Option<Duration> {
    request
        .metadata()
        .get("grpc-timeout")
        .and_then(|value| value.to_str().ok())
        .and_then(parse_grpc_timeout)
        .flatten()
}

/// Attaches the effective deadline to a context and refuses an already-expired
/// request.
///
/// The proto deadline wins when both sources are present: it is the one the
/// caller computed against its own clock, so it survives a hop that rewrites
/// transport headers. Every RPC goes through this function; a method that
/// skipped it would silently serve calls its caller already abandoned.
fn authorize_context(
    context: RequestContext,
    envelope: Option<&pb_common::RequestContext>,
    header: Option<Duration>,
) -> Result<RequestContext, EngineError> {
    let context = context.with_deadline(remaining_deadline(envelope).or(header));
    context.ensure_not_expired()?;
    Ok(context)
}

/// How one RPC ended, for the audit record.
#[derive(Debug, Clone, Copy)]
enum AuditOutcome<'a> {
    /// The call returned a payload.
    Ok,
    /// The call returned an error with a platform code.
    Failed { code: i32, reason: &'a str },
}

/// Parses a gRPC timeout header (`100m`, `2S`, `1H`, `3M`) into a duration.
///
/// Returns `None` for a malformed header, which is treated as "no deadline"
/// rather than a rejection: the transport already rejects truly bad input.
fn parse_grpc_timeout(raw: &str) -> Option<Option<Duration>> {
    let (value, unit) = raw.split_at(raw.len().checked_sub(1)?);
    let amount: u64 = value.parse().ok()?;
    let nanos_per_unit: u64 = match unit {
        "H" => 3_600_000_000_000,
        "M" => 60_000_000_000,
        "S" => 1_000_000_000,
        "m" => 1_000_000,
        "u" => 1_000,
        "n" => 1,
        _ => return None,
    };
    let nanos = amount.saturating_mul(nanos_per_unit);
    Some(Some(Duration::from_nanos(nanos)))
}

/// Reads the correlation id from the incoming metadata.
///
/// Accepted sources, in priority order: `x-request-id` (the platform header)
/// and `request-id` (the conventional fallback).
fn request_id_from_metadata<T>(request: &Request<T>) -> Option<String> {
    let metadata = request.metadata();
    for key in ["x-request-id", "request-id"] {
        if let Some(value) = metadata.get(key).and_then(|v| v.to_str().ok()) {
            if !value.trim().is_empty() {
                return Some(value.to_owned());
            }
        }
    }
    None
}

/// Clamps `max_events` to the documented range.
fn clamp_events(requested: u32) -> u32 {
    if requested == 0 {
        DEFAULT_STREAM_EVENTS
    } else {
        requested.min(MAX_STREAM_EVENTS_CEILING)
    }
}

/// Clamps `interval_ms` to the documented range.
fn clamp_interval(requested: u32) -> u32 {
    if requested == 0 {
        DEFAULT_INTERVAL_MS
    } else {
        requested.clamp(MIN_INTERVAL_MS, MAX_INTERVAL_MS)
    }
}

/// The generated server trait.
#[tonic::async_trait]
impl pb_system::system_service_server::SystemService for SystemGrpcService {
    #[instrument(skip(self, request), fields(request_id = tracing::field::Empty))]
    async fn get_version(
        &self,
        request: Request<pb_system::GetVersionRequest>,
    ) -> Result<Response<pb_system::GetVersionResponse>, Status> {
        let request_id = request_id_from_metadata(&request);
        self.record_request_id(request_id.as_deref());

        let context = match authorize_context(
            audit_context(request_id.clone()),
            None,
            header_deadline(&request),
        ) {
            Ok(context) => context,
            Err(error) => {
                let reason = error.to_string();
                self.audit(
                    &audit_context(request_id),
                    "GetVersion",
                    AuditOutcome::Failed {
                        code: error.error_code(),
                        reason: &reason,
                    },
                );
                return Err(to_status_with_id(&error, ""));
            }
        };
        self.audit(&context, "GetVersion", AuditOutcome::Ok);

        Ok(Response::new(pb_system::GetVersionResponse {
            server: Some(conversion::server_info(&self.build, self.started_at)),
        }))
    }

    #[instrument(skip(self, request), fields(request_id = tracing::field::Empty))]
    async fn negotiate(
        &self,
        request: Request<pb_system::NegotiateRequest>,
    ) -> Result<Response<pb_system::NegotiateResponse>, Status> {
        let request_id = request_id_from_metadata(&request);
        self.record_request_id(request_id.as_deref());

        let header_deadline = header_deadline(&request);

        let inner = request.into_inner();
        let context = RequestContext::new(request_id, inner.client.clone())
            .map_err(|error| to_status_with_id(&error, ""))?;
        // The proto deadline wins when both are present: it is the one the
        // caller computed against its own clock.
        let context = match authorize_context(context, inner.context.as_ref(), header_deadline) {
            Ok(context) => context,
            Err(error) => return Err(to_status_with_id(&error, "")),
        };

        // A request that omits the version field is malformed, not
        // incompatible: without this check `None` becomes `0.0` and the caller
        // is told "protocol mismatch: client 0.0", which points at the wrong
        // problem and cannot be acted on. `proto3` has no presence for scalar
        // fields, so the nested message is the only signal available.
        let Some(client_protocol) = inner.protocol.as_ref() else {
            let error = quant_engine::error::EngineError::Config(
                "negotiation requires a protocol version".into(),
            );
            let reason = error.to_string();
            self.audit(
                &context,
                "Negotiate",
                AuditOutcome::Failed {
                    code: error.error_code(),
                    reason: &reason,
                },
            );
            return Err(to_status_with_id(&error, &context.request_id));
        };
        let client_revision = conversion::protocol_from_proto(Some(client_protocol));

        match self.app.system().negotiate(&context, client_revision) {
            Ok(negotiation) => {
                self.audit(&context, "Negotiate", AuditOutcome::Ok);
                Ok(Response::new(pb_system::NegotiateResponse {
                    compatible: true,
                    protocol: Some(conversion::protocol_to_proto(negotiation.revision)),
                    error: None,
                    server_time: Some(conversion::now_timestamp()),
                }))
            }
            // A protocol mismatch is a normal answer the client must be able
            // to read, so it travels in the payload. Everything else is a
            // genuinely bad request and becomes a status.
            Err(error) if error.error_code() == 3 => {
                Ok(Response::new(pb_system::NegotiateResponse {
                    compatible: false,
                    protocol: Some(conversion::protocol_to_proto(
                        quant_engine::error::ProtocolRevision::CURRENT,
                    )),
                    error: Some(crate::grpc::status::to_error_detail(
                        &error,
                        &context.request_id,
                    )),
                    server_time: Some(conversion::now_timestamp()),
                }))
            }
            Err(error) => {
                let reason = error.to_string();
                self.audit(
                    &context,
                    "Negotiate",
                    AuditOutcome::Failed {
                        code: error.error_code(),
                        reason: &reason,
                    },
                );
                Err(to_status_with_id(&error, &context.request_id))
            }
        }
    }

    #[instrument(skip(self, request), fields(request_id = tracing::field::Empty))]
    async fn get_health(
        &self,
        request: Request<pb_system::GetHealthRequest>,
    ) -> Result<Response<pb_system::GetHealthResponse>, Status> {
        let request_id = request_id_from_metadata(&request);
        self.record_request_id(request_id.as_deref());

        let context = match authorize_context(
            audit_context(request_id.clone()),
            None,
            header_deadline(&request),
        ) {
            Ok(context) => context,
            Err(error) => return Err(to_status_with_id(&error, "")),
        };
        self.audit(&context, "GetHealth", AuditOutcome::Ok);

        Ok(Response::new(conversion::health_to_proto(
            &self.app.system().health(),
        )))
    }

    #[instrument(skip(self, _request))]
    async fn ping(&self, _request: Request<()>) -> Result<Response<()>, Status> {
        Ok(Response::new(()))
    }

    #[instrument(skip(self, request), fields(request_id = tracing::field::Empty))]
    async fn echo(
        &self,
        request: Request<pb_system::EchoRequest>,
    ) -> Result<Response<pb_system::EchoResponse>, Status> {
        let request_id = request_id_from_metadata(&request);
        self.record_request_id(request_id.as_deref());

        let header_deadline = header_deadline(&request);
        let inner = request.into_inner();
        let declared_id = Some(inner.context.clone().unwrap_or_default().request_id)
            .filter(|value| !value.trim().is_empty())
            .or(request_id);

        let client = inner
            .context
            .as_ref()
            .map(|context| context.client.clone())
            .unwrap_or_default();

        let context = RequestContext::new(declared_id, client)
            .map_err(|error| to_status_with_id(&error, ""))?;
        let context = match authorize_context(context, inner.context.as_ref(), header_deadline) {
            Ok(context) => context,
            Err(error) => return Err(to_status_with_id(&error, "")),
        };

        let echoed = self
            .app
            .system()
            .echo(&context, inner.payload)
            .map_err(|error| to_status_with_id(&error, &context.request_id))?;

        Ok(Response::new(pb_system::EchoResponse {
            payload: echoed.payload,
            request_id: echoed.request_id,
            processing_micros: echoed.processing_micros,
            server_version: echoed.server_version,
        }))
    }

    type StreamHealthStream =
        Pin<Box<dyn Stream<Item = Result<pb_system::HealthEvent, Status>> + Send + 'static>>;

    #[instrument(skip(self, request), fields(request_id = tracing::field::Empty))]
    async fn stream_health(
        &self,
        request: Request<pb_system::StreamHealthRequest>,
    ) -> Result<Response<Self::StreamHealthStream>, Status> {
        let request_id = request_id_from_metadata(&request);
        self.record_request_id(request_id.as_deref());

        let header_deadline = header_deadline(&request);
        let inner = request.into_inner();
        // A read-only stream has no audit obligation, so an omitted identity is
        // not an error here: it falls back to a well-known anonymous label
        // rather than rejecting a legitimate observer. Mutating calls keep the
        // strict rule that `RequestContext::new` enforces.
        let client = inner
            .context
            .as_ref()
            .map(|context| context.client.clone())
            .filter(|value| !value.trim().is_empty())
            .unwrap_or_else(|| ANONYMOUS_CLIENT.to_owned());

        let context = RequestContext::new(request_id, client)
            .map_err(|error| to_status_with_id(&error, ""))?;
        // A stream honours the deadline too: a caller that gave up must not
        // keep a producer task alive behind it.
        let context = match authorize_context(context, inner.context.as_ref(), header_deadline) {
            Ok(context) => context,
            Err(error) => return Err(to_status_with_id(&error, "")),
        };

        let total = clamp_events(inner.max_events);
        let interval = Duration::from_millis(u64::from(clamp_interval(inner.interval_ms)));

        let (tx, rx) = mpsc::channel(STREAM_CHANNEL_CAPACITY);
        let app = self.app.clone();
        let stream_request_id = context.request_id.clone();

        tokio::spawn(async move {
            for sequence in 1..=total {
                let snapshot = app.system().health();
                let event = pb_system::HealthEvent {
                    status: conversion::health_status_to_proto(snapshot.overall()),
                    components: conversion::components_to_proto(&snapshot),
                    observed_at: Some(conversion::now_timestamp()),
                    sequence: u64::from(sequence),
                };

                // A send error means the client is gone: stop producing rather
                // than filling a channel nobody reads.
                if tx.send(Ok(event)).await.is_err() {
                    tracing::debug!(request_id = %stream_request_id, "health stream closed by client");
                    return;
                }

                if sequence < total {
                    tokio::time::sleep(interval).await;
                }
            }
        });

        Ok(Response::new(Box::pin(ReceiverStream::new(rx))))
    }
}

/// Deadline carried inside `RequestContext` proto, if any.
fn remaining_deadline(context: Option<&pb_common::RequestContext>) -> Option<Duration> {
    let deadline_ms = context?.deadline_unix_ms;
    if deadline_ms <= 0 {
        return None;
    }
    let now_ms = u64::try_from(
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0),
    )
    .unwrap_or(0);
    let now_ms = i64::try_from(now_ms).unwrap_or(i64::MAX);
    let remaining_ms = deadline_ms.saturating_sub(now_ms);
    Some(Duration::from_millis(
        u64::try_from(remaining_ms).unwrap_or(0),
    ))
}

/// Convenience alias matching the generated trait name.
pub type SystemServiceAdapter = SystemGrpcService;

/// Keeps the `Arc` import meaningful for downstream users of this module.
pub type SharedApp = Arc<EngineApp>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn grpc_timeout_units_are_parsed() {
        assert_eq!(
            parse_grpc_timeout("100m"),
            Some(Some(Duration::from_millis(100)))
        );
        assert_eq!(parse_grpc_timeout("2S"), Some(Some(Duration::from_secs(2))));
        assert_eq!(
            parse_grpc_timeout("5H"),
            Some(Some(Duration::from_secs(18_000)))
        );
        assert_eq!(
            parse_grpc_timeout("7n"),
            Some(Some(Duration::from_nanos(7)))
        );
    }

    #[test]
    fn malformed_grpc_timeout_is_ignored() {
        assert_eq!(parse_grpc_timeout("abc"), None);
        assert_eq!(parse_grpc_timeout("10X"), None);
        assert_eq!(parse_grpc_timeout(""), None);
    }

    #[test]
    fn event_count_is_clamped() {
        assert_eq!(clamp_events(0), DEFAULT_STREAM_EVENTS);
        assert_eq!(clamp_events(3), 3);
        assert_eq!(clamp_events(u32::MAX), MAX_STREAM_EVENTS_CEILING);
    }

    #[test]
    fn interval_is_clamped() {
        assert_eq!(clamp_interval(0), DEFAULT_INTERVAL_MS);
        assert_eq!(clamp_interval(1), MIN_INTERVAL_MS);
        assert_eq!(clamp_interval(5_000), 5_000);
        assert_eq!(clamp_interval(u32::MAX), MAX_INTERVAL_MS);
    }

    #[test]
    fn request_id_header_is_read() {
        let mut request = Request::new(());
        request
            .metadata_mut()
            .insert("x-request-id", "abc".parse().expect("valid metadata"));
        assert_eq!(request_id_from_metadata(&request).as_deref(), Some("abc"));
    }

    #[test]
    fn platform_request_id_wins_over_the_generic_header() {
        let mut request = Request::new(());
        let metadata = request.metadata_mut();
        metadata.insert("request-id", "generic".parse().expect("valid"));
        metadata.insert("x-request-id", "platform".parse().expect("valid"));
        assert_eq!(
            request_id_from_metadata(&request).as_deref(),
            Some("platform")
        );
    }

    #[test]
    fn missing_request_id_is_none() {
        let request = Request::new(());
        assert!(request_id_from_metadata(&request).is_none());
    }
}
