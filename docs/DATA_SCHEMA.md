# Quant Platform — Data Schema

Status: **partially implemented**. M4-A2-1 implements the authoritative bar
store described in §3.1–§3.1.1 (Python + pyarrow, Parquet, manifest, revision,
write lock). M4-A2-2 adds explicit maintenance, recovery and incremental write
paths (§3.1.2). M4-A2-3.1 adds the external trading-calendar artifact and the
read-only quality report (§3.1.3). M4-A2-3.2 persists immutable quality reports
and adds history/verification/comparison (§3.1.4). SQLite (§2), ticks (§3.2), run artifacts
(§3.3), DuckDB and the retention job remain design-only.

This document fixes the storage *shape* before any code depends on it, because
a schema that is discovered while writing rows to it is a schema that has to be
migrated. The storage engine choice is recorded in
[ADR-0005](adr/0005-deferred-storage.md).

---

## 1. What goes where

Two questions, two stores. They have opposite access patterns and no reason to
share a file format.

| Data | Store | Why |
| --- | --- | --- |
| Runs, orders, fills, instrument metadata, plugin registry, audit | **SQLite** | Small, mutable, transactional, relational |
| Bars, ticks, snapshots, equity curves | **Parquet** | Large, append-only, columnar, analytic scans |
| Ad-hoc analytics over both | **DuckDB** (reads Parquet) | Zero-copy scan of the history without an import step |

No row-level history goes into SQLite. No mutable state goes into Parquet.
An order-state transition is a row; the market data that led to it is a file.

```
data/
├── metadata.db                  # SQLite: the catalog and the audit trail
├── market/
│   └── <source>/<symbol>/<timeframe>/
│       └── 2026/
│           └── 2026-12.parquet  # month-partitioned bars
└── runs/
    └── <run_id>/
        ├── manifest.json        # inputs, config hash, git sha
        ├── trades.parquet       # the run's fills
        └── equity.parquet       # the run's curve
```

Partitioning by month is a deliberate compromise: daily files produce hundreds
of thousands of tiny files that dominate filesystem metadata cost; yearly files
force a rewrite to append. Monthly is coarse enough to keep file counts sane and
fine enough that an append touches one file.

---

## 2. SQLite schema

`PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`. WAL because a reader (the
UI) must not block the writer (the engine).

### 2.1 `schema_version`

| Column | Type | Notes |
| --- | --- | --- |
| `version` | `INTEGER PRIMARY KEY` | Monotonic |
| `applied_at` | `TEXT NOT NULL` | RFC 3339 UTC |
| `description` | `TEXT NOT NULL` | What the migration did |

A migration that has no row here did not run. Startup refuses to serve if the
on-disk version is newer than the binary's — a downgrade must be explicit, never
silent.

### 2.2 `instrument`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY` | Internal key |
| `symbol` | `TEXT NOT NULL` | Broker symbol, e.g. `EURUSD` |
| `source` | `TEXT NOT NULL` | e.g. `mt5:demo-12345` |
| `asset_class` | `TEXT NOT NULL` | `fx` \| `equity` \| `futures` \| `crypto` |
| `currency` | `TEXT NOT NULL` | Quote currency |
| `point` | `REAL NOT NULL` | Minimum price increment |
| `digits` | `INTEGER NOT NULL` | Price decimal places |
| `contract_size` | `REAL NOT NULL` | Units per lot |
| `tick_size` | `REAL NOT NULL` | Minimum price change |
| `created_at` | `TEXT NOT NULL` | |

`UNIQUE(symbol, source)` — the same symbol from two brokers is two instruments.

### 2.3 `run`

A backtest or a live session; the unit of "what happened".

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | ULID, sortable by time |
| `kind` | `TEXT NOT NULL` | `backtest` \| `paper` \| `live` |
| `strategy_id` | `TEXT NOT NULL` | Plugin id |
| `strategy_version` | `TEXT NOT NULL` | |
| `status` | `TEXT NOT NULL` | `pending` \| `running` \| `completed` \| `failed` \| `cancelled` |
| `started_at` | `TEXT` | |
| `finished_at` | `TEXT` | |
| `config_hash` | `TEXT NOT NULL` | Hash of the effective config |
| `git_sha` | `TEXT` | Build that produced it |
| `data_range_start` | `TEXT` | First bar used |
| `data_range_end` | `TEXT` | Last bar used |
| `error` | `TEXT` | Set when `status = failed` |

`config_hash` is what makes a run reproducible: two runs with the same hash and
the same data range must produce the same result. A run without it cannot be
compared to anything.

### 2.4 `order`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | ULID |
| `run_id` | `TEXT NOT NULL REFERENCES run(id)` | |
| `instrument_id` | `INTEGER NOT NULL REFERENCES instrument(id)` | |
| `client_order_id` | `TEXT` | Strategy's own id, for idempotency |
| `side` | `TEXT NOT NULL` | `buy` \| `sell` |
| `order_type` | `TEXT NOT NULL` | `market` \| `limit` \| `stop` |
| `quantity` | `REAL NOT NULL` | |
| `limit_price` | `REAL` | |
| `stop_price` | `REAL` | |
| `status` | `TEXT NOT NULL` | Mirrors `OrderState` plus `partially_filled` |
| `created_at` | `TEXT NOT NULL` | |
| `broker_order_id` | `TEXT` | Assigned by the venue |

`UNIQUE(run_id, client_order_id)` — replaying a strategy must not double-submit.

### 2.5 `fill`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | |
| `order_id` | `TEXT NOT NULL REFERENCES order(id)` | |
| `quantity` | `REAL NOT NULL` | |
| `price` | `REAL NOT NULL` | |
| `commission` | `REAL NOT NULL DEFAULT 0` | |
| `filled_at` | `TEXT NOT NULL` | |

A partial fill is a second row, not an update. This is what makes average price
and commission reconstructible rather than asserted.

### 2.6 `plugin_registry`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | Manifest `plugin.id` |
| `kind` | `TEXT NOT NULL` | |
| `version` | `TEXT NOT NULL` | |
| `manifest_hash` | `TEXT NOT NULL` | Detects a manifest edited behind the operator's back |
| `enabled` | `INTEGER NOT NULL DEFAULT 0` | Off by default |
| `installed_at` | `TEXT NOT NULL` | |
| `last_started_at` | `TEXT` | |
| `last_error` | `TEXT` | |

### 2.7 `audit_log`

Append-only. Never updated, never deleted by the application.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | Monotonic |
| `at` | `TEXT NOT NULL` | RFC 3339 UTC |
| `actor` | `TEXT NOT NULL` | `engine` \| `operator` \| plugin id |
| `action` | `TEXT NOT NULL` | e.g. `order.submit`, `plugin.start` |
| `subject` | `TEXT` | Affected id |
| `request_id` | `TEXT` | Correlates with application logs |
| `outcome` | `TEXT NOT NULL` | `allowed` \| `denied` \| `error` |
| `detail` | `TEXT` | Redacted JSON |

The audit trail is the one table whose loss is unacceptable. It records *that*
something happened and who asked; it never records a credential (see
[SECURITY.md](SECURITY.md) §5).

---

## 3. Parquet schema

### 3.1 Bars (M4-A2-1, implemented)

One file per month and generation:

```
data/market/<source>/<symbol>/<timeframe>/v1/<year>/<YYYY-MM>.g<NNNN>.parquet
```

