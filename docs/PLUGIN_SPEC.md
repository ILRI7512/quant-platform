# Quant Platform — Plugin Specification

Status: **specification only**. The supervisor that loads plugins is M5. This
document fixes the contract now, so that a plugin written against it in M5 does
not have to be rewritten when the supervisor lands.

Nothing in M0 loads a plugin. No `.plugin.toml` file is read at runtime yet.

---

## 1. Model

A plugin is a **separate process** that speaks the platform protocol over a
local transport. It is never a shared library loaded into the engine.

Why a process and not a library:

| Property | Process | In-process library |
| --- | --- | --- |
| Crash isolation | Plugin crash cannot take the engine down | A panic is the engine's panic |
| Language freedom | Any language with a gRPC client | Rust only (or a heavy FFI layer) |
| Memory / CPU limits | Enforced by the OS | Advisory at best |
| Upgrade without restart | Restart the plugin, not the platform | Rebuild the platform |
| Unclean teardown | Kill the process | Leak or UB |

The cost is IPC latency, which is acceptable: a strategy that needs
sub-millisecond order placement is not what this platform targets in the first
release.

---

## 2. Kinds

| Kind | Runs in | Purpose | Milestone |
| --- | --- | --- | --- |
| `broker` | Python | Broker connectivity (MT5 first) | M3 |
| `datasource` | Python | Market data ingestion | M4 |
| `strategy` | Python | Signal generation | M6 |
| `indicator` | Python | Indicator computation | M6 |
| `model` | Python | AI/ML inference | M6 |
| `ui` | TypeScript | Management surface extension | M7 |

The engine treats every kind through the same lifecycle. The kind only selects
which capability the supervisor expects the plugin to advertise.

---

## 3. Manifest

One file, `plugin.toml`, in the plugin root. Parsed and validated by the
supervisor **before** the process is started: an invalid manifest means the
process never runs.

```toml
[plugin]
# Reverse-DNS, unique per installation. Used as the stable identity in logs,
# audit records and the registry.
id = "io.quant.broker.mt5"
kind = "broker"
# Semantic version of the plugin itself.
version = "0.1.0"
display_name = "MetaTrader 5 Connector"
description = "Read-only MT5 account and market data bridge."
# Manifest schema revision, not the plugin version. Must be 1 in M0.
manifest_version = 1

[plugin.requires]
# Protocol revisions this plugin can speak, as a semver-like range.
protocol = ">=1.0, <2.0"
platform = ">=0.1.0"
# Optional capability ids the host must provide before this plugin starts.
capabilities = ["quant.v1.events"]

[process]
# Executed as an argv vector: no shell, no quoting ambiguity, no injection
# through a crafted manifest.
command = ["python", "-m", "quant_runtime.broker.mt5"]
# Working directory, relative to the plugin root. "." is the plugin root.
workdir = "."
# Environment passed through. Everything else is dropped, so a plugin cannot
# read an unrelated secret from the ambient environment.
env_allowlist = ["QUANT_LOG_LEVEL", "MT5_TERMINAL_PATH"]
# Seconds allowed for the process to reach READY before it is killed.
startup_timeout_secs = 30
# Seconds allowed for a graceful stop before SIGKILL.
shutdown_timeout_secs = 10
# Restart policy: "never" | "on-failure" | "always".
restart = "on-failure"
max_restarts = 3

[transport]
# The supervisor allocates the port and passes it as QUANT_PLUGIN_ENDPOINT.
# A plugin must never bind a fixed port: two plugins would collide.
mode = "grpc"
# Address family is always loopback. A plugin has no reason to listen off-host.
bind = "127.0.0.1:0"

[permissions]
# Capabilities the plugin declares it needs. Anything not listed is denied.
# Declared permissions are shown to the operator at install time.
network = false
filesystem = ["read:$PLUGIN_ROOT"]
# Orders are a distinct permission because they are irreversible.
place_orders = false
read_account = true

[limits]
max_memory_mb = 512
max_cpu_percent = 50
max_open_files = 256
```

### Field rules

| Field | Rule |
| --- | --- |
| `plugin.id` | Reverse-DNS, `[a-z0-9.-]`, unique |
| `plugin.kind` | One of the kinds in §2 |
| `plugin.manifest_version` | Must equal `1`; unknown values refuse to load |
| `plugin.requires.protocol` | Must intersect the server's revision |
| `process.command` | Argv vector, never a shell string |
| `process.env_allowlist` | Explicit; no inheritance |
| `transport.bind` | Must be loopback; `port 0` means "let the OS choose" |
| `permissions.*` | Absent means denied, never "unrestricted" |

