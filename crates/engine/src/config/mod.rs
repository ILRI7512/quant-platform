//! Platform configuration loaded from TOML.
//!
//! Configuration is validated at load time so that a malformed file fails
//! at startup with an actionable message instead of at first use. Secrets
//! are never stored here: see `docs/SECURITY.md` for the credential policy.

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::EngineError;

pub mod workers;

pub use workers::{RestartConfig, WorkerConfig};

/// Root of every configuration file.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// Which subsystem this process runs as.
    pub mode: RuntimeMode,
    /// Network settings of the control plane.
    pub server: ServerConfig,
    /// WebSocket push channel. Optional: a configuration without it keeps
    /// working, which is what makes this field a compatible addition.
    #[serde(default)]
    pub websocket: WebSocketConfig,
    /// Logging behaviour.
    pub logging: LoggingConfig,
    /// Safety switches that gate trading behaviour.
    pub safety: SafetyConfig,
    /// Control-plane authentication. Optional: a configuration without it
    /// keeps working (loopback, single-user, M0..M2 default).
    #[serde(default)]
    pub auth: AuthConfig,
    /// Transport security. Optional in syntax, mandatory in effect for any
    /// non-loopback bind — see [`Config::validate`].
    #[serde(default)]
    pub tls: TlsConfig,
    /// Out-of-process helpers the engine supervises. Optional: an absent table
    /// leaves the process tree exactly as M2 left it, which is what makes this
    /// a compatible addition rather than a new mandatory block.
    #[serde(default)]
    pub workers: Vec<WorkerConfig>,
}

/// Who may call the control plane.
///
/// The default is "no authentication", which is only defensible while both
/// listeners bind loopback. It is a deliberate, *visible* default rather than
/// an implicit one: a deployment that exposes a port must set `enabled` and a
/// token, and [`Config::validate`] refuses to start when it has not.
///
/// The token is supplied through the environment, never through this file:
/// `SECURITY.md` forbids credentials in configuration committed to a
/// repository, and an env var keeps it out of `git diff` by construction.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AuthConfig {
    /// Refuse a call that carries no valid token.
    #[serde(default)]
    pub enabled: bool,
    /// Environment variable holding the shared token.
    ///
    /// The name is configurable so that a container can mount it under the
    /// scheme its orchestrator already uses; the value is read from
    /// `std::env`, never from TOML.
    #[serde(default = "default_token_env")]
    pub token_env: String,
    /// Paths that stay reachable without a token.
    ///
    /// `Ping` is the liveness probe: a load balancer has to be able to ask
    /// "are you alive" without holding a credential, and the answer carries
    /// nothing an unauthenticated caller must not learn.
    #[serde(default = "default_exempt_methods")]
    pub exempt_methods: Vec<String>,
}

fn default_token_env() -> String {
    "QUANT_AUTH_TOKEN".to_owned()
}

fn default_exempt_methods() -> Vec<String> {
    vec!["/quant.v1.system.SystemService/Ping".to_owned()]
}

impl AuthConfig {
    /// Reads the shared token from the configured environment variable.
    ///
    /// Returns `None` when authentication is disabled or the variable is
    /// absent. A set-but-empty variable counts as absent: an empty secret is
    /// not a secret, and treating it as one would let anyone in.
    #[must_use]
    pub fn token(&self) -> Option<String> {
        if !self.enabled {
            return None;
        }
        let value = std::env::var(&self.token_env).ok()?;
        let trimmed = value.trim();
        if trimmed.is_empty() {
            return None;
        }
        Some(trimmed.to_owned())
    }
}

