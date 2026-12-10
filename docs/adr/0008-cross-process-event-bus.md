# ADR-0008 — The event bus stays in-process, behind a trait expressed in `EngineEvent`

- Status: Accepted
- Date: 2026-12-08
- Accepted: 2026-12-08 (option C, Hybrid Trait; architecture decision only — no implementation in M2)
- Milestone: M2 (event bus boundary)

## Context

The bus is one concrete type. `EventBus` (`crates/engine-api/src/events.rs:81`)
holds a `tokio::sync::broadcast::Sender<EngineEvent>` (`:82`) with a ring of
`BUS_CAPACITY = 1024` (`:25`); `EventStream` (`:161`) is the only subscription
type. Neither is a trait, neither serializes, and neither can leave the process.

`docs/M2_TECHNICAL_DEBT_AUDIT.md:147` records this as **D-04, S2/P0** and names
it the most important decision of the milestone. The same document pre-commits
the two risks this decision is judged against: **R-4**, the abstraction must not
become the new coupling by exposing a transport concept (`:293`), and **R-5**,
cross-process support must not make a single-user desktop install heavier
(`:294`).

The blast radius today is small and countable:

| Direction | Sites |
| --- | --- |
| Consumers of `EventBus` | exactly one — `crates/engine-server/src/ws/pump.rs:38` |
| Producer: lifecycle | four phases — `crates/engine-server/src/main.rs:41,67,81,86` |
| Producer: audit log | one site — `crates/engine-server/src/grpc/service.rs:82` |
| Not a bus consumer | the per-session loop consumes `FrameBus` (`crates/engine-server/src/ws/session.rs:98,194`) |

The pump is also the sequence authority. It is the single writer of the replay
journal by design (`crates/engine-server/src/ws/pump.rs:1-15`): one published
event becomes one sequence and one entry, and the sequence ring and its epoch
both live in `crates/engine-server/src/ws/hub.rs` (`DEFAULT_JOURNAL_CAPACITY`
`:21`, `new_epoch` `:53`). ADR-0017 later changed epoch construction from
`pid + nanos + seq` to an operating-system random source, but its scope is still
this process only. No bus option may take that away, because
`docs/adr/0007-epoch-required-for-resume.md` already makes the position
meaningless without its epoch.

Two further facts bound the choice. `crates/engine-api/Cargo.toml:10-12` depends
on exactly `quant-engine`, `tokio` and `tracing` — no serde, no protobuf, no
transport — and `docs/ARCHITECTURE.md:113-117` states that nothing in
`engine-api` may mention a transport type. An option that serializes bus events
inside `engine-api` breaks the layering rule to serve a participant that does not
exist yet.

Finally, `EngineEvent` (`crates/engine-api/src/events.rs:29-36`) is a closed enum
carrying `HealthSnapshot` from the domain crate (`:17`), and its lag behaviour is
a property of a local ring: `BusError::Lagged` reports dropped events per
subscriber (`:69-77`). Ordering and completeness are local guarantees today, and
any claim that they survive a process boundary has to be made deliberately.

## Decision

Three boundary options were on the table:

| Option | Shape | Blast radius today | Cost of being wrong |
| --- | --- | --- | --- |
| **A — in-process only** | `broadcast` stays; a bridge is invented later | none | the contract is invented under deadline |
| **B — cross-process first** | the bus moves behind an IPC transport | every producer and consumer rewritten | a mandatory daemon in every install |
| **C — hybrid** | a trait over `EngineEvent`; broadcast is local | one trait; no call site rewritten | a trait that can drift from IPC needs |

**Option C is chosen, under the constraints below.**

C is the only option that decides the boundary without charging the default
deployment for it. The local path is the broadcast send that exists today
(`events.rs:105`) plus one `AtomicU64` increment (`:83,106`); nothing in the
default config, binary or dependency graph changes. A is rejected because it
records no boundary at all: the first out-of-process participant
(`docs/PLUGIN_SPEC.md:13`, "a plugin is a separate process") would then define
the contract by accident, which is exactly the rewrite D-04 predicts
(`docs/M2_TECHNICAL_DEBT_AUDIT.md:153-155`). B is rejected because it pays R-5
in full — a mandatory listener and a serialization version — for a participant
that M2 is forbidden to build.

### Why C satisfies the acceptance bar

