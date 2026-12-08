# Strategy Engine — Acceptance Specification

- Status: **design only. No strategy code exists to accept yet.**
- Date: 2026-12-08
- Companion to [STRATEGY_ARCHITECTURE.md](STRATEGY_ARCHITECTURE.md)

This document defines what "done" means for each implementation stage, in a form
that can fail. A criterion that cannot fail is not a criterion; a criterion that
can be satisfied by inspection is not accepted here unless inspection is the only
test possible.

The shape of every gate below is the same as the platform's existing convention
(`docs/adr/0009`): a boolean, not a score.

---

## 1. Why there is no coverage target

The temptation is "80% line coverage". It is rejected for the same reason the
backtest verification gate is boolean (`docs/backtest/README.md`): a percentage
can be reached by testing getters, and a threshold invites writing tests that
raise the number rather than the confidence.

What is required instead is **coverage of claims**: every architectural
invariant stated in the design documents has at least one test that would fail
if the invariant were violated. §3 is the list of claims, and each maps to a
test that must exist.

A stage is complete when its §3 claims have tests and its §4 acceptance
criteria pass. Line coverage is reported, not gated.

---

## 2. Stage gates

Mirrors `IMPLEMENTATION_PLAN.md` §2. Each stage is a separate commit and cannot
be entered until the previous gate passes.

| Stage | Gate |
| --- | --- |
| S0 — Freeze | M2 acceptance signed; this document approved; no source changes |
| S1 — Domain types | §3.1 claims; `cargo test -p quant-engine` green |
| S2 — Composer | §3.2 claims; property tests over the compose function |
| S3 — Regime | §3.3 claims; replay equality over a recorded day |
| S4 — Shadow | §3.4 claims; the isolation tests fail if violated |
| S5 — Position | §3.5 claims; drift classification on synthetic broker/ledger pairs |
| S6 — Strategy host | §3.6 claims; one real plugin runs end to end |
| S7 — Persistence | §3.7 claims; migration forward and back |
| S8 — Transport | §3.8 claims; proto compatibility test |
| S9 — Integration | §4 end-to-end criteria |
| S10 — Shadow → live | §4.9 promotion criteria |

`S1` through `S5` are pure domain work with no transport. That ordering is
deliberate: the layer that decides whether to trade is testable before anything
can trade, and it is the layer whose bugs are most expensive.

---

## 3. Claims and their tests

### 3.1 Domain types (`STRATEGY_API.md` §2)

| # | Claim | Test |
| --- | --- | --- |
| 3.1.1 | `StrategySignal` cannot carry a quantity | Compile-fail test (`trybuild`) attempting to construct one with `quantity` |
| 3.1.2 | `TradeIntent` round-trips through canonical JSON losslessly | Property test over random decimals with 1–8 fractional digits |
| 3.1.3 | Decimal parsing rejects `1e5`, `+1`, `.5`, `1.` | Table-driven rejection test |
| 3.1.4 | `policy_hash` changes iff policy changes | Property test: mutate each policy field, assert hash changes; mutate nothing, assert stable |
| 3.1.5 | `TradeIntent` contains no account, broker, or credential field | Structural test over the serialised form's key set |

3.1.5 is a structural test rather than a review item because the failure it
prevents — a credential reaching a stored intent — is silent and permanent.

### 3.2 Composer (`COMPOSER_SPEC.md`)

| # | Claim | Test |
| --- | --- | --- |
| 3.2.1 | `compose` is deterministic | Two calls with equal inputs produce byte-identical intents including `intent_id` |
| 3.2.2 | Excluded strategies never contribute | Property test: random exclusion sets, assert `net` equals the recomputation over survivors only |
| 3.2.3 | `|net| < dead_band` produces no intent | Table-driven over boundary values |
| 3.2.4 | Regime scaling applied to `net` exactly once | Assert scaled value equals `net × factor`, not `net × factor²` |
| 3.2.5 | Quantity rounds toward zero | Property test over `lot_step` grid and random raw quantities |
| 3.2.6 | Every exclusion is recorded | Assert `outcome.excluded.len() == inputs − contributors` |
| 3.2.7 | Missing stop distance yields no intent | Direct test per input combination |
| 3.2.8 | `NoSink` is not swallowed | Assert `ComposeError::NoSink` propagates |
| 3.2.9 | Drawdown gate produces zero intents, not reduced ones | Test at `current == limit`, `limit + ε` |
| 3.2.10 | One instance emitting two signals uses the strongest | Test with two signals, assert the weaker is in the superseded list |

