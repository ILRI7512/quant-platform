# Worker Protocol Specification

- Status: **planning draft, not yet implemented**
- Date: 2026-12-08
- Decision records: ADR-0009, ADR-0010
- Transport: `stdin`/`stdout`, newline-delimited JSON over UTF-8

The contract between the Rust core and the backtest worker process. Two
implementations must agree on it: NautilusTrader (event engine) and vectorbt
(research engine). Neither may add a message field the other cannot ignore.

---

## 1. Why stdio and not RPC

Recorded in ADR-0010, restated here because it is the first question anyone asks.

| Option | Rejected because |
| --- | --- |
| gRPC/TCP | opens a network listener nobody authorised; the platform has exactly two ports by design |
| Unix socket / named pipe | platform-specific, and no better isolation than stdio |
| multiplexed shared memory | needs a schema and a lifetime manager, i.e. a second protocol |
| **stdio** | no port, no path, no permissions; the pipe dies when the process dies |

The last row is the whole argument: **process lifetime and pipe lifetime are the
same thing.** A worker cannot outlive its parent holding a half-open channel, and
a parent cannot survive a worker that wrote garbage, because there is nothing
shared to corrupt.

---

## 2. Framing

One JSON object per line, `\n` terminated, UTF-8. No length prefixes, no
batching, no compression.

```json
{"v":1,"id":"3f2a","type":"run.create","payload":{...}}\n
```

| Field | Type | Notes |
| --- | --- | --- |
| `v` | int | protocol version; worker rejects unknown major |
| `id` | str | correlation id; the reply echoes it |
| `type` | str | `run.create`, `run.progress`, `log`, `error`, `shutdown` |
| `payload` | object | type-specific |

**Hard limit: 1 MiB per frame.** A frame exceeding it is a protocol violation and
the worker exits non-zero. Large data never travels here (§4).

`\n` inside strings is escaped as `\\n` by the JSON encoder; the reader splits on
raw newline bytes only. A reader that splits after unescaping will corrupt frames
with newlines in log messages, which is every stack trace.

---

## 3. Messages

### 3.1 Parent → Worker

**`run.create`** — start a run.

```json
{"v":1,"id":"a1","type":"run.create","payload":{
  "run_id":"r-2026-001",
  "spec":{ ...RunSpec as canonical JSON... },
  "data_uri":"file:///…/bars.parquet",
  "data_sha256":"…",
  "output_dir":"…",
  "deadline_unix_ms": 1770000000000
}}
```

**`run.cancel`** — request cancellation.

```json
{"v":1,"id":"a2","type":"run.cancel","payload":{"run_id":"r-2026-001"}}
```

**`shutdown`** — graceful exit. Worker finishes the current write and exits 0.

### 3.2 Worker → Parent

**`run.accepted`** — validated and started. Sent before any progress.

```json
{"v":1,"id":"a1","type":"run.accepted","payload":{"run_id":"…","started_at":…}}
```

**`run.progress`** — periodically, and always at phase boundaries.

```json
{"v":1,"id":"a1","type":"run.progress","payload":{
  "run_id":"…","phase":"execution","pct":0.42,
  "bars_done":42000,"bars_total":100000
}}
```

**`run.result`** — terminal. Exactly one per `run.create`.

```json
{"v":1,"id":"a1","type":"run.result","payload":{
  "run_id":"…","state":"succeeded",
  "summary":{ ...SummaryStats scalars... },
  "artifacts":[
    {"name":"equity","uri":"file:///…/equity.parquet","sha256":"…","rows":100000},
    {"name":"trades","uri":"file:///…/trades.parquet","sha256":"…","rows":812}
  ],
  "elapsed_ms": 4210
}}
```

**`log`** — structured, one per line.

```json
{"v":1,"id":"a1","type":"log","payload":{
  "level":"warn","target":"fill","msg":"partial fill cap reached",
  "fields":{"order_id":"…","bars_waited":4}
}}
```

**`error`** — the worker failed. Terminal for that `id`.

```json
{"v":1,"id":"a1","type":"error","payload":{
  "code":"data_missing","msg":"…","retryable":false,"detail":"…"
}}
```

---

## 4. What does not travel on the protocol

| Data | Route | Why |
| --- | --- | --- |
| Bars, ticks | Parquet file URI + sha256 | 10 years of ticks ≈ 2 GB |
| Equity curve | Parquet file URI | 10⁵ points ≈ 1.2 MB |
| Trades, fills | Parquet file URI | |
| Stress results | Parquet file URI | |
| Tail risk | small JSON inline (< 4 KiB) | |
| Progress, logs | inline | ~120 B per message |

The rule: **anything over 4 KiB becomes a URI.** Applied mechanically, not by
judgement, because judgement in this area drifts toward "this one is small enough".

