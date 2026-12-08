# ADR-0015 — Worker processes are supervised by the engine over stdio, and health reuses `HealthSnapshot`

- Status: Accepted
- Date: 2026-12-08
- Accepted: 2026-12-08
- Milestone: M3 (worker lifecycle foundation)

## Context

`docs/M2_TECHNICAL_DEBT_AUDIT.md:363` records **D-09**: the Python runtime is a
gRPC client library, not a process. `python/quant_runtime/src/quant_runtime/__main__.py`
exposes three one-shot subcommands (`check`, `version`, `stream`) and exits. There
is no supervisor, no signal handling, no reconnect loop.

M3 needs a long-lived Python participant for two independent reasons:

1. **MT5 Connector** must be an independent process (`docs/ARCHITECTURE.md`);
   the engine may not host it in-process, and the connector may not be a library
   the engine links.
2. **The backtest worker** already has an ADR — ADR-0010 spawns it as an OS
   process, started by *the Python runtime's* supervisor, over stdio, with
   newline-delimited JSON. Today that supervisor does not exist.

So the missing piece is not "a way to run Python" but **a process model**: who
starts a worker, who proves it is alive, who notices it died, who decides to
restart it, who stops it in the right order, and where its state surfaces.

Four facts constrain the answer:

- **No cross-process event bus.** ADR-0008 is Accepted but explicitly
  unimplemented in M2/M3; adding a broker or an IPC bus here would violate it.
- **`HealthSnapshot` already has the right shape.**
  `crates/engine/src/health.rs:57` is `BTreeMap<String, ComponentReport>` with a
  worst-case `overall()` rule (`:102`). Multi-process reporting is what it was
  designed for; a second "worker status" model would be a duplicate.
- **`HealthProbe` is the seam, and it has exactly one implementation (D-20).**
  `crates/engine-api/src/usecases/mod.rs:55` declares the trait;
  `EngineApp::with_health_probe` (`crates/engine-api/src/app.rs:33`) is the
  injection point already used by tests.
- **A worker that dies silently is worse than no worker.** `CoreOnlyProbe`
  (`crates/engine-api/src/usecases/mod.rs:131`) already states the rule this ADR
  inherits: a dependency that was never contacted is never reported as serving.

## Decision

### 1. The supervisor is a Rust component, in its own crate

`crates/worker-supervisor`, depending on `quant-engine-api` (for `HealthProbe`)
and `quant-engine` (for `Health`/`ComponentReport`). `quant-engine-server`
depends on it and wires it at the composition root.

Dependency direction is unchanged and acyclic:

```text
engine-server -> worker-supervisor -> engine-api -> engine
```

`crates/engine` and `crates/engine-api` are **not modified**. The supervisor does
I/O, so it may not live in either of them; it is also not transport, so it does
not belong in `engine-server`, which stays a thin adapter layer (ADR-0002).

### 2. The channel is the child's stdio — no socket, no port, no broker

Same reasoning ADR-0010 already applied to the backtest worker, and it is worth
restating because it is the whole reason this decision is cheap:

- No listen backlog, no port allocation, no port-race test flake (D-12).
- No authentication surface: the child is reachable only through handles the
  parent owns.
- The worker dies with the parent (pipe close), so a crashed engine cannot leave
  an orphan holding a device connection.
- Nothing to expose on a network interface, which matters for a local-first
  product (`docs/SECURITY.md`).

Streams: **stdin** carries control (one JSON object per line), **stdout** carries
status (one JSON object per line), **stderr** carries human logs. No third
channel, and no bidirectional framing protocol over one stream.

**No protobuf, no new RPC, no protocol-version bump.** The worker's
engine-facing traffic stays ordinary gRPC calls as a client. Introducing a
proto service for "worker status" would version the wire for a fact the health
snapshot can already carry.

### 3. Health is the existing model, filled by a second `HealthProbe`

`WorkerSupervisor` implements `HealthProbe`. Each configured worker contributes
exactly one `ComponentReport`:

| Supervisor state | `Health` | `detail` |
| --- | --- | --- |
| never started / disabled | *(not recorded)* | — |
| starting, within startup deadline | `Degraded` | `starting (attempt 1)` |
| ready, heartbeat fresh | `Serving` | `ready, pid 1234` |
| heartbeat stale, process alive | `Degraded` | `no heartbeat for 7.5s` |
| exited, restart pending | `Down` | `exited with code 1, restart in 2s` |
| exited, restart budget exhausted | `Down` | `crash loop: 5 failures in 60s` |
| stopping / stopped | `Down` | `stopped by operator` |

A disabled worker is **absent**, not `Serving` — the `CoreOnlyProbe` rule. The
overall verdict is the existing worst-case `overall()`, so one dead worker makes
the platform `Down` without any new aggregation rule.

`detail` is a single human-readable string, bounded to 200 bytes, and is
**redacted** with `crates/engine-api/src/redact.rs:78` before it is stored: it
may quote child stderr, and child stderr may quote anything.

### 4. Protocol on stdout: versioned, minimal, one object per line

