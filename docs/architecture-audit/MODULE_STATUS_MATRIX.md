# Quant Platform — 模块状态矩阵

- 审计日期：2026-12-08
- 基线：`master @ 3403005`，M0 ✅ / M1 ✅ / M2 Phase1 only
- 性质：只读审计

---

## 0. 状态分类定义

本表严格区分"是什么"和"做了什么"。

| 分类 | 判定标准 | 必要条件 |
| --- | --- | --- |
| **IMPLEMENTED** | 代码存在，可运行，被测试覆盖 | 三者缺一不可 |
| **TESTED** | 在 IMPLEMENTED 之上，有对应验收测试且本次实跑通过 | 需 IMPLEMENTED |
| **DESIGNED** | 有正式设计文档，代码 0 命中 | 文档存在 |
| **PARTIAL** | 模块的一部分有代码，另一部分是设计或空白 | 部分代码 |
| **MISSING** | 既无代码也无设计（或仅有名称占位） | 二者皆无 |
| **BLOCKED** | 存在外部阻塞，即使有设计也无法推进 | 明确的阻塞源 |

> **判定纪律**：文档写 5000 行也不算 IMPLEMENTED。测试通过但无业务代码，判 IMPLEMENTED 的是"传输骨架"，不是"业务系统"。

---

## 1. 一级模块总览

18 个模块（用户任务书列 19 项，其中 "Frontend / Dashboard" 与本表 "Frontend" 合并；"QA & Validation" 与 "Deployment & Recovery" 独立成行）。

| # | 模块 | 状态 | 代码 | 测试 | 设计 |
| --- | --- | --- | --- | --- | --- |
| 1 | Platform Core | **IMPLEMENTED** | 8,598 行 Rust 中约 2,600 行属核心 | 174 例（含集成） | ARCHITECTURE.md 365 |
| 2 | Event Bus | **PARTIAL** | `events.rs 265` 进程内 | 随 RPC 测试覆盖 | ADR-0008 Proposed |
| 3 | Data Infrastructure | **MISSING** | 0 | 0 | 仅表形状 284 |
| 4 | Feature Engine | **MISSING** | 0 | 0 | 0 |
| 5 | Prediction Engine | **MISSING** | 0 | 0 | 仅"保持独立"一句 |
| 6 | Strategy Engine | **DESIGNED** | 0 | 0 | 4,154 行 / 11 份 |
| 7 | Backtest Engine | **DESIGNED** | 0 | 0 | 2,240 行 / 10 份 |
| 8 | Risk Management | **DESIGNED** | 0 | 0 | 散见 8 份，无独立文档 |
| 9 | Execution Engine | **DESIGNED** | 0 | 0 | 散见策略文档 |
| 10 | MT5 Adapter | **MISSING** | 0 | 0 | 无专用设计 |
| 11 | Research & Experiment | **MISSING** | 0 | 0 | 仅词提及 |
| 12 | Platform Orchestrator | **MISSING** | 0 | 0 | 仅概念（ADR-0010 定义 worker 隔离） |
| 13 | Plugin Infrastructure | **DESIGNED** | 0 | 0 | 250 + 409 行 / 2 份 |
| 14 | Observability | **PARTIAL** | tracing 日志 + health RPC | 随 RPC 测试 | 无指标设计 |
| 15 | Security | **PARTIAL** | 脱敏 + 安全开关 | `config.rs` 4 例 | SECURITY.md 230 |
| 16 | Frontend / Dashboard | **PARTIAL** | 4,586 行 TS，其中 1,447 生成 | 51 例 | 无业务界面设计 |
| 17 | QA & Validation | **IMPLEMENTED** | CI 4 job + 6 测试套件 | 257 总 | ARCHITECTURE.md §8 |
| 18 | Deployment & Recovery | **PARTIAL** | 单进程关闭/恢复 | `real_process.rs` 7 例 | 无多进程部署设计 |

**统计**：IMPLEMENTED 2（Platform Core、QA）· PARTIAL 5（Event Bus、Observability、Security、Frontend、Deployment）· DESIGNED 5（Strategy、Backtest、Risk、Execution、Plugin）· MISSING 6（Data、Feature、Prediction、MT5、Research、Orchestrator）· BLOCKED 0 —— **合计 18**

---

## 2. 逐模块详表

