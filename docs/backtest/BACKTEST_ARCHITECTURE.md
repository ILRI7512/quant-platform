# Backtest Subsystem — Architecture

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Baseline: `D:\A-lianghua\quant-platform` @ `edbbd63`
- Milestones: M3 (data + domain), M4 (engines), M5 (stress/tail risk/validation)

> Every capability described here is planned, not built. The repository
> currently contains no backtest code, no storage implementation and no Python
> server. See §2 for the measured state this plan starts from.

---

## 1. What this subsystem is for

Two jobs that disagree about what "correct" means:

- **Research** wants breadth. Thousands of parameter combinations over years of
  bars, where the answer is a ranking.
- **Admission** wants fidelity. One strategy, one run, where the answer must
  survive a pessimistic model of how an order fills.

Running research on the fidelity engine is too slow. Running admission on the
breadth engine is dishonest — it cannot represent partial fills, rejects or
margin. The subsystem therefore runs both, and the boundary between them is a
hard rule rather than a convenience: **a vectorised result is a candidate, not a
conclusion.** It must be reproduced by an event-driven run before it can be
admitted.

Decisions behind the two engines are in ADR-0009.

---

## 2. Measured starting point

Verified against the working tree on 2026-12-08, not assumed:

| Check | Result |
| --- | --- |
| `HEAD` | `edbbd63 M2 Phase1: M1 technical debt audit register` |
| `git status --porcelain` | empty |
| M2 progress | **Phase 1 only.** TLS/auth, performance baseline, event-bus ADR, integration regression and the acceptance report are all outstanding |
| `grep -r 'sqlite\|duckdb\|parquet'` over `*.rs *.py *.toml *.ts` | **0 implementation hits.** `docs/DATA_SCHEMA.md` is design only |
| `grep -r -i backtest` over `*.rs *.py` | **0 hits.** No backtest code exists |
| `crates/engine/src/` | `config.rs`, `error.rs`, `health.rs`, `protocol.rs`, `version.rs` — no order, fill, account or position types |
| `proto/quant/v1/` | `common`, `system`, `events` only. `SystemService` has 6 RPCs |
| Python runtime | gRPC **client only**, no server side |
| Plugin supervisor | not implemented; `docs/PLUGIN_SPEC.md` states it is M5 |
| Toolchain | Python 3.13.5, rustc 1.97.1, Node 24.15.0 |

Consequences: this is greenfield, the only constraints are the existing
layering and the event-bus boundary, and **several phases are blocked on M2
work that has not been done** (§7 and the phase table in §8).

---

## 3. Process topology

```
┌────────────────────────────────────────────────────────────────────┐
│ Web (Vite + React + TS)                                            │
│   gRPC-Web unary / server-stream      WebSocket push               │
└────────────────────┬───────────────────────────┬───────────────────┘
                     │                           │
                     ▼                           ▼
┌────────────────────────────────────────────────────────────────────┐
│ Rust core (engine-server) — control plane, risk gate, journal      │
│   EngineApp · EventBus · WS push · gRPC-Web                        │
│   + BacktestUseCases: orchestration, authorisation, state, audit.  │
│     Performs no numeric computation.                               │
└────────────────────┬───────────────────────────────────────────────┘
                     │ gRPC (protobuf is the single source of truth)
                     ▼
┌────────────────────────────────────────────────────────────────────┐
│ Python runtime — orchestration                                     │
│   RunOrchestrator   accepts SubmitRun, cancel, deadline            │
│   WorkerSupervisor  spawns/kills workers, enforces quotas          │
│   RunStore          SQLite: run / order / fill / audit             │
│   ArtifactStore     Parquet: equity / trades / ambiguity / metrics │
└───┬──────────────────┬──────────────────┬──────────────────────────┘
    │ separate process │ separate process │ separate process
    ▼                  ▼                  ▼
┌─────────────┐ ┌──────────────────┐ ┌──────────────────┐
│ Vectorised  │ │ Event-driven     │ │ Research worker  │
│ worker      │ │ worker           │ │ stress/tail-risk │
│ vectorbt    │ │ NautilusTrader 2 │ │ scipy/statsmodels│
└─────────────┘ └──────────────────┘ └──────────────────┘
```

### 3.1 The four rules

1. **No engine code in Rust.** `crates/*` gains no dependency on `vectorbt`,
   `nautilus*` or `numpy`. Rust orchestrates, authorises, records; it does not
   compute returns.
