# Strategy Engine — Architecture

- Status: **design only. Nothing here is implemented, and no part of it is
  reachable from the running server.**
- Date: 2026-12-08
- Stage: written at M2. Implementation is gated on M2 acceptance (§11).
- Decisions assumed fixed (given, not re-litigated here): Hybrid composer
  (Independent + Weighted + Conditional), Hybrid regime (rule-based + ML),
  Shadow-mode adaptation, first output is a **Trade Intent**,
  general-purpose quant platform, MT5 account scope, local deployment.

This document answers three questions and refuses to answer a fourth.

* Where does the strategy engine sit in the platform that already exists?
* What does it own, and what may it never touch?
* What already exists that it must reuse, and what does it have to invent?
* *(Refused)* How is any of it built before M2 is accepted? — see §11.

---

## 1. Position in the platform

The platform already has a settled shape. The strategy engine is inserted, not
retrofitted.

```
                        ┌──────────────────────────────┐
                        │  Browser (Vite + React)      │
                        │  gRPC-Web :50051 · WS :50052 │
                        └──────────────┬───────────────┘
                                       │
                        ┌──────────────▼───────────────┐
                        │  Rust core (quant-engine)    │
                        │  engine-server → engine-api  │
                        │              → engine        │
                        └──────────────┬───────────────┘
                                       │ gRPC
                        ┌──────────────▼───────────────┐
                        │  Python runtime (client)     │
                        └──────────────────────────────┘

     ─────────────── what the strategy engine adds ───────────────

   ┌──────────────┐   Signal    ┌──────────────┐  TradeIntent  ┌────────────┐
   │  Strategy    │────────────▶│   Composer   │──────────────▶│    Risk    │
   │  instances   │             │  (Hybrid)    │               │  Gateway   │
   └──────┬───────┘             └──────▲───────┘               └─────┬──────┘
          │                            │                             │
          │ reads                      │ RegimeState                 │ OrderIntent
   ┌──────▼───────┐             ┌──────┴───────┐               ┌─────▼──────┐
   │ Position     │             │   Regime     │               │ Execution  │
   │ Manager      │             │  (Hybrid)    │               │  Engine    │
   └──────────────┘             └──────────────┘               └─────┬──────┘
                                                                    │
                                                              ┌─────▼──────┐
                                                              │ MT5 Adapter│
                                                              └────────────┘
```

Three properties of that diagram are load-bearing:

1. **The strategy engine emits `TradeIntent`, and nothing else leaves it.** An
   intent is a *proposal with a target position*. It is not an order, it does
   not name a broker, and it carries no account id.
2. **The Risk Gateway is the only path from intent to order.** No strategy, no
   composer, no regime classifier may construct an `OrderIntent`. The arrow
   from Composer to Risk Gateway is drawn as a *single* arrow on purpose: there
   is exactly one edge, so there is exactly one place to audit.
3. **Execution Engine is the sole owner of MT5.** The strategy engine never
   holds an MT5 handle, never imports the connector, and cannot be configured
   into doing so (enforced by a crate-boundary test, §4.3).

---

## 2. What the engine owns

| Concern | Owner | Strategy engine's relationship |
| --- | --- | --- |
| Market data | Data Center (M4) | Reads. Never writes, never fetches directly from a venue |
| Bars, ticks, snapshots | Parquet store (M4) | Reads immutable history |
| Backtest execution | Backtest worker (post-M2) | Submits `RunSpec`, reads `RunResult` |
| Order lifecycle | Execution Engine | Never touches. Observes `OrderStatus` |
| Account state | Execution Engine / MT5 Adapter | Reads a read-only projection |
| Risk limits | Risk Gateway | Cannot read the limit table, only the verdict |
| Plugin lifecycle | Plugin supervisor (M5) | Gets `READY`/`DEGRADED` notifications |
| Strategy selection & sizing | **Strategy Engine** | Owns |
| Regime classification | **Strategy Engine** | Owns |
| Shadow evaluation | **Strategy Engine** | Owns |
| Position target | **Strategy Engine** | Owns the *target*; Execution owns the *actual* |

