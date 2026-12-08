# Quant Platform — 架构差距报告

- 审计日期：2026-12-08
- 基线：`master @ 3403005`
- 性质：只读审计
- 配套：[PLATFORM_COMPLETENESS_AUDIT.md](PLATFORM_COMPLETENESS_AUDIT.md) / [MODULE_STATUS_MATRIX.md](MODULE_STATUS_MATRIX.md) / [DEPENDENCY_MATRIX.md](DEPENDENCY_MATRIX.md)

---

## 0. 本报告回答什么

"差距"分三类，混在一起谈会得出错误结论：

| 类型 | 定义 | 危险度 | 处理方式 |
| --- | --- | --- | --- |
| **Gap-A：未建** | 该有，还没建，但路线清晰 | 低 | 按顺序建即可 |
| **Gap-B：悬空** | 上层设计已完成，下层依赖不存在 | **高** | 会放大返工 |
| **Gap-C：冲突** | 两份文档/两处代码互相矛盾 | **最高** | 必须先裁定再动手 |

绝大多数架构审计只会列出"缺什么"。本报告的重点是 **Gap-B 与 Gap-C**——它们才是会让人白干的。

---

## 1. Gap-B：悬空设计（最高优先级）

### B-1 Strategy Engine 悬在 5 个空模块之上

**现象**：`docs/strategy/` 4154 行设计，引用 5 个不存在的依赖。

| 策略引擎需要 | 现状 | 证据 |
| --- | --- | --- |
| `Bar` 数据供给 | Data Infrastructure 空白 | 无存储依赖 |
| 特征计算 | Feature Engine 空白 | 全仓 0 命中 |
| 事件推送（信号/状态） | Event Bus 仅进程内 | ADR-0008 Proposed |
| 交易意图审批 | Risk Gateway 不存在 | 0 代码 |
| 进程宿主 | Plugin Supervisor 不存在 | M5 |
| wire 类型 | `quant.v1.strategy` 包不存在 | `proto/` 仅 3 文件 |

**后果**：若此刻开工 Strategy Engine，会立刻遇到"没有 Bar 可吃"。要么现造 Bar 供给（等于同时做 Data Infra，超范围），要么用 mock Bar（违反"不允许模拟数据冒充真实数据"）。

**处置**：Strategy Engine 的 Phase 2（领域模型，纯类型）**可以**先做——纯类型不依赖数据。但凡是涉及"读 Bar / 算特征 / 发信号"的代码，必须在 Data + Feature 之后。

---

### B-2 Backtest Engine 悬在 Strategy + Data 之上

**现象**：`docs/backtest/` 2240 行设计，`RunSpec` 要求完整可复现描述，但：

- `RunSpec` 里的数据引用（哪个 instrument、哪段时间、哪个数据版本）**没有 Data Infrastructure 承接**
- `IExecutionModel` 的输入 `OrderIntent` **没有 Strategy Engine 产出**（策略只产出 `TradeIntent`）
- `Backtest Worker` over stdio **没有 Supervisor/Orchestrator 承接**

**后果**：ADR-0010 定义了 worker 隔离，`WORKER_PROTOCOL.md` 定义了 stdio 协议，但**没有任何进程管理代码**。孤立的 worker 无法被启动。

**处置**：Backtest 的可独立落地部分是**纯类型 + 纯函数**（`BACKTEST_DOMAIN_MODEL.md` 的 7 个类型、`BAR_AMBIGUITY_SPEC` 的三模式判定）。这些可以先写并单测，不需要 Data。

---

### B-3 Risk Gateway 悬空且设计最薄

**现象**：这是**唯一一个"被 8 份文档引用、却没有一份定义"的模块**。

