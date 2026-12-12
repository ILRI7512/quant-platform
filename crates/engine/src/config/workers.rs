//! Worker configuration: the declarative half of M3.
//!
//! A worker is an out-of-process helper (Python runtime today, MT5 connector and
//! backtest workers later) that the engine supervises over stdio JSONL. This
//! module defines only *what a worker looks like in a configuration file* and
//! the six rules that decide whether that description is usable. It starts no
//! processes, opens no pipes and owns no state: M3.1 deliberately stops at the
//! schema so that the supervisor in M3.2..M3.8 has a fixed contract to code
//! against.
//!
//! Two properties carry the whole design:
//!
//! * the field is `#[serde(default)]` on [`Config`](super::Config), so every
//!   configuration written before M3 keeps loading unchanged;
//! * a rule that cannot be satisfied fails *startup*, with the worker name and
//!   the rule name in the message, because a supervisor that silently ignores a
//!   misconfigured worker reports healthy while doing nothing.
//!
//! See `docs/M3_IMPLEMENTATION_PLAN.md` §3.1 and
//! `docs/adr/0015-worker-supervision.md`.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::error::EngineError;

/// Rule identifiers.
///
/// They are stable strings rather than numbers because they end up in an
/// operator-facing error message and in an audit record; a number there would
/// force the reader to open this file.
pub const RULE_NAME: &str = "name";
/// See [`RULE_NAME`].
pub const RULE_HEARTBEAT_WINDOW: &str = "heartbeat-window";
/// See [`RULE_NAME`].
pub const RULE_START_TIMEOUT: &str = "start-timeout";
/// See [`RULE_NAME`].
pub const RULE_COMMAND: &str = "command";
/// See [`RULE_NAME`].
pub const RULE_RESTART_BOUNDS: &str = "restart-bounds";
/// See [`RULE_NAME`].
pub const RULE_CREDENTIALS: &str = "credentials";
/// See [`RULE_NAME`].
///
/// Added by the M3.1 review: a declared `cwd` is part of "can this worker be
/// started", and a missing directory has to be reported as itself rather than
/// as a downstream "command not found" the operator cannot act on.
pub const RULE_CWD: &str = "cwd";

/// What replaces a credential value in an error message or a log line.
///
/// A fixed mask rather than a truncated value: a prefix is often enough to
/// identify a live key, and "how much of it is safe to print" is exactly the
/// question this constant exists to stop being asked per call site.
pub const SECRET_MASK: &str = "***";

/// Shortest accepted `start_timeout_ms`.
///
/// Below one second a healthy interpreter start is indistinguishable from a
/// crash, so the supervisor would record a restart storm against a worker that
/// did nothing wrong.
pub const MIN_START_TIMEOUT_MS: u64 = 1_000;

/// One supervised worker process.
///
/// Defaults are the ones in the M3 plan; they are chosen so that a single
/// `[[workers]]` entry with a name and a command is already a coherent worker.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WorkerConfig {
    /// Unique identifier, also used as `ComponentReport.component`.
    ///
    /// Constrained to `[a-z0-9-]` because it travels into a health snapshot, a
    /// tracing field and eventually a file name; a name that needs quoting is a
    /// name that will be quoted differently in each of those places.
    pub name: String,
    /// Whether the supervisor starts this worker at all.
    ///
    /// Defaults to `false`: an absent `[[workers]]` table and a present one with
    /// `enabled = false` must both leave the process tree identical to M2.
    #[serde(default)]
    pub enabled: bool,
    /// Executable to run. Resolved only when `enabled` is true.
    pub command: String,
    /// Arguments passed verbatim; never interpreted by the engine.
    #[serde(default)]
    pub args: Vec<String>,
    /// Working directory. `None` inherits the engine's own.
    #[serde(default)]
    pub cwd: Option<PathBuf>,
    /// Variables exposed to the child after the supervisor's own allowlist.
    ///
    /// Add-only by construction: there is no way to express "remove a variable",
    /// because a worker that needs a pruned environment is a worker that is
    /// being asked for something the engine cannot reason about. These entries
    /// are not additions to the engine's full environment — the supervisor
    /// clears it first and copies only reviewed system variables.
    ///
    /// Values are never logged as part of a configuration error.
    #[serde(default)]
    pub env: BTreeMap<String, String>,
    /// How long the supervisor waits for the `hello` line.
    #[serde(default = "default_start_timeout_ms")]
    pub start_timeout_ms: u64,
    /// Interval the worker is expected to emit `heartbeat` at.
    #[serde(default = "default_heartbeat_interval_ms")]
    pub heartbeat_interval_ms: u64,
    /// Silence longer than this marks the worker `Stale`.
    #[serde(default = "default_heartbeat_timeout_ms")]
    pub heartbeat_timeout_ms: u64,
    /// Window between "stop asked" and `SIGTERM`.
    #[serde(default = "default_grace_shutdown_ms")]
    pub grace_shutdown_ms: u64,
    /// Window between `SIGTERM` and `SIGKILL`.
    #[serde(default = "default_grace_terminate_ms")]
    pub grace_terminate_ms: u64,
    /// Backoff and restart budget.
    #[serde(default)]
    pub restart: RestartConfig,
}

/// Restart policy of one worker.
///
/// The budget lives here rather than in a shell wrapper so that a worker cannot
/// escape it by asking to be restarted: the supervisor counts, the config
/// states the bound.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RestartConfig {
    /// First delay after a failure.
    #[serde(default = "default_base_delay_ms")]
    pub base_delay_ms: u64,
    /// Ceiling the exponential backoff climbs to.
    #[serde(default = "default_max_delay_ms")]
    pub max_delay_ms: u64,
    /// Starts allowed inside one budget window; exhausting it is `crash loop`.
    #[serde(default = "default_max_attempts")]
    pub max_attempts: u32,
    /// Length of the sliding window the budget is counted in.
    #[serde(default = "default_budget_window_ms")]
    pub budget_window_ms: u64,
    /// Continuous `Serving` time that clears the failure counter.
    #[serde(default = "default_stable_reset_ms")]
    pub stable_reset_ms: u64,
}

impl Default for RestartConfig {
    fn default() -> Self {
        Self {
            base_delay_ms: default_base_delay_ms(),
            max_delay_ms: default_max_delay_ms(),
            max_attempts: default_max_attempts(),
            budget_window_ms: default_budget_window_ms(),
            stable_reset_ms: default_stable_reset_ms(),
        }
    }
}

