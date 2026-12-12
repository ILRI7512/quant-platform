# M3.4-D Delivery Report: Worker Platform Verification and Lifecycle Closeout

- Date: 2026-12-12
- Repository: `ILRI7512/quant-platform`
- Authorization baseline: `5b138fa99c3d861df852b43c6849b92280c03e37`
- Implementation commit: `37df4a4104f5884e8df5ac877c9667288eb4d70f`
- Implementation PR: #7 (`M3.4-D: worker platform verification and lifecycle closeout`)
- Merge commit / final main HEAD (code): `e7fbe066bb9ed686891b2a3f9234e4e02b5b9c37`
- Worktree after merge: clean, `main...origin/main`

**Conclusion: M3.4-D COMPLETED WITH TECHNICAL DEBT.** D-40, D-43 and D-28 are
closed; D-39 is downgraded by written audit; D-41 and D-42 remain open with
recorded impact; D-44 records the remaining process-lifetime boundary. No P0/P1
blocker was found. The five CI Jobs passed on the merge commit.

## 1. Baseline and commits

The authorization baseline was verified before any edit:

| Item | Value |
| --- | --- |
| Repository | `D:/A-lianghua/quant-platform-post-migration-verify` |
| Branch | `main` |
| HEAD at start | `5b138fa99c3d861df852b43c6849b92280c03e37` (equal to authorization baseline) |
| Worktree at start | clean |
| Tags | `m2-lean-audit-checkpoint=9e736d7e5a831e91f526c9a28030a667e05ad68f`, `m2-p0-start=6e6923739f0c6720d9db5b30adba6fcd3a5f5aa5` |

The implementation was committed once on branch `m3.4-d-runtime-independence`
and merged normally through PR #7 (no direct push, no force push):

| Commit | Role | Parents |
| --- | --- | --- |
| `d6e8b3e` | M3.4-A.0 Linux CI baseline | `360b7cf` |
| `bb9daa8` | M3.4-A spawn | `5b04caa` |
| `6d5041c` | M3.4-B lifecycle | `a1a901b` |
| `37df4a4` | **M3.4-D implementation** | `5b138fa` |
| `e7fbe066` | **PR #7 merge (final main)** | `5b138fa`, `37df4a4` |

The implementation commit changed 7 files, `+700/-107`:

- `.github/workflows/ci.yml`
- `crates/worker-supervisor/src/lifecycle.rs`
- `crates/worker-supervisor/src/spawn.rs`
- `crates/worker-supervisor/tests/fixtures/worker_fixture.py`
- `crates/worker-supervisor/tests/lifecycle.rs`
- `crates/worker-supervisor/tests/runtime.rs` (new)
- `docs/M3_4_D_BASELINE.md` (new)

`docs/M3_4_D_BASELINE.md` records the A/B/C commit chain, the baseline CI Run
48956185091, the current code structure, the six debt entries and the scope of
this phase.

## 2. D-40: worker lifecycle outside the caller runtime

### 2.1 Original problem

Before this phase `WorkerHandle::start` did `tokio::spawn(supervise(...))` on
the caller's Tokio runtime. The coordinator task, the only owner of `Child`,
therefore lived inside the caller's runtime. Destroying that runtime silently
cancelled the coordinator: the child could be left unstopped or stopped without
being waited/reaped. `Drop` could not await, and adding a Drop timeout would
not create a reaper.

### 2.2 Concrete fix

`crates/worker-supervisor/src/lifecycle.rs` now creates one named OS thread per
`WorkerHandle`; that thread builds and owns an independent current-thread Tokio
runtime:

1. `WorkerHandle::start` creates the state watch (initial
   `WorkerState::Starting`), a bounded command channel, the `LogSink`, a
   `oneshot` start result and a `watch` outcome slot.
2. It starts `std::thread` named `worker-{component}` and waits for the
   start result. Only a successful `spawn` produces a handle; a spawn failure
   is returned as the typed `SpawnError`.
3. `run_supervisor_thread` builds
   `tokio::runtime::Builder::new_current_thread().enable_all()`, calls
   `spawn(&spec).await`, publishes `Ready`, runs `supervise(...)`, then
   publishes `Some(StopReport)` to the outcome watch.
4. `WorkerHandle` no longer stores the supervisor `JoinHandle`; it stores the
   outcome `watch::Receiver`.
