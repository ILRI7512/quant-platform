# Execution Model Specification

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Applies to: phase 6 (execution and market simulation)

How an `OrderIntent` becomes (or fails to become) a `FillReport`. This is the
layer where the most money is lost in backtests, so each cost component is
specified separately and each is measurable in isolation.

---

## 1. Scope

Covers: order acceptance, simulated venue matching, spread, slippage,
commission, swap, margin and liquidation.

Does **not** cover: strategy logic, position sizing, data loading, or the
ambiguity policy (owned by `BAR_AMBIGUITY_SPEC.md`). When this document needs to
know what happened inside a bar, it asks that spec.

---

## 2. Pipeline

```
OrderIntent
   │
   ├─ 1. Pre-trade gate      risk limits, margin, duplicate id, market open
   │       └─ reject → BrokerOrder(state=REJECTED, reason=…)
   │
   ├─ 2. Venue accept        assign broker_order_id, state=ACCEPTED
   │       └─ reject → reason=LIQUIDITY | INVALID_PRICE
   │
   ├─ 3. Match               against next bar(s) until filled/expired/cancelled
   │       └─ FillReport(s), possible partials
   │
   └─ 4. Post-trade          commission, swap accrual, margin recheck
           └─ AccountState update (through the account model, never here)
```

Steps 1–3 are pure with respect to account state. Step 4 emits a fill; the
account model decides what it means for equity.

---

## 3. Order types and matching rules

Matching always looks at the **next** bar. An order created from bar `N` can
first fill in bar `N+1` — filling inside the bar that produced the signal is the
single most common look-ahead bug, and it is structurally prevented here.

### 3.1 Market

Fills at the open of the next bar, adjusted by slippage (§4). Cannot be rejected
for price. Always fills fully, unless `volume` constraints apply (§3.5).

### 3.2 Limit

| Condition (buy) | Outcome |
| --- | --- |
| `next.low < limit` | fill at `min(limit, next.open)` |
| `next.low == limit` | **ambiguous** — `limit_at_extreme` (§BAR spec 3.2) |
| `next.low > limit` | no fill yet; stays working |

Fill price at `min(limit, open)` handles the favourable gap: if the market opens
below the limit, the fill is at the open, which is *better* than the limit. Giving
the limit price there is a small, permanent, free gift to the strategy.

### 3.3 Stop

| Condition (buy) | Outcome |
| --- | --- |
| `next.high > stop` | fill at `max(stop, next.open)` |
| `next.high == stop` | fills at `stop` |
| `next.high < stop` | not triggered |

`max(stop, open)` handles the adverse gap: opening above the stop means the fill
is at the open, which is worse than the stop. This is the same rule as the gap
case in the ambiguity spec, and it must agree — a stop is a stop whether or not
there is a target sharing the bar.

### 3.4 Stop-limit

Two-stage, in order: the stop must trigger, then the limit must be reachable in
the same or a later bar. If the stop triggers and the limit is not reachable, the
order becomes a plain working limit. This is a documented sequence, and the
ambiguity spec treats it as such (§3.3 there).

### 3.5 Partial fills

Volume-limited: a fill cannot exceed `bar_volume * participation_rate`, default
`0.10`.

| Situation | Behaviour |
| --- | --- |
| `quantity <= cap` | single full fill |
| `quantity > cap` | fill `cap`, remainder works to next bar |
| `cap == 0` (zero-volume bar) | no fill; not a rejection |
| `time_in_force == IOC` | fill what is possible, cancel remainder |
| `time_in_force == FOK` | fill only if full quantity available, else cancel all |

`participation_rate` is a `RunSpec` field, because it materially changes results
and must be part of the reproducibility contract.

---

## 4. Cost model

Four components, each independently switchable so that a cost-sensitivity report
can attribute the drag to the right source. All default **on**; a run with costs
off is marked `admitted=False` (§8).

### 4.1 Spread

Applied as a half-spread against the trade direction, from the bar's `spread`
column if present, else a fixed per-symbol default.

```
buy:  price += spread / 2
sell: price -= spread / 2
```

Spread may be a fixed value or a function of volatility, but the function must be
declared in `RunSpec.execution` — an implicit volatility-scaled spread makes two
runs incomparable without anyone noticing.

### 4.2 Slippage

Three models, selected per run:

| Model | Formula | Use |
| --- | --- | --- |
| `fixed` | `± slip_ticks * tick_size` | baseline, easy to reason about |
| `proportional` | `± price * bps / 10000` | liquid instruments |
| `impact` | `± k * sqrt(quantity / adv) * price` | size-sensitive; needs `adv` column |

The `impact` model is the only one that makes a large order cost more than a small
one, and it requires an `adv` (average daily volume) column. If `adv` is missing
and `impact` is selected, the run fails at load — not silently falls back, because
a silent fallback produces believable numbers from a model that never ran.

Slippage is always **adverse**. Favourable slippage is not modelled; a fill better
than the bar allowed is a data problem.

### 4.3 Commission