2. **Workers are OS processes, and nothing crosses a boundary as pickle.** Job
   descriptions and progress are JSON on stdio; bulk data is Parquet referenced
   by path. Rationale and enforcement in ADR-0010.
3. **Two-stage validation is not skippable.** Vectorised → candidate pool →
   event-driven reproduction → admission. No path bypasses stage two.
4. **NautilusTrader's catalogue is an input format, not the system of record.**
   The subsystem writes its own canonical Parquet artefacts. Upstream already
   broke order-event compatibility between v1 and v2; depending on their schema
   would make our history unreadable by their next release.

### 3.2 Message routing

The event bus is in-process with a 1024-capacity broadcast channel
(`BUS_CAPACITY`, `crates/engine-api/src/events.rs:25`). It carries control-plane
traffic, not data. That constraint decides routing:

| Traffic | Carrier | Why |
| --- | --- | --- |
| Submit / query / cancel | gRPC unary | Small, needs authorisation and an audit record |
| Run progress | gRPC server streaming | High-frequency, one-way, would flood a 1024-slot bus |
| Run state changes | WebSocket `CHANNEL_SYSTEM` | Reuses the accepted channel; **`events.proto` is not modified** |
| Bars, equity curves, trades | Parquet file + URI + hash | Sizes in §3.3 |
| Parent ↔ child process | stdio, newline-delimited JSON | ADR-0010 |

### 3.3 The size boundary, quantified

| Payload | Typical size |
| --- | --- |
| 1 year of 1-minute bars, one symbol | ~1.5 MB |
| 10 years of ticks, one symbol | ~2 GB |
| Equity curve, 100k points | ~1.2 MB |
| Trade list, 10k fills | ~0.5 MB |
| Progress event | ~120 B |
| State change | ~200 B |

**Rule: anything above 4 KB is a file reference, never a message body.** The
protobuf message that crosses the wire carries a URI, a SHA-256, a row count and
a byte count — not the rows.

---

## 4. Layering

Reuses the three-layer split the platform already enforces.

| Layer | Backtest responsibility | Must not contain |
| --- | --- | --- |
| `crates/engine` | Nothing. No backtest types. | Any engine, numpy or storage type |
| `crates/engine-api` | `BacktestUseCases` — submit, cancel, state machine, authorisation | Numeric computation, Parquet IO |
| `crates/engine-server` | gRPC adapter for `BacktestService`, conversion, status mapping | Business rules |
| Python runtime | Orchestration and supervision | Engine implementation reachable from other modules |
| Worker | One engine, one job | Any knowledge of the platform's other subsystems |

The Rust side is genuinely thin: it validates a request, checks the caller may
run it, records the decision, hands the job to the Python runtime and tracks
state. If a change makes `crates/engine` aware of what a Sharpe ratio is, the
layering has been broken.

---

## 5. Data flow of one run

```
1. Client      SubmitRun(spec) ──gRPC──▶ Rust core
2. Rust        authorise → insert run row (state=queued) → audit
3. Rust        ──gRPC──▶ Python runtime: start job
4. Runtime     write spec.json → spawn worker with the path as argv
5. Worker      read spec → load Parquet bars → run engine
6. Worker      stdout: {"ev":"progress",...} at most 10/s
7. Worker      write staging/{run_id}/ → atomic rename to artifacts/{run_id}/
8. Worker      stdout: {"ev":"done",...} → exit 0
9. Runtime     verify manifest hashes → update run row (state=succeeded)
10. Client     GetRun → artefact URIs and the summary scalars
```

Steps 2 and 9 are the only points where the database changes state, and both are
transitions rather than incremental writes. A run whose worker died between them
is `failed` with a preserved staging directory, never `succeeded` with partial
output.

---

## 6. What this subsystem deliberately does not do

- **No live trading.** No order is ever sent anywhere. The worker has no broker
  credentials and no path to the MT5 connector.
- **No storage implementation in M3's planning.** SQLite, Parquet and DuckDB
  arrive in phase 3 as an explicit dependency on M2-era work, not as something
  this plan assumes exists.
- **No plugin supervisor.** `WorkerSupervisor` here is a local process manager,
  not the M5 plugin lifecycle. The naming is deliberately different so the two
  do not get conflated later.
- **No remote execution.** The stdio contract is local-only. The job spec and
  artefact formats happen to be portable, but nothing claims distributed runs.
