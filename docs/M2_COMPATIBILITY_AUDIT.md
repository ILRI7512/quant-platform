# M2 — Architecture Compatibility Audit

- Status: **complete (Phase 2 gate)**
- Date: 2026-12-08
- Milestone: M2
- Baseline: `quant-platform` @ `edbbd63`, `cargo test --workspace` → **exit 0**, 174 cases
- Inputs: every crate under `crates/`, `proto/quant/v1/*.proto`,
  `python/quant_runtime/src/`, `config/dev.toml`, and the design documents
  `docs/ARCHITECTURE.md`, `docs/DATA_SCHEMA.md`, `docs/PLUGIN_SPEC.md`,
  `docs/API_SPEC.md`, `docs/SECURITY.md`.

Scope: a read-only audit of what the M2 architecture would have to change if an
independent-process QuantConnect LEAN worker were attached later. It answers
seven questions, records the conflicts it finds with a severity, and separates
what is a real coupling from what is a name in a comment. No code, proto, test
or config was modified to produce it, and no LEAN code was ported.

---

## 1. Method

1. Read every source file under `crates/` — domain (`quant-engine`),
   application (`quant-engine-api`), transport (`quant-engine-server`),
   generated (`quant-proto`) — and every protobuf contract.
2. Read the Python runtime in full: `transport.py`, `models.py`, `client.py`,
   `errors.py`, `__main__.py`.
3. Ran the baseline suite to establish the starting point:
   `cargo test --workspace` → **exit 0**, 174 cases.
4. Grepped for `(?i)mt5|metatrader` (39 hits, §3.6) and for
   `\blean\b|quantconnect` — **zero** in Rust, proto, Python, Web or config;
   every mention is inside `docs/adr/0009-backtest-engine-selection.md` (§3.7).
   Also grepped for module declarations of the subsystems the brief names:
   `mod strategy|mod order|mod execution|mod risk|mod storage|mod broker`
   → **0 hits**.
5. Confirmed `crates/` contains exactly four crates: `engine`, `engine-api`,
   `engine-server`, `proto-gen`.
6. Traced every producer and consumer of the event bus, and every site that
   assigns a sequence number.

Measured state at audit time:

| Check | Result |
| --- | --- |
| `cargo test --workspace` | pass, exit 0, 174 cases |
| `git status --porcelain` | `M docs/ARCHITECTURE.md` plus untracked `docs/adr/0008…0012`, `docs/backtest/` and these three Phase 2 documents |
| `HEAD` | `edbbd63` |
| Crates | 4 |
| Protobuf packages | `quant.v1.common`, `quant.v1.system`, `quant.v1.events` — three |
| RPCs served | 6, all read-only (`proto/quant/v1/system.proto:99-109`) |

---

## 2. What actually exists

The audit's first finding is a negative one, and it dominates every answer
below: **six of the ten subsystems named in the table below do not exist as
code.** Of the five the brief asks about by name — strategy, data, event,
order, execution — only the event path exists.

| Subsystem | State | Evidence |
| --- | --- | --- |
| Event bus | Real, in-process | `crates/engine-api/src/events.rs:81` |
| Push channel (WS) | Real | `crates/engine-server/src/ws/mod.rs:113` |
| Request channel (gRPC/gRPC-Web) | Real, 6 read-only RPCs | `proto/quant/v1/system.proto:97-109` |
| Health / lifecycle | Real, process-wide only | `crates/engine/src/health.rs:57`, `crates/engine-server/src/main.rs:41-86` |
| Strategy | **Does not exist** | 0 `mod strategy` in `crates/` |
| Order | **Does not exist** | 0 `mod order`; only `OrderStatus` in `proto/quant/v1/events.proto:97-106` |
| Execution | **Does not exist** | 0 `mod execution` |
| Risk | **Does not exist** | 0 `mod risk` |
| Storage | **Does not exist** | 0 `mod storage`; `docs/DATA_SCHEMA.md:3` "design only" |
| Plugin supervisor | **Does not exist** | `docs/PLUGIN_SPEC.md:3-5` "specification only … the supervisor that loads plugins is M5" |

`crates/engine/src/lib.rs:29-33` exposes `config`, `error`, `health`,
`protocol`, `version` and nothing else. `crates/engine-api/src/lib.rs:20-24`
exposes `app`, `context`, `events`, `redact`, `usecases`. The absence is not an
omission in this document — it is the single most important compatibility fact
in it, because a subsystem that does not exist cannot be coupled to anything.

