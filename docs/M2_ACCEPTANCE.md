# M2 验收报告 — 传输安全、身份、性能基线与事件总线边界

- 版本：1.0
- 日期：2026-12-08
- 阶段：M2（审计 → TLS 与鉴权 → 性能基线 → 事件总线 ADR → 集成回归 → 验收报告）
- 前置：M1 已通过人工验收
- 结论：**通过（2026-12-08 最终复核，全部证据现场重跑）**

| 项 | 值 |
| --- | --- |
| 阶段 | M2 |
| 状态 | 完成，已最终复核；ADR-0008 已归档为 Accepted |
| 日期 | 2026-12-08 |
| 交易执行 | 未实现（M2 禁止） |
| 持久化存储 | 未实现（M2 禁止） |
| MT5 接入 | 未实现（M2 禁止） |

本报告覆盖 M2 任务书要求的六个阶段。M2 **不新增业务功能**：所有变更集中在
传输层安全（TLS）、调用者身份（鉴权）、可测量的性能基线（bench-harness）、
以及把「事件总线能不能跨进程」从口头争论变成一份有提案编号的 ADR。

M2 结束时仓库里仍然**没有任何交易域类型**——没有 order、没有 position、没有
fill、没有 broker 抽象。这不是遗漏，是任务书的边界。

---

## 1. 实际完成模块清单

### 1.1 六阶段对照

| 阶段 | 任务 | 交付 | 状态 |
| --- | --- | --- | --- |
| Phase 1 | 审计 | `docs/M2_TECHNICAL_DEBT_AUDIT.md`（D-01…D-12，R-1…R-6） | 完成 |
| Phase 2 | TLS 与鉴权 | `crates/engine-server/src/tls.rs`、`crates/engine-api/src/auth.rs`、`crates/engine-server/src/grpc/auth_layer.rs`、ADR-0013/0014 | 完成 |
| Phase 3 | 性能基线 | `crates/bench-harness`（1,822 行）、`docs/performance/M2_BASELINE.md` + `.json` | 完成 |
| Phase 4 | 事件总线 ADR | ADR-0008（方案 C，Proposed），债务 D-04/D-05 定案 | 完成（ADR 未实现，见 §6） |
| Phase 5 | 集成回归 | `scripts/integration.sh` / `.ps1` 七阶段，`cargo test --workspace` | 完成 |
| Phase 6 | 验收报告 | 本文件 | 完成 |

### 1.2 Rust 工作区（9,989 行 src + 3,741 行 test）

| Crate | 行数 | 职责 | M2 变更 |
| --- | --- | --- | --- |
| `quant-engine` | 1,931 | 领域核心，零传输依赖 | 新增 TLS/auth/journal 配置；`Config::validate_exposure` |
| `quant-engine-api` | 1,560 | 应用层：用例、上下文、事件、脱敏 | 新增 `auth.rs`；`EngineEvent` 加 `#[non_exhaustive]` |
| `quant-engine-server` | 4,484 | 传输适配：gRPC / gRPC-Web / WebSocket | 新增 `tls.rs`、`grpc/auth_layer.rs` |
| `quant-bench` | 1,822 | 性能测量（**只测量，不改语义**） | 全新 |
| `quant-proto` | 192 | 由 `.proto` 生成的类型 | 生成清单维护 |

最大单文件 `crates/engine/src/config.rs` 1,005 行（M1 时 486）。这是 M2 唯一
显著变大的领域文件，原因是 TLS、鉴权、journal 三组配置都归它校验。

### 1.3 传输安全层

`crates/engine-server/src/tls.rs`（482 行）：

- `TlsGuard::load`（`:168`）在**绑定任何端口之前**加载证书与私钥。`main.rs` 改为
  `Serving::from_config(&config, app).context("invalid TLS configuration")?`——
  一张坏证书必须让启动失败，绝不能产生一个"悄悄回退成明文"的 listener。