每模块 8 项检查：① 代码实现 ② 接口与数据模型 ③ 测试 ④ 依赖 ⑤ 重复功能 ⑥ 接口冲突 ⑦ 独立运行 ⑧ 回测兼容 ⑨ 实盘条件 ⑩ 技术债

> 为压缩表格宽度，"回测兼容 / 实盘条件"合并为"演进条件"列，并在下方文字补足。

---

### 2.1 Platform Core — **IMPLEMENTED / TESTED**

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 代码实现 | 完整可运行 | `crates/engine`（1,135 行）+ `crates/engine-api`（1,230 行）+ `crates/engine-server`（3,000+ 行） |
| 接口与数据模型 | `Config`、`EngineError`、`HealthSnapshot`、`ProtocolVersion`、`BuildInfo`、`EngineEvent` | `config.rs 486`、`error.rs 257`、`health.rs 187`、`version.rs 192`、`protocol.rs 83` |
| 测试 | 174 例实跑全绿 | 见 `PLATFORM_COMPLETENESS_AUDIT.md §2.2` |
| 依赖 | 仅下层，无环 | `engine` → 无内部依赖；`engine-api` → `engine`；`engine-server` → 二者 + `proto` |
| 重复功能 | 无 | — |
| 接口冲突 | 无 | — |
| 独立运行 | **是** | `cargo run -p quant-engine-server --bin quant-engine --config config/dev.toml` |
| 回测兼容 | 间接支持（`HealthSnapshot.components` 可承载 worker 上报） | `health.rs:187` |
| 实盘条件 | 不适用（纯平台层） | — |
| 技术债 | D-06（`version_to_proto` 丢 `git_sha`/`build_time`）、D-07（版本仅作响应字段） | `M2_TECHNICAL_DEBT_AUDIT.md:181,195` |

**判断**：这是全平台唯一真正完成的模块。它的完成度**支撑其余 17 个模块**，也正因如此，其余 17 个模块的空白显得更刺眼。

---

### 2.2 Event Bus — **PARTIAL**

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 代码实现 | 进程内广播已实现；跨进程无 | `events.rs:81` `EventBus{broadcast::Sender<EngineEvent>}`，`BUS_CAPACITY=1024`（`:25`） |
| 接口与数据模型 | **具体类型，非 trait** | `EventStream`（`:161`）是唯一订阅类型 |
| 测试 | 覆盖 Lagged 行为与订阅计数 | 随 `push_channel.rs`、`grpc_web.rs` 覆盖 |
| 依赖 | 被 `engine-server` 唯一消费 | `ws/pump.rs:38` 是唯一消费者（ADR-0008 实测） |
| 重复功能 | **与 Journal 职责重叠但已分离**：Bus 负责"广播给订阅者"，Journal 负责"按序号重放" | `ws/pump.rs:1-15` |
| 接口冲突 | **存在设计冲突**：`EngineEvent` 是封闭 enum（3 变体），跨进程需要可序列化表示 | D-14 `ARCHITECTURE_DEBT_FOR_M3.md:150` |
| 独立运行 | 是（进程内） | — |
| 回测兼容 | **不支持**。回测 worker 是独立进程，无法经此总线通信 | ADR-0010 |
| 实盘条件 | **不满足**。行情与订单状态需跨进程推送 | A-4 |
| 技术债 | **D-04 S2/P0 最重要**；D-05 环形容量编译期常量 | `M2_TECHNICAL_DEBT_AUDIT.md:147,166` |

**判断**：这是全平台**最关键的未决架构问题**。它不影响 M0/M1 的验收（当前只有健康与日志走总线），但它决定了未来所有实时链路：行情、订单状态、策略信号、回测进度。ADR-0008 已写出决策（保持进程内 + trait 抽象 + 跨进程 opt-in），但**状态仍是 Proposed，未实现**。

---

### 2.3 Data Infrastructure — **MISSING**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0**。无任何存储依赖（`sqlite/parquet/duckdb/arrow/polars` 全部 0 命中） |
| 接口与数据模型 | **仅有表形状**：`DATA_SCHEMA.md §2` 定义 7 张 SQLite 表（schema_version/instrument/run/order/fill/plugin_registry/audit_log），`§3` 定义 3 种 Parquet 布局（Bars/Ticks/Run artifacts） |
| 测试 | 0 |
| 依赖 | 无 |
| 重复功能 | 无 |
| 接口冲突 | **未来冲突风险**：`DATA_SCHEMA.md` 的 `order`/`fill` 表与 `docs/strategy/DATA_CONTRACTS.md §6` 的 `strategy_signal`/`trade_intent` 表由两份文档分别定义，**无人校验二者外键关系** |
| 独立运行 | 无进程可运行 |
| 回测兼容 | **这是回测的前置条件**。`BACKTEST_DOMAIN_MODEL.md §3.6` 的 `RunSpec` 需要数据供给 |
| 实盘条件 | 不适用（但行情持久化是实盘必需） |
| 技术债 | D-08 无任何持久化 |

