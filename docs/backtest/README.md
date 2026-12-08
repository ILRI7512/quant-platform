# Backtest Subsystem — Planning Documents

- Status: **planning only. Nothing here is implemented, and no part of it is
  reachable from the running server.**
- Date: 2026-12-08

Nine documents plus four decision records, written under one constraint: no code,
no dependencies, no commits. Everything below describes what *would* be built and
in what order, and every claim about the existing codebase was verified by reading
it.

---

## Read in this order

| # | Document | Answers |
| --- | --- | --- |
| 1 | [BACKTEST_ARCHITECTURE.md](BACKTEST_ARCHITECTURE.md) | where this fits, what it will not do, what blocks it |
| 2 | [TECH_SELECTION.md](TECH_SELECTION.md) | which engines, which versions, which licences, what is unverified |
| 3 | [BACKTEST_DOMAIN_MODEL.md](BACKTEST_DOMAIN_MODEL.md) | the types everything else speaks |
| 4 | [EXECUTION_MODEL_SPEC.md](EXECUTION_MODEL_SPEC.md) | how an order becomes a fill, and what it costs |
| 5 | [BAR_AMBIGUITY_SPEC.md](BAR_AMBIGUITY_SPEC.md) | what happens when a bar cannot say |
| 6 | [STRESS_SCENARIO_SPEC.md](STRESS_SCENARIO_SPEC.md) | the eight ways to break a strategy |
| 7 | [TAIL_RISK_SPEC.md](TAIL_RISK_SPEC.md) | measuring the part of the distribution that matters |
| 8 | [VALIDATION_GATE_SPEC.md](VALIDATION_GATE_SPEC.md) | what must be true before a strategy is trusted |
| 9 | [WORKER_PROTOCOL.md](WORKER_PROTOCOL.md) | how the Rust core talks to a worker process |

Decision records: [ADR-0009](../adr/0009-backtest-engine-selection.md) (engine
choice), [ADR-0010](../adr/0010-backtest-worker-isolation.md) (process isolation),
[ADR-0011](../adr/0011-command-bar-ambiguity-policy.md) (ambiguity policy),
[ADR-0012](../adr/0012-injectable-clock.md) (time authority).

---

## The five decisions that shape everything

1. **Two engines, two jobs.** NautilusTrader answers "would this have made money
   in a simulation detailed enough to believe". vectorbt answers "is this idea
   worth simulating". Only the first can admit a strategy; the second can only
   propose one.

2. **The worker is a process, not a library.** No linking, no embedded
   interpreter, no local socket. stdio, JSON lines, no pickle. The isolation is
   the security boundary and the crash boundary at once.

3. **A bar that cannot say which level came first says so.** Conservative is the
   only mode that can admit, unresolved contention is counted and blocks, and the
   count is a number rather than a log line.

4. **The validation gate is booleans, never a score.** No weighted average exists
   because a weighted average can be tuned to pass.

5. **Money is `Decimal`, time is injected.** Both are unglamorous and both
   determine whether a result can be reproduced. Neither is negotiable later
   without invalidating every stored result.

---

## What blocks what

Three items must be resolved before phase 4, and none of them is backtest work:

| Blocker | Where | Owner |
| --- | --- | --- |
| C-1 bus lag reported as `UpToDate` | `BACKTEST_ARCHITECTURE.md` §7.1 | M2 |
| C-2 no injectable clock | §7.2, ADR-0012 | M2 |
| D-3 no historical data layer exists at all | §9 | unresolved |

C-1 and C-2 are small fixes with large consequences. D-3 is not a fix; it is a
decision nobody has made yet, and phases 3 onward cannot start without it.

---

## What is deliberately not in this set

- **No implementation plan for storage.** SQLite/Parquet/DuckDB arrive with M4;
  these documents assume only "some Parquet files exist at a URI".
- **No live-trading path.** Nothing here can place an order. The worker has no
  broker credentials and no code that could use them.
- **No numeric performance targets.** The arithmetic estimates in
  `BACKTEST_ARCHITECTURE.md` §3.3 are labelled as arithmetic, and the baseline is
  a phase-10 deliverable measured on real hardware.
- **No claim of correctness.** These are designs. The tests that would justify
  them are specified per document, and none has been written.