A generation is immutable: an update writes `g<NNNN+1>` and never overwrites
an older file. A file never spans months. This replaces the older
`<year>/<month>.parquet` sketch; the authoritative definition is
[`M4-A2_TECHNICAL_DECISION.md`](M4-A2_TECHNICAL_DECISION.md) §4–§7.

| Column | Arrow type | Null | Notes |
| --- | --- | --- | --- |
| `schema_version` | `uint16` | no | Bar schema, currently 1 |
| `source` | `string` | no | `exness-mt5` |
| `symbol` | `string` | no | `XAUUSDm` |
| `timeframe` | `string` | no | M1/M5/M15/H1/H4 |
| `timestamp` | `timestamp[ms, UTC]` | no | Bar open time |
| `close_time` | `timestamp[ms, UTC]` | no | `timestamp + timeframe` |
| `open` | `float64` | no | Positive |
| `high` | `float64` | no | OHLC constraint |
| `low` | `float64` | no | OHLC constraint |
| `close` | `float64` | no | Positive |
| `tick_volume` | `int64` | no | Non-negative |
| `real_volume` | `int64` | no | Non-negative |
| `spread_points` | `int32` | yes | Non-negative when present |
| `synthetic` | `bool` | no | Must be `false` in the authoritative store |
| `ingest_time` | `timestamp[ms, UTC]` | no | Excluded from the logical hash |
| `logical_hash` | `fixed_size_binary[32]` | no | SHA-256 of the bar content |

Staging lines must be UTF-8 JSON objects with unique keys. Staging header,
row and revision versions are integer 1. JSON `true` and `1.0` are invalid
versions. A raw `synthetic` must be a JSON boolean. Authoritative admission
and both sides of a revision require `false`. A non-boolean flag makes the
staging document incomplete (exit 6). An actual synthetic row reaches the
authoritative admission check and is rejected as `invalid_bar` (exit 4).
Before hashing, validate finite float64 prices, volumes through 2^63 − 1
and non-null spreads through 2^31 − 1. JSON open, close and ingest instants
must stay in UTC years 0001–9999 after offset conversion. Only the open is
used for partitioning. It must be convertible to a UTC Store month on the
host. This can exclude dates on Windows that other hosts represent.
Out-of-range revision input, a Parquet timestamp that cannot be decoded
or a failed conversion while checking a declared month gives
`file_integrity` and ordinary `verify` exits 6. Standalone file verification
without an expected month skips that projection. Already decoded invalid
bars retain their existing error codes. Binary encoding and legal hashes
are unchanged.

Sorted by `(timestamp)` ascending within a file, keys unique. Sort and
uniqueness are enforced on write and on every read/verify, not conventions.
Parquet footer metadata carries `quant.parquet_schema_version`,
`quant.bar_schema_version`, `quant.source`, `quant.symbol`,
`quant.timeframe`, `quant.month`, `quant.generation`, `quant.rows`,
`quant.content_hash`, `quant.writer` and `quant.created_at`.

### 3.1.1 Manifest, revision and hashes (M4-A2-1, implemented)

Each timeframe has one authoritative `manifest.json` next to its `v1/`
directory. It is replaced atomically and last; it records the committed
generation per month, file path, byte SHA-256, rows, first/last open time,
logical `content_hash`, `store_content_hash`, revision references,
`quality.status` (currently `UNKNOWN`) and
`provenance.status = "unverified"`. A manifest never points at a temp file or
a partially written generation.

Business changes to an existing key write an immutable
`revisions/<txn_id>.json` containing old/new bar, old/new logical hash and
changed fields. `ingest_time`-only changes are `unchanged` and write nothing.

Four distinct hashes are kept apart:

| Hash | Scope | Excludes |
| --- | --- | --- |
| row `logical_hash` | one bar | `ingest_time` |
| month `content_hash` | all bars in one generation, key-sorted | file layout/compression |
| file byte SHA-256 | exact Parquet bytes | — |
| `store_content_hash` | all committed months | — |

Writes take `<dataset>/.write.lock` (`O_CREAT|O_EXCL`). A second writer exits
with code 7. Stale locks are **reported** by `lock inspect`; they are never
deleted automatically and only an explicit `lock recover` with the exact token
may remove one (§3.1.2). Commit order is: lock → validate old manifest → write
temp Parquet + fsync + atomic replace → write revision JSON → atomically replace
manifest → release lock.

A2-1 CLI (A1 commands `doctor`/`ranges`/`backfill`/`update` are unchanged):

```
quant-data import --timeframe M1 --staging <file.ndjson> [--dry-run]
quant-data status --timeframe M1
quant-data verify --timeframe M1
quant-data verify --file <file.parquet> --month 2026-01
```

`--dry-run` creates no directory, lock or manifest. Exit codes: 0 success,
2 argument, 3 MT5/terminal, 4 data/schema, 5 timeout, 6 manifest/file/hash,
7 lock conflict.

#### Inspect committed bars (M4-A2-4)

```powershell
quant-data inspect --root $root --timeframe M1 --from 2026-01-31T23:59:00Z --to 2026-02-01T00:01:00Z --limit 2 --json
```

`inspect` reads one selected timeframe (M1, M5, M15, H1 or H4). The root
defaults to `QUANT_DATA_ROOT` or `data`. It validates that timeframe's
manifest, **all** committed months and referenced revisions before returning
any rows, even when a bound excludes a corrupt month. It uses that one
validated snapshot without taking a write lock, scanning other timeframes,
fetching from a terminal, publishing reports or modifying files. Limit and
time bounds constrain output only. Use an isolated approved sample if access
to the full selected dataset has not been authorized.

Both bounds are optional. Use ISO timestamps with an explicit UTC offset
and whole milliseconds. The open-time interval is `[from,to)` with
`from < to` when both are given. Supply `--timeframe` exactly once.
`--limit` defaults to 100. If `--limit`, `--from` or `--to` is repeated,
the last value of each option determines the query. Each limit must parse
as an integer, and the effective limit must be positive. Time validation
uses the effective bounds.

Rows are in ascending open-time order. This filter can include a bar
whose **close** is later than the cutoff. Check close times separately
before using the result as evidence for a completed interval.

The result contains `ok`, `dataset`, `manifest_revision`, `requested_range`
(normalized UTC, epoch milliseconds, boundary and null for absent bounds),
`limit`, `count`, `truncated` and `rows`. Each item holds a v1 `bar` and
`locator`. For example, `{"path":"v1/2026/2026-02.g0001.parquet","row_index":0,"generation":1}`
locates the first row of that file relative to the timeframe directory.
The index counts from zero within the whole file, before filtering. Generation
belongs to the monthly file. A later import can change the active generation.
`count` is the number returned. `truncated` means at least one further row
matched. A valid snapshot with no matches returns 0 with an empty array.
Bad arguments exit 2, invalid bars exit 4, and a missing, empty or corrupt
manifest or failed file verification exits 6. With `--json`, errors return
`ok=false` and `error` on stdout without partial rows. `lock inspect` is a
separate command for the writer lock.

### 3.1.2 Maintenance, recovery and incremental writes (M4-A2-2, implemented)

`manifest.json` remains the only commit authority. Everything below is an
explicit operator action; nothing is deleted or promoted automatically, and a
failed or ambiguous inspection refuses to change the store.

