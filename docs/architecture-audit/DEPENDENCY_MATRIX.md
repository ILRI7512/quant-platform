# Quant Platform — 依赖矩阵与依赖图

- 审计日期：2026-12-08
- 基线：`master @ 3403005`
- 性质：只读审计（依赖方向由各 `Cargo.toml` / `pyproject.toml` / `package.json` 实读得出）

---

## 1. 实测：Cargo crate 依赖图

### 1.1 原始数据

| crate | `[dependencies]` 实测内容 |
| --- | --- |
| `quant-proto` (`crates/proto-gen`) | `prost`、`prost-types`、`tonic`、`tonic-prost`（**无内部依赖**） |
| `quant-engine` (`crates/engine`) | `serde`、`toml`、`thiserror`、`tracing`、`time`（**无内部依赖**） |
| `quant-engine-api` | `quant-engine`、`tokio`、`tracing`（**无 protobuf、无传输层**） |
| `quant-engine-server` | `quant-engine`、`quant-engine-api`、`quant-proto`、`tonic`、`tonic-web`、`prost`、`prost-types`、`http`、`tokio`、`tokio-stream`、`tower-http`、`tracing`、`tracing-subscriber`、`anyhow`、`futures-core`、`futures-util`、`time`、`axum`（仅 `src/ws`） |

### 1.2 图

```
                     ┌──────────────────────┐
                     │    quant-engine      │  ← 领域层
                     │  config / error      │     无内部依赖
                     │  health / protocol   │     无 I/O
                     │  version             │
                     └──────────┬───────────┘
                                │
                                ▼
                     ┌──────────────────────┐
                     │   quant-engine-api   │  ← 应用层
                     │  app / context       │     无 tonic/axum/hyper
                     │  events / redact     │     无 protobuf 类型
                     │  usecases            │
                     └──────────┬───────────┘
                                │
                                ▼
        ┌───────────────────────────────────────────┐
        │        quant-engine-server                │  ← 适配层
        │  grpc/ (tonic, tonic-web)                 │
        │  ws/   (axum, tokio-tungstenite)          │
        │  conversion / server / main               │
        └───────────────────┬───────────────────────┘
                            │
                            ▼
                 ┌──────────────────────┐
                 │     quant-proto      │  ← 生成层
                 │  prost / tonic 类型  │     无内部依赖
                 └──────────────────────┘
```

### 1.3 判定结果

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 存在循环依赖 | **否** | 4 个 crate 线性分层 |
| `engine` 依赖传输层 | **否** | 无 tonic/prost/axum |
| `engine-api` 依赖 protobuf | **否** | 仅 `quant-engine` + tokio + tracing |
| `engine-server` 是否唯一适配层 | **是** | 只有它同时持有 tonic 和 axum |
| `proto` 是否被下层依赖 | **否** | 只有 `engine-server` 依赖它 |
| 生成代码是否被业务层直接用 | **否** | `engine-server/conversion.rs 153` 是唯一转换点 |

**结论：分层纪律是当前代码最扎实的部分。** 它意味着未来替换 tonic、加新传输、把 `engine-api` 复用到 CLI 或测试 harness，都不需要动领域层。ADR-0002 的承诺在代码层面成立。

### 1.4 一处文档与代码不一致

`crates/engine/src/lib.rs` 的模块文档画了这样一张图：

```
  quant-engine-server
           |
           v
     quant-engine (this crate)
           |
           v
      quant-proto (generated wire types)
```

**这与实测不符**：`quant-engine` 的 `Cargo.toml` **不依赖** `quant-proto`，`engine/src/` 里也没有任何 prost 类型。真实图是 `engine-server → engine-api → engine` 加 `engine-server → proto` 两条独立支路。

这是文档瑕疵，不影响运行，但会误导新人以为领域层可以直接用 wire 类型。**记为 S3 文档债（DEBT-DOC-01）。**

---

## 2. 实测：三端依赖

### 2.1 Python

```
python/quant_runtime/
  dependencies      : grpcio>=1.60, protobuf>=4.25
  optional [test]   : pytest>=8.0, pytest-asyncio>=0.23
  entrypoint        : quant-runtime → quant_runtime.__main__:main
  subcommands       : check / version / stream
```

