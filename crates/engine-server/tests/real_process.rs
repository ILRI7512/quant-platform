// Tests assert with `unwrap`/`expect`/`panic!` on purpose: a failing check
// must abort the test, and the panic message is the report.
#![cfg_attr(test, allow(clippy::unwrap_used, clippy::expect_used, clippy::panic))]

//! Real-process acceptance: the engine is a genuine child process.
//!
//! The in-process harness (`common::TestEngine`) binds ephemeral listeners
//! inside the test runtime, which proves interface behaviour but not
//! deployment behaviour: it cannot show that the shipped binary binds both
//! listeners, that a hard kill releases them, that a restart starts a fresh
//! sequence space, or that a shutdown actually terminates the process.
//!
//! Every test here therefore spawns `target/.../quant-engine` with a generated
//! configuration, talks to it over real TCP sockets, and observes the process
//! lifecycle. Nothing is mocked: a failure here means the artefact itself is
//! broken, not that a stub disagrees with another stub.

use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use prost::Message;
use quant_proto::v1::common as pb_common;
use quant_proto::v1::events as pb_events;
use quant_proto::v1::system as pb_system;
use quant_proto::v1::system::system_service_client::SystemServiceClient;
use tokio_tungstenite::tungstenite::Message as WsMessage;

/// How long a freshly spawned engine may take to bind both listeners.
const READY_TIMEOUT: Duration = Duration::from_secs(30);

/// How long a listener is given to disappear after a hard kill.
const RELEASE_TIMEOUT: Duration = Duration::from_secs(15);

/// How long a signalled engine may take to exit on its own.
#[cfg(unix)]
const GRACEFUL_TIMEOUT: Duration = Duration::from_secs(20);

/// Client identity used by every call in this file.
const CLIENT: &str = "real-process-test/1.0";

// ---------------------------------------------------------------------------
// Process harness
// ---------------------------------------------------------------------------

/// The engine binary cargo just built for this test target.
fn engine_binary() -> PathBuf {
    PathBuf::from(env!("CARGO_BIN_EXE_quant-engine"))
}

/// Reserves two distinct ephemeral ports by binding both at once.
///
/// Binding them together is what makes the pair distinct: two sequential
/// `bind(0)` calls can hand out the same port once the first listener is
/// dropped, which the configuration validator then rejects.
fn distinct_free_ports() -> (u16, u16) {
    loop {
        let first = std::net::TcpListener::bind(("127.0.0.1", 0))
            .expect("an ephemeral port must be available");
        let second = std::net::TcpListener::bind(("127.0.0.1", 0))
            .expect("a second ephemeral port must be available");
        let grpc = first
            .local_addr()
            .expect("bound listener has an address")
            .port();
        let push = second
            .local_addr()
            .expect("bound listener has an address")
            .port();
        if grpc != push {
            return (grpc, push);
        }
    }
}

/// Renders a configuration file for a process that binds `grpc` and `push`.
fn config_toml(grpc: u16, push: u16) -> String {
    format!(
        "\
mode = \"core\"

[server]
host = \"127.0.0.1\"
port = {grpc}
allowed_origins = []
max_message_bytes = 4194304

[websocket]
enabled = true
host = \"127.0.0.1\"
port = {push}
path = \"/ws\"
allowed_origins = []
max_frame_bytes = 4194304
event_buffer = 256
journal_capacity = 512
heartbeat_ms = 5000

[logging]
level = \"info\"
json = false

[safety]
live_trading_enabled = false
read_only_account = true
"
    )
}

/// Returns the last few kilobytes of a log file, for failure messages.
fn tail(path: &Path) -> String {
    let Ok(content) = std::fs::read_to_string(path) else {
        return "<no output captured>".to_owned();
    };
    let start = content.len().saturating_sub(4_000);
    let start = (start..content.len())
        .find(|index| content.is_char_boundary(*index))
        .unwrap_or(content.len());
    content[start..].to_owned()
}

/// A running engine child process plus the addresses it is bound to.
struct EngineProcess {
    child: Child,
    grpc: SocketAddr,
    push: SocketAddr,
    /// Only read from failure paths, which is exactly when it must exist.
    #[allow(dead_code)]
    log: PathBuf,
    _dir: tempfile::TempDir,
}

