# ADR-0002 — Keep tonic behind an adapter crate

- Status: Accepted
- Date: 2026-12-07
- Milestone: M0

## Context

The brief warns that the RPC implementation must be replaceable, and that a
future milestone may swap Tonic for another gRPC stack. That is only achievable
if the business layer never imports a transport type — otherwise "replaceable"
means "rewrite the business layer too".

## Decision

Three crates, dependencies pointing one way:

```
engine-server (adapters)  →  engine-api (application)  →  engine (domain)
```

- `engine` — pure values: version, protocol, config, health, errors. No I/O.
- `engine-api` — use cases. Takes plain values, returns plain values. **Contains
  no `tonic`, `axum`, `hyper` or protobuf import.**
- `engine-server` — the only crate that knows those exist.

Within `engine-server`, the split is by transport: `grpc/` and `ws/` each adapt
the same use cases, and `conversion.rs` is the single place domain types become
protobuf.

`EngineApp` is the composition root. An adapter receives one and never builds a
use case itself.

## Consequences

### Positive

- Replacing tonic touches `grpc/` and `conversion.rs`. Use cases, their tests,
  and every Python/Web client are untouched.
- Use cases are testable without a socket or a runtime.
- Adding a transport (a CLI, an IPC channel) means a new adapter, not a new
  wiring graph.

### Negative

- Every value crossing the boundary is converted twice: domain → protobuf in the
  adapter, protobuf → domain on the way in. That is boilerplate.
- Two type systems to keep aligned.

### Mitigation

- `conversion.rs` is one file, so the mapping is auditable in one sitting.
- Conversion is exercised by the transport integration tests, which assert on
  the wire bytes rather than on the domain values.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| Tonic types in the domain | Every handler becomes a tonic handler; swapping is a rewrite |
| A generic `Transport` trait | Premature: there is one transport today. An adapter crate is the seam, and a trait can be added later without moving code |
| Generating the domain from protobuf | Couples the domain to the wire format; a field rename becomes a domain rename |
