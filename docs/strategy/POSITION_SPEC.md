# Position Manager — Specification

- Status: **design only. No position manager exists in code.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md)

The position manager answers one question: **what does the platform believe it
holds, and how does it find out it is wrong?**

Every other component in the strategy layer assumes the answer is correct. The
composer computes `delta = target − observed`; if `observed` is wrong, the delta
is wrong, and a wrong delta is a wrong order. So this document is less about
positions than about **doubt**: where it comes from, how it is represented, and
what the platform does while holding it.

---

## 1. What the position manager is not

| Not | Because |
| --- | --- |
| The source of truth | The broker is. The manager is a projection, always |
| An order router | It emits nothing; it reports state and blocks symbols |
| A P&L engine | P&L comes from fills; the manager tracks quantity and price |
| A risk limit enforcer | The Risk Gateway is; the manager supplies its inputs |
| A reconciler of history | It reconciles *current* state; history is the fill ledger |

The first row is the whole design. A position manager that is treated as
authoritative will eventually report a position the broker does not have, and
the platform will trade against it. Everything below exists to make that failure
loud and early rather than silent and compounding.

---

## 2. The projection

### 2.1 `PositionView`

```rust
pub struct PositionView {
    pub symbol: String,
    pub quantity: Decimal,        // signed; + long, − short
    pub average_price: Decimal,
    pub realised_pnl: Decimal,
    pub as_of: Timestamp,         // when this value was last confirmed
    pub source: ViewSource,       // Broker | Ledger | Reconciled
    pub stale: bool,
}

pub enum ViewSource {
    Broker,       // last value came from a broker query
    Ledger,       // derived from our own fills since last broker query
    Reconciled,   // broker and ledger agreed at `as_of`
}
```

| Field | Rule |
| --- | --- |
| `quantity` | Decimal, signed. Never `f64` — `DATA_CONTRACTS.md` §2 |
| `average_price` | Weighted average of the open quantity; undefined when `quantity == 0`, represented as `None` not `0` |
| `as_of` | The **oldest** input's timestamp, not the newest. A view is only as fresh as its stalest component |
| `stale` | Computed, not stored by callers: `as_of < now − max_view_age` |

The `as_of` rule is the one that gets violated in practice. A view built from a
broker snapshot at 10:00:00 and a fill at 10:00:05 is fresh to 10:00:05 if you
take the maximum, and wrong by five seconds. Taking the minimum makes the view
conservatively old, which is the direction that suppresses trading rather than
inventing it.

### 2.2 `Ledger` vs `Broker`

Two independent truths are maintained:

| Truth | Built from | Latency | Trust |
| --- | --- | --- | --- |
| Ledger | Our own `Fill` records, in order | Immediate | Assumes our fills are complete |
| Broker | A `position` query to MT5 | Seconds | Assumes the query succeeded |

They disagree when: a fill was missed, a fill was double-counted, the broker
rejected an order we believed filled, or a manual trade happened outside the
platform. All four are real; none is hypothetical.

### 2.3 The reconciliation cycle

```
every reconcile_interval_secs (default 5):
    broker = broker_adapter.query_positions()      // may fail or time out
    if broker unavailable:
        mark all views stale; do not reconcile
        return
    for each symbol:
        if ledger.qty != broker.qty:
            emit PositionDrift { symbol, ledger, broker, delta }
            resolve per §3
        else:
            view = Reconciled { qty, as_of: min(ledger.as_of, broker.as_of) }
```

Reconciliation is **periodic and cheap** for the common case (agreement), and
**rare and expensive** for the disagreement case. It is not a per-tick operation:
a per-tick broker query would put the broker's latency in the strategy's hot
path.

---

## 3. Drift

### 3.1 Classification

```rust
pub enum Drift {
    LedgerBehind { missing: Decimal },   // broker has more than we think
    LedgerAhead { excess: Decimal },     // we think we have more than broker
    Partial { ledger: Decimal, broker: Decimal },
    SignFlip { ledger: Decimal, broker: Decimal },
}
```

| Class | Typical cause | Severity |
| --- | --- | --- |
| `LedgerBehind` | A missed fill notification | High — we may send a duplicate order |
| `LedgerAhead` | We recorded a fill the broker rejected | High — phantom exposure |
| `Partial` | Partial fill recorded as full, or vice versa | Medium |
| `SignFlip` | A stop-out or margin call we did not see | **Critical** — our direction is wrong |

`SignFlip` is critical because every downstream calculation (delta, risk, margin)
uses the sign. A sign flip that goes unreconciled means the platform hedges when
it means to close, doubling exposure instead of removing it.

### 3.2 Resolution policy

| Policy | Behaviour | Default |
| --- | --- | --- |
| `broker_wins` | Adopt broker quantity; log the delta; never adjust retroactively | **Yes** |
| `ledger_wins` | Keep our value; flag for investigation | No |
| `halt_symbol` | Block the symbol until an operator resolves | No |

`broker_wins` is default because the broker is the counterparty: an order sent
to the broker is judged by the broker's book, not ours. Adopting our own number
when they disagree means sending orders that assume an exposure we do not have.

Adoption is not silent. It writes:

| Record | Content |
| --- | --- |
| `PositionDrift` event | Both quantities, class, `request_id` |
| Audit row | Operator-visible, permanent |
| `position_reconciliation` row | The resolution, with the pre- and post-values |