The split on positions is the one that causes the most confusion, so it is
stated plainly: **the strategy engine decides where it wants to be; the
execution engine decides what actually happened.** A target position is a wish.
An actual position is a fact. `Position Manager` (§POSITION_SPEC) reconciles
the two and never assumes the wish was granted.

---

## 3. The intent pipeline

The pipeline is four hops. Each hop is a distinct type, and the type boundary is
where authority is transferred.

```
 Signal ──▶ TradeIntent ──▶ OrderIntent ──▶ Fill
   │            │                │             │
   │            │                │             └─ produced by Execution Engine
   │            │                └─ produced by Risk Gateway (the only producer)
   │            └─ produced by Composer      ── carries size, venue-eligible
   └─ produced by a strategy   ── carries direction + conviction, no size
```

| Hop | Type | Author | May carry size? | Reaches MT5? |
| --- | --- | --- | --- | --- |
| 1 | `StrategySignal` | one strategy instance | **No** | No |
| 2 | `TradeIntent` | Composer | Yes — as a *target position* | No |
| 3 | `OrderIntent` | Risk Gateway | Yes — as a *delta quantity* | Yes |
| 4 | `Fill` | Execution Engine | — | Yes |

Two rules follow from the table and are not negotiable:

* **A signal cannot carry a quantity.** A strategy that thinks "long" says
  `direction=LONG, conviction=0.7`. It does not say "buy 2 lots". Sizing is a
  composition decision, made once, in one place — otherwise two strategies each
  sizing independently is just an unbounded position with extra steps.
* **An intent carries a target, not a delta.** `target_position` is absolute.
  The delta is derived at the moment an order is built. This is what makes a
  partially-filled or rejected prior intent safe to retry: the next intent is
  recomputed from the observed position, not accumulated.

Hop 2 → hop 3 is where the Risk Gateway lives, and this design deliberately
does **not** specify its internals — see conflict C-2 in §6.

---

## 4. Layering and crate placement

### 4.1 Where each piece lives

The existing rule is `engine-server → engine-api → engine`, with `engine` pure
and `engine-api` transport-free. The strategy engine obeys it.

| Piece | Crate / process | Why there |
| --- | --- | --- |
| `StrategySignal`, `TradeIntent`, `RegimeState`, `PositionTarget` | `quant-engine` | Pure domain types, no I/O, no async |
| Regime rule classifier | `quant-engine` | Deterministic arithmetic over supplied features |
| Composer | `quant-engine` | Pure function: signals + regime + weights → intents |
| Position Manager (target reconciliation) | `quant-engine` | Pure arithmetic; the *actual* is injected |
| `StrategyUseCases` | `engine-api` | Orchestration, lifecycle, plugin handoff |
| `StrategyService` (gRPC) | `engine-server` | Adapter only: decode → call use case → encode |
| Strategy *implementations* | plugin processes (Python) | M5 process isolation; never linked |
| ML regime model | plugin process (`kind=model`) | Weights are untrusted input; keep them out of the core |
| Shadow evaluation runs | Backtest worker | Reuses the run infrastructure, not a second one |

The last two rows are the reason this design reuses the plugin supervisor
instead of inventing a strategy loader: `docs/PLUGIN_SPEC.md` §2 already
reserves `kind = "strategy"` for M6, and `kind = "model"` for M6. Both slots are
already specified. Filling them is an implementation task, not a design task.

### 4.2 The one new crate

`quant-strategy` is **not** proposed. The composer, regime rules and position
reconciliation are a few hundred lines of arithmetic that belong beside
`health.rs` and `protocol.rs` in `quant-engine`. A separate crate would create a
second place for domain types to live and a new edge in an acyclic graph that
currently has three nodes. The graph stays three nodes.

### 4.3 Enforced boundaries

Four architecture tests, in the style of the existing
`execution.py`-does-not-import-`account.py` assertion:

| Test | Asserts |
| --- | --- |
| `engine` does not depend on the strategy plugin SDK | No `use quant_plugin_sdk` in `crates/engine` |
| Composer does not construct `OrderIntent` | `OrderIntent` is not in `quant-engine` at all |
| No crate outside the connector names MT5 | `grep -ri "mt5" crates/engine crates/engine-api` returns only comments |
| Strategy SDK exposure surface | The SDK exposes signals, not account or order handles |