Import, update and maintenance retain the compatibility manifest decoder.
Stricter checks on revision or Parquet values must never create a cleanup candidate
or leave a competing manifest temp eligible by elimination. Inspection
stops on those errors. With an unreadable manifest, unreferenced revisions
cannot be proven at preflight. A proposed temp promotion may still fail
the existing post-promotion inspection and trigger rollback. A dry run alone
does not attest to those unreferenced files.

```
quant-data cleanup --timeframe M1 [--dry-run|--apply] [--include-corrupt]
quant-data lock inspect --timeframe M1
quant-data lock recover --timeframe M1 --confirm-token <token> [--min-age-seconds 60]
quant-data recover --timeframe M1 [--dry-run|--report|--apply --confirm] [--report-path <file>]
quant-data update --timeframe M1 [--from <UTC>] [--to <UTC>] [--dry-run] [--no-range-probe] [--page-span-days N | --page-span-hours N]
quant-data backfill --timeframe M1 --from <UTC> --to <UTC> [--store] [--no-range-probe] [--page-span-days N | --page-span-hours N]
```

`cleanup` is dry-run by default. `--apply` first requires a readable manifest
whose referenced files validate, then re-scans under the write lock and protects
the current generation, every `previous` generation and every revision file.
Only unreferenced generations, unreferenced revisions and temporary files are
deletable; corrupt unreferenced files require `--include-corrupt`. A successful
apply writes `audit/cleanup-<UTC>-<rand>.json` with the deleted, skipped and
failed entries; a partial failure returns exit 6. The command always requires one
`--timeframe` dataset and never recursively removes `data/market/`.

`lock inspect` reports `absent`, `current_process`, `active_same_host`,
`stale_pid_missing`, `other_host`, `missing_host`, `corrupt` or
`unknown_process`, with pid, host, started_at, tool and token. `lock recover`
is accepted only for a same-host lock whose PID no longer exists, whose age is at
least `--min-age-seconds`, and whose token exactly matches `--confirm-token`.
It renames the lock into `quarantine/` before removing it and verifies the token
again, so a new holder is never displaced; any mismatch leaves the new lock
untouched and exits 7. Recovery writes `audit/lock-recover-<UTC>-<rand>.json`.

`recover` treats the manifest as authoritative. When the manifest is valid it
moves uncommitted generations, temporary files and corrupt unreferenced files
into `quarantine/<UTC>-<rand>/`; it never adopts them. When the manifest is
missing or corrupt and exactly one `manifest.json.tmp.*` validates, it promotes
that temp file and then quarantines the remaining uncommitted artefacts. No
candidate, several candidates, a referenced file that fails validation, or an
unknown file makes the state `unrecoverable`; `--apply` refuses. `--apply` also
requires `--confirm`, holds the write lock, re-inspects, rolls back moved files if
final validation fails, and writes `audit/recover-<UTC>-<rand>.json`. `--report`
may save the inspection JSON.

`update` uses the manifest's last committed bar as its anchor: it validates all
committed files, fetches from `last_timestamp - timeframe_ms` through the existing
A1 read-only MT5 pagination, merges idempotently, stages only the fetched bars and
imports through the same manifest-last commit path (`command=update`). No new
data produces no generation and no manifest change. `--dry-run` performs the fetch
and plan but writes no staging file, generation or manifest. Without a manifest the
command retains the original A1 staging-only fallback.
If there is no authoritative manifest and no explicit `--from`, stricter
raw validation can exclude a newer malformed staging file. Selection can
then fall back to an older complete nonempty file and move the next
request start earlier. Without any eligible file, supply an explicit
start for the first update. Selection still uses market time.

By default `backfill` only writes staging and returns `store_import=null`.
`backfill --store` keeps the original A1 staging flow and then explicitly imports
that complete staging file through `import_staging_file(command="backfill")`.
An empty batch is not imported and a partial staging file is refused by the same
batch validation as `import`; staging remains independently inspectable.

For acceptance, check the nested `store_import` result. Top-level counts
describe the fetch or reconciliation. A non-empty repeated `update` can
write staging (`wrote=true`) and briefly acquire a lock while leaving all
committed data unchanged. Require `authoritative=true`, positive
`fetched_bars`, `store_import.status=unchanged`, zero inserted rows and
revisions, empty `affected_months`, equal manifest revisions and unchanged
manifest, generation and revision bytes. A fetch with no bars exits 4.
Neither an empty fetch nor a staging-only run proves an idempotent Store
update. Even `update --dry-run` fetches from the terminal. Use isolated
fixtures for offline tests.

#### Bounded history requests and retry evidence (M4-A2-4)

- **F1.** On an entirely empty fetch, the default classifier may query
  history bounds across all five timeframes. `--no-range-probe` skips that
  query for `backfill`, `update` and `update --dry-run`. Local classification
  can still flag a future request or a possible weekend. It cannot establish
  history exhaustion without bounds. The empty exit code remains 4.
  The flag does not disable terminal initialization, symbol selection, the
  requested fetch, or Store validation. For limited authorization, specify
  both UTC bounds or confirm that the calculated update anchor is in scope.
- **F2.** Choose at most one positive integer page span. The default is
  seven days. For example, `--page-span-hours 4` limits each request to
  four hours. Fetch bounds include both opening timestamps. For a half-open
  interval ending at a whole second, use the preceding second as the fetch
  end and the original end for `inspect` and quality reports. Pages overlap
  where possible and rows are deduplicated by key. Short pages must cover
  the interval continuously, including after an empty page. The 64 KiB
  child response limit applies per page. A duration cannot guarantee a byte
  count. A failed page stops the batch before staging or importing any of it.
- **F3.** A same-window retry can replace the staging file, including with
  a complete empty file on `backfill`. Before retrying, copy the prior
  staging file, request parameters, result and file digests to a separate
  per-run evidence directory outside the Store. Verify the copies against
  the originals and stop if preservation fails. Check the sealed copies
  again after retry. Keep raw evidence local and share redacted summaries.
  Compare staging content hashes separately from file hashes because
  `ingest_time` can change. CLI row counts already reflect normalization
  and deduplication. Record raw page counts separately when required.

`audit/` and `quarantine/` are deliberately excluded from store scans and are
never treated as authoritative data. Exit codes: 0 success, 2 argument or unsafe
cleanup, 3 MT5/terminal, 4 data/schema, 5 timeout, 6 manifest/file/hash or partial
deletion, 7 lock conflict or unsafe recovery.
### 3.1.3 Trading calendar and read-only quality report (M4-A2-3.1, implemented)

A trading calendar is a separate, versioned, operator-supplied JSON artifact. It
is **not** embedded in the store and no production calendar is shipped with the
code: the CLI defaults to `UNAVAILABLE`, and a gap is a definitive finding only
when the supplied calendar is `VERIFIED` and covers the whole requested range.
Fixture calendars used by tests are test data, not a broker-verified schedule.

| Status | Meaning | Can a missing bar be a definitive gap? |
| --- | --- | --- |
| `VERIFIED` | Traceable source, version, retrieval time, effective dates and verification notes | Yes, inside a covered session |
| `PROVISIONAL` | A draft schedule that has not been verified against the venue | No; missing bars are diagnostics only |
| `PENDING_OPERATOR` | The real schedule still has to be supplied or confirmed | No |
| `UNAVAILABLE` | No usable rules | No; quality is at most `UNKNOWN` |

