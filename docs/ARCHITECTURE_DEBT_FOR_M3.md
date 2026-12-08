# Architecture Debt Register for M3

- Status: **complete (Phase 2 gate)**
- Date: 2026-12-08
- Milestone: M2 → M3 handover
- Inputs: `docs/M2_TECHNICAL_DEBT_AUDIT.md` (D-01…D-12, R-1…R-6),
  `docs/M2_COMPATIBILITY_AUDIT.md` (C-01…C-12),
  [ADR-0008](adr/0008-cross-process-event-bus.md)
- Baseline: `edbbd63`

Continuation of `docs/M2_TECHNICAL_DEBT_AUDIT.md`. That document carries
D-01…D-12 and R-1…R-6, all filed before Phase 2 began. This one carries
D-13…D-21 and R-7…R-10, filed from the Phase 2 audit, plus the disposition of
every prior item. **Nothing is renumbered.** Where an M2 item is still open it
keeps its original id and is listed in §2, not repeated in full.

Legend, unchanged from the M2 document, with one addition:

- Severity: **S1** blocks later work · **S2** must be handled in M2 · **S3** can
  wait for the milestone that needs it · **S4** recorded, no action planned.
- Priority: **P0** M2 mandatory · **P1** M2 should · **P2** defer.

**S4** is the only new term. It is defined in `docs/M2_COMPATIBILITY_AUDIT.md`
§4 and used here for items that are real but that nobody intends to schedule. No
carried item's severity was re-graded.

---

## 1. Method

1. Re-read `docs/M2_TECHNICAL_DEBT_AUDIT.md` end to end and carried forward
   every open item unchanged.
2. Audited the tree against the seven compatibility questions
   (`docs/M2_COMPATIBILITY_AUDIT.md` §3), which produced C-01…C-12.
3. Ran the baseline once to confirm the starting point is green:
   `cargo test --workspace` → **exit 0**, 174 cases.
4. De-duplicated: a Phase 2 finding that restates an M2 item is merged into it
   and cross-referenced, not filed twice. Two merges (§3.1) and one split
   (§3.2) are recorded.

Measured baseline at audit time:

| Check | Result |
| --- | --- |
| `cargo test --workspace` | pass, exit 0, 174 cases |
| Crates | 4 (`engine`, `engine-api`, `engine-server`, `proto-gen`) |
| Protobuf packages | 3 (`common`, `system`, `events`) |
| Subsystems with code | event bus, health, lifecycle, gRPC, WS |
| Subsystems without code | strategy, order, execution, risk, storage, plugin supervisor |

The last row is the frame for everything below: **there is no legacy surface to
repair.** Every item here is about what the *first* consumer will need, not
about what an existing one already suffers.

---

## 2. Carried forward from M2, unchanged

Titles below are abbreviated; the full text is at the corresponding
`### D-xx — …` heading in `docs/M2_TECHNICAL_DEBT_AUDIT.md`.

| ID | Title (abbreviated) | Severity | State at M3 handover |
| --- | --- | --- | --- |
| D-01 | No TLS on either listener | **S2** | open, unchanged |
| D-02 | No service authentication or authorization | **S2** | open, unchanged — blocker for A2 in the prerequisites doc |
| D-03 | No performance baseline | **S2** | **open and overdue** — see below |
| D-04 | Event bus is process-local only | **S2** | **decision made, not implemented** — see §3.1 |
| D-05 | Journal ring capacity is a compile-time constant | S3 | open; extended by D-21 |
| D-06 | `version_to_proto` drops `git_sha` and `build_time` | S3 | open, unchanged |
| D-07 | Protocol revision is checked, but only as a response field | S3 | open; given a measured form in D-19 |
| D-08 | No durability anywhere | S3 | open, unchanged |
| D-09 | Python runtime has no process model | S3 | open, unchanged |
| D-10 | Web ESLint ruleset is deliberately minimal | S3 | accepted |
| D-11 | Error swallowing in teardown paths | S3 | open, unchanged |
| D-12 | Port-occupancy race in real-process tests | S3 | open, unchanged |

Severities above are copied from the `- **Severity Sx / Priority Py**` line of
each item in `docs/M2_TECHNICAL_DEBT_AUDIT.md`; **none is re-graded here**.

No carried item changed severity. Two changed **state**:

- **D-04** moved from "undecided" to "decided by ADR-0008, awaiting
  ratification", which is why it is not restated as a new item in §3.
