# ADR-0003 — One `.proto` tree, three generated languages

- Status: Accepted
- Date: 2026-12-07
- Milestone: M0

## Context

Three languages need to agree on the wire: Rust (server), Python (runtime
client), TypeScript (browser). The brief forbids duplicate protocol
definitions, and the most expensive class of bug in a polyglot system is a
schema that drifted in one language.

## Decision

`proto/quant/v1/` is the **only** definition. All three languages generate from
it, in the build, from the same `protoc`:

| Language | Generator | Output | Wired by |
| --- | --- | --- | --- |
| Rust | `tonic-prost-build` via `crates/proto-gen/build.rs` | `quant_proto::v1::*` | Cargo build script |
| Python | `grpc_tools.protoc` | `quant_runtime._generated.*` | `python/quant_runtime/scripts/gen_proto.py` |
| TypeScript | `protoc-gen-es` | `web/src/gen/quant/v1/*_pb.ts` | `web/scripts/gen-proto.mjs` |

Generated code is **not** hand-edited and **not** committed for Rust (the build
script produces it). Python and TypeScript artifacts are committed so that a
clean checkout can run tests without `protoc` on `PATH`; regenerating is one
script.

One `protoc` drives all three: `grpc_tools.protoc` ships a protoc binary, and
the Rust build vendors one. There is no separate protoc install and therefore no
version skew between generators.

## Consequences

### Positive

- A field added once appears in all three languages on the next build.
- A wire-format mismatch is a compile error, not a runtime surprise.
- The protocol can be reviewed as one 400-line tree.

### Negative

- Adding a proto requires regenerating Python and TypeScript artifacts.
- Three generator toolchains to keep working.
- Generated TypeScript is committed, so a stale artifact is possible.

### Mitigation

- `gen:proto` npm script and `gen_proto.py` are one command each.
- `target=ts` (not the default `js+dts`) means `tsc` type-checks the generated
  code like hand-written code; a stale artifact fails the typecheck.
- `.gitignore` excludes `web/src/gen/` and
  `python/.../_generated/` from the *diff noise* concern by treating them as
  build outputs that happen to be committed for convenience — the build
  regenerates them, and CI checks the regeneration produces no diff.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| JSON schema for the browser | A second definition; the exact thing forbidden |
| Hand-written TS types | Drifts silently; nothing fails until a field is missing at runtime |
| buf as the sole generator | Would work, but `grpc_tools` and the Rust build already vendor protoc; adding buf adds a fourth toolchain |
| `target=js+dts` for TS | A stale `.js` can sit next to a fresh `.d.ts` and typecheck cleanly while running old code |
