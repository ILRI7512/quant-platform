# M3.4-E Baseline: Worker Wiring into engine-server

- Date: 2026-12-12
- Repository: `ILRI7512/quant-platform`
- Authorization baseline: `e83af03eec23bcece50eb4f21c715c9cbb7c506f`
- Verified remote `refs/heads/main`: `e83af03eec23bcece50eb4f21c715c9cbb7c506f`
- Local branch: `main`, worktree clean before this document
- Scope of this baseline: read-only review of engine-server, the supervisor API and
  the existing test/CI surfaces. No production code was changed by the review.

## 1. Current engine-server lifecycle

| Stage | Code | Behaviour |
| --- | --- | --- |
| Process entry | `crates/engine-server/src/main.rs:25` | `#[tokio::main]` builds one multi-thread runtime for the whole process. |
| Config load | `main.rs:26-28` -> `crates/engine/src/config/mod.rs:371,387` | `Config::load` parses TOML and calls `validate()`; `workers::validate_workers` runs at `mod.rs:466`. A declared but unusable worker stops startup before any socket opens. |
| Application | `main.rs:35` -> `crates/engine-api/src/app.rs:16-24` | `EngineApp::new` installs `CoreOnlyProbe`. `EngineApp::with_health_probe` (`app.rs:33`) is the existing injection point for a real probe. |
| Serving parameters | `main.rs:48` -> `crates/engine-server/src/server.rs:76-115` | TLS is loaded before binding. A broken certificate aborts startup. |
| Listener bind | `main.rs:51-58`, `64-70`, `server.rs:304-326` | gRPC and optional WebSocket listeners are bound before serving. No worker is started today. |
| gRPC serve | `main.rs:77-84` -> `server.rs:115-164` | `serve_on_until` runs until the signal future resolves. |
| Shutdown | `main.rs:86-93` | Lifecycle events, `PushHandle::shutdown`, bounded `join`; process exits. |

There is no engine-server worker state, no owner of `WorkerHandle`, and no
`quant-worker-supervisor` dependency in `crates/engine-server/Cargo.toml`
today (the only workspace reference is `Cargo.toml:22`).

## 2. Configuration and validation

`Config.workers` is `Vec<WorkerConfig>` (`crates/engine/src/config/mod.rs:45`),
default empty. `validate_workers` enforces name, heartbeat window, start timeout,
restart bounds, credentials, cwd and command rules
(`crates/engine/src/config/workers.rs:315-340`). An enabled worker whose command
cannot be resolved already fails `Config::load`; an invalid handshake or a
missing runtime fails later, at spawn.

The supervisor consumes exactly this type:

- `SpawnSpec::from_config` (`crates/worker-supervisor/src/spawn.rs:117`)
- `LifecycleOptions::from_config` (`crates/worker-supervisor/src/lifecycle.rs:389`)

No parallel configuration model is needed.

## 3. Supervisor public API

`crates/worker-supervisor/src/lib.rs:43-57` re-exports the complete surface:

- `WorkerHandle::start(&WorkerConfig) -> Result<Self, SpawnError>`
  (`lifecycle.rs:231`) returns only after a valid protocol-1 hello.
- `current_state()`, `subscribe()`, `report(now)`
  (`lifecycle.rs:300-333`).
- `take_logs()` / `log_stats()` (`lifecycle.rs:324-338`).
- `shutdown(&mut self) -> StopReport` (`lifecycle.rs:345`), bounded by the
  worker's `grace_shutdown_ms` and `grace_terminate_ms`, and idempotent.
- `StopReport { state, forced, failure }` (`lifecycle.rs:146-153`);
  `stopped()` is true only for `WorkerState::Stopped`.
- `WorkerState` and its health projection `report(component, now)`
  (`crates/worker-supervisor/src/state.rs:47-199`).

Ownership is already unique: the `Child` lives on the per-worker supervisor OS
thread and runtime; the handle owns only watch channels, a command sender and the
bounded log receiver. M3.4-D (`D40-01..D40-08`) proves caller-runtime
destruction does not cancel stop/reap.

## 4. Health surface

`SystemUseCases::health()` (`crates/engine-api/src/usecases/mod.rs:96-99`)
returns the injected `HealthProbe` snapshot. `HealthSnapshot` is a BTreeMap of
`ComponentReport` and aggregates worst-case (`crates/engine/src/health.rs:76-97`).
An empty snapshot is `Down`, so a probe that records nothing cannot claim
health.