5. `shutdown(&mut self)` requests stop, then awaits the outcome watch. A
   cancelled shutdown observer cannot cancel the thread; repeated shutdown
   calls observe and return the same report.
6. `Drop` only requests stop. It does not abort or detach the thread; the
   supervisor thread performs kill, wait and reap on its own runtime.
7. `spawn.rs` adds `Command::kill_on_drop(true)` as a last-resort kill if the
   supervisor thread panics before it can stop the child. This is explicitly a
   kill, not a reap, and is not presented as a lifecycle guarantee.

### 2.3 Ownership and responsibility

| Question | Answer |
| --- | --- |
| Unique owner of `Child` | The `supervise` stack running on the per-Worker supervisor thread. `Child` is never cloned or shared. |
| Who kills | The same supervisor stack: graceful stop first, forced termination after the stop grace. |
| Who waits/reaps | The same supervisor stack, after kill; the resulting `StopReport` is published through the watch. |
| Coordinator cancelled? | Only the external `shutdown()` observer can be cancelled. The supervisor task and thread keep running and still produce the report. |
| Caller runtime destroyed? | No effect. The supervisor uses its own runtime; stop/reap is still attempted and reported. |
| What is guaranteed? | While the host process is alive, each started Worker has exactly one kill/reap owner, no double wait, and `shutdown()` returns the real outcome. |
| What is not guaranteed? | Abrupt host-process exit (including OS kill) and supervisor-thread panic before stop. `kill_on_drop` may kill but cannot reap. |
| Independent process supervisor? | A per-Worker OS thread plus independent runtime, not a new global process manager. No new framework or external supervision service was introduced. |

### 2.4 Verification

New real-Python-child suite `crates/worker-supervisor/tests/runtime.rs`
contains eight tests, all bounded and all checking the OS process table:

| Test | Scenario |
| --- | --- |
| `d40_01_normal_shutdown_then_runtime_destroyed` | normal shutdown, then caller runtime destroyed |
| `d40_02_shutdown_in_progress_when_runtime_is_destroyed` | destroy runtime while shutdown is running |
| `d40_03_handle_dropped_while_runtime_stays_alive` | drop handle, caller runtime alive |
| `d40_04_handle_dropped_then_runtime_destroyed` | drop handle, then destroy runtime |
| `d40_05_cancelled_shutdown_observer_then_runtime_destroyed` | cancel the shutdown observer, then destroy runtime |
| `d40_06_multiple_shutdown_requests_share_one_outcome` | concurrent shutdown requests observe one outcome |
| `d40_07_natural_exit_then_runtime_destroyed` | natural child exit, then destroy runtime |
| `d40_08_forced_termination_outlives_runtime_destroyed` | forced termination while runtime is destroyed |

All eight passed locally (Windows) and on Linux CI. No mock spawn is used.

## 3. D-28 and D-39

### 3.1 D-28: Linux CI evidence — CLOSED

- Since M3.4-A.0, the optional `linux-rust` Job on `ubuntu-latest` runs
  `cargo test --workspace` and
  `cargo test -p quant-engine-server --test real_process`.
- M3.4-D adds an explicit
  `cargo test -p quant-worker-supervisor --tests` step, so Worker spawn,
  lifecycle, logging, runtime and reader settlement are compiled and executed on
  Linux, not only on Windows.
- Merge Run 48961920989, Job `Linux Rust` 150592867993 (started
  10:13:15Z, finished 10:14:14Z) ran the supervisor suites on Linux:
  lib 27 passed, lifecycle 16 passed, logging 14 passed, runtime 8 passed,
  spawn 11 passed; 0 failed. `spawn` is 11 rather than 12 because A-12 is a
  Windows-only `.cmd/.bat` rejection test.
- The same Linux Job runs the full workspace, including the four
  `#[cfg(unix)]` sites and `real_process`.