| 引用位置 | 引用了什么 |
| --- | --- |
| `STRATEGY_ARCHITECTURE.md` | "所有交易必须经过 Risk Gateway" |
| `COMPOSER_SPEC.md` | 组合器输出需经 Risk Gateway |
| `POSITION_SPEC.md` | 持仓变更需经 Risk Gateway |
| `SHADOW_SPEC.md` | Shadow 候选不得绕过 Risk Gateway |
| `ACCEPTANCE.md` | 有验收条目 |
| `DATA_CONTRACTS.md` | 错误映射含 risk rejection |
| `STRATEGY_API.md` | `IRiskAnalyzer` |
| `README.md` | 列为关键约束 |

**但没有**：`RISK_GATEWAY_SPEC.md`。没有接口签名、没有否决规则、没有限额模型、没有审计格式。

**后果**：这是安全-critical 的模块。它是"策略不得直接下单"这条铁律的**唯一执行体**。它悬空意味着：这条铁律目前只靠"没有下单 API"来保证——**一旦有人加了订单 API，铁律立刻失效**。

**处置**：**必须在本审计后补一份 `RISK_GATEWAY_SPEC.md`**，且优先级高于 Strategy Engine 的任何实现。

---

### B-4 MT5 Adapter 被 Execution Engine 阻塞

**现象**：`STRATEGY_ARCHITECTURE.md:69` 声明 "Execution Engine is the sole owner of MT5"，但 Execution Engine 不存在。所以 MT5 Adapter 无法回答"我该向谁汇报"。

**同时**：Python runtime **没有 server 形态**（D-09），而 MT5 Connector 必须常驻并主动推送。

**后果**：这是 M3 的阻塞。`ARCHITECTURE_DEBT_FOR_M3.md` 已经识别（D-02 为 "blocker for A2 in the prerequisites doc"）。

**处置**：先定 Execution Engine 的接口契约（哪怕只定"它如何接收来自 MT5 的成交回报"），再定 MT5 Adapter。顺序不能反。

---

### B-5 前端业务界面悬空

**现象**：`web/src/api/pushChannel.ts 498` 行有完整的握手/订阅/心跳/重连/epoch 逻辑，但**服务端没有任何业务事件可推**。`App.tsx` 只展示健康数据。

**后果**：不是阻塞，是浪费风险——传输层已经很强，但没有任何业务验证它。**未来行情推送若发现 shape 不合适，这 498 行要改。**

**处置**：这反而**不是**要立刻做的事。等 Data Infrastructure 有真实 Bar 后再验证。

---

## 2. Gap-C：冲突（必须先裁定）

### C-1【S1】`EngineEvent` 封闭 enum 阻断跨进程

**冲突本质**：

```rust
// crates/engine-api/src/events.rs:29
pub enum EngineEvent {
    Log(LogEvent),
    Health(HealthEvent),
    Lifecycle(LifecycleEvent),
}
```

- 是**封闭 enum**（无 `#[non_exhaustive]`）
- **不可序列化**（`engine-api` 无 serde，无 protobuf）
- 被 `EventBus` 具体类型持有（`broadcast::Sender<EngineEvent>`）

ADR-0008 的决策是"保持进程内 + 抽象成 trait + 跨进程 opt-in"。但**如果 trait 的方法签名暴露 `EngineEvent`，跨进程实现就无法扩展新变体**（因为 enum 封闭）。

**这是真实的架构矛盾**：trait 抽象无法解决"类型集必须封闭在编译期"与"跨进程序列化需要开放扩展"之间的张力。

**三种可能解法**（本审计不裁定，留给 ADR）：

1. 加 `#[non_exhaustive]` + 引入可序列化的 `BusMessage` 边界类型（推荐，`ARCHITECTURE_DEBT_FOR_M3.md:150` D-14 已提）
2. trait 方法改为接收序列化后的 bytes，类型协商在边界外
3. 放弃 trait，改为"每个 transport 一个 bus 实现"，接受耦合

**处置**：**ADR-0008 必须在 M2 从 Proposed 转为 Accepted 并定稿这个细节**，否则 M2 不算完成。

---

### C-2【S2】`RISK_REJECTED=6` 在有号无码

**冲突本质**：

协议定义了错误码 6 = `RISK_REJECTED`（`common.proto` 的 `ErrorCode` 枚举）。但 Rust 侧映射：