| 检查 | 结果 |
| --- | --- |
| 是客户端还是服务端 | **纯客户端**（`transport.py` 是唯一持有 `grpc.Channel` 的模块） |
| 是否有 MT5 依赖 | **否** |
| 是否有 server 形态 | **否**（`__main__.py` 只有 CLI 三个子命令） |
| 生成代码位置 | `_generated/`（排除在统计外） |

**这直接导致 D-09**：MT5 Connector 必须以**服务端**形态存在（它要主动连 MT5 并向上报行情），而当前 Python runtime 没有任何 server 骨架。

### 2.2 Web

```
web/
  runtime deps  : react, react-dom, @bufbuild/protobuf, @connectrpc/connect-web
  dev deps      : vite, typescript, vitest, eslint
  scripts       : dev / build / lint / typecheck / test / gen:proto
  generated     : src/gen/quant/v1/{common,events,system}_pb.ts  (1,447 行)
```

| 检查 | 结果 |
| --- | --- |
| 传输 | gRPC-Web（unary + server streaming）+ WebSocket（推送） |
| 是否直连 proto | 是（生成的 TS 类型） |
| 是否有业务 API 客户端 | **否**（服务端无业务 RPC，客户端无从生成） |

### 2.3 proto 生成链

三端生成方式**不一致**，这是增长型技术债：

| 端 | 生成方式 | 加一个新 proto 文件时 |
| --- | --- | --- |
| Rust | `crates/proto-gen/build.rs 63` + `src/lib.rs 44` 手写 `pub mod` | **必须手改 `lib.rs`** |
| Python | `scripts/gen_proto.py` 的 `PROTO_FILES` 硬编码三元素列表 | **必须手改列表** |
| Web | `web/scripts/gen-proto.mjs` 自动扫描 | 无需改动 |

**风险**：`docs/strategy/DATA_CONTRACTS.md §3` 已经规划了 `quant.v1.strategy` 包。一旦落地，**必须记得同时改两个硬编码清单**，否则会出现"Rust 有、Python 没有"的静默不一致。记 **DEBT-BUILD-01，P1**。

---

## 3. 规划中的模块依赖（目标态）

以下为**按用户任务书的 19 个模块**推导出的目标依赖图。实线=已存在，虚线=规划中。

```
┌─────────────────────────────────────────────────────────────────────┐
│                        Frontend / Dashboard                         │
│                  (gRPC-Web 请求 + WebSocket 推送)                    │
└───────────────┬─────────────────────────────────┬───────────────────┘
                │ gRPC-Web                        │ WebSocket
                ▼                                 ▼
┌─────────────────────────────────────────────────────────────────────┐
│                          Platform Core                              │
│              (协议 / 版本 / 错误码 / 生命周期 / 审计)                 │
│                        ✔ 已实现                                      │
└───┬──────────┬──────────┬──────────┬──────────┬─────────────────────┘
    │          │          │          │          │
    ▼          ▼          ▼          ▼          ▼
┌────────┐┌────────┐┌────────┐┌────────┐┌──────────────┐
│ Event  ││ Plugin ││Observ- ││Security││ Orchestrator │
│  Bus   ││  Infra ││ ability││        ││              │
│ ◐部分  ││ ▢设计  ││ ◐部分  ││ ◐部分  ││ ▢缺失        │
└───┬────┘└───┬────┘└────────┘└────────┘└──────┬───────┘
    │         │                                  │
    │         │                                  │
    ▼         ▼                                  ▼
┌─────────────────────────────────────────────────────────────────────┐
│                      Data Infrastructure                            │
│            (SQLite 元数据 / Parquet 行情 / 数据校验)                  │
│                          ▢ 仅表形状                                  │
└───────────────┬─────────────────────────────────┬───────────────────┘
                │                                  │
                ▼                                  ▼
┌──────────────────────────────┐   ┌──────────────────────────────────┐
│       Feature Engine         │   │      Research & Experiment       │
│          ▢ 完全缺失           │   │            ▢ 完全缺失             │
└───────────────┬──────────────┘   └──────────────────────────────────┘
                │
                ▼
┌──────────────────────────────┐   ┌──────────────────────────────────┐
│      Prediction Engine       │   │         Strategy Engine          │
│          ▢ 完全缺失           │◄──│            ▢ 仅设计               │
└───────────────┬──────────────┘   └───────────────┬──────────────────┘
                │  (独立，不得直连)                  │
                │                                  │ TradeIntent
                │                                  ▼
                │                  ┌──────────────────────────────────┐
                │                  │           Risk Gateway           │
                │                  │            ▢ 设计但不存在         │
                │                  └───────────────┬──────────────────┘
                │                                  │ 唯一否决点
                │                                  ▼
                │                  ┌──────────────────────────────────┐
                │                  │        Execution Engine          │
                │                  │            ▢ 仅设计               │
                │                  └───────────────┬──────────────────┘
                │                                  │ 唯一执行
                │                                  ▼
                │                  ┌──────────────────────────────────┐
                │                  │          MT5 Adapter             │
                │                  │            ▢ 完全缺失             │
                │                  └──────────────────────────────────┘
                │
                ▼
┌─────────────────────────────────────────────────────────────────────┐
│                         Backtest Engine                             │
│            (独立 worker 进程，Hybrid 向量化+事件驱动)                 │
│                          ▢ 仅设计                                    │
└─────────────────────────────────────────────────────────────────────┘
```

