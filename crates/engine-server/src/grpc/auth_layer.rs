//! Authentication as a tower layer in front of the gRPC router.
//!
//! Why a layer and not a tonic interceptor: an interceptor receives only
//! metadata and extensions, never the request path, so it cannot see which
//! method is being called (`tonic-0.14.5/src/service/interceptor.rs`). Method
//! exemptions are part of the contract — `Ping` must answer a load balancer
//! that holds no credential — so the check has to run somewhere the path is
//! still visible. A `Layer<Routes>` sees the original
//! `/quant.v1.system.SystemService/GetHealth` URI.
//!
//! It must sit *outside* [`tonic_web::GrpcWebLayer`]: the gRPC-Web layer
//! rewrites `content-type` and body framing but preserves the URI, so the
//! outermost position is the one that works for both native gRPC and
//! gRPC-Web with a single check.
//!
//! The decision itself is not made here. This module reads the credential out
//! of the headers and asks [`AuthPolicy`], which is shared with the WebSocket
//! handshake so the two transports cannot drift.

use std::future::Future;
use std::pin::Pin;
use std::task::{Context, Poll};

use http::{Request, Response};
use quant_engine::error::EngineError;
use quant_engine_api::auth::{AUTH_HEADER, AuthPolicy};
use tonic::Status;
use tonic::body::Body;
use tower::{Layer, Service};
use tracing::debug;

use crate::grpc::status::to_status;

/// Header a browser may use instead of [`AUTH_HEADER`].
///
/// `authorization` is accepted because a reverse proxy or a browser extension
/// may normalise `x-quant-token` into it, and refusing the standard spelling
/// would produce an authentication failure that looks like a wrong password.
const AUTHORIZATION_HEADER: &str = "authorization";

/// Boxed service error, matching the shape tonic's server stack accepts.
///
/// `tonic::BoxError` is private, so the same alias is spelled out here.
pub type BoxError = Box<dyn std::error::Error + Send + Sync>;

/// Builds [`AuthService`]s.
#[derive(Clone)]
pub struct AuthLayer {
    policy: AuthPolicy,
}

impl AuthLayer {
    /// Wraps the shared policy in a layer.
    #[must_use]
    pub fn new(policy: AuthPolicy) -> Self {
        Self { policy }
    }
}

impl<S> Layer<S> for AuthLayer {
    type Service = AuthService<S>;

    fn layer(&self, inner: S) -> Self::Service {
        AuthService {
            inner,
            policy: self.policy.clone(),
        }
    }
}

/// Refuses a request whose credential does not satisfy the policy.
#[derive(Clone)]
pub struct AuthService<S> {
    inner: S,
    policy: AuthPolicy,
}

impl<S> AuthService<S> {
    /// The policy this layer enforces, for tests and diagnostics.
    #[must_use]
    pub fn policy(&self) -> &AuthPolicy {
        &self.policy
    }
}

impl<S, B, RB> Service<Request<B>> for AuthService<S>
where
    S: Service<Request<B>, Response = Response<RB>> + Clone + Send + 'static,
    S::Future: Send,
    S::Error: Into<BoxError>,
    B: Send + 'static,
    RB: http_body::Body<Data = bytes::Bytes> + Send + 'static,
    RB::Error: Into<BoxError>,
{
    // The body type is erased to `tonic::body::Body`: the refusal branch has no
    // inner response to hand back, and a boxed body is the only way both
    // branches can share one return type. `tonic` erases the same way.
    type Response = Response<Body>;
    type Error = BoxError;
    // Boxed rather than a bespoke enum: the admitted branch holds an inner
    // future and the refused branch holds a ready response, and boxing is the
    // only way to erase that difference without an `Unpin` bound the inner
    // service does not promise.
    type Future = Pin<Box<dyn Future<Output = Result<Response<Body>, BoxError>> + Send>>;

    fn poll_ready(&mut self, cx: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        // Readiness is passed through unchanged: the gate is decided per call,
        // not per connection, so a not-ready inner service must still be able
        // to report itself rather than be masked by this layer.
        self.inner.poll_ready(cx).map_err(Into::into)
    }

    fn call(&mut self, request: Request<B>) -> Self::Future {
        // `Routes` is not `Sync`, so the inner service is taken out and the
        // clone is left in place. This is the documented `tower` recipe for a
        // `poll_ready`/`call` pair behind a `&mut self`.
        let clone = self.inner.clone();
        let mut inner = std::mem::replace(&mut self.inner, clone);

        let method = request.uri().path().to_owned();
        let presented = credential(&request);

        match self.policy.authorize(&method, presented.as_deref()) {
            Ok(admitted) => {
                debug!(%method, ?admitted, "call admitted");
                Box::pin(async move {
                    match inner.call(request).await {
                        Ok(response) => {
                            let (parts, body) = response.into_parts();
                            // `Body::new` returns the body unchanged when it is
                            // already a `tonic::body::Body`, so this is free in
                            // the common path.
                            Ok(Response::from_parts(parts, Body::new(body)))
                        }
                        // An inner failure becomes a gRPC status, never a
                        // transport-level error: the client must see a code.
                        Err(error) => Ok(Status::from_error(error.into()).into_http()),
                    }
                })
            }
            Err(error) => {
                // The reason is logged, the response says only "unauthenticated":
                // telling a caller whether the token was missing or wrong is a
                // free oracle for guessing it.
                debug!(%method, reason = %error, "call refused");
                let response = refusal(&error);
                Box::pin(async move { Ok(response) })
            }
        }
    }
}