fn default_start_timeout_ms() -> u64 {
    5_000
}

fn default_heartbeat_interval_ms() -> u64 {
    1_000
}

fn default_heartbeat_timeout_ms() -> u64 {
    3_000
}

fn default_grace_shutdown_ms() -> u64 {
    5_000
}

fn default_grace_terminate_ms() -> u64 {
    2_000
}

fn default_base_delay_ms() -> u64 {
    1_000
}

fn default_max_delay_ms() -> u64 {
    60_000
}

fn default_max_attempts() -> u32 {
    5
}

fn default_budget_window_ms() -> u64 {
    300_000
}

fn default_stable_reset_ms() -> u64 {
    60_000
}

/// Applies the rules to every declared worker.
///
/// Ordering is intentional and has two halves.
///
/// *Shape before semantics*: a configuration with a typo in a name reports that
/// typo rather than a downstream symptom of it, and the first violation stops
/// validation — an operator fixes a config one error at a time, and a full
/// report of six cascading complaints is harder to act on than the first true
/// one.
///
/// *Secrets before the filesystem*: `credentials` runs before `cwd` and
/// `command`. Both of the later rules produce messages that quote configuration
/// text back to the operator, and the command rule resolves a path — so if they
/// ran first, a command line carrying a secret would either be quoted into an
/// error or be reported for the wrong reason. Checking credentials first means
/// a secret-bearing command line is always refused for being a secret-bearing
/// command line.
///
/// The M3.1 review moved `credentials` ahead of `command` for exactly that
/// reason; the rule identifiers themselves are unchanged so existing operator
/// documentation keeps working.
pub(crate) fn validate_workers(workers: &[WorkerConfig]) -> Result<(), EngineError> {
    for (index, worker) in workers.iter().enumerate() {
        validate_name(index, worker, workers)?;
        validate_heartbeat_window(index, worker)?;
        validate_start_timeout(index, worker)?;
        validate_restart_bounds(index, worker)?;
        // Credentials are checked before anything that reads the filesystem or
        // writes a log line. A command that carries a secret must be refused
        // for *that* reason: if the command rule ran first it would report the
        // unresolvable path and quote the command back, which is the leak this
        // ordering exists to prevent.
        validate_credentials(index, worker)?;
        validate_cwd(index, worker)?;
        validate_command(index, worker)?;
    }
    Ok(())
}

fn reject(
    index: usize,
    worker: &WorkerConfig,
    rule: &str,
    detail: impl Into<String>,
) -> EngineError {
    EngineError::Config(format!(
        "workers[{index}] (\"{}\") violates rule \"{rule}\": {}",
        worker.name,
        detail.into()
    ))
}

/// Rule 1 — the name is present, well formed and unique.
fn validate_name(
    index: usize,
    worker: &WorkerConfig,
    workers: &[WorkerConfig],
) -> Result<(), EngineError> {
    if worker.name.trim().is_empty() {
        return Err(reject(index, worker, RULE_NAME, "name must not be empty"));
    }
    let well_formed = worker
        .name
        .bytes()
        .all(|byte| matches!(byte, b'a'..=b'z' | b'0'..=b'9' | b'-'))
        && !worker.name.starts_with('-')
        && !worker.name.ends_with('-');
    if !well_formed {
        return Err(reject(
            index,
            worker,
            RULE_NAME,
            "name must match [a-z0-9-] and must not start or end with '-'",
        ));
    }
    if let Some(first) = workers
        .iter()
        .position(|candidate| candidate.name == worker.name)
    {
        if first != index {
            return Err(reject(
                index,
                worker,
                RULE_NAME,
                format!("name duplicates the worker declared at workers[{first}]"),
            ));
        }
    }
    Ok(())
}

/// Rule 2 — a timeout that is not longer than the interval fires on every beat.
fn validate_heartbeat_window(index: usize, worker: &WorkerConfig) -> Result<(), EngineError> {
    if worker.heartbeat_timeout_ms <= worker.heartbeat_interval_ms {
        return Err(reject(
            index,
            worker,
            RULE_HEARTBEAT_WINDOW,
            format!(
                "heartbeat_timeout_ms ({}) must be greater than heartbeat_interval_ms ({}); \
                 otherwise a healthy worker is declared stale on every beat",
                worker.heartbeat_timeout_ms, worker.heartbeat_interval_ms
            ),
        ));
    }
    Ok(())
}

/// Rule 3 — too short a start window turns a slow interpreter into a "crash".
fn validate_start_timeout(index: usize, worker: &WorkerConfig) -> Result<(), EngineError> {
    if worker.start_timeout_ms < MIN_START_TIMEOUT_MS {
        return Err(reject(
            index,
            worker,
            RULE_START_TIMEOUT,
            format!(
                "start_timeout_ms ({}) must be at least {MIN_START_TIMEOUT_MS}",
                worker.start_timeout_ms
            ),
        ));
    }
    Ok(())
}

/// Rule 4 — an enabled worker must name an executable that exists.
///
/// A disabled worker is exempt on purpose: `enabled = false` has to be a way to
/// keep a stale entry in the file without the engine touching the filesystem on
/// its behalf. That exemption is what makes "disabled means no side effect"
/// observable rather than aspirational.
///
/// Relative commands are resolved against the worker's own working directory,
/// not the engine's, because that is the directory the process will actually be
/// spawned in. See [`effective_working_directory`].
///
/// The rejection message quotes the command **only** when it is known to be
/// free of a credential shape. The rule is idempotent with `credentials`, which
/// already ran: reaching here with a credential-bearing command is not possible
/// through `validate_workers`, but this function is also reachable on its own
/// and must not become the leak that ordering was arranged to avoid.
fn validate_command(index: usize, worker: &WorkerConfig) -> Result<(), EngineError> {
    if !worker.enabled {
        return Ok(());
    }
    if worker.command.trim().is_empty() {
        return Err(reject(
            index,
            worker,
            RULE_COMMAND,
            "command must not be empty when the worker is enabled",
        ));
    }
    // The working directory was validated by the rule that ran before this one,
    // so `None` here means the engine's own directory — the same base the
    // supervisor will inherit when it spawns the process.
    let base = effective_working_directory(worker);
    match resolve_executable(&worker.command, base.as_deref()) {
        Some(resolved) => {
            if is_unsupported_worker_executable(&resolved) {
                return Err(reject(
                    index,
                    worker,
                    RULE_COMMAND,
                    format!(
                        "command '{}' resolves to a Windows batch file; only .exe and .com are supported",
                        safe_to_quote(&resolved.display().to_string())
                    ),
                ));
            }
            // The resolved path is logged, not the configured command: the
            // resolved path is what the supervisor will execute, and it is the
            // value an operator debugging a `PATH` shadowing problem needs.
            tracing::debug!(
                worker = %worker.name,
                resolved = %resolved.display(),
                "worker command resolved"
            );
            Ok(())
        }
        None => Err(reject(
            index,
            worker,
            RULE_COMMAND,
            format!(
                "command \"{}\" cannot be resolved to an executable file",
                safe_to_quote(&worker.command)
            ),
        )),
    }
}

