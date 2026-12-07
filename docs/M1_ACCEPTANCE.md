# M1 验收报告 — 架构验收与稳定化

- 版本：1.0
- 日期：2026-12-07
- 阶段：M1（架构验收、稳定化、自动化测试）
- 前置：M0 已通过人工验收
- 结论：**通过，建议进入 M2**

本报告覆盖 M1 任务书要求的五个阶段（代码审计、接口与协议验收、真实进程测试、
CI 集成、验收报告）。M1 不新增业务功能；所有变更均为正确性、可观测性与可测性修复。

---

## 1. 实际完成模块清单

### 1.1 Rust 工作区（5,705 行）

| Crate | 职责 | 关键模块 |
| --- | --- | --- |
| `quant-engine` | 领域核心，零传输依赖 | `config`、`error`、`health`、`protocol`、`version` |
| `quant-engine-api` | 应用层：用例、上下文、事件、脱敏 | `app`、`context`、`events`、`redact`、`usecases/` |
| `quant-engine-server` | 传输适配：gRPC / gRPC-Web / WebSocket | `grpc/{service,status}`、`ws/{session,hub,pump,codec,channels}`、`conversion`、`server` |
| `quant-proto` | 由 `.proto` 生成的类型 | 构建期生成，仅类型 |

传输适配层不含业务规则：`service.rs` 的每个方法只做「读请求 → 建上下文 → 调用用例 →
翻译结果」四步，因此该文件的缺陷只可能是翻译缺陷。

### 1.2 Python 运行时

`python/quant_runtime`：gRPC 客户端、错误映射、模型、生成的 stub。M1 未扩展其业务
能力（属 M2），仅保证与 Rust 服务端的线格式一致。

### 1.3 Web 管理界面

`web/`：Vite + React 19 + TypeScript。传输层在 `src/api/`：

| 文件 | 职责 |
| --- | --- |
| `grpcWeb.ts` | gRPC-Web 客户端（Connect 传输） |
| `pushChannel.ts` | WebSocket 通道：握手、序号、重连、epoch 校验 |
| `retry.ts` | 重试与退避策略 |
| `frames.ts` | 二进制帧编解码 |
| `testing.ts` | 测试用探针（仅测试引用） |

### 1.4 协议与文档

`proto/quant/v1/{common,system,events}.proto` 是唯一协议源；Rust、Python、TypeScript
三端均由它生成，不存在重复定义。文档 1,792 行，另含 7 份 ADR。

### 1.5 基础设施

- `scripts/integration.{sh,ps1}`：一键集成（构建 → 三端测试 → kill -9 → 重启 → 复验）。
- `.github/workflows/ci.yml`：四作业门禁（rust / python / web / end-to-end）。

---

## 2. 模块接口及依赖关系

### 2.1 依赖方向（严格单向，无环）

```
quant-proto  ←  quant-engine-server
quant-engine ←  quant-engine-api  ←  quant-engine-server
```

`quant-engine` 不依赖 `tonic`、`prost` 或任何传输库——这是「未来替换 Tonic 的成本」的
具体保障：替换传输层时，只有 `quant-engine-server` 的 `grpc/` 与 `ws/` 需要重写，领域与
应用层零改动。

`quant-engine-api` 依赖 `tokio` 仅为事件总线，不依赖 gRPC 类型。

### 2.2 对外接口

| 接口 | 协议 | 端点 |
| --- | --- | --- |
| `SystemService` | gRPC / gRPC-Web | `:50051` |
| 推送通道 | WebSocket | `:50052/ws` |

`SystemService` 方法：`GetVersion`、`Negotiate`、`GetHealth`、`Echo`、`StreamHealth`、`Ping`。

### 2.3 版本协商与业务前置条件的边界

这是 M1 明确要求区分的两类结果：

