# ADR-0005 — Defer SQLite, Parquet and DuckDB out of M0

- Status: Accepted
- Date: 2026-12-07
- Milestone: M0

## Context

The platform will need a metadata store (SQLite), a history store (Parquet) and
an analytics engine (DuckDB). The M0 task list says explicitly: do not connect
them yet — maintain `DATA_SCHEMA.md` and the protocol definitions.

There is a real cost to deferring: a schema designed on paper can turn out
unimplementable. There is a larger cost to implementing early: a schema written
against no requirements gets migrated twice.

## Decision

**Define the shape, ship no storage code.**

- `DATA_SCHEMA.md` fixes tables, columns, partition layout, conventions and
  migration policy.
- `proto/quant/v1/` fixes the message shapes that will cross the boundary.
- No SQLite connection, no Parquet writer, no DuckDB dependency in M0.

## Consequences

### Positive

- M0 stays a foundation: no storage migration to redo when M4 learns what the
  data actually looks like.
- The dependency graph stays small, so build times and the attack surface stay
  small.
- The schema can be reviewed as a design document, by someone who is not
  reading Rust.

### Negative

- The schema is unvalidated until M4.
- A milestone that "just needs to persist something" has nowhere to put it.

### Mitigation

- Choices that are expensive to change later are made now: UTC everywhere,
  ULID ids, monthly partitioning, the `synthetic` flag, the audit table.
- Choices that are cheap to change are deferred: codec, row-group size, SQLite
  version, retention job.

That split is the point of the ADR: it records *which* decisions were made early
and why, so a later milestone knows what it may still change.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| Add SQLite in M0 for the audit log | Needs a write path, a migration runner, and a retention story — three subsystems for one table |
| Write Parquet in M0 | No producer exists; the writer would be tested against fixtures it also invented |
| Choose the storage engine now | The engine choice follows the access pattern, which M4 will reveal |