**判断**：`DATA_SCHEMA.md` 的设计质量很高（形状先定、实现后补，这个顺序是对的），但**"只有形状"意味着策略引擎拿不到历史 Bar**。这是 Strategy Engine 落地的**第一道硬墙**。

---

### 2.4 Feature Engine — **MISSING**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0** |
| 接口与数据模型 | **0**。全仓 `grep "Feature Engine"` 结果为空 |
| 测试 | 0 |
| 依赖 | 无 |
| 重复功能 | **潜在重复**：`REGIME_SPEC.md` 的 Regime 特征计算可能与 Feature Engine 重叠，需在设计中划清 |
| 接口冲突 | 无（无接口） |
| 独立运行 | 无 |
| 回测兼容 | **关键缺口**：回测与实盘必须共享特征计算，否则会出现"回测特征 ≠ 实盘特征"的经典泄漏/漂移 |
| 实盘条件 | 不满足 |
| 技术债 | 无登记（因为不存在） |

**判断**：这是**最容易被低估的缺口**。`docs/strategy/` 4154 行里，Regime 识别需要特征，Signal 生成需要特征，但特征从算到用、如何保证回测与实盘一致、特征如何版本化——**一个字都没有**。

---

### 2.5 Prediction Engine — **MISSING**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0** |
| 接口与数据模型 | **0**。仅 `STRATEGY_ARCHITECTURE.md` 声明它与 Strategy Engine 保持独立 |
| 测试 | 0 |
| 依赖 | 无 |
| 重复功能 | 无 |
| 接口冲突 | **规划冲突**：顶层决策要求"Prediction 与 Strategy 独立"，但二者都不存在，"独立"无落点 |
| 独立运行 | 无 |
| 回测兼容 | 不可评估（无设计） |
| 实盘条件 | 不满足 |
| 技术债 | 无登记 |

**判断**：`Market Regime Detection` 的 Hybrid 决策里含 "Rule-based + ML"，那个 ML 部分**没有承接模块**。这是规划层面的真空。

---

### 2.6 Strategy Engine — **DESIGNED**

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 代码实现 | **0**。全仓 `strategy` 在代码目录 0 命中 | `grep` 见完整性审计 §2.4 |
| 接口与数据模型 | **11 个 I* 接口全部只在文档**：`IBacktestEngine`/`IExecutionModel`/`IFillModel`/`ISlippageModel`/`ISpreadModel`/`IFeeModel`/`ILatencyModel`/`IMarginModel`/`IStressScenario`/`ITailRiskModel`/`IRiskAnalyzer` | 全仓代码 0 命中，仅 3 个 md 出现 |
| 测试 | 0（`ACCEPTANCE.md` 317 行是**待建测试的规格**，不是测试） | — |
| 依赖 | 设计上依赖 Data Infra、Feature Engine、Event Bus（跨进程）、Risk Gateway、Execution Engine——**五者全部不存在** | `IMPLEMENTATION_PLAN.md` |
| 重复功能 | **与 Backtest Engine 有职责重叠**：策略逻辑在回测与实盘中是同一套，但两份文档各自描述了一遍 | 见 §3.1 |
| 接口冲突 | **A-7**：`TradeIntent`（策略侧）vs `OrderIntent`（回测侧），无转换契约 | `strategy/README.md:71` 承认差异 |
| 独立运行 | 设计为独立进程（插件），代码不存在 | `strategy/PLUGIN_SPEC.md` |
| 回测兼容 | **设计上兼容**：策略 SDK 只吃 `Bar`，回测与实盘喂同一 `Bar` | `strategy/PLUGIN_SPEC.md:239` |
| 实盘条件 | 不满足（无 Execution、无 Risk Gateway） | — |
| 技术债 | 无登记（D-14/D-16 相关） | — |

**判断**：设计深度是够的（组合器、Regime、Shadow、Position 都有专文），**问题在于它悬空**：脚下 5 个依赖模块全部为 0。

---

