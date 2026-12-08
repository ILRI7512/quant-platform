# Strategy Composer — Specification

- Status: **design only. No composer exists in code.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md)

Given decision: the strategy combination is **Hybrid (Independent + Weighted +
Conditional)**. This document says precisely what each of the three does, in
what order, and what happens when they disagree with each other.

The hard part of composition is not choosing a formula. It is that three
composition modes, applied naively, produce a system where no one can say why
the position is 1.5 lots. So the specification fixes one order of evaluation,
one arbitration rule, and one trace that explains every intent.

---

## 1. The three modes and what each is for

| Mode | Question it answers | Applies when |
| --- | --- | --- |
| **Independent** | "How much does each strategy get to say?" | Always. It is the base layer |
| **Weighted** | "How do opinions combine into a number?" | Two or more strategies are enabled on the same symbol |
| **Conditional** | "Who is even allowed to speak right now?" | A regime, a session, or a drawdown condition is active |

They are not alternatives to be selected between. They run as a **pipeline**:

```
                 ┌──────────────────────────────────────┐
   signals ─────▶│ 1. Conditional gate                  │  who may contribute
                 │    (regime, session, state, limits)   │
                 └──────────────┬───────────────────────┘
                                │ gated signals + exclusion reasons
                 ┌──────────────▼───────────────────────┐
                 │ 2. Independent normalisation         │  each contribution,
                 │    (per-strategy cap, unit scaling)   │  bounded alone
                 └──────────────┬───────────────────────┘
                                │ per-strategy contributions
                 ┌──────────────▼───────────────────────┐
                 │ 3. Weighted aggregation              │  one signed number
                 │    (weights, conflict policy)         │
                 └──────────────┬───────────────────────┘
                                │ net conviction
                 ┌──────────────▼───────────────────────┐
                 │ 4. Sizing                            │  conviction → quantity
                 │    (conviction → target position)     │
                 └──────────────┬───────────────────────┘
                                │ TradeIntent
                 ┌──────────────▼───────────────────────┐
                 │ 5. Guard + trace                     │  caps, expiry,
                 │                                      │  composition trace
                 └──────────────────────────────────────┘
```

Steps 1–3 and 5 are pure functions. Step 4 is the only step that reads platform
state (equity, symbol specs), and it reads it through an injected view.

---

## 2. Step 1 — the conditional gate

### 2.1 Gate inputs

| Input | Source | Effect |
| --- | --- | --- |
| `RegimeState` | `REGIME_SPEC.md` §6 | Excludes strategies whose declared `regimes` do not include it |
| Session window | Config (`[composer.session]`) | Excludes everything outside trading hours |
| Drawdown state | Injected `DrawdownView` | Excludes new risk above a threshold |
| Instance state | Registry | `SUSPENDED`, `FAULTED`, `WARMING` never contribute |
| Warmup | Signal batch | Signals from an incomplete warmup are excluded, not dropped |
| Reconciliation state | `POSITION_SPEC.md` §4 | A symbol with an in-flight unresolved order is excluded |

### 2.2 Exclusion is recorded, not silent

```rust
pub enum ExclusionReason {
    RegimeMismatch { regime: RegimeKind },
    OutsideSession { window: String },
    DrawdownLimit { current: Decimal, limit: Decimal },
    InstanceNotActive { state: InstanceState },
    WarmupIncomplete { bars_seen: u32, bars_needed: u32 },
    UnresolvedIntent { intent_id: IntentId },
    StaleView { age_ms: u64 },
}
```

Every excluded signal produces one `(StrategyId, ExclusionReason)` entry. These
go into the `CompositionOutcome.excluded` vector, into the `StrategyEvent` stream,
and — at a lower level — are queryable. "Why did nothing trade at 03:14" is
answerable with a filter, not a log dig.

### 2.3 The drawdown gate

The one gate that can stop everything. When `DrawdownView.current >
drawdown_limit`, no new risk is created — not a reduced position, not a smaller
one. Existing positions are left alone (closing them is an operator action or an
execution-engine stop, not a composer decision).

This is a deliberate asymmetry: a composer that can also *liquidate* is a
composer that can lose money twice.

### 2.4 Session windows

```toml
[composer.session]
mode = "utc_windows"     # or "always"
windows = [["07:00", "16:00"], ["17:00", "20:00"]]
weekdays = [1, 2, 3, 4, 5]
```

