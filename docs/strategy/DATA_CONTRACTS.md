# Strategy Engine — Data Contracts

- Status: **design only, nothing implemented, no migration written.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md) and
  [STRATEGY_API.md](STRATEGY_API.md)

This document fixes three things: what a strategy message looks like on the
wire, what it looks like in SQLite, and what it is allowed to look like. It
does not create a database, and it does not change
[`../DATA_SCHEMA.md`](../DATA_SCHEMA.md).

---

## 1. Contract rules

| # | Rule | Why |
| --- | --- | --- |
| 1 | Every persisted type carries `schema_version` | A row without a version cannot be migrated or rejected |
| 2 | Every timestamp is RFC 3339 UTC with milliseconds, from the injected clock | ADR-0012; two clocks make determinism impossible |
| 3 | Money and quantities are canonical decimal `TEXT`, never `REAL` | Exact sums; see C-4 |
| 4 | Ids are ULIDs unless stated otherwise | Sortable without coordination |
| 5 | Enums are stored as their uppercase string, never an ordinal | A reordered enum must not silently re-map history |
| 6 | A nullable field means "not known"; `0` means "known to be zero" | The distinction is the whole point of `FLAT` vs no signal |
| 7 | `policy_hash` accompanies every derived artifact | Reproducibility; same inputs + same hash = same output |
| 8 | Nothing in this schema stores a credential, a token, or an account number | `../SECURITY.md` §5 |
| 9 | Additive only: no existing column is renamed or retyped by this design | M1/M2 modules are not refactored |
| 10 | Every table that records a decision also records *why* | "Why did it go long" must be answerable without application logs |

Rule 10 is the one that costs storage and is worth it. A trade intent with no
`composition` trace is a number with no history.

---

## 2. Type mapping

| Domain (Rust) | Wire (protobuf) | Store (SQLite) | Note |
| --- | --- | --- | --- |
| `Symbol` | `string` | `TEXT NOT NULL` | Broker symbol, e.g. `EURUSD` |
| `StrategyId` | `string` | `TEXT NOT NULL` | Reverse-DNS plugin id (PLUGIN_SPEC §3) |
| `InstanceId` | `string` | `TEXT PRIMARY KEY` | ULID |
| `IntentId` | `string` | `TEXT PRIMARY KEY` | Deterministic hash, not a ULID |
| `Timestamp` | `google.protobuf.Timestamp` | `TEXT` RFC 3339 UTC | Milliseconds |
| `Decimal` | `string` (canonical) | `TEXT NOT NULL` | See §2.1 |
| `Direction` | enum `Direction` | `TEXT` | `LONG` / `SHORT` / `FLAT` |
| `RegimeKind` | enum `RegimeKind` | `TEXT` | `TRENDING` / `RANGING` / `VOLATILE` / `QUIET` / `UNKNOWN` |
| `f64` strength/confidence | `double` | `TEXT` decimal | Stored as text to keep byte-identical round-trips |
| `Vec<(StrategyId, f64)>` | `repeated Contribution` | JSON `TEXT` | Bounded size; see §6.1 |

### 2.1 Canonical decimal form

```
^-?(0|[1-9][0-9]*)(\.[0-9]{1,8})?$
```

No exponent, no leading `+`, no leading zeros, at most 8 fractional digits
(prices arrive with 5, quantities with 2, so 8 leaves headroom without inviting
float-like values). `-0` is normalised to `0`. A value that does not match is a
deserialisation error, not a coercion.

This mirrors the money rule in [`../DATA_SCHEMA.md`](../DATA_SCHEMA.md) §4
("store what the venue sent, sum in decimal") and resolves C-4 for new tables
only.

### 2.2 Why `f64` fields are stored as text

A `f64` written to SQLite as `REAL` cannot round-trip to the same protobuf
`double` in every case, and `policy_hash` is computed over the serialised form.
Storing the shortest round-trip representation as `TEXT` means the hash is
stable across platforms. This is a deliberate cost: comparisons on these columns
require parsing, and no query in this design sorts or ranges over them.

---

## 3. Wire contract (`quant.v1.strategy`)

New proto file `proto/quant/v1/strategy.proto`, package `quant.v1.strategy`.
It imports `common.proto` and `events.proto` and duplicates no message.

### 3.1 Enums

