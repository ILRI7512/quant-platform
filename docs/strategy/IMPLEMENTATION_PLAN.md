# Strategy Engine — Implementation Plan

- Status: **design only. No stage below has started.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md), [ACCEPTANCE.md](ACCEPTANCE.md)

The plan exists to answer one question: **in what order can this be built so
that nothing is built twice and nothing is built on sand?**

The ordering below is driven by two rules:

1. **The layer that decides whether to trade is testable before anything can
   trade.** Domain types and the composer come first, with no transport and no
   process boundary.
2. **Nothing that writes comes before the thing that reads.** Persistence after
   the domain, transport after persistence.

---

## 1. Where the project actually is

| Stage area | State | Evidence |
| --- | --- | --- |
| M0 foundation | committed | `c33245c` |
| M1 architecture | committed | `1377a7b` |
| M2 Phase 1 audit | committed | `M2_TECHNICAL_DEBT_AUDIT.md` |
| M2 Phase 2 | docs written, not committed | `M2_COMPATIBILITY_AUDIT.md` etc. |
| M2 TLS / perf / integration / acceptance | **not started** | no `docs/M2_ACCEPTANCE.md` |
| Strategy engine | **no code** | `ARCHITECTURE_DEBT_FOR_M3.md` §2 |
| Backtest subsystem | planning only | `docs/backtest/README.md` |

The strategy engine's S1 depends on M2 acceptance (§6 of `ACCEPTANCE.md`), so
this plan's S0 gate is "M2 accepted", not "now".

---

## 2. The stages

### S0 — Freeze and approve (no code)

| Field | Value |
| --- | --- |
| Depends on | M2 acceptance signed |
| Produces | approved `docs/strategy/` set; ADR-0013…0016 accepted |
| Exit | This document and its companions approved by the operator |
| Effort | review time only |

S0 exists so that the six open questions in `ACCEPTANCE.md` §7 are answered
before they are encoded in types. Changing a default after S2 means changing
`policy_hash` semantics, which invalidates every stored intent.

### S1 — Domain types (`crates/engine/src/strategy/`)

| Field | Value |
| --- | --- |
| Depends on | S0 |
| Scope | `STRATEGY_API.md` §2 types only: `StrategySignal`, `RegimeState`, `TradeIntent`, `CompositionTrace`, `PositionView`, `ComposeError`, `InstanceState` |
| Does not include | composition logic, registry, transport, storage |
| Tests | `ACCEPTANCE.md` §3.1 (5 claims) |
| Exit | `cargo test -p quant-engine` green; no new crate; no dependency added outside `engine`'s existing set |
| Effort | 1 session |

Types live in `quant-engine` rather than a new crate, per
`STRATEGY_ARCHITECTURE.md` §4: the domain has one home, and adding a crate for
five type definitions would break the three-node dependency graph that M1
verified.

### S2 — Composer

| Field | Value |
| --- | --- |
| Depends on | S1 |
| Scope | `ComposerService::compose` as a pure function over `(inputs, regime, positions, policy, now)` |
| Does not include | wiring to a real sink, registry lookup, per-symbol config loading |
| Tests | `ACCEPTANCE.md` §3.2 (10 claims), including the worked example from `COMPOSER_SPEC.md` §7 as a golden test |
| Exit | Property tests green; the §7 example reproduced exactly |
| Effort | 2–3 sessions |

The worked example is a golden test on purpose: it is hand-computed in the spec
and any change to the formula breaks it visibly rather than silently shifting
every position size by a few percent.

### S3 — Regime

| Field | Value |
| --- | --- |
| Depends on | S1 |
| Scope | Rule classifier, features, hysteresis, `RegimeService::combine` |
| Does not include | the ML model plugin (S3b, optional) |
| Tests | `ACCEPTANCE.md` §3.3 claims 1–6, 9, 10 (model-dependent claims wait) |
| Exit | Replay equality over one recorded day |
| Effort | 2 sessions |

S3 does not depend on S2 and can run in parallel with it. They share only S1
types. If both are worked at once, they must not both touch
`crates/engine/src/strategy/mod.rs` — the registry file is created in S2 and
S3 adds a sibling module.

### S3b — ML regime model (optional, plugin)

| Field | Value |
| --- | --- |
| Depends on | S3, S6 (plugin host) |
| Scope | `RegimeModel` trait implementation as a `kind = "model"` plugin |
| Tests | `ACCEPTANCE.md` §3.3 claims 7–8 |
| Exit | Model plugin runs, disagrees at least once in a test fixture, rule still wins |
| Effort | unknown — depends on the model artifact |

S3b is last among the classifier work because the platform must be proven
rule-only first (`REGIME_SPEC.md` §8). Building the model path before the rule
path has been replayed would make every failure ambiguous between the two.

