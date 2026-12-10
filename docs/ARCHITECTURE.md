# Quant Platform — Architecture

Status: **M0 (engineering foundation)**. This document describes what the
repository actually contains today. Where it describes something that arrives in
a later milestone, the milestone is named explicitly.

Companion documents:

| Document | Contents |
| --- | --- |
| [API_SPEC.md](API_SPEC.md) | Every RPC, every message, every error code |
| [PLUGIN_SPEC.md](PLUGIN_SPEC.md) | Manifest, lifecycle, isolation rules |
| [DATA_SCHEMA.md](DATA_SCHEMA.md) | Storage layout (metadata vs. history) |
| [SECURITY.md](SECURITY.md) | Trust boundaries, secret handling, audit |
| [M0_ACCEPTANCE.md](M0_ACCEPTANCE.md) | Acceptance report for this milestone |
| [adr/](adr/) | Architecture decision records |

---

## 1. Goals and non-goals

**Goal.** A local-first, modular, plugin-oriented quantitative platform. The
first broker integration is MetaTrader 5; the architecture must not assume it
is the only one.

**Non-goals for M0.** No storage engine, no market data feed, no strategy
runtime, no order execution. M0 delivers the skeleton that later milestones
fill in, plus the contracts those milestones are written against.

Constraints carried from the project brief:

- Architecture and interfaces are designed before implementation.
- Monorepo, one protocol definition shared by three languages.
- The Rust core and the Python runtime are **separate processes**.
- Every plugin runs in its own process and follows one manifest.
- Every order request passes Rust risk authorization (M1+; M0 has no orders).
- Live trading is off by default, accounts are read-only in the first release.
- Credentials never reach a log, a database, or telemetry.

---

## 2. Process topology

```
┌─────────────────────────────────────────────────────────────────────┐
│ Browser                                                             │
│   React 19 + TypeScript, built by Vite                              │
│     · gRPC-Web (unary + server streaming)  →  :50051                │
│     · WebSocket (server-initiated push)    →  :50052 /ws            │
└───────────────┬─────────────────────────────────┬───────────────────┘
                │ HTTP/1.1 (gRPC-Web framing)     │ WS (binary frames)
                ▼                                 │
┌───────────────────────────────────────────────┐ │
│ quant-engine  (Rust, single process)          │ │
│                                               │ │
│  engine-server  ── adapters ──────────────────┤ │
│    grpc/  (tonic + tonic-web)                 │ │
│    ws/    (axum upgrade, one task per socket) │ │
│         │                                     │ │
│         ▼                                     │ │
│  engine-api   ── application layer ───────────┘ │
│    usecases/  business capabilities             │
│    context/   request id + deadline             │
│    events/    transport-neutral event bus       │
│    redact/    credential scrubbing              │
│         │                                       │
│         ▼                                       │
│  engine       ── domain ──                      │
│    config, version, protocol, health, error     │
└───────────────┬─────────────────────────────────┘
                │ gRPC over HTTP/2 (native, not web)
                ▼
┌─────────────────────────────────────────────────────────────────────┐
│ quant-runtime  (Python 3.11+)                                       │
│   transport/  channel creation, retries, error wrapping             │
│   client/     typed wrappers over the generated stubs               │
│   models/     plain dataclasses, no protobuf leakage                │
└─────────────────────────────────────────────────────────────────────┘
```

Three processes, deliberately:

- **The browser never talks to the Python runtime.** Runtime control goes
  through the Rust core, so there is exactly one authorization point.
- **The Python runtime is a gRPC client, not a server.** In M0 it only reads
  identity, health and echo. M2 gives it a served side for the MT5 connector.
- **gRPC-Web and WebSocket are separate ports.** A browser cannot upgrade an
  HTTP/2 gRPC connection to a WebSocket, and multiplexing both on one port
  forces every request through a protocol probe that behaves differently
  behind each proxy. Two ports, two protocols, no ambiguity.

### Deployment boundary

The Rust core is **one process on one host, and that process is one recovery
domain**. It binds both `127.0.0.1:50051` and `127.0.0.1:50052`; its journal and
epoch live only in that process. Current support excludes multiple replicas,
primary/standby, blue/green, rolling upgrades, load balancing, cross-process
session affinity and failover. The client must not reuse a `resume_after` from a
different Engine. This is a product constraint, not a runtime lock; any
multi-instance or cross-process recovery requirement must be reviewed first.
See [ADR-0017](adr/0017-local-single-instance-and-random-epoch.md).