```json
{"type":"hello","protocol":1,"worker":"python-runtime","version":"0.1.0","pid":4242}
{"type":"heartbeat","seq":17,"at":"2026-12-08T14:00:00Z","status":"serving","detail":""}
{"type":"log","level":"warn","message":"reconnect attempt 2"}
{"type":"bye","reason":"shutdown requested"}
```

Rules, each of which is a test:

- `hello` is the **first** line and the only mandatory one. Missing, malformed,
  or `protocol` other than `1` → the worker never becomes ready.
- `protocol` is an integer, versioned here, and independent of
  `PROTOCOL_MAJOR`/`PROTOCOL_MINOR` (`crates/proto-gen/src/lib.rs`): it is a
  supervisor↔worker contract, not the platform wire contract.
- `heartbeat.at` is informational. Liveness is measured by **arrival**, against
  the local monotonic clock, because a child clock is not a trust boundary.
- A line longer than `max_line_bytes` (8 KiB) is truncated and the overrun
  counted; it is never buffered without bound.
- Unknown `type` and unknown fields are ignored, so a newer worker can talk to
  an older supervisor without a version negotiation.
- `log` lines are forwarded to the engine's tracing subscriber with
  `worker=<name>`, redacted, and **not** accumulated in memory.

### 5. Restart is bounded, and a crash loop is a state rather than a retry storm

Backoff: base 1 s, factor 2, cap 60 s, ±20 % jitter, reset to base only after
60 s of continuous `Serving`. Budget: **5 starts per 300 s**; exhausting it moves
the worker to `crash loop` and stops restarting until an operator acts (restart
or config change). The budget is in the supervisor, not in a script, so it
cannot be bypassed by a worker that asks to be restarted.

Non-restartable exits: a child that exits 0 after `bye` (an orderly stop) and a
child stopped by the operator are not failures and do not consume budget.

### 6. Shutdown is ordered, and it is the supervisor's job to prove it happened

```text
request stop on stdin -> wait grace_shutdown_ms
  -> SIGTERM            -> wait grace_terminate_ms
  -> SIGKILL            -> join(); record exit status
```

The engine's own shutdown path (`crates/engine-server/src/main.rs`, after
`lifecycle("stopping")`) drives this, so workers stop **before** the process
exits and their exit is logged with the same audit trail as any other
lifecycle event. An abandoned child is a defect, not an acceptable outcome.

### 7. Security boundary

- The command and arguments come from the local config file only; no request can
  start a worker. `Config` is `deny_unknown_fields`-validated at startup.
- **No secret on a command line.** ADR-0010 already forbids it for the backtest
  job path; the same rule applies here, and it is the reason a credential is
  never an argument. A worker that needs the control-plane token inherits it
  from the environment, the same mechanism the engine itself uses
  (`AuthConfig::token_env`, `crates/engine/src/config.rs:83`).
- Child **stdout is parsed, never echoed raw**; child stderr is redacted before
  it reaches the log. A worker cannot launder a token into the engine log.
- The child runs as the same user with no privilege change. M3 adds no sandbox:
  a same-user process boundary is a fault-isolation tool here, not a security
  sandbox, and saying so is more honest than implying otherwise.

### 8. Two levels of supervision, one direction

```text
engine (Rust)
  └── supervises: python-runtime            (this ADR)
        └── supervises: backtest job        (ADR-0010, later milestone)
        └── hosts:      MT5 connector       (M3 Phase B)
```

The nesting is deliberate: ADR-0010's "the Python runtime's supervisor" is this
worker, so the backtest job is supervised by a process that is itself supervised.
Neither level may be collapsed, and neither may supervise upward.

## Consequences

### Ratification record

Status was **Proposed** from 2026-12-08 (when `docs/M3_IMPLEMENTATION_PLAN.md`
was drafted around it) and became **Accepted** on 2026-12-08, when the project
owner approved the M3 plan and the two structural choices it rests on: an
independent `worker-supervisor` crate, and child-process stdio JSONL as the
channel. The approval carries these boundaries, recorded so that a later
milestone cannot widen it by re-reading the decision:

- What is approved is the **architecture decision**, not a finished
  implementation. Acceptance does not assert that any of M3.2..M3.8 exists.
- The approval covers **M3.1 only** as the first coding increment. Every later
  task in §9.2 of the plan needs its own authorisation; this ADR may not be
  cited to start them.
- No broker, no NATS, no Redis, no message middleware — unchanged from
  ADR-0008, which M3 does not implement.
- No RBAC and no scope system. M3 keeps TLS, authentication, the existing
  authorization gate and least privilege, and leaves the extension path open
  without building it.
- `EngineEvent`, `HealthSnapshot`, `ComponentReport` and `HealthProbe` keep
  their current shape. The supervisor is a *second implementation* of
  `HealthProbe` (decision 3), not a second health model.

### M3.1 implementation record (config schema only)

M3.1 is the only task this acceptance covers, and it delivered exactly the
declarative half of decision 1:

- `crates/engine/src/config/workers.rs` defines `WorkerConfig` and
  `RestartConfig` with the defaults in `docs/M3_IMPLEMENTATION_PLAN.md` §3.1,
  plus `validate_workers`, the six rules, each named by a stable identifier
  (`name`, `heartbeat-window`, `start-timeout`, `command`, `restart-bounds`,
  `credentials`) that appears in the operator-facing error message together with
  the offending worker's name and index.