3.2.4 needs stating because the double-application bug is invisible in a
monotone test: `0.70 × 0.5 × 0.5 = 0.175` is a plausible number that would pass
"scaling reduced the size".

### 3.3 Regime (`REGIME_SPEC.md`)

| # | Claim | Test |
| --- | --- | --- |
| 3.3.1 | Decision order is fixed | Test inputs satisfying two rules assert the earlier rule wins |
| 3.3.2 | Volatile is checked before Trending | Construct an input satisfying both; assert `Volatile` |
| 3.3.3 | Insufficient history yields `Unknown`, `confidence = 0` | Test at 99 bars |
| 3.3.4 | Hysteresis requires `confirm_bars` | Test sequence crossing and re-crossing a threshold |
| 3.3.5 | `confidence` is the minimum of normalised distances | Hand-computed case where mean ≠ min |
| 3.3.6 | Replay produces identical classifications | Recompute one recorded day; assert byte-identical rows |
| 3.3.7 | Model absence does not change `kind` | Run with and without model; assert `kind` equal, `source` different |
| 3.3.8 | Disagreement halves confidence | Test with model disagreeing; assert `0.5 ×` |
| 3.3.9 | `Unknown` excludes all strategies | Assert composer output is empty |
| 3.3.10 | Stale bars yield `Unknown` | Test at `2 × timeframe` |

3.3.6 is the load-bearing one: it is the only test that would catch a
non-deterministic classifier, and a non-deterministic classifier invalidates
every shadow comparison built on it.

### 3.4 Shadow (`SHADOW_SPEC.md`)

| # | Claim | Test |
| --- | --- | --- |
| 3.4.1 | A candidate cannot reach `LiveSink` | Compile-fail test; runtime panic test in debug |
| 3.4.2 | Shadow module does not depend on the intent sink module | Crate-graph dependency test |
| 3.4.3 | Both paths see identical bars and clock | Assert equal `(symbol, as_of)` sequences |
| 3.4.4 | Promotion requires an approval and a reason | Assert `promote` without approval fails |
| 3.4.5 | Baseline instance is unchanged after promotion | Snapshot before/after; assert equal |
| 3.4.6 | Rollback is two audited operations | Assert audit rows exist with the right actions |
| 3.4.7 | Reproduction mismatch blocks the verdict | Inject non-determinism; assert `FailsReproduction` |
| 3.4.8 | Cost is estimated with the same model for both sides | Assert both use the configured estimator |
| 3.4.9 | `Insufficient` requires both observation and day minimums | Test each below its threshold |

3.4.1 and 3.4.2 are the enforcement of the document's only invariant. If either
is absent, the invariant is a comment.

### 3.5 Position (`POSITION_SPEC.md`)

| # | Claim | Test |
| --- | --- | --- |
| 3.5.1 | `as_of` is the minimum of inputs, not the maximum | Construct inputs, assert `min` |
| 3.5.2 | `average_price` is `None` when flat, not `0` | Test |
| 3.5.3 | Four drift classes are distinguishable | Synthetic broker/ledger pairs, one per class |
| 3.5.4 | `broker_wins` adopts and audits | Assert view quantity changes and an audit row exists |
| 3.5.5 | Sign flip halts all composition | Assert composer returns empty for every symbol |
| 3.5.6 | Unresolved drift excludes the symbol | Assert `ExclusionReason` present |
| 3.5.7 | Position is a query over fills, not a stored row | Schema test: no `position` table exists |
| 3.5.8 | `max_view_age_secs > reconcile_interval_secs` is validated | Startup fails on violation |

### 3.6 Strategy host (`PLUGIN_SPEC.md` strategy extension)

