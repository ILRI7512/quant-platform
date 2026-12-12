# Quant Platform

本地优先、模块化、可插拔的通用量化平台。

**当前状态：M0、M1、M2 已通过验收。M3（Worker 监督）进行中：M3.1、M3.2 已通过人工验收，M3.3 已实现待验收，M3.4–M3.8 尚未授权。**
未接入存储，未实现交易执行，未接入 MT5。

---

## 技术栈

| 层 | 技术 |
| --- | --- |
| 核心引擎 | Rust（Tonic gRPC + WebSocket） |
| 量化运行时 | Python（gRPC 客户端 + MT5 Connector，后续阶段） |
| 管理界面 | TypeScript、React、Vite（gRPC-Web + WebSocket） |
| 跨语言协议 | Protobuf（唯一真源） |
| 存储（M4 起） | SQLite（元数据）、Parquet（行情） |

---

## 目录结构

```
quant-platform/
├── proto/quant/v1/          Protobuf 定义 —— 三端唯一协议真源
│   ├── common.proto         共享类型（版本、错误、请求上下文）
│   ├── system.proto         系统服务（版本、协商、健康、回显）
│   └── events.proto         推送通道（行情、订单、日志、事件）
├── crates/
│   ├── engine/              纯领域逻辑（无传输依赖）
│   ├── engine-api/          应用层：用例、上下文、事件总线
│   ├── engine-server/       Tonic + WebSocket 传输适配
│   └── proto-gen/           protobuf 代码生成
├── python/quant_runtime/    量化运行时（M0 为骨架，M2 落地）
├── web/                     React 管理界面
├── docs/                    设计文档与验收报告
├── config/dev.toml          开发配置
└── scripts/                 一键集成测试
```

依赖方向自上而下、不可反向：`engine-server` → `engine-api` → `engine`。
`engine` 是纯领域（无传输依赖），`engine-api` 承载用例与事件总线，
`engine-server` 只做传输适配。替换 Tonic 时只需重写 `engine-server/src/grpc/`，领域层不受影响。

---

## 快速开始

### 前置条件

- Rust（stable）
- Python 3.11+
- Node.js 22+
- `protoc`（或由构建脚本自动获取）

### 安装

```bash
# Rust
cargo build --workspace

# Python
cd python/quant_runtime && pip install -e ".[dev]" && cd ../..

# Web
cd web && npm install && cd ..
```

### 运行

```bash
# 启动引擎（gRPC :50051，WebSocket :50052）
cargo run -p quant-engine -- --config config/dev.toml

# 启动 Web 界面
cd web && npm run dev
```

---

## 测试

```bash
# 全部 Rust 单元与集成测试（含真实进程套件：kill -9、重启、epoch 校验）
cargo test --workspace

# Python（10 个集成用例需真实服务端，否则跳过）
cd python/quant_runtime && pytest tests -q

# Web（26 个端到端用例需真实服务端，其中 5 个按鉴权配置互斥跳过）
cd web && npx vitest run

# 一键全流程：构建 → 三端测试 → 崩溃恢复 → 复验
bash scripts/integration.sh
```

### 一键集成测试

启动真实引擎进程，跑通三端后再硬杀并重启验证恢复：

```bash
bash scripts/integration.sh        # POSIX
pwsh -File scripts/integration.ps1 # Windows

bash scripts/integration.sh --rust-only  # 仅离线 Rust 套件
```

当前：**离线套件 553 项**（Rust 341 / Python 121 / Web 91），其中 **517 项**在本机直接
执行、**36 项**需要真实引擎故离线跳过（Python 10、Web 26）——这些由
`scripts/integration.sh`（Windows 用 `scripts/integration.ps1`）全量跑通。
（每个阶段的实际数字以该阶段的验收报告为准，本行随阶段更新。）

---

## 性能基线

`crates/bench-harness` 启动**出货二进制**、经真实 socket 打三类负载
（`Echo` 一元调用、`StreamHealth` 服务端流、`CHANNEL_LOG` WebSocket 推送），
输出可机械比对的 JSON 与可读的 Markdown。

