# Shadow Adaptation — Specification

- Status: **design only. No shadow path exists in code.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md)

Given decision: strategy adaptation runs in **Shadow Mode**. This document
specifies what shadow mode computes, what it is forbidden to touch, and how a
candidate ever becomes real.

The difficulty is not running a second copy. It is that "shadow mode" is often
implemented as "run a second copy and compare numbers", which produces a
comparison nobody can act on: the two paths differ in ways that are not
attributable to the thing being tested. This specification fixes the
attribution problem first.

---

## 1. The invariant

> **A shadow candidate may read anything the baseline reads. It may write
> nothing the baseline writes.**

This is not a guideline. It is enforced by three mechanisms, and an
implementation that satisfies only one of them is non-conforming:

| Mechanism | Enforces |
| --- | --- |
| Type separation (`SHADOW_SPEC.md` §3.1) | The wiring cannot express a shadow write |
| Separate sink (`SHADOW_SPEC.md` §3.2) | The shadow's output has no route to execution |
| Runtime assertion (`SHADOW_SPEC.md` §7) | A mis-wire is caught in CI, not in production |

The reason for three and not one: a type system is bypassed by a new constructor,
a separate sink is bypassed by an injected one, and an assertion is bypassed by
being deleted. Together they make the mistake require deliberate effort rather
than an oversight.

---

## 2. What a candidate is

A candidate is a **complete strategy configuration**, not a parameter tweak.

```rust
pub struct ShadowCandidate {
    pub candidate_id: CandidateId,
    pub strategy_id: StrategyId,
    pub strategy_version: String,
    pub base_instance_id: InstanceId,
    pub params: ParamSet,          // validated against params_schema
    pub weights: WeightSet,        // composer weights for this candidate
    pub caps: CapSet,
    pub created_at: u64,
    pub created_by: OperatorId,
    pub reason: String,            // free text, required
}
```

| Field | Why it is here |
| --- | --- |
| `strategy_version` | A candidate is always pinned; "latest" is not reproducible |
| `base_instance_id` | The candidate is defined by *contrast* with a specific baseline instance |
| `params` | Validated against the manifest's schema at creation, not at first bar |
| `weights`/`caps` | Composition is part of the hypothesis; testing logic with baseline weights tests half an idea |
| `created_by` + `reason` | A shadow run with no stated hypothesis produces a metric with no question |

### 2.1 The hypothesis is required

An empty `reason` is a validation error (`ShadowError::MissingHypothesis`). The
reason is not documentation — it is the thing `ACCEPTANCE.md` §5.2 checks the
result against. "Run it and see" cannot be evaluated; "regime filter reduces
drawdown in ranging markets" can be, and can also be **wrong**, which is the
point.

### 2.2 What a candidate may not change

| Not changeable | Why |
| --- | --- |
| The symbol set | Comparison is per `(symbol, as_of)`; a different symbol set cannot be compared |
| The bar spec | Same reason, one level down |
| The data window | The candidate and baseline must see identical bars |
| The account view | Both see the real account, read-only |
| The risk gateway | The shadow never reaches it (§3.2) |
| The execution engine | Same |

If a hypothesis requires re-testing on a different window, that is a **separate
shadow run** with its own `candidate_id`, not a modification of a live one.

---

## 3. Architecture

### 3.1 The type boundary

```rust
/// What the baseline is permitted to see. Read-only by construction.
pub trait BaselineView {
    fn regime(&self, symbol: &str) -> Option<RegimeState>;
    fn position(&self, symbol: &str) -> Option<PositionView>;
    fn clock(&self) -> Timestamp;
}

/// The sink a live strategy uses. Reaches the trade-intent chain.
pub trait LiveSink {
    fn submit(&self, intent: TradeIntent) -> Result<IntentVerdict, SinkError>;
}

/// The sink a shadow strategy uses. Reaches nothing.
pub trait ShadowSink: Send + Sync {
    fn record(&self, record: ShadowRecord) -> Result<(), ShadowError>;
}
```

`ShadowSink` is not `LiveSink` with a flag. It cannot produce an
`IntentVerdict`, so there is no code path from a shadow record to an accepted
intent. A type-level separation is what makes §1 checkable by the compiler
rather than by a reader.