图例：✔ 已实现 · ◐ 部分 · ▢ 设计或缺失

---

## 4. 模块间依赖矩阵

行 = 依赖方，列 = 被依赖方。`●` 强依赖，`○` 弱依赖（可选/间接），空白 = 无依赖。

| 依赖方 ＼ 被依赖 | Core | EventBus | Data | Feature | Predict | Strategy | Backtest | Risk | Exec | MT5 | Research | Orch | Plugin | Obs | Sec | FE | QA | Deploy |
| --- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| **Platform Core** | — | ● | | | | | | | | | | | | ○ | ○ | | | |
| **Event Bus** | ● | — | | | | | | | | | | | | | | | | |
| **Data Infra** | ● | ○ | — | | | | | | | | | | | | | | | |
| **Feature Engine** | ● | ○ | ● | — | | | | | | | | | | | | | | |
| **Prediction** | ● | ○ | ● | ● | — | | | | | | | | | | | | | | |
| **Strategy** | ● | ● | ● | ● | ○ | — | ○ | ● | | | | | ● | ○ | ● | ○ | | |
| **Backtest** | ● | ● | ● | ● | ○ | ● | — | ● | ● | | | ○ | ● | ○ | ● | ○ | | |
| **Risk** | ● | ○ | ● | | | | | — | ● | | | | | ○ | ● | ○ | | |
| **Execution** | ● | ● | ● | | | | | ● | — | ● | | | | ○ | ● | | | |
| **MT5 Adapter** | ● | ● | ○ | | | | | | ● | — | | | ● | ○ | ● | | | |
| **Research** | ● | ○ | ● | ● | ○ | ○ | ● | | | | — | | │ | | | | |
| **Orchestrator** | ● | ● | ○ | | | | | | | | | — | ● | ● | ● | | | ● |
| **Plugin Infra** | ● | ● | ○ | | | | | | | | | ● | — | ○ | ● | | | |
| **Observability** | ● | ● | ○ | | | | | | | | | | | — | ○ | ○ | | |
| **Security** | ● | ○ | ● | | | | | | | | | | | | — | ○ | | |
| **Frontend** | ● | ○ | | | | | | | | | | | | ○ | | — | | |
| **QA** | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | — | ● |
| **Deploy** | ● | ● | ● | | | | | | | | | ● | ● | ● | ● | ○ | ● | — |

### 4.1 读法