### Why two transports at all

gRPC-Web covers everything a request can express, including server streaming.
It cannot express *server-initiated* frames on a long-lived connection: the
browser has no way to receive a message that no request asked for. Live quotes,
order-state changes, runtime logs and platform events are exactly that shape.

| Concern | Transport | Why |
| --- | --- | --- |
| Identity, health, negotiation, echo | gRPC-Web unary | request/response |
| Health snapshots over time | gRPC-Web server streaming | one request, many frames |
| Live quotes, order state, logs, events | WebSocket | server-initiated, resumable |
| Future: strategy control, backtest progress | gRPC-Web streaming | bounded by a request |

Both carry the same protobuf vocabulary from `proto/quant/v1/`. There is one
definition of `ErrorDetail`, one of `ComponentHealth`, one of `LogRecord`.

---

## 3. Layering

The rule that makes the transport replaceable: **dependencies point one way,
and nothing in `engine-api` mentions a transport type.**

```
engine-server  ──depends on──▶  engine-api  ──depends on──▶  engine
   (adapters)                    (application)                (domain)
```

### `crates/engine` — domain

Pure values and rules. No I/O, no async, no sockets.

| Module | Responsibility |
| --- | --- |
| `version.rs` | Semantic version, build identity, `git_sha` |
| `protocol.rs` | Wire revision, compatibility rule |
| `config.rs` | TOML configuration with validation and safe defaults |
| `health.rs` | Component health, snapshot aggregation |
| `error.rs` | `EngineError`, the platform error taxonomy |

### `crates/engine-api` — application

Use cases and the plumbing they need. Takes plain values, returns plain values.

| Module | Responsibility |
| --- | --- |
| `usecases/` | One module per capability: describe, negotiate, health, echo |
| `context.rs` | `RequestContext`: correlation id, deadline, redaction of labels |
| `events.rs` | `EventBus`: the single fan-out point for push channels |
| `redact.rs` | Credential scrubbing, applied before an event reaches the bus |
| `app.rs` | Composition root: the one place wiring happens |

`HealthProbe` is a trait so tests can inject a degraded or down dependency
without running one. `CoreOnlyProbe` is the M0 implementation: it reports the
components that are actually wired, and nothing else.

### `crates/engine-server` — adapters

The only crate that knows about tonic, axum, protobuf or sockets.

| Module | Responsibility |
| --- | --- |
| `grpc/service.rs` | Implements the generated `SystemService` |
| `grpc/status.rs` | Maps `EngineError` → gRPC `Status` + `ErrorDetail` |
| `conversion.rs` | Domain ↔ protobuf, in one file so the mapping is auditable |
| `ws/session.rs` | One task per socket: handshake, frames, keepalive |
| `ws/hub.rs` | Subscription fan-out and the replay journal |
| `ws/codec.rs` | Protobuf ↔ WebSocket binary frame |
| `ws/channels.rs` | Channel normalization and defaults |
| `server.rs` | Binds listeners, wires shutdown |

**Replacing tonic** means rewriting `grpc/` and `conversion.rs`. The use cases,
their tests, and every Python/Web client that speaks the same `quant.v1`
contract stay untouched. That is the entire point of the split.

---

## 4. Request lifecycle

A unary call, end to end:

```
1. Browser  → gRPC-Web POST /quant.v1.system.SystemService/Echo
2. tonic-web decodes the web framing into a native tonic request
3. grpc/service.rs extracts RequestContext (or mints a request id)
4. engine-api/usecases  validates, computes, returns plain values
5. conversion.rs        builds the protobuf response
6. tonic-web            re-frames it as gRPC-Web
7. Browser              resolves the promise
```

Cross-cutting at every step:

- **Request id.** Absent → the server generates one. It appears in the response
  message, in every log line for that call, and in any `ErrorDetail`. This is
  what makes "which log line belongs to this failure" answerable.
- **Deadline.** `RequestContext.deadline_unix_ms` is converted to an absolute
  monotonic instant *at construction*, so a long-lived engine cannot
  retroactively expire requests. `DeadlineExceeded` maps to the transport's own
  deadline code.
- **Redaction.** Labels and log fields pass through `redact.rs` before they
  reach the bus. A secret that was logged by accident still cannot leave the
  process.

---

## 5. Push channel design

One task per connection. State is per-socket, shared state is only the hub.