Dependency direction, verified and still acyclic:

```
quant-proto  ←  quant-engine-server
quant-engine  ←  quant-engine-api  ←  quant-engine-server
```

`crates/engine-api/Cargo.toml:9-12` depends on exactly `quant-engine`, `tokio`
and `tracing`. There is no `serde`, no `prost`, no `tonic` and no `axum` in the
application layer, which is what makes the layering rule at
`docs/ARCHITECTURE.md:113-114` true rather than aspirational.

### Dependency edges between the five named subsystems

The brief asks specifically about strategy → data → event → order → execution.
Only two of the ten possible directed edges have any representation at all, and
neither is code:

| Edge | State | Evidence |
| --- | --- | --- |
| event → push channel | **implemented** | `crates/engine-server/src/ws/pump.rs:38` subscribes; `crates/engine-server/src/ws/session.rs:497` converts |
| order → UI (aggregate only) | **proto shape only** | `proto/quant/v1/events.proto:97-106` `OrderStatus`, emitted by nobody |
| strategy → event | **absent** | no strategy module; grep `mod strategy` in `crates/` → 0 |
| data → event | **absent** | `MarketTick` defined (`proto/quant/v1/events.proto:73-82`), never emitted (`:70-72`) |
| strategy → order | **absent** | no strategy module, no intent type |
| order → execution | **absent** | no `mod order`, no `mod execution` |
| execution → fill | **absent on the wire** | row shape only, `docs/DATA_SCHEMA.md:123-135` |
| fill → event | **absent** | no fill-report message; `OrderStatus.filled_quantity` is the only trace |

The consequence for compatibility is the one repeated throughout this audit: a
subsystem that does not exist cannot be coupled, so the LEAN question reduces to
the two edges that *are* implemented — the event bus and the push channel.

---

## 3. The seven questions

The seven are 3.1 – 3.6 and 3.8. Section 3.7 is a note on how little LEAN
appears in the tree, recorded because it removes a whole class of risk from
3.8.

### 3.1 Do strategies depend on a concrete engine?

There is no strategy code, so there is no dependency to measure. The nearest
thing to a strategy contract is the Python type layer, and it is deliberately
engine-agnostic: `python/quant_runtime/src/quant_runtime/models.py:1-6` states
that nothing there imports protobuf or gRPC and that "Strategy code and future
connectors are written against these types."

**Verdict: no coupling exists.** The risk is prospective: the first strategy
written will bind to whatever object model it is handed, which is an M6
question, not an M2 one.

### 3.2 Data

No market-data path exists. `MarketTick`
(`proto/quant/v1/events.proto:73-82`) is a defined shape the engine never
emits: the comment at `:70-72` says "The engine emits nothing on
CHANNEL_MARKET". `docs/DATA_SCHEMA.md:3` fixes the storage *shape* and states
that M0 reads and writes no database.

Between subsystems, the only data edge that exists today is the one the push
channel carries: protobuf messages built by
`crates/engine-server/src/ws/session.rs:497` from `EngineEvent` values.

### 3.3 Is the event bus coupled? How badly?

The bus is a concrete type over `tokio::sync::broadcast`, not a trait:

- `crates/engine-api/src/events.rs:81` `pub struct EventBus`, holding
  `sender: broadcast::Sender<EngineEvent>` (`:82`) and
  `published: Arc<AtomicU64>` (`:83`).
- `EventStream` (`:161`) is the only subscription type.
- `BUS_CAPACITY = 1024` (`:25`) is a compile-time constant.

The blast radius is small enough to enumerate exactly:

| Direction | Sites | Anchor |
| --- | --- | --- |
| Consumer | one | `crates/engine-server/src/ws/pump.rs:38` |
| Producer: lifecycle | four | `crates/engine-server/src/main.rs:41,67,81,86` |
| Producer: audit log | one | `crates/engine-server/src/grpc/service.rs:82` |
| Not a bus consumer | per-session loop uses `FrameBus` | `crates/engine-server/src/ws/session.rs:98,194` |

The pump is a **single writer** by design, and that design is load-bearing:

> "One writer makes 'one published event, one sequence, one entry' a structural
> property instead of a coincidence." — `crates/engine-server/src/ws/pump.rs:1-15`

The sequence ring and its epoch live beside it in
`crates/engine-server/src/ws/hub.rs` (`DEFAULT_JOURNAL_CAPACITY = 512` at `:21`,
`new_epoch` at `:53`), and `docs/adr/0007-epoch-required-for-resume.md` makes a
position meaningless without that epoch. ADR-0017 later replaced the old
`pid + nanos + seq` derivation with an operating-system random source; the
process-local meaning is unchanged.