The JSON below is a **structure-only example**. It uses the reserved
`example.invalid` host and illustrative sessions; it is not, and must not be
read as, the real Exness XAUUSDm trading schedule. Because no operator-verified
venue source backs it, the example is marked `PENDING_OPERATOR`, not `VERIFIED`.

```json
{
  "calendar_schema_version": 1,
  "source_name": "example venue schedule",
  "source_url": "https://example.invalid/trading-hours",
  "instrument": "XAUUSDm",
  "timezone": "America/New_York",
  "calendar_version": "2026.1",
  "effective_from": "2026-01-01",
  "effective_to": "2026-12-31",
  "retrieved_at": "2026-12-13T00:00:00Z",
  "verification_status": "PENDING_OPERATOR",
  "verification_notes": "structure example only - not a verified venue schedule",
  "weekly_sessions": [
    {"weekday": 1, "start": "09:30", "end": "16:00"},
    {"weekday": 2, "start": "09:30", "end": "16:00"}
  ],
  "holidays": [
    {"date": "2026-12-25", "closed": true, "note": "venue holiday"},
    {"date": "2026-12-24", "closed": false,
     "sessions": [{"start": "09:30", "end": "13:00"}]}
  ]
}
```

A production `VERIFIED` calendar must be backed by a real, traceable venue
source, not by an example such as the one above:

- `VERIFIED` requires an actual trading-hours source that can be traced and
  re-checked (a venue page, an official file, or a documented operator
  reference).
- The operator must complete the real verification and fill in the source, the
  calendar version, the effective dates and the verification notes.
- Test fixtures, illustrative examples (including the JSON above) and generic or
  unverified market-hours tables must never be used as a production `VERIFIED`
  calendar.

Rules enforced by `load_calendar`:

- `weekday` is ISO 1..7 (Monday..Sunday). Session clocks are local wall-clock
  `HH:MM` in the declared IANA `timezone`; `end < start` means the session
  crosses midnight (equal start/end is rejected), and `24:00` is accepted only as
  an end.
- DST is resolved through `zoneinfo`, never a fixed UTC offset. A wall clock that
  falls in a spring-forward gap is shifted forward by up to three hours; an
  ambiguous fall-back time uses `fold=0`; an unrepresentable time is rejected.
  The matching, explicit UTC alternative is to declare UTC sessions.
- For calendars with both effective dates, the loader checks the UTC
  projection of weekly sessions around offset changes throughout the
  validity window. It applies holiday overrides before checking those
  intervals. An overnight close shifted across a second midnight can
  still affect the first covered day. Sessions must have positive length
  and be disjoint in UTC. A close may touch the next opening. A shift
  can reorder disjoint intervals without making them overlap.
- A bar is expected only when it lies **fully** inside a session and is aligned to
  the timeframe, so weekend/holiday closures never manufacture expected bars.
  Expected opens are enumerated for `[start, end)` UTC; boundaries are
  left-closed, right-open everywhere.
- `VERIFIED` requires `source_url` or `source_reference`, `effective_from`,
  `retrieved_at`, `verification_notes` and at least one weekly session.
  `VERIFIED`/`PROVISIONAL` require `effective_to`; `UNAVAILABLE` must not carry
  sessions or holidays; `PENDING_OPERATOR` may have none. Duplicate/overlapping
  sessions, duplicate holiday dates, a closed holiday with sessions, or a
  non-closed holiday without explicit sessions are rejected. Bad calendars exit
  2 (`calendar_invalid`); an older rule is never silently overwritten because the
  artifact is immutable input and carries its own `calendar_version`.
- A calendar whose life does not cover the request is not extrapolated.
  The effective dates are local to its IANA zone. Enumeration includes a
  session that opens on a prior local date if its close reaches into the
  request, including an overnight close shifted across a second midnight.
  The opening day's holiday rules still apply. An unrelated DST gap on a
  neighbouring date outside the effective period must not affect this window.
  A rollback across midnight can briefly visit a different local date even
  when the endpoint dates agree. Coverage includes that visit. A session
  opened at the first occurrence of midnight may remain open after rollback.
  If a date is skipped entirely before the effective period, it supplies no
  opening. An earlier real opening can still carry in when its closing time
  shifts into the effective period under the existing three-hour rule.
  For a skipped date **within** the effective period, the same shift rule
  applies to the opening. Starting a query on the following date preserves
  the shifted session and the original opening date's holiday override.

The quality report is produced by `build_quality_report` from the committed
store only: it reads `manifest.json`, validates every referenced monthly Parquet
file through `validate_manifest_files`, and writes nothing. The existing five
manifest quality names are retained; the semantic aliases are:

| Reported `status` | Semantic | Priority | Trigger |
| --- | --- | --- | --- |
| `PASS` | `VALID` | 0 | Every enabled check passed in the requested range |
| `PASS_WITH_WARNINGS` | `DEGRADED` | 1 | Non-fatal issues only (zero-volume bar, unexpected bar, provisional-calendar diagnostics, volume/spread differences) |
| `UNKNOWN` | `UNKNOWN` | 2 | Calendar cannot support a conclusion, or a cross-check cannot be compared |
| `INCOMPLETE` | `INCOMPLETE` | 3 | Requested range not covered, month gap, definitive calendar gap, or more than 1% cross-timeframe OHLC mismatch |
| `INVALID` | `INVALID` | 4 | Store integrity failure or a bar that violates the contract |

Priority is fixed: `INVALID > INCOMPLETE > UNKNOWN > PASS_WITH_WARNINGS > PASS`.
An absent calendar never turns into `PASS`; missing history is not reported as
`INVALID`; a single valid bar does not certify the whole range.

The JSON report carries `report_schema_version`, `engine_version` (currently
`a2-3.1.3`), `rule_version` (caller label, defaults to the engine version),
`generated_at`, `read_only`, dataset identity, `requested` range,
`status`/`status_semantic`/`status_priority`, `reason`, `bars`, `coverage`,
`checks`, `calendar`, `gaps`, `unexpected_bars`, `cross_timeframe`,
`early_history`, `inputs` (manifest/month/revision SHA-256 plus calendar SHA),
`counts`, `issues` and fixed `notes`.

Checks and limits:

- Bar contract: schema/source/symbol/timeframe, non-negative timestamp, UTC
  alignment, `close_time == timestamp + duration`, legal OHLC, non-negative
  volume and spread, `synthetic` rejected, duplicate keys, logical hash verified
  by the Parquet reader.
- Read-only quality, binding, early-history, status and verification reject
  duplicate manifest keys at any depth and a nonempty `revision_files` list
  without months. A broken primary yields `INVALID` in a generated report,
  while integrity commands return structured errors. An invalid selected
  auxiliary makes its pair `UNKNOWN`. An empty valid primary with no
  revisions stays `INCOMPLETE`, its binding `UNVERIFIABLE`. Ordinary
  `verify` still exits 6 for a Store without months.
- Coverage retains the raw `requested` bounds. Effective bounds default
  to the first open and the last close. A single supplied bound at or past
  the opposite edge yields `INCOMPLETE`, `coverage.complete=false` and
  `requested_range_outside_dataset`. Both effective endpoints are null,
  zero bars are selected and calendar enumeration is skipped. Missing
  committed months remain visible and still lower the rating on an
  otherwise covered window. Two explicit bounds must satisfy `from < to`.
  A request extending beyond the Store remains `INCOMPLETE`.
  `calendar.covers_request` checks dates only for an explicit two-sided
  request. `calendar.covers_effective_range` requires a validated nonempty
  primary, a positive window, a matching instrument and date coverage.
  Calendar verification and successful enumeration are separate evidence.
