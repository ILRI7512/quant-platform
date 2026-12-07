# M0 验收报告 — 工程基础设施

| 项 | 值 |
| --- | --- |
| 阶段 | M0（工程基础设施） |
| 状态 | **待人工验收** |
| 日期 | 2026-12-07 |
| 交易执行 | **未实现**（按约束，M0 不含任何下单路径） |
| 持久化存储 | **未接入**（无 SQLite / Parquet / DuckDB 依赖） |

---

## 1. 交付物清单

| 类别 | 交付物 | 位置 |
| --- | --- | --- |
| 设计文档 | 架构总览 | `docs/ARCHITECTURE.md` |
| | API 规范 | `docs/API_SPEC.md` |
| | 插件规范 | `docs/PLUGIN_SPEC.md` |
| | 数据模型 | `docs/DATA_SCHEMA.md` |
| | 安全规范 | `docs/SECURITY.md` |
| | 架构决策记录 | `docs/adr/0001`–`0005` |
| 协议 | Protobuf 定义（唯一真源） | `proto/quant/v1/{common,system,events}.proto` |
| Rust | `quant-engine`（领域层） | `crates/engine/` |
| | `quant-engine-api`（trait 边界） | `crates/engine-api/` |
| | `quant-engine-server`（Tonic + WS 传输） | `crates/engine-server/` |
| | `quant-proto`（代码生成） | `crates/proto-gen/` |
| Python | 运行时骨架 + gRPC 客户端 | `python/quant_runtime/` |
| TypeScript | Vite + React 管理界面 | `web/` |
| 配置 | 开发环境配置 | `config/dev.toml` |
| 脚本 | 一键集成测试（POSIX） | `scripts/integration.sh` |
| | 一键集成测试（Windows） | `scripts/integration.ps1` |

---

## 2. 验收项对照

### 2.1 架构约束

| 要求 | 实现 | 证据 |
| --- | --- | --- |
| Rust + Tonic 作为核心服务端 | 保留 | `crates/engine-server/src/grpc/` |
| Python ↔ Rust 标准 gRPC | 保留 | `python/quant_runtime/transport.py` |
| Web：Vite + React + TypeScript | 保留 | `web/package.json` |
| Web gRPC-Web（unary） | 已实现并测试 | ADR-0001、§3.2 |
| Web gRPC-Web（server streaming） | 已实现并测试 | ADR-0001、§3.3 |
| 独立 WebSocket 通道 | 已实现并测试 | ADR-0001、§3.4 |
| WebSocket 承载行情/订单状态/日志/事件 | 四类通道均已定义 | `proto/quant/v1/events.proto` |
| Protobuf 单一真源 | 三端共用同一 `.proto` | ADR-0003、§3.7 |
| RPC 实现与业务逻辑隔离 | 经 `engine-api` trait 边界 | ADR-0002、§3.8 |
| M0 不接入存储 | 无相关依赖 | §5 |
| 不加入交易执行功能 | 无下单 RPC、无交易路径 | §5 |

### 2.2 传输职责划分

两种传输职责不重叠，避免同一能力有两套实现：

- **gRPC-Web**：请求/响应语义明确的调用（版本、协商、健康、回显），以及有界的服务端流（`StreamHealth`）。
- **WebSocket**：订阅型、服务端主动推送、需要跨断线续传的通道（行情、订单状态、日志、事件）。

选型理由与替代方案见 `docs/adr/0001-transport-split.md`。

---

## 3. 自动化验收测试

### 3.1 汇总

| 套件 | 数量 | 结果 |
| --- | --- | --- |
| Rust（`cargo test --workspace`） | **140** | 全部通过 |
| Python（`pytest`） | **32** | 全部通过 |
| Web 单元（`vitest`，无需服务端） | **32** | 全部通过 |
| Web 端到端（`vitest`，真实服务端） | **18** | 全部通过 |
| **合计** | **222** | **全部通过** |

Rust 分布：`quant-engine` 38、`quant-engine-api` 38、`quant-engine-server` 41、
`grpc_web` 4、`push_channel` 13、`system_service` 6。