- **D-03** is the one item whose M2 disposition was not met. The Phase 1 triage
  classified it `**M2 must**` (`docs/M2_TECHNICAL_DEBT_AUDIT.md:266`) at
  S2/P0, and no harness was added: `crates/*/benches` does not exist and no
  `criterion` dependency appears in any manifest. It stays S2 and is the only
  carried item that can be called a missed M2 commitment rather than a deferred
  one. It is not fixed in this phase either — the brief for Phase 2 is an
  audit, and a performance harness with no baseline of its own would be a new
  number rather than a comparison.

---

## 3. New items from the Phase 2 audit

### 3.1 Merges into existing items

These were found independently by the Phase 2 audit and are the same defect:

| Phase 2 finding | Merged into | Why |
| --- | --- | --- |
| C-01 event bus has no cross-process boundary | **D-04** | D-04 is literally this finding; ADR-0008 is its fix. No new id. |
| C-08 journal capacity not configurable | **D-05** | Same constant, same fix. |
| C-09 no authentication on any entry point | **D-02** | Same gap, broader evidence. |

### 3.2 One split

**D-07** says the protocol revision is not enforced uniformly. This audit
measured the concrete divergence, and the fix is small enough to stand on its
own while remaining a child of D-07. It is filed as **D-19** with an explicit
back-reference, and closing D-07 must close D-19 or say why not.

---

### D-13 — A lagging pump makes a resuming client believe it is up to date

- **Where**: `crates/engine-server/src/ws/pump.rs:48` — the `Lagged` arm does
  `warn!(skipped, "journal pump lagged; replay window has a hole")` and
  continues. `crates/engine-server/src/ws/hub.rs:207-209` then answers
  `UpToDate` whenever `resume_after == last_sequence`.
- **Impact**: the skipped events were never written to the journal, so
  `last_sequence` is short by exactly the number of dropped events. A client
  that resumes at its own last position compares equal to that short value and
  is told `UpToDate` although events exist that it has never seen. The loss is
  reported only to the process log. This is the one defect in the tree that
  produces a **silently wrong protocol answer** rather than a missing feature.
- **For M3**: any second subscriber increases fan-out and therefore the chance
  of a lagging pump. A worker that trusts `UpToDate` will silently process a
  truncated history — exactly the class of error that is expensive to debug
  after the fact.
- **Severity S2 / Priority P1**
- **Blocked by**: nothing.
- **Fix**: when the pump skips, it must advance the epoch or record the skip in
  the journal so `replay_after` cannot answer `UpToDate` across the hole. The
  smaller of the two is a journal-recorded marker; the stronger is an epoch
  bump, which already produces `Unavailable` through
  `crates/engine-server/src/ws/hub.rs:192-199` with no new protocol field.
- **Acceptance**: a test that forces the pump to lag (publish more than
  `BUS_CAPACITY` while the pump is paused) must observe that a resuming client
  receives `Unavailable` or a resync, never `UpToDate`.
- **M2 or defer**: **defer to M3**. It is a correctness bug today, but no
  client currently survives a lag long enough to hit it in practice, and the
  fix touches the epoch contract that ADR-0007 governs. It must not be done
  under this audit, which may not modify code.
- **Test / rollback**: new integration test in
  `crates/engine-server/tests/push_channel.rs`; rollback is reverting that test
  and the pump arm together — the wire contract is unchanged either way.

### D-14 — `EngineEvent` is a closed enum with no boundary representation

- **Where**: `crates/engine-api/src/events.rs:29-36` —
  `pub enum EngineEvent { Log(LogEvent), Health(HealthEvent), Lifecycle(LifecycleEvent) }`.
  The only conversion out of it is the hand-written
  `crates/engine-server/src/ws/session.rs:497` `event_body()`.
- **Impact**: any out-of-process publisher must reproduce that mapping by hand
  in another language, and any new variant silently falls off the wire until
  someone updates `event_body` and
  `crates/engine-server/src/ws/channels.rs:57`. The compiler cannot catch
  the omission because the match lives in the adapter.
- **For M3**: this is the single largest cost of ADR-0008 Option C if it is
  ratified — the trait is expressible in `EngineEvent` terms, but a *remote*
  implementation needs a serialized form, and none is decided.
- **Severity S2 / Priority P2**
- **Blocked by**: ADR-0008 ratification. Building a wire form before the
  boundary is ratified would pre-empt the decision.
- **Fix**: decide whether the bus boundary carries `EngineEvent` natively (Rust
  participants only) or a serialized envelope. If a serialized form is chosen,
  derive it from the existing protobuf `quant.v1.events` types rather than
  inventing a second schema, and add an exhaustiveness test over the enum.