/// Reads the credential out of either accepted header.
fn credential<B>(request: &Request<B>) -> Option<String> {
    request
        .headers()
        .get(AUTH_HEADER)
        .or_else(|| request.headers().get(AUTHORIZATION_HEADER))
        .and_then(|value| value.to_str().ok())
        // A browser may send `Authorization: Bearer <token>`; the scheme is
        // metadata, not part of the secret.
        .map(|value| value.strip_prefix("Bearer ").unwrap_or(value))
        .map(str::to_owned)
}

/// Builds the gRPC error response for a refusal.
///
/// `Status::into_http` writes `grpc-status`, `grpc-message` and the structured
/// `grpc-status-details-bin`, which is the same shape tonic itself returns from
/// a failing handler. A trailer-only gRPC-Web response is legal and what a
/// browser client reads, so no separate encoding path is needed here.
fn refusal(error: &EngineError) -> Response<Body> {
    to_status(error).into_http()
}

/// Convenience for the server builder: applies the layer to `Routes`.
#[must_use]
pub fn layer(policy: AuthPolicy) -> AuthLayer {
    AuthLayer::new(policy)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::convert::Infallible;

    use http::HeaderValue;
    use http_body_util::BodyExt as _;
    use tower::service_fn;

    const METHOD: &str = "/quant.v1.system.SystemService/GetHealth";
    const PING: &str = "/quant.v1.system.SystemService/Ping";
    const TOKEN: &str = "a-token-long-enough";

    fn policy() -> AuthPolicy {
        AuthPolicy::shared(TOKEN, vec![PING.to_owned()])
    }

    fn request(path: &str, token: Option<&str>) -> Request<Body> {
        let mut builder = Request::builder().uri(path).method("POST");
        if let Some(token) = token {
            builder = builder.header(AUTH_HEADER, HeaderValue::from_str(token).expect("valid"));
        }
        builder.body(Body::empty()).expect("valid request")
    }

    /// A service that echoes success, so "reached the inner service" is
    /// observable rather than inferred.
    fn echo() -> impl Service<
        Request<Body>,
        Response = Response<Body>,
        Error = Infallible,
        Future = impl Future<Output = Result<Response<Body>, Infallible>> + Send,
    > + Clone {
        service_fn(|_: Request<Body>| async {
            let mut response = Response::new(Body::empty());
            response
                .headers_mut()
                .insert("x-reached-inner", HeaderValue::from_static("yes"));
            Ok::<_, Infallible>(response)
        })
    }

    async fn call(path: &str, token: Option<&str>) -> Response<Body> {
        let mut service = AuthLayer::new(policy()).layer(echo());
        service
            .call(request(path, token))
            .await
            .expect("infallible")
    }

    #[tokio::test]
    async fn a_valid_credential_reaches_the_inner_service() {
        let response = call(METHOD, Some(TOKEN)).await;
        assert_eq!(
            response
                .headers()
                .get("x-reached-inner")
                .map(|v| v.as_bytes()),
            Some(b"yes".as_slice()),
            "a valid call must not be short-circuited"
        );
        assert!(response.headers().get("grpc-status").is_none());
    }

    #[tokio::test]
    async fn a_missing_credential_is_refused_with_unauthenticated() {
        let response = call(METHOD, None).await;
        assert!(response.headers().get("x-reached-inner").is_none());
        assert_eq!(
            response
                .headers()
                .get("grpc-status")
                .and_then(|v| v.to_str().ok()),
            Some("16"),
            "gRPC UNAUTHENTICATED is 16"
        );
    }

    #[tokio::test]
    async fn a_wrong_credential_is_refused() {
        let response = call(METHOD, Some("wrong")).await;
        assert!(response.headers().get("x-reached-inner").is_none());
        assert_eq!(
            response
                .headers()
                .get("grpc-status")
                .and_then(|v| v.to_str().ok()),
            Some("16")
        );
    }

    #[tokio::test]
    async fn an_exempt_method_needs_no_credential() {
        let response = call(PING, None).await;
        assert_eq!(
            response
                .headers()
                .get("x-reached-inner")
                .map(|v| v.as_bytes()),
            Some(b"yes".as_slice()),
            "an exempt method must reach the handler"
        );
    }

    #[tokio::test]
    async fn the_refusal_carries_the_structured_error_detail() {
        let response = call(METHOD, None).await;
        let headers = response.headers().clone();
        let body = response
            .into_body()
            .collect()
            .await
            .expect("body")
            .to_bytes();
        assert!(body.is_empty(), "a refusal has no message body");
        let encoded = headers
            .get("grpc-status-details-bin")
            .and_then(|v| v.to_str().ok())
            .expect("detail must be present");
        assert!(!encoded.is_empty());
    }

    #[tokio::test]
    async fn an_authorization_bearer_header_is_accepted() {
        let request = Request::builder()
            .uri(METHOD)
            .method("POST")
            .header(AUTHORIZATION_HEADER, format!("Bearer {TOKEN}"))
            .body(Body::empty())
            .expect("valid");
        let mut service = AuthLayer::new(policy()).layer(echo());
        let response = service.call(request).await.expect("infallible");
        assert_eq!(
            response
                .headers()
                .get("x-reached-inner")
                .map(|v| v.as_bytes()),
            Some(b"yes".as_slice())
        );
    }

    #[tokio::test]
    async fn an_open_policy_admits_everything() {
        let mut service = AuthLayer::new(AuthPolicy::open()).layer(echo());
        let response = service
            .call(request(METHOD, None))
            .await
            .expect("infallible");
        assert_eq!(
            response
                .headers()
                .get("x-reached-inner")
                .map(|v| v.as_bytes()),
            Some(b"yes".as_slice())
        );
    }
}
