//! Platform configuration loaded from TOML.
//!
//! Configuration is validated at load time so that a malformed file fails
//! at startup with an actionable message instead of at first use. Secrets
//! are never stored here: see `docs/SECURITY.md` for the credential policy.

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::EngineError;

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
    #[serde(default = "default_ws_buffer")]
    pub event_buffer: usize,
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
        let raw = std::fs::read_to_string(path).map_err(|err| {
            EngineError::Config(format!("cannot read {}: {err}", path.display()))
        })?;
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
        Ok(())
    }

    /// The `host:port` pair to bind, formatted for `SocketAddr` parsing.
    #[must_use]
    pub fn bind_address(&self) -> String {
        format!("{}:{}", self.server.host, self.server.port)
    }
}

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
    fn missing_file_reports_config_error() {
        let err = Config::load("does/not/exist.toml").expect_err("must fail");
        assert!(matches!(err, EngineError::Config(_)));
    }
}