/// WebSocket push channel bind settings.
///
/// The channel deliberately listens on its own port instead of sharing the
/// gRPC listener: a browser cannot upgrade an HTTP/2 gRPC connection to a
/// WebSocket, and sharing a port would force one protocol to be probed before
/// the other, which is fragile behind proxies.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WebSocketConfig {
    /// Start the push channel with the engine. Off by default so a headless
    /// deployment does not open a port nobody asked for.
    #[serde(default)]
    pub enabled: bool,
    /// Interface to bind. Never defaults to a wildcard.
    #[serde(default = "default_ws_host")]
    pub host: String,
    /// TCP port to bind. `0` lets the OS choose, which tests rely on.
    #[serde(default = "default_ws_port")]
    pub port: u16,
    /// Path the upgrade handler is mounted on.
    #[serde(default = "default_ws_path")]
    pub path: String,
    /// Accepted browser origins for the upgrade request.
    #[serde(default)]
    pub allowed_origins: Vec<String>,
    /// Largest accepted inbound frame, in bytes.
    #[serde(default = "default_max_message_bytes")]
    pub max_frame_bytes: usize,
    /// How many events a slow client may fall behind before it is told to
    /// resynchronise.
    ///
    /// This bounds one *connected* client's backlog. It is not the replay
    /// journal: a disconnected client that returns is served from
    /// `journal_capacity`, and the two numbers answer different questions.
    #[serde(default = "default_ws_buffer")]
    pub event_buffer: usize,
    /// How many numbered frames the process keeps for replay after a
    /// reconnect.
    ///
    /// A client that stays away longer than this many frames is told to
    /// resynchronise in full rather than being replayed a partial history.
    /// Defaults larger than `event_buffer` because a reconnecting client has
    /// been away for a while, while a slow live client is a fall-behind case.
    #[serde(default = "default_journal_capacity")]
    pub journal_capacity: usize,
    /// Delay between `Welcome` and the first synthetic health event, so a
    /// client always sees one push without polling.
    #[serde(default = "default_ws_heartbeat_ms")]
    pub heartbeat_ms: u32,
}

fn default_ws_host() -> String {
    "127.0.0.1".to_owned()
}

const fn default_ws_port() -> u16 {
    50052
}

fn default_ws_path() -> String {
    "/ws".to_owned()
}

const fn default_ws_buffer() -> usize {
    256
}

const fn default_ws_heartbeat_ms() -> u32 {
    5_000
}

/// Must stay at least as large as `default_ws_buffer`: a journal smaller than a
/// live client's backlog would make a reconnect fail even for a client that was
/// never far behind.
const fn default_journal_capacity() -> usize {
    512
}

impl Default for WebSocketConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            host: "127.0.0.1".to_owned(),
            port: default_ws_port(),
            path: default_ws_path(),
            allowed_origins: Vec::new(),
            max_frame_bytes: default_max_message_bytes(),
            event_buffer: default_ws_buffer(),
            journal_capacity: default_journal_capacity(),
            heartbeat_ms: default_ws_heartbeat_ms(),
        }
    }
}

impl WebSocketConfig {
    /// The `host:port` pair to bind.
    #[must_use]
    pub fn bind_address(&self) -> String {
        format!("{}:{}", self.host, self.port)
    }
}

/// Process role. A single binary serves one role at a time.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RuntimeMode {
    /// Rust core engine, owns risk control and the control plane.
    Core,
    /// Python runtime, owns strategy execution and broker connectors.
    Runtime,
    /// Desktop administration UI (no gRPC server of its own).
    Ui,
}

/// Control-plane bind settings.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ServerConfig {
    /// Interface to bind, e.g. `127.0.0.1`. Never defaults to a wildcard.
    pub host: String,
    /// TCP port to bind.
    pub port: u16,
    /// Allowed browser origins for gRPC-Web. Empty disables CORS.
    #[serde(default)]
    pub allowed_origins: Vec<String>,
    /// Maximum accepted inbound message size, in bytes.
    #[serde(default = "default_max_message_bytes")]
    pub max_message_bytes: usize,
}