The parent verifies every `sha256` on receipt. A mismatch is a hard error — it
means the file was written by something other than the worker we started, or the
worker wrote garbage, and both are reasons to stop.

---

## 5. Lifecycle

```
spawn (env: PYTHONUNBUFFERED=1, no inheritance of the parent's cwd)
  │
  ├─ handshake: worker writes {"type":"ready","v":1,…} within 5s
  │     timeout → kill, error "worker_handshake_timeout"
  │
  ├─ run.create → run.accepted (within 30s, or the data load is too slow)
  │
  ├─ run.progress … (heartbeat: if 90s pass with no message, the worker
  │                   is considered hung → kill, error "worker_hung")
  │
  ├─ run.result or error → terminal
  │
  └─ shutdown → worker exits 0 within 10s; else SIGKILL
```

Timeouts are explicit and are all *different*, because they fail for different
reasons: 5 s handshake is an import error; 30 s accept is a data problem; 90 s
heartbeat is a hang.

**Worker exit codes:**

| Code | Meaning |
| --- | --- |
| 0 | clean shutdown |
| 1 | unhandled exception (traceback in the last `error` frame) |
| 2 | protocol violation (bad JSON, oversized frame, unknown type) |
| 3 | validation failure (spec rejected) |

A worker that exits with no `run.result` and no `error` is a bug, and the parent
reports `worker_died_silently` rather than guessing.

---

## 6. Determinism invariants

| Invariant | Enforcement |
| --- | --- |
| No pickle anywhere | CI greps the worker package for `pickle\|dill\|cloudpickle` |
| Seed from `RunSpec.seed` only | no `random` without explicit seed |
| No wall clock in results | timestamps come from data; `elapsed_ms` is the only clock read and is not part of any result |
| Byte-identical artefacts | same spec + same data → same sha256 |
| No `PYTHONHASHSEED` dependence | CI runs the suite twice with different hash seeds |

The last one catches ordered-set iteration that leaks into results, which is the
most common way a "deterministic" Python program is not.

---

## 7. Error taxonomy

| Code | Retryable | Meaning |
| --- | --- | --- |
| `data_missing` | no | URI unreachable or sha256 mismatch |
| `data_invalid` | no | bars fail validation (gaps, duplicates, incomplete) |
| `spec_invalid` | no | `RunSpec` fails its own schema |
| `resource_exhausted` | yes | OOM, disk full |
| `worker_hung` | yes | heartbeat timeout |
| `worker_crashed` | yes | non-zero exit without error frame |
| `deadline_exceeded` | yes | |
| `internal` | yes | anything unclassified |

`retryable=yes` means "may be retried with the same spec and is expected to
possibly succeed". It does not mean the parent retries automatically — retry
policy is the caller's, since a retried OOM usually needs a resource change first.

---

## 8. Versioning

| Change | Rule |
| --- | --- |
| Add optional field | same `v` |
| Add message type | same `v`; peers ignore unknown types with a `log` frame |
| Change field type or meaning | bump `v` |
| Remove field | bump `v` |
| Unknown major `v` | reject immediately with `error`/`code=protocol_unsupported` |

Unknown *types* are ignored so that one worker can lead the other. Unknown *majors*
are refused so that a stale worker cannot silently misparse a field whose meaning
changed.

---

## 9. Security

| Concern | Mitigation |
| --- | --- |
| Path traversal via `data_uri` | parent resolves to an absolute path inside the data root before sending; worker re-checks |
| Arbitrary code via payload | no `eval`, no `exec`, no pickle; JSON types only |
| Env leakage | worker gets a minimal env; no credentials passed |
| Output escape | `output_dir` must be inside the configured artefact root |
| Hang / fork bomb | supervised with a hard deadline and a process-tree kill |

The credential rule is worth stating: the worker needs none, so it gets none.
Nothing in the backtest path should be able to reach a broker.

---

## 10. Testing requirements

| Test | Assertion |
| --- | --- |
| Framing | newline inside a log message does not split a frame |
| Oversize | a 2 MiB frame → exit code 2 |
| Handshake timeout | silent worker → killed at 5 s, specific error |
| Hung | worker stops responding → killed at 90 s |
| Crash | worker `os._exit(1)` → `worker_crashed`, parent survives |
| sha256 mismatch | corrupted artefact → hard error, not accepted |
| Determinism | two runs → identical artefact hashes |
| Hash seed | `PYTHONHASHSEED=0` and `=1` produce identical results |
| No-pickle | static check finds none in the worker package |
| Unknown type | older worker logs and continues |
| Unknown major | older worker refuses |

The crash test is the important one: it asserts the *parent* is unaffected, which
is the entire justification for process isolation.