```rust
// crates/engine-server/src/grpc/status.rs
InvalidVersion | Config      → 1
NotFound                     → 2
ProtocolMismatch             → 3
Forbidden                    → 4
ComponentUnavailable         → 5
Internal                     → 7
DeadlineExceeded             → 8
// 6 缺失
```

`EngineError` 里**没有 `RiskRejected` 变体**。

**后果**：Risk Gateway 建成时，拒绝请求无处映射。要么加 `EngineError::RiskRejected` + 映射，要么这个协议号永远悬空。

**处置**：加变体是 3 行代码，但**必须与 Risk Gateway 的语义一起定**——因为"风控拒绝"在业务上需要携带**拒绝原因**（哪个限额、哪条规则），而当前 `ErrorCode` 只是个数字。

---

### C-3【S1】`TradeIntent` 有设计无 wire 类型

**冲突本质**：

- `docs/strategy/DATA_CONTRACTS.md §3` 完整描述了 `quant.v1.strategy` 包：3 个枚举、若干 message、1 个 service、事件契约
- `COMPOSER_SPEC.md:367` 给了 `TradeIntent` 的字段
- `proto/quant/v1/` **没有 strategy.proto**

**后果**：这是 Strategy Engine 的**第一块砖**。没有 wire 类型，策略输出的意图无法离开进程。

**同时**：`docs/strategy/PLUGIN_SPEC.md §5` 说策略通过 gRPC 提交信号给宿主。这意味着 **Python/Rust 策略插件必须能 import 生成的 strategy stub**，而三端生成链有两个硬编码清单（DEBT-BUILD-01）。

**处置**：建议在 M2 或紧接 M2 的一个"协议扩展"小阶段里，**只加 proto 不加实现**——先钉死 wire 契约，再写代码。这与 M0 的"先定形状后实现"一致。

---

### C-4【S2】`TradeIntent` 与 `OrderIntent` 无转换契约

**冲突本质**：

| 类型 | 出处 | 语义 |
| --- | --- | --- |
| `TradeIntent` | `docs/strategy/COMPOSER_SPEC.md:367` | 平台**应该持有什么**（目标仓位） |
| `OrderIntent` | `docs/backtest/BACKTEST_DOMAIN_MODEL.md:3.1` | **该发什么单**（具体指令） |

`docs/strategy/README.md:71` 已经承认这个差异：

> `TradeIntent` — No type carries "what the platform should hold"; `OrderIntent` carries "what to send"

**差异描述是清楚的，转换规则是缺失的。**

**后果**：即便两个引擎都建好，中间还缺一层"目标仓位 → 订单指令"的翻译（含拆单、限价/市价选择、滑点容忍）。这一层**目前无设计、无归属**。

**处置**：需要一份 `INTENT_TRANSLATION_SPEC.md`（或并入 POSITION_SPEC）。这是 Strategy→Execution 链路的**真实断点**。

---

### C-5【S2】两套数据库表定义无交叉校验

**冲突本质**：

| 文档 | 表 | 行数规模 |
| --- | --- | --- |
| `docs/DATA_SCHEMA.md §2` | `schema_version`、`instrument`、`run`、`order`、`fill`、`plugin_registry`、`audit_log` | 7 张 |
| `docs/strategy/DATA_CONTRACTS.md §6` | `strategy`、`strategy_instance`、`strategy_signal`、`regime_observation`、`trade_intent`、`shadow_run` | 6 张 |

后者自称 "additive"（附加），**但**：

- 无人校验外键：`shadow_run` 引用 `run` 吗？`trade_intent` 引用 `order` 吗？
- 无人校验类型一致：`run` 表的 `id` 是 ULID，`shadow_run` 的 `run_id` 是什么类型？
- 无人校验迁移顺序：两份文档各自有"Migration policy"章节（`DATA_SCHEMA.md §5`、`DATA_CONTRACTS.md §8`），**互不引用**

