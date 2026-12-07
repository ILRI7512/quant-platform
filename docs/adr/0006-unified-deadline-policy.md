# ADR-0006 — One deadline policy across every RPC

- Status: Accepted
- Date: 2026-12-07
- Milestone: M1

## Context

A request carries a deadline in two different places, and both are legitimate:

1. **`RequestContext.deadline_unix_ms`** — the protobuf envelope. A native gRPC
   client that built the request object sets this, computed against its own
   wall clock.
2. **The `grpc-timeout` header** — the transport-level budget. A browser has no
   protobuf envelope in hand and can only express its budget this way; so can
   any generic gRPC interceptor, proxy or load balancer in the path.

Before this decision the two were honoured inconsistently. `Negotiate` read
both and refused expired calls; `GetVersion`, `GetHealth`, `Echo` and
`StreamHealth` read neither and would happily serve a call whose caller had
already given up and closed the connection. The M1 real-process audit found
this by sending `grpc-timeout: 1n` to `GetVersion` on the raw gRPC-Web wire and
receiving `grpc-status: 0` — a successful answer to a request that had expired
on arrival.

This is the class of defect that no single method's unit test catches: each
method looks correct in isolation, and the inconsistency only appears when the
same rule is expected of all of them.

## Decision

Every RPC resolves its deadline through one function,
`authorize_context(context, envelope, header)`, which:

1. Prefers `RequestContext.deadline_unix_ms` when present. It is the caller's
   own computation and survives a hop that rewrites transport headers.
2. Falls back to the parsed `grpc-timeout` header.
3. Refuses an already-expired request with `EngineError::DeadlineExceeded`,
   which maps to `grpc-status: 4`.

No method builds a context without it. A new RPC that skips the call is a
review finding, and the shared helper is the only place the precedence rule
lives.

Note that a **tonic client cannot test this path**: it consumes `grpc-timeout`
locally and reports `Cancelled` with a `TimeoutExpired` transport source without
ever sending the request. The wire-level rule must therefore be tested through
raw gRPC-Web framing (`tests/grpc_web.rs`), not through a generated client.

## Consequences

### Positive

- One rule, one place; a new RPC inherits the policy by calling one function.
- A browser's deadline is now honoured, which is the only deadline the Web UI
  can express.
- The difference between "served" and "abandoned" is observable in the audit
  log rather than silent.

### Negative

- Reads `grpc-timeout` from tonic metadata on every call, a small per-request
  cost.
- A caller interposing a proxy that rewrites `grpc-timeout` changes which
  deadline wins for requests that carry only the header; requests carrying the
  envelope deadline are unaffected.

## Alternatives considered

- **Envelope only.** Simplest, but leaves every browser request without a
  deadline, so an abandoned tab keeps work alive.
- **Header only.** Cheapest to implement, but discards the caller's own clock
  and is defeated by any hop that rewrites headers.
- **Per-method policy.** Rejected: the failure mode above is exactly what
  per-method drift produces.