- **Acceptance**: adding a variant to `EngineEvent` either compiles everywhere
  it must or fails a test — it must not silently pass.
- **M2 or defer**: **defer**. No second participant exists; the decision is
  ADR-0008's, and this is its implementation cost.
- **Test / rollback**: the exhaustiveness test is additive and independently
  revertible.

### D-15 — No injectable clock

- **Where**: seven production call sites read ambient time, tabulated at
  `docs/adr/0012-injectable-clock.md:14-20` —
  `crates/engine-api/src/context.rs:136` (uptime, `OnceLock<Instant>`),
  `crates/engine-api/src/context.rs:148` (audit `SystemTime`),
  `crates/engine-api/src/usecases/mod.rs:106` (latency),
  `crates/engine-server/src/grpc/service.rs:452` (request timestamp),
  `crates/engine-server/src/ws/hub.rs:35` (epoch derivation),
  `crates/engine-server/src/ws/session.rs:136` (ping),
  `crates/engine-server/src/ws/session.rs:137,145,166,170,251` (idle /
  last-seen).
- **Impact**: the epoch is derived from wall time plus pid, so it cannot be
  reproduced; a test cannot assert on timestamps; a worker replaying a session
  cannot be given the same clock twice.
- **For M3**: ADR-0010 puts a worker's run in another process with a result
  artefact. Reproducing a run requires the same clock, and the artefact cannot
  carry one unless the engine can be given one.
- **Severity S2 / Priority P1**
- **Blocked by**: ADR-0012 is **Proposed**, not Accepted.
- **Fix**: one clock trait with real and fixed implementations, injected at the
  composition root; the three enforcement mechanisms ADR-0012 already names.
- **Acceptance**: `/health` timestamps advance under the real clock and are
  constant under `FixedClock`; a grep-level CI check limits
  `SystemTime::now()`/`Instant::now()` to clock implementations.
- **M2 or defer**: **defer to M3**, gated on ADR-0012 ratification.
- **Test / rollback**: the two tests plus the CI check are additive; reverting
  them leaves production behaviour identical because the real clock is the
  default.

### D-16 — Lifecycle events carry no component identity

- **Where**: `crates/engine-api/src/events.rs:60-65` —
  `LifecycleEvent { phase: String, detail: String }`. Emitted only from
  `crates/engine-server/src/main.rs:41,67,81,86`.
- **Impact**: `docs/PLUGIN_SPEC.md:157` promises plugin states appear on the
  `SYSTEM` push channel, but an event cannot say *which* plugin. A degraded
  component and a healthy process are indistinguishable. The doc comment on the
  field is also stale — `crates/engine-api/src/events.rs:61` lists
  `starting | ready | stopping`, while the composition root emits four phases
  including `running` and `stopped` (`crates/engine-server/src/main.rs:41,67,81,86`).
- **For M3**: not a blocker for a batch worker (it has no live state), which is
  why it is S3 and not S2. It becomes a blocker at M5.
- **Severity S3 / Priority P2**
- **Blocked by**: a decision on whether the phase vocabulary itself changes;
  an additive `component` field needs no ADR.
- **Fix**: add `component: Option<String>` (or a small enum), keeping the four
  existing phases and the existing wire shape additive.
- **Acceptance**: an existing consumer that ignores the field still works; the
  push channel reports a per-component state.
- **M2 or defer**: **defer**.
- **Test / rollback**: a serialization test for the additive field; rollback is
  dropping the field, which no consumer depends on until M5.

### D-17 — Only the push listener can stop independently

- **Where**: `crates/engine-server/src/server.rs:112` `PushHandle::shutdown`,
  `crates/engine-server/src/ws/mod.rs:92` `shutdown_subscribe`, and
  `crates/engine-server/src/server.rs:164` `pump.abort()`.
- **Impact**: every other component's lifetime is the process's. There is no
  way to restart one participant without restarting all of them, and the pump
  is aborted rather than drained when the listener ends.
- **For M3**: a supervised worker needs a per-component stop; `docs/adr/0010`
  gives the worker its own process, so the *worker* side is fine — the *engine*
  side has nothing to supervise yet.
- **Severity S3 / Priority P2**
- **Blocked by**: D-16 (a component that stops needs an identity to report).
- **Fix**: generalize the `PushHandle` pattern — a handle with `shutdown()` and
  `join()` per long-lived component — rather than inventing a supervisor.
- **Acceptance**: at least two components can stop in either order with the
  journal intact.