| Scheme | Formula |
| --- | --- |
| `per_lot` | `lots * rate` |
| `per_notional` | `quantity * price * rate` |
| `tiered` | bracket lookup on monthly volume |
| `minimum` | `max(computed, min_charge)` |

Charged per fill, not per order. Three partial fills pay three times, which is
what a real venue does and what a per-order model quietly gets wrong.

### 4.4 Swap (overnight financing)

Applied at a declared rollover time (default 21:00 UTC) to positions held across
it. Long and short rates are separate `RunSpec` fields; triple-swap days
(typically Wednesday) are configurable.

Swap requires a position-aware pass. Applied at fill time it would be wrong,
since whether a position survives the rollover is unknown then.

---

## 5. Margin and liquidation

### 5.1 Margin

```
required = quantity * price * contract_size * margin_rate
```

Checked **before** acceptance (§2 step 1) and **again** after every fill (§2 step
4). The second check catches the case where a fill at an unexpected price pushes
the account over its limit.

If required margin exceeds available: reject with
`RejectReason.INSUFFICIENT_MARGIN`. The order does not partially fill.

### 5.2 Liquidation

Evaluated at each bar close and after each fill.

```
if equity < maintenance_margin:
    liquidate positions until equity >= maintenance_margin
```

Liquidation fills at the next bar's open with maximum adverse slippage. It is
deliberately the worst fill in the whole model, because a liquidation that fills
at a nice price is a backtest artefact that flatters every leveraged strategy.

**Liquidation cannot be disabled.** A `RunSpec` requesting it is rejected at load.
Removing liquidations from a leveraged backtest is how a strategy that blows up
in production shows a smooth equity curve.

---

## 6. Determinism requirements

| Requirement | Why |
| --- | --- |
| No wall clock anywhere in matching | otherwise two runs differ |
| All timestamps from bar data | |
| Order of same-timestamp events fixed: submit → cancel → fill → liquidate | otherwise ordering depends on dict iteration |
| No floating-point accumulation of money | `Decimal` for cash, not `float` |
| `random` seeded from `RunSpec.seed`, and only used where declared | |

The fourth is not pedantry: `0.1 + 0.2 != 0.3` in float, and a ten-year run has
millions of additions. Money is `Decimal`; prices are `Decimal`; ratios may be
float and are converted at the boundary.

---

## 7. Execution configuration

The `RunSpec.execution` block, in full:

```python
@dataclass(frozen=True, slots=True)
class ExecutionConfig:
    spread_model: Literal["fixed", "column", "volatility"]
    spread_value: Decimal
    slippage_model: Literal["none", "fixed", "proportional", "impact"]
    slippage_ticks: int
    slippage_bps: Decimal
    impact_coefficient: Decimal
    commission_scheme: Literal["per_lot", "per_notional", "tiered", "minimum"]
    commission_rate: Decimal
    commission_min: Decimal
    participation_rate: Decimal        # default 0.10
    margin_rate: Decimal
    maintenance_rate: Decimal
    swap_long: Decimal
    swap_short: Decimal
    rollover_hour_utc: int = 21
    triple_swap_weekday: int = 2       # Wednesday
```

Every field participates in `config_hash`. Changing `participation_rate` from
`0.10` to `0.11` produces a different hash, therefore a different run id,
therefore no confusion about which of two results is which.

---

## 8. Cost realism gate

A run with any cost component disabled (`slippage_model="none"`, zero commission,
zero spread) is valid for research but:

- `admitted` is `False` regardless of other gates;
- the report header states which components were off;
- the run may not be used as a walk-forward or shadow-validation input.

This is enforced in `VALIDATION_GATE_SPEC.md` §4 (gate G1), and restated here
because this is where the temptation lives: costs are the first thing turned off
when a strategy "almost works".

---

## 9. Testing requirements

| Test | Assertion |
| --- | --- |
| Next-bar fill | an order from bar `N` never fills in bar `N` |
| Limit favourable gap | buy limit at 100, bar opens at 98 → fill at 98 |
| Limit adverse | buy limit at 100, bar low 99 → no fill |
| Stop gap | buy stop at 100, bar opens at 102 → fill at 102 |
| Stop exact touch | bar high exactly 100 → fills at 100 |
| Partial chain | 100 units, cap 30 → fills 30/30/30/10 over four bars |
| IOC remainder | cancels what did not fill |
| FOK | no fill when insufficient, all-or-nothing |
| Commission per fill | three partials pay three commissions |
| Commission minimum | small fill pays the minimum, not the rate |
| Margin reject | insufficient margin rejects, does not partially fill |
| Liquidation worst price | liquidated at next open plus max adverse slippage |
| Liquidation mandatory | `RunSpec` requesting it off fails at load |
| Swap on rollover | position held across 21:00 UTC accrues; closed before does not |
| Determinism | same spec twice → identical fills |
| Decimal cash | no float accumulation over 100k fills |

The commissions-per-fill and margin-second-check tests are the ones that catch
bugs nobody notices until the numbers are wrong by a few percent, which is
exactly the range where a marginal strategy looks profitable.