| 情形 | 返回 | 理由 |
| --- | --- | --- |
| 协议修订不兼容 | **RPC 成功**，`compatible=false` + 服务端可用版本 + `ErrorDetail` | 客户端需要读到可降级的版本区间，不能从裸状态码猜测 |
| 缺少版本字段 | `INVALID_ARGUMENT`（3） | 请求畸形，不是「不兼容」 |
| `client` 为空 | `INVALID_ARGUMENT`（3） | 审计需要身份 |
| deadline 已过 | `DEADLINE_EXCEEDED`（4） | 调用方已放弃 |
| 未满足业务前置条件 | `FAILED_PRECONDITION` 及对应码 | 真正不该执行 |

---

## 3. 测试覆盖范围

### 3.1 汇总（全部真实执行，无 mock 替代关键链路）

| 套件 | 数量 | 结果 |
| --- | --- | --- |
| Rust `cargo test --workspace` | **174** | 全部通过 |
| Rust `clippy -D warnings` | — | 零告警 |
| Rust `cargo fmt --check` | — | 无漂移 |
| Python `pytest`（无服务端） | 22 | 通过 |
| Python `pytest`（真实服务端） | 10 | 通过 |
| Web 单元 `vitest`（无服务端） | 32 | 通过 |
| Web 端到端 `vitest`（真实服务端） | 19 | 通过 |
| Web `tsc --noEmit` / `eslint` / `vite build` | — | 全部通过 |
| **合计** | **257** | **全部通过** |

Rust 分布：`quant-engine` 38、`quant-engine-api` 38、`quant-engine-server`（单元）48、
`grpc_web` 5、`journal_contract` 7、`protocol_compat` 9、`push_channel` 16、
`real_process` 7、`system_service` 6，其余为空套件。

> 计数以 `cargo test --workspace` 的实际输出为准（macOS/Linux 上 `real_process` 另有一个
> `#[cfg(unix)]` 的 SIGTERM 用例，故在那两个平台为 175）。

### 3.2 Phase 2 — 接口与协议验收

| 验收项 | 测试 | 断言 |
| --- | --- | --- |
| engine-api 与 engine-server 边界 | 依赖图 + clippy | 领域层无传输依赖 |
| 协议兼容 / 降级 / 不兼容 | `protocol_compat.rs`（9） | 三类结果分别断言，含 revision 下限 |
| Journal 持久性与顺序 | `journal_contract.rs`（7） | 跨会话顺序、重放边界、单写者 |
| 断线重连与断点恢复 | `push_channel.rs` + `live.test.ts` | 带 epoch 续传不重同步；无 epoch 强制重同步 |
| 重复请求无副作用 | `a_duplicate_request_produces_an_identical_answer…` | 两次调用结果一致且不增加状态 |

### 3.3 Phase 3 — 真实进程测试

`tests/real_process.rs`（7 项）真正 spawn `cargo` 产出的二进制，不经过任何 mock：

| 测试 | 验证 |
| --- | --- |
| `a_real_process_serves_grpc_and_the_push_channel` | 进程同时提供 gRPC 与推送通道 |
| `the_correlation_id_survives_from_grpc_to_the_push_channel` | `x-request-id` 从 RPC 贯穿到推送日志的 `LogRecord.request_id` |
| `an_expired_deadline_is_reported_as_deadline_exceeded` | 信封 deadline 过期 → 码 4 |
| `a_duplicate_request_produces_an_identical_answer_without_extra_state_change` | 幂等 |
| `frames_from_a_real_process_are_strictly_ordered` | 5 次调用后推送序号严格递增 |
| `a_hard_kill_releases_both_listeners` | kill 后两个端口均释放，新进程可复用同一端口 |
| `a_restart_issues_a_new_epoch_and_refuses_the_old_position` | 重启后 epoch 变更，旧位置被拒绝并强制重同步 |