### 3.2 三端通信

| 测试 | 断言 |
| --- | --- |
| Rust 客户端 → 服务端 `GetVersion` | 返回协议版本与平台信息 |
| Python 客户端 → 服务端 `GetVersion` | 32 项 pytest 覆盖 stub 生成、调用、错误映射 |
| TypeScript 客户端 → 服务端 `GetVersion` | `grpc-status=0`，响应可解码 |
| 三端协议版本一致性 | 均从同一 `.proto` 生成；`protocol_versions_match` |

### 3.3 gRPC-Web Unary

| 测试 | 断言 |
| --- | --- |
| 成功调用 | `grpc-status=0`，payload 正确解码 |
| 拒绝参数 | `grpc-status=3`（INVALID_ARGUMENT） |
| 错误携带类型化详情 | `grpc-status-details-bin` 存在 |
| 请求 ID 回显 | 响应含调用方提供的 request id |
| 缺失 body context 时用 header | `x-request-id` 生效 |

### 3.4 gRPC-Web Server Streaming

| 测试 | 断言 |
| --- | --- |
| 帧数量 | 请求 N 条，收到恰好 N 条 |
| 帧顺序 | 序列号严格递增 |
| 帧可解码 | 每帧均为合法 `HealthEvent` |
| 流终止 | 服务端正常结束并给出 `grpc-status=0` |

### 3.5 WebSocket 双向与服务端推送

| 测试 | 断言 |
| --- | --- |
| 握手 | 首帧 `Hello` → `Welcome`，授予所订阅通道 |
| 客户端 → 服务端 | `Ping` 收到 `Pong`，回显 request id |
| 服务端 → 客户端 | RPC 调用在日志通道产生 `target="rpc"` 事件 |
| 生命周期事件 | 启动/停止发布 `lifecycle` 事件 |
| 协议强制 | 首帧非 `Hello` → 连接关闭 |
| 帧类型强制 | 文本帧 → 连接关闭（仅接受二进制） |

### 3.6 断线重连

| 测试 | 断言 |
| --- | --- |
| 无间隙重连 | `resume_after == last_sequence` → 不要求全量重同步 |
| **有间隙重连** | 断线期间发布的事件在重连后**全部补发** |
| 超出保留窗口 | `resume_after` 过旧 → `resync_required=true` |
| **客户端序号领先** | 服务端重启后序号归零，客户端旧序号 → 要求全量重同步（不静默 stale） |
| 多连接共享 journal | 同一 ring 对不同会话可见；跨写入者序号不重复 |

> 有间隙重连与序号领先两项在实现过程中发现并修复了真实缺陷：journal 原为 per-session，
> 重连即丢失断线窗口内的事件。修复为进程级共享 ring，见 §6 缺陷 1、2。

### 3.7 服务端异常退出与恢复

| 测试 | 断言 |
| --- | --- |
| 硬杀进程（`kill -9` / `Process.Kill()`） | 脚本不因进程消失而中断 |
| 重启后服务可用 | 两端口重新就绪，`GetVersion` 成功 |
| 重启后通道可重建 | WS 握手成功并正常收帧 |
| 重启后客户端不静默失败 | 旧序号触发 `resync_required` |

该流程由 `scripts/integration.sh` 与 `scripts/integration.ps1` 真实执行，非模拟。

### 3.8 超时、错误码、请求 ID、日志追踪

| 测试 | 断言 |
| --- | --- |
| 已过期 deadline | `grpc-status=4`（DEADLINE_EXCEEDED），不静默成功 |
| 已过期 `grpc-timeout` 头 | 必返回明确 status，绝不悬挂 |
| 不支持的协议版本 | RPC 成功 + `compatible=false` + 服务端声明可用版本 + 错误详情 |
| 错误码与 proto 枚举一致 | `error_codes_match_proto_enum` |
| 每个错误变体有唯一 wire code | `every_variant_has_a_distinct_wire_code` |
| 请求 ID 贯穿 | Echo 回显；RPC 审计事件携带同一 request id |