/// Transport security for both listeners.
///
/// The default is "no TLS", which is only defensible while every listener binds
/// loopback. [`Config::validate`] enforces exactly that coupling: a non-loopback
/// bind without TLS is a startup error, so opening a port to the network is
/// never possible by editing one line of an unrelated setting.
///
/// File paths, not inline PEM: a private key pasted into a configuration file
/// ends up in a repository, and `SECURITY.md` forbids that. The key file is
/// read once at startup and its bytes never logged.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TlsConfig {
    /// Terminate TLS on both the gRPC and the push-channel listener.
    #[serde(default)]
    pub enabled: bool,
    /// PEM file holding the server certificate chain, leaf first.
    #[serde(default)]
    pub cert_path: String,
    /// PEM file holding the private key that matches the leaf certificate.
    #[serde(default)]
    pub key_path: String,
    /// PEM file holding the CA used to verify client certificates.
    ///
    /// Setting it turns on mutual TLS. Left empty, the client is not asked for
    /// a certificate — the shared token in `[auth]` still authenticates it, and
    /// requiring both is a deployment choice rather than a default, because a
    /// browser push channel cannot present one.
    #[serde(default)]
    pub client_ca_path: Option<String>,
}

impl TlsConfig {
    /// Checks the block in isolation.
    ///
    /// A disabled block is inert: the paths may be blank, which is what makes
    /// `[tls]` a compatible addition to a configuration that predates it.
    fn validate(&self) -> Result<(), EngineError> {
        if !self.enabled {
            return Ok(());
        }
        if self.cert_path.trim().is_empty() {
            return Err(EngineError::Config(
                "tls.cert_path must name a PEM file when tls.enabled is true".into(),
            ));
        }
        if self.key_path.trim().is_empty() {
            return Err(EngineError::Config(
                "tls.key_path must name a PEM file when tls.enabled is true".into(),
            ));
        }
        if let Some(ca) = &self.client_ca_path {
            if ca.trim().is_empty() {
                return Err(EngineError::Config(
                    "tls.client_ca_path must be absent or name a PEM file, not be blank".into(),
                ));
            }
        }
        Ok(())
    }
}

/// Logging behaviour.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LoggingConfig {
    /// Verbosity filter, e.g. `info` or `quant_engine=debug,info`.
    pub level: String,
    /// Emit JSON lines instead of human readable text.
    #[serde(default)]
    pub json: bool,
}

/// Safety switches. Every one of these defaults to the conservative value.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SafetyConfig {
    /// Master switch for outbound orders. Must stay false in M0..M2.
    #[serde(default)]
    pub live_trading_enabled: bool,
    /// When true the broker connector is opened read-only.
    #[serde(default = "default_true")]
    pub read_only_account: bool,
    /// Reject orders above this notional value; `None` means no order at all.
    #[serde(default)]
    pub max_order_notional: Option<f64>,
}

const fn default_max_message_bytes() -> usize {
    4 * 1024 * 1024
}

const fn default_true() -> bool {
    true
}

/// Whether a configured host name only accepts connections from this machine.
///
/// Deliberately conservative: anything this function does not recognise as
/// loopback is treated as exposed, so an unfamiliar spelling (`0.0.0.0`, a LAN
/// address, a DNS name) demands TLS instead of silently skipping the check.
/// The whole `127.0.0.0/8` block counts, not just `127.0.0.1`, because that is
/// what the OS does.
fn is_loopback_host(host: &str) -> bool {
    let trimmed = host.trim();
    if trimmed.eq_ignore_ascii_case("localhost") {
        return true;
    }
    // A bracketed IPv6 literal is how a socket address spells `::1`.
    let unbracketed = trimmed
        .strip_prefix('[')
        .and_then(|rest| rest.strip_suffix(']'))
        .unwrap_or(trimmed);
    match unbracketed.parse::<std::net::IpAddr>() {
        Ok(std::net::IpAddr::V4(v4)) => v4.is_loopback(),
        Ok(std::net::IpAddr::V6(v6)) => v6.is_loopback(),
        // A name that is not literally `localhost` could resolve anywhere.
        Err(_) => false,
    }
}

