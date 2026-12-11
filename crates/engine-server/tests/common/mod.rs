//! Shared harness that boots the real engine on ephemeral ports.
//!
//! Every integration test uses this so that the suite exercises the actual
//! tonic stack (layers, codec, HTTP/2) and the actual axum WebSocket stack
//! rather than a hand-built mock.

// Each integration-test binary compiles this module separately, so helpers used
// by only one of them look dead to the others.
#![allow(dead_code)]

use std::net::SocketAddr;
use std::time::Duration;

use quant_engine::config::Config;
use quant_engine::error::BuildInfo;
use quant_engine_api::EngineApp;
use quant_engine_server::server::{Serving, bind, serve_on, serve_push_on};
use quant_engine_server::ws::WsState;
use tokio::task::JoinHandle;

/// Test-side session tuning: short idle timeout and heartbeat so a suite can
/// assert liveness and reaping without sleeping for production intervals.
pub const TEST_IDLE_TIMEOUT: Duration = Duration::from_millis(600);
/// Heartbeat used by the tests.
pub const TEST_PING_INTERVAL: Duration = Duration::from_millis(150);

/// A running engine bound to 127.0.0.1 on OS-assigned ports.
pub struct TestEngine {
    /// Address of the gRPC (and gRPC-Web) listener.
    pub addr: SocketAddr,
    /// Address of the WebSocket push channel.
    pub push_addr: SocketAddr,
    /// The application the server is serving, so a test can publish an event
    /// and then assert that a connected client received it.
    pub app: EngineApp,
    grpc: JoinHandle<()>,
    push: JoinHandle<()>,
    /// Kept so a test can drive the shutdown sequence the same way `main` does.
    push_state: WsState,
    /// Kept alive on purpose: dropping it closes the watch channel, which the
    /// accept loop reads as "stop". A test that let it drop would lose the
    /// push listener it is about to exercise.
    push_stop: tokio::sync::watch::Sender<bool>,
}

impl TestEngine {
    /// Boots the engine and returns once both listeners are accepting.
    pub async fn start() -> Self {
        let config = Config::from_toml_str(include_str!("../../../../config/test.toml"))
            .expect("config/test.toml must parse");
        Self::start_with(config).await
    }

    /// Boots the engine with an explicit configuration.
    pub async fn start_with(config: Config) -> Self {
        Self::start_with_policy(config, None).await
    }

    /// Boots the engine with an explicit configuration and authentication.
    ///
    /// The policy is passed in rather than read from the environment: `std::env`
    /// is process-wide, so two tests that each set a token variable would race
    /// on parallel threads, and `set_var` is `unsafe` in edition 2024 for
    /// exactly that reason. Injecting the policy keeps the test honest without
    /// weakening the production path, which still reads only from the
    /// environment.
    pub async fn start_with_policy(
        config: Config,
        policy: Option<quant_engine_api::auth::AuthPolicy>,
    ) -> Self {
        Self::start_with_policy_and_gate(config, policy, None).await
    }

    /// Boots the engine with an explicit configuration and a test-only
    /// recovery gate.
    pub async fn start_with_recovery_gate(
        config: Config,
        gate: std::sync::Arc<quant_engine_server::ws::session::RecoveryGate>,
    ) -> Self {
        Self::start_with_policy_and_gate(config, None, Some(gate)).await
    }

    async fn start_with_policy_and_gate(
        config: Config,
        policy: Option<quant_engine_api::auth::AuthPolicy>,
        gate: Option<std::sync::Arc<quant_engine_server::ws::session::RecoveryGate>>,
    ) -> Self {
        let app = EngineApp::new(BuildInfo::current());
        // Test configurations never enable TLS, so loading material is a no-op
        // here; the `expect` documents that a failure would be a test bug, not
        // an environment problem.
        let mut serving =
            Serving::from_config(&config, app).expect("test configuration must load TLS state");

        if let Some(policy) = policy {
            serving.auth = policy;
        }

        // Tests want to observe heartbeat and reaping quickly; production
        // values stay in the configuration file.
        serving.session.idle_timeout = TEST_IDLE_TIMEOUT;
        serving.session.ping_interval = TEST_PING_INTERVAL;
        serving.session.recovery_gate = gate;

        // Port 0, not the configured port: tests run in parallel and the same
        // configured port would collide between them.
        let listener = bind(SocketAddr::from(([127, 0, 0, 1], 0)))
            .await
            .expect("ephemeral bind must succeed");
        let addr = listener
            .local_addr()
            .expect("local_addr is always available");

        let push_listener = bind(SocketAddr::from(([127, 0, 0, 1], 0)))
            .await
            .expect("ephemeral bind must succeed");
        let push_addr = push_listener
            .local_addr()
            .expect("local_addr is always available");

        let push_handle = serve_push_on(push_listener, serving.clone())
            .await
            .expect("push channel must start");

        let grpc_serving = serving.clone();
        let grpc = tokio::spawn(async move {
            // Serving fails only when the listener dies; that ends the test
            // process anyway, so the error is intentionally dropped instead of
            // masking the real assertion failure.
            let _ = serve_on(listener, grpc_serving).await;
        });

        let (push, push_state, push_stop) = push_handle.into_parts();
        wait_until_accepting(addr, &push_addr).await;
        Self {
            addr,
            push_addr,
            app: serving.app.clone(),
            grpc,
            push,
            push_state,
            push_stop,
        }
    }

    /// Tells every live push connection to send `GoingAway` and stop.
    ///
    /// This drives the same two signals `PushHandle::shutdown` sends: the
    /// broadcast that reaches live sessions and the watch that stops the
    /// accept loop. Reaching only the first is what left a signalled engine
    /// accepting connections forever.
    pub fn shutdown_push_channel(&self) {
        self.push_state.shutdown();
        let _ = self.push_stop.send(true);
    }

    /// Endpoint URI for gRPC client construction.
    pub fn endpoint(&self) -> String {
        format!("http://{}", self.addr)
    }

    /// URL of the WebSocket push channel.
    pub fn push_url(&self) -> String {
        format!("ws://{}/ws", self.push_addr)
    }

    /// Handle to the process-wide replay journal.
    ///
    /// Tests need to observe sequence growth without going through a socket:
    /// how many numbers one published event consumes is invisible from a single
    /// connection.
    pub fn journal_handle(&self) -> quant_engine_server::ws::SharedJournal {
        self.push_state.journal().clone()
    }

    /// Handle to the live frame fan-out.
    ///
    /// A test that publishes here reaches connected sessions without touching
    /// the journal. That is the only way to make one session fall behind while
    /// proving the session itself wrote no frame in response.
    pub fn frames_handle(&self) -> std::sync::Arc<quant_engine_server::ws::FrameBus> {
        self.push_state.frames()
    }
}

impl Drop for TestEngine {
    fn drop(&mut self) {
        self.grpc.abort();
        self.push.abort();
    }
}

/// Polls both ports until they answer a TCP connect, so tests never race an
/// accept loop.
async fn wait_until_accepting(grpc: SocketAddr, push: &SocketAddr) {
    for _ in 0..200 {
        let grpc_ready = tokio::net::TcpStream::connect(grpc).await.is_ok();
        let push_ready = tokio::net::TcpStream::connect(push).await.is_ok();
        if grpc_ready && push_ready {
            return;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    panic!("engine did not start listening on {grpc} / {push} within 2s");
}