gRPC-Web 线级测试（`grpc_web.rs`，5 项）绕开 tonic 客户端，直接以 hyper 发送原始帧，
覆盖浏览器真实看到的形状：unary 数据帧 + trailer、错误经 header/trailer 回传、服务端流
多帧、wire 级 `grpc-timeout` 过期 → 码 4、非 web content-type 被拒绝。

### 3.4 Phase 4 — CI 集成

`.github/workflows/ci.yml` 四个作业，任一失败即阻止合并：

| 作业 | 内容 |
| --- | --- |
| `rust` | fmt → clippy(-D warnings) → build → test，三平台矩阵（Linux/Windows/macOS） |
| `python` | 单元测试 → 启动真实引擎 → `-m integration` |
| `web` | typecheck → lint → build → unit test |
| `end-to-end` | 依赖前三者，运行 `scripts/integration.sh` 全流程；失败时上传引擎日志 |

CI 中不使用 mock 替代关键链路；Rust 的 `real_process` 套件包含在 `cargo test --workspace`
中，因此每个平台都真实验证 spawn / kill / restart。

---

## 4. 本轮发现并修复的问题

| # | 问题 | 严重程度 | 影响 | 修复 |
| --- | --- | --- | --- | --- |
| 1 | deadline 策略不统一：仅 `Negotiate` 读取 `grpc-timeout` 与信封 deadline，`GetVersion`/`GetHealth`/`Echo`/`StreamHealth` 完全不读 | **高** | 浏览器只能通过 header 表达预算，其已放弃的请求仍被完整执行；无法观测 | 抽出 `authorize_context()`，五个 RPC 统一走同一入口；新增 wire 级测试 |
| 2 | 真实进程测试断言 `ServerInfo.version.major == 1` | 中（测试缺陷） | 将构建版本误当协议修订，测试本身错误 | 改为断言 `protocol.major == 1`，并断言版本三元组非 `0.0.0` |
| 3 | 真实进程测试试图用 tonic 客户端验证 `grpc-timeout` | 中（测试缺陷） | tonic 客户端本地消费该头并报 `Cancelled`，请求从未发出，测试永不可能通过 | 移到 `grpc_web.rs` 以原始帧验证 |
| 4 | Web E2E 重连断言 `resyncRequired === false`，但探针未发送 `epoch` | **高** | 断言与协议契约矛盾；若按探针行为实现，重启后客户端会静默停留在过期状态 | 探针补充 `epoch`；新增「无 epoch 必须强制重同步」反向断言（ADR-0007） |
| 5 | `npm run lint` 不可用：无 eslint 依赖、无配置 | 中 | 该门禁形同虚设 | 加入 eslint 9 + typescript-eslint，编写 `eslint.config.js`，修复一个真实未使用绑定 |
| 6 | `cargo fmt` 存在漂移 | 低 | CI 无法以 fmt 为门禁 | 全量格式化 |
| 7 | 集成脚本未纳入真实进程套件 | 中 | 一键脚本不覆盖 kill/restart | 说明并确认 `cargo test --workspace` 已包含 |

M1 前序审计（Phase 1）另修复 4 项数据完整性缺陷（单写者 journal、无连接时事件丢失、
控制帧占用重放序号、缺优雅关闭），已在 `M0_ACCEPTANCE.md` §6 #5–#8 记录。

---

## 5. 未解决问题与技术债务

| # | 项目 | 级别 | 影响 | 计划 |
| --- | --- | --- | --- | --- |
| 1 | 无 TLS | 中 | 明文传输，仅限本机 | M2 |
| 2 | 无鉴权 | 中 | 任何本机进程可连接 | M2 |
| 3 | 推送环形缓冲容量固定 | 低 | 溢出即强制全量重同步 | 按通道可配 |
| 4 | `version_to_proto` 不填 `git_sha`/`build_time`，由 `server_info` 补 | 低 | 两处逻辑分散，易漏 | 合并到单一转换 |
| 5 | Python 运行时无业务逻辑 | — | 属 M2 范围 | M2 |
| 6 | 无性能/压力测试 | 中 | 吞吐与延迟无基线，容量规划无据 | M2 引入基准 |
| 7 | 单进程、无水平扩展设计 | 低 | journal 与 epoch 均为进程内状态 | M3+ 再议 |
| 8 | `eslint` 规则集刻意最小 | 低 | 类型相关规则交由 `tsc` | 按需扩展 |