impl Default for SafetyConfig {
    fn default() -> Self {
        Self {
            live_trading_enabled: false,
            read_only_account: true,
            max_order_notional: None,
        }
    }
}

impl Config {
    /// Loads and validates a TOML configuration file.
    pub fn load(path: impl AsRef<Path>) -> Result<Self, EngineError> {
        let path = path.as_ref();
        let raw = std::fs::read_to_string(path)
            .map_err(|err| EngineError::Config(format!("cannot read {}: {err}", path.display())))?;
        Self::from_toml_str(&raw)
    }

    /// Parses and validates a TOML document held in memory.
    pub fn from_toml_str(raw: &str) -> Result<Self, EngineError> {
        let config: Self = toml::from_str(raw)
            .map_err(|err| EngineError::Config(format!("cannot parse TOML: {err}")))?;
        config.validate()?;
        Ok(config)
    }

    /// Checks invariants that serde cannot express.
    pub fn validate(&self) -> Result<(), EngineError> {
        if self.server.host.trim().is_empty() {
            return Err(EngineError::Config("server.host must not be empty".into()));
        }
        if self.server.port == 0 {
            return Err(EngineError::Config(
                "server.port must be in 1..=65535".into(),
            ));
        }
        if self.websocket.enabled {
            if self.websocket.host.trim().is_empty() {
                return Err(EngineError::Config(
                    "websocket.host must not be empty when the channel is enabled".into(),
                ));
            }
            if self.websocket.port == self.server.port {
                return Err(EngineError::Config(format!(
                    "websocket.port must differ from server.port (both are {})",
                    self.server.port
                )));
            }
            if !self.websocket.path.starts_with('/') {
                return Err(EngineError::Config(
                    "websocket.path must start with '/'".into(),
                ));
            }
            if self.websocket.max_frame_bytes == 0 || self.websocket.event_buffer == 0 {
                return Err(EngineError::Config(
                    "websocket.max_frame_bytes and websocket.event_buffer must be greater than zero"
                        .into(),
                ));
            }
            if self.websocket.journal_capacity == 0 {
                return Err(EngineError::Config(
                    "websocket.journal_capacity must be greater than zero".into(),
                ));
            }
            if self.websocket.journal_capacity < self.websocket.event_buffer {
                // Not fatal — a deliberately small journal is a legitimate
                // choice — but it inverts the intent, so it is reported rather
                // than silently accepted.
                tracing::warn!(
                    journal_capacity = self.websocket.journal_capacity,
                    event_buffer = self.websocket.event_buffer,
                    "websocket.journal_capacity is smaller than websocket.event_buffer; \
                     reconnecting clients will be asked to resynchronise sooner than live ones"
                );
            }
            if !(10..=600_000).contains(&self.websocket.heartbeat_ms) {
                return Err(EngineError::Config(
                    "websocket.heartbeat_ms must be in 10..=600000".into(),
                ));
            }
        }
        if self.server.max_message_bytes == 0 {
            return Err(EngineError::Config(
                "server.max_message_bytes must be greater than zero".into(),
            ));
        }
        if self.logging.level.trim().is_empty() {
            return Err(EngineError::Config(
                "logging.level must not be empty".into(),
            ));
        }
        if self.safety.live_trading_enabled && self.safety.read_only_account {
            return Err(EngineError::Config(
                "safety.live_trading_enabled contradicts safety.read_only_account".into(),
            ));
        }
        if let Some(notional) = self.safety.max_order_notional {
            if !notional.is_finite() || notional <= 0.0 {
                return Err(EngineError::Config(
                    "safety.max_order_notional must be a positive finite number".into(),
                ));
            }
        }
        self.auth.validate()?;
        self.tls.validate()?;
        self.validate_exposure()?;
        workers::validate_workers(&self.workers)?;
        Ok(())
    }