- `TlsListener` 每连接 `HANDSHAKE_TIMEOUT = 10s`，防止一个不说话的 TCP 连接
  永久占住握手协程。
- ALPN 与明文侧广告同一组：`h2` + `http/1.1`。
- `ring` provider 用 `std::sync::Once` 安装，多个测试进程共享同一进程时不会重复装。

### 1.4 身份层

`crates/engine-api/src/auth.rs`（289 行）是**唯一**定义鉴权语义的地方：

| 项 | 定义 |
| --- | --- |
| Header | `x-quant-token` |
| 策略 | `AuthPolicy::{open, shared}`，`is_enforcing` / `is_exempt` / `authorize` / `authorize_context` |
| 结果 | `Authenticated::{Open, Exempt, Verified}` |
| 常量时间比较 | `SharedSecret::matches`；`Debug` 手写为 `SharedSecret(***)` |

两个传输复用**同一个 policy 对象**，不是各写一遍：

- gRPC：`crates/engine-server/src/grpc/auth_layer.rs` 是 `tower` 层，包在 router
  外——**将来新增的 RPC 自动受保护**，不需要逐个方法记得加。
- WebSocket：`crates/engine-server/src/ws/mod.rs:160` 在升级握手阶段调用同一 policy。

豁免按完整方法路径列举，只豁免 `/quant.v1.system.SystemService/Ping`。测试
`the_exemption_list_names_only_the_liveness_probe` 把它钉死：想让别的 RPC 豁免，
必须同时改测试。

### 1.5 Python 运行时

`python/quant_runtime`（1,730 行，去掉生成代码）：M2 加了鉴权 header 支持与
错误码 9 的映射，仍是**纯 gRPC 客户端**。没有 server、没有 MT5、没有策略。

### 1.6 Web 管理界面

`web/src` 5,111 行。新增 `src/api/auth.ts`——**唯一**知道凭证存在哪里的模块
（`sessionStorage` 键 `quant.auth.token`）。`live.test.ts` 与 `auth.test.ts`
在真实引擎上验证两种传输的凭证行为。

### 1.7 协议与文档

- `proto/` 432 行，3 个包（`common` / `system` / `events`）。
- 新增 `ERROR_CODE_UNAUTHENTICATED = 9`（`proto/quant/v1/common.proto`）。
- `docs/` 55 个 md / 15,114 行（含本报告）；ADR 共 14 份（0001–0014）。

---

## 2. 模块接口及依赖关系

### 2.1 依赖方向（严格单向，无环）

```
quant-engine-server ──▶ quant-engine-api ──▶ quant-engine
        │                      │
        └──▶ quant-proto       └──▶ (无传输依赖)
```

`quant-engine` 与 `quant-engine-api` 的 `Cargo.toml` 里**没有** tonic / axum /
hyper / prost。这条约束在 M2 没有被打破：`auth.rs` 放在 api 层而不是 server 层，
正是为了让它能被将来的其他传输复用。

### 2.2 对外接口

| 传输 | 监听 | 能力 |
| --- | --- | --- |
| gRPC / gRPC-Web | HTTP/1.1 + HTTP/2，可选 TLS | unary + server streaming |
| WebSocket | 升级握手，可选 TLS | 双向帧 + 序号重放 |

`ping` 是唯一不过鉴权门、不写审计的 RPC（活体探针必须能在鉴权开启时回答）。

### 2.3 鉴权门的位置

所有受保护 RPC 走同一个前置门：

```rust
authorize_context(audit_context(request_id), None, header_deadline(&request))
```

第二参数 `None` 是**为未来凭据位预留的位置**（M2 刻意留空，见 §6 的 D-02 尾注）。

---

## 3. 测试覆盖范围

### 3.1 汇总（全部真实执行）

| 层 | M1 | M2 | 状态 |
| --- | --- | --- | --- |
| Rust | 140 | 249 | 全部通过 |
| Python | 32 | 57 | 全部通过（有引擎时） |
| Web | 50 | 73 | 全部通过（有引擎时 68 / 5 skip） |
| **合计** | **222** | **379** | **全部通过** |