The fourth is the important one: a strategy plugin that cannot *name* an order
cannot place one, regardless of what it tries.

---

## 5. Reuse, extend, or invent

The task book assumed eleven model interfaces exist and must be reused. They do
not exist (see §6, C-1). This table is therefore the honest version: what the
platform actually has, and what the strategy engine does with it.

### 5.1 Reused as-is — no change required

| Existing asset | Location | Used for |
| --- | --- | --- |
| `EventBus` / `EngineEvent` | `crates/engine-api/src/events.rs` | Strategy status fan-out |
| `RequestContext` (request id, deadline, log prefix) | `crates/engine-api/src/context.rs` | Every strategy RPC |
| `ErrorCode` taxonomy (§9 values, incl. `RISK_REJECTED=6`) | `proto/quant/v1/common.proto:47` | Intent rejection reasons |
| `Version` / `ProtocolVersion` negotiation | `proto/quant/v1/common.proto` | Strategy protocol handshake |
| Plugin manifest + lifecycle state machine | `docs/PLUGIN_SPEC.md` §3–§4 | Strategy plugin loading |
| `HealthSnapshot` component aggregation | `crates/engine/src/health.rs` | Strategy health reporting |
| `RunSpec` / `RunResult` / `ArtifactRef` | `docs/backtest/BACKTEST_DOMAIN_MODEL.md` §3.6–3.7 | Shadow evaluation |
| `OrderIntent` / `Fill` / `Account` / `Position` five-layer model | `docs/backtest/BACKTEST_DOMAIN_MODEL.md` §2–§3 | Downstream of the intent |
| `ExecutionConfig` (spread/slippage/commission/margin/swap) | `docs/backtest/EXECUTION_MODEL_SPEC.md` §7 | Cost realism in shadow runs |
| Validation gates G0–G5 | `docs/backtest/VALIDATION_GATE_SPEC.md` | Shadow promotion gate |
| Injectable clock (ADR-0012) | `docs/adr/0012-injectable-clock.md` | Every timestamp in this design |
| Deadline policy (ADR-0006) | `docs/adr/0006-unified-deadline-policy.md` | Intent expiry |
| `synthetic` labelling | `docs/DATA_SCHEMA.md` §3.4 | Rejects synthetic data in admission |

### 5.2 Exists, needs extension

| Asset | Extension | Compatible? |
| --- | --- | --- |
| `EngineEvent` enum (3 variants) | Add `Strategy(StrategyEvent)` | Additive; exhaustive `match` sites must be updated (2 known) |
| `Channel` enum (5 values) | Add `STRATEGY = 6` | Additive; unknown values already tolerated by clients |
| `SystemService` | Add `StrategyService` as a sibling | Additive; new proto package `quant.v1.strategy` |
| SQLite schema | Add `strategy`, `strategy_instance`, `regime_observation`, `trade_intent`, `shadow_run` | Additive tables |
| `PLUGIN_SPEC.md` §2 kind table | `strategy` gains a concrete permission profile | Additive |
| `audit_log.action` vocabulary | Add `intent.emit`, `intent.reject`, `shadow.promote` | Additive |
| `docs/ARCHITECTURE.md` §10 decision table | Register ADR-0013…0016 | Documentation |

### 5.3 Does not exist — must be created

| Thing | Why it is genuinely new |
| --- | --- |
| `StrategySignal` | No signal type anywhere in the repo |
| `TradeIntent` | No intent type; `OrderIntent` is downstream and different |
| `RegimeState` | No regime concept |
| Composer | No composition logic |
| `PositionTarget` (desired vs actual) | Backtest has `Position` (actual only) |
| Strategy registry | `plugin_registry` covers *installing*, not *activating with parameters* |
| Shadow run orchestration | Backtest runs exist as a spec, not as shadow-vs-baseline comparison |
| `ITradeIntentSink` (gateway boundary) | The Risk Gateway has no contract at all (C-2) |

### 5.4 The eleven interfaces