impl EngineProcess {
    /// Starts an engine on two fresh ports.
    async fn start() -> Self {
        let mut last = String::new();
        // A port can be taken between the probe and the child's bind. Three
        // attempts turn that low-probability race into a non-event instead of
        // a flaky suite.
        for _ in 0..3 {
            let (grpc, push) = distinct_free_ports();
            match Self::spawn(grpc, push).await {
                Ok(process) => return process,
                Err(error) => last = error,
            }
        }
        panic!("the engine never came up on three port pairs; last failure:\n{last}");
    }

    /// Starts an engine on the given ports, retrying until the OS releases
    /// them.
    ///
    /// Used by the restart tests: reusing the pre-restart ports is the point,
    /// because a restart that needs new ports has not released anything.
    async fn start_on(grpc: u16, push: u16) -> Self {
        let mut last = String::new();
        for _ in 0..20 {
            match Self::spawn(grpc, push).await {
                Ok(process) => return process,
                Err(error) => {
                    last = error;
                    tokio::time::sleep(Duration::from_millis(250)).await;
                }
            }
        }
        panic!("the engine never rebound {grpc}/{push} after a restart; last failure:\n{last}");
    }

    /// Spawns the binary and waits until both listeners accept connections.
    async fn spawn(grpc: u16, push: u16) -> Result<Self, String> {
        let dir = tempfile::TempDir::new().map_err(|error| error.to_string())?;
        let config = dir.path().join("engine.toml");
        std::fs::write(&config, config_toml(grpc, push)).map_err(|error| error.to_string())?;

        let log_path = dir.path().join("engine.log");
        let stdout = std::fs::File::create(&log_path).map_err(|error| error.to_string())?;
        let stderr = stdout.try_clone().map_err(|error| error.to_string())?;

        let mut child = Command::new(engine_binary())
            .arg("--config")
            .arg(&config)
            .stdin(Stdio::null())
            .stdout(Stdio::from(stdout))
            .stderr(Stdio::from(stderr))
            .spawn()
            .map_err(|error| format!("failed to spawn {}: {error}", engine_binary().display()))?;

        let grpc_addr = SocketAddr::from(([127, 0, 0, 1], grpc));
        let push_addr = SocketAddr::from(([127, 0, 0, 1], push));

        match wait_until_ready(&mut child, grpc_addr, push_addr, &log_path).await {
            Ok(()) => Ok(Self {
                child,
                grpc: grpc_addr,
                push: push_addr,
                log: log_path,
                _dir: dir,
            }),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                Err(error)
            }
        }
    }

    /// The gRPC endpoint of this process.
    fn endpoint(&self) -> String {
        format!("http://{}", self.grpc)
    }

    /// The push-channel URL of this process.
    fn push_url(&self) -> String {
        format!("ws://{}/ws", self.push)
    }

    /// A connected system-service client.
    async fn system_client(&self) -> SystemServiceClient<tonic::transport::Channel> {
        SystemServiceClient::connect(self.endpoint())
            .await
            .expect("a running engine must accept a gRPC client")
    }

    /// Terminates the process without giving it a chance to clean up.
    ///
    /// This is the `kill -9` of the acceptance checklist: on Unix the child is
    /// SIGKILLed, on Windows it is terminated. Either way no shutdown handler
    /// runs, so the next process starts from nothing.
    fn kill_hard(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }

    /// Waits for the process to exit on its own and returns its status.
    #[cfg(unix)]
    async fn wait_exit(&mut self) -> std::process::ExitStatus {
        let deadline = tokio::time::Instant::now() + GRACEFUL_TIMEOUT;
        loop {
            if let Ok(Some(status)) = self.child.try_wait() {
                return status;
            }
            if tokio::time::Instant::now() >= deadline {
                let _ = self.child.kill();
                let _ = self.child.wait();
                panic!(
                    "the engine did not exit within {GRACEFUL_TIMEOUT:?} of being asked to stop;\n\
                     captured output:\n{}",
                    tail(&self.log)
                );
            }
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
    }
}