| # | Claim | Test |
| --- | --- | --- |
| 3.6.1 | A strategy cannot be granted `place_orders` or `read_account` | Manifest validation returns `PERMISSION_REFUSED_FOR_KIND` |
| 3.6.2 | Unbounded numeric parameter is a load error | Manifest with a `max`-less number fails validation |
| 3.6.3 | Signal batch is all-or-nothing | Submit a batch with one invalid; assert none accepted |
| 3.6.4 | Warmup is a hard gate | Signal before `warmup_bars` is rejected |
| 3.6.5 | Three consecutive `UNAVAILABLE` degrade the instance | Assert state becomes `DEGRADED` |
| 3.6.6 | Plugin cannot read another plugin's files | Isolation test with two plugins, filesystem probe refused |
| 3.6.7 | Credential-shaped parameter names are refused | Manifest with `api_key` fails validation |

### 3.7 Persistence (`DATA_CONTRACTS.md` §6)

| # | Claim | Test |
| --- | --- | --- |
| 3.7.1 | Migration applies forward and reverses | Apply, roll back, apply again |
| 3.7.2 | `UNIQUE(instance_id, sequence)` makes replay idempotent | Insert twice, assert one row / idempotent error |
| 3.7.3 | `trade_intent.id` is the idempotency key | Duplicate submit returns the stored verdict |
| 3.7.4 | `shadow_run` has no write-back column | Schema test over column names |
| 3.7.5 | Retention deletes only expired classes | Insert at boundaries; assert survivors |

### 3.8 Transport (`DATA_CONTRACTS.md` §3, §5)

| # | Claim | Test |
| --- | --- | --- |
| 3.8.1 | Adding fields is backwards compatible | Old client, new server; assert success |
| 3.8.2 | Old client ignores `CHANNEL_STRATEGY` on WS | Assert no error, channel absent from subscription |
| 3.8.3 | `ServerMessage.strategy = 13` does not disturb `welcome = 4` | Wire-format test |
| 3.8.4 | `RISK_REJECTED` maps to `FailedPrecondition` | Assert status code |
| 3.8.5 | All new RPCs carry `RequestContext` and honor `deadline_unix_ms` | Test expired deadline returns `DEADLINE_EXCEEDED` |
| 3.8.6 | Every new RPC is audited except health-style reads | Assert audit rows |

---

## 4. End-to-end acceptance (Stage S9, S10)

These run against a **real process**, not a mock, per the M1 precedent
(`crates/engine-server/tests/real_process.rs`).

### 4.1 Full pipeline

| # | Criterion |
| --- | --- |
| 4.1.1 | Start server, start strategy plugin, inject synthetic bars with `synthetic = true`, observe a `TradeIntent` |
| 4.1.2 | The intent is rejected by the (absent) sink with a recorded reason, not silently dropped |
| 4.1.3 | The intent appears in `trade_intent` and in the audit log |
| 4.1.4 | The UI shows the signal, the regime and the exclusion list |

4.1.1 uses synthetic bars explicitly marked. This is the acceptance run, not a
production claim, and the mark is what keeps it honest.

### 4.2 Restart and recovery

| # | Criterion |
| --- | --- |
| 4.2.1 | Kill -9 the server mid-stream; on restart, no intent is duplicated |
| 4.2.2 | The event sequence resumes without gap (epoch check, ADR-0007) |
| 4.2.3 | Strategy plugin reconnects and resumes warmup without re-emitting consumed bars |

### 4.3 Determinism across runs

| # | Criterion |
| --- | --- |
| 4.3.1 | The same bars + config produce byte-identical intent streams across two full runs |
| 4.3.2 | The same bars + config produce byte-identical regime rows |
| 4.3.3 | Changing only the wall clock does not change any output |

### 4.4 Shadow isolation

| # | Criterion |
| --- | --- |
| 4.4.1 | With a candidate running, the number of orders reaching the execution engine equals the baseline-only count |
| 4.4.2 | Killing the candidate mid-run does not affect the baseline's intent stream |
| 4.4.3 | The candidate's records exist in `shadow_run`, not in `trade_intent` |

### 4.5 Regime/dispatch replay

