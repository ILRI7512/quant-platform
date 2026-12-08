# Bar Ambiguity Specification

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Decision record: ADR-0011
- Applies to: phase 6 (execution and market simulation)

When a bar's range contains both the stop and the target, the data cannot say
which came first. This document defines exactly what the system does about that,
so that two runs are comparable and a stored result means one thing.

---

## 1. The problem, stated exactly

Given a bar with `open`, `high`, `low`, `close`, and a working order with a stop
at `S` and a target at `T` where `low <= S` and `high >= T`, the bar records that
both prices traded. It does not record the order.

Every implementation must choose. The three common choices differ by more than
rounding — they can flip a strategy from profitable to ruinous. What is not
acceptable is choosing silently.

---

## 2. The three modes

### 2.1 `CONSERVATIVE` — assume the adverse path

The stop is filled; the target is not, even if the bar also touched it. Losses
are taken, profits are not granted.

- **Used for:** anything that can reach admission.
- **Biases:** against the strategy. A genuinely good strategy will survive; a
  strategy whose edge depends on intra-bar ordering will not, which is the
  intent.
- **Determinism:** fully deterministic. Same bar, same order, same result.

Precise rule for a long position with stop `S` and target `T` in a bar where
`low <= S` and `high >= T`:

```
if open <= S        -> fill at open   (gap-through, see §3.1)
elif open >= T      -> fill at open   (gap-through to the favourable side)
else                -> fill at S      (adverse path assumed)
```

### 2.2 `OPTIMISTIC` — assume the favourable path

The target is filled; the stop is not. This is an upper bound on the strategy's
outcome under the data, and is labelled as such everywhere it appears.

- **Used for:** bounding a research result. "Even with perfect intra-bar
  ordering this strategy returns X" is a useful statement.
- **Never used for:** admission. `run.admitted` is false by construction.
- **Determinism:** deterministic.

Symmetric rule: the favourable level fills, the adverse one does not.

### 2.3 `AMBIGUOUS` — refuse to decide

Neither fills. The bar is recorded as unresolved and the order remains working
into the next bar.

- **Used for:** measuring how much a result depends on the unknowable. If a
  strategy's return collapses when run in this mode, its edge was in the path,
  not in the signal.
- **Produces fewer trades than reality.** Equity curves are not comparable to the
  other two modes and the report says so.
- **Determinism:** deterministic, and the unresolved set is inspectable.

Critically: **this is not a fallback for missing data.** Missing bars raise. This
mode means "the data is complete and the outcome is genuinely indeterminate".

---

## 3. What the mode does *not* cover

These are separate rules, applied identically in all three modes. Conflating them
with ambiguity is the most common modelling error.

### 3.1 Gap-through

If the bar opens beyond the stop (long: `open < S`), the fill is at the **open**,
not at `S`. The market gapped past the level; pretending otherwise gives every
stop a free fill at a price that never traded.

This applies in every mode. Gapping is data, not ambiguity.

### 3.2 Limit orders at the extremes

A limit at exactly the bar high (for a sell) may or may not fill, depending on
queue position — which bars cannot express. Treated as **ambiguous** regardless
of mode: the order is recorded as unresolved rather than filled.

The asymmetric alternative (assume all limits fill) inflates returns in exactly
the way that survives to production.

### 3.3 Stop-limit orders

Two levels, two chances to be wrong: the stop must trigger, then the limit must
be reachable. Both are evaluated in bar order (stop first, since it is the
trigger), and if the trigger fires but the limit is not reachable within the
same bar, the order stays working. This is not ambiguity; it is a documented
sequence.

### 3.4 Multi-timeframe alignment

Resolved in the data layer **before** the run starts (§4). The execution model
never sees a misaligned bar.

### 3.5 Incomplete (still-forming) bars

Rejected at load time. A partially-formed bar is a look-ahead leak, not an
ambiguity, and the loader refuses it rather than truncating.

---

## 4. Multi-timeframe alignment rules

When a run uses bars of different periods, the data layer produces a single
aligned timeline and the execution model consumes that.