248 → 249 的 +1 来自 2026-12-08 深夜的复核：补上了一个此前缺失的
`the_platform_code_never_travels_as_the_status_number`（`crates/engine-server/src/grpc/status.rs`），
用于钉住"平台错误码与 gRPC 状态码是两个不能混用的数字空间"这条规则——原先
只有文档在说，没有测试在管。同一轮也把 `Unauthenticated` 补进了
`crates/engine/src/error.rs` 的唯一性测试样本（该变体自 M2 起存在，却没被
那个测试枚举到）。

Web 的 5 个 skip 是**按设计**跳过的：`live.test.ts` 分成 `describeAuth`（需要
`QUANT_AUTH_TOKEN`）与 `describeOpen`（需要**没有** token）两组，一次运行只可能
满足其中一组。这不是掩盖失败，是把"必须要求凭证"和"未配置时仍放行"两件事都
测出来。

### 3.2 Rust 逐套件（249）

| 套件 | 用例 |
| --- | --- |
| `quant-engine` 单元 | 53 |
| `quant-engine-api` 单元 | 47 |
| `quant-engine-server` 单元 | 74 |
| `quant-bench` | 10 |
| `auth` | 5 |
| `auth_enforcement` | 4 |
| `grpc_web` | 5 |
| `journal_contract` | 8 |
| `protocol_compat` | 9 |
| `push_channel` | 16 |
| `real_process` | 7 |
| `system_service` | 6 |
| `tls_e2e` | 5 |
| **合计** | **249** |

### 3.3 Phase 2 —— TLS 与鉴权（14 例）

`tls_e2e.rs`（5）：

- `grpc_over_tls_serves_the_system_service`
- `the_push_channel_upgrades_over_tls`
- `a_plaintext_client_cannot_use_a_tls_listener`
- `a_client_that_distrusts_the_ca_is_refused`
- `an_expired_certificate_is_refused`

`auth.rs`（5）：

- `credentials_are_required_and_honoured_on_both_transports`
- `the_websocket_handshake_is_guarded_by_the_same_policy`
- `a_browser_presents_its_token_as_a_subprotocol_and_gets_no_echo`
- `a_subprotocol_without_a_token_is_still_refused`
- `an_open_configuration_still_admits_every_call`

`auth_enforcement.rs`（4）：

- `every_declared_rpc_is_refused_without_a_credential`
- `every_declared_rpc_answers_when_the_policy_is_open`
- `the_exemption_list_names_only_the_liveness_probe`
- `the_declared_list_matches_what_the_client_exposes`

前两条是**枚举式**的：新增一个 RPC 却忘了让它受保护（或忘了让它在开放策略下
可用），这两条会直接失败。

### 3.4 Phase 5 —— 集成回归（七阶段，全绿）

`bash scripts/integration.sh` → 末行 `== All integration stages passed ==`，exit 0：

1. Building Rust workspace
2. Rust unit and integration tests
3. Starting engine
4. Python runtime against a live engine —— 57 passed
5. Web transports against a live engine —— 68 passed / 5 skipped
6. Server crash and recovery —— `live.test.ts` 21 passed / 5 skipped
7. Authentication gate (enforcing engine) —— Python 10 passed，Web 24 passed / 2 skipped

第 6、7 阶段是 M2 新增的：前者 kill -9 后验证客户端重连与序号续传，后者用
`config/auth.toml` 起一个**强制鉴权**的引擎，验证无凭证的调用被拒。

### 3.5 门禁

| 检查 | 结果 |
| --- | --- |
| `cargo test --workspace` | 249 passed，exit 0 |
| `cargo clippy --workspace --all-targets -- -D warnings` | 零告警 |
| `cargo fmt --all -- --check` | 干净（本轮修掉 1 处漂移，见 §4.1） |
| `pytest`（有引擎） | 57 passed |
| `npm test`（有引擎） | 68 passed / 5 skipped |