### 2.7 Backtest Engine — **DESIGNED**

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 代码实现 | **0** | — |
| 接口与数据模型 | 五层模型 + 7 个类型 | `BACKTEST_DOMAIN_MODEL.md §3`: `OrderIntent`/`BrokerOrder`/`FillReport`/`AccountState`/`Position`/`RunSpec`/`RunResult` |
| 测试 | 0 | — |
| 依赖 | 设计上依赖 Data Infra（Bar）、Strategy Engine（策略）、独立 worker 进程 | ADR-0010 |
| 重复功能 | 见 §3.1 | — |
| 接口冲突 | `OrderIntent` vs `TradeIntent` | A-7 |
| 独立运行 | 设计为独立进程 over stdio | `WORKER_PROTOCOL.md 270`；ADR-0010 |
| 回测兼容 | 自身即回测 | — |
| 实盘条件 | 不适用 | — |
| 技术债 | 无登记 | — |

**判断**：这是**设计质量最高**的一组文档。五层模型严格禁止"成交逻辑直接改账户余额"（`BACKTEST_DOMAIN_MODEL.md §2`），Bar 歧义三模式只有 Conservative 可准入（ADR-0011），`synthetic` 强制标注。**唯一问题是没代码**。

---

### 2.8 Risk Management — **DESIGNED**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0** |
| 接口与数据模型 | **无独立文档**。`IRiskAnalyzer` 仅在 `STRATEGY_API.md` 提及；Risk Gateway 散见 8 份策略文档 |
| 测试 | 0 |
| 依赖 | 设计上位于 Execution 之前，拥有最终否决权 |
| 重复功能 | 无 |
| 接口冲突 | **协议有洞**：`RISK_REJECTED=6` 在协议中已定义，但 Rust `EngineError` **无对应变体**（现有映射只到 1/2/3/4/5/7/8） |
| 独立运行 | 无 |
| 回测兼容 | **设计上应复用**：同一套风控在回测中要能跑，否则回测结果不代表实盘 |
| 实盘条件 | 不满足（这是实盘的**前置硬条件**） |
| 技术债 | 无登记 |

**判断**：风险是**最不能缺的模块**，也是**设计最薄弱的一个**——8 份文档都在引用它，没有一份定义它。用户任务书明确"不允许策略绕过 Risk Gateway"，但**Gateway 本身不存在**。

---

### 2.9 Execution Engine — **DESIGNED**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0** |
| 接口与数据模型 | `IExecutionModel`/`IFillModel`/`ISlippageModel`/`ISpreadModel`/`IFeeModel`/`ILatencyModel`/`IMarginModel` 七个接口**全在文档** |
| 测试 | 0 |
| 依赖 | 设计上：MT5 Adapter（唯一执行所有者）、Risk Gateway（前置） |
| 重复功能 | **潜在冲突**：`docs/backtest/EXECUTION_MODEL_SPEC.md` 定义回测用的执行模型，实盘 Execution Engine 是另一个东西——**两者是否共用同一套 `IExecutionModel` 尚未裁定** |
| 接口冲突 | 上述 |
| 独立运行 | 设计为独立进程 |
| 回测兼容 | **待裁定**：回测执行模型与实盘执行路径是否同构 |
| 实盘条件 | 不满足 |
| 技术债 | 无登记 |

**判断**：`STRATEGY_ARCHITECTURE.md:69` 声明 "Execution Engine is the sole owner of MT5"，但**这个引擎不存在**。它同时又必须是 MT5 唯一执行所有者——意味着 MT5 Adapter 的设计被它阻塞。

---

### 2.10 MT5 Adapter — **MISSING**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0**。`grep MetaTrader5\|mt5` 在 Python 仅命中测试中的自由字符串 `"connector.mt5"` |
| 接口与数据模型 | **0**。无专用设计文档 |
| 测试 | 0 |
| 依赖 | 被 Execution Engine 阻塞（Execution 是 MT5 唯一所有者） |
| 重复功能 | 无 |
| 接口冲突 | 无 |
| 独立运行 | 无 |
| 回测兼容 | 不适用 |
| 实盘条件 | 不满足 |
| 技术债 | D-09（Python 无进程模型） |

**判断**：**架构上无污染是好事**——`MarketTick.source` 与 `ComponentHealth.component` 都是自由字符串，未来加 MT5 不需要改协议。但"无污染"不等于"有准备"：Python runtime 目前只是个 CLI 客户端（`__main__.py` 有 check/version/stream 三个子命令），**没有 server 形态**，而 MT5 Connector 必须以 server 形态存在。这是 D-09 的实质。