**后果**：第一次建库时才会发现冲突，届时已有数据。

**处置**：**在 Data Infrastructure 落地前，必须做一次 schema 合并评审**，产出一份权威的完整 DDL。

---

### C-6【S3】两份 Plugin Spec 靠散文约定

**冲突本质**：

- `docs/PLUGIN_SPEC.md` 250 行：平台级 manifest、生命周期、隔离、版本、审计
- `docs/strategy/PLUGIN_SPEC.md` 409 行：策略插件的包布局、参数契约、权限、信号提交、SDK

后者 §1 "Relationship to the platform plugin spec" 说明了它是前者的一个 kind。**逻辑上自洽。**

**但没有类型约束**：两份文档各自定义 manifest 字段，若未来一方加字段另一方不知，会出现"策略插件 manifest 不符合平台 manifest"。

**处置**：低优先级。建议在 M5 前合并为"平台 manifest 是唯一 schema，策略 manifest 是其 `kind: strategy` 的扩展"并在代码层用一个 Rust enum 表达。

---

### C-7【S3】生命周期词汇两套

**冲突本质**：

```rust
// crates/engine-api/src/events.rs:61 注释
/// phase: "starting" | "ready" | "stopping"

// crates/engine-server/src/main.rs 实发
"starting" | "running" | "stopping" | "stopped"
```

**"ready" vs "running"、"stopping" 之后有没有 "stopped"** —— 注释与实现不一致。

**后果**：前端或审计若按注释解析，会漏掉 `running` 和 `stopped`。

**处置**：3 行注释修正 + 一组枚举常量。**DEBT-DOC-02，P2**。

---

### C-8【S3】协议 minor 三端不一致

**现象**：`client.py:39` minor=0，`models.py` 的 `ProtocolVersion` 默认 minor=1。行为正确（显式传值），但默认值是坑。

**处置**：改默认值或在文档中明确"默认值不可依赖"。**DEBT-PROTO-01，P2**。

---

## 3. Gap-A：未建但路线清晰

这些不需要裁定，按顺序建即可。列出以确认审计完整性。

| # | 模块 | 阻塞前置于 |
| --- | --- | --- |
| A-1 | TLS + 认证（M2） | 任何非 loopback 部署 |
| A-2 | 性能基线（M2） | 无法证明优化有效 |
| A-3 | 跨进程事件总线（M2，ADR-0008） | 所有实时业务链路 |
| A-4 | Data Infrastructure | Feature / Backtest / Strategy |
| A-5 | Feature Engine | Prediction / Strategy |
| A-6 | Orchestrator | 多进程部署 |
| A-7 | Plugin Supervisor（M5） | 策略插件、MT5 Adapter |
| A-8 | Observability 指标 | 生产监控 |
| A-9 | Research & Experiment | 策略研发流程 |

---

## 4. 差距量化

### 4.1 按"从当前到可运行 Strategy Engine"的距离

| 步骤 | 状态 | 估算规模 |
| --- | --- | --- |
| 1. M2 收尾（TLS/认证/性能/总线/回归/验收） | 未开始 | 中 |
| 2. 补 `RISK_GATEWAY_SPEC.md` | 空白 | 小（文档） |
| 3. 补 `INTENT_TRANSLATION_SPEC.md` | 空白 | 小（文档） |
| 4. Schema 合并评审 → 权威 DDL | 冲突 | 小（文档） |
| 5. `proto/quant/v1/strategy.proto` | 空白 | 中 |
| 6. Data Infrastructure 最小实现（Bar 读写） | 空白 | **大** |
| 7. Feature Engine 最小实现 | 空白 | **大** |
| 8. Strategy Engine Phase 2（纯类型） | 空白 | 中 |
| 9. Strategy Engine Phase 3（Registry + 生命周期） | 空白 | 大 |

**结论**：Strategy Engine 距离"能写出第一行有效代码"还有 **5 个前置项**（1–5），其中 2 个是文档级、1 个是协议级、2 个是大工程。