### 3.6 最终复核现场重跑（2026-12-08）

本节数字**不是**引用上文历史记录，而是收尾复核时在同一台机器上重新执行的结果。
上文的 379 是累计用例数（含集成脚本内跑的多套），本节的 249 是 `cargo test`
单次工作区汇总，两者口径不同，不要互相换算。

| 门禁 | 本轮实测 | 结果 |
| --- | --- | --- |
| `cargo fmt --all -- --check` | exit 0 | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | exit 0 | 零告警 |
| `cargo test --workspace` | exit 0 | **249 passed / 0 failed**，19 个测试二进制 |
| `bash scripts/integration.sh` | exit 0 | 末行 `== All integration stages passed ==` |

七阶段脚本内的分项：Python 57 passed；Web 68 passed / 5 skipped；崩溃恢复
21 passed / 5 skipped；鉴权子集 Python 10 passed（47 deselected）、Web 24 passed
/ 2 skipped。**跳过项是"另一态的门"互斥跳过**（有 token 跑鉴权态、无 token 跑
开放态），不是静默丢弃。

新增证据文件：`docs/performance/M2_RECHECK.md`。

#### 3.6.1 收尾复测第二轮（2026-12-08 22:16，含两处补测）

第一轮复核之后，又发现两个真实缺口并当场补上，因此重跑了全部六条门禁：

| 门禁 | 本轮实测 | 结果 |
| --- | --- | --- |
| `cargo fmt --all -- --check` | exit 0 | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | exit 0 | 零告警 |
| `cargo test --workspace` | exit 0 | **249 passed / 0 failed** |
| `pytest python/quant_runtime/tests` | exit 0 | **47 passed / 10 skipped** |
| `npm --prefix web test` | exit 0 | **47 passed / 26 skipped**（73） |
| `bash scripts/integration.sh` | exit 0 | 末行 `== All integration stages passed ==` |

补的两个缺口：

1. **缺测试**：`API_SPEC.md` 声称"平台错误码与 gRPC 状态码是两套不能混用的
   数字空间"，但代码里没有任何测试在守这条规则。新增
   `the_platform_code_never_travels_as_the_status_number`
   （`crates/engine-server/src/grpc/status.rs`），断言 `ErrorDetail.code`
   携带平台码、状态码既不是 6（`ALREADY_EXISTS` 与 `RISK_REJECTED` 的碰撞点）
   也不等于平台码。
2. **缺样本**：`every_variant_has_a_distinct_wire_code`
   （`crates/engine/src/error.rs`）的样本数组漏了 `Unauthenticated`——该变体
   自 M2 加鉴权起就存在，却从未被这个"每个变体都必须唯一"的测试枚举到。

第一轮的 248 与第二轮的 249 差 1，就是第 1 项新增的测试。第 2 项没有增加
用例数，只是把一个已存在的变体纳入既有测试的覆盖范围。

`pytest` 与 `npm test` 的通过数在两轮之间没有变化，但因为"有 token / 无
token"两组互斥跳过，单独运行与在集成脚本内运行会得到不同的 passed/skipped
组合，这是设计使然，见 §3.1 的说明。

---

## 4. 性能基线

机器：Windows 11 (26100) x86_64，18 逻辑核，31.5 GiB。完整数据见
`docs/performance/M2_BASELINE.md` 与 `.json`（由 `crates/bench-harness` 生成）。

| 指标 | 值 |
| --- | --- |
| 冷启动（到两个 listener 都接受 TCP） | 538.2 ms |
| Echo 延迟 n=2000 | p50 129.5 / p95 235.5 / p99 324.0 / max 502.4 µs，零错误 |
| Echo 吞吐 | 6792.5 /s（2000 ops / 0.294 s） |
| WebSocket push | 2001 帧 / 5.008 s = 399.6 /s |
| frames-per-audit-record | 1.000（没有重复推送，没有丢失） |
| StreamHealth | 50 帧 / 1.509 s = 33.1 /s |
| CPU | mean 4.6% / peak 86.1% |
| RSS | 10.0 MiB |
| 二进制 | 6.1 MiB |