---

### 2.11 Research & Experiment — **MISSING**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0** |
| 接口与数据模型 | **0**。仅 `TECH_SELECTION.md`、`REGIME_SPEC.md` 出现过 `experiment` 一词 |
| 测试 | 0 |
| 依赖 | 无 |
| 重复功能 | 无 |
| 接口冲突 | 无 |
| 独立运行 | 无 |
| 回测兼容 | 不可评估 |
| 实盘条件 | 不适用 |
| 技术债 | 无登记 |

**判断**：完全真空。没有实验管理、没有参数扫描、没有结果对比、没有 artifact 管理。`DATA_SCHEMA.md` 有 `run` 表和 `Run artifacts` Parquet 布局，**算是一个起点**，但没有实验概念。

---

### 2.12 Platform Orchestrator — **MISSING**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0**。`orchestrat` 在代码 0 命中 |
| 接口与数据模型 | **0**。唯一相关是 ADR-0010（worker 独立进程）与 `PLUGIN_SPEC.md` 的生命周期 |
| 测试 | 0 |
| 依赖 | 无 |
| 重复功能 | **未来重复风险**：Plugin Manager（M5）与 Orchestrator 都会管"进程生命周期"，边界未定义 |
| 接口冲突 | 上述 |
| 独立运行 | 无 |
| 回测兼容 | 需要（编排回测 worker） |
| 实盘条件 | 需要 |
| 技术债 | 无登记 |

**判断**：`PLUGIN_SPEC.md` 已经把**单插件**的生命周期写清楚了（`starting|ready|stopping` + 端口分配 + 权限），但没有"多个进程如何被统一编排"的概念。未来 worker、adapter、strategy plugin 三个进程类型的启动顺序、依赖关系、故障传播——无设计。

---

### 2.13 Plugin Infrastructure — **DESIGNED**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **0**。无 supervisor |
| 接口与数据模型 | Manifest 字段已钉死（`id` 反向 DNS、`version`、`manifest_version`、`protocol`、`requires`、`exec` argv、`cwd`、`env` 白名单、`startup_timeout`、`stop_timeout`、`restart` policy、`QUANT_PLUGIN_ENDPOINT` 端口注入、loopback、`permissions`） | `PLUGIN_SPEC.md:48-113` |
| 测试 | 0 | — |
| 依赖 | 无 |
| 重复功能 | **两份 Plugin Spec**：`docs/PLUGIN_SPEC.md`（平台级 250 行）与 `docs/strategy/PLUGIN_SPEC.md`（策略级 409 行）。后者 §1 有 "Relationship" 章节，但是**文档约定而非类型约束** | A-8 |
| 接口冲突 | 上述 |
| 独立运行 | 无 |
| 回测兼容 | 需要（策略插件在回测中复用） |
| 实盘条件 | 需要 |
| 技术债 | 无登记 |

**判断**：Manifest 设计得很扎实（`exec` 用 argv 向量避免注入、env 白名单、端口由 host 分配避免冲突、loopback 强制、权限声明）。**但它只是纸面**。M5 之前没有 supervisor。

---

### 2.14 Observability — **PARTIAL**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **日志 + 健康**：`tracing` 结构化日志、`HealthSnapshot` 聚合、`StreamHealth` 流式推送、request_id 贯穿 |
| 缺失 | **指标完全不存在**：无 `metrics`/`prometheus`/`otel`（0 依赖 0 代码）、无 `/metrics` 端点、无延迟直方图、无队列深度 |
| 接口与数据模型 | `HealthSnapshot{components: BTreeMap<String, ComponentReport>}` | `health.rs:187` |
| 测试 | 随 RPC 测试覆盖 | — |
| 依赖 | 无 |
| 重复功能 | 无 |
| 接口冲突 | 无 |
| 独立运行 | 是（作为 RPC） |
| 回测兼容 | 不适用 |
| 实盘条件 | **不满足**：实盘需要延迟/滑点/成交率监控 |
| 技术债 | D-03（无性能基线，与指标缺失同源） |

**判断**：**"能看日志"和"能看指标"是两件事**。当前只能看日志。`Architecture_debt` 把 D-03 标为 "open and overdue" 是准确的。

---

