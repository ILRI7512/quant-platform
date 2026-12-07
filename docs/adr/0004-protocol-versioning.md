# ADR-0004 — Package major + protocol minor, refuse newer minors

- Status: Accepted
- Date: 2026-12-07
- Milestone: M0

## Context

The brief requires every protocol to be versioned. Two different things need
versioning and conflating them causes the usual problems:

1. **The message schema** — what fields exist and what they mean.
2. **The behaviour revision** — what a peer is expected to do.

## Decision

Two independent revisions, both from day one.

**Schema**: the protobuf package carries the major version — `quant.v1`. A
breaking change ships `quant.v2` and both are served side by side until v1 is
retired. Additive changes stay in `v1`.

**Behaviour**: `ProtocolVersion{major, minor}` in `common.proto`.

Compatibility rule: accepted when `major` matches **and**
`client.minor <= server.minor`.

A client speaking a **newer minor is refused**. The refusal is a *successful*
RPC carrying `compatible = false` plus an `ErrorDetail`, not a transport error,
so the client can explain the problem to a human.

## Consequences

### Positive

- An old client keeps working against a new server (additive changes).
- A new client fails loudly against an old server instead of silently
  mis-handling a field it expected.
- `compatible = false` is readable by a UI; a `FAILED_PRECONDITION` is not.

### Negative

- Deployments must upgrade the server before the client.
- Two version numbers to reason about.

### Mitigation

- The rule is implemented in one place (`engine::protocol`) and tested from
  both directions.
- `compatible = false` carries a message written for an operator, not a
  developer.

## Why refuse a newer minor

Tolerating it is the tempting choice and it is wrong here. A newer client
expects a field the old server does not send. Protobuf gives it the default
value — `0`, `""`, `false` — which is indistinguishable from a real zero. The
client then computes with a number that means "unknown" as if it meant "none".
Refusing is the only way to make that failure visible.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| Accept any minor | See above: default values masquerade as data |
| Version only the package | Cannot express a behavioural change that keeps the schema |
| Version only the protocol | Cannot retire a package without breaking old clients |
| Semver strings on the wire | Parsing and comparison in three languages for no gain over two integers |