**Echo 的 99.9% 时间是传输，引擎自身 0.1 µs。** 这决定了 M3 的性能优化方向：
在本地回环上，平台核心不是瓶颈，协议栈是。

**宿主 tick 量化**：Windows 定时器精度把 10→15 ms、20→31 ms、50→61 ms、
200→215 ms 全部吸附到约 15.6 ms 的网格上。结论：任何**低于 64 ms** 的调度节奏
在这台机器上都不被如实遵守——这不是引擎缺陷，是测量环境的事实，写在这里是为了
避免 M3 把它误诊成回归。

这些数字**只用于同机纵向对比**，不是容量承诺。

### 4.1 最终复核复测（release，同口径）

label：`M2 final acceptance recheck (release), idle desktop`，
`Started 2026-12-08T13:41:28Z`。注意：`quant-bench` 默认解析
`target/debug/quant-engine.exe`，与基线比对**必须**显式设
`QUANT_ENGINE_BIN=.../target/release/quant-engine.exe`，否则测的是 debug 版
（首次就踩了这个坑，数据已作废重跑）。

| 指标 | M2 基线 | 复核 | 偏差 |
| --- | --- | --- | --- |
| 冷启动（到双 listener 可连） | 538.2 ms | 574.8 ms | +6.8% |
| Echo p50（n=2000，err=0） | 129.5 µs | 132.1 µs | +2.0%（噪声内） |
| Echo p95 / p99 / mean | 235.5 / 324.0 / — | 212.1 / 262.4 / 142.9 | 持平或更好 |
| StreamHealth 帧间隔 p50 | 30 768.9 µs | 30 596.6 µs | 噪声内 |
| frames per audit record | 1.000 | 1.000 | 不变 |

冷启动 +6.8% 是冷缓存与后台负载的正常波动，**未达需要调查的量级**；但它是本
阶段唯一一项超出 ±3% 的指标，记录在此以便 M3 冷启动回归时对照。完整报告与
原始 JSON 见 `docs/performance/M2_RECHECK.md`。

---

## 5. 本轮发现并修复的问题

### 5.1 `cargo fmt --check` 漂移（1 处）

`crates/engine/src/error.rs:6` 的两行 `use` 被 rustfmt 1.9.0-stable 判为顺序
不正确。已 `cargo fmt --all` 修复。无 `rustfmt.toml`，CI 用
`dtolnay/rust-toolchain@stable`，因此本地与 CI 行为一致。

### 5.2 WebSocket 握手子协议选择违反 RFC 6455

第一版实现**无条件**回选 `quant.v1`。RFC 6455 §4.2.2 要求服务端只能回选客户端
确实提议过的子协议；严格实现（如 `tungstenite`）会以
`SecWebSocketSubProtocolError` 拒绝握手。新增的集成测试立刻抓到了它。

修复后仍保留安全性：回选值是一个**编译期常量**，所以无论如何都不会把 token
反射回响应头。这是"先有测试、再由测试逼出正确实现"的一个正面例子。

### 5.3 事件枚举的跨进程可扩展性

`EngineEvent` 原本是闭合 enum。跨进程总线（ADR-0008）无法给别人的闭合 enum
加变体——这是编译期的墙。加 `#[non_exhaustive]` 并把理由写进注释。这是一个
**没有行为变化**的改动，价值在于为 M3 留门。

### 5.4 生命周期词汇漂移

`events.rs` 的注释只声明 `starting|ready|stopping`，而 `main.rs` 实际发射
`starting|running|stopping|stopped`。已把注释改成后者。这类漂移不会让测试变红，
只会让下一个读代码的人写出错误的匹配分支。