> 不兼容协议版本返回**结构化结果**而非 gRPC 错误，是刻意选择：客户端可读到服务端支持的
> 版本区间并降级，而不是从一个裸状态码猜测。

### 3.9 一键自动化集成测试

```bash
# POSIX
bash scripts/integration.sh

# Windows
pwsh -File scripts/integration.ps1

# 仅跑不需要网络的 Rust 套件
bash scripts/integration.sh --rust-only
```

流程：`cargo build` → `cargo test` → 启动引擎 → `pytest` → `vitest` →
硬杀进程 → 重启 → 重跑端到端 → 清理。

两个脚本均已在真实环境跑通，输出 `All integration stages passed`。

---

## 4. 架构实现要点

### 4.1 分层

```
engine-api        纯 trait 与领域类型，无传输依赖
    ↑
engine            业务逻辑实现，只依赖 engine-api
    ↑
engine-server     Tonic gRPC + WebSocket 传输适配层
```

`engine-server` 中的 `grpc/service.rs` 只做协议编解码与错误映射，全部业务判断委托给
`engine`，后者通过 `engine-api` 的 trait 暴露。替换 Tonic 时只需重写 `engine-server`
的 `grpc/` 目录，`engine` 与 `engine-api` 不动（ADR-0002）。

### 4.2 存储

M0 不引入任何存储依赖。`Cargo.toml` 无 SQLite/Parquet/DuckDB；`DATA_SCHEMA.md` 与
proto 中的持久化结构为设计契约，M4 才落地实现（ADR-0005）。

### 4.3 安全

- 未实现账户凭据存储；日志与数据库均无密码字段（`SECURITY.md`）。
- 实盘交易开关默认为关闭，且 M0 不存在交易路径。
- 所有 RPC 产生审计事件，经日志通道推送（§3.5）。

---

## 5. 明确不在 M0 范围

| 项 | 说明 |
| --- | --- |
| 交易执行 | 无下单 RPC、无订单状态机、无风控授权路径 |
| MT5 接入 | 未实现，属 M3 |
| 持久化存储 | 未接入，属 M4 |
| 插件运行时 | 仅有规范文档，属 M5 |
| 回测与策略 | 仅有规范文档，属 M6 |

---

## 6. 已发现并修复的缺陷

| # | 缺陷 | 影响 | 修复 |
| --- | --- | --- | --- |
| 1 | 事件 journal 为 per-session | 重连后断线窗口内事件永久丢失 | 改为进程级 `SharedJournal`（`Arc<Mutex<_>>`） |
| 2 | 客户端序号领先被判为 up-to-date | 服务端重启后客户端静默停留在 stale 状态 | `>` 比较改为要求全量重同步 |
| 3 | 事件从未被发布 | 推送通道虽连通但无内容 | 在启动、停止、RPC 路径发布事件 |
| 4 | 错误响应仅读 body 帧 | trailer-only 响应的 `grpc-status` 读不到 | 合并 HTTP 响应头与 body trailer |

---

## 7. 已知问题

| # | 问题 | 影响 | 计划 |
| --- | --- | --- | --- |
| 1 | 无 TLS | 传输明文，仅限本机开发 | M1 前加入 TLS 配置 |
| 2 | 无鉴权 | 任何本机进程可连接 | M2 加入 token 鉴权 |
| 3 | WS 保留窗口固定 | 环形缓冲满后强制全量重同步 | 按通道配置容量 |
| 4 | 端到端测试需手动启动服务端 | 未集成进 CI | 由 `scripts/integration.*` 覆盖，后续接 CI |
| 5 | Python 运行时为骨架 | 尚无实际量化逻辑 | 属 M2 |

---

## 8. 验收结论

M0 全部交付物已产出，222 项自动化测试全部通过，一键集成脚本在真实进程上验证了
三端通信、两种 Web 传输、断线重连与服务端崩溃恢复。

**待人工验收确认后方可进入 M1。**
