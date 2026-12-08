# Stress Scenario Specification

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Applies to: phase 7 (eight-class stress) and phase 8 (tail risk)

The eight classes, in the order they are built, with the reasoning for each. The
constraint that shapes all of them: **a stress scenario must be a transformation
of real data, not synthetic data pretending to be real.** Where real data cannot
cover a case, the scenario says so and the result is marked accordingly.

---

## 1. Why eight, and why this order

Each class attacks a different assumption that a backtest silently makes. They are
ordered by "how soon it destroys a strategy with no defence":

| # | Class | Assumption attacked |
| --- | --- | --- |
| 1 | Gap | prices are continuous |
| 2 | Liquidity drought | you can always trade your size |
| 3 | Spread blowout | transaction cost is stable |
| 4 | Volatility regime shift | recent volatility persists |
| 5 | Momentum crash | correlations are stable in a crisis |
| 6 | Flash crash | the market has a clearing price |
| 7 | Flash crash recovery | a crash is over when it stops falling |
| 8 | Composite | only one thing goes wrong at a time |

Class 8 is not padding. Real crises are correlated — the spread blows out *while*
liquidity dries up *while* volatility explodes. A strategy that survives eight
independent stresses and fails the composite has learned nothing useful.

---

## 2. Data requirement

Every scenario needs, at minimum, bars with `open/high/low/close/volume`. Two
things are required beyond that:

| Column | Needed by | If absent |
| --- | --- | --- |
| `spread` | classes 2, 3, 6, 7, 8 | fixed default, scenario marked as approximated |
| `tick_count` or `trade_count` | classes 2, 6 | liquidity scenarios degrade to volume-only |

**A scenario that cannot be constructed from the available columns must fail
loudly at load.** Constructing a "liquidity drought" from bars that have no volume
column produces numbers that look like a stress test and are not.

---

## 3. The transformations

Each is a deterministic function of the input bars plus the scenario parameters.
None of them uses randomness except where stated, and where it does, the seed
comes from `RunSpec.seed`, so a scenario is reproducible.

### 3.1 Class 1 — Gap

**Transform.** Select the top N adverse gaps in the window by
`abs(open[t] - close[t-1]) / close[t-1]`, then amplify by a factor.

```
gap_ratio = (open[t] - close[t-1]) / close[t-1]
amplified = close[t-1] * (1 + gap_ratio * multiplier)
```

All of `open/high/low/close` in that bar shift by the same absolute delta, so the
bar's internal shape is preserved. The previous bar's close is untouched.

**Parameters.** `multiplier` (default 3.0), `n_gaps` (default 10), `direction`
(adverse-only).

**What it tests.** Stop placement, position sizing, and whether the strategy's
survival depends on being able to exit within a known range.

**Known limitation.** Amplifying a gap can push a price through a level that
other orders reference in a way that is self-consistent but not observed. That is
acceptable for stress testing (we are asking "what if") but must never be mixed
into an admitted result.

### 3.2 Class 2 — Liquidity drought

**Transform.** Two-phase. First, mark a window; inside it, scale `volume` down by
`liquidity_factor` and widen the effective spread. Second, re-run execution with
the lower participation cap.

```
volume[t] *= liquidity_factor          # default 0.10
effective_cap = volume[t] * participation_rate
```

Whatever cannot fill within the cap works forward, so the strategy experiences
the real consequence: partial fills and delayed exits, not a rejection it can
retry.

**Parameters.** `liquidity_factor`, `window_start`, `window_end`.

**What it tests.** Strategies whose exit depends on filling fully in one bar. A
position that takes four bars to exit is a position exposed to whatever happens
in those four bars.

**Known limitation.** Scaling volume down does not model the fact that a real
drought also changes price impact shape. Recorded as approximate.

### 3.3 Class 3 — Spread blowout

**Transform.** Multiply spread in the window by `spread_multiplier`, distributed
as a smooth ramp in and out rather than a step (a step spread change is a data
artefact; a real blowout widens over minutes).

```
spread[t] *= 1 + (multiplier - 1) * ramp_shape(t)
```

**Parameters.** `spread_multiplier` (default 5.0), `window`, `ramp_bars`.

**What it tests.** High-frequency and market-making strategies, whose entire edge
can be smaller than a normal spread. Also catches strategies that trade on every
bar: five times the spread times a thousand trades is not a rounding error.

**If `spread` is absent.** Falls back to a fixed floor and the scenario records
`approximated=True`.

### 3.4 Class 4 — Volatility regime shift

**Transform.** Identify the highest-realised-volatility window in the data, then
replay the strategy with that window substituted into a calm period. Concretely:
compute rolling realised vol, find the `p99` window, and splice the returns
(not the price levels) into the target window, re-anchoring the price level at the
splice point.