D-04's acceptance is explicit (`docs/M2_TECHNICAL_DEBT_AUDIT.md:162-164`): the
ADR must decide rather than list, the implementation must keep every existing
test green, and the in-process path must not be made slower by the abstraction.

- **Tests stay green because nothing moves.** The one production consumer
  (`ws/pump.rs:38`), the four lifecycle emissions (`main.rs:41,67,81,86`) and the
  audit-log producer (`grpc/service.rs:82`) keep calling the concrete `EventBus`
  and its existing methods. No signature they use changes, so no test that
  exercises them can change behaviour.
- **The local path is not slower because it is unchanged.** `publish` stays a
  broadcast send plus one relaxed atomic increment (`events.rs:105-107`); the
  trait adds no hop, no allocation and no channel to that path.
- **No mandatory dependency.** `crates/engine-api/Cargo.toml:10-12` keeps exactly
  `quant-engine`, `tokio` and `tracing`.

If a later implementation cannot meet all three, C has failed and the honest
outcome is to fall back to the concrete type and reopen this decision — not to
declare the abstraction free.

No test was run for this ADR: it changes no code, no proto, no test and no
config, so there is nothing for a suite to observe. The claim above is about the
follow-up's acceptance bar, and the follow-up is where it must be demonstrated.

### Constraints that make C admissible

1. **`EngineEvent` is the whole vocabulary.** Trait methods take and return
   `EngineEvent` (`events.rs:29-36`) and nothing else: no `Message`, `Topic`,
   `Envelope`, `Channel`, `Ack` or `Broker`. A broker or transport type in
   `crates/engine-api` is a review finding (R-4).
2. **The concrete type stays.** `EventBus` keeps its current API — `publish`
   (`:105`), `log` (`:111`), `health` (`:121`), `lifecycle` (`:126`),
   `subscribe` (`:135`), `published` (`:143`), `subscriber_count` (`:149`) — and
   *is* the local implementation. The trait is added beside it, never instead of
   it, so the first step rewrites no call site and cannot regress the pump
   (`ws/pump.rs:38`) or the four lifecycle emissions.
3. **No `dyn` in the publish path, no async trait.** The local subscriber keeps
   compiling against the concrete type, or against a generic parameter that
   monomorphises to it. A boxed or `dyn` bus is allowed only after a measurement
   shows it is below noise, and that measurement is the acceptance for the
   follow-up, not an assertion in this document.
4. **No new dependency in `engine-api`.** Serialization, framing, addressing and
   retry belong to a future adapter crate that depends on `engine-api`; the
   dependency never points the other way (`ARCHITECTURE.md:113-117`).
5. **Sequencing stays with the journal.** The bus trait carries no sequence, no
   epoch, no replay and no acknowledgement. Those live in `ws/hub.rs:21,53` and
   remain governed by ADR-0007. A cross-process consumer that needs a position
   asks the journal, not the bus.

### Ratification record

Status was **Proposed** throughout M2 and became **Accepted** on 2026-12-08,
when the project owner approved **option C (Hybrid Trait)** and set the
following boundary on what that approval means. The record is quoted here
because later milestones must not widen it by re-reading the decision:

- What is approved is the **architecture decision**, not a code change.
  Acceptance does not assert that the trait, an adapter or a transport exists.
- **M2 implements nothing from this ADR.** No cross-process bus, no NATS, no
  Redis or other message middleware, no new crate, no new listener.
- The bus keeps today's local broadcast behaviour: `EngineEvent` unchanged,
  `BUS_CAPACITY` unchanged, `EventBus`'s concrete type unchanged at the
  composition root.
- Sequence-number and epoch authority stays where it is — the journal, under
  ADR-0007. A cross-process implementation may never acquire its own numbering.
- No speculative abstraction. A trait may only be introduced when a second
  process actually needs it; a trait with one implementation and no consumer is
  forbidden by the milestone brief, and this ADR may not be cited to justify one.

### Deferred implementation (tracked, not scheduled in M2)

The implementation is a **named future obligation**, owned by the milestone that
first needs it rather than by M2:

- **Trigger:** the M4 market-data centre is the first component that needs
  events to cross a process boundary. The trait work must complete **before**
  that centre ships, not after.
- **Deliverables at that time:** a minimal `EventBus` trait (publish/subscribe
  only, §Mitigation), one local adapter that reproduces today's behaviour
  exactly, a compatibility test suite proving both adapters pass the same
  contract, and a performance regression showing the local publish path within
  noise of the M2 baseline (`docs/performance/M2_BASELINE.{md,json}`).