    /// Refuses to expose a plaintext listener to the network.
    ///
    /// This is the rule the whole TLS block exists for. It is expressed as a
    /// cross-field check rather than a default because either half alone is
    /// wrong: TLS on loopback is wasted ceremony, and a non-loopback bind
    /// without TLS is a credential leak waiting for a packet capture. The
    /// check lives in `validate` so the failure happens before a socket opens.
    fn validate_exposure(&self) -> Result<(), EngineError> {
        if self.tls.enabled {
            return Ok(());
        }
        if !is_loopback_host(&self.server.host) {
            return Err(EngineError::Config(format!(
                "server.host {} is reachable off-host but tls.enabled is false; \
                 enable [tls] or bind a loopback address",
                self.server.host
            )));
        }
        if self.websocket.enabled && !is_loopback_host(&self.websocket.host) {
            return Err(EngineError::Config(format!(
                "websocket.host {} is reachable off-host but tls.enabled is false; \
                 enable [tls] or bind a loopback address",
                self.websocket.host
            )));
        }
        Ok(())
    }

    /// The `host:port` pair to bind, formatted for `SocketAddr` parsing.
    #[must_use]
    pub fn bind_address(&self) -> String {
        format!("{}:{}", self.server.host, self.server.port)
    }
}

impl Default for AuthConfig {
    /// The default is "authentication off, with sane names ready".
    ///
    /// Hand-writing this instead of deriving it matters: a derived `Default`
    /// leaves `token_env` empty, and [`AuthConfig::validate`] rejects an empty
    /// variable name — so *every* configuration without an `[auth]` block
    /// would fail to start, including the ones that predate this field. The
    /// optional block has to be optional in behaviour, not only in syntax.
    fn default() -> Self {
        Self {
            enabled: false,
            token_env: default_token_env(),
            exempt_methods: default_exempt_methods(),
        }
    }
}

impl AuthConfig {
    /// Checks the authentication block in isolation.
    ///
    /// Failing at startup rather than at the first call matters: a deployment
    /// that enabled authentication but forgot the secret would otherwise come
    /// up looking healthy and reject every caller — which reads as a client
    /// bug until someone reads the server log.
    pub fn validate(&self) -> Result<(), EngineError> {
        if self.token_env.trim().is_empty() {
            return Err(EngineError::Config(
                "auth.token_env must name an environment variable".into(),
            ));
        }
        for method in &self.exempt_methods {
            if !method.starts_with('/') {
                return Err(EngineError::Config(format!(
                    "auth.exempt_methods entry {method:?} must be a full gRPC method path starting with '/'"
                )));
            }
        }
        if !self.enabled {
            return Ok(());
        }
        let Some(token) = self.token() else {
            return Err(EngineError::Config(format!(
                "auth.enabled is true but ${} is unset or empty; the token is never read from TOML",
                self.token_env
            )));
        };
        // A token short enough to guess across a loopback connection is not a
        // credential. Enforcing a floor here is cheaper than discovering it in
        // an audit, and it does not constrain well-behaved deployments.
        if token.len() < MIN_TOKEN_LEN {
            return Err(EngineError::Config(format!(
                "auth token in ${} must be at least {MIN_TOKEN_LEN} characters",
                self.token_env
            )));
        }
        Ok(())
    }
}

/// Shortest accepted shared token.
///
/// The token protects a loopback control plane, so this is a floor against
/// accidental weak secrets, not a full password policy.
pub const MIN_TOKEN_LEN: usize = 16;

#[cfg(test)]
mod tests {
    use super::*;

    const MINIMAL: &str = r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[logging]
level = "info"
[safety]
live_trading_enabled = false
read_only_account = true
"#;