```
session task
  ├─ read_hello()            first frame must be Hello, 10 s budget
  ├─ hub.subscribe()         returns receiver + replay cursor
  ├─ replay journal          messages after Hello.resume_after, if held
  ├─ loop { select!
  │    client frame  → Subscribe / Unsubscribe / Ping
  │    bus event     → filter by channel, assign sequence, send
  │    keepalive     → Ping control frame every 30 s
  │    shutdown      → GoingAway(Shutdown) then close
  │  }
```

Decisions worth stating:

- **One protobuf message per binary frame, no length prefix.** WebSocket
  framing already delimits messages; a second delimiter would be redundant and
  is a classic source of off-by-one parsing bugs.
- **Text frames are rejected.** Accepting both encodings lets a client smuggle
  a second interpretation into the channel. One encoding, binary only.
- **Sequence numbers, not wall-clock.** A reconnecting client sends the last
  sequence it *processed*; the server replays from the journal. Wall-clock
  cursors break under clock skew and under a server restart.
- **Bounded journal.** When replay is impossible the server says
  `resync_required = true` rather than silently pretending the client is up to
  date. A client that cannot be caught up must reload, not drift.
- **Lagging subscribers are dropped, not blocked.** A stalled UI must never
  stall the engine. The client gets `GoingAway(SubscriberOverflow)` and
  reconnects with a resync. The depth it may fall behind is
  `websocket.event_buffer`; the separate replay depth is
  `websocket.journal_capacity` (see `docs/API_SPEC.md` §3.7). Two numbers, two
  questions: a live client falling behind, a disconnected one returning.

### Reconnect protocol

```
client                                  server
  │  Hello{resume_after: N}  ────────────▶ │
  │                                        │ journal.replay_after(N)
  │  ◀──────────── Welcome{resync_required,│
  │               replayed_from}            │
  │  ◀──────────── ServerMessage{N+1}      │  (replayed, in order)
  │  ◀──────────── ...                     │
  │  ◀──────────── ServerMessage{M}        │  (live, continues from M)
```

The client treats `open` as "Welcome received", never as "socket opened". A
socket that opens but never completes the handshake is a failure, and the
channel retries with jittered exponential backoff.

---

## 6. Versioning

Two independent revisions, both versioned from day one:

| Revision | Where | Compatibility rule |
| --- | --- | --- |
| Package (`quant.v1`) | `.proto` package name | Breaking change → `quant.v2`, both served until v1 retires |
| Protocol (`ProtocolVersion`) | `common.proto` | Same `major` and `client.minor <= server.minor` |

A client speaking a newer minor is **refused**, not tolerated: it would
otherwise receive fields it cannot interpret and silently mis-handle them. The
refusal is a successful RPC carrying `compatible = false` plus an `ErrorDetail`,
so a human can be told why instead of seeing a generic failure.

Additive changes (new field, new enum value, new RPC) stay inside `v1`.

---

## 7. Configuration

TOML, loaded from `--config <path>`, then `$QUANT_CONFIG`, then
`config/dev.toml`. Safe defaults are compiled in; the file overrides them.

Credentials never appear in TOML. `config/dev.toml` is safe to commit because
it contains none; secrets are read from the environment (see
[SECURITY.md](SECURITY.md)).

The safety block is deliberately explicit rather than implied:

```toml
[safety]
live_trading_enabled = false
read_only_account = true
```

M0 has no order path at all, so these are belt and braces. They exist now so
that the first milestone which *does* add one finds the switches already
present, already defaulting to safe.

---

## 8. Testing strategy

Four layers, each answering a different question:

| Layer | Question it answers | Location |
| --- | --- | --- |
| Unit | Does this rule hold in isolation? | `#[cfg(test)]` beside the code |
| Transport integration | Do the real sockets behave? | `crates/engine-server/tests/` |
| Cross-language | Do Rust and Python agree on the wire? | `python/quant_runtime/tests/test_integration.py` |
| Browser transport | Do gRPC-Web and WebSocket work from a browser stack? | `web/src/api/*.test.ts` |

The transport tests bind port `0`, read the assigned port, and drive a real
socket. They do not use a mock transport: a mock proves the code calls itself
correctly, not that a browser can talk to it.

The one-click runner (`scripts/integration.sh` / `.ps1`) starts a real engine,
runs all four layers against it, and shuts it down. See
[M0_ACCEPTANCE.md](M0_ACCEPTANCE.md) for the recorded result.

`scripts/integration.ps1` and `scripts/integration.sh` are the same sequence in
two shells; a change to one is a change to both.