- **Platform Core 被所有模块依赖**——它必须是第一个稳住的。当前已完成。
- **QA 依赖所有模块**——这是设计意图（每阶段都要验收），但意味着 QA 必须随每个模块一起长。
- **Strategy 依赖 Data + Feature + EventBus + Risk + Plugin**——**五个前置全部未完成**。这是 Strategy Engine 无法开工的量化论证。
- **Risk 被 Strategy 和 Execution 双向依赖**——它是链路上唯一的否决点，位置正确。
- **Backtest 依赖 Strategy**——策略逻辑共享，这是对的（回测与实盘同一套策略）。

### 4.2 依赖是否成环

按上表检查：

```
Strategy → Backtest → Strategy      ← 弱依赖双向
```

`Backtest` 依赖 `Strategy`（要跑策略），`Strategy` 弱依赖 `Backtest`（科研时可调回测）。**这是唯一的潜在环**，必须靠"回测是 strategy 的宿主，strategy 不感知回测"来解——即 `Backtest` 持有 `Strategy`，反之不成立。

**建议**：在 Strategy 设计里明确删除 `Strategy → Backtest` 这条边。当前 `docs/strategy/` 里 `IBacktestEngine` 是给回测 worker 用的，不是给策略用的——文档层面已经是对的，需要在实现时守住。

---

## 5. 依赖顺序（拓扑排序）

按"被依赖者先完成"得出最小可行顺序：

```
第 0 层  Platform Core            ✔ 完成
第 1 层  Event Bus（跨进程）        ◐ 需 ADR-0008 落地
         Security（TLS/认证）       ◐ 需 M2 收尾
         Observability（指标）      ◐ 需 M2 收尾
第 2 层  Data Infrastructure        ✗ 空白
         Plugin Infrastructure      ▢ 设计完成
第 3 层  Feature Engine             ✗ 空白
         Orchestrator               ✗ 空白
第 4 层  Prediction Engine          ✗ 空白
第 5 层  Risk Management            ▢ 设计完成但薄弱
         Execution Engine           ▢ 设计完成
第 6 层  MT5 Adapter                ✗ 空白
第 7 层  Strategy Engine            ▢ 设计完成
         Backtest Engine            ▢ 设计完成
第 8 层  Research & Experiment      ✗ 空白
第 9 层  Frontend / Dashboard       ◐ 传输完成，业务界面空白
```

**关键观察**：`docs/strategy/` 和 `docs/backtest/` 是**第 7 层**的产物，却已经写完了 9000 行。而第 2、3、4 层（Data / Feature / Prediction）是空的。

**这就是"图纸悬空"的量化表达**：第 7 层的设计无法验证，因为第 2–4 层没有实体。

---

## 6. 依赖健康度评分

| 维度 | 评分 | 依据 |
| --- | --- | --- |
| 分层清晰度 | **A** | 4 crate 线性、无环、适配层唯一 |
| 依赖倒置 | **A** | `engine` 无传输依赖；`engine-api` 无 protobuf |
| 协议单一来源 | **A** | 一份 proto，三端生成 |
| 生成链自动化 | **C** | Rust/Python 硬编码清单，Web 自动 |
| 跨进程能力 | **D** | 完全无（ADR-0008 Proposed） |
| 业务层依赖完整性 | **F** | 第 2–4 层空白，第 7 层悬空 |
| 外部依赖克制 | **A** | 无存储、无 TLS、无指标、无 broker SDK；核心依赖 18 个 |
| 依赖图与文档一致性 | **B** | 仅 `engine/src/lib.rs` 一处画错（DEBT-DOC-01） |

**综合：B-**。地基优秀，上层断裂。

---

## 7. 关联文档

- [PLATFORM_COMPLETENESS_AUDIT.md](PLATFORM_COMPLETENESS_AUDIT.md) — 完整度总论
- [MODULE_STATUS_MATRIX.md](MODULE_STATUS_MATRIX.md) — 18 模块 × 状态
- [ARCHITECTURE_GAP_REPORT.md](ARCHITECTURE_GAP_REPORT.md) — 差距与冲突
- [TECHNICAL_DEBT_REGISTER.md](TECHNICAL_DEBT_REGISTER.md) — 技术债
- [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) — 建设顺序（本文件 §5 是其输入）
- [ACCEPTANCE_MASTER_PLAN.md](ACCEPTANCE_MASTER_PLAN.md) — 验收条件
