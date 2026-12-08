# Strategy Engine V1.0 — Design Set

**Status: planning only. Nothing here is implemented, and no part of it is
reachable from the running server.**

This directory is the design for the Strategy Engine. It was produced by an
architecture audit of the existing repository plus a design pass over the
decided V1.0 shape. It contains no code, no proto, no schema and no test — those
are Stage S1 onward (`IMPLEMENTATION_PLAN.md` §2).

---

## 1. The documents

| Document | Answers |
| --- | --- |
| [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md) | Where the engine sits, what it owns, what it must never do, and what conflicts with the current code |
| [STRATEGY_API.md](STRATEGY_API.md) | The Rust types, the traits, the Python SDK surface, and the RPC list |
| [DATA_CONTRACTS.md](DATA_CONTRACTS.md) | Wire format, invariants, error mapping, and the five new tables |
| [PLUGIN_SPEC.md](PLUGIN_SPEC.md) | The `kind = "strategy"` extension to the existing plugin spec: permissions, lifecycle, signals |
| [REGIME_SPEC.md](REGIME_SPEC.md) | The rule classifier, the ML boundary, and how disagreement is handled |
| [COMPOSER_SPEC.md](COMPOSER_SPEC.md) | Conditional gate → independent normalisation → weighted aggregation → sizing → guards, with a worked example |
| [SHADOW_SPEC.md](SHADOW_SPEC.md) | What a candidate is, what it may not touch, how it is evaluated and promoted |
| [POSITION_SPEC.md](POSITION_SPEC.md) | The position projection, reconciliation, and the four drift classes |
| [ACCEPTANCE.md](ACCEPTANCE.md) | Every claim, the test that enforces it, and what would fail |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Stage order S0–S10, dependency graph, effort, risk |

---

## 2. The eight answers

### 2.1 Can the existing architecture carry the Strategy Engine?

**Yes, without architectural change.**

| Requirement | Existing support |
| --- | --- |
| Transport-agnostic domain | `quant-engine` has no transport dependency; a strategy module fits beside `health`/`version` |
| A single intent → order path | The Risk Gateway is already documented as the only path; nothing to re-route |
| Plugin isolation | `PLUGIN_SPEC.md` already defines process-per-plugin with a manifest and lifecycle |
| Event fan-out | `EngineEvent` + channel enum, with room for `CHANNEL_STRATEGY = 6` |
| Audit | Existing audit conventions extend with six new actions |
| Multi-process health | `HealthSnapshot.components` is already a map of reporting components |

The repository currently contains **zero trading-domain types** — no order, no
position, no strategy, no risk. That is the good news: there is nothing to
refactor, only something to add.

### 2.2 Which interfaces need extending?

Seven, all additive:

| Interface | Extension | Risk |
| --- | --- | --- |
| `IBacktestEngine` | Accept a `StrategyRef` instead of an inline config | Low — `StrategyRef` is currently referenced but never defined (`BACKTEST_DOMAIN_MODEL.md:170`) |
| `IExecutionModel` | Nothing structural; strategy supplies `ExecutionConfig` | None |
| `IRiskAnalyzer` | Consume `TradeIntent` as an input type | Low |
| `PluginManifest` | `[plugin.strategy]` table | Low — unknown keys are already a load error, so the table must be declared |
| `EngineEvent` | `Strategy` variant + `CHANNEL_STRATEGY` | Low — additive enum variant, additive channel |
| `ServerMessage` | Field 13 | Low — 4–12 used, 13 is next |
| `audit` | Six new action names | None |

None require changing an existing signature in a breaking way.

### 2.3 Which interfaces need creating?

Eight are genuinely new:

| New | Why it cannot be reused |
| --- | --- |
| `TradeIntent` | No type carries "what the platform should hold"; `OrderIntent` carries "what to send" |
| `StrategyRegistry` | No registry exists at any layer |
| `ComposerService` | No aggregation of opinions exists |
| `RegimeService` | No regime concept exists |
| `ShadowService` | No parallel evaluation exists |
| `PositionView` / reconciliation | No position projection exists; fills are stored, positions are not derived |
| `Strategy` plugin kind | Existing kinds are `data`, `broker`, `model`, `strategy` — declared but unimplemented |
| `quant.v1.strategy` service | No strategy RPC surface |

### 2.4 What is reused?

Fourteen existing things, unchanged:

bar storage and `Bar.synthetic` marking · `Decimal` money discipline ·
`RequestContext` and deadline handling · ULID ids · audit conventions ·
`PLUGIN_SPEC.md` manifest and lifecycle · redaction on log · the ring-buffer
journal · WebSocket push with epoch resume · gRPC-Web unary + streaming ·
error-code table · `instrument` table · `run` table (`strategy_id`,
`config_hash`, `data_range_*`) · the backtest five-layer model and its
`FillReport` rule.

The last is the most valuable: `BACKTEST_DOMAIN_MODEL.md` §2 already forbids a
fill model from writing to an account balance. The strategy layer adopts the
same discipline rather than inventing one.

### 2.5 Are there architectural conflicts?