**Parameters.** `vol_lookback`, `target_window`, `mode` (`scale_returns` or
`splice_returns` — the latter is the default because it preserves the real
intra-bar shape of the violent period).

**What it tests.** Strategies calibrated on calm data. Splicing returns rather
than scaling them is deliberate: scaling produces a smoother, more stationarity-
friendly series than reality ever does.

### 3.5 Class 5 — Momentum crash

**Transform.** Detect the largest single-day reversal in the cross-section
(a momentum crash signature), then replay with the ordering of assets' returns
inverted relative to their trailing momentum ranks.

**Requires:** multiple symbols. A single-symbol run cannot construct this scenario
and must report it as **not applicable** rather than silently skipping.

**What it tests.** Cross-sectional strategies and any portfolio that is
implicitly long recent winners.

### 3.6 Class 6 — Flash crash

**Transform.** Inject a short, sharp, high-volume drop and partial recovery within
a defined window:

```
for each bar in window:
    price *= (1 - depth * decay[t])
    volume *= surge_multiplier
```

with `decay` a fast decay to the trough and a slower recovery. The trough price
and the recovery fraction are parameters, not derived from data — that is the
point: this scenario asks "what if the worst thing happened", and the answer is
deliberately not calibrated to history.

**Parameters.** `depth` (default 0.15), `crash_bars`, `recovery_bars`,
`recovery_fraction` (default 0.5).

**What it tests.** Liquidation cascades. This is the scenario where leverage
kills, and it is the one whose pass/fail should be treated most seriously.

### 3.7 Class 7 — Flash crash recovery

**Transform.** The same injection, but the recovery is withheld — the price stays
at the trough for `hold_bars` before any rebound.

**Why separate from class 6.** A crash that recovers rewards anyone who did not
liquidate. A crash that does not recover punishes them. The two have opposite
implications for a strategy holding through drawdown, and conflating them hides
which one the strategy actually depends on.

### 3.8 Class 8 — Composite

**Transform.** Apply classes 1, 2, 3 and 6 together on overlapping windows.

The composite is defined as **exactly that set**, not as a configurable
combination. Rationale: a configurable composite has a combinatorial space in
which the passing configuration is always findable, and a gate whose passing
configuration is findable is not a gate.

---

## 4. Composite ordering rules

When transformations overlap, the order is fixed:

1. Volatility regime (base shape)
2. Flash crash injection (event)
3. Gap amplification (discontinuity)
4. Liquidity and spread (costs, applied last since they are scale factors)

Applying spread before a gap means the gap moves a price that already has the
widened spread baked in, and the two interact in a way neither intends. The order
above is the one where each transformation's effect is interpretable.

---

## 5. Output

Each scenario produces a row in `artifacts/{run_id}/stress.parquet`:

| Column | Type | Meaning |
| --- | --- | --- |
| `scenario` | `str` | `gap`, `liquidity`, …, `composite` |
| `variant` | `str` | parameter hash, for reproducing |
| `return` | `Decimal` | net return |
| `max_drawdown` | `Decimal` | |
| `survived` | `bool` | equity never went to or below zero |
| `liquidated` | `bool` | |
| `approximated` | `bool` | required column was missing |
| `rejected_orders` | `int` | |

`survived` and `liquidated` are separate because they are not complements: a
strategy can survive without being liquidated (survived=True, liquidated=False),
be liquidated and still have positive equity from other positions, or die.

---

## 6. Acceptance thresholds

Set per strategy in its manifest, not globally — a market-neutral strategy and a
trend follower should not be held to the same crash drawdown. The gate
(`VALIDATION_GATE_SPEC.md` §6, gate G3) enforces:

| Requirement | Level |
| --- | --- |
| All 8 classes executed | hard |
| Class 6 (flash crash) survived | hard |
| Class 8 (composite) survived | hard |
| Any scenario with `approximated=True` | hard — blocks admission |
| Remaining 5 classes | strategy-declared threshold |

The `approximated` gate is the one that keeps the suite honest. A stress test
built from bars that lacked the necessary columns is not evidence, and treating it
as evidence is worse than not running it.

---

## 7. Testing requirements

| Test | Assertion |
| --- | --- |
| Determinism | same scenario + seed → identical transformed bars |
| Gap preserves bar shape | amplified bar's `high-low` equals the original's |
| Liquidity actually reduces fills | fill count under drought < baseline |
| Spread ramp monotone | in/out, no step |
| Missing column fails | no-volume data + liquidity scenario raises at load |
| Single symbol + momentum | reported not-applicable, not silently skipped |
| Composite ordering | overlap window produces the fixed-order result, not insertion-order |
| Crash does not recover | class 7 equity differs from class 6 in the declared direction |

The last test guards against the two classes drifting into being the same thing,
which would make the suite look like eight scenarios while testing seven.