Sessions are evaluated against the injected clock, not the host clock. A local
deployment in a different timezone must produce the same exclusion decisions as
the backtest that validated the strategy — otherwise the shadow run is measuring
a different system.

---

## 3. Step 2 — independent normalisation

Each surviving signal becomes a **signed contribution in `[-1, 1]`**, on its own,
before any other strategy is considered.

```
contribution(s) = direction_sign(d) × strength(s)
    where direction_sign: LONG → +1, SHORT → −1, FLAT → 0
```

Then bounded by the instance's own cap:

```
capped(s) = clamp(contribution(s), −instance_cap, +instance_cap)
```

| Property | Value | Why |
| --- | --- | --- |
| Range | `[-1, 1]` per strategy | A single strategy cannot dominate by emitting `strength = 1.0` if the composer normalises |
| `instance_cap` | Default `1.0`, configurable per instance | A new or suspect strategy can be capped at `0.3` without touching others |
| Independence | No strategy's contribution depends on another's | This is what "Independent" means; it is also what makes each contribution auditable in isolation |
| One signal per strategy | If an instance emits several in a bar, only the highest-`strength` is used | Two signals from one strategy are a strategy bug; the platform takes the strongest and logs the rest as superseded |

The last row is a judgement call: silently summing a strategy's own signals
would let it multiply its weight by emitting more of them, which is a weight
escalation the operator never approved.

---

## 4. Step 3 — weighted aggregation

### 4.1 The formulas

```
raw      = Σ_i  w_i × capped_i
total_w  = Σ_i  w_i                        (over contributors only)
net      = raw                              if total_w == 0
         = raw / total_w                     otherwise
```

| Variant | Formula | When configured |
| --- | --- | --- |
| Absolute weights | `net = Σ wᵢ·cᵢ` | Weights are "lots equivalent" and the operator owns gross exposure |
| Normalised weights | `net = Σ wᵢ·cᵢ / Σ wᵢ` | Weights are "share of voice"; gross is capped separately |

Default is **normalised**, because absolute weights make adding a strategy
silently increase total risk — an operator adding a fourth strategy to diversify
would discover they had levered up instead.

Both variants are supported and the choice is hashed into `policy_hash`, so a
stored intent records which was in force.

### 4.2 Regime scaling

After aggregation, before sizing:

```
net_scaled = net × regime_factor
    Trending/Ranging → 1.0
    Volatile         → 0.5   (configurable)
    Quiet            → 1.0
    Unknown          → composition already excluded everything
```

Scaling the *net*, not each contribution, because scaling each contribution and
then normalising cancels the scaling exactly — a subtle bug that a mean of
weights hides.

### 4.3 Conflict policy

What `net ≈ 0` means when two strategies disagree with equal conviction. Three
options, one default:

| Policy | Behaviour | Default |
| --- | --- | --- |
| `net_out` | Take the arithmetic net; near-zero nets to no intent | **Yes** |
| `dominant` | Take the larger absolute contribution, ignore the rest | No |
| `veto` | Any `FLAT` from an enabled strategy blocks the symbol | No |

`net_out` is default because it is the only policy that is continuous: a small
change in one strategy's strength produces a small change in the target, and
that is what makes the system's behaviour explainable by its inputs. `dominant`
is available for operators who deliberately want a "highest conviction wins"
system. `veto` is available but discouraged; it makes a single strategy into a
silent risk officer.

### 4.4 The dead band

```
if |net| < dead_band (default 0.05):  direction = FLAT
```

Without a dead band, `net` oscillates around zero every bar and the platform
sends a stream of tiny position changes — costs with no information. The dead
band is on the *net conviction*, not on the resulting quantity, so it is
independent of account size.

Hysteresis applies (same pattern as `REGIME_SPEC.md` §3.3): leaving FLAT
requires `exit_band` (default `0.10`, i.e. 2 × dead band), so entering and
exiting are asymmetric.

---

## 5. Step 4 — sizing

Conviction becomes a quantity. This is the only step that reads account state.

### 5.1 The formula

```
risk_fraction  = base_risk × |net_scaled|
risk_amount    = equity × risk_fraction
stop_distance  = |entry − stop|            (in price units)
raw_quantity   = risk_amount / (stop_distance × contract_size)
quantity       = round_to_lot_size(raw_quantity, symbol)
```

