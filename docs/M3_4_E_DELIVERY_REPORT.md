# M3.4-E Delivery Report: Worker Supervisor Wiring into engine-server

Status: **M3.4-E COMPLETED WITH TECHNICAL DEBT**

Scope: wire the already accepted `quant-worker-supervisor` (M3.4-A/B/C/D) into
`quant-engine-server` so the production process can start, observe and stop
supervised workers, with real-child integration tests and full CI.

## 1. Authorized baseline

- Task authorization: M3.4-E task book, 2026-12-12.
- Repository: `ILRI7512/quant-platform`, branch `main`.
- Authorized baseline: `e83af03eec23bcece50eb4f21c715c9cbb7c506f`.
- Baseline was verified against remote `origin/main` before any edit. The local
  worktree was clean at that commit.
- No M3.4-F work, no Journal/Replay/Recovery/Push Channel behavior change, no
  Ruleset or visibility change, no history rewrite.

## 2. Final main HEAD

- Code-bearing final `main`: `4bb2304fb9fea638b6a988de432bcf3a075e37b7`
  (merge commit of PR #9).
- Parent commits: `e83af03eec23bcece50eb4f21c715c9cbb7c506f` and
  `395460652ea8d79f419b1cd59088ed928d69e480`.
- This report is merged by a separate docs-only PR. Because a report cannot know
  its own merge SHA before it is merged, the exact post-report `main` HEAD is
  stated in the final delivery answer; the only difference is this document.
- Local `main` was fast-forwarded to `4bb2304`; the local worktree was clean
  after the merge (`git status --short` empty).

## 3. Implementation commits

| Commit | Parent | Purpose | Size |
| --- | --- | --- | --- |
| `ec2af26ddd93e7bd99fce83b0e03efb95e98d73e` | `e83af03` | Wire the supervisor into engine-server, add baseline/debt docs and E-01..E-14 integration tests | 9 files, +1585/−50 |
| `395460652ea8d79f419b1cd59088ed928d69e480` | `ec2af26` | Strengthen E-04: prove that an already-Ready worker is reaped, not only the failed one | 1 file, +7/−3 |

The implementation commit is the reviewable unit; the second commit is a
test-only strengthening found while reviewing E-04 and is included in PR #9.

## 4. Pull request and merge

- PR: #9, `https://github.com/ILRI7512/quant-platform/pull/9`.
- GitHub PR id: `5791366822`.
- Source branch: `m3.4-e-worker-wiring`.
- Merge method: merge commit, no force push, no required-check bypass.
- Merge commit: `4bb2304fb9fea638b6a988de432bcf3a075e37b7`.

## 5. Code changes and statistics

`git diff --stat e83af03..4bb2304`:

```
 Cargo.lock                                       |   1 +
 crates/engine-server/Cargo.toml                  |   1 +
 crates/engine-server/src/lib.rs                  |   2 +
 crates/engine-server/src/main.rs                 |  96 ++--
 crates/engine-server/src/runtime.rs              | 310 +++++++++++++
 crates/engine-server/src/workers.rs              | 490 ++++++++++++++++++++
 crates/engine-server/tests/worker_integration.rs | 566 +++++++++++++++++++++++
 docs/M3_4_E_BASELINE.md                          | 158 +++++++
 docs/TECHNICAL_DEBT.md                           |  15 +-
 9 files changed, 1589 insertions(+), 50 deletions(-)
```

- `crates/engine-server/src/workers.rs` (new, 490 lines): `WorkerManager`,
  startup, health registry, bounded concurrent shutdown, shutdown report.
- `crates/engine-server/src/runtime.rs` (new, 310 lines): `RunningEngine`
  startup/shutdown ownership and ordering.
- `crates/engine-server/src/main.rs`: entry point now uses `RunningEngine`,
  signal handling, gRPC failure handling, honest shutdown logging.
- `crates/engine-server/src/lib.rs`: exports the two new modules.
- `crates/engine-server/Cargo.toml`, `Cargo.lock`: workspace dependency on
  `quant-worker-supervisor` only; no third-party crate added.
- `crates/engine-server/tests/worker_integration.rs` (new, 566 lines): 13
  real-child integration tests.
- `docs/M3_4_E_BASELINE.md` (new, 158 lines), `docs/TECHNICAL_DEBT.md`.

No file from `crates/worker-supervisor` was modified. A/B/C/D mechanisms are
reused unchanged.

## 6. Worker ownership

- `RunningEngine` is the single owner of `WorkerManager`.
- `WorkerManager` holds the only `WorkerHandle` values, in configuration order.
- The OS child is owned by the supervisor's own OS thread and its current-thread
  Tokio runtime. `RunningEngine` never owns a `Child` and never clones one.
- No request handler, gRPC task, push task or log-drain task holds a
  `WorkerHandle`. The log drain tasks receive only the bounded log receiver.
- `RunningEngine` is not cloneable. Startup returns a single value; there is no
  path that creates a second owner or a second supervisor thread per worker.

## 7. Startup and failure handling

Startup order in `RunningEngine::start`:

1. Build the health registry and `EngineApp`; emit lifecycle `starting`.
2. Bind the gRPC listener.
3. `WorkerManager::start_all` starts every enabled worker in configuration
   order, each waiting for a valid protocol-1 `hello` under the configured
   `start_timeout_ms`.
4. Start the WebSocket push channel if enabled.
5. Emit lifecycle `running` and start the gRPC accept loop.

Failure policy: **fail fast**.

- Any enabled worker that fails its handshake returns an explicit
  `WorkerStartError { component, source, cleanup }`.
- Workers already started are stopped concurrently and reaped before the error
  is returned; cleanup failures are reported in the same error.
- If binding the push channel fails after workers started, workers are shut
  down before startup fails.
- No worker is reported healthy before its `hello`; no failure is swallowed and
  no degraded "start anyway" mode is introduced.

Rationale: the health aggregator is worst-case biased, and this phase has no
restart loop. Starting a server whose configured worker is permanently dead
would advertise a permanently unhealthy engine. Failing startup is the honest
outcome and matches the existing engine-server startup semantics.

## 8. Health state mapping

Worker states are projected by the existing supervisor `WorkerState::report`;
M3.4-E does not invent a second vocabulary.

| Worker state | Health | Detail |
| --- | --- | --- |
| `Starting` | `Degraded` | `starting (attempt N)` |
| `Ready` | `Serving` | `ready, pid N` |
| `Stale` | `Degraded` | `no heartbeat for <duration>` |
| `Exited` | `Down` | `exited with code N, restart not scheduled` |
| `CrashLoop` | `Down` | `crash loop: ...` |
| `Stopping` / `Stopped` | `Down` | `stopped by operator` |
| `StopFailed` | `Down` | `stop failed: <failure>` |
| `Failed` | `Down` | `failed: <reason>` |

Additional engine-server behavior:

- A closed worker state channel while the last value is `Starting`, `Ready`,
  `Stale` or `Stopping` is mapped to
  `StopFailed { SupervisorGone }` and therefore `Down`. The last `Ready` value
  is never kept as if it were still true.
- A poisoned registry lock reports component `worker-registry` as `Down`.
- Health reads use synchronous `watch::Receiver::borrow()`, so the
  synchronous `HealthProbe::snapshot` never awaits or blocks on an async lock.
- No automatic restart was added.

## 9. Shutdown order and timeout semantics

`RunningEngine::shutdown` is the only shutdown path:

1. Send the gRPC stop signal.
2. Join the gRPC task with a 10 s bound; a timeout or join failure is reported.
3. `push.shutdown()` and join the push channel.
4. Shut down all workers concurrently, waiting for the real `StopReport`.

Worker deadline: `grace_shutdown_ms + grace_terminate_ms + 5 s`, clamped to a
60 s hard upper bound. A worker that exceeds it is reported as
`report: None, timed_out: true`; this never means "stopped".

`WorkerShutdownReport` exposes `all_stopped()` (every entry has a real
`stopped()` report) and `any_failed()` (timed out, natural exit, or failed
stop). Normal stop, natural exit and forced termination remain distinguishable
through the supervisor's `StopReport`.

- Repeated `shutdown()` returns the cached report and does not stop anything
  twice.
- Dropping `RunningEngine` only requests stop; it does not claim, log or report
  that wait/reap finished. The supervisor thread still performs the stop.
- A cancelled caller shutdown does not abandon the worker: D-40's ownership is
  unchanged and E-12 proves the child is reaped after the caller future is gone.
- One slow worker cannot prevent the others: shutdown uses `join_all` over
  independent worker futures.

## 10. E-01 to E-16 results

All critical lifecycle tests use real Python child processes; nothing mocks
process creation, handshake, heartbeat, stop or wait.

| Test | Result | Evidence |
| --- | --- | --- |
| E-01 engine starts and waits for Ready | PASS | real gRPC connect after start; health `Serving`; clean stop + pid gone |
| E-02 worker start failure is explicit | PASS | handshake timeout names the worker; failed pid gone |
| E-03 malformed handshake never Ready | PASS | `protocol error`; pid reaped |
| E-04 partial startup failure cleanup | PASS | failed worker and already-Ready worker both reaped; cleanup reported |
| E-05 healthy heartbeat | PASS | `Serving` after 250 ms |
| E-06 missing heartbeat | PASS | `Degraded`, detail contains `no heartbeat`; overall `Degraded` |
| E-07 natural exit | PASS | `Down`, detail contains `exited`; not reported healthy |
| E-08 StopFailed propagation | PARTIAL | Mapping implemented; `stop_failed_keeps_its_diagnostic` unit test proves `Down` + detail. No real subprocess StopFailed injection on this platform (D-41), so no real-child E-08 exists. |
| E-09 graceful shutdown | PASS | real `StopReport`, not forced, `all_stopped`; pid gone |
| E-10 ignore graceful stop | PASS | forced termination proven; pid gone |
| E-11 one slow worker does not block others | PASS | both workers stopped; slow one forced |
| E-12 cancelled shutdown does not abandon | PASS | 1 ms cancel, drop engine, child still reaped |
| E-13 repeated shutdown | PASS | same worker count, elapsed and stop status |
| E-14 expired deadline | PASS | `timed_out=true`, `report=None`, `any_failed`, child alive before drop |
| E-15 existing real_process | PASS | `cargo test -p quant-engine-server --test real_process` 7 passed |
| E-16 A/B/C/D regression | PASS | full workspace green, supervisor suites unchanged |

Command: `cargo test -p quant-engine-server --test worker_integration` =>
13 passed, 0 failed, 0 ignored, 5.57 s (parallel).

## 11. A/B/C/D regression

Full workspace: `cargo test --workspace` => exit 0, **442 passed, 0 failed,
0 ignored** (425 previous + 17 new: 13 integration + 4 unit). The final
test-only commit was re-run: exit 0.

Worker supervisor suites were not modified and remained green:

- supervisor lib: 27
- lifecycle: 16
- logging: 14
- runtime (D-40): 8
- spawn: 12 (Linux 11; A-12 is Windows-only)
- explicit `cargo test -p quant-worker-supervisor`: 77 passed

Other suites include engine-server 107, push_channel 44, real_process 7.

## 12. engine-server real_process

`cargo test -p quant-engine-server --test real_process` => 7 passed, 0 failed,
5.15 s, exit 0. No assertion was weakened and no test was ignored.

## 13. Five required CI jobs

### 13.1 Pull request run

Run `48970057185` (pull_request, head `3954606`) completed **success**:

| Job | Id | Result | Window (UTC) |
| --- | --- | --- | --- |
| Rust | 150618594541 | success | 11:42:39–11:44:58 |
| Linux Rust | 150618594749 | success | 11:42:39–11:43:30 |
| Python | 150618595045 | success | 11:42:39–11:44:51 |
| Web | 150618594949 | success | 11:42:39–11:43:38 |
| End-to-end (real processes) | 150619245946 | success | 11:45:00–11:48:53 |

### 13.2 Branch push run

Run `48970053498` (push, head `3954606`) completed **success**: Rust
150618582219, Linux Rust 150618582401, Python 150618582510, Web 150618582472,
End-to-end 150619185424.

### 13.3 Merge run

Run `48970863856` (push, head `4bb2304`) completed **success**:

| Job | Id | Result | Window (UTC) |
| --- | --- | --- | --- |
| Rust | 150621121618 | success | 11:51:33–11:54:04 |
| Linux Rust | 150621121370 | success | 11:51:32–11:52:37 |
| Python | 150621121406 | success | 11:51:33–11:53:49 |
| Web | 150621121161 | success | 11:51:33–11:52:42 |
| End-to-end (real processes) | 150621844980 | success | 11:54:06–11:57:36 |

No required check was bypassed, no job was skipped, and no unrelated runner
failure was hidden. There was no rerun in this round.

## 14. D-44 conclusion

D-44 remains **open (P3)**; it is a process-internal supervision boundary, not a
correctness defect introduced here.

- Normal shutdown: the real `StopReport` proves stop and reap.
- Supervisor thread panic: the state channel closes; the health probe maps an
  active last state to `StopFailed { SupervisorGone }` => `Down`, and shutdown
  reports a timeout/no report rather than a fabricated `Stopped`. The child is
  killed by `kill_on_drop(true)`, but no waiter remains to reap it.
- Whole host process killed: no in-process code can reap; an OS or external
  supervisor is required.

M3.4-E does not add an external daemon and does not claim reaping after the host
process is force-killed. The production guarantee remains: **while the host
process is alive, normal shutdown stops and reaps; supervisor death is
observable as Down, not Ready.**

## 15. Retained technical debt and impact

| Debt | Severity | State | Impact / condition |
| --- | --- | --- | --- |
| D-41 | P3 | open | No portable real kill/wait failure injection; E-08 is mapping-tested, not real-child tested. |
| D-42 | P2 | open | Shared 256-slot bounded log queue; M3.4-E only drains it and discards payload, so dropped-log behavior is unchanged. Any consumer requiring per-stream delivery needs a new decision. |
| D-44 | P3 | open | Supervisor panic / host kill cannot be reaped in-process; see §14. |
| D-28 | — | closed in M3.4-D | Linux Rust job covers workspace and supervisor real-process tests. |
| D-39 | P2 | open | Journal/Replay client audit, 0 direct worker-spawn blockers; untouched. |

No new P0 or P1 debt was added. Local toolchain: Python 3.13.5, Node 24.15.0,
cargo 1.97.1, PowerShell 7.6.7; CI uses Python 3.11 / Node 22 and passed, so the
version difference is not a blocker.

## 16. Scope audit

- Only 9 files changed; all are engine-server, `Cargo.lock`, or the two docs.
- No `crates/worker-supervisor` change; A/B/C/D behavior untouched.
- No Journal, Replay, Recovery or Push Channel logic change.
- No MT5 protocol or strategy engine change.
- No visibility, Ruleset, required-check, tag or Git-history change.
- No force push; the branch was fast-forwarded by normal pushes.
- No third-party dependency added; only the existing workspace crate.
- No new process-management framework, no multi-worker scheduler, no auto
  restart.
- Local worktree after implementation: clean at `3954606`; after merge:
  clean at `4bb2304`.

## 17. Rollback

The change is a normal merge commit, so rollback does not rewrite history:

1. Create a branch from current `main`.
2. `git revert 4bb2304fb9fea638b6a988de432bcf3a075e37b7` (or revert the two
   implementation commits in order).
3. Run the five CI jobs through a PR and merge the revert.

Effect: engine-server returns to its previous inline startup, which did not own
workers; `config.workers` entries become unused at the engine level again. The
supervisor crate and all its tests are unaffected. No data, journal or channel
state is migrated by this change, so rollback has no data migration step.

## Conclusion

**M3.4-E COMPLETED WITH TECHNICAL DEBT**

engine-server now starts every enabled worker only after a protocol-1 hello,
exposes real worker health, and stops workers concurrently with a bounded
deadline and a truthful report. Real Python child processes prove startup,
health, graceful stop, forced stop, cancellation, idempotence and timeout
behavior. The five required CI jobs pass on both the PR head and the merge
commit. D-41, D-42 and D-44 remain recorded technical debt; none is a current
production correctness blocker.

This task does not authorize M3.4-F or any further phase.