The natural projection is already implemented in the supervisor:
`WorkerState::report` maps `Starting` to `Degraded`, `Ready` to `Serving`,
`Stale` to `Degraded`, and `Failed`/`Exited`/`CrashLoop`/`Stopping`/
`Stopped`/`StopFailed` to `Down`. engine-server must not re-invent this table.

## 5. Shutdown and runtime order

`serve_on_until` uses `serve_with_incoming_shutdown`; when its future resolves
the gRPC accept loop stops. `PushHandle::shutdown` plus `join` is the existing
bounded (5 s) WebSocket stop. `WorkerHandle::shutdown` is independent of the
Tokio runtime and does not require the WebSocket or gRPC state, so workers can be
stopped after both listeners without destroying anything they need.

The one ordering constraint is that the worker manager must outlive the gRPC and
WebSocket stop path; it must not be a local inside a request or a short-lived
spawn. Holding it in `main` (or in a server owner returned to `main`) satisfies
that.

## 6. Existing test and CI coverage

| Surface | Evidence |
| --- | --- |
| engine-server real process | `crates/engine-server/tests/real_process.rs` (7 tests), CI job `rust` and `linux-rust` |
| in-process server harness | `crates/engine-server/tests/common/mod.rs` |
| supervisor spawn/lifecycle/logging/runtime | `crates/worker-supervisor/tests/{spawn,lifecycle,logging,runtime}.rs`; Linux job runs `--tests` explicitly |
| workspace | `cargo test --workspace` on Windows and Ubuntu |
| Python / Web / E2E | `.github/workflows/ci.yml` jobs `python`, `web`, `end-to-end` |

No engine-server test currently starts a worker. `config/dev.toml` and
`config/test.toml` declare no `[[workers]]`, so every existing test keeps the
same process tree.

## 7. Required architecture decision (one round)

**Decision: fail engine startup when any enabled worker fails to start.**

Reasons:

1. `WorkerState::Failed` is terminal in the current supervisor. There is no
   restart loop in this phase, so a failed worker cannot become Ready later;
   serving while health is permanently `Down` would accept work the platform
   cannot perform.
2. `HealthSnapshot::overall` is worst-case: one `Down` component already makes
   the platform Down. Starting the listeners would expose a control plane that
   every honest health call reports as Down.
3. The task forbids silently ignoring a worker start failure. Fail-fast is the
   only policy that needs no new degraded-mode state machine.
4. For multiple workers, start sequentially; if worker N fails, stop and reap
   workers 0..N-1 before returning the error. No partially started process tree
   is left behind.

**Shutdown:** stop all workers concurrently, each with its own deadline derived
from `grace_shutdown_ms + grace_terminate_ms + fixed margin`. A timed-out
observation is reported as `timed_out` with no report; it is never converted to
`Stopped`. One worker's timeout therefore does not block another's observation.

**Health:** one `WorkerHealthRegistry` holds cloned `watch::Receiver<WorkerState>`
values. `EngineHealthProbe` merges `CoreOnlyProbe` with each worker's existing
`WorkerState::report`. A closed state channel is reported `Down` (supervisor
thread gone) instead of repeating the last `Ready` value. This is the only new
health logic; the state mapping stays in the supervisor.

**Logs:** this phase takes the existing bounded receiver and drains it in a
background task, discarding payloads. The pipe readers therefore keep draining,
the queue is not left permanently full, and no log platform or retention is
added. D-42 remains open.

## 8. D-44 boundary

D-44 remains a process-lifetime boundary:

| Boundary | Observable in engine-server |
| --- | --- |
| Normal shutdown | Yes: `StopReport` from `WorkerHandle::shutdown`. |
| Supervisor thread panic | Partly: the state watch closes, so health becomes Down; `shutdown` observes `SupervisorGone`. The child may only have received `kill_on_drop`, not a reap. |
| Host process exit / OS kill | No: no in-process code runs. An external supervisor is required. |

The wiring must not claim reaping after host exit. `docs/TECHNICAL_DEBT.md`
D-44 stays open with this production impact.

## 9. Scope of M3.4-E

In scope: engine-server ownership, start, health probe, bounded shutdown, log
draining, integration tests E-01..E-16, docs, CI.

Out of scope: supervisor A/B/C/D changes, restart loop, multi-worker scheduling,
Journal/Replay/Recovery/Push Channel, new process supervisor, M3.4-F.