Then capped:

```
quantity = clamp(quantity,
                 −max_symbol_exposure,
                 +max_symbol_exposure)
quantity = clamp(quantity,
                 −max_gross_exposure_remaining,
                 +max_gross_exposure_remaining)
```

`base_risk` default `0.005` (0.5% of equity at full conviction). Every input is
decimal; `round_to_lot_size` uses the symbol's `lot_step` and *rounds toward
zero* (never up), so a rounding error can only make the position smaller.

### 5.2 Inputs and their sources

| Input | From | Note |
| --- | --- | --- |
| `equity` | Injected `AccountView` | Read-only projection; `stale` ⇒ no intent |
| `contract_size`, `lot_step`, `digits` | `instrument` table (`DATA_SCHEMA.md` §2.2) | Already exists |
| `stop_distance` | The strategy's `stop_price` hint, or `atr_multiple × ATR` | Absent both ⇒ **no intent** (`ComposeError::InvalidInput`) |
| `max_symbol_exposure` | Config per symbol | Decimal |
| `max_gross_exposure_remaining` | Config minus current gross from `PositionView` | Decimal |

The third row is where a "helpful" default would be dangerous: a position with
no stop has unbounded loss, so sizing it by risk-fraction is meaningless. The
composer refuses rather than inventing a stop.

### 5.3 What sizing does not do

| Not done | Why |
| --- | --- |
| Kelly or mean-variance across symbols | Needs a covariance estimate the platform does not have |
| Pyramiding (adding to a winner) | It is a strategy decision expressed as a target, not a composer decision |
| Rebalancing on schedule | Targets update when signals update; a timer is a strategy |
| Cross-symbol netting (e.g. EURUSD vs EURGBP correlation) | Correlation is measured, not assumed; V1 has no correlation model |

---

## 6. Step 5 — guards and trace

### 6.1 Final guards, in order

| # | Guard | On failure |
| --- | --- | --- |
| 1 | `|net_scaled| ≥ dead_band` | No intent (`FLAT`) |
| 2 | `quantity != 0` after rounding | No intent |
| 3 | `|quantity − observed| ≥ min_rebalance` | No intent (avoids churn) |
| 4 | Symbol not blocked (`POSITION_SPEC.md` §4) | No intent, recorded |
| 5 | `expires_at > now` | No intent |
| 6 | Sink present | `ComposeError::NoSink` (fail closed) |

Guard 3 is the anti-churn rule: a delta smaller than `min_rebalance` (default
`0.1 × lot_step`) is not worth the spread. Without it, a slowly drifting net
conviction produces a continuous stream of tiny orders.

### 6.2 The trace

Every intent carries a `CompositionTrace` (`DATA_CONTRACTS.md` §3.2):

```
contributions:    [(strategy_a, +0.62), (strategy_b, −0.20)]
applied_weights:  [(strategy_a, 1.0),  (strategy_b, 0.5)]
regime:           TRENDING
mode:             Conditional
```

Plus the excluded list, which lives on the outcome rather than the intent
because an intent that was never created has nowhere to carry it.

The trace is the answer to "why 1.5 lots": `net = (1.0×0.62 + 0.5×(−0.20)) / 1.5
= 0.35`, scaled by regime `1.0`, times `0.005` equity, divided by stop distance,
rounded to lots. Every number in that sentence is in the trace or derivable from
it in one step.

### 6.3 Determinism

`compose` is a pure function of `(inputs, regime, positions, policy, now)`. Two
calls with equal inputs produce byte-identical intents, including `intent_id`.
This is asserted by a property test (`ACCEPTANCE.md` §4.2) rather than trusted.

---

## 7. Worked example

Three strategies on `EURUSD`, one bar.

**Inputs**

| Strategy | Direction | Strength | Weight | Cap | Declared regimes |
| --- | --- | --- | --- | --- | --- |
| `io.example.ema-cross` | LONG | 0.80 | 1.0 | 1.0 | TRENDING, RANGING |
| `io.example.breakout` | LONG | 0.50 | 0.5 | 1.0 | TRENDING |
| `io.example.mean-revert` | SHORT | 0.60 | 1.0 | 1.0 | RANGING |