### S4 — Shadow

| Field | Value |
| --- | --- |
| Depends on | S2, S3 |
| Scope | `ShadowService`, `ShadowSink`, `ShadowRecord`, divergence classification, evaluation metrics |
| Does not include | promotion wiring to a real instance (needs S6) |
| Tests | `ACCEPTANCE.md` §3.4 (9 claims) |
| Exit | The two isolation tests (§3.4.1, §3.4.2) fail when the isolation is removed — verified by temporarily removing it |
| Effort | 3 sessions |

The exit criterion is written as "verified by temporarily removing it" because an
isolation test that passes for the wrong reason (the code path was never
exercised) is worse than no test. Breaking the isolation on purpose and observing
the failure is the only way to know the test is live.

### S5 — Position manager

| Field | Value |
| --- | --- |
| Depends on | S1 |
| Scope | `PositionView` projection from the fill ledger, reconciliation cycle, drift classification, symbol blocking |
| Depends on (external) | MT5 position query — **not available in M2**; use a `PositionSource` trait with a test double |
| Tests | `ACCEPTANCE.md` §3.5 (8 claims) |
| Exit | All four drift classes exercised against a `PositionSource` double |
| Effort | 2–3 sessions |

S5 is where the "no MT5 in M2" constraint bites: the reconciliation logic can be
built and tested against a trait, and the MT5 implementation arrives with the
connector stage. This is the correct order — the drift logic is the part that
needs testing, and it does not need a live broker to be wrong.

### S6 — Strategy host (plugin)

| Field | Value |
| --- | --- |
| Depends on | S1, S2, S3 |
| Scope | Strategy plugin kind, manifest extension, lifecycle, signal ingestion over gRPC, warmup gate |
| Depends on (external) | M5 plugin supervisor — **not built** |
| Tests | `ACCEPTANCE.md` §3.6 (7 claims) |
| Exit | One real plugin process runs end to end against the domain layer |
| Effort | 4–5 sessions |

This is the first stage that crosses a process boundary, and it is blocked on
the plugin supervisor. Two options:

| Option | Consequence |
| --- | --- |
| Build a minimal supervisor in S6 | Duplicates M5 work; contradicts "no duplicate modules" |
| Wait for M5 | Strategy engine stalls |

**Recommendation**: build the strategy side against the `PLUGIN_SPEC.md`
contract and let a throwaway harness stand in for the supervisor in tests only.
The harness is test code, clearly marked, and deleted when M5 lands. Duplicating
a supervisor as production code is what the brief forbids; a test harness is
not a second implementation.

### S7 — Persistence

| Field | Value |
| --- | --- |
| Depends on | S1–S5, M2 storage layer |
| Scope | Five new tables (`DATA_CONTRACTS.md` §6), migrations, retention jobs |
| Tests | `ACCEPTANCE.md` §3.7 (5 claims) |
| Exit | Migrations forward and back; retention boundaries |
| Effort | 2 sessions |

S7 is after the domain stages because the tables are derived from the types. A
schema designed before the types exist will need a migration to match them, and
a migration written during the same stage as the schema is a schema written
twice.

### S8 — Transport

| Field | Value |
| --- | --- |
| Depends on | S7, M2 protocol freeze |
| Scope | `quant/v1/strategy.proto`, seven RPCs, `CHANNEL_STRATEGY`, `ServerMessage.strategy = 13` |
| Tests | `ACCEPTANCE.md` §3.8 (6 claims) |
| Exit | Old-client compatibility test green |
| Effort | 2–3 sessions |

The wire additions are additive by construction: new service, new field numbers,
new channel. Nothing existing is renumbered. This is the same discipline
`DATA_CONTRACTS.md` §3 applies, and the compatibility test is what proves it.

### S9 — Integration

| Field | Value |
| --- | --- |
| Depends on | S1–S8 |
| Scope | Real-process end-to-end, restart, determinism, shadow isolation, error paths, performance floor |
| Tests | `ACCEPTANCE.md` §4.1–§4.8 |
| Exit | Every §4 criterion passes against a real process |
| Effort | 3–4 sessions |

### S10 — Shadow → live promotion

| Field | Value |
| --- | --- |
| Depends on | S9 |
| Scope | Promotion card, approval flow, rollback |
| Tests | `ACCEPTANCE.md` §4.9 |
| Exit | A candidate can be promoted and rolled back, both audited |
| Effort | 2 sessions |

S10 is last because it is the only stage that can change what runs live. Every
preceding stage is observation-only with respect to the account.

---

## 3. Dependency graph