/// Rule 7 — a declared `cwd` must name an existing directory.
///
/// Only an enabled worker is checked, for the same reason rule 4 exempts one:
/// disabling a worker must not make the engine touch the filesystem. A `cwd`
/// that does not exist is reported as its own rule rather than as a command
/// failure, because the operator's fix is different — create or correct the
/// directory, versus correct the executable.
fn validate_cwd(index: usize, worker: &WorkerConfig) -> Result<(), EngineError> {
    if !worker.enabled {
        return Ok(());
    }
    let Some(cwd) = worker.cwd.as_deref() else {
        return Ok(());
    };
    if cwd.is_dir() {
        return Ok(());
    }
    Err(reject(
        index,
        worker,
        RULE_CWD,
        format!(
            "cwd \"{}\" is not an existing directory",
            safe_to_quote(&cwd.display().to_string())
        ),
    ))
}

/// The directory a worker's relative command is resolved against, and the
/// directory it will be spawned in.
///
/// `None` means "the engine's own working directory", which is what a spawned
/// child inherits when no `cwd` is configured. Returning one value used by both
/// resolution and (later) the spawn is the point: resolving against a different
/// base than the spawn uses is a class of bug that only appears in production,
/// where the engine and the worker happen to be started from different
/// directories.
fn effective_working_directory(worker: &WorkerConfig) -> Option<PathBuf> {
    worker.cwd.clone()
}

/// The directory the supervisor must spawn this worker in, if one was declared.
///
/// `None` means the engine's own working directory, which a child inherits.
/// This is the same base that command resolution uses; exposing it keeps the
/// supervisor from re-deriving it differently.
#[must_use]
pub fn worker_working_directory(worker: &WorkerConfig) -> Option<PathBuf> {
    effective_working_directory(worker)
}

/// Resolves an enabled worker's configured `command` to an existing file.
///
/// Disabled workers resolve to `None` without touching `PATH`, matching the
/// validation exemption. The returned path is resolved against the worker's
/// configured cwd (or the engine's own directory), but can itself stay relative
/// when that cwd is relative; `SpawnSpec` makes it absolute before spawning.
/// Executability is deliberately not claimed here: the operating system decides
/// that at spawn time.
#[must_use]
pub fn resolve_worker_command(worker: &WorkerConfig) -> Option<PathBuf> {
    if !worker.enabled || worker.command.trim().is_empty() {
        return None;
    }
    resolve_executable(
        &worker.command,
        effective_working_directory(worker).as_deref(),
    )
}

/// Whether a resolved path names a Windows batch file the supervisor refuses.
///
/// `.cmd` and `.bat` require `cmd.exe` and are a command-injection surface;
/// the worker protocol uses direct process creation only. On non-Windows
/// platforms this is always false, because the extension carries no meaning
/// there.
#[must_use]
pub fn is_unsupported_worker_executable(path: &Path) -> bool {
    #[cfg(windows)]
    let unsupported = path
        .extension()
        .and_then(std::ffi::OsStr::to_str)
        .is_some_and(|extension| {
            extension.eq_ignore_ascii_case("cmd") || extension.eq_ignore_ascii_case("bat")
        });
    #[cfg(not(windows))]
    let unsupported = {
        let _ = path;
        false
    };
    unsupported
}

/// Rule 5 — the restart policy must be satisfiable.
fn validate_restart_bounds(index: usize, worker: &WorkerConfig) -> Result<(), EngineError> {
    let restart = &worker.restart;
    if restart.max_attempts < 1 {
        return Err(reject(
            index,
            worker,
            RULE_RESTART_BOUNDS,
            format!(
                "restart.max_attempts ({}) must be at least 1",
                restart.max_attempts
            ),
        ));
    }
    if restart.budget_window_ms < restart.base_delay_ms {
        return Err(reject(
            index,
            worker,
            RULE_RESTART_BOUNDS,
            format!(
                "restart.budget_window_ms ({}) must be at least restart.base_delay_ms ({}); \
                 a window shorter than the first delay always reports an exhausted budget",
                restart.budget_window_ms, restart.base_delay_ms
            ),
        ));
    }
    // Deliberately not checked here: `max_delay_ms >= base_delay_ms`. It is a
    // real invariant, but it belongs to M3.6 together with the backoff code that
    // reads both fields, and this task is bounded to the six rules above.
    Ok(())
}

/// Rule 6 — no credential may travel on a command line.
///
/// This is a shape check, not a secret scanner: it looks for a flag whose name
/// says "credential" being given a value in `command` or `args`. `SECURITY.md`
/// requires credentials to arrive through the environment, because a command
/// line is readable by every other process of the same user through the system's
/// process list.
///
/// The value is deliberately absent from the error message: an error is written
/// to a log, and copying the secret into the log is the exact failure this rule
/// exists to prevent.
fn validate_credentials(index: usize, worker: &WorkerConfig) -> Result<(), EngineError> {
    if let Some(normalised) = credential_flag_in(worker) {
        return Err(reject(
            index,
            worker,
            RULE_CREDENTIALS,
            format!(
                "command line carries a credential in \"--{normalised}\"; supply it through \
                 the environment instead (SECURITY.md forbids credentials on a command line)"
            ),
        ));
    }
    Ok(())
}

/// The first credential-shaped flag on a worker's command line, if any.
///
/// Split out from [`validate_credentials`] so the same judgement can be reused
/// by [`safe_to_quote`] without duplicating the matching rules — a value judged
/// safe by one copy and unsafe by the other is precisely how a leak survives a
/// refactor.
fn credential_flag_in(worker: &WorkerConfig) -> Option<String> {
    let mut tokens: Vec<&str> = Vec::with_capacity(worker.args.len() + 1);
    tokens.push(worker.command.as_str());
    tokens.extend(worker.args.iter().map(String::as_str));
    tokens.into_iter().find_map(credential_flag_of_token)
}

