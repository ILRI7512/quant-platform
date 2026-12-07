# ADR-0007 — Epoch is mandatory for a resumed sequence position

- Status: Accepted
- Date: 2026-12-07
- Milestone: M1

## Context

A reconnecting push client sends `Hello.resume_after`, the last sequence number
it fully processed, so the server can replay the gap. A sequence number,
however, is only meaningful inside the process that issued it: a restarted
server starts counting from zero again and quickly reaches any given count, so
a pre-restart position can land *inside* the new server's range. Comparing it
against `last_sequence` would then answer either "up to date" (the client stays
silently stale) or replay unrelated events (the client applies the wrong ones).

The `Hello.epoch` field was added for exactly this, and the server treats a
position with a mismatched or missing epoch as `Replay::Unavailable`, which
sets `Welcome.resync_required = true`.

The M1 audit found the Web end-to-end probe sending `resume_after` with no
epoch at all and asserting that `resync_required` was `false`. The assertion
was wrong, not the server: the probe was relying on an unstated assumption that
a bare number is trustworthy.

## Decision

`epoch` is **required** whenever `resume_after > 0`. A position without its
epoch is treated as unattributable and answered with a resync — never
optimistically trusted.

Clients copy the epoch from the `Welcome` that delivered the position and send
it back on reconnect. `pushChannel.ts` already implements this; the test
harness was the only place that omitted it.

Two acceptance tests pin the rule from both sides:

- a position **with** its epoch resumes without resync and reports the same
  epoch;
- a position **without** its epoch forces `resync_required = true`.

## Consequences

### Positive

- A client can never be silently stale after a server restart.
- The rule is symmetric: both outcomes are asserted, so neither can regress
  unnoticed.
- The failure is explicit and actionable — the client is told to resync rather
  than being handed frames from an unknown history.

### Negative

- A resync is a full reload of state, which is heavier than an incremental
  replay. It is also the only correct answer when the position cannot be
  attributed, so the cost is accepted.
- Clients that drop the epoch on reconnect get a resync every time. This is
  correct but wasteful, so the epoch must be persisted alongside the position.

## Alternatives considered

- **Trust the number.** The pre-existing behaviour in the test probe. Rejected:
  produces silent staleness after a restart, the worst possible failure for a
  trading UI.
- **Epoch-only, no bare numbers.** Clearer, but a fresh session legitimately
  has no position, so `resume_after = 0` with an empty epoch must remain the
  "start from now" case.
- **Server-side session tokens.** More robust, but introduces server state per
  client for a problem the epoch already solves statelessly.