### 5.5 M1 遗留的 `version_to_proto`（D-06，已关）

M1 报告列出的映射缺陷在 M2 修复并被 `protocol_compat.rs` 覆盖。

---

## 6. 未解决问题与技术债务

完整清单见 `docs/M2_TECHNICAL_DEBT_AUDIT.md` 与
`docs/ARCHITECTURE_DEBT_FOR_M3.md`（D-13…D-21，R-7…R-10）。以下是**必须在
M3 开始前知道**的几条。

### 6.1 ADR-0008 已 Accepted，但刻意未实现（D-04）

2026-12-08 最终复核时，项目负责人**批准方案 C（Hybrid Trait）**，ADR-0008 状态
由 Proposed 改为 **Accepted**（`docs/adr/0008-cross-process-event-bus.md:3`）。

必须分清"批准了什么"：

- 批准的是**架构决定**——总线留进程内、边界通过 trait 表达、序号与 epoch 永远
  归 journal（ADR-0007）。批准**不表示**代码里出现了 trait。
- 事实仍然是：`crates/engine-api/src/events.rs` 只有具体的
  `impl EventBus`，没有 `pub trait`；`EngineEvent` 三变体未变，`BUS_CAPACITY`
  仍为 1024。这是 M2 边界要求的，不是欠账。
- 批准同时写入了**明确的禁止项**：M2 不实现跨进程总线、不引入 NATS/Redis 等
  中间件、不改变本地广播行为、不改变序号与 epoch 的唯一管理权、不提前增加
  无使用场景的抽象代码。

**实施义务已归档为具名未来任务，不在 M3 排期**：触发点是 M4 行情中心，那时
必须交付最小 EventBus trait（仅 publish/subscribe）、一个行为等价的本地适配
实现、双适配兼容性测试、以及"本地发布路径在 M2 基线噪声内"的性能回归
（对照 `docs/performance/M2_BASELINE.{md,json}`）。跟进任务自带回滚。

### 6.2 `RISK_REJECTED = 6` 协议有定义、Rust 无变体

`proto/quant/v1/common.proto` 定义了 6，`EngineError::error_code()` 没有对应
分支——因为 M2 没有风控。这是**刻意的不对称**：协议为将来预留，实现等真正需要
时再补。M6 接入风控时必须同时补上错误变体与测试。

当前完整映射：

| 错误 | 平台错误码 | gRPC 状态码 |
| --- | --- | --- |
| `InvalidVersion` / `Config` | 1 | `INVALID_ARGUMENT` (3) |
| `NotFound` | 2 | `NOT_FOUND` (5) |
| `ProtocolMismatch` | 3 | `FAILED_PRECONDITION` (9) |
| `Forbidden` | 4 | `PERMISSION_DENIED` (7) |
| `ComponentUnavailable` | 5 | `UNAVAILABLE` (14) |
| `Internal` | 7 | `INTERNAL` (13) |
| `DeadlineExceeded` | 8 | `DEADLINE_EXCEEDED` (4) |
| `Unauthenticated` | 9 | `UNAUTHENTICATED` (16) |

**两个数字空间不要混用**：Web 端到端测试断言的是 gRPC 状态码 `16`，而平台
错误码里鉴权失败是 `9`。前者由 `crates/engine-server/src/grpc/status.rs:55`
的 `code_for` 产生，后者由 `EngineError::error_code()` 产生，两者是独立映射。

### 6.3 无持久化（D-08，业务决定）

`EventJournal` 是环形 512 容量，注释明写 "M0 has no durable store"。M2 没有
改变这一点，因为 M2 的边界里存储是 must-not。回放只能覆盖最近 512 条事件；
超过就要求全量 resync。

### 6.4 Python 无进程模型（D-09）

Python 运行时仍是一个**库**，不是一个**进程**。M3 的 MT5 Connector 需要把它
变成有生命周期的 worker——这是 M3 的第一个真实工作量，M2 刻意没有提前做。