### 2.15 Security — **PARTIAL**

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 代码实现 | **已做**：日志脱敏（`redact.rs 370`）、安全开关默认值（`live_trading_enabled:false`、`read_only_account:true`、互斥校验）、CORS、帧/消息大小限制、`unsafe_code="forbid"` | `config.rs:154,250`；`Cargo.toml` lints |
| **未做** | **TLS ✗、认证 ✗、授权 ✗、密钥管理 ✗、限流 ✗、插件沙箱 ✗** | `SECURITY.md:207-220` 自陈 5 项 |
| 接口与数据模型 | `SafetyConfig`；`AUTH_SCHEMES`（脱敏用，非认证） | — |
| 测试 | `config.rs` 4 例安全默认值测试 | — |
| 依赖 | 无 tls/auth crate | — |
| 重复功能 | 无 |
| 接口冲突 | 无 |
| 独立运行 | 不适用 |
| 回测兼容 | 不适用 |
| 实盘条件 | **不满足**（实盘必须 TLS + 认证） |
| 技术债 | **D-01 S2、D-02 S2** |

**判断**：**当前的安全模型成立且被明确声明**：loopback + 单用户 + 可信操作员。`SECURITY.md:220` 原文——"None of them is acceptable once the engine binds off-host"。这个声明是诚实的。但一旦要接 MT5（需要进程间甚至机器间通信），这个模型立刻失效。

---

### 2.16 Frontend / Dashboard — **PARTIAL**

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 代码实现 | **健康面板一个页面** | `web/src/App.tsx 275`：标题 + Card 网格 + 组件表 + 帧列表 + 日志列表 + 推送徽章 |
| 缺失 | 无行情图、无策略面板、无回测界面、无订单/持仓、无路由 | `App.tsx` 无 `Route`/`router`，单页 |
| 接口与数据模型 | `grpcWeb.ts 288`（unary + server streaming）、`pushChannel.ts 498`（WS）、`retry.ts 71`（退避重连）、`frames.ts 240`、`models.ts 87` | — |
| 测试 | 51 例（live 19 / pushChannel 23 / retry 9） | 实跑 |
| 依赖 | 仅 RPC，无业务 API（因为服务端没有） | — |
| 重复功能 | 无 |
| 接口冲突 | 无 |
| 独立运行 | 是（Vite dev server） | `npm run dev` |
| 回测兼容 | 不适用 |
| 实盘条件 | 不满足（无交易界面） |
| 技术债 | D-10（ESLint 规则集刻意最小） |

**判断**：**传输适配层做得好，业务界面为零**。`pushChannel.ts 498` 行里有完整的握手、订阅、心跳、重连、epoch 校验逻辑——这是**可以直接复用到行情与订单推送**的资产。`App.tsx` 只是它的展示用例。

---

### 2.17 QA & Validation — **IMPLEMENTED**

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 代码实现 | 4 job CI + 6 测试套件 + 1 一键脚本 | `.github/workflows/ci.yml`；`scripts/integration.{sh,ps1}` |
| 接口与数据模型 | 不适用 | — |
| 测试 | **257 例**（Rust 174 / Python 32 / Web 51） | 实跑 |
| 依赖 | 无 |
| 重复功能 | 无 |
| 接口冲突 | 无 |
| 独立运行 | 是（`bash scripts/integration.sh`） | — |
| 回测兼容 | 不适用 |
| 实盘条件 | **不适用但需扩展**：当前测试证明"平台骨架正确"，实盘需要业务级回归 |
| 技术债 | D-12（real_process 端口占用竞态）、D-11（teardown 吞错） |

**判断**：**这是被低估的资产**。关键点：

- `real_process.rs` **真的会 kill -9 一个子进程**，然后验证重启后 epoch 变化、旧 position 被拒绝、事件不丢不乱序。这不是 mock。
- CI 的 `end-to-end` job 用 `bash scripts/integration.sh` 跑完整循环，不重复实现流程。
- Rust 在 ubuntu/windows/macos 三 OS 矩阵跑。

局限：**这些测试都是平台层的**。有 0 个业务正确性测试——因为没有业务。

---

### 2.18 Deployment & Recovery — **PARTIAL**