    #[test]
    fn parses_minimal_configuration() {
        let config = Config::from_toml_str(MINIMAL).expect("valid config");
        assert_eq!(config.mode, RuntimeMode::Core);
        assert_eq!(config.bind_address(), "127.0.0.1:50051");
        assert!(!config.safety.live_trading_enabled);
        assert!(config.safety.read_only_account);
    }

    #[test]
    fn a_configuration_without_an_auth_block_still_validates() {
        // Regression: `AuthConfig` derived `Default`, which left `token_env`
        // empty, so `validate` rejected every pre-existing configuration with
        // "auth.token_env must name an environment variable". An optional
        // block has to be optional in behaviour, not only in syntax.
        let config = Config::from_toml_str(MINIMAL).expect("valid config");
        assert!(!config.auth.enabled);
        assert!(config.auth.token().is_none());
        config
            .validate()
            .expect("a config without [auth] must validate");
    }

    #[test]
    fn enabling_auth_without_a_readable_token_is_a_startup_error() {
        // Parsing validates, so the refusal happens before a listener opens —
        // which is the point: a deployment that enabled authentication but
        // forgot the secret must not come up looking healthy.
        let error = Config::from_toml_str(&format!(
            "{MINIMAL}\n[auth]\nenabled = true\ntoken_env = \"QUANT_TEST_TOKEN_THAT_IS_NOT_SET\"\n"
        ))
        .expect_err("must refuse to start");
        let rendered = error.to_string();
        assert!(
            rendered.contains("QUANT_TEST_TOKEN_THAT_IS_NOT_SET"),
            "the error must name the variable: {rendered}"
        );
    }

    #[test]
    fn safety_defaults_are_conservative() {
        let config = Config::from_toml_str(
            r#"
mode = "runtime"
[server]
host = "127.0.0.1"
port = 50052
[logging]
level = "debug"
[safety]
"#,
        )
        .expect("valid config");
        assert!(!config.safety.live_trading_enabled);
        assert!(config.safety.read_only_account);
        assert_eq!(config.safety.max_order_notional, None);
    }