```protobuf
enum Direction {
  DIRECTION_UNSPECIFIED = 0;
  DIRECTION_LONG = 1;
  DIRECTION_SHORT = 2;
  DIRECTION_FLAT = 3;
}

enum RegimeKind {
  REGIME_KIND_UNSPECIFIED = 0;
  REGIME_KIND_TRENDING = 1;
  REGIME_KIND_RANGING = 2;
  REGIME_KIND_VOLATILE = 3;
  REGIME_KIND_QUIET = 4;
  REGIME_KIND_UNKNOWN = 5;
}

enum RegimeSource {
  REGIME_SOURCE_UNSPECIFIED = 0;
  REGIME_SOURCE_RULE = 1;
  REGIME_SOURCE_MODEL = 2;
  REGIME_SOURCE_RULE_OVER_MODEL = 3;
}

enum InstanceState {
  INSTANCE_STATE_UNSPECIFIED = 0;
  INSTANCE_STATE_DEFINED = 1;
  INSTANCE_STATE_WARMING = 2;
  INSTANCE_STATE_ACTIVE = 3;
  INSTANCE_STATE_SHADOW = 4;
  INSTANCE_STATE_SUSPENDED = 5;
  INSTANCE_STATE_FAULTED = 6;
}

enum CompositionMode {
  COMPOSITION_MODE_UNSPECIFIED = 0;
  COMPOSITION_MODE_INDEPENDENT = 1;
  COMPOSITION_MODE_WEIGHTED = 2;
  COMPOSITION_MODE_CONDITIONAL = 3;
}

enum IntentVerdictKind {
  INTENT_VERDICT_KIND_UNSPECIFIED = 0;
  INTENT_VERDICT_KIND_ACCEPTED = 1;
  INTENT_VERDICT_KIND_REJECTED = 2;
  INTENT_VERDICT_KIND_DEFERRED = 3;
}
```

`InstanceState` is a **new** enum, not a reuse of the plugin lifecycle
(`VALIDATED`/`STARTING`/`READY`/…). A strategy instance can be `ACTIVE` while
its plugin process is `READY`; conflating them loses the distinction between "the
process is alive" and "the strategy is allowed to act". This is conflict C-6.

### 3.2 Messages

```protobuf
message Signal {
  string strategy_id = 1;
  string instance_id = 2;
  string symbol = 3;
  Direction direction = 4;
  double strength = 5;          // [0,1]
  google.protobuf.Timestamp as_of = 6;
  uint64 sequence = 7;
  RegimeKind regime = 8;        // optional; UNSPECIFIED = not stated
  string rationale = 9;         // <= 256 chars, non-authoritative
}

message RegimeState {
  string symbol = 1;
  RegimeKind kind = 2;
  RegimeSource source = 3;
  double confidence = 4;        // [0,1]
  google.protobuf.Timestamp as_of = 5;
  bool disagreement = 6;
}

message Contribution {
  string strategy_id = 1;
  double weight = 2;            // signed contribution
}

message CompositionTrace {
  repeated Contribution contributions = 1;
  repeated Contribution applied_weights = 2;
  RegimeKind regime = 3;
  CompositionMode mode = 4;
}

message TradeIntent {
  string intent_id = 1;
  string symbol = 2;
  string target_quantity = 3;   // canonical decimal
  string observed_quantity = 4;
  string delta_quantity = 5;
  OrderTypeHint recommended_order_type = 6;
  string limit_price = 7;       // canonical decimal, empty = none
  string stop_price = 8;
  CompositionTrace composition = 9;
  double confidence = 10;
  google.protobuf.Timestamp expires_at = 11;
  google.protobuf.Timestamp created_at = 12;
  string policy_hash = 13;
  uint32 schema_version = 14;
}

message IntentVerdict {
  IntentVerdictKind kind = 1;
  string order_id = 2;                                // when ACCEPTED
  quant.v1.common.ErrorCode code = 3;                 // when REJECTED
  string reason = 4;
  uint64 retry_after_ms = 5;                          // when DEFERRED
}

message PositionReport {
  string symbol = 1;
  string target_quantity = 2;
  string observed_quantity = 3;
  bool stale = 4;
  google.protobuf.Timestamp observed_at = 5;
  string drift = 6;             // canonical decimal
}

message InstanceStatus {
  string instance_id = 1;
  string strategy_id = 2;
  string strategy_version = 3;
  string symbol = 4;
  InstanceState state = 5;
  uint64 signals_total = 6;
  uint64 intents_total = 7;
  uint64 rejects_total = 8;
  google.protobuf.Timestamp last_signal_at = 9;
  string last_error = 10;
}
```