| 项 | 结论 |
| --- | --- |
| 代码实现 | **单进程**：优雅关闭（`main.rs:73` signal watcher）、kill -9 后重启、epoch 判定、journal 重放 |
| 缺失 | 多进程部署、容器化、编排、状态重建（交易状态）、配置热加载、熔断 |
| 接口与数据模型 | 无部署描述文件（无 Dockerfile、无 compose、无 k8s manifest） |
| 测试 | `real_process.rs` 7 例 | — |
| 依赖 | 无 |
| 重复功能 | 与 Orchestrator 边界未定 |
| 接口冲突 | 无 |
| 独立运行 | 是（单进程） | — |
| 回测兼容 | 不适用 |
| 实盘条件 | **不满足**：实盘需要 7×24 运行与自动恢复 |
| 技术债 | D-08 无持久化（恢复后状态丢失） |

**判断**：**恢复能力有，但恢复的只是"连接与事件序号"，不是"交易状态"**。因为根本没有交易状态可恢复。这个区分很重要——`real_process.rs` 证明的是"客户端能分辨进程换了并重新同步"，不是"重启后持仓不丢"。

---

## 3. 重复建设与接口冲突

### 3.1 重复功能清单

| # | 重复项 | 涉及文档/代码 | 严重度 | 现状 |
| --- | --- | --- | --- | --- |
| R-1 | **两份 Plugin Spec** | `docs/PLUGIN_SPEC.md` vs `docs/strategy/PLUGIN_SPEC.md` | S3 | 后者 §1 有 "Relationship" 章节约定边界，但**无类型约束**。策略插件是平台插件的一个 kind，这个关系现在靠散文维持 |
| R-2 | **两种"意图"类型** | `TradeIntent`（`strategy/*`）vs `OrderIntent`（`backtest/*`） | **S2** | `strategy/README.md:71` 承认：`TradeIntent` 是"平台应该持有什么"，`OrderIntent` 是"应该发什么"。**差异描述清楚，转换契约没有** |
| R-3 | **两套数据库表定义** | `docs/DATA_SCHEMA.md §2`（7 张）vs `docs/strategy/DATA_CONTRACTS.md §6`（6 张，称为 "additive"） | **S2** | 后者自称 additive，但**无人校验外键、无人校验字段类型一致**。例如 `run` 表与 `shadow_run` 表的关系未定义 |
| R-4 | **回测执行模型 vs 实盘执行路径** | `docs/backtest/EXECUTION_MODEL_SPEC.md` vs 未来 Execution Engine | **S2** | `IExecutionModel` 被声明 7 个接口，但"回测用的执行模型"与"实盘用的执行引擎"是否同一个抽象——未裁定 |
| R-5 | **两份健康/状态概念** | `HealthSnapshot.components`（平台）vs `ComponentReport`（策略插件） | S3 | 设计上一致（都是 component 上报），实际无冲突 |
| R-6 | **Regime 特征 vs Feature Engine** | `REGIME_SPEC.md` vs 未来 Feature Engine | S3 | Regime 要算特征，但 Feature Engine 不存在。若不划清会出现两套特征计算 |

### 3.2 接口冲突清单

| # | 冲突 | 严重度 | 说明 |
| --- | --- | --- | --- |
| C-1 | **`EngineEvent` 封闭 enum vs 跨进程序列化** | **S1** | `events.rs:29` 是 3 变体的封闭 enum，无 `#[non_exhaustive]`、无可序列化表示。ADR-0008 的 trait 抽象若暴露 enum，跨进程实现无法扩展新变体。D-14 已记录 |
| C-2 | **`RISK_REJECTED=6` 协议有定义，Rust 无变体** | **S2** | `grpc/status.rs` 映射残缺：只到 1/2/3/4/5/7/8，**6 缺失**。未来 Risk Gateway 拒绝请求时**无处映射** |
| C-3 | **`CHANNEL_ORDERS` 已定义但永不发射** | S2 | `channels.rs:57-62` 无 ORDERS 分支；`events.proto` 有 `OrderStatus`。**协议表面承诺了一个不存在的通道** |
| C-4 | **`TradeIntent` 无 proto 定义** | **S1** | 即使 Strategy Engine 做完，也没有 wire 类型。`DATA_CONTRACTS.md §3` 描述了 `quant.v1.strategy` 包，**但 `proto/` 里不存在** |
| C-5 | **`websocket.event_buffer` 校验但不用** | S3 | D-21 |
| C-6 | **协议 minor 三端不一致** | S3 | `client.py:39` minor=0 vs `models.py` 默认 minor=1 |

### 3.3 生命周期冲突