### 4.2 按"从当前到可运行 MT5 实盘"的距离

在 Strategy Engine 之上再加：

| 步骤 | 状态 |
| --- | --- |
| Risk Gateway 实现 | 空白 |
| Execution Engine 实现 | 空白 |
| MT5 Adapter 实现（含 Python server 形态） | 空白 |
| 认证 + TLS（实盘必须） | 空白 |
| 状态重建（持仓/订单） | 空白 |
| 7×24 部署与自动恢复 | 空白 |

**结论**：距实盘还有 6 个模块 + M2 收尾。按当前进度，**在不缩短验收标准的前提下，这不是一个"下个阶段就能看到"的目标**。

---

## 5. 差距的根因分析

### 5.1 为什么会出现"图纸悬空"

回顾执行历史：

```
M0（工程基础设施）→ M1（架构验收）→ M2 Phase1（审计）
                                        ↓
                              同时产出了 strategy/ 4154 行
                                        backtest/  2240 行
```

**这两批设计是在 M2 尚未完成时产出的**。这不是错误——提前设计有价值。但它造成了一个结构性后果：

> **设计跑在了数据层前面。**

`docs/strategy/` 的所有文档都假设"策略能吃 Bar"。但 Bar 从哪来、怎么存、怎么校验、怎么防未来数据泄漏——这些是 Data Infrastructure 的事，而它只有表形状。

### 5.2 这个根因会如何反噬

如果继续按原计划进入 Strategy Engine 实现：

1. 需要 Bar → 临时造一个 → 造出来不符合未来 Parquet 布局 → 返工
2. 需要特征 → 在策略里临时算 → 未来 Feature Engine 建好后两套特征 → 回测/实盘漂移
3. 需要推送 → 用进程内 EventBus → 未来跨进程改造 → 498 行 pushChannel 重写

**这三条都是可预见的返工**。本报告的核心建议就是**先修 5.1**。

---

## 6. 结论

| 问题 | 答案 |
| --- | --- |
| 现有架构能否直接承载 Strategy Engine？ | **架构层能，实现层不能**。分层纪律、协议单一来源、事件序号语义都够用；但 5 个前置依赖为空 |
| 哪些接口需扩展？ | `EngineEvent`（C-1）、`EngineError`（C-2）、`RISK_REJECTED` 映射（C-2）、三端 proto 生成清单（DEBT-BUILD-01） |
| 哪些接口需新增？ | `quant.v1.strategy` 包（C-3）、`Risk Gateway` 接口（B-3）、`Intent` 转换层（C-4）、`Data` 读写接口 |
| 哪些功能应复用？ | 传输三件套（gRPC-Web/WS/重连）、Journal 序号+epoch、`HealthSnapshot.components`、`redact`、`SafetyConfig`、CI 四道门禁、`Bar.synthetic` 约定 |
| 是否存在架构冲突？ | **是，8 项**：C-1 至 C-8。其中 C-1（enum 封闭 vs 跨进程）、C-3（TradeIntent 无 wire）、C-4（两种 Intent 无转换）、C-5（两套 schema）为阻塞级 |
| 推荐开发顺序 | 见 [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) |
| 当前是否具备进入正式开发条件？ | **否**。M2 未收尾 + 5 个前置为空 |

---

## 7. 关联文档

- [PLATFORM_COMPLETENESS_AUDIT.md](PLATFORM_COMPLETENESS_AUDIT.md) — 完整度总论
- [MODULE_STATUS_MATRIX.md](MODULE_STATUS_MATRIX.md) — 18 模块 × 状态
- [DEPENDENCY_MATRIX.md](DEPENDENCY_MATRIX.md) — 依赖图与拓扑顺序
- [TECHNICAL_DEBT_REGISTER.md](TECHNICAL_DEBT_REGISTER.md) — 技术债（含本文所有 C 项的编号登记）
- [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) — 建设顺序
- [ACCEPTANCE_MASTER_PLAN.md](ACCEPTANCE_MASTER_PLAN.md) — 验收条件
