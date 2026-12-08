# Backtest Domain Model

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Depends on: ADR-0009, ADR-0010, ADR-0011, and ADR-0012 (planned)

Definitions of the small set of types every other backtest module speaks. The
rule that shapes all of them: **these are plain data, not engine objects.** If a
type here gains a method that only one engine could implement, the abstraction
has failed.

---

## 1. Why this document exists at all

`proto/quant/v1/events.proto` already defines `OrderStatus`, and
`docs/DATA_SCHEMA.md` already defines `order` and `fill` tables. Neither is
sufficient for backtesting, and the gap is worth stating precisely because it is
the most likely source of duplicate definitions.

**`OrderStatus` conflates three different things** (`events.proto:97-106`): the
order the strategy wanted (`order_id`, `symbol`), the lifecycle state the venue
assigned (`state`), and the fill aggregate (`filled_quantity`, `average_price`).
That is correct for a UI panel and wrong for a backtest, where the three have
different owners, different lifetimes and different failure modes.

The decision, therefore:

| Concept | Where it lives | Rationale |
| --- | --- | --- |
| `OrderIntent` / `BrokerOrder` / `FillReport` | new `quant.v1.backtest` package | backtest needs them separated |
| `OrderStatus` | unchanged in `quant.v1.events` | accepted asset; stays the UI aggregate view |

`events.proto` is **not modified**. Duplicating a message is the lesser evil
compared to re-opening an accepted contract, and the two are reconciled by
conversion at the adapter edge.

---

## 2. The five-layer model

The layering is not decoration — it exists to enforce one rule:

> **A fill model may not write to an account balance.** It produces a
> `FillReport`; the account consumes that report and applies it. Money moves
> only as the result of an event.

```
Order Model        what the strategy wants
      │
      ▼
Execution Model    whether and when it is accepted
      │
      ▼
Fill Model         at what price, in what quantity  (pure, stateless)
      │
      ▼
Account Model      cash, margin, equity            (event-driven only)
      │
      ▼
Position Model     net exposure per instrument
```

An architecture test asserts `execution.py` does not import `account.py`. The
cycle this prevents is the one where a fill model "helpfully" adjusts equity and
the account model then reconciles against a number it never saw change.

---

## 3. Types

All are `@dataclass(frozen=True)` with `slots=True`. Immutability is load-bearing:
a Fill Report that can be mutated after the fact makes the audit trail a
fiction.

### 3.1 `OrderIntent` — what the strategy asked for

| Field | Type | Notes |
| --- | --- | --- |
| `client_order_id` | `str` | strategy-assigned; the idempotency key |
| `run_id` | `str` | scopes uniqueness |
| `symbol` | `str` | |
| `side` | `Side` | `BUY` / `SELL` |
| `order_type` | `OrderType` | `MARKET`, `LIMIT`, `STOP`, `STOP_LIMIT` |
| `quantity` | `Decimal` | never `float`; contract sizes are exact |
| `limit_price` | `Decimal \| None` | required for `LIMIT` / `STOP_LIMIT` |
| `stop_price` | `Decimal \| None` | required for `STOP` / `STOP_LIMIT` |
| `time_in_force` | `TimeInForce` | `DAY`, `GTC`, `IOC`, `FOK` |
| `reduce_only` | `bool` | |
| `created_at` | `int` | bar timestamp the decision was taken at, ns since epoch |
| `tag` | `str` | free-form, for grouping in reports |

`Decimal`, not `float`, because a quantity of `0.1` lots that becomes
`0.10000000001` after arithmetic fails a position reconciliation for a reason
nobody will enjoy debugging.

### 3.2 `BrokerOrder` — what the venue acknowledged

| Field | Type | Notes |
| --- | --- | --- |
| `broker_order_id` | `str` | assigned by the simulated venue |
| `client_order_id` | `str` | links back to the intent |
| `state` | `OrderState` | `SUBMITTED` … `FILLED` / `REJECTED` / `CANCELLED` |
| `accepted_at` / `updated_at` | `int` | |
| `reject_reason` | `RejectReason \| None` | |
| `leaves_quantity` | `Decimal` | what is still working |

`reject_reason` is an enum, not a free string: the whole point of modelling
rejects is to count them by cause later.

### 3.3 `FillReport` — what actually happened

| Field | Type | Notes |
| --- | --- | --- |
| `fill_id` | `str` | |
| `order_id` | `str` | broker order id |
| `quantity` | `Decimal` | this fill only |
| `price` | `Decimal` | |
| `commission` | `Decimal` | |
| `swap` | `Decimal` | overnight financing, `0` for intraday |
| `filled_at` | `int` | |
| `liquidity` | `Liquidity` | `MAKER` / `TAKER` — affects cost model |