- Gaps: with a covering `VERIFIED` calendar, missing expected opens become
  `error` `calendar_gap` and force `INCOMPLETE`; with `PROVISIONAL` they are
  warnings only; with no calendar only diagnostics are emitted. Expected
  expansion is capped at 5,000,000 bars and degrades to `UNKNOWN` beyond it.
  Gaps are capped at 1,000 entries, issues at 500.
  If enumeration fails, `performed=false` and the check contributes `UNKNOWN`.
  Only the size cap yields `calendar_range_too_large`. A failed session
  projection yields `calendar_session_invalid` or `calendar_date_out_of_range`.
  Other enumeration failures use `calendar_enumeration_failed`. A malformed
  calendar at load time or an unrepresentable local request date still
  produces `calendar_invalid` and exit 2.
  The primary reason for `INCOMPLETE` follows the checks that actually
  caused it, in order of coverage, definitive gap, then material cross-check
  failure. A provisional gap stays visible in the findings even if a
  cross-check independently causes `INCOMPLETE`.
- Explicit cross-timeframe values are checked before Store access or
  publication. With M1 as primary, name higher targets. Otherwise name lower
  references. Repeats and order are preserved. Invalid pairs and unsupported
  auxiliary values return `invalid_argument` (exit 2 with JSON when requested),
  even for a missing or corrupt Store with `--persist`. Syntax errors such as
  a missing option argument still use argparse. Automatic M1 selection is
  deferred until the primary is usable.
- Cross-timeframe: compares a higher timeframe against bars aggregated from a
  lower one (M1 is the reference and is never a target), checks alignment, OHLC,
  bar counts, volume and spread. If the lower timeframe is missing, unreadable or
  insufficient, the result is `UNKNOWN` — never a forced pass. OHLC mismatches
  above 1% are `INCOMPLETE`; volume/spread differences are warnings. The
  aggregation is verification-only and is never written as authoritative
  high-timeframe data. Each ordered pair uses the requested range of target
  opens, even across months. Each distinct pair is evaluated once. Repetitions
  replay the same result and findings in their original order.
- `mismatch_ratio` is `mismatched / compared` rounded to six places for display.
  Zero comparisons give JSON `null`. Partial coverage keeps the ratio for
  compared bars and the pair stays `UNKNOWN`. When a selected reference is
  missing or invalid, all known primary targets count as insufficient. If the
  auxiliary target itself is unavailable the engine cannot count those targets.
  With full coverage, compare OHLC exactly and test the unrounded ratio.
  For 100 comparisons, one difference gives `PASS_WITH_WARNINGS` and two give
  `INCOMPLETE` for that pair. Tick-volume differences and spread differences
  over one point are diagnostic. Real volume is outside this comparison.
- Early history: the A1-D09 / D-50 pattern (a run of early bars spaced 23–25h
  apart) is labelled `early_history_daily_like` and
  `minute_completeness=UNKNOWN`. The single-timeframe rule still requires at
  least ten bars on M1, M5 or M15. Range `PASS` can coexist with unknown
  early minute completeness. No implicit five-timeframe check runs here.

#### Quality time bounds

Use `YYYY-MM-DDTHH:MM:SS[.sss]` with `Z` or `±HH:MM`. For `quality report`
and `quality list`, request bounds and list creation filters use integer UTC
milliseconds in the inclusive range `-62135596800000` to `253402300799999`
(UTC years 0001 through 9999). Ranges are half-open. A one-millisecond
window stays one millisecond. Creation filters use the stored creation time.
The same UTC limits apply to `quality early-history` and its Python API.
For example, a request starting at `2004-06-01T00:00:00.001Z` excludes
the bar that opened at `00:00:00.000Z`.

Report and list also accept basic dates and times, ISO week dates with a
weekday, a space or `t` as separator, reduced times down to hours, and
`±HH` or `±HHMM`. Offsets allow hours 00–23 and minutes 00–59.
A decimal point or comma after seconds may introduce a fraction. Digits
after milliseconds must all be zero. Invalid dates, fractional milliseconds,
offset seconds and out-of-range UTC conversions fail before publication
with `invalid_argument` and exit 2. Parsed values return an error object in
JSON mode. Option syntax errors such as missing values or unknown switches
can still produce usage text on stderr. The v1 Bar codec is unchanged.

#### Quality report CLI

```
quant-data quality report --timeframe M1 [--from <UTC>] [--to <UTC>] \\
  [--calendar <calendar.json>] [--cross-timeframe M5] [--no-auto-cross] \\
  [--source exness-mt5] [--symbol XAUUSDm] [--json] [--root <dir>] [--rule-version <label>]
```

Exit 0 means a report was produced, whatever the quality status;
`PENDING_OPERATOR`/`UNAVAILABLE` are explicit in the payload. Exit 2 is a bad
argument or invalid calendar (`calendar_invalid`); 3/4/5 retain the A1 meanings.
The command never takes the write lock, never creates a generation, revision,
quarantine or audit file, and does not alter staging. A2-3.2 adds an optional
report artefact under `quality-reports/` only; see §3.1.4. Before/after SHA snapshots
of every manifest, Parquet, revision and staging file are asserted by the tests
in `tests/test_data_quality.py`.

#### Explicit A1-D09 joint diagnostic

```powershell
quant-data quality early-history --root $root --all-timeframes --from $fromUtc --to $toUtc --json
```

Both a nonblank root and the full `--all-timeframes` flag are required.
The command validates all committed months and revisions in M1, M5, M15, H1
and H4. Obtain permission for that scope first. It never publishes a report,
calls MT5, acquires a write lock or changes the Store. It has no `--persist`,
`--calendar` or single-timeframe option. Optional UTC bounds only annotate
whether a sampled open falls in `[from,to)`. They do not restrict file access
or move the sample away from the earliest bars. Use `YYYY-MM-DDTHH:MM:SS`,
an optional decimal fraction (point or comma), then `Z` or `±HH:MM`.
Offsets require hours 00–23 and minutes 00–59, with no seconds.
This command converts the offset-aware time to epoch
milliseconds using integer arithmetic. A nonzero fraction below one
millisecond exits 2 before the Store is read. Trailing zeros are allowed.

The shared revision reader checks the full entry key against both bars and
the manifest dataset. Source, symbol, timeframe and integer opening time
must agree even when the file digest and the two bar hashes are valid.
Revision JSON must have unique keys at every nesting level. The
`changed_fields` array must contain nonblank field names. Compatibility
copies of the timestamp, field list, hashes, bars and ingest times may be
absent. If present, they must agree with the required entry fields,
including the JSON types inside each bar. Object key order is immaterial.
This checks the supplied field list and its copy. It does not recompute
the list of differences between the bars.

For each timeframe, search the first 20 observations for consecutive windows
of five bars whose open times are exactly 86,400,000 milliseconds apart.
Members of one group have first observations at most one day apart. The same
five UTC opens must match on OHLC and tick volume across members. Prices may
vary between days. Overlapping subgroups cannot establish a five-way match.

