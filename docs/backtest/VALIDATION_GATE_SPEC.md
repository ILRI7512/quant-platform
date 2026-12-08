# Validation Gate Specification

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Applies to: phase 9

The admission gate. This is the document that decides whether a strategy is
allowed to proceed to paper trading, and it is the one most likely to be weakened
under pressure. Everything here is designed so that weakening it is visible.

---

## 1. The single design rule

> **Every gate is a boolean. There is no composite score.**

No weighted average, no "score 7/10 — passes". A composite score can always be
made to pass by finding the weights; a set of booleans cannot. A strategy that
fails one gate fails, regardless of how well it did on the others.

The one exception, stated so it is not a hidden one: gates G4 and G5 (§7, §8) use
strategy-declared thresholds rather than fixed constants. They are still
per-metric booleans, not an aggregate.

---

## 2. Gate structure

```
G0  Integrity     — the run is reproducible and complete
G1  Costs         — costs were modelled, not zeroed
G2  Ambiguity     — no unresolved intra-bar contention
G3  Stress        — all 8 classes ran and survived
G4  Tail          — risk metrics within declared bounds
G5  Walk-forward  — out-of-sample behaviour holds
G6  Shadow        — paper-trading agreement with backtest
```

G0–G2 are **preconditions**: a strategy that fails one of them has no meaningful
results to evaluate, so G3–G6 are not run. This short-circuit is deliberate — it
prevents a strategy with an unreproducible result from accumulating passes on
other gates and then being argued about.

---

## 3. G0 — Integrity

| Check | Passes when |
| --- | --- |
| `config_hash` reproducible | recomputing from `RunSpec` matches |
| Data hash present and matches | |
| Run state | `state == "succeeded"` |
| No iteration limit hit | |
| Artefacts complete | all declared artefacts exist with matching sha256 |
| Determinism spot check | re-running a 1% sample reproduces byte-identical results |

The determinism spot check is the expensive one and the only one that catches
environment leakage (a dict ordering, a floating-point path, a clock read). It
runs on a sample, not the whole run, because the whole run would double every
cost.

---

## 4. G1 — Costs

| Check | Passes when |
| --- | --- |
| Slippage model | not `none` |
| Commission | non-zero |
| Spread | non-zero |
| Participation rate realistic | `<= 0.25` |
| Cost sensitivity reported | a run at 2× costs still profitable |

The last one is the substantive check. A strategy whose net return goes negative
when costs double was profitable because the cost model was optimistic, not
because the strategy worked. The 2× run is cheap and the information is decisive.

---

## 5. G2 — Ambiguity

| Check | Passes when |
| --- | --- |
| `unresolved_ambiguity == 0` | |
| Mode | `CONSERVATIVE` |
| `ambiguity.parquet` exists | even with zero rows |

Already stated in `BAR_AMBIGUITY_SPEC.md` §5; repeated here because the gate
enforces it, and a rule that appears in exactly one document is a rule that gets
lost when that document is refactored.

---

## 6. G3 — Stress

| Check | Passes when |
| --- | --- |
| All 8 classes executed | |
| No class has `approximated=True` | |
| Class 6 flash crash: survived | |
| Class 8 composite: survived | |
| Classes 1–5, 7: within strategy thresholds | |

`approximated` blocking is the gate's integrity mechanism. A stress suite run on
data that lacked the needed columns produces plausible-looking numbers that mean
nothing; letting it through converts the gate into theatre.

---

## 7. G4 — Tail

| Check | Passes when |
| --- | --- |
| `ES_99` <= declared bound | |
| `MDD` <= declared bound | |
| `risk_of_ruin` <= 0.01 (default) | |
| `insufficient_data` absent | |
| Bootstrap CI width <= 3× estimate | warning only |
| `evt_failed` | warning only |

---

## 8. G5 — Walk-forward

| Check | Passes when |
| --- | --- |
| IS/OOS split exists | declared in spec |
| OOS Sharpe >= `oos_sharpe_ratio` × IS Sharpe | default 0.5 |
| OOS return > 0 | |
| No parameter instability | top-decile IS params within 1σ in OOS |
| Rolling window agreement | >= 60% of windows profitable |