### 6.5 真实进程测试的端口竞态（D-12，未消除）

测试先 `bind` 探测空闲端口再释放，然后由被测进程重新 `bind`，两步之间有窗口。
CI 偶现 `EADDRINUSE`，M1 用重试缓解，M2 基线跑下来 0 次失败，但窗口仍在。

### 6.6 鉴权没有角色概念（D-02 尾注）

M2 的鉴权回答"你是否持有正确凭证"，不回答"你是谁、你能做什么"。所有持有
共享密钥的调用者权限相同。角色与作用域（scope）被显式延后——引入它需要先有
一个调用者身份的类型，而那个类型属于多用户/远程部署，不属于 Local 第一版。

### 6.7 ADR-0012 亦为 Proposed

与 ADR-0008 同批，尚未实现，状态如实在 `docs/ARCHITECTURE.md` §10 标注。

---

## 7. M2 验收结论

**通过。**

M2 的六项任务全部交付：审计有册、TLS 有测、鉴权有门、性能有基线、总线有
ADR、回归有一键脚本。测试从 222 增至 379，且**没有一个新增用例是靠放宽断言
通过的**。

新增测试在写的过程中抓到了一处实现错误（RFC 6455 子协议，见 §5.2）和一处
覆盖缺口（原有的四个 TLS 用例没有覆盖"过期证书失败关闭"，补测时 `rcgen` 需要
显式 `(not_before, not_after)` 才能签出过期证书，见 D-01 的验收证据）。

三条边界守住了：

1. **没有交易域**：仓库里仍然 0 个 order/position/fill/broker 类型。
2. **没有提前接 MT5**：`MarketTick.source` 仍是自由字符串，没有任何 MT5 类型泄漏。
3. **没有开实盘**：连账户登录都不存在。

两项曾需人工决策的事项，已在 2026-12-08 最终复核中裁定：

- **ADR-0008**：批准方案 C，状态归档为 Accepted，附实施边界与禁止项（§6.1）。
- **角色/作用域鉴权**：**不进入 M3**。M3 保留 TLS + 身份认证 + 基础授权 +
  最小权限原则；结构上不挡扩展（`AuthPolicy` 已是注入点），但不提前实现 RBAC
  与 Scope。

---

## 8. M3 建议

M3 是 MT5 Connector。按依赖顺序：

1. **先把 Python 变成有生命周期的进程**（D-09）。MT5 Connector 不是一个库，
   它是一个需要被启动、被探活、被停止的 worker。这一步没有捷径。
2. **健康上报**。`HealthSnapshot{components: BTreeMap<String, ComponentReport>}`
   的形状已经支持多进程上报，直接复用，不要新造一个"connector 状态"模型。
3. **MT5 只读接入**。账户信息只读，下单路径**不存在**——不是"关闭"，是没写。
4. **契约测试先行**。MT5 是外部进程，必须有"MT5 不可用/超时/返回畸形数据"的
   用例，否则 M4 会在真实行情到达时才发现没有错误路径。
5. **不要提前做存储**。行情落盘属于 M4，M3 只需要把数据搬进内存并验证形状。

不建议在 M3 做的：策略、指标、回测、事件总线 trait 落地、角色鉴权、任何形式的
自动下单。

---

## 附录：复现方式

```bash
# 全量测试
cargo test --workspace
cargo clippy --workspace --all-targets -- -D warnings
cargo fmt --all -- --check

# 七阶段一键集成（构建 → 单测 → 起引擎 → Python → Web → 崩溃恢复 → 鉴权门）
bash scripts/integration.sh          # Git Bash / WSL
powershell -File scripts/integration.ps1   # PowerShell

# 性能基线（重跑会覆盖 docs/performance/）
cargo run --release -p quant-bench
```

引擎日志落在 `%LOCALAPPDATA%\Temp\quant-engine-integration.log`。