### 3.3 The blocking rule

While a symbol's drift is unresolved (between detection and adoption, normally
one cycle), the symbol is **excluded from composition**:

```
ExclusionReason::UnresolvedIntent { intent_id }
```

The composer already refuses to produce a delta against a stale view
(`COMPOSER_SPEC.md` §2.1); this extends the rule to a *known-wrong* view, which
is a stronger condition than a merely stale one.

### 3.4 What resolution does not do

| Not done | Why |
| --- | --- |
| Retroactively correct past intents | They were decisions made under the information available |
| Adjust realised P&L by the delta | Realised P&L comes from fills; a discrepancy is a finding, not a correction |
| Close the position to "resync" | Closing is a trading decision; the platform blocks instead |
| Hide the drift from the operator | It is the single most important operational signal |

The third row is the one that needs stating: "just flatten it and start over" is
tempting and is a real trading action taken for a bookkeeping reason. It is
forbidden. An operator may choose to flatten, as a deliberate audited action.

---

## 4. Symbols in flight

A symbol can have at most one unresolved intent at a time.

```
IDLE ── intent submitted ──▶ IN_FLIGHT ── verdict ──▶ IDLE
                                  │
                                  └── verdict timeout ──▶ UNRESOLVED ──▶ reconcile
```

| State | Composition effect |
| --- | --- |
| `IDLE` | Normal |
| `IN_FLIGHT` | Symbol excluded (`UnresolvedIntent`) |
| `UNRESOLVED` | Symbol excluded until reconciliation completes |

`IN_FLIGHT` excludes the symbol because a second intent computed against the
same `observed_quantity` would double the intended position. This is the
single-flight rule, and it is the reason an intent carries `observed_quantity`
explicitly: the second intent would compute the same delta as the first.

The timeout for `IN_FLIGHT → UNRESOLVED` is `intent_ack_timeout_ms` (default
5000). After that, reconciliation determines the truth; the intent is not
retried blindly, because it may have been accepted and simply not acknowledged.

---

## 5. What the position manager supplies

| Consumer | What it reads | Guarantee |
| --- | --- | --- |
| Composer | `PositionView.quantity` per symbol, `stale` | Never reads a `stale = true` view for sizing |
| Risk Gateway | Gross exposure, per-symbol exposure | Computed from views, with `as_of` |
| UI | All views, drift history | Read-only projection |
| Audit | Drift events, adoption rows | Append-only |

The composer's guarantee is enforced by type, not convention: `compose` takes
`&dyn PositionView` and returns `ComposeError::StaleView` rather than sizing
against stale data.

---

## 6. Storage

Per `DATA_CONTRACTS.md` §6.3, positions are **not** stored as a mutable row.
They are:

| Table | Content |
| --- | --- |
| `fill` | The immutable ledger (exists, `DATA_SCHEMA.md` §2.5) |
| `position_reconciliation` | Each reconciliation outcome: `symbol, at, ledger_qty, broker_qty, drift_class, resolved_qty, request_id` |

The current position is a **query**, not a row:

```sql
SELECT symbol,
       SUM(signed_quantity) AS quantity,
       MAX(filled_at)       AS as_of
FROM fill
WHERE run_id IS NULL       -- live fills only
GROUP BY symbol;
```

Storing a mutable `position` table would create a second truth that can drift
from the fill ledger. The query is cheap enough (fills are indexed by symbol) and
cannot disagree with itself.

---

## 7. Failure modes

| Failure | Behaviour | Recovery |
| --- | --- | --- |
| Broker query fails | All views stale, symbol excluded | Automatic next cycle |
| Broker query times out | Same | Same |
| Ledger missing a fill | `LedgerBehind`, adopt broker, audit | Fill replay from broker history |
| Ledger has a phantom fill | `LedgerAhead`, adopt broker, audit | Investigate the fill source |
| Sign flip detected | **Halt all composition**, page operator | Manual resolution required |
| Reconciliation loop error | Views stale, composition off | Logged with `request_id` |
| Clock skew between ledger and broker | `as_of` conservative (min) | Injected clock; skew is a bug |

Sign flip halting **all** composition (not just the symbol) is deliberate: a
sign flip indicates the platform's view of the account is wrong in a way that
may affect other symbols too, and continuing to trade on a view known to be
wrong is what §1 exists to prevent.

---

## 8. Configuration

```toml
[position]
reconcile_interval_secs = 5
max_view_age_secs = 10
intent_ack_timeout_ms = 5000
drift_policy = "broker_wins"        # "broker_wins" | "ledger_wins" | "halt_symbol"
halt_on_sign_flip = true
```

`max_view_age_secs` must be greater than `reconcile_interval_secs`, otherwise
every view is stale between cycles and nothing ever trades. The validation
refuses to start otherwise.

---

## 9. What this document does not do

| Not done | Why |
| --- | --- |
| Support multiple accounts | Single MT5 account (given decision) |
| Support netting vs hedging account modes | MT5 hedging mode is the target; netting is a broker setting this layer does not model |
| Model margin or free margin | Risk Gateway's job; this supplies positions, not capacity |
| Handle corporate actions / contract rollover | Futures-specific; out of V1 (FX focus) |
| Provide historical position snapshots | The fill ledger is the history |
| Reconcile order state (not just positions) | `order` table + execution engine; this layer reconciles quantity |
