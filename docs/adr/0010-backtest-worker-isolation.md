# ADR-0010 — Backtest workers are OS processes, and nothing crosses the boundary as pickle

- Status: Accepted
- Date: 2026-12-08
- Milestone: M3 planning (backtest subsystem)

## Context

NautilusTrader v2 is a Rust core with a PyO3 Python API. vectorbt is a numba
Python library. Both need to run backtests; neither may become part of the
platform's core.

Three integration shapes were on the table:

1. **Link the Rust crates into `crates/engine`.** The closest coupling and the
   fastest call path.
2. **Embed a Python interpreter inside the Rust process** (PyO3 embedding).
3. **Spawn a separate OS process** that imports the library and talks to the
   platform over a narrow channel.

Three facts decide it:

- `crates/engine` is the pure domain layer. `docs/ARCHITECTURE.md` §3 and
  ADR-0002 both state that no transport or third-party types may appear there.
  Option 1 violates the layering the platform is built on, and its LGPL
  obligation is exactly the outcome the licence analysis warns about.
- The Python GIL would be held inside the tokio runtime under option 2. A
  backtest that blocks for ninety seconds would block the control plane that is
  supposed to be able to cancel it. An engine crash would take the risk gate
  with it.
- Backtests are the workload most likely to exhaust memory or spin a core. They
  are the workload least suited to sharing an address space with the component
  that authorises orders.

## Decision

**A backtest worker is a separate OS process.** It is started by the Python
runtime's supervisor, receives its job description as a file path on the command
line, and reports progress as newline-delimited JSON on stdout, one object per
line.

**No pickle, anywhere, for anything crossing a boundary.** Job specs, progress
events, results handoff and cancellation are all plain data: JSON on stdio, or
Parquet files referenced by path and hash.

### Why stdio rather than a local socket

| Channel | Verdict |
| --- | --- |
| stdin/stdout of the child | **Chosen.** No port, no listen backlog, no auth surface, dies with the parent, cannot be reached by another user. |
| Local TCP / gRPC | Rejected: opens a network listener that must then be authorised, and the platform rule is that no communication entry point may bypass the core. |
| Unix domain socket / named pipe | Rejected: works, but buys nothing over stdio for a single parent–child pair and adds a Windows/POSIX split. |
| Python `multiprocessing` with pickle | Rejected outright, see below. |

### Why pickle is banned even though it "works"

- It is arbitrary code execution by design. A result file that can unpickle is a
  remote-code-execution primitive if it ever reaches disk and comes back.
- It is not stable across library versions. A pickled vectorbt object read after
  an upgrade either fails or, worse, silently reconstructs with different field
  semantics.
- It couples the two sides to the same class identity forever, which defeats the
  entire point of the adapter boundary.

Parquet plus JSON covers everything the subsystem needs: tabular results are
Parquet, control messages are JSON, and neither can execute code on load.

## Consequences

### Positive

- The memory ceiling, CPU quota and crash blast radius are per-run, enforced by
  the OS rather than by convention.
- The engine adapter is one file. Swapping NautilusTrader versions, or replacing
  vectorbt, is a local edit (ADR-0009).
- Each engine gets its own virtual environment, so the `numpy`/`pandas` version
  conflict between vectorbt and NautilusTrader disappears rather than being
  negotiated.
- A hung run is killable. There is no "polite shutdown" path that can deadlock,
  because nothing in the control plane is blocked on the child.

### Negative and accepted risks

- **Startup cost.** Importing NautilusTrader is not instantaneous; the baseline
  targets first progress event within 2 s and treats a cold import above that as
  a regression to investigate, not a hard failure.
- **No shared memory.** Large bars are read from Parquet by each worker rather
  than mapped once. Accepted: the alternative is an address-space shared object,
  which reintroduces exactly the coupling this ADR removes.
- **Progress is lossy by design.** Events are rate-limited to 10/s and
  intermediate values may be dropped. Losing progress is acceptable; blocking a
  computation on a slow reader is not.
- **Partial artefacts survive a crash.** The supervisor must distinguish
  "artefact directory exists" from "run completed"; only the atomic rename after
  a clean exit makes a run's output authoritative.

### Enforcement

- A CI check rejects any `pickle`, `dill` or `cloudpickle` import under
  `python/quant_runtime/src/quant_runtime/backtest/`.
- A CI check rejects `nautilus*` and `vectorbt` entries in any `Cargo.toml`.
- Engine imports are confined to `backtest/engines/`; an architecture test
  asserts no other module in `backtest/` imports them.

## Alternatives considered

- **Embedded interpreter with a sub-interpreter per run.** Still one address
  space; one segfault ends every run and the control plane with them.
- **Link the Rust crate and call it directly.** Fastest, and disqualified by
  layering plus licence.
- **Run workers on another machine.** Not ruled out by this decision — the stdio
  contract is local-only, but the job spec and artefact format are
  machine-independent, so a future remote runner reuses them unchanged. This ADR
  deliberately does not commit to that.
