# LEAN Integration Prerequisites

- Status: **complete (Phase 2 gate)**
- Date: 2026-12-08
- Milestone: M2
- Inputs: `docs/M2_COMPATIBILITY_AUDIT.md`, [ADR-0008](adr/0008-cross-process-event-bus.md),
  `docs/adr/0009-backtest-engine-selection.md`, `docs/PLUGIN_SPEC.md`,
  `docs/ARCHITECTURE.md`, and the source anchors cited below.
- Baseline: `edbbd63`

What this document is: the checklist that must be true before an
independent-process QuantConnect LEAN worker can hold a **live** connection to
the platform — subscribe to events, publish order intents, report health.

What it is not: a plan to integrate LEAN. ADR-0009 rejects LEAN as this
platform's event engine and retains it "as a reference only"
(`docs/adr/0009-backtest-engine-selection.md:40-44`). Everything below applies
to any out-of-process participant; the LEAN name is used because the brief
names it.

---

## 0. Three roles, one boundary

A LEAN worker can occupy three different positions, and they have very
different prerequisites. Conflating them is the main source of confusion this
document removes.

| Role | What crosses the boundary | Prerequisite set |
| --- | --- | --- |
| **R1 — Batch backtest** | a run request in, a result artefact out | §2.1 only. **Already satisfied.** |
| **R2 — Data/broker connector** | ticks and fills in, order requests out, over the platform protocol | the §2 baseline + §3 A1, A2, A5 |
| **R3 — Live strategy** | subscribes to events, publishes intents, participates in the replay window | the §2 baseline + §3 A1…A6 |

R1 needs no platform interface at all, by design:
`docs/adr/0010-backtest-worker-isolation.md:37-42` fixes a separate OS process
with newline-delimited JSON on stdio and "no pickle, anywhere". That decision
is already made and needs no prerequisite from this document.

R2 and R3 are what §3 is about.

---

## 1. What "already satisfied" has to mean

A prerequisite counts as satisfied only if a *currently existing* code path
enforces it, not if a document describes it. By that standard 2.2, 2.5 and 2.6
are satisfied by code that runs today; 2.3 and 2.4 are satisfied by what the
manifests *forbid* (an absence a build would catch); 2.1 is satisfied by the
process model, which both the code and `docs/PLUGIN_SPEC.md:13-14` state.

---

## 2. (a) Already satisfied

### 2.1 The process boundary is already the platform's model

`docs/PLUGIN_SPEC.md:13-14`: "A plugin is a **separate process** that speaks the
platform protocol over a local transport. It is never a shared library loaded
into the engine." `docs/PLUGIN_SPEC.md:197` adds "The engine never links
plugin code" (isolation rules table at `:192-197`).

The code matches the intent: nothing in `crates/` links external strategy code,
and the only out-of-process participant today — the Python runtime — is a
separate process that talks gRPC
(`python/quant_runtime/src/quant_runtime/transport.py:1-6`). Adding a worker is
therefore *not* an architectural change.

### 2.2 There is a versioned, negotiated protocol

`crates/engine/src/protocol.rs:22` `negotiate()` rejects a blank client
identity and returns a `Negotiation`; `ProtocolRevision::CURRENT = { major: 1,
minor: 0 }` (`crates/engine/src/error.rs:108`) and
`crates/engine/src/error.rs:115-126` accepts `client.major == self.major &&
client.minor <= self.minor`, otherwise
`EngineError::ProtocolMismatch{...}`. The rule is written down at
`docs/API_SPEC.md:391`.

Consequence for a worker: it can declare what it speaks and be refused
cleanly, with no partial handshake.

### 2.3 The application layer is transport-free, so a second transport is addable

`crates/engine-api/src/lib.rs:3-6` states the layer contains "no `tonic`,
`axum`, `hyper` or protobuf types", and the manifest agrees:
`crates/engine-api/Cargo.toml:9-12` is exactly `quant-engine`, `tokio`,
`tracing`. `docs/ARCHITECTURE.md:113-114` states the rule the manifest proves.

A worker transport can therefore be added *beside* gRPC and WebSocket without
touching business code — which is precisely what makes the six gaps in §3
interface work rather than a rewrite.

### 2.4 The domain crate is dependency-light and broker-free