- Closure condition ("at least one Linux runner runs `cargo test` and an
  integration subset") is met. D-28 is marked closed in
  `docs/TECHNICAL_DEBT.md`.

### 3.2 D-39: historical matrix — retained, audited downgrade

The 40 historical items are S5 + R6 + F10 + G7 + C9 + K2 + M1. They belong to
Journal, Replay and client history (D-13/D-30), not to Worker spawn, lifecycle,
draining or reaping. The matrix count is itself inconsistent in history:
`docs/JOURNAL_GAP_PROTOCOL.md` §10 heading says 34 while its table lists 40;
`docs/M3_4_PRECONDITIONS.md` §4 counts 40.

Existing evidence covers S-01…S-05, the B-3 subset, G-01…G-06, K-01…K-02 and
C-01…C-28. M3.4-D did not mechanically rerun the remaining historical snapshots;
the audit found **zero** items directly related to this phase's subject. Per the
D-39 release condition, this written downgrade is allowed. D-39 stays open at
S3/P2 and is not claimed as passed.

## 4. D-41, D-42 and D-43

### D-41: OS-level kill/wait fault injection — retained, P3

The existing test `b13_a_reap_failure_is_down_and_bounded` constructs
`StopFailureReason::WaitTimedOut` and verifies the typed
`WorkerState::StopFailed` projection and 200-byte truncation. There is no
portable, reliable way to inject a real `wait`/reap failure on both Windows and
Linux without adding a test-only production hook. Injecting an error value is
not OS-level injection, so the debt stays open at S4/P3. No lifecycle logic was
rewritten to pretend otherwise.

### D-42: shared stdout/stderr log queue — retained, P2

The queue is one bounded 256-slot queue shared by both streams; a flooding
stderr can starve stdout best-effort log lines. This does **not** affect
lifecycle correctness:

- `c14_shutdown_is_independent_of_log_consumption` shows shutdown completes
  without a consumer.
- `c16_a_full_queue_still_stops_and_reaps` shows a full queue still stops and
  reaps.
- `ReaderStatus`, drop counters and the lifecycle control channel do not depend
  on this queue.

No real consumer currently requires per-stream fairness or reliable delivery.
The debt stays open at S3/P2 until a real log consumer exists.

### D-43: reader abort / Cancelled — CLOSED

`lifecycle.rs` now extracts `settle_readers(...)`, which closes the event
receiver, waits up to `READER_SETTLE_GRACE` (2 s), aborts still-running readers
and attributes `Cancelled` correctly; a reader that already reported its own
state keeps it.

Two deterministic unit tests live in `reader_settlement_tests`
(`d43_a_still_running_reader_is_aborted_and_attributed`,
`d43_a_finished_reader_keeps_its_own_status`).

The real-process gap is closed by fixture mode `orphan-pipes`: the Python
fixture starts a grandchild that inherits stdout/stderr and sleeps 30 s, sends
hello and exits, so the protocol child is reaped while both pipes stay open.
`d43_a_pipe_holder_outliving_the_child_is_aborted` starts the worker, reads the
holder PID, waits for the natural child exit, then asserts that shutdown takes
at least the 1 s lower bound (the full grace is 2 s), that both
`stdout_reader` and `stderr_reader` are `ReaderStatus::Cancelled`, and that
the holder can be killed and is gone. Measured 2.43 s locally; Linux CI
lifecycle suite is 16 passed.

## 5. Test results

Commands run at `e7fbe066`:

| Command | Result |
| --- | --- |
| `cargo fmt --all -- --check` | exit 0 |
| `cargo clippy --workspace --all-targets -- -D warnings` | exit 0 |
| `cargo test --workspace` | 425 passed, 0 failed, 0 ignored |

Worker-supervisor suites (Windows local):

| Suite | Passed |
| --- | --- |
| lib unit tests | 27 |
| `tests/lifecycle.rs` (A/B/C/D regression) | 16 |
| `tests/logging.rs` (C regression) | 14 |
| `tests/runtime.rs` (new D-40) | 8 |
| `tests/spawn.rs` (A regression) | 12 |
| Total supervisor | 77 |

Linux CI reports 76 because A-12 is Windows-only. The workspace total grew
from 414 after M3.4-C to 425: 8 D-40 real-child tests plus 3 D-43 tests
(2 deterministic + 1 real pipe-holder). A/B/C tests were not deleted or
weakened. The workspace also ran the existing engine-server
`--test real_process` suite (7 passed), so the engine-server process tests did
not regress.

Real-child evidence: the Python fixture is started as a real OS process for all
D-40 scenarios and the D-43 pipe-holder scenario. The tests assert process
existence/absence through the OS process table; they do not use a mock spawn.
The only non-real test is the deterministic D-43 grace boundary, which uses
in-process Tokio tasks by design.

Known non-failure output: Windows linker messages contain localized
`正在创建库` warnings; doc-tests report 0 tests. Neither changes any result.

## 6. CI

### 6.1 PR and push Runs for `37df4a4`

| Run | Event | Result |
| --- | --- | --- |
| 48960743078 | `pull_request` | success (all five Jobs) |
| 48960707006 | `push` | failure first, then success after one Job rerun |

PR Run 48960743078 Jobs, all success:

- `Rust` 150589139204
- `Linux Rust` 150589139053 (27/16/14/8/11 passed)
- `Python` 150589138851
- `Web` 150589139061
- `End-to-end (real processes)` 150590040098

Push Run 48960707006 initially failed only in
`End-to-end (real processes)` 150589907760:

```text
Error: failed to bind 127.0.0.1:50051
An attempt was made to access a socket in a way forbidden by its access permissions. (os error 10013)
```

All Rust tests inside that Job passed (27/16/14/8/12). This is the same
host-runner socket restriction seen at M3.4-C (port 50052), not a code failure.
Only the failed Job was rerun via
`POST /repos/ILRI7512/quant-platform/actions/runs/48960707006/rerun-failed-jobs`;
the new E2E Job 150591660997 succeeded and Run 48960707006 ended success.

### 6.2 Merge Run for `e7fbe066`

Run 48961920989 (`push`), completed 10:19:43Z, **success**:

| Job | Job ID | Result |
| --- | --- | --- |
| Rust | 150592867832 | success 10:13:15–10:15:29Z |
| Linux Rust | 150592867993 | success 10:13:15–10:14:14Z |
| Python | 150592867790 | success 10:13:15–10:16:10Z |
| Web | 150592867512 | success 10:13:15–10:14:22Z |
| End-to-end (real processes) | 150593733157 | success 10:16:13–10:19:43Z |

No Job was skipped and no Job is being treated as passed without execution.

## 7. Technical debt after this phase

| ID | Severity | Status after M3.4-D |
| --- | --- | --- |
| D-28 | S2/P1 | **closed**: Linux Job compiles and runs workspace plus supervisor tests |
| D-39 | S3/P2 | open, written audit downgrade: 40 historical items are Journal/Replay/client; 0 directly related |
| D-40 | S3/P2 | **closed**: independent supervisor thread/runtime; D40-01…D40-08 real-child coverage |
| D-41 | S4/P3 | open: no portable real kill/wait failure injection; typed projection only |
| D-42 | S3/P2 | open: shared best-effort log queue; lifecycle and ReaderStatus unaffected |
| D-43 | S4/P3 | **closed**: real orphan-pipe fixture plus deterministic settlement tests |
| D-44 | S4/P3 | new/open: supervisor-thread panic and host-process exit cannot guarantee reap |

No unresolved debt was deleted or lowered in severity. The new D-44 is a
capability boundary, not an excuse for a known correctness bug.

## 8. Scope and authorization check

- Engine-server production wiring: **not done**.
- Multi-Worker scheduling or later M3.4 phases: **not done**.
- Journal, Replay, Recovery, Push Channel, MT5 protocol, strategy engine:
  **not modified**.
- Worker spawn security boundary: unchanged. No shell concatenation, no PATH
  re-search, no `.cmd/.bat` allowance, no env inheritance and no hello-limit
  relaxation.
- New dependencies: **none**. `Cargo.lock` is unchanged between `5b138fa` and
  `e7fbe066`.
- Repository visibility, Ruleset, required checks and workflow set: unchanged.
  Only `.github/workflows/ci.yml` gained an explicit supervisor test step in the
  existing `linux-rust` Job.
- Git history: not rewritten; no force push.
- Existing valid tests: none deleted or weakened.

## 9. Remaining risk and next conditions

The implementation changes when the supervisor runs, not what it does: the
worker receives the same bounded commands, the same graceful/forced stop, the
same wait/reap and the same `StopReport`. Risk is therefore concentrated in the
new thread/runtime boundary, which the eight D-40 scenarios exercise directly.

Rollback is a normal revert of merge `e7fbe066` or PR #7; no data migration,
schema or protocol change is involved. External code that constructs
`WorkerHandle` would observe that `shutdown()` now awaits the real outcome and
that `Drop` no longer depends on the caller runtime; there is no production
consumer yet because engine-server wiring is still forbidden.

M3.4-D stops here. It does not authorize engine-server wiring, multi-Worker
scheduling, or any later phase.