/// The normalised credential flag a single argv token introduces, if any.
fn credential_flag_of_token(token: &str) -> Option<String> {
    // Only the `-flag` half of `--flag=value` is inspected. A bare value is
    // judged through the flag that introduces it, so `--password hunter2`
    // is caught at `--password` and `hunter2` on its own is not a match.
    let flag = token.split('=').next().unwrap_or(token);
    let flag = flag.trim_start_matches('-');
    if flag.is_empty() || flag.len() == token.len() {
        return None;
    }
    let normalised = flag.to_ascii_lowercase().replace('_', "-");
    is_credential_flag(&normalised).then_some(normalised)
}

/// Whether a single value is credential-shaped on its own.
///
/// Used to decide whether a value may be quoted back into an error message.
/// Deliberately conservative: a false positive only costs a masked message.
fn carries_credential(value: &str) -> bool {
    credential_flag_of_token(value).is_some()
}

/// Flag names whose value is treated as a credential.
///
/// Bare `key` is excluded on purpose: `--key sort` is a legitimate argument in
/// half the tooling on a developer machine, and a false positive here refuses to
/// start a correct deployment. Compound forms still match by suffix, so
/// `--mt5-password` is caught.
const CREDENTIAL_FLAGS: &[&str] = &[
    "token",
    "password",
    "passwd",
    "secret",
    "api-key",
    "apikey",
    "access-key",
    "private-key",
    "client-secret",
    "credential",
    "credentials",
];

fn is_credential_flag(normalised: &str) -> bool {
    // `normalised` has already had `_` folded into `-`, so one suffix test
    // covers both spellings.
    CREDENTIAL_FLAGS
        .iter()
        .any(|candidate| normalised == *candidate || normalised.ends_with(&format!("-{candidate}")))
}

/// Resolves a configured command to an existing file.
///
/// A command containing a path separator is taken literally and must exist; a
/// bare name is looked up on `PATH`. A relative path is resolved against
/// `base` when one is given, and against the engine's own directory otherwise —
/// `base` is the worker's configured `cwd`, so resolution matches the directory
/// the supervisor will spawn the process in.
///
/// Executability itself is left to the operating system at spawn time. On
/// Windows a file can carry an executable extension while still failing to run
/// (a truncated image, a missing DLL, a `.bat` needing a shell that is absent);
/// on Unix the execute bit is not a portable question and a file can exist
/// without it. Claiming "runnable" from a successful `is_file()` would be a
/// promise this function cannot keep, so it reports only what it actually
/// checked: existence.
fn resolve_executable(command: &str, base: Option<&Path>) -> Option<PathBuf> {
    let raw = Path::new(command);
    let looks_like_path = raw.is_absolute()
        || command.contains('/')
        || command.contains('\\')
        || command.starts_with('.');
    if looks_like_path {
        let absolute = if raw.is_absolute() {
            raw.to_path_buf()
        } else {
            match base {
                Some(base) => base.join(raw),
                None => std::env::current_dir().ok()?.join(raw),
            }
        };
        return in_directory(&absolute, command);
    }
    let path_var = std::env::var_os("PATH")?;
    for directory in std::env::split_paths(&path_var) {
        if let Some(found) = in_directory(&directory.join(command), command) {
            return Some(found);
        }
    }
    None
}

/// Returns the candidate when it exists, trying the Windows extensions a shell
/// would add.
///
/// `PATH` holds extension-less stems on Windows; the shell resolves them
/// through `PATHEXT`, which a spawned process does not do. The list is ordered
/// the way Windows itself orders it, so the resolved path is the one a shell
/// would have picked.
fn in_directory(candidate: &Path, command: &str) -> Option<PathBuf> {
    if candidate.is_file() {
        return Some(candidate.to_path_buf());
    }
    #[cfg(windows)]
    {
        if candidate.extension().is_none() && !command.ends_with('.') {
            // `.cmd` and `.bat` are intentionally absent: they need a shell
            // interpreter, and the supervisor never routes a worker through one.
            for extension in ["exe", "com"] {
                let with_extension = candidate.with_extension(extension);
                if with_extension.is_file() {
                    return Some(with_extension);
                }
            }
        }
    }
    // Silences the unused-parameter warning on non-Windows targets while
    // keeping one signature for both.
    let _ = command;
    None
}