`crates/engine/src/lib.rs:29-33` exposes `config`, `error`, `health`,
`protocol`, `version`. `crates/engine/Cargo.toml:9-14` is `serde`, `toml`,
`thiserror`, `tracing`, `time`. There is no broker type to fight: grep for
`mod strategy|mod order|mod execution|mod risk|mod storage|mod broker` across
`crates/` returns **0 hits**.

Zero MT5 types exist in any Rust, proto or Python source — every MT5 mention is
prose, an example string, a credential key in the redactor
(`crates/engine-api/src/redact.rs:28,36`) or a test fixture. Nothing has to be
removed first (`docs/M2_COMPATIBILITY_AUDIT.md` §3.6).

### 2.5 The push channel has a replay contract with an epoch

`crates/engine-server/src/ws/hub.rs:186-228` implements `replay_after` with a
total order of outcomes: epoch mismatch → `Unavailable` (`:192-199`),
`resume_after > last_sequence` → `Unavailable` (`:200-205`), equality →
`UpToDate` (`:207-209`), `resume_after < evicted_before` → `Unavailable{oldest}`
(`:214-218`), else filtered `Messages` (`:220-227`).
`docs/adr/0007-epoch-required-for-resume.md` makes the epoch mandatory.

A worker that reconnects gets a defined answer rather than silent gaps — with
the one caveat recorded as C-02 in the audit, which is a pump-side defect, not
a protocol defect.

### 2.6 Sequence numbers have a single writer

`crates/engine-server/src/ws/pump.rs:1-15` states the invariant: "One writer
makes 'one published event, one sequence, one entry' a structural property
instead of a coincidence." The session loop does not journal
(`crates/engine-server/src/ws/session.rs:96-97`) and subscribes to `FrameBus`,
not `EventBus` (`:98,194`).

This is a prerequisite that is satisfied *and must stay satisfied*. Any future
participant has to fit inside it, not around it.

### 2.7 What is emphatically NOT satisfied

Recorded here so the section above cannot be misread:

| Prerequisite | State | Anchor |
| --- | --- | --- |
| An endpoint a worker can connect *to* | **absent** — the engine only serves | `crates/engine-server/src/grpc/service.rs:191` implements `system_service_server::SystemService`; generated clients exist (`crates/proto-gen/build.rs:44` sets `build_client(true)`) but only tests construct one (`crates/engine-server/tests/protocol_compat.rs:20`), so no production code dials a peer |
| Authentication of a worker | **absent** — `Origin` is the only gate | `crates/engine-server/src/ws/mod.rs:151`, debt D-02 |
| A second event subscriber that is not the pump | **absent by construction** | `crates/engine-server/src/ws/pump.rs:1-15` |
| An injectable clock | **absent** | `docs/adr/0012-injectable-clock.md:14-20` |
| Component-level lifecycle | **absent** — four process-wide phases only | `crates/engine-api/src/events.rs:60-65` |

---

## 3. (b) Required interface changes

Each item names the **smallest change that suffices**. "Smallest" is load-
bearing: the brief forbids building a full abstraction layer ahead of a
consumer. Where a change is smaller as a decision than as code, the decision is
the deliverable.

### A1 — A worker-facing endpoint contract (blocker for R2 and R3)

**What is missing.** `docs/PLUGIN_SPEC.md:91-96` specifies `[transport]
mode = "grpc"`, `bind = "127.0.0.1:0"`, and a supervisor that allocates the
port and passes it as `QUANT_PLUGIN_ENDPOINT`; `:177` requires the plugin to
"Bind only the endpoint given in `QUANT_PLUGIN_ENDPOINT`." None of that exists:
`crates/engine-server` is a server, `python/quant_runtime` is a client
(`python/quant_runtime/src/quant_runtime/client.py:69`), and no code allocates a
plugin port.

**Smallest sufficient change.** Not a new service. A new **decision record**
fixing which side binds and which side dials, and — if the engine dials — the
single place that allocates and records the endpoint. The wire contract can
reuse `quant.v1.events` and `quant.v1.system` unchanged for R2; only the
`[transport]` direction is undefined.

