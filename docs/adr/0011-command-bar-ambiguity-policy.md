# ADR-0011 — Bar ambiguity must be declared, never inferred

- Status: Accepted
- Date: 2026-12-08
- Milestone: M3 planning (backtest subsystem)

## Context

The subsystem replays OHLC bars. A bar records four prices and says nothing
about the path between them. Every honest order simulation therefore hits the
same wall: if a bar's range contains both the stop and the take-profit, the
outcome is not knowable from the data.

The usual responses are all wrong in the same way — they pick an answer and stop
mentioning that a choice was made:

- Fill the stop first, because it is conservative. Reasonable, but silent.
- Fill whichever is closer to the open. Invented.
- Fill both and net them. Fabricates two trades from one bar.

Each produces a backtest that looks deterministic while resting on an unstated
assumption. When the assumption changes, results change and nothing in the
output records why.

## Decision

**Every run declares an ambiguity mode, and the mode is recorded in the run
row, the manifest and the result summary.**

| Mode | Behaviour | Admissible |
| --- | --- | --- |
| `conservative` | Assume the adverse path. Stops fill first; take-profits fill only when unreachable ambiguity does not exist. | Yes — the only mode admission accepts |
| `optimistic` | Assume the favourable path. Reported as an upper bound only. | No |
| `ambiguous` | Do not guess. Record the bar as unresolved and emit **no fill** for the affected order. | No |

Supporting rules:

1. **`ambiguous` is not a fallback for missing data.** It means the data is
   complete and the outcome genuinely cannot be determined. Missing bars are a
   separate, louder failure.
2. **Unresolved ambiguity is counted, not swallowed.** `RunResult.unresolved_ambiguity`
   carries the count and `artifacts/{run_id}/ambiguity.parquet` carries the rows:
   bar timestamp, order id, which levels were touched, and why the mode did not
   decide.
3. **A run with any unresolved ambiguity cannot be admitted**, regardless of
   mode. The count must be zero.
4. **`optimistic` results are labelled.** They may appear in research output,
   never in an admission report.

### What the mode does not decide

The mode governs intra-bar path only. It does not excuse:

- **Gap-through.** An open beyond the stop price fills at the open, not the stop
  price, in every mode. That is data, not ambiguity.
- **Limit orders at the extremes.** A limit exactly at the bar high fills or not
  depending on queue position, which bars cannot express. Treated as ambiguity,
  not as a certain fill.
- **Multi-timeframe alignment.** Resolved by the data layer before the run, not
  by the execution model.

## Consequences

### Positive

- The assumption is an input, so two runs are comparable only when their modes
  match — and the artifacts make that visible.
- Pessimism is the default for anything that reaches admission, which is the
  only defensible default when the true path is unknown.
- Recording the unresolved cases turns a silent modelling gap into a measurable
  one. A strategy whose edge depends on intra-bar ordering shows up as a high
  ambiguity count instead of a good-looking equity curve.

### Negative and accepted risks

- **Conservative overstates losses.** A strategy that would have hit the
  take-profit first is penalised. Accepted: the alternative is overstating
  profits, which is the failure mode that costs money.
- **Ambiguous mode produces fewer trades than reality.** Equity curves are not
  comparable across modes, and a run in ambiguous mode may under-trade
  substantially. Documented rather than smoothed over.
- **A third mode invites drift.** The temptation is to add `random` or
  `interpolate` later. Any new mode requires an ADR because it changes what a
  stored result means.

## Alternatives considered

- **Single mode, conservative only.** Simpler, and honestly tempting. Rejected
  because research benefits from an optimistic bound, and forbidding it would
  push people to compute it outside the system where it would not be labelled.
- **Sub-bar modelling from ticks.** Correct, and out of scope: the milestone is
  Bar precision. It becomes the answer if tick data ever arrives.
- **Randomise the path.** Turns a modelling question into a sampling question
  and makes runs non-reproducible without seed discipline. Rejected for now; a
  seeded version would need its own ADR.

## Relationship to the wider system

This is the backtest-side twin of ADR-0007 (epoch required for resume). Both
refuse to let an unstated assumption produce a confident answer: one about
position in an event sequence, one about order in a price path. The shape of the
fix is the same — make the missing fact explicit and fail loudly without it.