### 3.2 The routing

```
                     ┌──────────────┐
  bars ─────────────▶│  Baseline    │──▶ TradeIntent ──▶ Risk Gateway ──▶ Execution
                     │  instance    │         (live)
                     └──────────────┘
                            │
                            │ same bars, same clock, same regime
                            ▼
                     ┌──────────────┐
                     │  Candidate   │──▶ ShadowRecord ──▶ shadow store
                     │  instance    │         (no route to gateway)
                     └──────────────┘
```

Both instances consume the **same** `Bar` values from the same feed, in the same
order, with the same injected clock. This is the only way the comparison
attributes a difference to the candidate's `params`/`weights` rather than to
timing.

### 3.3 What the candidate emits

```rust
pub struct ShadowRecord {
    pub candidate_id: CandidateId,
    pub baseline_instance_id: InstanceId,
    pub symbol: String,
    pub as_of: Timestamp,
    pub candidate_signal: Option<StrategySignal>,
    pub baseline_signal: Option<StrategySignal>,
    pub candidate_intent: Option<TradeIntent>,
    pub baseline_intent: Option<TradeIntent>,
    pub divergence: Divergence,
    pub cost_estimate: CostEstimate,
}
```

`candidate_intent` is computed by running the **composer logic** over the
candidate's signal with the candidate's weights — but with the sink replaced by
`ShadowSink`. The intent is a projection: it has a `target_quantity` and it is
never submitted.

### 3.4 `Divergence`

```rust
pub enum Divergence {
    None,
    DirectionChanged { candidate: Direction, baseline: Direction },
    SizeChanged { candidate: Decimal, baseline: Decimal, ratio: f64 },
    CandidateOnly,      // baseline flat, candidate wants exposure
    BaselineOnly,       // baseline wants exposure, candidate flat
    RegimeGated,        // candidate excluded by regime, baseline was not (or vice versa)
}
```

`RegimeGated` is separate from the others because a candidate that trades *less*
due to a filter is the most common legitimate hypothesis, and folding it into
"`CandidateOnly` in reverse" would hide the thing being tested.

---

## 4. Evaluation

### 4.1 The window

A shadow run has a fixed evaluation window:

```toml
[shadow]
min_observations = 200        # closed bars on which both ran
min_days = 5                  # trading days
max_days = 30                 # hard stop
```

`min_observations` and `min_days` are **both** required. A candidate that traded
200 times in one volatile afternoon has not been tested; a candidate with 5 days
of data and 12 observations has not either.

### 4.2 Metrics

Computed for baseline and candidate over the identical window, on the identical
bars, using the **same** cost model:

| Metric | Definition |
| --- | --- |
| `signals` | Count of emitted signals |
| `intents` | Count of projected intents |
| `traded_notional` | Σ projected notional |
| `realised_pnl` | From fills attributable to each path |
| `drawdown` | Peak-to-trough on the respective equity projection |
| `hit_rate` | Winning closed trades ÷ closed trades |
| `turnover` | Σ closed notional ÷ mean equity |
| `cost` | Commission + spread + slippage estimate |
| `divergence_rate` | Diverging bars ÷ comparable bars |

### 4.3 The cost attribution trap

The candidate's projected trades are **not executed**, so their cost is
estimated. The baseline's cost is real. Comparing "real baseline P&L" against
"estimated candidate P&L" is the single most common way shadow evaluation lies.

The rule: **both sides are re-costed through the same estimator** over the same
bars. The candidate's realised P&L uses hypothetical fills at the same
conservative prices; the baseline's realised P&L is recomputed under the same
estimator for the comparison table only (the live figures remain the live
figures, stored separately).

This means two P&L numbers exist for the baseline:

| Number | Use |
| --- | --- |
| Live P&L | Operator reporting, account equity |
| Comparison P&L | Shadow evaluation only, same estimator as candidate |

Storing both, named distinctly, prevents the honest mistake of comparing a real
number to an estimated one.

### 4.4 The verdict