```
S0 ──▶ S1 ──┬──▶ S2 ──┬──▶ S4 ──┐
            │         │         │
            ├──▶ S3 ──┘         │
            │    └──▶ S3b (optional, also needs S6)
            │                   │
            ├──▶ S5 ────────────┤
            │                   │
            └──▶ S6 ────────────┤
                                │
            (M2 storage) ───────┴──▶ S7 ──▶ S8 ──▶ S9 ──▶ S10
```

Parallelisable: `S2 ∥ S3 ∥ S5` after S1. `S6` after S2/S3. `S7` after all domain.

Write-scope note for parallel work: S2 and S3 both add modules under
`crates/engine/src/strategy/`. They must not both edit
`crates/engine/src/strategy/mod.rs`; that file is created in S1 with the full
module list, so S2 and S3 each add only their own file.

---

## 4. Effort and risk

| Stage | Sessions | Main risk |
| --- | --- | --- |
| S0 | review | Open questions resolved under time pressure, defaults mistaken for decisions |
| S1 | 1 | Types designed before questions answered → rework at S2 |
| S2 | 2–3 | Formula drift from the spec's example; caught by golden test |
| S3 | 2 | Non-determinism from float accumulation; caught by replay test |
| S3b | ? | Model artifact not ready; blocks nothing |
| S4 | 3 | Isolation tested but not live; caught by deliberate-removal check |
| S5 | 2–3 | Drift logic tested only against a double; real broker differs |
| S6 | 4–5 | Supervisor dependency; harness must not become production code |
| S7 | 2 | Schema derived from types that change later |
| S8 | 2–3 | Proto field numbering mistakes are permanent |
| S9 | 3–4 | Real-process flakiness mistaken for product bugs |
| S10 | 2 | Promotion card becomes a formality nobody reads |

Total: roughly 22–28 sessions of the domain and integration work, excluding S3b
and excluding M2's own remaining phases.

### 4.1 The three risks that matter

| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| **Shadow isolation is only nominal** | The whole safety story of shadow mode rests on one invariant | §3.4.1/3.4.2 verified by removal; crate-graph test |
| **Composer formula drifts from spec** | Position sizes change silently; backtests stop matching live | Golden test on the hand-computed example |
| **Non-determinism sneaks in** | Every shadow comparison becomes meaningless | Replay equality tests at S3, S4, S9 |

Each has a named test. None is mitigated by review alone.

---

## 5. What is deliberately not planned

| Not planned | Because |
| --- | --- |
| LEAN adapter | M6/M7 decision; `LEAN_INTEGRATION_PREREQUISITES.md` lists what must come first |
| NautilusTrader integration | Same |
| Multi-account | Single MT5 account (given decision) |
| Online learning | Shadow mode is the given decision |
| Cross-symbol correlation sizing | No correlation model in V1 |
| Intra-bar composition | Bar-close V1; later spec |
| A strategy authoring UI | M7 |
| Migrating `RISK_REJECTED` to its own status | Open question Q3; `FailedPrecondition` works today |

---

## 6. Recommended immediate next action

Not "start S1". The immediate next action is:

1. Operator answers the five open questions in `ACCEPTANCE.md` §7.
2. M2's remaining phases (TLS, performance baseline, integration regression,
   acceptance report) complete.
3. S0 records the approved answer set.
4. S1 begins.

Starting S1 before step 1 encodes untested guesses into `policy_hash`, and
starting before step 2 violates the sequencing this document just established.

---

## 7. Definition of done for this planning task

This task — audit and design, per the brief — is done when:

| # | Deliverable | State |
| --- | --- | --- |
| 1 | `STRATEGY_ARCHITECTURE.md` | written |
| 2 | `STRATEGY_API.md` | written |
| 3 | `DATA_CONTRACTS.md` | written |
| 4 | `PLUGIN_SPEC.md` (strategy extension) | written |
| 5 | `REGIME_SPEC.md` | written |
| 6 | `COMPOSER_SPEC.md` | written |
| 7 | `SHADOW_SPEC.md` | written |
| 8 | `POSITION_SPEC.md` | written |
| 9 | `ACCEPTANCE.md` | written |
| 10 | `IMPLEMENTATION_PLAN.md` | this document |
| 11 | Module dependency graph | `STRATEGY_ARCHITECTURE.md` §8 |
| 12 | Event flow graph | `STRATEGY_ARCHITECTURE.md` §9 |
| 13 | Data relationship graph | `STRATEGY_ARCHITECTURE.md` §10 |
| 14 | Development task dependency graph | §3 above |
| 15 | New vs reused interface list | `STRATEGY_ARCHITECTURE.md` §5 |
| 16 | Difference report vs M2 architecture | `STRATEGY_ARCHITECTURE.md` §6 |

No code, no proto, no schema, no test was modified. Nothing was committed. The
deliverable is the document set, awaiting review.