- **No sub-bar modelling.** Bar precision is the stated scope. Tick-level path
  resolution would change what the ambiguity modes mean and needs its own ADR.

---

## 7. Conflicts with the current codebase

Three of these block reproducible backtesting. They came out of reading the
existing tree, not from opinion, and each is fixed in a named phase rather than
"later".

### 7.1 C-1 — `bus` lag is reported as `UpToDate` (correctness defect)

`crates/engine-server/src/ws/pump.rs:44-49` treats `BusError::Lagged` as a warning
and continues. `journal.replay_after()` decides freshness purely by
`resume_after == last_sequence` (`crates/engine-server/src/ws/hub.rs:207-209`), and
`evicted_before` tracks only ring eviction (`hub.rs:214`).

So when the broadcast bus drops frames, the sequence space acquires a hole while
`last_sequence` does not move. A client resuming to that position is told "you are
current" and permanently misses those frames.

**Why it matters for backtesting specifically:** the same sequence/epoch authority
is what a backtest worker would have to join if progress were ever routed through
the bus. It is not (progress goes over gRPC streaming), which is why this is a
M2 defect rather than a blocker — but it must be fixed before anything else
depends on the journal being complete.

**Fix (small):** on `Lagged`, advance `evicted_before = last_sequence` (or set a
dirty flag checked before replay). Plus a test in `journal_contract.rs`, which
currently does not cover this.

**Owner:** M2, before the backtest phases start.

### 7.2 C-2 — no time authority, so no reproducible replay

There is no `Clock` trait anywhere in the workspace. Production code reads the
ambient clock in six places: `crates/engine-api/src/context.rs:136` (uptime) and
`:148` (audit timestamp), `crates/engine-api/src/usecases/mod.rs:106` (latency),
`crates/engine-server/src/grpc/service.rs:452` (request timestamp), and
`crates/engine-server/src/ws/session.rs:136,137,145,166,170,251` (ping/idle).
Epoch construction is no longer one of them: ADR-0017 switched the epoch to an
operating-system random source.

Test files also read `Instant::now()`, which is correct and out of scope — a test
waiting on a condition should use real time.

**Consequence:** a run replayed tomorrow cannot reproduce the timestamps it
produced today, because several of them are "now". This directly violates the
determinism requirement in `VALIDATION_GATE_SPEC.md` G0 and the `RunSpec`
reproducibility contract in `BACKTEST_DOMAIN_MODEL.md` §3.6.

**This is the item most likely to be underestimated.** It looks like a
five-line refactor and is actually the precondition for the entire validation
story. A backtest whose audit timestamps come from the wall clock cannot be
compared to itself.

**Fix:** introduce an injectable `Clock` in `engine-api` (a trait with a system
implementation and a fixed/replay implementation), thread it through the six call
sites. To be recorded as **ADR-0012 (injectable clock and time authority)** in the
M2 series — ADR-0009 is already taken by the backtest engine selection, and the
event-bus half of this backlog became ADR-0008.

**Owner:** M2, and it must land before phase 4.

*(The concurrent audit reached the same conclusion independently — see ADR-0012,
which supersedes the rough site list quoted in the original report with the
verified one above.)*

### 7.3 C-3 — `EngineEvent` is a closed enum serving three masters

`crates/engine-api/src/events.rs:29-36` defines `EngineEvent` as
`Log | Health | Lifecycle`. It simultaneously acts as (a) the domain event, (b) the
push-filter discriminator via an exhaustive match in
`crates/engine-server/src/ws/channels.rs:57-63`, and (c) the source of WS frames in
`crates/engine-server/src/ws/session.rs:497-531`.

Adding a `Market` or `Order` variant therefore requires edits in three crates, and
the exhaustive match means the compiler will not tell you which one you forgot
until it fails to build in the third.

**For backtesting this is currently a non-issue** — backtest progress travels over
gRPC server streaming, not the event bus, precisely to avoid this coupling. But it
is the reason a `backtest.progress` event must **not** be added to `EngineEvent`
as a convenience.

**Fix (deferred):** an `EventKind` → channel mapping table, or an internal
envelope, decoupling the domain enum from transport classification. Do not build
this in M2; record it as debt for the phase that first needs a new cross-process
event class.

### 7.4 Documentation drift found while auditing