```rust
pub enum ShadowVerdict {
    Insufficient { observations: u32, needed: u32 },
    Rejected { reasons: Vec<RejectReason> },
    Recommended { evidence: Evidence },
}

pub enum RejectReason {
    NoImprovement { metric: Metric, candidate: Decimal, baseline: Decimal },
    WorseDrawdown { candidate: Decimal, baseline: Decimal },
    InsufficientDivergence,
    WindowNotReached,
    CostDominates { cost: Decimal, gross: Decimal },
    FailsReproduction,
    HypothesisViolated { stated: String },
}
```

`Recommended` is the **only** positive verdict, and it is a recommendation to an
operator, never an automatic promotion (§6).

### 4.5 Improvement is defined narrowly

```
candidate is better ⇔
      drawdown_candidate ≤ drawdown_baseline
  ∧   realised_pnl_candidate ≥ realised_pnl_baseline × (1 − tolerance)
  ∧   cost_candidate ≤ cost_baseline × (1 + tolerance)
```

with `tolerance = 0.05`. All three, not a weighted score: a candidate that
improves P&L by taking on 40% more drawdown is not better, it is leveraged, and
a weighted score would rank it higher.

There is no composite score anywhere in this design. A score invites tuning the
candidate until the score moves, and the score is not what loses money.

---

## 5. Statistical honesty

### 5.1 What a 5-day window cannot tell you

| Cannot conclude | Because |
| --- | --- |
| The candidate generalises | 5 days of one regime is not a sample of regimes |
| The improvement is significant | 200 observations across one volatility level is one draw |
| The candidate is not overfit to the window | The operator picked the window |
| The candidate will hold up live | Live differs in timing, slippage tails and queue priority |

These limitations are printed in the promotion card (§6.2), not buried in a doc.
An operator promoting a candidate sees "5 trading days, 214 observations, single
volatility regime" next to the numbers.

### 5.2 What the evidence does support

A `Recommended` verdict means: *under the tested window and cost model, the
candidate did not lose money relative to the baseline in any of the three
required dimensions.* That is a bar worth passing, and it is a bar that has been
passed by many candidates that later failed live. The verdict says so.

### 5.3 The reproducibility check

Before a verdict is issued, the run is **recomputed** from the stored records
with the same seed and config. `FailsReproduction` is issued if the recomputation
does not produce identical `signal`/`intent` sequences. This catches a
non-deterministic strategy (wall-clock reads, hash iteration order, unseeded RNG)
before the operator draws a conclusion from it.

This is the same discipline as `REGIME_SPEC.md` §7 and `COMPOSER_SPEC.md` §6.3:
in this platform, reproducibility is a precondition for a conclusion, not a
property to hope for.

---

## 6. Promotion

### 6.1 The mechanism

Promotion is an operator action, always. There is no automatic promotion, no
"promote if `Recommended`" flag, and no CLI shortcut that bypasses the approval.

```
shadow.run(Recommended)
        │
        ▼
  PromotionCard  ── operator reviews ──▶ approve(reason) ──▶ new Live instance
        │                                      │
        └── reject(reason) ──▶ candidate archived, baseline untouched
```

The promoted configuration becomes a **new instance** with its own
`instance_id`; the baseline instance is untouched. There is no in-place mutation
of a live instance's params — that would make every prior audit row refer to a
configuration that no longer exists.

### 6.2 The promotion card

Printed to the operator and recorded in audit:

| Section | Contents |
| --- | --- |
| Hypothesis | The candidate's `reason`, verbatim |
| Window | Days, observations, regime distribution, volatility quantiles |
| Comparison | The 9 metrics, baseline vs candidate, both re-costed |
| Limitations | §5.1, verbatim |
| Diff | The parameter and weight changes, field by field |
| Risk delta | Projected exposure change, drawdown change |
| Verdict | `Recommended` / `Rejected` with reasons |
| Reproduction | Whether recomputation matched |

### 6.3 What the operator's approval must contain

`approve` requires a `reason` string, stored in `audit`. The reason is free
text; the platform does not check it against the hypothesis. It is there so that
six months later, the question "why did we switch this strategy" has an answer
from the person who did it.

### 6.4 Rollback

The baseline instance is never deleted or modified by promotion. Rolling back is
`set_enabled(baseline, true)` + `set_enabled(promoted, false)` — two audited
operations, both idempotent, neither destructive.

---

## 7. Enforcement

### 7.1 The architectural test