`TradeIntent` uses `string` for every decimal, including on the wire. A
`double` quantity in a financial message is a defect waiting for a rounding bug;
the cost is one parse on each side, and it is paid once.

### 3.3 Service

```protobuf
service StrategyService {
  rpc Register(RegisterRequest) returns (RegisterResponse);
  rpc SetEnabled(SetEnabledRequest) returns (SetEnabledResponse);
  rpc ListStrategies(ListStrategiesRequest) returns (ListStrategiesResponse);
  rpc GetRegime(GetRegimeRequest) returns (GetRegimeResponse);
  rpc GetPosition(GetPositionRequest) returns (GetPositionResponse);
  rpc IngestSignals(IngestSignalsRequest) returns (IngestSignalsResponse);
  rpc StreamStrategyEvents(StreamStrategyEventsRequest)
      returns (stream StrategyEvent);
}

message IngestSignalsRequest {
  quant.v1.common.RequestContext context = 1;
  repeated Signal signals = 2;
}

message IngestSignalsResponse {
  quant.v1.common.Ack ack = 1;
  uint32 accepted = 2;
  repeated SignalRejection rejected = 3;
  // Present only when the cycle produced an executable intent.
  TradeIntent intent = 4;
  IntentVerdict verdict = 5;
}
```

`IngestSignalsResponse` carries both the intent and the verdict. A caller
therefore learns "what was decided" and "what the gateway said" in one round
trip, which is what makes the plugin-side test in `ACCEPTANCE.md` §4.4 a plain
assertion rather than a wait.

### 3.4 Event contract

Strategy events are `EngineEvent::Strategy(StrategyEvent)` in Rust and
`ServerMessage` bodies on the push channel. The proto additions are additive:

```protobuf
// events.proto — appended, existing field numbers untouched
enum Channel {
  // ... existing 1..5 ...
  CHANNEL_STRATEGY = 6;
}

message ServerMessage {
  // ... existing bodies 4..12 ...
  StrategyEvent strategy = 13;
}

message StrategyEvent {
  oneof body {
    InstanceStatus status = 1;
    TradeIntent intent = 2;
    IntentVerdict verdict = 3;
    RegimeState regime = 4;
    ShadowVerdict shadow = 5;
  }
}
```

Field number 13 for a new `oneof` member is safe: protobuf tolerates unknown
fields, and the existing `body` oneof has no reserved range that includes it.

---

## 4. Rust domain mirror

The domain types in `STRATEGY_API.md` §2 are the source of truth; this section
records only the four things a wire contract cannot express.

| Property | Where enforced |
| --- | --- |
| `strength ∈ [0,1]`, not NaN | `StrategySignal::new` returns `Result` |
| `delta == target - observed` | `TradeIntent::new` computes it; no setter |
| `intent_id` deterministic | `IntentId::derive(instance, symbol, sequence, policy_hash)` |
| `expires_at > created_at` | Validated in `TradeIntent::new` |

No `serde` derive appears on these types. Serialisation is the adapter's job and
lives in `engine-server`, per ADR-0002.

---

## 5. Error mapping

Every strategy error maps onto the existing nine-value taxonomy. No new code is
added; `RISK_REJECTED = 6` finally has a producer.

| Condition | `ErrorCode` | gRPC status |
| --- | --- | --- |
| Signal failed validation (NaN, stale, wrong symbol) | `INVALID_ARGUMENT` (1) | `InvalidArgument` |
| Unknown strategy or instance id | `NOT_FOUND` (2) | `NotFound` |
| Wire version incompatible | `PROTOCOL_MISMATCH` (3) | `FailedPrecondition` |
| Strategy not permitted to act (disabled, shadow, suspended) | `FORBIDDEN` (4) | `PermissionDenied` |
| No sink configured / gateway down | `UNAVAILABLE` (5) | `Unavailable` |
| Gateway rejected the intent | `RISK_REJECTED` (6) | `FailedPrecondition` |
| Internal invariant broken | `INTERNAL` (7) | `Internal` |
| Intent expired before submission | `DEADLINE_EXCEEDED` (8) | `DeadlineExceeded` |