**Regime**: `TRENDING`, `confidence = 0.72`

**Step 1 — gate.** `mean-revert` declares only `RANGING`; excluded with
`RegimeMismatch { RANGING }`. Two contributors remain.

**Step 2 — normalise.**

```
ema-cross  → +0.80
breakout   → +0.50
```

**Step 3 — aggregate (normalised weights).**

```
raw     = 1.0×0.80 + 0.5×0.50 = 1.05
total_w = 1.0 + 0.5           = 1.50
net     = 1.05 / 1.50         = 0.70
regime  = 0.70 × 1.0          = 0.70
```

**Step 4 — size.** Equity `10 000`, `base_risk = 0.005`, ATR-derived stop
distance `0.0020`, contract size `100 000`:

```
risk_amount = 10 000 × 0.005 × 0.70 = 35.00
raw_qty     = 35.00 / (0.0020 × 100 000) = 0.175 lots
rounded     = 0.17 lots  (lot_step 0.01, toward zero)
```

**Step 5 — guards.** `0.70 ≥ 0.05` ✓; `0.17 ≠ 0` ✓; delta `0.17` vs observed
`0.00` ≥ `min_rebalance` ✓; sink present ✓.

**Output**

```
TradeIntent {
  target_quantity:   0.17
  observed_quantity: 0.00
  delta_quantity:    0.17
  confidence:        0.70
  composition: { contributions: [(ema-cross,+0.80),(breakout,+0.50)],
                 applied_weights: [(ema-cross,1.0),(breakout,0.5)],
                 regime: TRENDING, mode: Conditional }
}
```

Excluded: `(mean-revert, RegimeMismatch { RANGING })`.

Every number above is reproducible from the inputs and the policy hash. That is
the acceptance bar this example is written to.

---

## 8. Configuration

```toml
[composer]
mode = "hybrid"                   # "independent" | "weighted" | "hybrid"
aggregation = "normalised"        # "normalised" | "absolute"
conflict = "net_out"              # "net_out" | "dominant" | "veto"
dead_band = "0.05"
exit_band = "0.10"
base_risk = "0.005"
min_rebalance = "0.001"
intent_ttl_ms = 2000

[composer.session]
mode = "utc_windows"
windows = [["07:00", "16:00"]]
weekdays = [1, 2, 3, 4, 5]

[composer.limits]
drawdown_limit = "0.10"           # 10% from peak
max_symbol_exposure = { EURUSD = "2.0", GBPUSD = "1.0" }
max_gross_exposure = "4.0"
volatile_weight_factor = "0.5"

[[composer.instances]]
id = "io.example.ema-cross@EURUSD"
weight = "1.0"
cap = "1.0"

[[composer.instances]]
id = "io.example.breakout@EURUSD"
weight = "0.5"
cap = "1.0"
```

`mode = "independent"` means no aggregation (each strategy would need its own
symbol), and exists so the platform can be run with a single strategy without
pretending the weighted path is exercised.

---

## 9. Failure modes

| Failure | Behaviour | Recovery |
| --- | --- | --- |
| No sink | `ComposeError::NoSink`, no intent | Config fix; fail closed |
| Stale `PositionView` | Symbols with stale views excluded | Automatic when projection refreshes |
| Missing stop distance | `InvalidInput`, no intent for that symbol | Strategy must supply a stop or an ATR config |
| Equity unavailable | All sizing excluded | Automatic when `AccountView` returns |
| All strategies excluded | No intent, empty outcome, recorded | Normal operation |
| Arithmetic overflow | `ComposeError::Precision` | Config error; logged with field |
| Two signals from one instance | Strongest used, others logged superseded | Strategy bug to fix |

---

## 10. What this document does not do

| Not done | Why |
| --- | --- |
| Specify the Risk Gateway | `STRATEGY_ARCHITECTURE.md` C-2; the composer stops at the sink |
| Specify position reconciliation | `POSITION_SPEC.md` |
| Specify shadow evaluation | `SHADOW_SPEC.md` |
| Optimise weights | Weights are operator configuration, hashed and audited |
| Support short-term intra-bar composition | V1 composes on bar close; intra-bar is a later spec with its own latency budget |
| Handle multiple accounts | Not supported (given decision: single MT5 account) |