**Why it can't be smaller.** Without it there is no address to connect to, and
both `docs/PLUGIN_SPEC.md` and
`docs/adr/0010-backtest-worker-isolation.md` assume an address exists.

**ADR needed:** one ADR, not yet numbered — *plugin transport direction and
endpoint ownership*. Not written in M2; it belongs to the milestone that builds
the supervisor (M5 per `docs/PLUGIN_SPEC.md:3-5`).

### A2 — Authentication of a non-browser participant (blocker for R2 and R3)

**What is missing.** The push channel checks `Origin` and nothing else
(`crates/engine-server/src/ws/mod.rs:151`). No RPC carries a credential
(`proto/quant/v1/common.proto:72` `RequestContext` has no auth field). Filed as
D-02 in `docs/M2_TECHNICAL_DEBT_AUDIT.md`.

**Smallest sufficient change.** One token, checked in one middleware, on both
transports. The redactor already knows how to keep such a value out of logs
(`crates/engine-api/src/redact.rs:28,36`), so the secret-handling half exists.

**Why it can't be smaller.** `docs/adr/0010-backtest-worker-isolation.md`
rejects a TCP transport partly because it "opens a network listener that must
then be authorised". The same objection applies to any worker listener. The
platform has exactly two ports by design (`docs/ARCHITECTURE.md:88-90`); a
third needs a reason and a credential.

**ADR needed:** covered by the existing security debt; no new ADR required if
D-02 is fixed as filed.

### A3 — Event participation without breaking single-writer sequencing

**What is missing.** Exactly one consumer can exist: the pump
(`crates/engine-server/src/ws/pump.rs:38`). A second subscriber that publishes
would either duplicate sequence numbers or bypass the journal.

**Smallest sufficient change.** Naming the participant's role. Two admissible
shapes, both small:

1. **Read-only participant** — subscribes through a boundary that gives it the
   same `EngineEvent` stream and no publish right. No sequencing change.
2. **Publishing participant** — publishes into the existing bus; the pump
   remains the only writer of sequence numbers; the participant never sees or
   assigns a sequence.

The decision itself is [ADR-0008](adr/0008-cross-process-event-bus.md): Option C,
a transport-neutral bus trait expressed only in `EngineEvent`, with the current
concrete `EventBus` (`crates/engine-api/src/events.rs:81`) as the local
implementation. The ADR is **Proposed** and requires ratification before any
code cites it as binding (`docs/adr/0008-cross-process-event-bus.md:124-130`).

**Why it can't be smaller.** A worker that cannot receive events is not a live
participant; a worker that assigns its own sequence numbers breaks the invariant
the resume protocol depends on.

**ADR needed:** ADR-0008. **Written, not ratified, not implemented.**

### A4 — An injectable clock (blocker for determinism, not for connection)

**What is missing.** Six production sites read the ambient clock. The verified
list is the table at `docs/adr/0012-injectable-clock.md:14-19`:
`crates/engine-api/src/context.rs:136` (uptime via `OnceLock<Instant>`),
`crates/engine-api/src/context.rs:148` (audit timestamp),
`crates/engine-api/src/usecases/mod.rs:106` (latency),
`crates/engine-server/src/grpc/service.rs:452` (request timestamp),
`crates/engine-server/src/ws/session.rs:136` (ping schedule), and
`crates/engine-server/src/ws/session.rs:137,145,166,170,251` (idle / last-seen).
Test files read `Instant::now()` too and are correctly excluded. Epoch
construction is no longer a clock site: ADR-0017 switched it to an
operating-system random source.

**Smallest sufficient change.** One clock trait with two implementations (real,
fixed), injected at the composition root. `docs/adr/0012-injectable-clock.md`
already specifies the enforcement: a `/health` timestamps-advance test, a
`FixedClock` determinism test, and a grep-level CI assertion that
`SystemTime::now()`/`Instant::now()` appear only inside clock implementations.

**Why it can't be smaller.** A worker replaying a session needs the same epoch
and the same timestamps twice; ambient time makes that impossible.

**ADR needed:** ADR-0012, **Proposed**.

### A5 — Component-level health and lifecycle (blocker for R3 operations)