The `oos_sharpe_ratio` threshold of 0.5 is intentionally lenient. A strategy whose
OOS Sharpe is half its IS Sharpe has decayed, which is normal; one whose OOS
Sharpe is negative has been curve-fit. The gate is looking for the sign flip, not
for perfection.

The parameter-instability check is the one that catches overfitting that survives
the Sharpe test: parameters that sit on a cliff edge and cannot be located within
1σ in a new sample.

---

## 9. G6 — Shadow

| Check | Passes when |
| --- | --- |
| Shadow run exists | >= `min_shadow_days` (default 20 trading days) |
| Direction agreement | >= 70% of signals agree in sign |
| Slippage vs backtest | realised within 2× modelled |
| Trade count ratio | realised / backtest between 0.5 and 2.0 |
| No unexplained divergence | per-trade attribution present |

G6 is the last gate and the only one that uses non-simulated data. It is also the
one that requires an operational commitment — 20 trading days is a month of wall
clock, and there is no way to fake it.

The trade-count ratio bounds are wide on purpose. A strategy that trades twice as
often live as in backtest has a signal-definition mismatch; one that trades half
as often probably has a data-timing difference. Both are worth investigating, only
the extreme is worth blocking.

---

## 10. Outcomes

Exactly three, no partial:

| Outcome | Meaning |
| --- | --- |
| `ADMITTED` | all gates passed; eligible for paper trading |
| `CONDITIONAL` | failed exactly one **soft** gate; re-run permitted once |
| `REJECTED` | failed any hard gate, or failed a soft gate twice |

`CONDITIONAL` exists so that a `low_confidence` warning does not force a rejection
of an otherwise sound strategy, but it is bounded: one retry, and the retry is
recorded. Two soft failures of the same gate is a pattern.

There is no `ADMITTED_WITH_WARNINGS`. A gate outcome that carries an adjective is
a gate that will be read as either admitted or not, depending on who is reading.

---

## 11. Anti-gaming provisions

Each gate has a plausible way to be satisfied dishonestly; these are countermeasures.

| Gate | Gaming route | Countermeasure |
| --- | --- | --- |
| G1 | set costs to zero | hard check that they are non-zero |
| G2 | widen bars until no contention | bar count compared to the declared spec |
| G3 | shrink stress windows | window must overlap >= 1% of the sample |
| G4 | drop outlier days | data hash comparison; no row filtering permitted |
| G5 | many IS/OOS splits, report the best | split must be declared **before** the run, in `RunSpec` |
| G6 | backtest until it matches | shadow data is immutable; the backtest is not re-run |

The G5 countermeasure is the important one. Walk-forward with a free choice of
split is indistinguishable from in-sample optimisation — the split count alone
gives enough degrees of freedom to manufacture a passing result.

---

## 12. Testing requirements

| Test | Assertion |
| --- | --- |
| All-pass fixture | `ADMITTED` |
| Each hard gate individually | `REJECTED` |
| One soft gate | `CONDITIONAL` |
| Same soft gate twice | `REJECTED` |
| G2 failure short-circuits | G3–G6 not executed |
| Zero costs | G1 fails even if everything else passes |
| `approximated=True` | G3 fails |
| 2× cost run | reported and checked |
| Composite score attempt | not representable in the result type |

The last one is a structure test, not a behaviour test: the result type has no
place to put a score, so a future contributor cannot add one without changing the
type deliberately.

---

## 13. Where this gate is enforced

Code-level: `quant_runtime.backtest.validation.evaluate(run) -> GateResult`, pure
function over artefacts, no I/O beyond reading them.

Process-level: the gate result is attached to the run record and is what the
paper-trading promotion path checks. There is no path to promotion that bypasses
this function — that is an integration test, not a code review convention.

**This gate blocks trading.** No part of it may be stubbed, defaulted to pass, or
made configurable at runtime. A configuration flag that disables the gate is the
single most dangerous line of code in the platform.