| # | 冲突 | 说明 |
| --- | --- | --- |
| L-1 | **生命周期词汇漂移** | `events.rs:61` 注释声明 `starting\|ready\|stopping`，`main.rs` 实发 `starting\|running\|stopping\|stopped`。"ready" vs "running" 是两套词。D-16 已记录（生命周期事件无 component identity） |
| L-2 | **单插件生命周期 vs 多进程编排** | `PLUGIN_SPEC.md §4` 定义单插件状态机；无多进程依赖顺序、故障传播、重启风暴抑制的设计 |

### 3.4 执行权限冲突

| # | 冲突 | 说明 |
| --- | --- | --- |
| P-1 | **"Execution Engine 是 MT5 唯一所有者" vs Execution Engine 不存在** | 声明了排他所有权，但所有者缺席。**MT5 Adapter 因此无法设计**（不知道向谁汇报） |
| P-2 | **"所有交易必须经过 Risk Gateway" vs Gateway 不存在** | 同上。这是**安全-critical 的声明没有实体** |
| P-3 | **策略"不得直接提交订单" vs 无订单通道** | 策略只能输出 `TradeIntent`，这个约束**当前自动成立**（因为没有订单 API）。危险在于未来加订单 API 时若忘记加约束 |

### 3.5 数据时间语义冲突

| # | 冲突 | 说明 |
| --- | --- | --- |
| T-1 | **Bar 时间戳语义** | `BAR_AMBIGUITY_SPEC.md` 定义三模式（Conservative 唯一可准入），但 **`Bar` 类型无代码**，语义只在文档 |
| T-2 | **UTC + ULID 约定** | `DATA_SCHEMA.md §4` 钉死 UTC + ULID，但 `RunSpec`/`TradeIntent` 的时间字段表示未与之一致（`DATA_CONTRACTS.md §2.1` 用 canonical decimal text） |
| T-3 | **可注入时钟** | ADR-0012 为 Proposed，**代码仍用 `time::OffsetDateTime::now_utc()`**（`engine/version.rs` 等处），回测可复现性无保障 |

### 3.6 回测与实盘逻辑分叉风险

| 风险点 | 现状 | 评估 |
| --- | --- | --- |
| 策略逻辑 | 设计上共享 `Bar`（`strategy/PLUGIN_SPEC.md:239`） | **设计正确，无代码验证** |
| 执行模型 | 回测与实盘是否同构未裁定 | **未裁定** |
| 风控 | 设计上应共用 Risk Gateway | 无代码 |
| 特征 | **无 Feature Engine** | **最大分叉风险点** |
| 成交模拟 | `IExecutionModel` 等 7 接口 | 仅在文档 |

---

## 4. 矩阵总评

### 4.1 按"是否有代码"排序

按 18 个一级模块逐项点算（与 §2 各节标题一致）：

```
IMPLEMENTED  ████████████████░░░░░░░░░░░░░░░░░░  2  Platform Core, QA & Validation
PARTIAL      ████████████████████████████░░░░░░  5  Event Bus, Observability, Security,
                                                    Frontend, Deployment & Recovery
DESIGNED     ████████████████████████████░░░░░░  5  Strategy, Backtest, Risk, Execution, Plugin
MISSING      ██████████████████████████████████  6  Data, Feature, Prediction, MT5,
                                                    Research & Experiment, Orchestrator
                                                  ──
                                                  18 合计
```

### 4.2 一句话

> **地基是实的，楼是图纸，中间几层楼没画。**

Platform Core 与 QA 是真材实料（174 Rust 测试、3 OS CI、真实 kill -9）。Strategy/Backtest/Risk/Execution/Plugin 是认真的图纸（9000 行设计，有 ADR 支撑）。但 Data Infrastructure、Feature Engine、Prediction Engine、Orchestrator 是**断裂带**——图纸与地基之间没有连接层。

---

## 5. 关联文档

- [PLATFORM_COMPLETENESS_AUDIT.md](PLATFORM_COMPLETENESS_AUDIT.md) — 完整度总论
- [DEPENDENCY_MATRIX.md](DEPENDENCY_MATRIX.md) — 依赖关系图
- [ARCHITECTURE_GAP_REPORT.md](ARCHITECTURE_GAP_REPORT.md) — 差距详述
- [TECHNICAL_DEBT_REGISTER.md](TECHNICAL_DEBT_REGISTER.md) — P0/P1/P2
- [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) — 建设顺序
- [ACCEPTANCE_MASTER_PLAN.md](ACCEPTANCE_MASTER_PLAN.md) — 验收条件