`IBacktestEngine`, `IExecutionModel`, `IFillModel`, `ISlippageModel`,
`ISpreadModel`, `IFeeModel`, `ILatencyModel`, `IMarginModel`,
`IStressScenario`, `ITailRiskModel`, `IRiskAnalyzer`.

None of these exist in code. They are the section headings of
`docs/backtest/EXECUTION_MODEL_SPEC.md`, `STRESS_SCENARIO_SPEC.md`,
`TAIL_RISK_SPEC.md` and `VALIDATION_GATE_SPEC.md` promoted to names. This design
**keeps the names** and gives each one a real signature and an owner
(`docs/strategy/STRATEGY_API.md` §4), because the names are already in the
planning vocabulary and renaming them would create a fourth dialect. What it
does *not* do is claim they are already reusable.

Critically: **the strategy engine implements none of them.** They are backtest
and risk contracts. The strategy engine *calls* them, through the backtest
worker, when it runs a shadow evaluation. That is the whole relationship, and
it is why "no reinvention" survives: there is one implementation of a fill
model in the platform, and the strategy engine is a consumer.

---

## 6. Conflicts found, and rulings

The audit found ten. Each is stated with the ruling that was applied, and each
ruling preserves every top-level decision given in the task book.

| # | Conflict | Severity | Ruling |
| --- | --- | --- | --- |
| C-1 | The eleven interfaces exist nowhere — not in `crates/`, not in `docs/` (0 matches, 33 files scanned) | **Blocker** | Names preserved, signatures defined in `STRATEGY_API.md` §4, owners assigned. No claim of reuse is made. |
| C-2 | **Risk Gateway is undocumented and unimplemented.** `grep "risk gateway" docs/` → 0 matches. It exists only as a name in task documents and as an unused `RISK_REJECTED=6` enum value | **High** | Define the *consumer* contract only (`ITradeIntentSink`). The strategy engine **fails closed**: with no sink configured it refuses to emit intents at all. Gateway internals remain out of scope. |
| C-3 | M2 is not accepted: TLS (D-01), performance baseline (D-03), integration regression and the M2 acceptance report are outstanding | **High** | No implementation. This whole directory is planning. `IMPLEMENTATION_PLAN.md` §1 gates every task on M2 acceptance. |
| C-4 | Money is `REAL` in `docs/DATA_SCHEMA.md` §2.4–2.5 but `Decimal` in `BACKTEST_DOMAIN_MODEL.md` §3.1 | **Medium** | New strategy tables use canonical decimal `TEXT`. Legacy `order`/`fill` keep `REAL` and are flagged as debt to migrate before any live path (§DATA_CONTRACTS 6.2). Not changed unilaterally. |
| C-5 | `EngineEvent` has 3 variants and `Channel` has 5 values; neither can express strategy state | **Medium** | Additive extension: `EngineEvent::Strategy`, `Channel::STRATEGY = 6`. Post-M2 work item, not an M2 change. |
| C-6 | Lifecycle vocabulary drift: `events.rs:61` documents `starting｜ready｜stopping`; `main.rs` emits `starting｜running｜stopping｜stopped` | **Medium** | Strategy states are a **separate** enum (`DEFINED｜WARMING｜ACTIVE｜SHADOW｜SUSPENDED｜FAULTED`), not overloaded onto lifecycle phases. Drift flagged for M2 cleanup, not fixed here. |
| C-7 | `PROTOCOL_VERSION` drift: `client.py:39` minor=0, `models.py` default minor=1 | **Low** | Strategy protocol pins to whatever M2 accepts; the drift is a prerequisite item (§11). |
| C-8 | No persistence for strategy state: `run` table has `strategy_id`/`strategy_version` but no strategy, regime or intent tables | **Medium** | Five additive tables, designed in `DATA_CONTRACTS.md` §6. No engine change. |
| C-9 | **Prediction Engine has no contract whatsoever** — it is "independent" but undefined | **Medium** | One boundary type: `PredictionView` is *read-only input* to regime classification. Predictions can influence regime, never direction. A prediction can never become an intent (design rule, enforced by type). |
| C-10 | The task book lists `IRiskAnalyzer` beside the eight backtest models, but pre-trade gating and post-hoc risk *analytics* are different concerns with different owners | **Medium** | Split: `IRiskAnalyzer` = post-hoc analytics (read-only, `engine-api`); Risk Gateway = pre-trade gate (`ITradeIntentSink`). Both retained; neither is the other. |