`RISK_REJECTED` uses `FailedPrecondition` because the request was well-formed
and the client is not at fault — the account state forbade it. That is exactly
what `FailedPrecondition` means, and it keeps `PermissionDenied` for "you may
never do this" rather than "you may not do this now".

---

## 6. SQLite schema (additive)

Five tables. No existing table is altered. All are created by a migration that
runs after the existing `schema_version` migrations, and each carries
`schema_version` where it stores derived data.

### 6.1 `strategy`

Strategy definition, mirroring the manifest.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | Reverse-DNS `plugin.id` |
| `version` | `TEXT NOT NULL` | Semver |
| `kind` | `TEXT NOT NULL` | Always `strategy` for this table |
| `manifest_hash` | `TEXT NOT NULL` | Detects an edited manifest |
| `enabled` | `INTEGER NOT NULL DEFAULT 0` | Off by default, like `plugin_registry` |
| `default_params` | `TEXT` | JSON, validated against the manifest schema |
| `created_at` | `TEXT NOT NULL` | |
| `schema_version` | `INTEGER NOT NULL` | |

### 6.2 `strategy_instance`

A concrete strategy running a concrete parameter set on a concrete symbol.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | ULID |
| `strategy_id` | `TEXT NOT NULL REFERENCES strategy(id)` | |
| `strategy_version` | `TEXT NOT NULL` | Pinned at creation |
| `symbol` | `TEXT NOT NULL` | |
| `params` | `TEXT NOT NULL` | JSON, canonical form for hashing |
| `params_hash` | `TEXT NOT NULL` | SHA-256 of canonical JSON |
| `state` | `TEXT NOT NULL` | `DEFINED｜WARMING｜ACTIVE｜SHADOW｜SUSPENDED｜FAULTED` |
| `weight` | `TEXT` | Canonical decimal; `NULL` in `SHADOW` |
| `created_at` | `TEXT NOT NULL` | |
| `updated_at` | `TEXT NOT NULL` | |
| `schema_version` | `INTEGER NOT NULL` | |

`UNIQUE(strategy_id, strategy_version, symbol, params_hash)` — the same
configuration cannot be instantiated twice by accident, which is what makes
"enable twice" idempotent.

### 6.3 `strategy_signal`

Append-only. High volume, short retention.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | Monotonic |
| `instance_id` | `TEXT NOT NULL` | No FK: signals outlive instances |
| `symbol` | `TEXT NOT NULL` | |
| `direction` | `TEXT NOT NULL` | |
| `strength` | `TEXT NOT NULL` | Canonical decimal |
| `sequence` | `INTEGER NOT NULL` | Per instance |
| `as_of` | `TEXT NOT NULL` | |
| `regime` | `TEXT` | |
| `recorded_at` | `TEXT NOT NULL` | When the platform saw it |

`UNIQUE(instance_id, sequence)` — a duplicate sequence is a strategy bug and is
rejected rather than merged. Retention: 7 days by default, configurable, and
deleting these is a supported operation (unlike `audit_log`).

### 6.4 `regime_observation`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | |
| `symbol` | `TEXT NOT NULL` | |
| `kind` | `TEXT NOT NULL` | |
| `source` | `TEXT NOT NULL` | |
| `confidence` | `TEXT NOT NULL` | Canonical decimal |
| `disagreement` | `INTEGER NOT NULL DEFAULT 0` | 0/1 |
| `as_of` | `TEXT NOT NULL` | Feature timestamp |
| `features_hash` | `TEXT NOT NULL` | Which feature set produced it |
| `recorded_at` | `TEXT NOT NULL` | |

`UNIQUE(symbol, as_of, features_hash)` — recomputing the same observation twice
does not create a second row. This is what makes regime classification
replayable.

### 6.5 `trade_intent`