```rust
#[test]
fn shadow_path_cannot_submit() {
    // Compile-time: ShadowSink has no route to LiveSink.
    // Runtime: a candidate wired to a LiveSink must panic in debug.
    let candidate = shadow_candidate_wired_to(live_sink);
    assert!(std::panic::catch_unwind(|| candidate.run_bar(&bar)).is_err());
}
```

Plus a **dependency test** on the crate graph: the module that owns shadow
evaluation may not depend on the module that owns the intent sink. This is the
same mechanism that keeps `execution.py` from importing `account.py`
(`docs/backtest/BACKTEST_DOMAIN_MODEL.md` §2), applied to the strategy layer.

### 7.2 The runtime assertion

In debug builds, `ShadowSink::record` asserts that the record did not originate
from an instance marked live, and that no `IntentVerdict` was produced. In
release builds the assertion is compiled out, which is why §7.1 is the primary
mechanism and this is the secondary one.

### 7.3 What is deliberately not enforced

| Not enforced | Why |
| --- | --- |
| That the candidate's code is bug-free | Shadow mode runs the same code; a bug appears in both |
| That the hypothesis is correct | It cannot be; that is what the run measures |
| That the operator will read the limitations | Printed, not enforced; a system that blocks approval until read is circumvented |
| That the candidate is not overfit to the window | Undecidable from inside the run; disclosed instead |

---

## 8. Interaction with the rest of the platform

| Component | Interaction |
| --- | --- |
| Regime service | Both paths read the same `RegimeState` per bar |
| Composer | Candidate uses a *copy* of the composer with candidate weights and `ShadowSink` |
| Risk gateway | **Never reached by a candidate**; it is downstream of `LiveSink` |
| Execution engine | Same |
| Position manager | Candidates read `PositionView`; they never write targets |
| Audit | Every candidate creation, evaluation and promotion is audited |
| Storage | `shadow_run` table (`DATA_CONTRACTS.md` §6.6); no write-back columns exist |

### 8.1 The candidate and the real account

The candidate sees the **real** account and position state, read-only. This is
deliberate: a candidate evaluated against a synthetic flat account is testing a
different system than the one it would run on.

The consequence — that the candidate's projected P&L assumes trades it did not
take, and therefore that its projected exposure differs from the real one — is
disclosed in the promotion card's risk delta rather than hidden.

---

## 9. Configuration

```toml
[shadow]
enabled = true
min_observations = 200
min_days = 5
max_days = 30
tolerance = 0.05
reproduction_check = true
max_concurrent_candidates = 4

[shadow.cost_model]
# The estimator used to re-cost both sides. Must match the backtest
# execution model so that shadow and backtest numbers are comparable.
slippage_ticks = 1
commission_per_lot = "7.0"
```

`max_concurrent_candidates` bounds resource use: each candidate is a second
instance consuming the same feed. Four is the default; the feed replay cost is
linear in candidates.

---

## 10. Failure modes

| Failure | Behaviour | Recovery |
| --- | --- | --- |
| Candidate panics | Candidate marked `FAULTED`, baseline unaffected | Operator recreates candidate |
| Bars missed by candidate only | Candidate invalidated (asymmetric feed) | Restart with fix; never compared |
| Clock drift between paths | Candidate invalidated | Injected clock makes this a bug, not a condition |
| Window not reached | `Insufficient`, no verdict | Wait or extend within `max_days` |
| Reproduction mismatch | `FailsReproduction`, no verdict | Fix non-determinism in strategy |
| Too many candidates | New candidate refused with `Busy` | Wait for a window to close |
| Operator promotes then regrets | Two `set_enabled` calls | Both audited |

The second row is the one that matters operationally: a shadow that silently
misses bars produces a comparison that looks valid and is not. Invalidating is
the only safe response.

---

## 11. What this document does not do

| Not done | Why |
| --- | --- |
| Online learning / continuous adaptation | Given decision is Shadow Mode, not online learning |
| Automatic promotion | §6.1 |
| Multi-candidate portfolio comparison | V1 compares one candidate to one baseline |
| Statistical significance testing | A 5-day window cannot support it; disclosed instead (§5.1) |
| Shadow for the ML regime model | Model swaps follow the same pattern; out of V1 scope |
| Cross-account shadow | Single-account platform |