| # | Criterion |
| --- | --- |
| 4.5.1 | Recompute one stored day; assert identical `features_hash` per row |
| 4.5.2 | Assert zero `disagreement` rows where no model was configured |

### 4.6 Error and timeout behavior

| # | Criterion |
| --- | --- |
| 4.6.1 | A plugin exceeding `startup_timeout_secs` fails with a recorded reason, not a hang |
| 4.6.2 | A model exceeding `model_timeout_ms` degrades to rule-only, `source = Rule` |
| 4.6.3 | Every failure carries a `request_id` present in the log |
| 4.6.4 | A deadline-expired RPC returns `DEADLINE_EXCEEDED` and writes no partial row |

### 4.7 No-trading guarantees (must hold for the entire stage)

| # | Criterion |
| --- | --- |
| 4.7.1 | No code path from `StrategySignal` to `LiveSink` exists without Risk Gateway in between |
| 4.7.2 | `place_orders` cannot be granted to `kind = "strategy"` |
| 4.7.3 | Live trading remains disabled by default in config, and the default is asserted by test |
| 4.7.4 | An intent never carries a broker order id |

### 4.8 Performance floor

Not a benchmark competition; a floor that a regression must not cross.

| # | Criterion |
| --- | --- |
| 4.8.1 | `compose` p99 < 1 ms for 8 strategies |
| 4.8.2 | Regime classification p99 < 2 ms per symbol |
| 4.8.3 | Signal ingestion to intent emission p99 < 10 ms (excluding model) |
| 4.8.4 | Shadow overhead < 2× baseline composition cost |

These are floors rather than targets because the platform is local-first and the
budget is generous; the purpose is to catch an accidental N² or a per-tick
allocation, not to optimise.

### 4.9 Promotion (S10)

| # | Criterion |
| --- | --- |
| 4.9.1 | Promotion is refused without an explicit approval event |
| 4.9.2 | The approval's `reason` is stored in audit |
| 4.9.3 | After promotion, the old instance is `DISABLED` and the new one `READY` |
| 4.9.4 | Rollback restores the previous instance exactly (byte-equal config hash) |

---

## 5. What would fail this acceptance

Listed because a gate that only says what passes is incomplete.

| Finding | Verdict |
| --- | --- |
| Any test in §3 absent | **Fail** — the claim is unenforced |
| Any §3 test weakened to pass | **Fail** — the M1 rule applies unchanged |
| Shadow reaching `LiveSink` | **Fail** — invariant violation |
| Strategy granted `place_orders` | **Fail** — boundary violation |
| Non-deterministic output across runs | **Fail** — §4.3 |
| Mocked integration in §4 | **Fail** — real process required |
| Intent dropped silently on sink absence | **Fail** — §4.1.2 |
| Live trading enabled by default | **Fail** — §4.7.3 |
| Sign flip not halting | **Fail** — §3.5.5 |

---

## 6. Relationship to M2 acceptance

The strategy engine cannot start Stage S1 until M2 is accepted, because S7
(persistence) depends on the storage layer M2 specifies and S8 (transport)
depends on the protocol surface M2 freezes.

The strategy design does not *block* M2. M2's acceptance criteria are
independent (`docs/M2_ACCEPTANCE.md`, to be written). This document only records
the dependency direction so the sequencing cannot be forgotten:

```
M2 accepted ──▶ S0 freeze ──▶ S1 ──▶ … ──▶ S9 ──▶ S10
```

---

## 7. Open acceptance questions

Recorded rather than resolved, because resolving them requires decisions the
task brief did not make.

| # | Question | Blocks |
| --- | --- | --- |
| Q1 | Is `min_days = 5` acceptable for promotion, or is a longer window required? | S4 |
| Q2 | Must every promoted candidate also pass a backtest, or may shadow alone promote? | S10 |
| Q3 | Does `RISK_REJECTED` need a distinct gRPC status after all? | S8 |
| Q4 | Is a per-symbol `max_symbol_exposure` required for V1, or is gross enough? | S2 |
| Q5 | Should the regime `Unknown` exclusion be overridable per symbol, per instance, or globally? | S3 |

Each has a documented default in the relevant spec; the question is whether the
default is the intended answer.