The audit spine.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | Deterministic hash (§2.3) |
| `instance_id` | `TEXT NOT NULL` | |
| `symbol` | `TEXT NOT NULL` | |
| `target_quantity` | `TEXT NOT NULL` | Canonical decimal |
| `observed_quantity` | `TEXT NOT NULL` | |
| `delta_quantity` | `TEXT NOT NULL` | |
| `recommended_order_type` | `TEXT NOT NULL` | |
| `limit_price` | `TEXT` | Null = none |
| `stop_price` | `TEXT` | Null = none |
| `composition` | `TEXT NOT NULL` | JSON `CompositionTrace`, bounded |
| `confidence` | `TEXT NOT NULL` | |
| `policy_hash` | `TEXT NOT NULL` | |
| `created_at` | `TEXT NOT NULL` | |
| `expires_at` | `TEXT NOT NULL` | |
| `verdict_kind` | `TEXT` | `ACCEPTED｜REJECTED｜DEFERRED`, null while pending |
| `verdict_code` | `TEXT` | `ErrorCode` name when rejected |
| `verdict_reason` | `TEXT` | |
| `order_id` | `TEXT` | Set when accepted |
| `verdict_at` | `TEXT` | |
| `schema_version` | `INTEGER NOT NULL` | |

`UNIQUE(id)` is the idempotency guarantee: a repeated composition hits the
primary key, and the second write is a no-op that returns the stored verdict.
This is the SQLite-level expression of "retrying a rejected intent is a bug, and
it is detectable".

Notably absent: no `account_id`, no `broker_order_id`, no credential. Those
belong to `order`, downstream, and this table must not become a shadow of it.

### 6.6 `shadow_run`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | ULID |
| `instance_id` | `TEXT NOT NULL` | The shadow candidate |
| `baseline_run_id` | `TEXT NOT NULL` | Points at `run(id)` from `DATA_SCHEMA` §2.3 |
| `shadow_run_id` | `TEXT NOT NULL` | Also a `run(id)` |
| `declared_at` | `TEXT NOT NULL` | When the comparison was declared |
| `finished_at` | `TEXT` | |
| `verdict` | `TEXT` | `PROMOTE｜HOLD｜REJECT`, null while running |
| `gate_report` | `TEXT` | JSON, G0–G5 booleans |
| `promoted_by` | `TEXT` | Operator id, null unless promoted |
| `promoted_at` | `TEXT` | |
| `schema_version` | `INTEGER NOT NULL` | |

`baseline_run_id` is where the "shadow never modifies baseline" rule becomes
visible in the schema: this table *references* the baseline by id and has no
column that could write back to it.

---

## 7. Relationships

```
strategy 1 ──n strategy_instance 1 ──n strategy_signal
                        │
                        └──n trade_intent ──0..1── order   (downstream, by order_id)
                        │
                        └──n shadow_run ──1── run (baseline, read-only reference)

regime_observation   standalone; joined by (symbol, as_of) when investigating
```

No foreign key from `trade_intent` to `order` — the order may not exist (rejected
intent) and a hard FK would make rejection unrecordable. The join is by
`order_id`, nullable.

---

## 8. Migration policy for these tables

Follows [`../DATA_SCHEMA.md`](../DATA_SCHEMA.md) §5 without deviation:

1. One migration per version, numbered after the highest existing.
2. Runs in a transaction; failure rolls back.
3. `schema_version` updated in the same transaction.
4. Downgrade refused at startup.
5. The five tables are created together — a partial strategy schema is worse
   than none, because `trade_intent` without `strategy_instance` has no owner.

Backfill is not needed: these tables start empty, and no existing row gains a
strategy reference.

---

## 9. Retention

| Table | Default | Deleting supported? |
| --- | --- | --- |
| `strategy` | Forever | No (disable only) |
| `strategy_instance` | Forever | No (disable only) |
| `strategy_signal` | 7 days | **Yes** |
| `regime_observation` | 90 days | Yes |
| `trade_intent` | Forever | No — it is audit |
| `shadow_run` | Forever | No |

`trade_intent` is grouped with `audit_log`, not with the signal stream. The
distinction is intent: a signal is telemetry, an intent is a decision.

---

## 10. What this document does not do

* It does not create tables, write a migration or touch `DATA_SCHEMA.md`.
* It does not change the `order` or `fill` tables (C-4 stays open for them).
* It does not define the Risk Gateway's schema; the gateway owns its own.
* It does not define Parquet layout for strategy artifacts — shadow runs reuse
  `runs/<run_id>/` from `DATA_SCHEMA.md` §3.3 unchanged.
