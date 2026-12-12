//! Typed failures from a worker process lifecycle.
//!
//! The spawn path returns one of these instead of a bare io::Error because the
//! operator needs to distinguish "the binary is missing" from "the binary
//! started and then broke the protocol". The variants carry no command line,
//! environment value or raw stderr: those can contain credentials or unbounded
//! child output, and they belong in internal diagnostics, not in health detail.
//!
//! Each error maps to a small, stable FailureReason so WorkerState::Failed can
//! report a category without cloning the error.

use std::fmt;
use std::io;
use std::path::PathBuf;

/// Stable category of a worker start failure.
///
/// These strings are the only failure information that reaches an operator
/// through WorkerState::Failed::report; they must stay short and bounded.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FailureReason {
    /// The worker is configured but disabled.
    Disabled,
    /// The configured executable does not exist.
    ExecutableNotFound,
    /// The operating system refused permission to execute the file.
    PermissionDenied,
    /// The configured working directory is missing or is not a directory.
    InvalidWorkingDirectory,
    /// The file exists but cannot be executed as a process image.
    InvalidExecutable,
    /// The worker did not send hello within the configured window.
    HandshakeTimeout,
    /// hello was missing, malformed, the wrong type, or the wrong protocol.
    ProtocolError,
    /// The resolved file is a Windows batch file, which is never executed.
    UnsupportedExecutableFormat,
    /// The operating system refused to create the process for another reason.
    SpawnFailed,
    /// The requested stdio pipes cannot support a hello handshake.
    InvalidPipeConfig,
}

impl FailureReason {
    /// The operator-facing category string.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Disabled => "worker disabled",
            Self::ExecutableNotFound => "executable not found",
            Self::PermissionDenied => "permission denied",
            Self::InvalidWorkingDirectory => "invalid working directory",
            Self::InvalidExecutable => "invalid executable",
            Self::HandshakeTimeout => "handshake timed out",
            Self::ProtocolError => "protocol error",
            Self::UnsupportedExecutableFormat => "unsupported executable format",
            Self::SpawnFailed => "spawn failed",
            Self::InvalidPipeConfig => "invalid pipe configuration",
        }
    }
}

/// A typed failure to start a worker.
#[derive(Debug)]
pub enum SpawnError {
    /// The worker is disabled, so no process was attempted.
    Disabled,
    /// The configured executable does not exist after resolution.
    ExecutableNotFound {
        /// The path that was checked.
        program: PathBuf,
    },
    /// The operating system denied execute permission.
    PermissionDenied {
        /// The path that was checked.
        program: PathBuf,
    },
    /// The configured working directory does not exist or is a file.
    InvalidWorkingDirectory {
        /// The directory that was checked.
        directory: PathBuf,
    },
    /// The file exists but the operating system refused it as a process image.
    InvalidExecutable {
        /// The path that was checked.
        program: PathBuf,
        /// Operating-system explanation, already bounded by the caller.
        reason: String,
    },
    /// The resolved file is a Windows batch file and was refused before spawn.
    UnsupportedExecutableFormat {
        /// The refused path.
        program: PathBuf,
    },
    /// No hello line arrived before the start timeout.
    HandshakeTimeout {
        /// The window that elapsed, in milliseconds.
        timeout_ms: u64,
    },
    /// The worker's first line was not a valid protocol-1 hello.
    ProtocolError {
        /// What was wrong, without echoing child payloads.
        reason: String,
    },
    /// The requested stdio configuration cannot support the handshake.
    InvalidPipeConfig {
        /// What is unsupported.
        reason: String,
    },
    /// The process was not created.
    SpawnFailed {
        /// The executable the caller asked to run.
        program: PathBuf,
        /// The operating-system error.
        source: io::Error,
    },
    /// An I/O operation after process creation failed.
    Io {
        /// Which step failed.
        context: &'static str,
        /// The operating-system error.
        source: io::Error,
    },
}