impl Drop for EngineProcess {
    fn drop(&mut self) {
        // A panicking test must not leave a daemon behind holding a port.
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// Polls until both listeners accept a TCP connection, or the child exits.
async fn wait_until_ready(
    child: &mut Child,
    grpc: SocketAddr,
    push: SocketAddr,
    log: &Path,
) -> Result<(), String> {
    let deadline = tokio::time::Instant::now() + READY_TIMEOUT;
    loop {
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!(
                "the engine exited with {status} before binding {grpc}/{push};\n\
                 captured output:\n{}",
                tail(log)
            ));
        }
        if tokio::net::TcpStream::connect(grpc).await.is_ok()
            && tokio::net::TcpStream::connect(push).await.is_ok()
        {
            return Ok(());
        }
        if tokio::time::Instant::now() >= deadline {
            return Err(format!(
                "the engine did not bind {grpc}/{push} within {READY_TIMEOUT:?};\n\
                 captured output:\n{}",
                tail(log)
            ));
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
}

// ---------------------------------------------------------------------------
// Push-channel helpers
// ---------------------------------------------------------------------------

/// Connection to the push channel.
type Socket =
    tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>>;

/// Opens a connection to the push channel of a real process.
async fn open_push(process: &EngineProcess) -> Socket {
    let (socket, _response) = tokio_tungstenite::connect_async(process.push_url())
        .await
        .expect("the push channel must accept the connection");
    socket
}

/// Sends one protobuf message as a binary frame.
async fn send(socket: &mut Socket, message: pb_events::ClientMessage) {
    socket
        .send(WsMessage::Binary(message.encode_to_vec().into()))
        .await
        .expect("the frame must be sent");
}

/// Receives the next binary frame, skipping the transport's control frames.
async fn next_binary(socket: &mut Socket) -> Option<pb_events::ServerMessage> {
    loop {
        let frame = tokio::time::timeout(Duration::from_secs(10), socket.next())
            .await
            .expect("the server must answer within 10s")
            .expect("the socket must not fail")
            .expect("the frame must be valid");
        match frame {
            WsMessage::Binary(bytes) => {
                return Some(
                    <pb_events::ServerMessage as Message>::decode(&bytes[..])
                        .expect("every frame must decode"),
                );
            }
            WsMessage::Close(_) => return None,
            _ => continue,
        }
    }
}

/// Opens a session and returns the `Welcome`.
async fn welcome(
    socket: &mut Socket,
    subscribe: &[pb_events::Channel],
    resume_after: u64,
    epoch: &str,
) -> pb_events::Welcome {
    send(
        socket,
        pb_events::ClientMessage {
            request_id: "hello-1".to_owned(),
            body: Some(pb_events::client_message::Body::Hello(pb_events::Hello {
                protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
                client: CLIENT.to_owned(),
                subscribe: subscribe.iter().map(|channel| *channel as i32).collect(),
                resume_after,
                epoch: epoch.to_owned(),
                features: None,
                resume_scope: Vec::new(),
            })),
        },
    )
    .await;

    match next_binary(socket)
        .await
        .expect("a Welcome is required")
        .body
    {
        Some(pb_events::server_message::Body::Welcome(welcome)) => welcome,
        other => panic!("expected a Welcome, got {other:?}"),
    }
}

/// Collects the next `count` log frames, or as many as arrive before the
/// deadline.
async fn collect_logs(
    socket: &mut Socket,
    count: usize,
    within: Duration,
) -> Vec<pb_events::ServerMessage> {
    let deadline = tokio::time::Instant::now() + within;
    let mut found = Vec::new();
    while found.len() < count {
        let remaining = deadline.saturating_duration_since(tokio::time::Instant::now());
        if remaining.is_zero() {
            break;
        }
        match tokio::time::timeout(remaining, next_binary(socket)).await {
            Ok(Some(message)) => {
                if matches!(message.body, Some(pb_events::server_message::Body::Log(_))) {
                    found.push(message);
                }
            }
            Ok(None) | Err(_) => break,
        }
    }
    found
}

/// A correlation context with no deadline.
fn context(request_id: &str) -> pb_common::RequestContext {
    pb_common::RequestContext {
        request_id: request_id.to_owned(),
        client: CLIENT.to_owned(),
        deadline_unix_ms: 0,
        labels: std::collections::HashMap::new(),
    }
}

// ---------------------------------------------------------------------------
// Startup, both transports
// ---------------------------------------------------------------------------

#[tokio::test]
async fn a_real_process_serves_grpc_and_the_push_channel() {
    let process = EngineProcess::start().await;

    let mut client = process.system_client().await;
    let version = client
        .get_version(pb_system::GetVersionRequest {})
        .await
        .expect("GetVersion must succeed against a real process")
        .into_inner();

    let server = version
        .server
        .expect("a versioned server must identify itself");
    let build = server
        .version
        .expect("a build always knows its own version");
    assert!(
        build.major != 0 || build.minor != 0 || build.patch != 0,
        "0.0.0 is what a failed version parse produces, never a real binary"
    );
    assert_eq!(
        server.protocol.expect("the revision is mandatory").major,
        1,
        "the process must advertise the revision it speaks"
    );
    assert!(
        !server.platform.is_empty(),
        "the platform string identifies the binary, not the transport"
    );

    let mut socket = open_push(&process).await;
    let welcome = welcome(&mut socket, &[pb_events::Channel::System], 0, "").await;
    assert!(!welcome.connection_id.is_empty());
    assert!(
        !welcome.epoch.is_empty(),
        "the process must name its sequence space so a client can detect a restart"
    );
    assert_eq!(
        welcome
            .protocol
            .expect("the revision is always echoed")
            .major,
        1
    );
}

#[tokio::test]
async fn the_correlation_id_survives_from_grpc_to_the_push_channel() {
    // The audit trail only works if one id follows a call across the gRPC
    // boundary, the journal and the push channel. This asserts the whole path.
    let process = EngineProcess::start().await;
    let mut socket = open_push(&process).await;
    welcome(&mut socket, &[pb_events::Channel::Log], 0, "").await;

    let request_id = "trace-2f9c1a";
    let mut client = process.system_client().await;
    let mut request = tonic::Request::new(pb_system::GetVersionRequest {});
    request.metadata_mut().insert(
        "x-request-id",
        request_id.parse().expect("a plain token is valid metadata"),
    );

    client
        .get_version(request)
        .await
        .expect("the audited call must succeed");

    let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
    loop {
        let remaining = deadline.saturating_duration_since(tokio::time::Instant::now());
        assert!(
            !remaining.is_zero(),
            "no log record carried the caller's request id {request_id}"
        );
        let Ok(Some(message)) = tokio::time::timeout(remaining, next_binary(&mut socket)).await
        else {
            panic!("the push channel closed or stalled before the audit record arrived");
        };
        if let Some(pb_events::server_message::Body::Log(log)) = message.body {
            if log.request_id == request_id {
                assert_eq!(log.target, "rpc", "the record must name its subsystem");
                assert!(
                    log.message.contains("GetVersion"),
                    "the record must name the operation, got {:?}",
                    log.message
                );
                return;
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Deadlines and error codes
// ---------------------------------------------------------------------------

#[tokio::test]
async fn an_expired_deadline_is_reported_as_deadline_exceeded() {
    let process = EngineProcess::start().await;
    let mut client = process.system_client().await;

    let error = client
        .negotiate(pb_system::NegotiateRequest {
            protocol: Some(pb_common::ProtocolVersion { major: 1, minor: 0 }),
            client: CLIENT.to_owned(),
            // 1 ms after the epoch: already in the past by any clock.
            context: Some(pb_common::RequestContext {
                deadline_unix_ms: 1,
                ..context("deadline-1")
            }),
        })
        .await
        .expect_err("an expired request must not silently succeed");

    assert_eq!(
        error.code(),
        tonic::Code::DeadlineExceeded,
        "an expired request is a deadline failure, not a compatibility answer: {error:?}"
    );
}

#[tokio::test]
async fn a_duplicate_request_produces_an_identical_answer_without_extra_state_change() {
    // M1 has no idempotency key, so the honest claim is narrower than "exactly
    // once": repeating a read-only call must return the same answer and must
    // not change what the platform reports about itself.
    let process = EngineProcess::start().await;
    let mut client = process.system_client().await;

    let first = client
        .echo(pb_system::EchoRequest {
            payload: "ping-payload".to_owned(),
            context: Some(context("dup-1")),
        })
        .await
        .expect("first Echo must succeed")
        .into_inner();
    let second = client
        .echo(pb_system::EchoRequest {
            payload: "ping-payload".to_owned(),
            context: Some(context("dup-1")),
        })
        .await
        .expect("the repeat must succeed too")
        .into_inner();

    assert_eq!(first.payload, second.payload);
    assert_eq!(first.request_id, "dup-1");
    assert_eq!(second.request_id, "dup-1");
    assert_eq!(
        first.server_version, second.server_version,
        "a repeated call cannot change the server it reached"
    );

    let before = client
        .get_health(pb_system::GetHealthRequest {})
        .await
        .expect("health must be readable")
        .into_inner();
    let after = client
        .get_health(pb_system::GetHealthRequest {})
        .await
        .expect("health must stay readable")
        .into_inner();

    assert_eq!(
        before.status, after.status,
        "two read-only calls must not move the platform's health"
    );
    assert_eq!(
        before.components.len(),
        after.components.len(),
        "the component set is not a function of how many calls arrived"
    );
}

// ---------------------------------------------------------------------------
// Ordering on a real process
// ---------------------------------------------------------------------------

#[tokio::test]
async fn frames_from_a_real_process_are_strictly_ordered() {
    let process = EngineProcess::start().await;
    let mut socket = open_push(&process).await;
    welcome(&mut socket, &[pb_events::Channel::Log], 0, "").await;

    let mut client = process.system_client().await;
    for index in 0..5 {
        let mut request = tonic::Request::new(pb_system::GetVersionRequest {});
        request.metadata_mut().insert(
            "x-request-id",
            format!("order-{index}")
                .parse()
                .expect("a plain token is valid metadata"),
        );
        client
            .get_version(request)
            .await
            .expect("each audited call must succeed");
    }

    let frames = collect_logs(&mut socket, 5, Duration::from_secs(10)).await;
    assert!(
        frames.len() >= 5,
        "five audited calls must produce at least five records, saw {}",
        frames.len()
    );

    let mut previous = 0_u64;
    for frame in &frames {
        assert!(
            frame.sequence > previous,
            "sequence numbers must strictly increase; got {} after {previous}",
            frame.sequence
        );
        assert!(
            frame.sequence > 0,
            "a delivered event always has a position"
        );
        previous = frame.sequence;
    }
}

// ---------------------------------------------------------------------------
// Stopping, crashing and restarting
// ---------------------------------------------------------------------------

#[tokio::test]
async fn a_hard_kill_releases_both_listeners() {
    let mut process = EngineProcess::start().await;
    let grpc = process.grpc;
    let push = process.push;

    // The listeners really are held by the child, not by a dead socket.
    assert!(tokio::net::TcpStream::connect(grpc).await.is_ok());

    process.kill_hard();

    assert!(
        wait_until_closed(grpc).await,
        "the gRPC listener survived the kill of {grpc}"
    );
    assert!(
        wait_until_closed(push).await,
        "the push listener survived the kill of {push}"
    );

    // Released means reusable: a fresh process must be able to take the port
    // back. `start_on` retries until the OS has finished tearing down.
    let replacement = EngineProcess::start_on(grpc.port(), push.port()).await;
    assert_eq!(
        replacement.grpc, grpc,
        "the replacement must reuse the port"
    );
}

#[tokio::test]
async fn a_restart_issues_a_new_epoch_and_refuses_the_old_position() {
    let mut first = EngineProcess::start().await;
    let (grpc, push) = (first.grpc, first.push);

    let mut socket = open_push(&first).await;
    let before = welcome(&mut socket, &[pb_events::Channel::System], 0, "").await;
    assert!(!before.epoch.is_empty());

    // A client that had processed up to some position in the old process.
    let stale_position = 1_u64;
    drop(socket);

    first.kill_hard();

    let second = EngineProcess::start_on(grpc.port(), push.port()).await;
    let mut socket = open_push(&second).await;
    let after = welcome(
        &mut socket,
        &[pb_events::Channel::System],
        stale_position,
        &before.epoch,
    )
    .await;

    assert_ne!(
        after.epoch, before.epoch,
        "a new process must not reuse the previous sequence space's identity"
    );
    assert!(
        after.resync_required,
        "a position from a dead process must force a resync instead of replaying unrelated events"
    );
    assert_eq!(
        after.replayed_from, 0,
        "nothing may be replayed from a sequence space the server no longer owns"
    );
}

#[cfg(unix)]
#[tokio::test]
async fn a_sigterm_stops_the_engine_with_a_success_status() {
    let mut process = EngineProcess::start().await;
    let pid = process.child.id();

    let signalled = Command::new("kill")
        .arg("-TERM")
        .arg(pid.to_string())
        .status()
        .expect("kill must be available on a unix host");
    assert!(signalled.success(), "the signal must be delivered");

    let status = process.wait_exit().await;
    assert!(
        status.success(),
        "a signalled engine must run its shutdown path and exit cleanly, got {status}"
    );
}

/// Polls until a TCP connection to `addr` is refused.
async fn wait_until_closed(addr: SocketAddr) -> bool {
    let deadline = tokio::time::Instant::now() + RELEASE_TIMEOUT;
    loop {
        if tokio::net::TcpStream::connect(addr).await.is_err() {
            return true;
        }
        if tokio::time::Instant::now() >= deadline {
            return false;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
}