One partial fill is one row. Average price is **derived**, never stored as a
fact. This matches `docs/DATA_SCHEMA.md:134-135` ("a partial fill is a second
row, not an update … this is what makes average price and commission
reconstructible rather than asserted").

### 3.4 `AccountState` — snapshot, not accumulator

| Field | Type | Notes |
| --- | --- | --- |
| `balance` | `Decimal` | realised cash |
| `equity` | `Decimal` | balance + unrealised |
| `margin_used` | `Decimal` | |
| `margin_available` | `Decimal` | |
| `at` | `int` | |

Snapshots are taken at bar close and on every fill. They are stored, not
recomputed on read, because recomputation would make a historical report depend
on the current code.

### 3.5 `Position` — derived, not authoritative

| Field | Type | Notes |
| --- | --- | --- |
| `symbol` | `str` | |
| `quantity` | `Decimal` | signed |
| `average_price` | `Decimal` | |
| `unrealised` | `Decimal` | marked at the last bar close |
| `realised` | `Decimal` | cumulative |

`Position` is a **derived view** of the fill stream. If it ever disagrees with a
replay of the fills, the replay wins and the position is a bug.

### 3.6 `RunSpec` — the complete, reproducible description of a run

```python
@dataclass(frozen=True, slots=True)
class RunSpec:
    schema_version: int
    run_id: str
    kind: Literal["vectorized", "event", "stress", "tailrisk"]
    symbols: tuple[str, ...]
    bar_spec: str                  # e.g. "1-MINUTE-LAST-EXTERNAL"
    start: int                     # ns since epoch
    end: int
    ambiguity_mode: AmbiguityMode
    execution: ExecutionConfig
    strategy: StrategyRef
    seed: int
    limits: ResourceLimits
    parent_run_id: str | None      # stress/validation runs point at their base
```

**`RunSpec` is the reproducibility contract.** `config_hash` is the SHA-256 of
its canonical JSON serialisation (sorted keys, fixed float formatting). Two runs
with the same hash and the same data hash must produce byte-identical artefacts;
that is an acceptance test, not an aspiration.

Things deliberately **absent** from `RunSpec`: absolute paths, host name, wall
clock, environment variables. Anything that would make two machines disagree
belongs in the manifest, not in the spec.

### 3.7 `RunResult` — what the caller gets back

```python
@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    state: Literal["succeeded", "failed", "cancelled", "timeout"]
    artifacts: tuple[ArtifactRef, ...]
    summary: SummaryStats          # scalars only, safe for protobuf
    unresolved_ambiguity: int
    admitted: bool
    failure: str | None
```

`summary` holds only scalars (return, drawdown, Sharpe, trade count, …). Anything
tabular is an `ArtifactRef` — a URI plus a SHA-256 plus row and byte counts. The
protobuf message that carries this is a few hundred bytes regardless of run size.

---

## 4. Enumerations

Kept small and closed. Each addition is a schema change.

```python
class Side(Enum):          BUY, SELL
class OrderType(Enum):     MARKET, LIMIT, STOP, STOP_LIMIT
class TimeInForce(Enum):   DAY, GTC, IOC, FOK
class OrderState(Enum):    SUBMITTED, ACCEPTED, PARTIALLY_FILLED,
                           FILLED, CANCELLED, REJECTED, EXPIRED
class Liquidity(Enum):     MAKER, TAKER
class AmbiguityMode(Enum): CONSERVATIVE, OPTIMISTIC, AMBIGUOUS
class RejectReason(Enum):  INSUFFICIENT_MARGIN, INVALID_PRICE, INVALID_QUANTITY,
                           MARKET_CLOSED, RISK_LIMIT, LIQUIDITY, UNKNOWN
```

`OrderState` is a superset of `events.proto`'s `OrderState` (which has no
`EXPIRED`). The conversion drops `EXPIRED` to `CANCELLED` on the wire rather than
modifying the accepted enum — losing the distinction in the UI aggregate is
acceptable, losing it in the stored record is not.

---

## 5. Invariants (asserted in tests, not merely documented)

1. `sum(fill.quantity for fill in fills_of(order)) <= intent.quantity`.
2. `order.state == FILLED` implies `leaves_quantity == 0`.
3. A `REJECTED` order has no fills.
4. `account.balance` after replaying N fills equals `account.balance` after
   processing the same N fills one at a time. (Batch and incremental paths agree.)
5. `position.quantity` equals the signed sum of all fills for that symbol.
6. Every `fill_id` appears at most once across a run.
7. `run.config_hash` is a pure function of `RunSpec` content.
8. No fill exists with a timestamp before `spec.start` or after `spec.end`.
9. An `AMBIGUOUS`-mode run emits no fill for an order whose outcome was recorded
   as unresolved.
10. `run.admitted == True` implies `unresolved_ambiguity == 0`,
    `state == "succeeded"`, and `ambiguity_mode == CONSERVATIVE`.

Invariant 10 is the one that ties this document to `VALIDATION_GATE_SPEC.md`.
Weakening it there would make every admitted result unfalsifiable.