```bash
cargo build --release --bin quant-engine
cargo build --release -p quant-bench
QUANT_ENGINE_BIN=target/release/quant-engine.exe \
  ./target/release/quant-bench.exe --iterations 2000 \
  --format markdown --out docs/performance/M2_BASELINE.md
```

当前基线见 [docs/performance/M2_BASELINE.md](docs/performance/M2_BASELINE.md)。
它是**同一台机器上的回归参照**，不是容量承诺，也不跨机器比较。

---

## 传输设计

两类通道职责不重叠：

| 通道 | 用途 | 理由 |
| --- | --- | --- |
| gRPC-Web | 请求/响应调用、有界服务端流 | 强类型、可复用 proto、浏览器原生支持 |
| WebSocket | 行情、订单状态、日志、事件推送 | 订阅语义、服务端主动推送、跨断线续传 |

WebSocket 使用 `Hello`/`Welcome` 握手 + 序列号 + 环形缓冲，重连时按 `resume_after`
补发缺失事件；序号过旧或领先均要求全量重同步，不静默停留于 stale 状态。

详见 `docs/adr/0001-transport-split.md`。

---

## 文档

| 文档 | 内容 |
| --- | --- |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | 分层、进程模型、传输选型 |
| [API_SPEC.md](docs/API_SPEC.md) | RPC 契约、错误码、请求 ID |
| [PLUGIN_SPEC.md](docs/PLUGIN_SPEC.md) | Manifest 与插件生命周期 |
| [DATA_SCHEMA.md](docs/DATA_SCHEMA.md) | 存储模型（设计契约，M4 落地） |
| [SECURITY.md](docs/SECURITY.md) | 凭据处理、实盘开关、审计 |
| [M0_ACCEPTANCE.md](docs/M0_ACCEPTANCE.md) | M0 验收报告 |
| [M1_ACCEPTANCE.md](docs/M1_ACCEPTANCE.md) | M1 验收报告：审计结论、测试覆盖、技术债 |
| [M2_ACCEPTANCE.md](docs/M2_ACCEPTANCE.md) | M2 验收报告：TLS、鉴权、性能基线、技术债 |
| [performance/M2_BASELINE.md](docs/performance/M2_BASELINE.md) | 性能基线（可复现、含测量口径） |
| [M0_M3_CONSISTENCY_AUDIT.md](docs/M0_M3_CONSISTENCY_AUDIT.md) | M0–M3 全项目一致性审计（只读，含问题登记与修复优先级） |
| [architecture-audit/](docs/architecture-audit/) | 架构审计与技术债清单 |
| [adr/](docs/adr/) | 架构决策记录 |

---

## 安全

- 凭据不落日志、不落数据库。
- 实盘交易默认关闭，当前不存在任何交易路径。
- 所有 RPC 产生审计事件。
- 可选 TLS（ADR-0014）：绑定非 loopback 地址却未开 TLS 时拒绝启动。
- 可选共享密钥鉴权（ADR-0013）：两种传输共用同一策略，凭证不出现在响应里。

---

## 阶段规划

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| M0 | 工程基础设施 | ✅ 已验收 |
| M1 | 架构验收与稳定化 | ✅ 已验收 |
| M2 | 传输安全、身份、性能基线 | ✅ 已验收 |
| M3 | Worker 监督（进程生命周期管理） | 🚧 进行中（M3.1、M3.2 已验收，M3.3 待验收） |
| M4 | 行情与数据中心 | — |
| M5 | 插件管理器 | — |
| M6 | 指标、策略、回测与模型接口 | — |
| M7 | TypeScript 管理界面与系统集成 | — |

---

## 版权与许可

Copyright (c) ILRI. All rights reserved.

当前项目源码公开展示不代表授予公众使用、修改或再分发许可。未经版权所有者明确许可，不得将其视为开源软件。