**What is missing.** `LifecycleEvent` is `{ phase, detail }`
(`crates/engine-api/src/events.rs:60-65`) with four process-wide phases emitted
from the composition root (`crates/engine-server/src/main.rs:41,67,81,86`).
`HealthProbe` is a trait (`crates/engine-api/src/usecases/mod.rs:55`) but the
only implementation is `CoreOnlyProbe` (`:131`).

**Smallest sufficient change.** Not a state machine. A `component` field on the
existing event type, and one `HealthProbe` implementation that forwards an
external component's reports into the existing `HealthSnapshot`
(`crates/engine/src/health.rs:57`). `docs/PLUGIN_SPEC.md:157` already promises
the UI that plugin states appear on the `SYSTEM` push channel; the missing
piece is the field that says *which* component.

**Why it can't be smaller.** Without it, a crashed worker is indistinguishable
from a healthy process in `/health` and on the push channel.

**ADR needed:** none if the field is additive; an ADR if the phase vocabulary
itself changes.

### A6 — Separated order intent / broker order / fill (blocker for R3 trading)

**What is missing.** `OrderStatus` (`proto/quant/v1/events.proto:97-106`)
carries `order_id`, `state`, `filled_quantity`, `average_price`, `reason` — one
message that cannot express "these two fills arrived at these two prices". No
intent type and no fill-report wire type exist.

**Smallest sufficient change.** A new package, `quant.v1.backtest`, holding
`OrderIntent`, `BrokerOrder`, `FillReport`, leaving `events.proto` untouched and
`OrderStatus` unchanged as the UI aggregate view. This is already the decision
recorded at `docs/backtest/BACKTEST_DOMAIN_MODEL.md:29-34`, with `FillReport`'s
fields at `:111-120`, and the pipeline at
`docs/backtest/EXECUTION_MODEL_SPEC.md:1-40`.

**Why it can't be smaller.** A worker that can only emit an aggregate cannot be
audited against the venue's own reports; `docs/DATA_SCHEMA.md:123-135` already
requires one row per fill.

**ADR needed:** none new — the decision exists in the backtest planning set.
It becomes an ADR if the package is promoted to a stable contract.

---

## 4. (c) Non-goals

### For M2

- **No IPC implementation.** `docs/adr/0008-cross-process-event-bus.md:132-146`
  fixes the list: no IPC, no broker, no bus serialization beyond the WS
  journal, no `EngineEvent`/`BUS_CAPACITY` change, no trait in code.
- **No plugin supervisor** (`docs/PLUGIN_SPEC.md:3-5` defers it to M5).
- **No LEAN port.** No LEAN source, no .NET runtime, no C# build anywhere in
  this repository. ADR-0009's CI check — "no `nautilus*` or `vectorbt`
  dependency appears in any `Cargo.toml`"
  (`docs/adr/0009-backtest-engine-selection.md:83-84`) — is the pattern any
  future check would follow.
- **No new large dependency.** `crates/engine-api` keeps exactly three
  (`Cargo.toml:9-12`); the domain crate keeps five (`:9-14`).
- **No storage, trading or MT5 implementation.** Explicitly excluded by the
  brief; `docs/DATA_SCHEMA.md:3` remains "design only".

### For M3

- **No live trading path.** A backtest worker can be attached in M3 (ADR-0010);
  an order intent that reaches a venue cannot.
- **No third transport.** stdio for batch workers (ADR-0010), gRPC/WS for the
  existing pair; a worker listener waits for A1 + A2.
- **No abstraction layer ahead of a consumer.** The bus trait is ratified or
  not; it is not built speculatively in code before a second participant
  exists.

---

## 5. Verdict

| Role | Can it be attached today? | Where it stops |
| --- | --- | --- |
| R1 — batch backtest | **Interface-wise yes**; no worker exists | needs only the ADR-0010 stdio contract implemented |
| R2 — connector | **No** | A1 (endpoint), A2 (auth) |
| R3 — live strategy | **No** | A1, A2, A3, A5, A6; A4 for reproducibility |

Every one of those is an interface or decision gap. **None of them requires
rewriting an existing producer or consumer** — the audit's central finding
(`docs/M2_COMPATIBILITY_AUDIT.md` §3.8). That is the sense in which the M2
architecture is compatible: it is not yet capable, but it is not obstructed.

No code, proto, test or config was modified. No test was run for this document;
it changes no code.