### Ruling on C-1 in one sentence

The instruction "do not reinvent the wheel" is kept, because the platform has
exactly one fill model, one execution model and one backtest engine *as
specifications*, and this design consumes those specifications rather than
writing parallel ones. What is corrected is the belief that they already exist
as code.

### Ruling on C-2 in one sentence

A constraint that is not enforced is a comment, so the strategy engine makes the
absence of the gateway a hard failure rather than a silent fallback.

---

## 7. Non-goals for V1

Explicitly out of scope, so that later scope creep is visible:

* **No order placement.** The engine has no code path that constructs an
  `OrderIntent`, in any build, under any flag.
* **No MT5 import.** Not in `crates/engine`, not in `crates/engine-api`, not in
  the strategy SDK.
* **No ML model training.** The engine *consumes* a regime classifier. Training
  is a research activity outside the runtime.
* **No second backtest engine.** Shadow runs go through the existing worker.
* **No LEAN.** Not until the adapter work specified in
  `docs/LEAN_INTEGRATION_PREREQUISITES.md` is done.
* **No live promotion automation.** Shadow → baseline promotion is an operator
  action with an audit record, never an automatic decision.
* **No portfolio-level optimisation** (mean-variance, Kelly across symbols).
  V1 sizes per signal, caps per symbol, caps gross. That is all.
* **No multi-account.** One MT5 account, as given.

---

## 8. Module dependency graph

```
                    ┌───────────────────────────────────┐
                    │        quant-engine-server        │
                    │   StrategyService (gRPC adapter)  │
                    └───────────────┬───────────────────┘
                                    │
                    ┌───────────────▼───────────────────┐
                    │          quant-engine-api         │
                    │  StrategyUseCases                 │
                    │  ├─ registry / lifecycle          │
                    │  ├─ RegimeService                 │
                    │  ├─ ComposerService               │
                    │  ├─ PositionManager               │
                    │  ├─ ShadowService                 │
                    │  └─ ITradeIntentSink  ◀── boundary │
                    └───────────────┬───────────────────┘
                                    │
                    ┌───────────────▼───────────────────┐
                    │            quant-engine           │
                    │  signal.rs  intent.rs  regime.rs  │
                    │  composer.rs  position.rs  error.rs│
                    └───────────────────────────────────┘

   Separate processes, no link edges:
     strategy plugin ──gRPC──▶ StrategyService
     backtest worker ──stdio─▶ Python runtime ──gRPC──▶ Rust core
     MT5 adapter     ──gRPC──▶ (M3, not through the strategy engine)
```

No cycles. The strategy engine has **one** outbound boundary
(`ITradeIntentSink`) and **no** inbound authority: it can be called, it cannot
call into execution.

---

## 9. Event flow

```
                 ┌───────────── market data (M4) ─────────────┐
                 │  BarClose / Tick                           │
                 ▼                                            │
     ┌───────────────────────┐                                │
     │  RegimeService        │  Rule classifier + Model plugin│
     │  → RegimeState        │  (disagreement recorded)       │
     └──────────┬────────────┘                                │
                │ RegimeState (cached, TTL-bound)             │
                ▼                                             │
     ┌───────────────────────┐                                │
     │  Active strategies    │  each emits 0..n Signal        │
     └──────────┬────────────┘                                │
                │ StrategySignal (no size)                    │
                ▼                                             │
     ┌───────────────────────┐                                │
     │  Composer (Hybrid)    │  gate → weight → net          │
     └──────────┬────────────┘                                │
                │ TradeIntent (target position)               │
                ▼                                             │
     ┌───────────────────────┐                                │
     │  PositionManager      │  target vs actual → delta      │
     └──────────┬────────────┘                                │
                │ TradeIntent (final, idempotency key)         │
                ▼                                             │
     ┌───────────────────────┐                                │
     │  ITradeIntentSink     │  ── fail closed if absent ──   │
     │  (Risk Gateway edge)  │                                │
     └──────────┬────────────┘                                │
                │ verdict                                     │
                ▼                                             │
        ACCEPTED → Execution Engine (outside this subsystem)  │
        REJECTED → IntentRejected event + audit               │
                                                              │
   Every box above publishes to EventBus ───────────────────▶ │
   Channel::STRATEGY, Channel::SYSTEM                         │
```