**An unknown key is a load error.** Forward compatibility is not a reason to
silently ignore a permission the operator thinks they granted.

---

## 4. Lifecycle

```
                  ┌──────────────┐
   manifest ok ──▶│  VALIDATED   │
                  └──────┬───────┘
                         │ process spawned
                  ┌──────▼───────┐
                  │  STARTING    │──▶ health probe every 500 ms
                  └──────┬───────┘
              READY ─────┤ timeout / crash
                         │            └──▶ FAILED
                  ┌──────▼───────┐
                  │    READY     │◀──┐
                  └──────┬───────┘   │ restart (policy permitting)
              DEGRADED ──┤           │
                         │           │
                  ┌──────▼───────┐   │
                  │   STOPPING   │───┘
                  └──────┬───────┘
                         │ exited
                  ┌──────▼───────┐
                  │   STOPPED    │
                  └──────────────┘
```

States are reported on the `SYSTEM` push channel so the UI can show them.

### Transitions

| From | Event | To |
| --- | --- | --- |
| — | manifest valid | `VALIDATED` |
| `VALIDATED` | spawn succeeded | `STARTING` |
| `STARTING` | health returns `SERVING` | `READY` |
| `STARTING` | timeout / exit / health `DOWN` | `FAILED` |
| `READY` | health `DEGRADED` | `READY` (reported degraded) |
| `READY` | health `DOWN` | `STOPPING`, then restart policy |
| `READY` | operator stop | `STOPPING` |
| `STOPPING` | exit within `shutdown_timeout_secs` | `STOPPED` |
| `STOPPING` | timeout | killed → `STOPPED` |
| `FAILED` | restart budget remains | `STARTING` |
| `FAILED` | budget exhausted | `FAILED` (terminal) |

### Required plugin behaviours

1. **Bind only the endpoint given in `QUANT_PLUGIN_ENDPOINT`.**
2. **Report `SERVING` only when actually able to serve.** A plugin that has a
   terminal open but no account logged in is `DEGRADED`, never `SERVING`.
3. **Exit non-zero on unrecoverable failure.** Exit code 0 means "I finished",
   not "I gave up".
4. **Flush logs before exiting.** A crash report with no log is not a report.
5. **Never print a credential**, including in a panic message or a backtrace.

---

## 5. Isolation rules

These are architecture constraints, not style preferences.

| Rule | Rationale |
| --- | --- |
| A plugin never imports another plugin's code | Otherwise "modular" is decorative; an upgrade breaks an unrelated plugin |
| Plugins communicate only through the platform protocol | One contract to version, one to audit |
| A plugin never opens another plugin's files | Enforced by the `filesystem` permission |
| A plugin never talks to a broker directly on behalf of another | Credentials stay in one process |
| The engine never links plugin code | A plugin cannot change engine behaviour |

### Data crossing the boundary

Everything a plugin sends is **validated by the engine** before it reaches
another component. A malformed frame from a plugin is a plugin bug and is
logged as one; it never becomes an engine crash.

---

## 6. Versioning

| Thing | Versioned by | Breaking change means |
| --- | --- | --- |
| Manifest schema | `plugin.manifest_version` | New number; old manifests refused |
| Plugin ↔ engine protocol | `plugin.requires.protocol` | Range no longer intersects |
| Plugin binary | `plugin.version` | Operator-visible upgrade |

A plugin that requires `protocol = ">=2.0"` will not load on a `1.x` engine.
That is the intended behaviour: refusing to start is better than undefined
behavior at runtime.

---

## 7. Audit

Every lifecycle transition is recorded with:

| Field | Contents |
| --- | --- |
| `at` | Timestamp |
| `plugin_id` | From the manifest |
| `from_state`, `to_state` | Transition |
| `reason` | `"health timeout"`, `"operator stop"`, `"crash: exit 1"` |
| `request_id` | When the transition was operator-initiated |

An operator asking "why did the MT5 connector restart at 03:14" must be able to
answer it from the audit log alone.

---

## 8. What M0 fixes and what it defers

**Fixed now** (so M5 implements, rather than invents): manifest fields, state
machine, isolation rules, versioning rules, audit fields.

**Deferred to M5**: the supervisor implementation, the plugin registry, the
permission enforcement mechanism (sandbox vs. advisory), and the install/update
flow.

**Deferred to M3**: the concrete MT5 plugin manifest, and whether the terminal
runs in the same process as the connector (it must not: the MT5 Python package
is a COM/DLL binding that can block, and blocking the connector's own gRPC
server would deadlock health checks).