    #[test]
    fn rejects_contradictory_safety_switches() {
        let err = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[logging]
level = "info"
[safety]
live_trading_enabled = true
read_only_account = true
"#,
        )
        .expect_err("contradiction must be rejected");
        assert!(matches!(err, EngineError::Config(_)));
    }

    #[test]
    fn rejects_port_zero() {
        let err = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 0
[logging]
level = "info"
[safety]
"#,
        )
        .expect_err("port 0 must be rejected");
        assert_eq!(err.error_code(), 1);
    }

    #[test]
    fn rejects_unknown_fields() {
        let err = Config::from_toml_str(
            r#"
mode = "core"
surprise = true
[server]
host = "127.0.0.1"
port = 50051
[logging]
level = "info"
[safety]
"#,
        )
        .expect_err("unknown field must be rejected");
        assert!(matches!(err, EngineError::Config(_)));
    }

    #[test]
    fn rejects_negative_notional_cap() {
        let err = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[logging]
level = "info"
[safety]
max_order_notional = -5.0
"#,
        )
        .expect_err("negative cap must be rejected");
        assert!(matches!(err, EngineError::Config(_)));
    }

    #[test]
    fn websocket_section_is_optional() {
        let config = Config::from_toml_str(MINIMAL).expect("valid config");
        assert!(!config.websocket.enabled);
        assert_eq!(config.websocket.path, "/ws");
    }

    #[test]
    fn tls_section_is_optional_and_off_by_default() {
        let config = Config::from_toml_str(MINIMAL).expect("valid config");
        assert!(!config.tls.enabled);
        // Blank paths are inert while disabled — that is what lets `[tls]`
        // be added to a configuration that predates it without touching it.
        assert!(config.tls.cert_path.is_empty());
        assert!(config.tls.client_ca_path.is_none());
    }

    #[test]
    fn enabling_tls_without_a_certificate_is_a_startup_error() {
        let error = Config::from_toml_str(&format!("{MINIMAL}\n[tls]\nenabled = true\n"))
            .expect_err("must refuse to start");
        assert!(
            error.to_string().contains("tls.cert_path"),
            "the error must name the missing field: {error}"
        );
    }

    #[test]
    fn enabling_tls_without_a_key_is_a_startup_error() {
        let error = Config::from_toml_str(&format!(
            "{MINIMAL}\n[tls]\nenabled = true\ncert_path = \"server.crt\"\n"
        ))
        .expect_err("must refuse to start");
        assert!(
            error.to_string().contains("tls.key_path"),
            "the error must name the missing field: {error}"
        );
    }

    #[test]
    fn a_non_loopback_bind_without_tls_is_refused() {
        // The rule the whole TLS block exists for: opening a port to the
        // network must not be possible by editing an unrelated setting.
        let raw = MINIMAL.replace("host = \"127.0.0.1\"", "host = \"0.0.0.0\"");
        let error = Config::from_toml_str(&raw).expect_err("must refuse to start");
        let rendered = error.to_string();
        assert!(
            rendered.contains("0.0.0.0") && rendered.contains("tls"),
            "the error must name the host and the remedy: {rendered}"
        );
    }

    #[test]
    fn a_non_loopback_bind_with_tls_validates() {
        // Same host, TLS enabled with both files named: now it is a deliberate
        // exposure rather than an accident, and validation passes.
        let raw = format!(
            "{}\n[tls]\nenabled = true\ncert_path = \"server.crt\"\nkey_path = \"server.key\"\n",
            MINIMAL.replace("host = \"127.0.0.1\"", "host = \"0.0.0.0\"")
        );
        let config = Config::from_toml_str(&raw).expect("a TLS-exposed bind is allowed");
        assert!(config.tls.enabled);
    }

    #[test]
    fn an_exposed_push_channel_without_tls_is_refused() {
        // Both listeners are checked: the WebSocket one carries the same
        // events and accepts the same credential header.
        let raw =
            format!("{MINIMAL}\n[websocket]\nenabled = true\nhost = \"0.0.0.0\"\nport = 50052\n");
        let error = Config::from_toml_str(&raw).expect_err("must refuse to start");
        assert!(
            error.to_string().contains("websocket.host"),
            "the error must name the push channel: {error}"
        );
    }

    #[test]
    fn loopback_spellings_are_recognised() {
        // The check has to agree with the OS about what loopback means, or it
        // becomes an obstacle that gets circumvented instead of respected.
        for host in [
            "127.0.0.1",
            "127.0.0.53",
            "localhost",
            "LOCALHOST",
            "::1",
            "[::1]",
        ] {
            let raw = MINIMAL.replace("host = \"127.0.0.1\"", &format!("host = \"{host}\""));
            Config::from_toml_str(&raw)
                .unwrap_or_else(|err| panic!("{host} must count as loopback: {err}"));
        }
        for host in ["0.0.0.0", "::", "[::]", "192.168.1.10", "example.com"] {
            let raw = MINIMAL.replace("host = \"127.0.0.1\"", &format!("host = \"{host}\""));
            assert!(
                Config::from_toml_str(&raw).is_err(),
                "{host} must count as exposed"
            );
        }
    }

    #[test]
    fn a_blank_client_ca_path_is_rejected() {
        // Absent means "no mutual TLS"; blank means the operator meant to set
        // it and the value was lost, which must not silently degrade to none.
        let error = Config::from_toml_str(&format!(
            "{MINIMAL}\n[tls]\nenabled = true\ncert_path = \"a.crt\"\nkey_path = \"a.key\"\nclient_ca_path = \"  \"\n"
        ))
        .expect_err("must refuse to start");
        assert!(
            error.to_string().contains("client_ca_path"),
            "the error must name the field: {error}"
        );
    }

    #[test]
    fn websocket_section_parses_when_present() {
        let config = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[websocket]
enabled = true
port = 50052
allowed_origins = ["http://localhost:5173"]
[logging]
level = "info"
[safety]
"#,
        )
        .expect("valid config");
        assert!(config.websocket.enabled);
        assert_eq!(config.websocket.bind_address(), "127.0.0.1:50052");
        assert_eq!(config.websocket.allowed_origins.len(), 1);
    }

    #[test]
    fn websocket_port_collision_is_rejected() {
        let err = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[websocket]
enabled = true
port = 50051
[logging]
level = "info"
[safety]
"#,
        )
        .expect_err("collision must be rejected");
        assert!(matches!(err, EngineError::Config(_)));
    }

    #[test]
    fn websocket_path_must_be_absolute() {
        let err = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[websocket]
enabled = true
path = "ws"
[logging]
level = "info"
[safety]
"#,
        )
        .expect_err("relative path must be rejected");
        assert!(matches!(err, EngineError::Config(_)));
    }

    #[test]
    fn disabled_websocket_does_not_validate_its_fields() {
        // A disabled section may hold nonsense without blocking startup: the
        // operator is not using it.
        let config = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[websocket]
enabled = false
port = 50051
path = "ws"
[logging]
level = "info"
[safety]
"#,
        )
        .expect("disabled section must not be validated");
        assert!(!config.websocket.enabled);
    }

    #[test]
    fn the_live_client_buffer_and_the_replay_journal_are_distinct_knobs() {
        // Both used to be described as "the buffer". They are different
        // questions — a connected client falling behind vs a disconnected one
        // reconnecting — so a configuration that sets one must not move the
        // other.
        let config = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[websocket]
enabled = true
port = 50052
path = "/ws"
event_buffer = 64
journal_capacity = 1024
[logging]
level = "info"
[safety]
"#,
        )
        .expect("valid config");
        assert_eq!(config.websocket.event_buffer, 64);
        assert_eq!(config.websocket.journal_capacity, 1024);
    }

    #[test]
    fn journal_capacity_defaults_larger_than_the_live_client_buffer() {
        // The two numbers answer different questions: `event_buffer` bounds one
        // connected client's backlog, `journal_capacity` bounds how far back a
        // reconnect can be replayed. A journal smaller than the live buffer
        // would ask a reconnecting client to resync even though a connected
        // one was allowed to be further behind.
        let config = Config::from_toml_str(MINIMAL).expect("valid config");
        assert_eq!(config.websocket.event_buffer, 256);
        assert_eq!(config.websocket.journal_capacity, 512);
        assert!(config.websocket.journal_capacity >= config.websocket.event_buffer);
    }

    #[test]
    fn a_configured_journal_capacity_is_parsed() {
        let config = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[websocket]
enabled = true
port = 50052
path = "/ws"
journal_capacity = 4096
[logging]
level = "info"
[safety]
"#,
        )
        .expect("valid config");
        assert_eq!(config.websocket.journal_capacity, 4096);
        config.validate().expect("a positive capacity validates");
    }

    #[test]
    fn a_zero_journal_capacity_is_rejected() {
        // A ring of zero would evict every frame the instant it is recorded,
        // turning every reconnect into a full resync while still reporting
        // itself as a working journal.
        let error = Config::from_toml_str(
            r#"
mode = "core"
[server]
host = "127.0.0.1"
port = 50051
[websocket]
enabled = true
port = 50052
path = "/ws"
journal_capacity = 0
[logging]
level = "info"
[safety]
"#,
        )
        .expect_err("zero must be refused before any socket opens");
        assert!(
            error.to_string().contains("journal_capacity"),
            "unexpected error: {error}"
        );
    }

    #[test]
    fn missing_file_reports_config_error() {
        let err = Config::load("does/not/exist.toml").expect_err("must fail");
        assert!(matches!(err, EngineError::Config(_)));
    }
}
