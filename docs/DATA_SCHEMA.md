# Quant Platform — Data Schema

Status: **partially implemented**. M4-A2-1 implements the authoritative bar
store described in §3.1–§3.1.1 (Python + pyarrow, Parquet, manifest, revision,
write lock). SQLite (§2), ticks (§3.2), run artifacts (§3.3), DuckDB and the
retention job remain design-only.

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
with code 7; stale locks are reported but never deleted automatically. Commit
order is: lock → validate old manifest → write temp Parquet + fsync + atomic
replace → write revision JSON → atomically replace manifest → release lock.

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
