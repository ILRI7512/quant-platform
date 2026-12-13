# M4-A2-2 Delivery Report — storage recovery and incremental writes

Status: **M4-A2-2 COMPLETED / READY FOR REVIEW**. PR is open and must not be
merged by the agent. A2-3 and A2-4 were not started.

Date: 2026-12-13. Repository: `ILRI7512/quant-platform`.

## 1. Baseline and merge of A2-1

- A2-1 PR #14 was verified open/clean at head
  `2c633bad7c557ec4d1f3ffd5937bc9269f55d1cf` (base
  `bb4e505eb9245319f45a317ecc85ffc46fa5a9c3`), with green PR run
  `49066137189` and push run `49066133181`.
- PR #14 was squash-merged as
  `b3430045cd4e5f176108ea1e4c097e09c37368de` ("M4-A2-1: Parquet
  authoritative store foundation (#14)").
- Local `main` was fast-forwarded to `b343004`; `HEAD == origin/main`.
  Push CI run `49068295311` completed successfully.
- A2-2 branch `m4-a2-2-storage-recovery` was created from `b343004`.

## 2. A2-2 commits

- `78e0398` — `Data: add A2-2 storage recovery and incremental writes`
  (6 files, +1606/−12).
- `f7f5673` — `Docs: record A2-2 maintenance, recovery and update behaviour`
  (3 files, +173/−10).
- `90e4db7` — `Data: fail safe when a stale lock cannot be moved`
  (4 files, +41/−5).
- Final report: this docs-only commit on the PR branch (no code change).

## 3. Pull request

- PR: https://github.com/ILRI7512/quant-platform/pull/15
- Base: `main` at `b3430045cd4e5f176108ea1e4c097e09c37368de`.
- Head branch: `m4-a2-2-storage-recovery`.
- State: **OPEN**, not merged by the agent; awaiting human review.

## 4. Main branch

`main` was not modified by A2-2 and remains
`b3430045cd4e5f176108ea1e4c097e09c37368de`. A2-2 changes exist only on the
PR branch.

## 5. Implementation summary

- `python/quant_runtime/src/quant_runtime/data/store_maintenance.py` (new):
  read-only `inspect_store`, explicit `cleanup_store`, `inspect_lock` /
  `recover_lock`, `inspect_recovery` / `recover_store`, quarantine and
  audit records.
- `store.py`: lock payload records host; `lock_state` exposes host;
  `write_lock` cleanup removes only the inode this process created.
- `cli.py`: `cleanup` (`--dry-run`/`--apply`), `lock inspect|recover`,
  `recover` (`--dry-run`/`--report`/`--apply --confirm`),
  `update --dry-run`, `backfill --store`; existing commands preserved.
- `errors.py`: `CLEANUP_UNSAFE` (exit 2), `RECOVERY_UNSAFE` (exit 7),
  `LOCK_RECOVERY_UNSAFE` (exit 7).
- No Rust, Proto, Web, engine-server, real-time, strategy, trading, A2-3 or
  A2-4 changes.

### Cleanup

Manifest is the reference authority. `cleanup` defaults to dry-run; `--apply`
requires a readable, valid manifest, re-scans under the write lock, validates
all references, and protects current generations, `previous` generations,
revision files and `manifest.json`. Only temp files, unreferenced generations
and unreferenced revisions are deleted; corrupt unreferenced files additionally
require `--include-corrupt`. An audit record is written to
`audit/cleanup-<UTC>-<rand>.json`. A partial deletion reports exit 6; no file
is removed on the basis of its name or timestamp alone.

### Lock recovery

`lock inspect` classifies `absent`, `current_process`, `active_same_host`,
`stale_pid_missing`, `other_host`, `missing_host`, `corrupt` or
`unknown_process`. Recovery accepts only a same-host lock whose PID no longer
exists, whose age is at least `--min-age-seconds`, whose token is present and
exactly matches `--confirm-token`. It moves the lock into quarantine, rechecks
the token, and never displaces a new holder. The audit record is written before
the quarantined copy is removed; an audit failure restores the original lock.
A lock-move OS error leaves the holder untouched and exits 7.

### Recovery

`recover` reads the manifest as the only commit record, validates all referenced
files, inventories uncommitted generations/revisions/temps, and classifies the
state as `clean`, `recoverable`, `unrecoverable` or `blocked_by_lock`.
Only an unambiguous `recoverable` plan can be applied, with `--apply --confirm`.
Unreferenced/temp/corrupt files are moved into
`quarantine/<UTC>-<rand>/`, never adopted as authoritative data. When the
manifest is missing/corrupt and exactly one `manifest.json.tmp.*` validates, that
temp is promoted and the remaining artefacts are quarantined. Multiple
candidates, no candidate, a broken reference, or an unknown file refuses apply.
Final validation failure rolls the moved files back and restores the previous
manifest.

### Update and backfill

`update` uses the manifest's last committed bar, backs off one timeframe, uses
the existing A1 read-only MT5 pagination, merges idempotently, stages only the
fetched bars, and imports through the same manifest-last commit path
(`command=update`). No new data produces no generation and no manifest change.
`--dry-run` fetches and plans without writing staging, generation or manifest.
`ingest_time` changes alone do not create a revision. Without a manifest the
original A1 staging-only fallback remains.

`backfill --store` keeps the A1 staging file and explicitly imports that complete
batch through `import_staging_file(command="backfill")`. Empty batches are not
imported; partial staging files are refused by the same batch validation.

## 6. Test results

- Full Python suite:
  `PYTHONPATH=src python -m pytest tests -q` → **363 passed, 10 skipped**
  in 34.52 s (Python 3.13.5, pyarrow 26.0.1, tzdata 2025.3).
- A2-1 suite: 60 tests, no regression.
- Maintenance/recovery/lock suite: 23 tests, including:
  committed files are protected; dry-run does not modify disk; apply deletes an
  orphan generation/revision/temp and writes audit; `previous` is preserved;
  cleanup without a manifest is refused; a missing referenced file is refused;
  current generation is preserved; active/other-host/missing-host locks are
  refused; exact stale token succeeds; a present lock blocks recovery; valid
  manifest temp promotion works; multiple temps are refused; promotion failure
  restores the previous manifest; audit failure restores the lock; lock-move
  failure leaves the holder untouched; two concurrent recoveries race and
  exactly one wins; an MT5 timeout during update leaves the manifest, data
  files and staging set unchanged; corrupt referenced file is unrecoverable
  and leaves the manifest unchanged.
- `test_data_cli.py::TestStoreCli`: 6 tests (backfill --store, unchanged update,
  revision/generation 2, dry-run, repeated backfill, empty batch, cleanup
  dry-run/apply, lock inspect/recover, recover dry-run, missing confirmation
  exit 2, confirmed clean apply).

## 7. Real-file and Windows evidence

- A deterministic fixture E2E used real Parquet, manifest, revision and lock
  files in a temporary directory (not mocks): `backfill --store` wrote four H1
  bars; a repeated `update` was `unchanged` with no new generation; changing
  the latest bar's close produced one revision and generation 2; `verify`
  reported rows 4 and one revision file; a planted unreferenced `g0099`
  generation was listed by cleanup dry-run and deleted by `--apply` with audit;
  `recover --dry-run` reported `clean`. All steps exited 0.
- Windows stale-lock drill: a subprocess created the lock and was killed
  (PID 3452). `lock inspect --min-age-seconds 0` classified
  `stale_pid_missing`, `can_recover=true`; `lock recover --min-age-seconds 0
  --confirm-token <token>` exited 0 and wrote
  `audit/lock-recover-20261213T053106Z-f98e36e5.json`. An active same-host
  lock was classified `active_same_host` and recovery exited 7 with the lock
  preserved.
- A1 call surface stayed read-only: only `initialize`, `symbol_select`,
  `symbol_info`, `copy_rates_range` and `shutdown` were used; no account,
  position, order or trade call.

## 8. Real MT5 acceptance

**Not executed.** The local terminal is running but `quant-data doctor --json`
and the explicit `--terminal "C:/Program Files/MetaTrader 5/terminal64.exe"`
both exit 3 with `terminal_unavailable` and
`MT5 initialize failed (last_error=-6: Terminal: Authorization failed)`.
Real incremental/repeat/no-new/cross-month/interruption drills must be run by an
authorised operator; fixture results are not presented as real MT5 evidence
(D-53).

## 9. P0 / P1

- P0 = 0.
- P1 = 0.

All remaining items are P2/P3 technical debt or operator acceptance.

## 10. Remaining debt

- D-46 (P2, open/mitigated): cross-file commit is still not ACID; recovery is
  explicit and manifest-authoritative.
- D-45 (P3): pyarrow/tzdata install size.
- D-49 (P2): no real trading calendar; quality remains `UNKNOWN`.
- D-50 (P2): inherited A1-D09 early-history completeness.
- D-51 (P2): Rust Parquet interoperability (A2-4).
- D-52 (P2): `update`/`recover` validate the whole timeframe in memory.
- D-53 (P2): real MT5 acceptance pending operator.
- D-54 (P3): quarantine/audit are not auto-pruned.
- D-55 (P3): cleanup audit is not transactional with deletion.
- D-56 (P3): recovery audit is written after files are quarantined; an audit
  write failure leaves the recovery applied without a recovery audit record.
- D-47 and D-48 are closed by this implementation.

## 11. CI

- Implemented code head: `90e4db7f121538724e928828085408568e69fe14`.
- Push run `49074122743`: **success** (Linux Rust, Web, Python, Rust, End-to-end all success).
- Pull-request run `49074126638`: **success** (Python, Web, Rust, Linux Rust, End-to-end all success).
- Jobs: push run Python 05:56:48–06:00:21Z, Web 05:56:50–05:57:49Z, Rust 05:56:49–05:59:17Z, Linux Rust 05:56:48–05:57:52Z, End-to-end 06:00:24–06:03:56Z; PR run Python 05:56:52–06:00:36Z, Web 05:56:51–05:57:54Z, Rust 05:56:51–05:59:14Z, Linux Rust 05:56:51–05:57:38Z, End-to-end 06:00:38–06:04:24Z.
- Delivery-report head `26d647d`: PR run `49074973300` **success**; push run
  `49074969347` first attempt failed the Rust `worker_integration` startup
  handshake (`worker did not send hello within 5000 ms`), rerun attempt 2
  **success** for all jobs. The report commit changed documentation only.

## 12. Next step

Human review of PR #15. Do not start A2-3 or A2-4, real-time subscriptions,
prediction, strategy or trading work before that review. The only outstanding
A2-2 acceptance item is the real MT5 operator drill (D-53).