---

## 9. What M0 deliberately does not do

Recorded here so that the omissions read as decisions, not oversights:

- **No storage.** SQLite, Parquet and DuckDB arrive with the milestones that
  need them (M4 for history, M1 for metadata). `DATA_SCHEMA.md` fixes the shape
  now so the schema is designed before anything is written to disk.
- **No order path.** No submission, no risk engine, no broker. The
  `OrderStatus` message exists so the push channel's vocabulary is stable, and
  nothing emits it.
- **No plugins.** `PLUGIN_SPEC.md` fixes the manifest and lifecycle; the
  supervisor is M5.
- **No market data.** `MarketTick` carries `synthetic` so that no future test
  fixture can be mistaken for a real MT5 quote.
- **No Python server.** The runtime is a client in M0. M2 makes it serve the
  MT5 connector.

Each of these is an interface that M0 *does* define, because the later
milestone must be written against a contract that already exists.

---

## 10. Decision records

| ADR | Decision |
| --- | --- |
| [0001](adr/0001-transport-split.md) | gRPC-Web for requests, WebSocket for push |
| [0002](adr/0002-transport-adapter-isolation.md) | Keep tonic behind an adapter crate |
| [0003](adr/0003-protobuf-single-source.md) | One `.proto` tree, three generated languages |
| [0004](adr/0004-protocol-versioning.md) | Package major + protocol minor, refuse newer minors |
| [0005](adr/0005-deferred-storage.md) | Defer SQLite/Parquet/DuckDB out of M0 |
| [0006](adr/0006-unified-deadline-policy.md) | One deadline policy across transports |
| [0007](adr/0007-epoch-required-for-resume.md) | Resume requires an epoch, not just a sequence |
| [0008](adr/0008-cross-process-event-bus.md) | The event bus stays in-process behind a trait, to be introduced only when a second process needs it |
| [0009](adr/0009-backtest-engine-selection.md) | NautilusTrader for events, vectorbt for research |
| [0010](adr/0010-backtest-worker-isolation.md) | Backtest worker is a separate process over stdio |
| [0011](adr/0011-command-bar-ambiguity-policy.md) | Bar contention resolves conservatively and is counted |
| [0012](adr/0012-injectable-clock.md) | An injectable clock is required for reproducibility *(Proposed)* |
| [0013](adr/0013-browser-credential-transport.md) | A browser presents the control-plane credential on both transports; the server never echoes it |
| [0014](adr/0014-tls-optional-but-coupled-to-bind.md) | TLS is optional, but a non-loopback bind without it is a startup error |
| [0015](adr/0015-worker-supervision.md) | Out-of-process workers are supervised by the engine over stdio and report through `HealthSnapshot` |
| [0016](adr/0016-journal-sequence-model.md) | Journal frames and connection-private control frames occupy separate sequence domains |
| [0017](adr/0017-local-single-instance-and-random-epoch.md) | One host, one Engine process, one recovery domain; epoch is 128-bit OS randomness |

ADR-0006 and 0007 were accepted during M2 but never registered in this table;
that omission is corrected above.

ADR-0008 was accepted on 2026-12-08 (option C, Hybrid Trait). Acceptance
recorded the decision, not an implementation: the bus remains the concrete
in-process `EventBus`, `EngineEvent` and `BUS_CAPACITY` are unchanged, and no
trait exists in `crates/`. The trait is a named M4 obligation that must land
before the market-data centre, with its own compatibility and performance
evidence — see the ADR's §Ratification record and §Deferred implementation.

One entry still carries *(Proposed)*: ADR-0012 (injectable clock) is a published
decision awaiting acceptance. It is listed so the record is complete, not
because it binds the implementation. Nothing in `crates/` depends on it yet.

ADR-0015 was accepted on 2026-12-08 together with the M3 plan: the supervisor is
an independent crate, and the channel to a child process is its stdio, one JSON
object per line. Acceptance covered the architecture and the first coding
increment (M3.1, the `[[workers]]` config schema and its six validation rules);
it did not start a process or change `HealthSnapshot`. Its §Ratification record
lists the boundaries, and each later M3 task still needs its own authorisation.

The backtest subsystem is planned in [`docs/backtest/`](backtest/), starting with
[`BACKTEST_ARCHITECTURE.md`](backtest/BACKTEST_ARCHITECTURE.md). It is not
implemented, and no part of it is reachable from the running server.