---

## 6. 性能与稳定性风险

| 风险 | 现状 | 说明 |
| --- | --- | --- |
| 吞吐未知 | 未测 | 无基准，M2 应建立 `Echo`/`GetHealth` 的 QPS 与 p99 基线 |
| journal 内存增长 | 有界 | 环形缓冲，容量固定；溢出触发重同步而非无界增长 |
| `Arc<Mutex<Journal>>` 争用 | 未测 | 单写者模型下写路径串行；高并发订阅时需实测 |
| 重启期间事件丢失 | 已设计处理 | 重启产生新 epoch，客户端被明确要求重同步，不会静默错乱 |
| 端口占用竞态 | 已缓解 | 真实进程测试以 3 次重试规避探测与绑定之间的窗口 |
| 时钟依赖 | 已隔离 | deadline 用单调时钟；仅信封 deadline 用墙上时钟 |

---

## 7. M1 验收结论

**通过。**

M0 交付的架构未经改动即通过了 M1 的验收：依赖方向单向、领域层无传输依赖、协议单一
来源、传输职责划分清晰。M1 的工作是让「测试通过的代码」达到「可持续扩展的可靠基础
设施」，具体体现在：

1. **一致性**：deadline 从一个 RPC 的特例变成全体 RPC 的统一策略，并有线级测试锁定。
2. **真实性**：真实进程测试覆盖 spawn / kill -9 / 重启 / 端口释放 / 序号有序，全部
   以真实进程执行，未使用 mock 替代关键链路。
3. **门禁**：CI 四作业覆盖三平台，fmt / clippy / typecheck / lint / build / test 全部
   为阻断项。
4. **可追溯**：所有断言失败均定位到具体契约（epoch、deadline、序号、错误码），而未
   通过放宽断言来「修复」。

未降低任何测试断言：本轮发现的两处测试缺陷均以**加强**断言的方式修正（新增 epoch
反向断言、新增 wire 级 deadline 用例）。

**建议进入 M2。**

---

## 8. M2 开发建议

1. **先补安全基线**：TLS + token 鉴权是接入 MT5 前的硬前置，二者都不改变现有分层。
2. **建立性能基线**：在 M2 功能开发前先测 `Echo`/`GetHealth`/`StreamHealth` 的 QPS 与
   p99，后续每个阶段对比，避免性能债累积到无法定位。
3. **Python 运行时落地**：当前仅为客户端骨架，M2 应实现 runtime 进程模型（独立进程、
   生命周期、与 Rust 的 gRPC 契约），并沿用本阶段的「真实进程 + 不 mock 关键链路」标准。
4. **聚合 `version_to_proto`**：技术债务 #4 应在下次触碰 `conversion.rs` 时一并解决。
5. **保持 CI 门禁不降级**：新增模块必须同时新增对应测试，`real_process` 套件应随进程
   模型扩展而扩展，而非被更快的 mock 替换。
6. **插件隔离预研**：M5 的独立进程隔离会影响事件总线的边界，建议 M2 先确定事件总线是否
   需要跨进程，以免 M5 时被动重构。

---

## 附录：复现方式

```bash
# 完整门禁（构建 + 三端测试 + 崩溃恢复）
bash scripts/integration.sh

# 仅无需网络的部分
bash scripts/integration.sh --rust-only

# 分项
cargo test --workspace
cargo clippy --workspace --all-targets -- -D warnings
cargo fmt --all -- --check
cd python/quant_runtime && python -m pytest tests -q
cd web && npm run typecheck && npm run lint && npm test
```