**Ten recorded, none blocking, all resolved in design.** The three that would
have blocked:

| Conflict | Resolution |
| --- | --- |
| C-1: event bus is in-process only; a strategy plugin is a separate process | ADR-0008 (already `Proposed`) defines the bus boundary; the strategy spec consumes it rather than duplicating it |
| C-2: Risk Gateway is documented but does not exist | The composer stops at a `TradeIntentSink`; the sink's implementation is the gateway, built in M3+. Until then the sink is absent and composition fails closed |
| C-4: no position projection, so `observed_quantity` has no source | `POSITION_SPEC.md` defines it; `fill` ledger is the source; the `PositionSource` trait allows a test double until MT5 arrives |

The remaining seven (`C-3`, `C-5`…`C-10`) are naming, retention, and
`RISK_REJECTED`-status questions, each with a documented default.

### 2.6 Recommended development order

```
S0 freeze → S1 types → S2 composer ∥ S3 regime ∥ S5 position
                     → S4 shadow → S6 plugin host
                     → S7 persistence → S8 transport → S9 integration → S10 promotion
```

Rationale, in one line: the layer that decides whether to trade is built and
tested before anything can trade.

### 2.7 Acceptance conditions per stage

Summarised from `ACCEPTANCE.md` §3–§4:

| Stage | Gate |
| --- | --- |
| S0 | Design set approved; the five open questions answered |
| S1 | `STRATEGY_API.md` §2 types compile; 5 claim-tests |
| S2 | 10 composer claim-tests including the hand-computed golden example |
| S3 | 8 regime claim-tests; replay equality over a recorded day |
| S4 | 9 shadow claim-tests; isolation verified by deliberately breaking it |
| S5 | 8 position claim-tests; four drift classes exercised |
| S6 | 7 plugin claim-tests; one real plugin end to end |
| S7 | 5 persistence claim-tests; migrations forward and back |
| S8 | 6 transport claim-tests; old-client compatibility |
| S9 | Real-process end-to-end, restart, determinism, shadow isolation, performance floor |
| S10 | Promotion and rollback, both audited |

Every gate is boolean. There is no composite score anywhere in the design, for
the same reason the backtest verification gate is boolean: a score can be tuned
to pass.

### 2.8 Is the platform ready for implementation?

**Not yet — two things are missing, neither of them architectural.**

| Blocker | Why it blocks | Owner |
| --- | --- | --- |
| M2 is incomplete | S7 depends on the storage layer M2 specifies; S8 depends on the protocol surface M2 freezes | M2 remaining phases |
| Five open questions unanswered | They are encoded into `policy_hash` at S1 and are expensive to change afterwards | Operator |

The architecture is ready. The substrate is not, and the questions are not
answered.

---

## 3. What this design set deliberately does not contain

| Absent | Why |
| --- | --- |
| Any implementation | Brief: audit and design only |
| A new crate | The domain has one home; a fourth crate breaks the verified three-node graph |
| A second execution engine | Given decision: the self-built execution engine owns MT5 |
| LEAN integration | M6+; prerequisites listed separately |
| A strategy authoring UI | M7 |
| Online learning | Given decision: shadow mode |
| Predictions as orders | Forbidden; predictions feed regime, never direction |

---

## 4. Open questions for the reviewer

Recorded in `ACCEPTANCE.md` §7 and repeated here because they are the immediate
next action:

| # | Question | Default if unanswered |
| --- | --- | --- |
| Q1 | Is 5 trading days / 200 observations enough for promotion? | Yes (`SHADOW_SPEC.md` §4.1) |
| Q2 | Must a promoted candidate also pass a backtest? | No — shadow alone may promote (`SHADOW_SPEC.md` §6.1) |
| Q3 | Does `RISK_REJECTED` need its own gRPC status? | No — maps to `FailedPrecondition` (`DATA_CONTRACTS.md` §5) |
| Q4 | Per-symbol exposure cap required in V1? | Yes, configurable (`COMPOSER_SPEC.md` §5.1) |
| Q5 | Regime `Unknown` override scope? | Per instance (`REGIME_SPEC.md` §6) |

---

## 5. Review checklist

For a reviewer working through this set:

1. `STRATEGY_ARCHITECTURE.md` §6 — do you accept the ten conflict resolutions?
2. `STRATEGY_ARCHITECTURE.md` §5.4 — are the eleven interface owners right?
3. `REGIME_SPEC.md` §3.1 — is the decision order (volatility before trend)
   the behaviour you want?
4. `COMPOSER_SPEC.md` §7 — does the worked example match your expectation of
   how three strategies should combine?
5. `SHADOW_SPEC.md` §4.5 — is the three-condition "better" definition strict
   enough, or too strict?
6. `ACCEPTANCE.md` §7 — the five questions.
7. `IMPLEMENTATION_PLAN.md` §6 — do you agree the next action is *not* to start
   S1?

---

No source file, proto, schema, config, test or existing document was modified by
this work. The only pre-existing edit in the working tree is
`docs/ARCHITECTURE.md`, whose §10 decision table now registers ADR-0006…0012 —
an index update from the M2 documentation work, not part of this design set.