- `Config` gained `workers: Vec<WorkerConfig>` behind `#[serde(default)]`,
  so a configuration written before M3 loads unchanged.
- `enabled = false` short-circuits the command rule *before* any filesystem
  lookup, which is what makes "disabled has no side effect" observable rather
  than aspirational.
- Nothing in this record starts a process, opens a pipe or touches
  `HealthSnapshot`: M3.2 onwards still has to be built and authorised.

The one rule deliberately **not** implemented here is
`restart.max_delay_ms >= restart.base_delay_ms`. It is a real invariant, but it
belongs with the backoff code that reads both fields (M3.6); enforcing half of it
now would report a violation the supervisor cannot yet act on.

### Positive

- One mechanism serves MT5 Connector, the strategy runtime and the backtest job;
  M4-M6 inherit it instead of inventing three.
- D-09 closes with no new dependency beyond tokio features already in the tree
  (`process`, `io-util`), no proto change, and no version bump.
- D-20 closes as a side effect: `HealthProbe` gains a real second implementation
  with a real caller, and `/health` starts telling the truth about a dependency
  that was never visible before.
- Restart policy, timeouts and shutdown ordering are testable without a network,
  because the channel is a pipe.

### Negative

- A supervised process is not an isolated one: same user, same filesystem, same
  environment. This is fault isolation, not a sandbox (§7).
- Crash-loop detection is heuristic. A worker that fails every 6 minutes looks
  healthy forever; the budget only catches fast loops.
- The `detail` string is lossy. An operator who needs the last 50 stderr lines
  gets the engine log, not the health payload, and there is no `GetWorkerLogs`
  RPC — deliberately, until a UI needs one.
- Windows process semantics differ from POSIX: there is no SIGTERM, so
  `grace_terminate_ms` becomes a wait before `terminate()`, and a child that
  spawned grandchildren is not reaped as a group without a job object. M3
  accepts "the direct child is stopped"; grandchild reaping is deferred and
  recorded.

### Mitigation

- The grandchild gap is named, not hidden: a worker that must spawn children is
  responsible for stopping them on `bye`, and a test asserts the documented
  behaviour of the direct child only.
- Every timeout has a configured default and a test that a shorter value is
  actually honoured, so "5 s" in the config is not decoration (the D-21 lesson:
  a knob that changes nothing is worse than no knob).
- Startup deadline, heartbeat window and shutdown grace are all validated at
  config load, with the same `deny_unknown_fields` rigour as the rest of
  `Config`; a negative or zero value is a startup error, not a silent clamp.

## Rollback

Delete `crates/worker-supervisor`, the `[[workers]]` config block, and the
wiring call in `crates/engine-server/src/main.rs`. Nothing else references the
crate, `engine`/`engine-api` are untouched, and the engine reverts to
`CoreOnlyProbe` — which is exactly today's behaviour. The revert needs no data
migration because the supervisor stores nothing.

A partial rollback is also supported and is the expected path if only the Python
side is wrong: disable the worker in config (`enabled = false`), which removes
its `ComponentReport` and leaves the supervision code dormant.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| Run Python inside the Rust process (PyO3) | GIL inside the tokio runtime, an engine crash kills the connector, and a blocked connector blocks the control plane — the same three reasons ADR-0010 rejects it for backtests |
| Supervise over a TCP/Unix socket | Needs a port or a path, an auth decision, and a handshake; stdio needs none and dies with the parent |
| Add a `WorkerService` proto now | Versions the wire for a fact `HealthSnapshot` already carries; ADR-0003 forbids a service without a consumer |
| Put supervision in `engine-server` | Makes the adapter layer own a capability, and makes it untestable without a server; ADR-0002 keeps the adapter thin |
| Put supervision in `engine-api` | The application layer is transport-agnostic and I/O-light by design; process spawning is I/O |
| systemd / Windows Service / supervisord | Out of process scope, unportable across the two target OSes, and invisible to `/health` — the platform would not know its own worker state |
| Restart with a fixed 1 s delay | A worker that fails in 200 ms turns into a 5 Hz fork bomb; the crash-loop budget exists for this |
| Report a never-started worker as `Serving` | Fabricated health, which `SECURITY.md` and the no-mock-data rule both forbid |

## References

- `docs/ARCHITECTURE.md` §10 (decision table), ADR-0002, ADR-0003, ADR-0007,
  ADR-0008, ADR-0010
- `docs/M2_TECHNICAL_DEBT_AUDIT.md:363` (D-09), `:250` (D-04)
- `docs/ARCHITECTURE_DEBT_FOR_M3.md:307` (D-20), `:208` (D-16), `:232` (D-17)
- `crates/engine/src/health.rs:57,102`, `crates/engine-api/src/app.rs:33`,
  `crates/engine-api/src/usecases/mod.rs:55,131`,
  `crates/engine-api/src/redact.rs:78`, `crates/engine/src/config.rs:83`
