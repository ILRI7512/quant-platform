# M3.4-E Fix Delivery Report: Startup Cleanup (FIX-01) and Empty Shutdown Semantics (FIX-02)

Status: **M3.4-E FIX COMPLETED**

Scope: the two point fixes authorized after M3.4-E acceptance. No M3.4-F work,
no Journal/Replay/Push behavior change, no worker-supervisor A/B/C/D mechanism
change, no visibility, license, Ruleset or history change.

## 1. Authorized baseline

- Task authorization: M3.4-E follow-up fix task book, 2026-12-12.
- Repository: `ILRI7512/quant-platform`, branch `main`.
- Authorized baseline and verified remote `origin/main`:
  `a2ec3dd4db6de45a64b10be904690af865cc30a1`.
- The local worktree was clean at the baseline before the fix branch was cut.
- Only FIX-01 and FIX-02 were implemented. No other technical debt was changed.

## 2. Final main HEAD

- Implementation commit:
  `84738c89b4be230839b8e0fab2369613c4a9ee1b`, parent
  `a2ec3dd4db6de45a64b10be904690af865cc30a1`.
- Code-bearing final `main` (merge commit of PR #11):
  `13b65ecc3d0673fe3c4fdd4d32501b3715e849c7`.
- Merge parents: `a2ec3dd4db6de45a64b10be904690af865cc30a1` and
  `84738c89b4be230839b8e0fab2369613c4a9ee1b`.
- This report is delivered by a separate docs-only PR. A report cannot contain
  its own future merge SHA, so the exact final `main` after the report PR is
  stated in the delivery answer. The only difference is this document.
- Local `main` was fast-forwarded to `13b65ec`; the worktree was clean
  (`git status --short` empty) and `HEAD` matched `origin/main`.

## 3. Files and diff

`git diff --stat a2ec3dd..13b65ec`:

```
 crates/engine-server/src/runtime.rs              | 132 ++++++++++++++++----
 crates/engine-server/src/workers.rs              | 100 ++++++++++++++++--
 crates/engine-server/tests/worker_integration.rs | 146 ++++++++++++++++++-----
 3 files changed, 317 insertions(+), 61 deletions(-)
```

| File | Purpose |
| --- | --- |
| `crates/engine-server/src/runtime.rs` | Move deterministic push-listener parse/bind before `WorkerManager::start_all`; retain detailed worker cleanup in the residual startup error; add empty-engine unit tests. |
| `crates/engine-server/src/workers.rs` | Make empty shutdown vacuous-clean while preserving timeout/non-Stopped failures; add five unit tests. |
| `crates/engine-server/tests/worker_integration.rs` | Parameterize the generated config for WebSocket on/off; add e17 (rejection before any child) and e18 (WebSocket plus real worker lifecycle). |

Only these three files changed. No Cargo manifest, lockfile, workflow, Ruleset,
README, LICENSE or dependency file was touched.

## 4. FIX-01: root cause and coverage

### Baseline defect

At baseline `RunningEngine::start` spawned every configured worker first and
only then called `push_bind_address` and `bind` for the WebSocket listener. An
invalid WebSocket host string or a taken port therefore failed **after** valid
children already existed. The bind-failure branch called `workers.shutdown()`
but discarded every per-worker result and embedded only
`all_stopped={bool}`, while the later `serve_push_on` failure had the same
boolean-only diagnostic. A timeout or a real `StopFailed` could be hidden
behind `false` without naming the worker.

### Fix

- `crates/engine-server/src/runtime.rs:138-151` now parses and binds the push
  listener **before** `WorkerManager::start_all` at line 153. An invalid address
  or an occupied port returns from startup with no child ever spawned; the bound
  listener is a local value and is dropped on the error path.
- `crates/engine-server/src/runtime.rs:158-170` keeps the only remaining
  post-worker push failure path (`serve_push_on`, whose secure-epoch failure is
  non-deterministic). That path still calls `workers.shutdown().await`, which
  waits for the real `StopReport` and is bounded by the existing shutdown
  deadline; it does not treat a Drop request as reaped.
- `worker_cleanup_summary` (`crates/engine-server/src/runtime.rs:84-107`)
  reports `all_stopped`, `any_failed`, elapsed `timeout`, and for every entry
  the component, PID, `timed_out` flag and full `StopReport` (or `none`).
  The original `serve_push_on` error is preserved as the primary anyhow error;
  cleanup detail is attached as context, so neither is lost.
- Deterministic address/port failures are structurally eliminated rather than
  simulated. Because the task allows simplification when early parsing removes
  the window, no synthetic failure-injection abstraction was added.

### Behaviour

| Situation | Behaviour after the fix |
| --- | --- |
| Invalid WebSocket host | Startup error names the address; no worker is spawned; no PID file appears. |
| WebSocket port already taken | Bind fails before workers start; no child exists. |
| `serve_push_on` non-deterministic failure | Started workers are shut down and awaited; error contains original cause plus per-worker cleanup detail including timeouts and StopFailed states. |
| Worker start failure | Unchanged: fail-fast cleanup of already-started workers remains covered by e04. |

## 5. FIX-02: empty shutdown semantics

At baseline `WorkerShutdownReport::all_stopped` required
`!entries.is_empty()`. An engine configured with zero workers therefore
reported an unclean shutdown forever: `all_stopped == false`,
`any_failed == false`, `clean == false`.

The fix at `crates/engine-server/src/workers.rs:86-97` defines
`all_stopped` as "no entry is left unstopped", which is vacuously true for an
empty set. `any_failed` (`workers.rs:99-112`) remains false for the empty set
and still returns true for any timeout or any non-`Stopped` report. Non-empty
behaviour is unchanged:

- every entry `Stopped` => `all_stopped = true`, `any_failed = false`;
- any timeout, missing report or natural exit => `all_stopped = false`,
  `any_failed = true`.

The only production caller is `EngineShutdownReport::clean`
(`runtime.rs:52`), so the new vacuous truth makes a zero-worker engine clean
without weakening a populated report.

## 6. New tests and results

Unit tests in `crates/engine-server/src/workers.rs`:

- `an_empty_shutdown_report_is_clean` (line 504)
- `a_stopped_worker_keeps_the_existing_clean_semantics` (line 512)
- `a_timed_out_worker_is_still_a_failure` (line 523)
- `a_natural_exit_is_not_a_stopped_worker` (line 530)
- `one_failed_worker_among_several_determines_the_whole_report` (line 546)

Unit tests in `crates/engine-server/src/runtime.rs`:

- `an_engine_without_workers_is_clean_after_shutdown`
- `a_grpc_failure_still_makes_an_empty_engine_unclean`
- `cleanup_summary_retains_a_failed_worker_instead_of_a_boolean`

Integration tests in `crates/engine-server/tests/worker_integration.rs`:

- `e17_invalid_websocket_address_is_rejected_before_any_worker_spawns`
  (line 596): valid worker config plus host `localhost` (accepted by config
  validation, not a `SocketAddr`). Asserts the error contains
  `invalid websocket bind address` and the address, that no PID file exists
  immediately, and that none appears after 200 ms.
- `e18_websocket_and_worker_start_and_stop_together` (line 624): real Python
  worker plus enabled WebSocket listener; asserts the listener accepts TCP,
  `push_stopped`, `workers.all_stopped()`, `report.clean()`, and
  `assert_process_gone(pid)`.

All 15 integration tests passed in 5.71 s, including e01-e14 unchanged
(`D:/A-lianghua/quant-platform-tooling/fix-worker-integration.log`).

## 7. Real-child exit evidence

- e18 obtains the child PID from `engine.worker_pids()`, shuts the engine down,
  and calls `assert_process_gone(pid)`. On Windows this is a real `tasklist`
  probe; on Unix it probes the OS process table. The test passed.
- e17 proves the negative case at OS level: a valid worker spec that would create
  a PID file never runs, and the absence is checked twice across a 200 ms wait.
- e04 (pre-existing, unchanged) still proves cleanup of already-started workers
  when a later worker fails to start.
- No test was deleted, skipped or weakened. No mock supervisor is used for these
  lifecycle assertions.

## 8. Local full gate

Run at implementation commit `84738c8` (identical tree to merge `13b65ec`):

| Command | Result |
| --- | --- |
| `cargo fmt --all -- --check` | exit 0 |
| `cargo clippy --workspace --all-targets -- -D warnings` | exit 0 |
| `cargo test --workspace` | **452 passed, 0 failed, 0 ignored**, 26 suites |
| `cargo test -p quant-engine-server --test real_process` | 7 passed |
| `cargo test -p quant-engine-server --test worker_integration` | 15 passed, 5.71 s |
| `cargo test -p quant-worker-supervisor` | 77 passed |
| Python `pytest tests` | 115 passed, 10 skipped |
| Web `npm run typecheck` / `lint` / `build` | all exit 0; 178 modules, 412.90 kB JS |
| Web `npm test` | 256 passed, 28 skipped |
| `pwsh -NoProfile -File ./scripts/integration.ps1` | exit 0, all stages passed |

The workspace total rose from 442 to 452 because ten tests were added (eight
unit, two integration). No pre-existing test count changed.

## 9. Python, Web and end-to-end

- Python: 115 passed, 10 skipped in 2.71 s.
- Web: 12 test files, 10 passed and 2 skipped; 256 passed, 28 skipped. The
  `ECONNREFUSED 127.0.0.1:3000` stderr line is the existing expected output of
  a negative-path test, not a failure.
- Windows E2E `scripts/integration.ps1`: engine start, Python live 125 passed,
  Web live 277 passed / 7 skipped, journal eviction 2 passed, server crash 21
  passed / 5 skipped, auth gate 10 passed with 115 deselected, Web auth 24 with
  2 skipped, `All integration stages passed`.

These local runs use Python 3.13.5 / Node 24.15.0; CI uses Python 3.11 /
Node 22, and the required CI jobs independently passed on the merged commit.

## 10. Pull request, merge and required checks

- PR: #11, `https://github.com/ILRI7512/quant-platform/pull/11`, id
  `5792026447`.
- Source branch: `m3.4-e-fix-01-02`, no force push, no Ruleset bypass.
- Merge method: merge commit
  `13b65ecc3d0673fe3c4fdd4d32501b3715e849c7`.

PR run `48976491080` (event `pull_request`, overall success,
12:52:32-12:58:38Z):

| Job | ID | Result | Window (UTC) |
| --- | --- | --- | --- |
| Linux Rust | 150639040410 | success | 12:52:35-12:53:23 |
| Web | 150639040751 | success | 12:52:35-12:53:26 |
| Python | 150639040794 | success | 12:52:35-12:55:18 |
| Rust | 150639040924 | success | 12:52:35-12:55:03 |
| End-to-end (real processes) | 150639860840 | success | 12:55:20-12:58:38 |

Merge run `48977109790` on `main` at `13b65ec` (overall success,
12:59:23-13:05:35Z):

| Job | ID | Result | Window (UTC) |
| --- | --- | --- | --- |
| Linux Rust | 150641043945 | success | 12:59:25-13:00:25 |
| Web | 150641044068 | success | 12:59:26-13:00:35 |
| Rust | 150641044093 | success | 12:59:26-13:01:28 |
| Python | 150641044126 | success | 12:59:25-13:02:50 |
| End-to-end (real processes) | 150642095285 | success | 13:02:52-13:05:35 |

## 11. Technical debt

- No new technical debt was introduced.
- D-39 (journal/replay audit scope, P2), D-41 (no portable real StopFailed
  injection, P3), D-42 (shared 256-entry log queue, P2) and D-44
  (process-internal panic cannot be reaped, P3) remain open and were not
  expanded into this task.
- FIX-01 removed one source of false confidence rather than adding a new
  abstraction: deterministic startup failures now cannot create an orphan, and
  the residual non-deterministic path exposes its cleanup detail.

## 12. Scope check

Confirmed unchanged or untouched:

- No file under `crates/worker-supervisor` changed.
- No `WorkerHandle` ownership, supervision thread, heartbeat or state-machine
  semantic changed.
- No protocol, Journal, Replay, Recovery, Push Channel logic, config schema,
  MT5, strategy or Risk change.
- No dependency added; `Cargo.toml` and `Cargo.lock` unchanged.
- No visibility, LICENSE, Ruleset, branch-protection or history change; no force
  push.
- M3.4-F was not started.

## 13. Risk, rollback and D33 compatibility

Risks:

- The WebSocket port is reserved slightly earlier, before workers start. It is
  released on failure because the listener is dropped; a client connecting in
  that short window is queued by the kernel and served only after workers become
  Ready, which preserves the original "no half-started engine" property.
- The residual startup error can be verbose (one `StopReport` per worker), but
  it is bounded by the number of configured workers and contains no secrets.
- Zero-worker clean semantics is observable by embedders. The only production
  caller is `EngineShutdownReport::clean`; tests assert gRPC failure still
  makes an empty engine unclean.

Rollback:

- Revert `84738c8` through a normal PR (or revert merge
  `13b65ec` with `-m 1`). The change is three files and one commit; no data
  migration or on-disk state is involved. No force push is needed.

D33 compatibility:

- D33-A..F boundaries are untouched: client resync, epoch and journal behavior
  are unchanged.
- The change is confined to engine-process startup ordering and shutdown
  reporting; no wire message, persisted format or recovery decision changes.

## 14. Worktree, remote and conclusion

- Final `main`: `13b65ecc3d0673fe3c4fdd4d32501b3715e849c7`.
- Local `main` fast-forwarded to the merge commit; worktree clean; no untracked
  files; local and remote synchronized.
- PR #11 merged normally after all five checks succeeded on the PR and again on
  `main`.

Conclusion: **M3.4-E FIX COMPLETED**.