| Location | Claim | Reality |
| --- | --- | --- |
| `crates/engine/src/lib.rs:10-18` | layering diagram server→engine→proto | engine has no proto dependency; `engine-api` is missing entirely |
| `config/dev.toml:40`, `crates/engine/src/config.rs:116` | a risk layer reviews every order | no risk code exists |
| `crates/engine-api/src/events.rs:61` | lifecycle phases `starting\|ready\|stopping` | `main.rs` emits `starting\|running\|stopping\|stopped` |
| `crates/engine-server/src/ws/session.rs:310` | WS handshake compares major only | domain `ProtocolRevision::check` requires `minor <=` (`crates/engine/src/error.rs:115-126`) |

The fourth is the only one with behavioural impact: two components apply two
different compatibility rules, so a Python client and a Web client can disagree
about whether the same server accepts them. Fixed in M2 alongside the protocol
compatibility work.

The first three are comment corrections and are cheap; they are listed because a
wrong diagram in `lib.rs` is read by every new contributor before any document.

---

## 8. Phase plan

Eleven phases, matching the task book. Each has an entry condition, so no phase
starts on optimism.

| # | Phase | Entry condition | Exit condition |
| --- | --- | --- | --- |
| 0 | Audit and freeze | — | this document set; ADR-0009/0010/0011 accepted |
| 1 | Finish M2 | C-1, C-2 fixed | M2 acceptance report |
| 2 | Domain model | phase 1 | `domain/` types + 10 invariants as tests |
| 3 | Bar data layer | phase 2 | loader, alignment, ambiguity recording |
| 4 | Vectorised engine | phase 3 | vectorbt worker runs a spec end to end |
| 5 | Event engine | phase 4 | NautilusTrader worker runs the same spec |
| 6 | Fill simulation | phase 5 | A–E ambiguity cases + execution tests green |
| 7 | Stress suite | phase 6 | 8 classes + composite |
| 8 | Tail risk | phase 7 | VaR/ES/EVT/MC + no-feedback assertion |
| 9 | Validation gate | phase 8 | G0–G6 with anti-gaming tests |
| 10 | Performance acceptance | phase 9 | baseline recorded in `docs/performance/` |

The dependency chain is strict: each phase's exit condition is the next phase's
entry condition. Phase 4 before phase 5 is deliberate — the vectorised engine is
cheap and finds spec problems before the expensive engine is built on them.

---

## 9. Unresolved decisions

Titled "decisions still open" rather than "risks", because they need a person, not
a mitigation.

| # | Decision | Needed by | Default if unresolved |
| --- | --- | --- | --- |
| D-1 | v1.231.0 now, or wait for v2 GA | phase 5 | v1.231.0 pinned (ADR-0009) |
| D-2 | whether a NT fork is acceptable if `BacktestEngine` lacks hooks (LGPL implications) | phase 5 | no fork; drop the statistic |
| D-3 | where historical data actually comes from (M2 has no data layer) | phase 3 | blocks phase 3 |
| D-4 | `adv` column: computed or supplied | phase 6 | `impact` slippage unavailable |
| D-5 | swap triple-day convention per instrument | phase 6 | Wednesday |
| D-6 | ruin threshold 0.5 vs 0.3 | phase 9 | 0.5 |
| D-7 | cross-symbol stress (class 5) needs a symbol universe | phase 7 | class 5 not applicable |
| D-8 | whether DuckDB is introduced at all, or Polars suffices | phase 3 | Polars only |

D-3 is the blocking one. No bar data layer exists in the repository, and phases
3–9 all consume it. It is listed first in the phase plan for that reason.

---

## 10. What was verified vs assumed

For the reader deciding how much to trust this plan.

**Verified by reading the repository:** the measured starting point (§2), every
conflict in §7, the layering in §4, the size estimates in §3.3 (arithmetic over
stated row counts), the message routing table (§3.2).

**Verified against upstream metadata:** every version and licence in
`TECH_SELECTION.md` §1, the NautilusTrader constraints in §2 of that document, the
Commons Clause text, the Python version ranges.

**Assumed, not verified:** that `nautilus_trader` installs cleanly on this Windows
machine (the wheel exists; no install was attempted), that numba compiles on
Python 3.13, that a 10-year event-driven run completes in a workable time, that
the 2 GB tick estimate holds in memory. These are `U-4`, `U-7`, `U-5` and `U-7` in
`TECH_SELECTION.md` §8.

No code was written and no dependency was installed to produce this plan. That is
the constraint it was written under, and it is why §10 exists.