- **Gates:** the follow-up task carries its own rollback (see §Rollback) and may
  not be started as part of M3.

TODO(M4): link the follow-up task id here once it exists in the tracker; until
then this section is the tracker entry.

### What M2 does not build

- No IPC implementation of the bus. No socket, pipe or shared-memory transport.
- No broker — no NATS, Redis, ZeroMQ, MQTT or equivalent, and no new crate.
- No serialization of bus events beyond what the WebSocket journal already does
  (`crates/engine-server/src/conversion.rs`, `crates/engine-server/src/ws/codec.rs`).
- No change to `EngineEvent`, no new event kind, no change to `BUS_CAPACITY`.
- No trait in code: M2 delivers this decision record only. The trait is a
  separate follow-up task with its own tests, and no existing code depends on it.
  Accepting this ADR did not lift this line — see §Ratification record.

This narrows D-04's fix line (`docs/M2_TECHNICAL_DEBT_AUDIT.md:158-161`), which
expects the trait to be implemented in the same step. The narrowing is
deliberate: a trait added before any second process exists is surface with no
consumer, and the M2 brief forbids building the abstraction layer ahead of need.
The follow-up named in §Rollback carries the implementation and its evidence.

## Consequences

### Positive

- One consumer and two producer kinds are all the seam has to preserve today, so
  C costs one trait definition and no rewrite, now or at the first integration.
- The default deployment stays local-first: same binary, same config, no daemon,
  no listener, no dependency (R-5 satisfied).
- The boundary is decided before the first out-of-process participant can invent
  its own contract, and it is decided in `EngineEvent` terms only (R-4).
- The journal keeps sole ownership of sequence and epoch, so a future IPC bus
  cannot fork the numbering authority that ADR-0007 depends on.

### Negative

- A trait with one implementation is speculative surface. It can drift from what
  an IPC consumer actually needs, and nothing in M2 exercises it.
- C fixes *where* the hard problem lives, not the problem. `EngineEvent` is a
  closed enum over domain values (`events.rs:17,29-36`); a cross-process
  implementation needs a versioned wire form and a version-compatibility rule,
  and this ADR deliberately does not design them.
- Two implementations eventually mean two behaviour profiles. `BusError::Lagged`
  (`:69-77`) is a local ring property; a remote implementation has different
  drop, ordering and reconnect semantics that this decision does not specify.
- The pump's lag window is already an S2 conflict — a lagging pump makes replay
  claim the client is up to date — and any additional consumer class on the same
  ring widens it rather than narrowing it.

### Mitigation

- Nothing is added to code until a second process exists or a task needs it.
  Until then this ADR is the only artifact, so there is no abstraction to rot.
- When the trait is added it stays minimal: `publish(EngineEvent)` and
  `subscribe()`. A third method is a review finding that reopens this ADR.
- The follow-up acceptance is: every existing suite unchanged and green, and a
  benchmark showing the local publish path within noise of today's. If it is not
  within noise, the follow-up must fall back to the concrete type and reopen
  this decision — C is not permitted to win by assertion.
- ADR-0003 keeps the wire schema, ADR-0007 keeps the position, and this ADR may
  not be cited to serialize bus events into either.

## Rollback

This ADR is documentation only. Rollback is deleting
`docs/adr/0008-cross-process-event-bus.md` (or reverting the single docs commit
that adds it). No code, proto, test or configuration references it, so the
revert has no runtime effect and needs no test run.

Any follow-up implementation must carry its own rollback in its own task:
restore the concrete `EventBus` at the composition root
(`crates/engine-api/src/app.rs:18,48`), delete the trait and the IPC adapter,
and prove the revert with the suite that existed before the change. This ADR
grants no permission to implement anything.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| **A — in-process only** | Cheapest today, records nothing. The second process defines the contract under deadline; D-04 predicts that rewrite (`docs/M2_TECHNICAL_DEBT_AUDIT.md:153-155`) |
| **B — cross-process first** | A listener, a serialization version and a new dependency become mandatory on every install, desktop included (R-5, `:294`) |
| Trait carrying sequence and replay | Duplicates the journal's authority (`ws/hub.rs:21,53`) — two sources of truth for a position ADR-0007 ties to its epoch |
| Serialize `EngineEvent` now | Invents a version-compatibility contract with no consumer — the mistake ADR-0005 rejects for the schema |