- **M2 or defer**: **defer to M5**, when there is a second component.
- **Test / rollback**: a shutdown-ordering test; rollback is removing the
  second handle.

### D-18 — Order intent, broker order and fill are conflated on the wire

- **Where**: `proto/quant/v1/events.proto:97-106` `OrderStatus` carries
  `order_id`, `symbol`, `state`, `filled_quantity`, `average_price`, `at`,
  `reason` in one message. The separated row shapes exist only as design:
  `docs/DATA_SCHEMA.md:104-121` (`client_order_id` "Strategy's own id, for
  idempotency"; `broker_order_id` "Assigned by the venue") and
  `docs/DATA_SCHEMA.md:123-135` ("A partial fill is a second row, not an
  update").
- **Impact**: an aggregate cannot express two fills at two prices, so a
  strategy cannot be reconciled against a venue report, and idempotency has no
  wire-level key.
- **For M3**: a backtest worker producing `FillReport`s has nothing to compare
  against. `docs/backtest/BACKTEST_DOMAIN_MODEL.md:29-34` already resolves this
  by putting the separated types in a new `quant.v1.backtest` package and
  leaving `OrderStatus` unchanged as the UI aggregate — this register adopts
  that decision rather than restating it.
- **Severity S3 / Priority P1** — the highest-priority S3 in this register,
  because the decision is already made and only the implementation is missing.
- **Blocked by**: the backtest milestone that first needs `FillReport`.
- **Fix**: implement `quant.v1.backtest` per the domain-model decision; do not
  modify `events.proto`.
- **Acceptance**: `OrderStatus` remains wire-compatible; a partial fill round-
  trips as two records.
- **M2 or defer**: **defer** — the brief forbids implementing trading or
  storage ahead of need, and this is both.
- **Test / rollback**: proto changes are additive-only; rollback is dropping
  the package, which nothing else references.

### D-19 — The WS handshake enforces the protocol major only

- **Where**: `crates/engine-server/src/ws/session.rs:310` —
  `let compatible = revision.major == ProtocolRevision::CURRENT.major;` —
  against `crates/engine/src/error.rs:115-126`, which for gRPC accepts
  `client.major == self.major && client.minor <= self.minor`.
- **Impact**: two transports apply two different compatibility rules to the
  same client. A WS client with a minor version the server does not implement
  is admitted; the identical gRPC client is refused.
- **For M3**: a worker will use one of these paths and the rule it gets should
  not depend on which. This is the measured form of the gap registered as
  D-07.
- **Severity S3 / Priority P1**
- **Blocked by**: nothing; but closing D-07 without closing this leaves the
  register inconsistent.
- **Fix**: call `ProtocolRevision::check` from the handshake instead of
  comparing the major field inline.
- **Acceptance**: a WS handshake with `minor > server.minor` is refused with
  the same `CloseReason` path as an incompatible major; the existing
  `protocol_compat` suite stays green.
- **M2 or defer**: **defer to M3** — changing an accepted handshake rule is a
  behaviour change to an accepted feature and needs its own review.
- **Test / rollback**: extend `crates/engine-server/tests/protocol_compat.rs`
  with the minor-too-high case; rollback is reverting one expression.

### D-20 — `HealthProbe` has exactly one implementation

- **Where**: `crates/engine-api/src/usecases/mod.rs:55` declares
  `pub trait HealthProbe: Send + Sync + 'static`; `:131` `pub struct
  CoreOnlyProbe` is the only implementation, constructed at `:63`.
- **Impact**: the trait exists to be injected but nothing external can be. The
  only thing `/health` can report is the core's own state.
- **For M3**: an attached worker's health has nowhere to go. A trait with one
  implementation is untested abstraction.
- **Severity S3 / Priority P2**
- **Blocked by**: D-16 (a forwarded report needs a component name).
- **Fix**: one adapter `HealthProbe` that forwards a component's reports into
  `crates/engine/src/health.rs:57` `HealthSnapshot` via `set` (`:74`) / `record`
  (`:69`).
- **Acceptance**: `/health` reports a non-core component with its own state and
  the overall status degrades per the existing `overall` rule (`:102`).
- **M2 or defer**: **defer** — building a second implementation with no caller
  is the "abstraction ahead of a consumer" the brief forbids.
- **Test / rollback**: a unit test with a stub probe; rollback is deleting the
  adapter.

### D-21 — `websocket.event_buffer` is validated and never read

- **Where**: declared at `crates/engine/src/config.rs:62`, validated `> 0` at
  `:228-230`, present in `config/dev.toml:32` as `256`. Read by **nothing** in
  `crates/engine-server/src/` or `crates/engine-api/src/`; the session buffer
  is not sourced from it, and `DEFAULT_JOURNAL_CAPACITY = 512`
  (`crates/engine-server/src/ws/hub.rs:21`) is likewise a constant.
- **Impact**: a configuration knob that changes nothing. An operator who raises
  it sees no effect, which is worse than not offering it.
- **For M3**: it is a small, self-contained trap. Either it becomes real or it
  is removed; leaving it is how configuration surface rots.
- **Severity S4 / Priority P2**
- **Blocked by**: D-05 (the same question for the journal constant).
- **Fix**: either wire it to the session outbound buffer and the journal
  capacity, or delete the key and the validation with it.
- **Acceptance**: a config test proves the value has an observable effect, or
  the key is gone from `dev.toml`, the struct and the docs.
- **M2 or defer**: **defer** — no user-visible failure, and deleting a config
  key is an interface change of its own.
- **Test / rollback**: a config test; rollback restores the key.

---

## 4. Risk register additions (M3)

Continues R-1…R-6 in `docs/M2_TECHNICAL_DEBT_AUDIT.md`. Recorded now so the M3
decisions can be judged against a pre-committed list.

| Risk | Trigger | Consequence | Mitigation planned |
| --- | --- | --- | --- |
| R-7 The bus trait becomes a second protocol | a remote implementation is written before the boundary is ratified | two incompatible notions of "the event stream" | ADR-0008 ratifies the vocabulary first; D-14 decides the wire form after |
| R-8 Epoch churn from a second writer | a worker is allowed to publish and also to advance the epoch | clients resync constantly, replay becomes useless | the pump stays the sole sequence writer (`crates/engine-server/src/ws/pump.rs:1-15`); a publishing participant never sees a sequence |
| R-9 The debt register outgrows its use | D-xx accumulates items nobody schedules | the file becomes documentation theatre | each item names an owner milestone and a blocking condition; §5 states what is *not* carried |
| R-10 A backtest worker is attached before D-13 is fixed | ADR-0010 lands first | truncated history is processed as complete | D-13 is P1 and must close in the same milestone that first runs a worker |

---

## 5. Triage

### Fixed now (M2)

**Nothing in code.** The M2 output of this audit is documentation: this
register, `docs/M2_COMPATIBILITY_AUDIT.md`,
`docs/LEAN_INTEGRATION_PREREQUISITES.md`, and
[ADR-0008](adr/0008-cross-process-event-bus.md) as a **Proposed** decision
awaiting ratification. No code, proto, test or config was modified.

The one *decision* closed in M2 is D-04's: the boundary question is answered by
ADR-0008 rather than left open. Implementation is explicitly not part of it
(`docs/adr/0008-cross-process-event-bus.md:132-146`).

### Deferred, with the gate that unblocks each

| Item | Unblocked by | Owner milestone |
| --- | --- | --- |
| D-02 auth | a third listener that needs a credential | M3, with A1 |
| D-04 bus implementation | ADR-0008 ratified by captain/user | M3 at the earliest |
| D-13 pump lag | nothing — schedule it | M3, **before** any worker runs |
| D-14 wire form | ADR-0008 ratification | M3/M5 |
| D-15 clock | ADR-0012 ratified | M3 |
| D-18 separated order types | the backtest milestone | M3 |
| D-19 WS minor version | a review window for a behaviour change | M3 |
| D-16, D-17, D-20 | a second live component | M5 |
| D-21 dead config | D-05 | M3 or M4 |

### Not carried

- **Storage, trading, MT5 implementation.** Excluded by the brief, not
  deferred. `docs/DATA_SCHEMA.md:3` remains "design only"; no
  `quant.v1.trading` service exists.
- **LEAN porting.** ADR-0009 rejects LEAN as the event engine and retains it
  "as a reference only" (`docs/adr/0009-backtest-engine-selection.md:40-44`).
- **A general abstraction layer.** ADR-0008 Option C is a trait expressed in
  `EngineEvent` and nothing more; the brief forbids going further ahead of a
  consumer.

---

## 6. What this register does not claim

- It does not claim any of these are scheduled. "M3" means the milestone that
  first needs it.
- It does not claim the 174-case suite covers any of it. The suite is green and
  tests single-process behaviour. No test was written for this document because
  it changes no code.
- It does not reopen ADR-0008's decision. §2 (D-04) and §5 cross-reference it;
  they do not restate or revise it.

No code has been modified. Phase 2 hands four documents to review: the audit,
the prerequisites, this register, and ADR-0008.