The feedback loop that is **absent** is as important as the ones present:
rejections do not flow back into the composer as a signal to "try harder". A
rejected intent is recorded and dropped. Retrying a rejected intent with the
same inputs is a bug, and the idempotency key makes it detectable.

---

## 10. Data relationships

```
 strategy (1) ──── (n) strategy_instance
      │                    │
      │                    │ emits
      │                    ▼
      │              strategy_signal  ──┐
      │                                │ composed into
      │                    ┌───────────▼─────────┐
      │                    │    trade_intent     │
      │                    └───────────┬─────────┘
      │                                │ produces (Risk Gateway, outside)
      │                                ▼
      │                          order  ──▶  fill        ◀── existing schema
      │
      └──── (n) shadow_run ──── (1) baseline run_id
                    │
                    └── verdict: PROMOTE | HOLD | REJECT

 regime_observation (standalone, append-only, keyed by (symbol, at, classifier))
```

`trade_intent` is the audit spine: it records what the strategy engine *asked
for*, with the exact `policy_hash` that produced it. Any order in the `order`
table can be traced back to the intent that caused it, and from there to the
signals and regime that produced the intent. That chain is what makes "why did
the system go long at 03:14" answerable — which is the same question
`PLUGIN_SPEC.md` §7 asks about restarts.

---

## 11. Blocked by

| Blocker | Status | Why it blocks |
| --- | --- | --- |
| M2 acceptance (TLS D-01, perf baseline D-03, integration regression) | **Open** | Task constraint: no new mainline dependency or architecture change before M2 completes |
| Risk Gateway contract (C-2) | **Open** | `ITradeIntentSink` has no counterpart implementation |
| Backtest worker implementation | **Open** | Shadow evaluation has no executor; the spec exists, the process does not |
| Market data (M4) | **Open** | A strategy with no bars is a unit test, not a system |
| Plugin supervisor (M5) | **Open** | Strategy plugins need process isolation to exist |
| `PROTOCOL_VERSION` drift (C-7) | **Low** | Pins the wire version of the strategy protocol |

Consequently the implementation plan (§IMPLEMENTATION_PLAN) interleaves: nothing
in this subsystem can be *finished* before M5, but the domain types, composer
arithmetic and regime rules are testable in isolation long before that — which
is exactly why they are planned first.

---

## 12. Proposed decision records

| ADR | Decision | Rationale |
| --- | --- | --- |
| 0013 | Signals carry no size; only the composer sizes | Sizing in one place is auditable; sizing in N places is not |
| 0014 | `TradeIntent` carries a target position, not a delta | Makes retry safe after partial fills |
| 0015 | Strategy engine fails closed without a risk sink | An unenforceable safety rule is decoration |
| 0016 | Predictions feed regime, never direction | Keeps Prediction Engine independent (given decision) |

These are proposed, not accepted. ADR-0008 is still `Proposed` in the same tree,
and this design does not promote it.

---

## 13. Read next

| Document | Question it answers |
| --- | --- |
| [STRATEGY_API.md](STRATEGY_API.md) | What are the exact signatures? |
| [DATA_CONTRACTS.md](DATA_CONTRACTS.md) | What is on the wire and in the database? |
| [PLUGIN_SPEC.md](PLUGIN_SPEC.md) | How is a strategy packaged? |
| [REGIME_SPEC.md](REGIME_SPEC.md) | How is market state decided? |
| [COMPOSER_SPEC.md](COMPOSER_SPEC.md) | How do many signals become one intent? |
| [SHADOW_SPEC.md](SHADOW_SPEC.md) | How does adaptation stay safe? |
| [POSITION_SPEC.md](POSITION_SPEC.md) | How is target vs actual reconciled? |
| [ACCEPTANCE.md](ACCEPTANCE.md) | What must be true to call it done? |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | In what order, and what gates each step? |