| Field | Meaning |
| --- | --- |
| `joint_result` | `MATCH` for one five-way window, `NO_MATCH` when all have at least five bars and none has a candidate, otherwise `UNKNOWN` |
| `early_history_daily_like` | At the top level a five-way match. In per-timeframe evidence, membership in a matching group of at least three |
| `partial_early_history_daily_like` | At least one daily candidate without a five-way match. Check `insufficient_timeframes` for missing or short inputs |
| `candidate_timeframes` / `matched_timeframes` | Timeframes with daily spacing / union of matching groups of at least two. Neither list alone proves co-occurrence |
| `groups` / `cooccurrence` | Exact matching windows with members, open bounds, count, intervals and request intersection / at least one group of three or more |
| `common_open_count` / `fields_match` | All opens common to the five samples / equality at every such open, or `null` when none coincide. One mismatched earlier open can make this false even with a later matching window |
| `evidence` | Per-timeframe availability, full row count and bounds, SHA-256 values for manifest, monthly and revision files, sample count, intervals and candidate windows |

Exit 0 means the diagnostic completed. `MATCH` here flags a daily-like pattern,
independent of historical report binding. Every result retains
`minute_completeness=UNKNOWN`. The diagnostic never upgrades a quality grade.
Invalid arguments exit 2. Structural and read failures exit 6. An absent
manifest is insufficient evidence. A malformed path component, a symbolic
link or reparse point at or below the root, a hard-linked input file or
duplicate metadata keys in a manifest fail validation. Only use a trusted
root and stable directory tree. Path checks cannot prevent a concurrent
directory substitution between inspection and opening a file.
The reader rechecks manifest digests and absence after sampling. Detected
changes return `store_io` with `retryable=true`. This check cannot guarantee a transaction across
timeframes or detect a change restored byte for byte between reads.

### 3.1.4 Persisted quality reports and comparison (M4-A2-3.2, implemented)

Quality reports are **audit artefacts**, not authoritative market data. They are
stored outside the Parquet store and can be deleted or archived without
changing a bar. A report is a single immutable JSON document:

```
data/
└── quality-reports/
    └── <source>/<symbol>/<timeframe>/
        └── <report_id>.json
```

The report directory has no lock, manifest, revision, generation, quarantine or
audit file. Writing a report never modifies `data/market` and never takes the
store write lock. Deleting the whole `quality-reports` directory loses audit
history only; it does not corrupt the store.

The resolved data root anchors both publication and history lookup. The
`quality-reports` directory itself must be a real child of that root. A
redirected report root is rejected even if it points back into the data root.
The reverse direction is also checked. A link at `market`, its supported
source, symbol or any of its five timeframe directories must not point into
the report tree or to an ancestor of it. Existing links must resolve before
any directory is created. This also rejects dangling NTFS short names that
might otherwise bind to a new report directory. A separate, reachable external
market directory is allowed. These checks cover Store identity directories
without traversing the contents of the market datasets.
Publication checks each existing component, rechecks after directory creation
and before linking, and rejects aliases such as a Windows drive specifier,
reserved device, trailing dot or space, or an existing name with different
case. On Windows the first publication also enforces the spelling of supported
Store identities. An invalid path argument exits 2. The operator must control
the directory during publication. Path checks alone cannot prevent a privileged
process from swapping directories during a system call.

Report schema version 1 contains at least:

| Field | Meaning |
| --- | --- |
| `report_schema_version` | Version of this report envelope (currently 1) |
| `report_id` | 64 lowercase hex digits of SHA-256 over the complete canonical `fingerprint` |
| `created_at` | UTC creation time, ISO 8601 |
| `source`, `symbol`, `timeframe` | Store identity the report evaluated |
| `requested_range` | Requested `[from_ms, to_ms)`, with the boundary recorded |
| `generation`, `manifest_hash` | Store state the report evaluated |
| `calendar_version`, `calendar_status`, `calendar_sha256` | Calendar input |
| `quality_engine_version` | v1 label copied from `quality_report.rule_version`. See `quality_report.engine_version` for the implementation |
| `quality_status` | One of `PASS`, `PASS_WITH_WARNINGS`, `INCOMPLETE`, `INVALID`, `UNKNOWN` |
| `findings` | The engine's issues, copied verbatim |
| `counts` | Exact copy of the engine counts. Severity counts cover retained findings. `total` includes `issues_omitted`. |
| `quality_report` | The complete read-only A2-3.1 report payload |
| `fingerprint` | `fingerprint_schema_version`, `input` and `quality_content_hash` |
| `report_hash` | SHA-256 over the record without `report_hash` |

A production example is intentionally not included: the quality status depends
on a real operator calendar and real store contents. See §3.1.3 for the calendar
status semantics.

#### Fingerprint and idempotency

The **input fingerprint** records the inputs used to evaluate the dataset.

- `input_schema_version`, `report_schema_version` and `quality_engine_version`
- Quality options (`cross_timeframes`, `auto_cross`)
- `store`, `source`, `symbol` and `timeframe`
- `generation`, `manifest_hash` and `store_content_hash`
- Requested `from_ms` and `to_ms`
- Calendar version, status and file SHA-256

Each evaluated timeframe uses one manifest snapshot. The reader hashes the
same bytes it parses, then validates the files named by that manifest. If a
writer commits again during evaluation, the recorded generation and hash
still refer to the same snapshot. Independent timeframes have independent
commit points. No Store write lock or global transaction is involved.
An empty manifest is only treated as an empty dataset if its identity matches
the requested source, symbol and timeframe. A mismatch reports `INVALID` and
retains the SHA-256 of the manifest read.

New reports with cross-timeframe checks use `input_schema_version=2`. The
report envelope and outer fingerprint stay at version 1. The input includes
two ordered lists with one entry per check, preserving duplicate requests.

- `effective_cross_checks` contains the actual target and reference timeframes,
  including automatic M1 checks.
- `auxiliary_inputs` mirrors each check's `auxiliary_input`. It records the
  other timeframe, generation, manifest SHA-256 and Store content hash.
  A missing or inapplicable input retains the timeframe with null identity
  fields. An invalid dataset retains the manifest SHA-256 if bytes were read.

Reports without cross-checks retain their version 1 input structure. All
historical v1 records retain their original IDs and fingerprints. Historical
verification never reconstructs old inputs from the current Store. Fresh
evaluation includes the actual engine marker in the quality content hash,
so even a report without cross-checks receives a new ID after this upgrade.

`--rule-version` accepts a nonblank label. It cannot select an older algorithm.
The independently recorded `quality_report.engine_version` is fixed by code.
Records before `a2-3.1.1` may lack this marker. The reader retains their
original bytes and IDs. For records without a marker or with `a2-3.1.0`
or `a2-3.1.1`, it checks request aliases with the original floating-point
seconds conversion. This preserves historical rounding even when the integer
millisecond and its displayed alias differ. New records require exact
millisecond aliases. Only the embedded engine selects this compatibility
path. Existing records cannot recover a millisecond already lost on input.
An explicit malformed marker is rejected. A change to the label **or** the
marker gives `quality_engine_version_changed` and `NOT_COMPARABLE`. Inspect
`dimensions.quality_engine_version` and `dimensions.engine_version` respectively.
The combined flag `quality_engine_changed` covers either change. Two historical
records with no marker still use their original comparison semantics.