/// Renders a configuration value safe to place in an error message.
///
/// A credential-shaped token is replaced wholesale rather than partially: there
/// is no prefix of a live secret that is worth printing, and the operator needs
/// to know *which flag* was refused, which the credentials rule already names.
fn safe_to_quote(value: &str) -> String {
    if carries_credential(value) {
        SECRET_MASK.to_string()
    } else {
        value.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::Config;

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

    /// Appends one `[[workers]]` table to the smallest valid configuration.
    fn with_worker(body: &str) -> String {
        format!("{MINIMAL}\n[[workers]]\n{body}\n")
    }

    /// A path that is guaranteed not to exist, in a way that works on both
    /// platforms.
    fn missing_executable() -> String {
        std::env::temp_dir()
            .join("quant-m3-1-no-such-worker-binary")
            .display()
            .to_string()
    }

    /// The running test binary is a real executable that always exists, so the
    /// positive case of rule 4 needs no fixture and no temporary file.
    fn real_executable() -> String {
        std::env::current_exe()
            .expect("the test binary has a path")
            .display()
            .to_string()
    }

    // ---- compatibility -----------------------------------------------------

    #[test]
    fn a_configuration_without_a_workers_table_still_validates() {
        // The whole point of `#[serde(default)]`: every configuration written
        // before M3 keeps starting, with no supervisable worker declared.
        let config = Config::from_toml_str(MINIMAL).expect("a pre-M3 config must still load");
        assert!(config.workers.is_empty());
        config.validate().expect("still valid");
    }

    #[test]
    fn a_disabled_worker_is_accepted_and_starts_nothing() {
        // `enabled = false` must not even resolve the command: keeping a stale
        // entry in the file is the documented way to switch a worker off.
        let body = r#"
name = "python-runtime"
enabled = false
command = ""
"#;
        let config = Config::from_toml_str(&with_worker(body)).expect("valid config");
        assert_eq!(config.workers.len(), 1);
        assert!(!config.workers[0].enabled);
        assert_eq!(config.workers[0].command, "");
        config
            .validate()
            .expect("a disabled worker must not be resolved");
    }

    #[test]
    fn defaults_fill_in_a_worker_declared_with_two_fields() {
        let body = r#"
name = "python-runtime"
command = "/bin/true"
"#;
        let config = Config::from_toml_str(&with_worker(body)).expect("valid config");
        let worker = &config.workers[0];
        assert!(!worker.enabled, "disabled is the default");
        assert!(worker.args.is_empty());
        assert!(worker.cwd.is_none());
        assert!(worker.env.is_empty());
        assert_eq!(worker.start_timeout_ms, 5_000);
        assert_eq!(worker.heartbeat_interval_ms, 1_000);
        assert_eq!(worker.heartbeat_timeout_ms, 3_000);
        assert_eq!(worker.grace_shutdown_ms, 5_000);
        assert_eq!(worker.grace_terminate_ms, 2_000);
        assert_eq!(worker.restart, RestartConfig::default());
        assert_eq!(worker.restart.max_attempts, 5);
        assert_eq!(worker.restart.budget_window_ms, 300_000);
        assert_eq!(worker.restart.stable_reset_ms, 60_000);
    }

    #[test]
    fn parses_every_declared_field() {
        let executable = real_executable();
        let body = format!(
            r#"
name = "python-runtime-2"
enabled = true
command = '{executable}'
args = ["--mode", "worker"]
start_timeout_ms = 8000
heartbeat_interval_ms = 500
heartbeat_timeout_ms = 2000
grace_shutdown_ms = 3000
grace_terminate_ms = 1000
[workers.env]
QUANT_MODE = "worker"
[workers.restart]
base_delay_ms = 250
max_delay_ms = 10000
max_attempts = 3
budget_window_ms = 60000
stable_reset_ms = 30000
"#
        );
        let config = Config::from_toml_str(&with_worker(&body)).expect("valid config");
        let worker = &config.workers[0];
        assert_eq!(worker.name, "python-runtime-2");
        assert!(worker.enabled);
        assert_eq!(worker.args, vec!["--mode", "worker"]);
        assert_eq!(worker.env["QUANT_MODE"], "worker");
        assert_eq!(worker.start_timeout_ms, 8_000);
        assert_eq!(worker.heartbeat_timeout_ms, 2_000);
        assert_eq!(worker.restart.base_delay_ms, 250);
        assert_eq!(worker.restart.max_attempts, 3);
        assert_eq!(worker.restart.stable_reset_ms, 30_000);
        config.validate().expect("valid");
    }

    #[test]
    fn rejects_a_worker_field_that_does_not_exist() {
        // Same contract as every other block: a typo must fail, not be ignored.
        let body = r#"
name = "python-runtime"
command = "/bin/true"
hearbeet_timeout_ms = 3000
"#;
        let error = Config::from_toml_str(&with_worker(body))
            .expect_err("an unknown field must be refused");
        assert!(
            error.to_string().contains("hearbeet_timeout_ms"),
            "unexpected error: {error}"
        );
    }

    // ---- rule 1: name ------------------------------------------------------

    #[test]
    fn accepts_a_well_formed_worker_name() {
        let body = r#"
name = "mt5-connector-2"
command = "/bin/true"
"#;
        Config::from_toml_str(&with_worker(body))
            .expect("lowercase, digits and dashes are allowed");
    }

    #[test]
    fn rejects_an_empty_worker_name() {
        let body = r#"
name = ""
command = "/bin/true"
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("empty name");
        let message = error.to_string();
        assert!(message.contains(RULE_NAME), "rule name missing: {message}");
        assert!(message.contains("workers[0]"), "index missing: {message}");
    }

    #[test]
    fn rejects_a_worker_name_outside_the_allowed_alphabet() {
        for name in [
            "Python-Runtime",
            "python_runtime",
            "python runtime",
            "-edge",
            "edge-",
        ] {
            let body = format!(
                r#"
name = "{name}"
command = "/bin/true"
"#
            );
            let error = Config::from_toml_str(&with_worker(&body))
                .expect_err(&format!("name {name:?} must be refused"));
            assert!(error.to_string().contains(RULE_NAME), "name {name:?}");
        }
    }

    #[test]
    fn rejects_two_workers_with_the_same_name() {
        // A duplicate name is not cosmetic: it is the key of the `ComponentReport`
        // and of the audit records, so two workers sharing it are one worker that
        // occasionally reports the other's health.
        let first = with_worker(
            r#"
name = "python-runtime"
command = "/bin/true"
"#,
        );
        let config =
            format!("{first}\n[[workers]]\nname = \"python-runtime\"\ncommand = \"/bin/true\"\n");
        let error = Config::from_toml_str(&config).expect_err("duplicate names");
        let message = error.to_string();
        assert!(message.contains(RULE_NAME), "{message}");
        assert!(message.contains("python-runtime"), "{message}");
        assert!(
            message.contains("workers[0]"),
            "must name the first one: {message}"
        );
    }

    // ---- rule 2: heartbeat window -----------------------------------------

    #[test]
    fn accepts_a_heartbeat_timeout_above_the_interval() {
        let body = r#"
name = "python-runtime"
command = "/bin/true"
heartbeat_interval_ms = 1000
heartbeat_timeout_ms = 3001
"#;
        Config::from_toml_str(&with_worker(body)).expect("timeout above interval");
    }

    #[test]
    fn rejects_a_heartbeat_timeout_equal_to_the_interval() {
        // Equal is the subtle case: it "works" on a fast machine and flags a
        // stale worker on a busy one, which is the worst kind of flaky.
        let body = r#"
name = "python-runtime"
command = "/bin/true"
heartbeat_interval_ms = 1000
heartbeat_timeout_ms = 1000
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("equal is refused");
        let message = error.to_string();
        assert!(message.contains(RULE_HEARTBEAT_WINDOW), "{message}");
        assert!(
            message.contains("python-runtime"),
            "worker name missing: {message}"
        );
    }

    #[test]
    fn rejects_a_heartbeat_timeout_below_the_interval() {
        let body = r#"
name = "python-runtime"
command = "/bin/true"
heartbeat_interval_ms = 3000
heartbeat_timeout_ms = 1000
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("inverted window");
        assert!(error.to_string().contains(RULE_HEARTBEAT_WINDOW));
    }

    // ---- rule 3: start timeout --------------------------------------------

    #[test]
    fn accepts_a_start_timeout_at_the_floor() {
        let body = format!(
            r#"
name = "python-runtime"
command = '/bin/true'
start_timeout_ms = {MIN_START_TIMEOUT_MS}
"#
        );
        Config::from_toml_str(&with_worker(&body)).expect("the floor itself is accepted");
    }

    #[test]
    fn rejects_a_start_timeout_below_the_floor() {
        let body = r#"
name = "python-runtime"
command = "/bin/true"
start_timeout_ms = 999
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("too short");
        let message = error.to_string();
        assert!(message.contains(RULE_START_TIMEOUT), "{message}");
        assert!(message.contains("python-runtime"), "{message}");
    }

    // ---- rule 4: command resolution ---------------------------------------

    #[test]
    fn accepts_an_enabled_worker_whose_command_is_a_real_executable() {
        let executable = real_executable();
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{executable}'
"#
        );
        Config::from_toml_str(&with_worker(&body)).expect("an existing executable is accepted");
    }

    #[test]
    fn rejects_an_enabled_worker_whose_command_does_not_exist() {
        let missing = missing_executable();
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{missing}'
"#
        );
        let error = Config::from_toml_str(&with_worker(&body)).expect_err("missing executable");
        let message = error.to_string();
        assert!(message.contains(RULE_COMMAND), "{message}");
        assert!(message.contains("python-runtime"), "{message}");
        assert!(
            message.contains("quant-m3-1-no-such-worker-binary"),
            "the offending value must be quoted back: {message}"
        );
    }

    #[test]
    fn rejects_an_enabled_worker_with_an_empty_command() {
        let body = r#"
name = "python-runtime"
enabled = true
command = ""
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("empty command");
        assert!(error.to_string().contains(RULE_COMMAND));
    }

    #[test]
    fn rejects_an_enabled_worker_whose_bare_command_is_not_on_path() {
        // A bare name goes through a `PATH` lookup; this one is absent from any
        // realistic `PATH`, which makes the failure deterministic.
        let body = r#"
name = "python-runtime"
enabled = true
command = "quant-definitely-not-a-real-worker-binary"
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("not on PATH");
        assert!(error.to_string().contains(RULE_COMMAND));
    }

    // ---- rule 5: restart bounds -------------------------------------------

    #[test]
    fn accepts_restart_bounds_at_the_boundary() {
        let body = r#"
name = "python-runtime"
command = "/bin/true"
[workers.restart]
base_delay_ms = 1000
budget_window_ms = 1000
max_attempts = 1
"#;
        Config::from_toml_str(&with_worker(body)).expect("window equal to the base delay is legal");
    }

    #[test]
    fn rejects_zero_restart_attempts() {
        // Zero attempts is a worker that can never come back, which is
        // indistinguishable from a permanently failing one.
        let body = r#"
name = "python-runtime"
command = "/bin/true"
[workers.restart]
max_attempts = 0
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("zero attempts");
        let message = error.to_string();
        assert!(message.contains(RULE_RESTART_BOUNDS), "{message}");
        assert!(message.contains("python-runtime"), "{message}");
    }

    #[test]
    fn rejects_a_budget_window_shorter_than_the_first_delay() {
        let body = r#"
name = "python-runtime"
command = "/bin/true"
[workers.restart]
base_delay_ms = 10000
budget_window_ms = 5000
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("window too short");
        assert!(error.to_string().contains(RULE_RESTART_BOUNDS));
    }

    // ---- rule 6: credentials on the command line --------------------------

    #[test]
    fn accepts_a_command_line_without_a_credential() {
        // `--key sort` is the canonical false positive this rule must not have.
        let body = r#"
name = "python-runtime"
command = "/bin/true"
args = ["--mode", "worker", "--key", "sort", "--token-budget", "128"]
"#;
        Config::from_toml_str(&with_worker(body)).expect("no credential here");
    }

    #[test]
    fn rejects_a_credential_passed_with_an_equals_sign() {
        let body = r#"
name = "mt5-connector"
command = "/bin/true"
args = ["--password=hunter2-should-not-be-logged"]
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("credential on argv");
        let message = error.to_string();
        assert!(message.contains(RULE_CREDENTIALS), "{message}");
        assert!(message.contains("mt5-connector"), "{message}");
        assert!(
            !message.contains("hunter2"),
            "the secret must never be repeated into an error or a log: {message}"
        );
    }

    #[test]
    fn rejects_a_credential_passed_as_a_separate_argument() {
        let body = r#"
name = "mt5-connector"
command = "/bin/true"
args = ["--api-key", "sk-live-should-not-be-logged"]
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("credential on argv");
        let message = error.to_string();
        assert!(message.contains(RULE_CREDENTIALS), "{message}");
        assert!(!message.contains("sk-live"), "secret leaked: {message}");
    }

    #[test]
    fn rejects_a_prefixed_credential_flag() {
        // The suffix match is what catches the prefixes tools actually use.
        let body = r#"
name = "mt5-connector"
command = "/bin/true"
args = ["--mt5-password=hunter2"]
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("prefixed credential");
        assert!(error.to_string().contains(RULE_CREDENTIALS));
    }

    #[test]
    fn reports_the_first_violation_in_rule_order() {
        // Shape before semantics: a bad name must be reported even when the
        // heartbeat window is broken too, so the operator fixes the config in
        // the order the file is written.
        let body = r#"
name = "Bad Name"
command = "/bin/true"
heartbeat_interval_ms = 3000
heartbeat_timeout_ms = 1000
"#;
        let error = Config::from_toml_str(&with_worker(body)).expect_err("two violations");
        assert!(error.to_string().contains(RULE_NAME), "{error}");
    }

    // ---- M3.1 review: a secret on the command line must not leak ----------

    /// The secret used by the leak tests. Deliberately distinctive so an
    /// accidental substring match cannot hide in unrelated text.
    const SECRET: &str = "hunter2-do-not-print-me-9f3a";

    #[test]
    fn a_secret_in_the_command_never_reaches_the_error() {
        // The command *is* the secret carrier here. Before the review, rule 4
        // ran first, failed to resolve the path, and quoted the whole command
        // back — printing the credential. Ordering now makes rule 6 decide.
        let body = format!(
            r#"
name = "mt5-connector"
enabled = true
command = "/no/such/binary --password={SECRET}"
"#
        );
        let error = Config::from_toml_str(&with_worker(&body)).expect_err("credential in command");
        let message = error.to_string();
        assert!(message.contains(RULE_CREDENTIALS), "{message}");
        assert!(
            !message.contains(SECRET),
            "the secret must never be repeated into an error message: {message}"
        );
        assert!(
            !message.contains("hunter2"),
            "no fragment of the secret may appear: {message}"
        );
    }

    #[test]
    fn a_secret_in_the_arguments_never_reaches_the_error() {
        // The command is missing *and* the args carry a secret. The credentials
        // rule must win, so the operator learns the real problem and the log
        // stays clean.
        let body = format!(
            r#"
name = "mt5-connector"
enabled = true
command = "/no/such/binary"
args = ["--mt5-password", "{SECRET}"]
"#
        );
        let error = Config::from_toml_str(&with_worker(&body)).expect_err("credential in args");
        let message = error.to_string();
        assert!(message.contains(RULE_CREDENTIALS), "{message}");
        assert!(!message.contains(SECRET), "secret leaked: {message}");
        assert!(
            !message.contains("hunter2"),
            "no fragment of the secret may appear: {message}"
        );
    }

    #[test]
    fn a_secret_bearing_disabled_worker_is_still_refused() {
        // `enabled = false` skips path resolution, but it must not skip the
        // credential rule: the secret is already in the file, and a config that
        // validates today is one an operator will enable tomorrow.
        let body = format!(
            r#"
name = "mt5-connector"
enabled = false
command = "run"
args = ["--token={SECRET}"]
"#
        );
        let error = Config::from_toml_str(&with_worker(&body)).expect_err("credential on argv");
        assert!(error.to_string().contains(RULE_CREDENTIALS), "{error}");
        assert!(!error.to_string().contains(SECRET), "{error}");
    }

    #[test]
    fn the_command_rule_still_quotes_a_harmless_missing_command() {
        // The masking must not turn every message into `***`: an operator
        // debugging a typo needs to see the typo.
        let missing = missing_executable();
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{missing}'
"#
        );
        let error = Config::from_toml_str(&with_worker(&body)).expect_err("missing command");
        assert!(
            error
                .to_string()
                .contains("quant-m3-1-no-such-worker-binary"),
            "a credential-free command must still be quoted: {error}"
        );
    }

    // ---- M3.1 review: cwd and relative executable resolution --------------

    /// Creates a unique temp directory holding a copy of the test binary under
    /// a name with no path separator, and returns `(directory, file name)`.
    ///
    /// A real file is used rather than a mock so the test exercises the same
    /// `is_file()` the production path uses. The name has no extension on
    /// purpose: resolution is about existence, and adding an extension would
    /// drag the Windows `PATHEXT` branch into a test about `cwd`.
    fn executable_in_temp_dir(tag: &str) -> (PathBuf, String) {
        let directory = std::env::temp_dir().join(format!("quant-m3-1-{tag}"));
        std::fs::create_dir_all(&directory).expect("temp directory");
        let name = "worker-binary".to_string();
        std::fs::copy(
            std::env::current_exe().expect("test binary"),
            directory.join(&name),
        )
        .expect("copy the test binary");
        (directory, name)
    }

    #[test]
    fn a_relative_command_is_resolved_against_the_worker_cwd() {
        // The engine's own directory is irrelevant: what matters is the
        // directory the supervisor will spawn in.
        let (directory, name) = executable_in_temp_dir("cwd-positive");
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = './{name}'
cwd = '{}'
"#,
            directory.display()
        );
        Config::from_toml_str(&with_worker(&body))
            .expect("a relative command must resolve inside the configured cwd");
    }

    #[test]
    fn a_relative_command_is_not_resolved_against_the_process_directory() {
        // Same relative command, a cwd that does *not* contain it: it must
        // fail. This is the negative half that makes the positive half mean
        // something — without it, resolving against the process directory would
        // also pass.
        let (directory, name) = executable_in_temp_dir("cwd-negative");
        let elsewhere = std::env::temp_dir().join("quant-m3-1-cwd-negative-elsewhere");
        std::fs::create_dir_all(&elsewhere).expect("temp directory");
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = './{name}'
cwd = '{}'
"#,
            elsewhere.display()
        );
        let error =
            Config::from_toml_str(&with_worker(&body)).expect_err("not present in this cwd");
        assert!(error.to_string().contains(RULE_COMMAND), "{error}");
        let _ = directory;
    }

    #[test]
    fn rejects_an_enabled_worker_whose_cwd_does_not_exist() {
        let missing = std::env::temp_dir().join("quant-m3-1-no-such-worker-directory");
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = "/bin/true"
cwd = '{}'
"#,
            missing.display()
        );
        let error = Config::from_toml_str(&with_worker(&body)).expect_err("missing cwd");
        let message = error.to_string();
        assert!(message.contains(RULE_CWD), "{message}");
        assert!(message.contains("python-runtime"), "{message}");
    }

    #[test]
    fn accepts_an_enabled_worker_whose_cwd_exists() {
        let cwd = std::env::temp_dir();
        let executable = real_executable();
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{executable}'
cwd = '{}'
"#,
            cwd.display()
        );
        Config::from_toml_str(&with_worker(&body)).expect("an existing cwd is accepted");
    }

    #[test]
    fn a_disabled_worker_with_a_missing_cwd_is_accepted() {
        // Same exemption as the command rule: disabling must not touch the
        // filesystem, or an operator cannot park a worker whose directory is
        // temporarily absent.
        let missing = std::env::temp_dir().join("quant-m3-1-no-such-worker-directory-2");
        let body = format!(
            r#"
name = "python-runtime"
enabled = false
command = "/bin/true"
cwd = '{}'
"#,
            missing.display()
        );
        Config::from_toml_str(&with_worker(&body)).expect("disabled is not checked");
    }

    #[test]
    fn a_relative_cwd_is_resolved_from_the_engine_directory_like_the_spawn_will_be() {
        // A relative `cwd` is taken from the engine's own directory, which is
        // also where a spawned child with this `cwd` would start. `.` is the
        // only relative directory guaranteed to exist everywhere, so it is the
        // one value that can assert the rule without depending on the current
        // directory's contents.
        let executable = real_executable();
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{executable}'
cwd = "."
"#
        );
        Config::from_toml_str(&with_worker(&body)).expect("`.` is the engine directory");
    }

    #[test]
    fn a_cwd_that_is_a_file_is_refused() {
        // "Exists" is not enough: a file is not a working directory, and the
        // spawn would fail with a much less actionable error.
        let file = std::env::current_exe().expect("test binary path");
        let executable = real_executable();
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{executable}'
cwd = '{}'
"#,
            file.display()
        );
        let error = Config::from_toml_str(&with_worker(&body)).expect_err("cwd is a file");
        assert!(error.to_string().contains(RULE_CWD), "{error}");
    }

    // ---- M3.1 review: nothing secret reaches a tracing event -------------

    /// Collects every field value of every emitted event as one string.
    ///
    /// Hand-rolled rather than pulling in a subscriber crate: the engine crate
    /// has no logging dev-dependency and this stage must not add one for a
    /// single assertion. A field value is where a leaked secret would appear,
    /// so capturing values is exactly the surface under test.
    #[derive(Default)]
    struct CapturedEvents(std::sync::Mutex<Vec<String>>);

    #[derive(Default)]
    struct FieldCollector(String);

    impl tracing::field::Visit for FieldCollector {
        fn record_str(&mut self, _field: &tracing::field::Field, value: &str) {
            self.0.push_str(value);
            self.0.push(' ');
        }
        fn record_debug(&mut self, _field: &tracing::field::Field, value: &dyn std::fmt::Debug) {
            use std::fmt::Write as _;
            let _ = write!(self.0, "{value:?} ");
        }
    }

    impl tracing::Subscriber for CapturedEvents {
        fn enabled(&self, _metadata: &tracing::Metadata<'_>) -> bool {
            true
        }
        fn new_span(&self, _span: &tracing::span::Attributes<'_>) -> tracing::span::Id {
            tracing::span::Id::from_u64(1)
        }
        fn record(&self, _span: &tracing::span::Id, _values: &tracing::span::Record<'_>) {}
        fn record_follows_from(&self, _span: &tracing::span::Id, _follows: &tracing::span::Id) {}
        fn event(&self, event: &tracing::Event<'_>) {
            let mut collector = FieldCollector::default();
            event.record(&mut collector);
            if let Ok(mut events) = self.0.lock() {
                events.push(collector.0);
            }
        }
        fn enter(&self, _span: &tracing::span::Id) {}
        fn exit(&self, _span: &tracing::span::Id) {}
    }

    /// Runs `body` with a capturing subscriber and returns everything logged.
    fn captured_logs(body: impl FnOnce()) -> String {
        let captured = std::sync::Arc::new(CapturedEvents::default());
        tracing::subscriber::with_default(captured.clone(), body);
        captured
            .0
            .lock()
            .map(|events| events.join("\n"))
            .unwrap_or_default()
    }

    #[test]
    fn no_log_line_repeats_a_secret_from_the_command_line() {
        // The rejection path must stay silent about the value, and the success
        // path — which does log — must never run for a secret-bearing config.
        let body = format!(
            r#"
name = "mt5-connector"
enabled = true
command = "/no/such/binary"
args = ["--password={SECRET}"]
"#
        );
        let logs = captured_logs(|| {
            let _ = Config::from_toml_str(&with_worker(&body));
        });
        assert!(
            !logs.contains(SECRET),
            "a secret reached a tracing event: {logs}"
        );
        assert!(
            !logs.contains("hunter2"),
            "no fragment of the secret may reach a log: {logs}"
        );
    }

    #[test]
    fn the_resolution_log_names_the_path_and_not_the_configured_command() {
        // The success path is the only place validation logs. It must report
        // what will be executed, so a `PATH`-shadowing problem is diagnosable,
        // and it must not echo the configured string back.
        let executable = real_executable();
        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{executable}'
"#
        );
        let logs = captured_logs(|| {
            let _ = Config::from_toml_str(&with_worker(&body));
        });
        assert!(
            logs.contains(&executable),
            "the resolved path should be logged: {logs}"
        );
    }

    #[cfg(windows)]
    #[test]
    fn a_bare_name_resolves_through_the_supported_windows_extensions() {
        // The extension branch lives in `in_directory`, and a bare name reaches
        // it through a `PATH` lookup. Mutating `PATH` from a test would race
        // every other test in the crate, so the branch is exercised where it
        // lives: given a stem that only exists as `stem.exe`, resolution must
        // find it.
        let (directory, _name) = executable_in_temp_dir("pathext");
        std::fs::copy(
            std::env::current_exe().expect("test binary"),
            directory.join("worker-stem-no-extension.exe"),
        )
        .expect("write a .exe file");
        let found = in_directory(
            &directory.join("worker-stem-no-extension"),
            "worker-stem-no-extension",
        );
        assert!(
            found.is_some(),
            "an `.exe` file must be found for an extension-less stem"
        );
        assert_eq!(
            found
                .expect("resolved")
                .extension()
                .and_then(|extension| extension.to_str()),
            Some("exe"),
        );
    }

    #[cfg(windows)]
    #[test]
    fn windows_batch_files_are_refused_as_worker_commands() {
        // `.cmd`/`.bat` need a shell interpreter and are a command-injection
        // surface. Resolution must not select them, and validation must reject a
        // literal path instead of passing it to CreateProcess.
        let (directory, _name) = executable_in_temp_dir("batch-rejected");
        let batch = directory.join("worker-stem.cmd");
        std::fs::copy(std::env::current_exe().expect("test binary"), &batch)
            .expect("write a .cmd file");
        assert!(
            in_directory(&directory.join("worker-stem"), "worker-stem").is_none(),
            "a .cmd file must not be selected for an extension-less stem"
        );

        let body = format!(
            r#"
name = "python-runtime"
enabled = true
command = '{}'
"#,
            batch.display()
        );
        let error =
            Config::from_toml_str(&with_worker(&body)).expect_err("a .cmd command must be refused");
        assert!(
            error.to_string().contains("batch file"),
            "the error must name the reason: {error}"
        );
    }

    #[cfg(windows)]
    #[test]
    fn a_stem_that_exists_without_any_extension_is_preferred_over_the_extension() {
        // The literal file wins: adding `.exe` to something that already exists
        // would silently switch which binary runs.
        let (directory, _name) = executable_in_temp_dir("pathext-literal");
        std::fs::write(directory.join("literal-stem"), b"not a real image").expect("write");
        let found = in_directory(&directory.join("literal-stem"), "literal-stem");
        assert_eq!(
            found.expect("resolved"),
            directory.join("literal-stem"),
            "the exact path must win over an extension guess"
        );
    }
}