So the coupling is real but *narrow*: one consumer, two producer kinds, and a
single-writer discipline that any cross-process option has to preserve rather
than replace. That is the input to
[ADR-0008](adr/0008-cross-process-event-bus.md).

### 3.4 Are order intent, broker order and fill separated?

**No, and the separation exists only at the row level of a design document.**

| Layer | Representation | Anchor |
| --- | --- | --- |
| Wire | one `OrderStatus` message carrying `order_id`, `state`, `filled_quantity`, `average_price`, `reason` | `proto/quant/v1/events.proto:97-106` |
| Row (design only) | `order` with `client_order_id` "Strategy's own id, for idempotency" and `broker_order_id` "Assigned by the venue" | `docs/DATA_SCHEMA.md:104-121` |
| Row (design only) | `fill`, where "A partial fill is a second row, not an update" | `docs/DATA_SCHEMA.md:123-135` |
| Intent | **nowhere** — no table, no message | — |

`OrderStatus` is an aggregate view: it can say "this order is half filled" but
not "these two fills arrived at these two prices". A strategy that needs fill
identity cannot get it from the wire. The design documents now plan a
`quant.v1.backtest` package for the separated types
(`docs/backtest/BACKTEST_DOMAIN_MODEL.md:29-34`), explicitly leaving
`OrderStatus` unchanged as "the UI aggregate view" — the same conclusion this
audit reaches independently, and the reason it is a deferred item rather than a
conflict.

### 3.5 Is engine lifecycle independent?

**No. Lifecycle is process-wide, and exactly one component can stop on its
own.**

- Four phases are emitted, all from the composition root:
  `starting` (`crates/engine-server/src/main.rs:41`), `running` (`:67`),
  `stopping` (`:81`), `stopped` (`:86`).
- `LifecycleEvent` is `{ phase, detail }` — two strings, no component identity
  (`crates/engine-api/src/events.rs:60-65`). Its field comment
  (`crates/engine-api/src/events.rs:61`) still lists `starting | ready |
  stopping`, which no longer matches what is emitted.
- The only component with an independent stop path is the WebSocket listener:
  `PushHandle::shutdown` (`crates/engine-server/src/server.rs:112`) plus
  `shutdown_subscribe` (`crates/engine-server/src/ws/mod.rs:92`).
- The pump dies with that listener: `pump.abort()` at
  `crates/engine-server/src/server.rs:164`.

Consequence: a second long-lived component has nowhere to report that it is
degraded while the process is healthy. `docs/PLUGIN_SPEC.md:157` promises
plugin states "are reported on the `SYSTEM` push channel", and there is no
shape for that today. This is an M5 blocker, not an M2 one.

### 3.6 MT5 pollution: cosmetic or real?

39 hits, measured with

```
grep -rniE "mt5|metatrader" --include=*.rs --include=*.proto --include=*.py \
  --include=*.toml --include=*.md --include=*.ts . \
  | grep -v node_modules | grep -v '^./target/' \
  | grep -v 'docs/M2_COMPATIBILITY_AUDIT.md\|docs/LEAN_INTEGRATION_PREREQUISITES.md\|docs/ARCHITECTURE_DEBT_FOR_M3.md'
```

over the working tree at `edbbd63`, excluding build artifacts under `target/`
(which contain copies of the same proto comment) and excluding these three Phase
2 documents. `git grep` over the tracked tree at `HEAD` gives **36**; the
difference is two gitignored generated Web files (`web/src/gen/`) and one line in
`docs/backtest/BACKTEST_ARCHITECTURE.md`. Classified exhaustively:

| Kind | Hits | Verdict |
| --- | --- | --- |
| Credential key list | `crates/engine-api/src/redact.rs:28` (`"mt5_password"` in `SENSITIVE_KEYS`), `:36` (same string in `INLINE_KEYS`, ordered longest-first per `:34`) | **Correct, not pollution.** A redactor that did not know the name of the secret it must scrub would be the bug. |
| Redactor unit test | `crates/engine-api/src/redact.rs:346` (`"MT5_PASSWORD"`, case-insensitivity) | Correct — it tests the rule above. |
| Test fixtures | `python/quant_runtime/tests/test_models.py:90,94,99,100` (`connector.mt5`) | Cosmetic — a fixture name. |
| Generated TS | `web/src/gen/quant/v1/events_pb.ts:94,120` | Cosmetic — protobuf output, regenerated from the proto below. |
| Proto comments | `proto/quant/v1/events.proto:72` ("rather than passed off as a real MT5 quote"), `:78` (`e.g. "mt5:demo-account"`) | Cosmetic — examples in comments. |
| Design docs | `README.md:15,159`; `docs/ARCHITECTURE.md:23,86,330,332`; `docs/DATA_SCHEMA.md:70,223,240`; `docs/PLUGIN_SPEC.md:36,58,62,63,77,82,233,247,248`; `docs/SECURITY.md:58,59,77,85,86`; `docs/M0_ACCEPTANCE.md:237`; `docs/M1_ACCEPTANCE.md:232`; `docs/M2_TECHNICAL_DEBT_AUDIT.md:270`; `docs/backtest/BACKTEST_ARCHITECTURE.md:180` | Cosmetic — prose, examples and one secret-table row. Note `docs/SECURITY.md:58-59` is the MT5 credential inventory, which any future broker reuses. |

**Zero MT5 types, enums, modules or imports exist in any Rust, proto or Python
source.** There is no `struct Mt5*`, no `mt5` module, no broker trait. The one
architecturally meaningful statement is prose:
`docs/ARCHITECTURE.md:22-24` — "The first broker integration is MetaTrader 5;
the architecture must not assume it is the only one."

**Verdict: entirely cosmetic.** Nothing has to be removed before a different
broker or a LEAN worker is attached.

### 3.7 LEAN mentions (context for 3.8, not itself a question)

`\blean\b|quantconnect` matches **nothing** in Rust, proto, Python, Web or
config. The only mentions are in
`docs/adr/0009-backtest-engine-selection.md:26,40,130`, which evaluates LEAN as
a candidate, rejects it as the event engine, and retains it "as a reference
only… not deployed, not maintained alongside, and not a fallback."

That matters for this audit: LEAN is not partially integrated, so there is no
half-port to reconcile. The question "would the interfaces permit a LEAN
worker" is therefore answerable purely from the platform side.

### 3.8 Would the interfaces permit a separate-process LEAN worker?

A worker that only *replays bars* can already be shaped: it needs no platform
interface at all, because backtest inputs are files and outputs are files
(`docs/adr/0010-backtest-worker-isolation.md:37-42`). A worker that must be a
**live participant** — subscribe to events, publish order intents, report
health — cannot. Four gaps, in dependency order:

| # | Gap | What is missing | Anchor |
| --- | --- | --- | --- |
| 1 | Transport | The engine serves gRPC but never dials a peer, and there is no plugin endpoint contract. `docs/PLUGIN_SPEC.md` says the *plugin* binds (`:177`) and a supervisor dials (`:91-96`), and no such supervisor exists. Generated clients do exist (`crates/proto-gen/build.rs:44`), but only tests construct one | `crates/engine-server/src/grpc/service.rs:191` (server impl); `crates/engine-server/tests/protocol_compat.rs:20` (only client construction) |
| 2 | Identity | No credential on any RPC or on the WS handshake; `Origin` is the only check | `crates/engine-server/src/ws/mod.rs:151`, debt D-02 |
| 3 | Event participation | Only one consumer is possible by construction — the single-writer pump; a second subscriber would need its own sequence discipline or a defined non-journaling role | `crates/engine-server/src/ws/pump.rs:1-15` |
| 4 | Time | No injectable clock; six call sites read the ambient clock (epoch construction moved to ADR-0017) | `docs/adr/0012-injectable-clock.md:14-19` |

None of the four requires rewriting a producer or a consumer. That is the
finding this audit exists to establish.

---

## 4. Conflict register

Severity: **S1** blocks later work · **S2** must be handled in M2 · **S3** can
wait for the milestone that needs it · **S4** recorded, no action planned.
IDs map to the M3 register (`docs/ARCHITECTURE_DEBT_FOR_M3.md`) where a debt
item exists.