Use an upgraded reader for any comparison or binding involving a new record.
Readers before `a2-3.1.1` only check the caller label.
Such a reader can incorrectly return `MATCH` when a new report carries the
old default label, or `COMPARABLE` when both labels agree, even for a custom
label. The `a2-3.1.1` reader understands the engine marker but may reject a
new timestamp it cannot represent precisely. Upgrade readers first and
keep new records separate from old consumers on rollback.
Changing the label never restores the old algorithm.

The `a2-3.1.3` reader accepts records without `covers_effective_range`.
The new evidence contributes to the content hash of new reports only.
No history is rewritten. Legacy records with illegal pair directions may
still pass `quality verify` for file integrity. Binding rejects those options
as `quality_report_invalid` (exit 6). Valid old records with complete inputs
become `STALE` against the new engine, even under the same caller label.
Report and fingerprint schemas remain v1, with v2 input for evaluated pairs.

The **quality content hash** is the SHA-256 of the canonical engine report with
`generated_at` removed. To reproduce `report_id`, hash the entire `fingerprint`
object, including its schema version, `input` and `quality_content_hash`. Use
UTF-8 JSON with sorted keys, ASCII escapes and no formatting whitespace.
Only changing the evaluation timestamp leaves the id unchanged. In version 1,
the content hash includes `dataset.dataset_dir` when present, and the input
preserves the order and repetitions of `cross_timeframes`. Relocating the store
or reordering those options can therefore change the id.
Test determinism by constructing records independently at two clocks before
publication. Their content hashes and IDs agree. The envelope `report_hash`
also covers creation time and can differ. It checks file consistency and
provides no signature or proof of authorship.

Rules:

1. Same inputs and same quality content: return the existing record with
   `written=false`, `idempotent=true`. The file is not rewritten. The CLI prints
   the current evaluation's `quality_report.generated_at`. Use `show` to retrieve
   the original creation time of the saved record.
2. Same `report_id` but different quality content: `QUALITY_REPORT_CONFLICT`;
   nothing is overwritten.
3. A new generation, manifest hash, calendar version/status, engine version or
   report schema version produces a new id. Old reports remain readable.
4. A report is published with a temporary file, `fsync`, a read-back
   validation, then an atomic no-overwrite hard link. A crash or failed write
   leaves any existing report intact and leaves at most a temporary file that
   the next list/verify reports as `orphaned_temp_files`. Directory `fsync` is
   best effort. `written=true` confirms publication but cannot guarantee that
   the directory entry will survive a power loss.

This is deliberately fail-safe rather than automatic cleanup: A2-3.2 does not
delete reports, including corrupt ones.

#### History and comparison CLI

```
quant-data quality report --timeframe M1 [--from <UTC>] [--to <UTC>] \
  [--calendar <calendar.json>] [--cross-timeframe M5] [--no-auto-cross] \
  [--persist] [--json] [--root <dir>]
quant-data quality list [--source S] [--symbol X] [--timeframe M1] \
  [--from <UTC>] [--to <UTC>] [--created-from <UTC>] [--created-to <UTC>] \
  [--status PASS] [--limit N] [--offset N] [--json]
quant-data quality show --report-id <id> [--json]
quant-data quality verify [--report-id <id>] [--json]
quant-data quality compare --base <id> --target <id> [--json]
```

`report` without `--persist` remains the A2-3.1 read-only evaluation. With
`--persist` it writes the immutable report and prints `written`, `idempotent`,
`report_id` and `quality_report`. `list` filters requested-range overlap using
half-open intervals; `created-from`/`created-to` filter creation time.
History scans skip linked subdirectories and exclude files outside the report
root, including orphan temporary files. A report must have exactly three
parent components under that root, matching `source`, `symbol` and `timeframe`.
The actual filename must equal `<report_id>.json` with exact case, including
on Windows. A misplaced report, duplicate JSON key, non-finite number or
mismatched count makes that report invalid. Counts must be non-negative
integers and agree with the retained
findings and omitted count even if the file hash is recomputed. Both `list` and
`verify` continue scanning other reports. `verify` recomputes the record hash
and fingerprint and exits 6 on failure. `show` returns 4 for a missing report
and 6 for an invalid one.

A missing report root at the start of a scan means empty history. If that
path is a regular file, or a directory or report file cannot be inspected or
read during a scan, history commands return `store_io` and exit 6. They cannot
certify a partial scan or report a hidden ID as missing. A publisher removing its own
temporary file during the scan is expected and does not invalidate the scan.

`compare` is only meaningful when both records describe the same store
identity, requested range, report schema, engine version and quality options.
It compares `fingerprint.input.quality_options` exactly, including `auto_cross`
and the ordered `cross_timeframes` list. A difference adds the reason
`quality_options_changed`. The summaries and `dimensions.quality_options` show
the recorded options for both reports. Any incompatibility returns
`NOT_COMPARABLE` with `findings`, `change_summary.findings_changed` and
`change_summary.quality_result_changed` set to `null`. The recorded statuses
alone cannot establish an improvement or regression.

Further reasons for `NOT_COMPARABLE` protect against incomplete evidence.

| Reason | Meaning |
| --- | --- |
| `effective_cross_checks_changed` | The requested options stayed the same but the actual check pairs changed, e.g. when M1 became available. |
| `auxiliary_inputs_unavailable` | A historical cross-check lacks auxiliary snapshots. Auxiliary changes are unknown. `data_changed` is null unless a primary change is known. |
| `findings_truncated` | At least one report omitted issues. The total and omitted counts are still shown in `dimensions.findings_total` and `dimensions.issues_omitted`. |

The summary includes `effective_cross_checks_changed`, `auxiliary_data_changed`
and `findings_total_changed`. When options differ, auxiliary data changes are
assessed only for shared timeframes. With unchanged options, a change in
automatic M1 availability counts as a data change when both primary datasets
were evaluated. If the checks differ because a missing, invalid or empty
primary dataset prevented evaluation, `auxiliary_data_changed` is null.
A known change to the primary dataset still sets `data_changed` to true.
A revision to an auxiliary dataset can change the report ID and `data_changed`
even when the aggregate and all findings are unchanged.

For comparable reports, the command compares findings as a multiset, counting
added, resolved and persistent findings. New OHLC, volume and spread findings
identify both `target` and `reference`. Older findings retain their original
fields, so re-evaluation can produce a new ID when those details are added.
The command also compares the ordered cross-timeframe results, including
status, counts and recorded examples, excluding only `auxiliary_input`.
`cross_timeframe_result_changed` detects a change of the affected pair even
when the overall status and finding totals are identical. A change in that
result, the overall status or the finding multiset sets `quality_result_changed`.
Both result flags are null for an incompatible comparison.

The dimensions include `generation`,
`manifest_hash`, `store_content_hash`, calendar, engine, options, schema and
quality status. The summary flags `data_changed`, `calendar_changed`,
`quality_engine_changed`, `quality_options_changed`, `report_schema_changed`,
`quality_status_changed`, `findings_changed` and `quality_result_changed`.

### 3.1.5 Checking a historical quality report against the Store (M4-A2-3.3)

Use an explicit persisted report ID and primary timeframe. The caller chooses
the Store root and, if applicable, the current calendar file.

```powershell
quant-data status --root $root --timeframe M1 --quality --report-id $id --calendar $calendar --json
quant-data verify --root $root --timeframe M1 --quality --report-id $id --calendar $calendar --json
```