impl SpawnError {
    /// Maps this error to its stable, operator-facing category.
    #[must_use]
    pub fn reason(&self) -> FailureReason {
        match self {
            Self::Disabled => FailureReason::Disabled,
            Self::ExecutableNotFound { .. } => FailureReason::ExecutableNotFound,
            Self::PermissionDenied { .. } => FailureReason::PermissionDenied,
            Self::InvalidWorkingDirectory { .. } => FailureReason::InvalidWorkingDirectory,
            Self::InvalidExecutable { .. } => FailureReason::InvalidExecutable,
            Self::UnsupportedExecutableFormat { .. } => FailureReason::UnsupportedExecutableFormat,
            Self::HandshakeTimeout { .. } => FailureReason::HandshakeTimeout,
            Self::ProtocolError { .. } => FailureReason::ProtocolError,
            Self::InvalidPipeConfig { .. } => FailureReason::InvalidPipeConfig,
            Self::SpawnFailed { .. } | Self::Io { .. } => FailureReason::SpawnFailed,
        }
    }
}

impl fmt::Display for SpawnError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Disabled => f.write_str("worker is disabled"),
            Self::ExecutableNotFound { program } => {
                write!(f, "executable \"{}\" was not found", program.display())
            }
            Self::PermissionDenied { program } => {
                write!(f, "permission denied executing \"{}\"", program.display())
            }
            Self::InvalidWorkingDirectory { directory } => write!(
                f,
                "working directory \"{}\" is not an existing directory",
                directory.display()
            ),
            Self::InvalidExecutable { program, reason } => write!(
                f,
                "executable \"{}\" is not usable: {reason}",
                program.display()
            ),
            Self::UnsupportedExecutableFormat { program } => write!(
                f,
                "executable \"{}\" is a Windows batch file; only .exe and .com are supported",
                program.display()
            ),
            Self::HandshakeTimeout { timeout_ms } => {
                write!(f, "worker did not send hello within {timeout_ms} ms")
            }
            Self::ProtocolError { reason } => write!(f, "worker protocol error: {reason}"),
            Self::InvalidPipeConfig { reason } => {
                write!(f, "invalid stdio pipe configuration: {reason}")
            }
            Self::SpawnFailed { program, source } => {
                write!(f, "failed to spawn \"{}\": {source}", program.display())
            }
            Self::Io { context, source } => write!(f, "{context}: {source}"),
        }
    }
}

impl std::error::Error for SpawnError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::SpawnFailed { source, .. } | Self::Io { source, .. } => Some(source),
            _ => None,
        }
    }
}

/// Stable category of a failure while stopping or reaping a worker.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StopFailureReason {
    /// The stop command could not be written to the child.
    StopWriteFailed,
    /// Forced termination could not be requested.
    TerminateFailed,
    /// Waiting for the child failed for an operating-system reason.
    WaitFailed,
    /// The child did not exit inside the terminate window.
    WaitTimedOut,
    /// The lifecycle task ended without returning an outcome.
    SupervisorGone,
}

impl StopFailureReason {
    /// The operator-facing category string.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::StopWriteFailed => "could not request stop",
            Self::TerminateFailed => "could not force termination",
            Self::WaitFailed => "could not reap child",
            Self::WaitTimedOut => "child did not exit in time",
            Self::SupervisorGone => "lifecycle task ended",
        }
    }
}

/// A bounded, operator-facing description of a stop-path failure.
///
/// The detail is deliberately a short operating-system message, never a command
/// line, environment value or child output. Such values can carry credentials;
/// this type is safe to place in a health report.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StopFailure {
    /// Stable failure category.
    pub reason: StopFailureReason,
    /// Bounded human-readable diagnostic.
    pub detail: String,
}

impl StopFailure {
    /// Creates a failure with a bounded detail string.
    #[must_use]
    pub fn new(reason: StopFailureReason, detail: impl Into<String>) -> Self {
        let mut detail = detail.into();
        const LIMIT: usize = 200;
        if detail.len() > LIMIT {
            let mut end = LIMIT;
            while end > 0 && !detail.is_char_boundary(end) {
                end -= 1;
            }
            detail.truncate(end);
        }
        Self { reason, detail }
    }

    /// Creates a failure from an operating-system error.
    #[must_use]
    pub fn from_io(reason: StopFailureReason, source: &io::Error) -> Self {
        Self::new(reason, source.to_string())
    }
}

impl fmt::Display for StopFailure {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.reason.as_str(), self.detail)
    }
}