| Rule | Detail |
| --- | --- |
| Anchor | the **smallest** period in the run defines the timeline |
| Aggregation | larger bars are attached to the anchor timestamp at their **close** |
| Look-ahead | a larger bar becomes visible only at its close, never at its open |
| Missing | a gap in any series raises; it is never forward-filled silently |
| Duplicates | rejected at load |
| Ordering | strictly monotonic increasing after alignment |

The "visible only at close" rule is the one that matters. Attaching a 1-hour bar
to the first minute of the hour makes every indicator on that bar clairvoyant,
and the resulting equity curve is fiction.

---

## 5. What gets recorded

Every run writes `artifacts/{run_id}/ambiguity.parquet`, even when empty (the
empty file is the evidence that nothing was skipped).

| Column | Type | Meaning |
| --- | --- | --- |
| `run_id` | `str` | |
| `bar_ts` | `int` | bar in which the contention occurred |
| `order_id` | `str` | affected order |
| `mode` | `str` | the run's declared mode |
| `reason` | `str` | `both_levels_touched`, `limit_at_extreme`, `queue_unknown` |
| `both_touched` | `bool` | |
| `levels` | `str` | JSON list of touched prices |

`RunResult.unresolved_ambiguity` is the row count. It is **not** advisory:

> A run with `unresolved_ambiguity > 0` cannot be admitted, in any mode.
> `run.admitted` is false by construction.

This is the key design choice. Ambiguity is not a warning that scrolls past in a
log; it is a number that blocks a gate.

---

## 6. Worked examples

These become golden test cases in phase 6. Each states the bar, the order, and the
expected outcome in all three modes.

**Example A — clean stop-out, no contention.**

```
bar:  O=100  H=102  L=97  C=98
long: entry=100  stop=98  target=105
```
All modes: stop fills at 98. No ambiguity recorded. (The bar's low touches 98;
the target at 105 is out of range.)

**Example B — both levels inside one bar.**

```
bar:  O=100  H=106  L=97  C=101
long: entry=100  stop=98  target=105
```
| Mode | Outcome |
| --- | --- |
| `CONSERVATIVE` | stop fills at 98 |
| `OPTIMISTIC` | target fills at 105 |
| `AMBIGUOUS` | no fill; one ambiguity row, `reason=both_levels_touched` |

**Example C — gap through the stop.**

```
previous close = 100
bar:  O=95  H=96  L=93  C=94
long: entry=100  stop=98
```
All modes: fills at **95** (the open), not 98. No ambiguity recorded — gapping is
data. A backtest that fills this at 98 understates the loss by 3 points per unit.

**Example D — limit at the extreme.**

```
bar:  O=100  H=105  L=99  C=104
sell limit at 105
```
All modes: **no fill**, one ambiguity row, `reason=limit_at_extreme`. Assuming the
fill is the classic optimistic bias.

**Example E — stop triggers, limit unreachable.**

```
bar:  O=100  H=101  L=94  C=95
sell stop-limit: stop=96  limit=95
```
The stop triggers at 96 (bar low 94 is through it). The limit at 95 is inside the
range. With `CONSERVATIVE`: fill at 95. With `OPTIMISTIC`: fill at 96. With
`AMBIGUOUS`: no fill, because the sequence inside the bar is unknown.

Note this is a **documented sequence** (stop then limit), not a free choice — the
ambiguity is only in which price the triggered order achieved.

---

## 7. Testing requirements

| Test | Assertion |
| --- | --- |
| A–E above | exact expected outcome per mode |
| Mode isolation | running the same bar in three modes yields three different, each-correct results |
| Determinism | same spec twice → byte-identical `ambiguity.parquet` |
| Gap precedence | gap-through fills at open in **all** modes |
| Admission block | a run with one ambiguity row has `admitted == false` |
| Empty file | a run with no contention still writes the file, with zero rows |
| Look-ahead | a larger-period bar is invisible before its close |

The last one is the one that catches real bugs. It is easy to align correctly and
still leak, because the leak happens in indicator warm-up rather than in the fill.