The same source and symbol defaults apply (`exness-mt5`, `XAUUSDm`).
These commands take the UTC half-open range and cross-timeframe options
from the verified report. They never choose a report by recency, follow
paths recorded in a report, publish a report or change a manifest.
Omit `--calendar` to declare that no current calendar is available.
Use `quality verify` for historical integrity alone.

| Result | Meaning | status exit | verify exit |
| --- | --- | ---: | ---: |
| `MATCH` | The captured evidence agrees with the report. | 0 | 0 |
| `STALE` | At least one known input changed. | 0 | 6 |
| `UNVERIFIABLE` | Evidence needed for the comparison is missing. | 0 | 6 |
| Argument error | Invalid combination, identity mismatch or invalid explicit calendar. | 2 | 2 |
| Report absent | A valid ID was not found. | 4 | 4 |
| Integrity or I/O error | Duplicate or corrupt report, incomplete scan, invalid Store or unreadable reference. | 6 | 6 |

`--report-id` and `--calendar` require `--quality` on these two commands.
File verification (`--file`, `--month`) is separate. On a completed comparison
`ok` reflects command success. Both commands return `report_id`, `report_valid`,
`reported_quality_status`, `requested_range` and `quality_binding`, even when
strict verification rejects a non-match. The binding includes `recorded` and
`observed` evidence. The following excerpts omit those two objects, the ID
and range for readability. They show the same synthetic report, first with
its calendar and then without the file argument.

```json
{"ok":true,"report_valid":true,"reported_quality_status":"PASS","quality_binding":{"state":"MATCH","reasons":[]}}
```

```json
{"ok":false,"report_valid":true,"reported_quality_status":"PASS","quality_binding":{"state":"UNVERIFIABLE","reasons":["calendar_evidence_missing"]}}
```

The report reader checks that every non-null requested millisecond value
can be represented as a UTC timestamp. When present, the ISO strings and
`coverage.requested_from` and `coverage.requested_to` must agree with those
values. Inferred coverage bounds remain distinct from the requested range.

Each timeframe uses a single manifest byte snapshot for parsing and SHA-256.
The reader validates its identity and referenced Parquet and revision files.
Generation alone cannot identify the snapshot. Even a formatting change
to the manifest can produce `manifest_hash_changed`. Relocating identical
inputs to another root preserves the comparison. A concurrent commit may
supersede a snapshot before the command returns. There is no global
transaction across timeframes.

When a historical file list is incomplete, the reader cross-checks the
remaining month names and any available file metadata. Contradictory
historical lists are invalid. Nonempty month and revision evidence can
still show changes even if the dataset summary itself is missing.

The reader checks the effective ordered pairs, including repeated checks and
automatic M1 selection. It reuses a snapshot for each distinct auxiliary.
An automatic M1 appearing or disappearing can change the set of checks.
A missing required auxiliary or a v1 cross-check without historical evidence
prevents verification. Missing or empty primary data also prevents verification.
The calendar comparison includes raw file SHA-256, version, verification
status, instrument and effective dates. An absent calendar on both sides can
match. Binding checks both the v1 label and the independent engine marker
against the running version. An older record without a marker is stale even
when its label happens to match the current engine. A custom label differing
from the default also stays stale. This conservative check leaves the old
quality result and file intact. A missing marker is shown as `null` in the
binding evidence. Missing required Store or calendar evidence still takes
precedence over a known engine change.

Errors take precedence. Missing evidence takes precedence over known changes
and the reasons retain both, ordered by primary, check selection, auxiliary,
calendar and rule version. A match does not regrade the historical result,
certify the calendar or establish quality outside the requested range.
For example, `UNKNOWN` and `INCOMPLETE` can both match. See the
[operator acceptance checklist](M4-A2-3-3_CALENDAR_ACCEPTANCE.md).

For automation, check command errors and file integrity first, then binding
state, the reported grade and the independent evidence required by the use
case. For example, `quality report` can exit 0 with `INVALID`. Plain `verify`
returns 6 for a malformed manifest but can return 4 for an invalid committed
price. `verify --quality` treats that bad row as an integrity failure (6).
For `quality verify --report-id`, a well-formed absent ID and a damaged report
both give 6. Inspect `invalid[0].code` to distinguish them. The binding commands
return 4 for an absent ID. None of these commands certifies a live venue.

### 3.2 Ticks

For sources that provide them, same partitioning at a finer resolution
(`<year>/<month>/<day>.parquet`).

| Column | Arrow type | Notes |
| --- | --- | --- |
| `timestamp` | `timestamp[ms, UTC]` | |
| `bid` | `float64` | |
| `ask` | `float64` | |
| `last` | `float64` | Nullable |
| `volume` | `float64` | Nullable |
| `synthetic` | `bool` | |

### 3.3 Run artifacts

`runs/<run_id>/trades.parquet`: mirrors the `fill` table, plus `run_id`, so a
run can be exported without touching SQLite.

`runs/<run_id>/equity.parquet`:

| Column | Arrow type |
| --- | --- |
| `timestamp` | `timestamp[ms, UTC]` |
| `equity` | `float64` |
| `drawdown` | `float64` |
| `position_value` | `float64` |

### 3.4 The `synthetic` column

Every market-data file carries it. This is the enforcement point for the rule
that simulated data must never be passed off as real: a query can filter on it,
a report can label it, and a file that claims to be real MT5 data but has
`synthetic = true` is detectable after the fact.

---

## 4. Conventions

| Concern | Rule |
| --- | --- |
| Timestamps | RFC 3339 UTC (`2026-12-07T21:00:00.000Z`) in SQLite; `timestamp[ms, UTC]` in Parquet |
| Ids | ULID — sortable by creation time, no coordination needed |
| Money | `REAL`/`float64` is accepted for prices; **accounting sums use `DECIMAL` semantics** in the reporting layer, not float accumulation |
| Booleans | SQLite `INTEGER` 0/1 |
| Nulls | Absent, not `0` — a missing limit price is not a zero limit price |
| Deletion | Soft for catalog rows (`enabled = 0`), never for `audit_log` |

On money: storing `float64` is a deliberate, documented trade-off. Prices from
MT5 arrive as doubles; converting them to fixed-point on ingest would invent
precision that does not exist. The rule is therefore: **store what the venue
sent, sum in decimal**. An equity curve that sums floats will drift, and a
drifted P&L is a wrong P&L.

---

## 5. Migration policy

1. One migration file per version, numbered, idempotent where possible.
2. A migration runs inside a transaction; failure rolls back.
3. `schema_version` is updated in the same transaction as the change.
4. Downgrade is refused at startup, not attempted.
5. A destructive migration (dropping a column) requires an explicit operator
   flag and a backup taken by the tool, not by hand.

---

## 6. Retention

| Data | Default retention |
| --- | --- |
| `audit_log` | Forever |
| `run`, `order`, `fill` | Forever |
| Bars | Forever |
| Ticks | 90 days |
| Logs (files) | 14 days |

Retention is configuration, not a hard-coded constant. Deleting audit rows is
not a supported operation.

---

## 7. What M0 fixes

| Fixed now | Deferred |
| --- | --- |
| Table and column shapes | SQLite version, migration tool |
| Partition layout | Compression codec, row-group size |
| UTC + ULID conventions | Retention enforcement job |
| `synthetic` labelling | Data validation on ingest (M4) |
| Audit fields | Audit write path (M1) |

The deferred items are all *implementation*; none of them changes the shape
above, which is why the shape can be fixed before the code exists.