| ID | Conflict | Severity | Anchor | Handling |
| --- | --- | --- | --- | --- |
| C-01 | Event bus is a concrete in-process type; no boundary for a second process | **S2** | `crates/engine-api/src/events.rs:81` | [ADR-0008](adr/0008-cross-process-event-bus.md), debt D-04 |
| C-02 | A lagging pump loses events and the loss is invisible to a resuming client: the pump only `warn!`s, and `replay_after` then answers `UpToDate` from a journal that never contained them | **S2** | `crates/engine-server/src/ws/pump.rs:48`, `crates/engine-server/src/ws/hub.rs:207-209` | M3 debt D-13 |
| C-03 | `EngineEvent` is a closed enum in the application layer with no serialization; any cross-process publisher must map to it through a hand-written converter | **S2** | `crates/engine-api/src/events.rs:29-36`, `crates/engine-server/src/ws/session.rs:497` | M3 debt D-14 |
| C-04 | No injectable clock; six production sites read ambient time (epoch construction moved to ADR-0017) | **S2** | `docs/adr/0012-injectable-clock.md:14-19` | ADR-0012 (**Proposed**), debt D-15 |
| C-05 | Lifecycle is process-wide with no component identity | **S3** | `crates/engine-api/src/events.rs:60-65` | M3 debt D-16 (M5 blocker) |
| C-06 | Only the WS listener can stop independently; the pump is aborted with it | **S3** | `crates/engine-server/src/server.rs:112,164` | M3 debt D-17 |
| C-07 | Order intent / broker order / fill are conflated on the wire; no intent type, no fill-report type | **S3** | `proto/quant/v1/events.proto:97-106` | M3 debt D-18 |
| C-08 | Journal capacity is a compile-time constant, not configuration | **S3** | `crates/engine-server/src/ws/hub.rs:21` | debt D-05 (already filed) |
| C-09 | No authentication or authorization on any entry point; `Origin` is the only gate on the push channel | **S2** | `crates/engine-server/src/ws/mod.rs:151` | debt D-02 (already filed) |
| C-10 | WS handshake enforces the protocol **major** only, while the gRPC path enforces minor too — the two transports disagree | **S3** | `crates/engine-server/src/ws/session.rs:310` vs `crates/engine/src/error.rs:115-126` | M3 debt D-19 |
| C-11 | `HealthProbe` exists as a trait but the only implementation is `CoreOnlyProbe`; an external component's health cannot be injected | **S3** | `crates/engine-api/src/usecases/mod.rs:55,131` | M3 debt D-20 |
| C-12 | ~~`websocket.event_buffer` is validated and never read~~ — **closed 2026-12-08**: now sets `SessionConfig::frame_buffer`, which sizes `FrameBus`, so it bounds a live client's backlog instead of decorating the config | ~~**S4**~~ resolved | `crates/engine-server/src/ws/mod.rs`, `crates/engine-server/src/server.rs` | — |

No S1 was found. Nothing in the current tree blocks the next milestone from
starting.

---

## 5. What is fixed now, and what is deferred

**Fixed now (M2):** nothing in code. The M2 deliverables for this audit are the
decision records and the registers:

- [ADR-0008](adr/0008-cross-process-event-bus.md) — bus boundary, **Proposed**,
  requires ratification before implementation.
- This audit.
- `docs/LEAN_INTEGRATION_PREREQUISITES.md` — what must be true before a
  separate-process worker can be a live participant.
- `docs/ARCHITECTURE_DEBT_FOR_M3.md` — the same findings expanded into a
  prioritized register with fixes and gates.

**Deferred, deliberately:** C-02, C-03, C-05…C-08, C-10…C-12. Each is recorded
with a minimal fix in the M3 register. None of them is an M2 fix, for the same
reason: no second process exists yet, so any interface built for it would be
untested surface. C-09 maps to debt D-02, already filed in
`docs/M2_TECHNICAL_DEBT_AUDIT.md` before this audit; C-01 and C-04 are answered
by decision records rather than by debt items.

**Excluded by the brief, not deferred:** storage (the schema sketched in
`docs/DATA_SCHEMA.md:13-19`, which stays design-only per `:3`), trading and MT5
integration. No `quant.v1.trading` service is added in M2:
`proto/quant/v1/system.proto:5-7` still says every other service arrives in a
later milestone.

---

## 6. What this audit does not claim

- It does not claim the bus is production-ready across processes. It is not.
- It does not claim the 174-case baseline exercises any of this: the suite is
  green, and it tests the single-process behaviour that exists. No test was
  written for this document because it changes no code.
- It does not claim LEAN integration is approved. ADR-0009 rejects LEAN as an
  event engine; this audit only records whether the interfaces *could* host an
  out-of-process participant, whoever writes it.
- It does not claim a timeline. Every "M3" in this document means "the
  milestone that first needs it", not a commitment.

No code has been modified. Phase 2 hands these three documents plus
[ADR-0008](adr/0008-cross-process-event-bus.md) to review.
