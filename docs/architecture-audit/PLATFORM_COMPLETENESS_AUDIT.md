# Quant Platform — 全平台完整度审计

- 审计日期：2026-12-08
- 审计对象：`D:\A-lianghua\quant-platform`，`master @ 3403005`
- 审计性质：**只读**。不修改源代码、不修改配置、不提交、不重构。
- 审计基线：M0 已验收（`c33245c`），M1 已验收（`1377a7b`），M2 仅完成 Phase 1 审计。

> 本文所有结论均附带仓库证据（文件路径、行号、命令、测试计数）。
> 三条规定贯穿全文，请勿混淆：
> **文档设计 ≠ 代码实现**；**测试通过 ≠ 生产验收**；**M2 未完成，不得标记为已验收**。

---

## 1. 审计方法

| 手段 | 命令 / 位置 |
| --- | --- |
| 代码体量 | `find crates -name "*.rs" \| wc -l`、逐文件 `wc -l` |
| 测试实测 | `cargo test --workspace` 实跑，取 `test result:` 行 |
| 依赖方向 | 逐 crate 读 `Cargo.toml` 的 `[dependencies]` |
| 协议面 | `proto/quant/v1/*.proto` 全量阅读 |
| 文档覆盖 | `docs/**/*.md` 全量列举，`grep` 关键接口名 |
| 历史边界 | `git log 1377a7b..HEAD -- crates/ proto/ python/ web/` |
| CI 门禁 | `.github/workflows/ci.yml` 全量阅读 |

### 1.1 一条关键事实

```
git log --oneline 1377a7b..HEAD -- crates/ proto/ python/ web/
（输出为空）
```

**M1 验收之后，仓库的代码目录没有任何一次提交。** 此后 4 个提交全部只碰 `docs/`。

这条事实决定了本次审计的判定基准：**当前代码状态 == M1 验收时的代码状态**。因此凡本报告写"已实现"，其证据强度等同于 M1 验收报告；凡 M1 验收报告当时未覆盖的，本报告也不替它补台。

---

## 2. 证据基线

### 2.1 代码体量

| 层 | 文件数 | 行数 | 说明 |
| --- | --- | ---: | --- |
| Rust | 34 个 `.rs` | **8,598** | 4 个 crate |
| Python | 9 个 `.py` | ≈ **1,145** | 不含 `_generated/` |
| TypeScript | 15 个 `.ts/.tsx` | **4,586** | 其中 `web/src/gen/` 生成代码 1,447 |

Rust 逐文件行数（实测）：

```
engine-api/app.rs 91             engine-server/conversion.rs 153
engine-api/context.rs 251        engine-server/grpc/service.rs 540
engine-api/events.rs 265         engine-server/grpc/status.rs 142
engine-api/redact.rs 370         engine-server/server.rs 202
engine-api/usecases/mod.rs 234   engine-server/main.rs 147
engine/config.rs 486             engine-server/ws/hub.rs 608
engine/error.rs 257              engine-server/ws/session.rs 705
engine/health.rs 187             engine-server/ws/mod.rs 207
engine/version.rs 192            engine-server/ws/pump.rs 179
engine/protocol.rs 83            engine-server/ws/codec.rs 131
engine/lib.rs 33                 engine-server/ws/channels.rs 134
proto-gen/build.rs 63            tests/push_channel.rs 735
proto-gen/lib.rs 44              tests/real_process.rs 742
                                 tests/journal_contract.rs 449
                                 tests/grpc_web.rs 349
                                 tests/protocol_compat.rs 262
                                 tests/system_service.rs 149
                                 tests/common/mod.rs 144
```

### 2.2 测试计数（实跑，非引用）

`cargo test --workspace` 本次实测输出：

| 套件 | 通过数 |
| --- | ---: |
| `quant_engine` 单元 | 38 |
| `quant_engine_api` 单元 | 38 |
| `quant_engine_server` 单元 | 48 |
| `tests/grpc_web.rs` | 5 |
| `tests/journal_contract.rs` | 7 |
| `tests/protocol_compat.rs` | 9 |
| `tests/push_channel.rs` | 16 |
| `tests/real_process.rs` | 7 |
| `tests/system_service.rs` | 6 |
| **Rust 合计** | **174** |

| 端 | 数量 |
| --- | ---: |
| Rust | 174 |
| Python（`test_models 15` + `test_transport 7` + `test_integration 10`） | 32 |
| Web（`live 19` + `pushChannel 23` + `retry 9`） | 51 |
| **总计** | **257** |

与 `docs/M1_ACCEPTANCE.md:109` 记录的 **257** 一致；该文档 `:101` 记 Rust 为 174，`:116` 说明 Windows/macOS 因 `#[cfg(unix)]` 的 SIGTERM 用例少 1 个（175 为 Linux 值）。**三处数字互相吻合，此前"222 / 174 / 257 不一致"的疑虑不成立**——222 是 M0 基线总数，257 是 M1 总数。

### 2.3 协议面

`proto/quant/v1/` **仅 3 个文件**：

| 文件 | 内容 |
| --- | --- |
| `common.proto` | 通用类型 |
| `events.proto` | `Channel` / `LogRecord` / `MarketTick` / `OrderStatus` / WS 的 `ClientMessage`/`ServerMessage` |
| `system.proto` | `SystemService`，6 个 RPC |

`SystemService` 全部 RPC：

```
GetVersion · Negotiate · GetHealth · Ping(Empty→Empty) · Echo · StreamHealth(server stream)
```

**没有 market / trading / strategy / prediction / backtest / plugin 任何一个 service。**
`system.proto:5` 的注释承诺「Every other service (`quant.v1.market`, `quant.v1.trading`, ...) arrives in a …」——是承诺，不是实现。

### 2.4 业务能力面

`crates/engine-api/src/usecases/mod.rs:6-9` 原文：

> M0 ships exactly three capabilities… describe itself, negotiate a protocol revision, and report its health. **Order handling, market data and plugins arrive with the milestones that implement them.**

实际导出：`SystemUseCases{describe, negotiate, health, echo}` + `HealthProbe` trait + `CoreOnlyProbe`。

全仓搜索交易域标识符：

```
grep -rniE "feature_engine|prediction|strategy|plugin|risk_gateway|execution|backtest|market_regime|trade_intent|signal|position" \
     --include="*.rs" --include="*.py" --include="*.ts" --include="*.tsx" crates/ python/quant_runtime/src/ web/src/
```

命中项**全部是无关词**（`position` 指 journal 序号、`signal` 指 `sig` 信号处理、`strategy` 0 命中）。**零交易域类型。**

### 2.5 依赖基线

| 关注点 | 实测 |
| --- | --- |
| 存储依赖（`sqlite/rusqlite/parquet/duckdb/arrow/polars`） | **0 命中** |
| TLS 依赖（`rustls`/`tls` crate） | **0 命中**（`MaybeTlsStream` 只是测试里的类型别名） |
| 指标 / 追踪导出（`metrics`/`prometheus`/`otel`） | **0 命中** |
| `criterion` / `benches/` | **不存在** |
| 认证依赖（`jwt`/`oauth`/`hmac`） | **0 命中** |

`crates/engine-api/Cargo.toml:10-12` 依赖恰为 `quant-engine`、`tokio`、`tracing` —— 无 serde、无 protobuf、无传输层。

### 2.6 文档面

41 份 `.md`，**11,429 行**：

| 层 | 份数 | 行数 |
| --- | ---: | ---: |
| `docs/*.md`（顶层规范 + 阶段验收 + 审计） | 11 | 3,422 |
| `docs/adr/0001..0012` | 12 | 1,482 |
| `docs/backtest/` | 10 | 2,240 |
| `docs/strategy/` | 11 | 4,154 |

ADR 状态：0001–0007、0009–0011 为 Accepted；**0008、0012 为 Proposed**（`docs/ARCHITECTURE.md:355-364` 已如实标注）。

---

## 3. 全平台完整度结论

### 3.1 一句话结论

> **这是一个工程质量很高、但业务能力接近于零的平台内核。**
> 传输、生命周期、协议版本、错误码、日志脱敏、崩溃恢复——这些"平台地基"做到了可验收水准；
> 而交易平台的全部业务模块（行情、策略、回测、执行、风控、插件运行时）**一行代码都没有**。

### 3.2 完整度计量

按 18 个一级模块计，以"代码可运行 + 有测试"为 IMPLEMENTED 的硬标准：

| 状态 | 模块数 | 占比 | 模块 |
| --- | ---: | ---: | --- |
| IMPLEMENTED（有代码可运行 + 有测试） | 2 | 11.1% | Platform Core、QA & Validation |
| PARTIAL（部分能力有代码） | 5 | 27.8% | Event Bus、Observability、Security、Frontend、Deployment & Recovery |
| DESIGNED（只有文档，无代码） | 5 | 27.8% | Strategy、Backtest、Risk Management、Execution、Plugin |
| MISSING（文档与代码都没有） | 6 | 33.3% | Data Infrastructure、Feature Engine、Prediction Engine、MT5 Adapter、Research & Experiment、Platform Orchestrator |
| **合计** | **18** | **100%** | — |

> 点算依据：[MODULE_STATUS_MATRIX.md §2](MODULE_STATUS_MATRIX.md) 的 18 个模块小节标题，逐项计数，与 §4.1 一致。

**代码层面的业务完整度：约 5–8%**（18 个模块中 2 个可用，且这 2 个属平台地基而非交易业务）。
**文档层面的规划完整度：约 45%**（策略、回测、插件、安全、数据 schema 已有正式设计；特征引擎、研究实验、编排器、预测引擎无设计）。

### 3.3 三个必须说清的区别

1. **`docs/strategy/` 4154 行 ≠ 策略引擎存在。** 该目录里 `IBacktestEngine`、`IExecutionModel`、`TradeIntent` 等 11 个接口名，全仓代码搜索 **0 命中**，只在 3 个 md 文件里出现。它们是**契约草案**。
2. **257 个测试全绿 ≠ 平台可用。** 这些测试证明的是「RPC 骨架正确、事件序号单调、崩溃能恢复、错误码映射对」，不证明任何业务正确性——因为没有业务。
3. **M1 已验收 ≠ M2 已开始。** M2 的 6 个 Phase 只完成 Phase 1（审计文档），TLS、鉴权、性能基线、跨进程事件总线、集成回归、验收报告 **全部未做**。

---

## 4. 已实现模块清单（有代码 + 有测试 + 有证据）

| # | 能力 | 证据 | 测试 |
| --- | --- | --- | --- |
| 1 | **协议骨架与版本协商** | `proto/quant/v1/{common,events,system}.proto`；`engine/version.rs 192`、`engine/protocol.rs 83` | `protocol_compat.rs` 9 例 |
| 2 | **gRPC-Web unary + server streaming** | `engine-server/grpc/service.rs 540`、`grpc/status.rs 142`、`server.rs 202`；`tonic-web` | `grpc_web.rs` 5 例、`system_service.rs` 6 例 |
| 3 | **WebSocket 双向推送 + 订阅过滤** | `ws/{session 705, hub 608, mod 207, pump 179, codec 131, channels 134}.rs` | `push_channel.rs` 16 例 |
| 4 | **事件 Journal 单写者 + 环形重放 + epoch** | `ws/hub.rs`（`SharedJournal`、`new_epoch`）；ADR-0007 | `journal_contract.rs` 7 例 |
| 5 | **断线重连与断点恢复** | `ws/session.rs` 的 `resume_after` + `Welcome`；ADR-0007 | `push_channel.rs`、`real_process.rs` |
| 6 | **优雅关闭与崩溃恢复** | `main.rs:73` `spawn_signal_watcher`；`real_process.rs` kill -9 | `real_process.rs` 7 例 |
| 7 | **统一 deadline 策略** | `engine-api/context.rs`；ADR-0006 | `grpc_web.rs`、`common/mod.rs` |
| 8 | **错误码统一映射** | `grpc/status.rs`：`InvalidVersion\|Config→1, NotFound→2, ProtocolMismatch→3, Forbidden→4, ComponentUnavailable→5, Internal→7, DeadlineExceeded→8` | `system_service.rs` |
| 9 | **请求 ID 关联与 tracing span** | `context.rs:139` `generate_request_id`；`service.rs` 6 处 `#[instrument(... fields(request_id = ...))]` | 随 RPC 测试覆盖 |
| 10 | **日志脱敏** | `engine-api/redact.rs 370`：20+ 敏感键名 + `AUTH_SCHEMES` | 该文件内单测 |
| 11 | **安全开关默认值** | `engine/config.rs:154` `SafetyConfig{live_trading_enabled:false, read_only_account:true}`，`:250` 校验互斥 | `config.rs` 内 4 例 |
| 12 | **三端客户端** | Rust 服务端；Python `SystemClient`；Web `grpcWeb.ts` + `pushChannel.ts` | Python 32、Web 51 |
| 13 | **CI 四道门禁** | `.github/workflows/ci.yml`：rust(3 OS 矩阵) / python / web / end-to-end | 见 §2.2 |

### 4.1 平台的真实价值

这 13 项不是"没用的脚手架"。它们回答了后面所有里程碑都要依赖的问题：

- 跨语言消息只有**一份** proto 源（ADR-0003）
- 加一个新 RPC 不需要重新发明错误码、超时、日志关联
- 推送通道的**序号 + epoch** 语义已经钉死，未来行情、订单状态可以直接复用
- 崩溃后客户端能区分"我漏了"和"进程换了"（这是做实时交易系统的必备区分）
- 配置层的实盘开关**默认关闭且互斥校验**

代价是：**这一切都还没有一个业务模块在用**。`CHANNEL_MARKET(3)` 和 `CHANNEL_ORDERS(4)` 已在协议里定义、在 `channels.rs:57-62` 有映射入口，但**永远不会有事件**，因为 `EngineEvent` 只有 `Log/Health/Lifecycle` 三个变体。

---

## 5. 已设计未实现模块清单

以下模块**有正式设计文档，无任何代码**。判定标准：设计文档存在 + 代码 0 命中。

| # | 模块 | 设计文档 | 行数 | 代码状态 |
| --- | --- | --- | ---: | --- |
| 1 | **Strategy Engine**（策略主体） | `docs/strategy/STRATEGY_ARCHITECTURE.md` 等 11 份 | 4,154 | **0** |
| 2 | **Strategy API**（含 11 个 I* 接口） | `docs/strategy/STRATEGY_API.md` 513 | — | **0**（全仓 0 命中） |
| 3 | **Trade Intent**（第一阶段输出） | `docs/strategy/DATA_CONTRACTS.md` §3、`COMPOSER_SPEC.md:367` | — | **0**，proto 里也无 |
| 4 | **Market Regime**（Hybrid 识别） | `docs/strategy/REGIME_SPEC.md` 367 | — | **0** |
| 5 | **Strategy Composer**（Hybrid 组合） | `docs/strategy/COMPOSER_SPEC.md` 449 | — | **0** |
| 6 | **Shadow Adaptation** | `docs/strategy/SHADOW_SPEC.md` 478 | — | **0** |
| 7 | **Position Manager** | `docs/strategy/POSITION_SPEC.md` 292 | — | **0** |
| 8 | **Backtest Engine**（Hybrid） | `docs/backtest/` 10 份 | 2,240 | **0** |
| 9 | **Backtest Worker**（独立进程） | `docs/backtest/WORKER_PROTOCOL.md` 270；ADR-0010 | — | **0** |
| 10 | **Execution Model / Fill / Slippage / Spread / Fee / Latency / Margin** | `docs/backtest/EXECUTION_MODEL_SPEC.md` 288 | — | **0** |
| 11 | **Stress Scenario（8 类）** | `docs/backtest/STRESS_SCENARIO_SPEC.md` 266 | — | **0** |
| 12 | **Tail Risk（Full）** | `docs/backtest/TAIL_RISK_SPEC.md` 212 | — | **0** |
| 13 | **Validation Gate** | `docs/backtest/VALIDATION_GATE_SPEC.md` 234 | — | **0** |
| 14 | **Bar Ambiguity 策略** | `docs/backtest/BAR_AMBIGUITY_SPEC.md` 237；ADR-0011 | — | **0** |
| 15 | **Risk Gateway** | 散见 `docs/strategy/` 8 份文件（无独立文档） | — | **0** |
| 16 | **Plugin 规范（平台级）** | `docs/PLUGIN_SPEC.md` 250 | — | **0**（无 supervisor） |
| 17 | **Strategy Plugin 规范** | `docs/strategy/PLUGIN_SPEC.md` 409 | — | **0** |
| 18 | **SQLite / Parquet schema** | `docs/DATA_SCHEMA.md` 284 | — | **0**（无任何存储依赖） |
| 19 | **LEAN 集成前置条件** | `docs/LEAN_INTEGRATION_PREREQUISITES.md` 334 | — | **0**（明确"不提前接入"） |

**合计：约 9,000 行设计文档，对应 0 行实现代码。**

### 5.1 这批设计的可信度评估

- `docs/backtest/` 的设计质量明显高于 `docs/strategy/`：五层模型（Order/Execution/Fill/Account/Position）、Bar 三模式（Conservative 唯一可准入）、`synthetic` 强制标注、ADR-0009~0012 四个决策全部有取舍记录。它的问题不是质量，是**没有任何代码验证过这些设计**。
- `docs/strategy/` 的问题在于**它假设了一批尚不存在的接口**。`STRATEGY_API.md:400` 写 `IExecutionModel::execute(intent: OrderIntent, book: BookState, cfg: ExecutionConfig) -> ExecutionDecision`——这三个参数类型、这个 trait、这个返回类型，全都不存在。

---

## 6. 完全缺失模块清单

以下模块**既无代码，也无设计文档**（或仅有模块名的一次提及）。

| # | 模块 | 现状证据 |
| --- | --- | --- |
| 1 | **Data Infrastructure**（行情持久化、数据目录、回填、校验） | 只有 `DATA_SCHEMA.md` 的**表结构**，无任何实现设计。`ARCHITECTURE.md:319` 明写"No storage. SQLite/Parquet/DuckDB arrive with the milestones that need them" |
| 2 | **Feature Engine**（特征计算、特征存储、特征版本） | **全仓 0 命中**。`grep -rln "Feature Engine" docs/` 为空 |
| 3 | **Prediction Engine** | 全仓仅 `STRATEGY_ARCHITECTURE.md` 提及其**存在与独立性**，无任何设计。`grep -rln "PredictionEngine" docs/` 只 1 个文件 |
| 4 | **Research & Experiment**（实验管理、参数扫描、结果对比） | 仅 `TECH_SELECTION.md`、`REGIME_SPEC.md` 提及 `experiment` 词，无设计 |
| 5 | **Platform Orchestrator**（多进程编排、生命周期编排） | **全仓 0 命中**（`orchestrat` 无业务命中） |
| 6 | **Task Queue**（与 Event Bus 分离的任务队列） | **全仓 0 命中**。`ws/session.rs:1` 的 "outbound queue" 是连接内的发送缓冲，不是任务队列 |
| 7 | **Observability（指标）** | `metrics`/`prometheus`/`otel` **0 依赖、0 代码**。只有 `tracing` 日志与 `health` RPC |
| 8 | **Model / Dataset / Experiment 版本管理** | **无**。`docs/strategy/DATA_CONTRACTS.md` 的 6 张表覆盖 strategy/signal/regime/trade_intent/shadow，**不含 model 或 dataset** |
| 9 | **Deployment / Recovery（编排层）** | 单进程优雅关闭有；多进程部署、容器、编排、状态重建**无** |
| 10 | **Dashboard（业务界面）** | `web/src/App.tsx 275` 只有一个健康面板（组件表 + 帧列表 + 日志列表），无行情、无策略、无回测、无订单 |

### 6.1 关于 "Prediction Engine 与 Strategy Engine 保持独立" 这条顶层决策

顶层决策要求二者独立。**当前状态是：二者都不存在**，"独立"目前是一句没有约束力的意图。`STRATEGY_ARCHITECTURE.md` 之外没有任何一篇文档说明 Prediction Engine 的输入、输出、训练、推理、版本化。

这构成一个**规划缺口**，不是实现缺口——但它会影响 Strategy Engine 的接口设计：如果 Prediction 的输出契约没定，`Strategy Signal` 里"是否消费预测"这一项就无法定稿。

---

## 7. 关键架构缺陷

按严重度排序（S1 阻塞 / S2 重大 / S3 一般）。完整清单见 `TECHNICAL_DEBT_REGISTER.md`。

| # | 缺陷 | 严重度 | 证据 |
| --- | --- | --- | --- |
| **A-1** | **业务层完全空白，但 19 个模块的路线图已按"业务"排定** | **S1** | 全仓 0 交易域类型；`README.md:152-166` 的 M2–M7 计划假设业务模块会依次出现，但 M2 的 6 个 Phase 里没有一项是业务 |
| **A-2** | **Execution Engine 不存在，但被 .docs 指定为 "MT5 唯一执行所有者"** | **S1** | `STRATEGY_ARCHITECTURE.md:69` "Execution Engine is the sole owner of MT5"；代码 0 行 |
| **A-3** | **Risk Gateway 不存在，但被指定为"所有交易必须经过"的否决点** | **S1** | 8 份策略文档引用，无独立设计文档，无代码。`RISK_REJECTED=6` 在协议里有号，Rust `EngineError` 无对应变体 |
| **A-4** | **事件总线仅进程内，跨进程边界只有 Proposed 的 ADR** | **S2** | `engine-api/events.rs:81` `EventBus` 是具体类型（非 trait）；ADR-0008 `Status: Proposed`；`docs/M2_TECHNICAL_DEBT_AUDIT.md:147` 记为 D-04 S2/P0 |
| **A-5** | **无 TLS、无认证** | **S2** | `SECURITY.md:207-220` 自陈 5 项 gap；Cargo.toml 无 tls/auth 依赖；`:149` "Any local process can call the engine" |
| **A-6** | **无性能基线** | **S2** | 无 `benches/`、无 `criterion`、无任何基准数字。`ARCHITECTURE_DEBT_FOR_M3.md:66` 标注 "open and overdue" |
| **A-7** | **`TradeIntent` 与 `OrderIntent` 两个"意图"类型并存且未对齐** | **S2** | `docs/strategy/` 用 `TradeIntent`（组合器输出），`docs/backtest/` 用 `OrderIntent`（执行模型输入）。`strategy/README.md:71` 承认差异但未给转换契约 |
| **A-8** | **两份 Plugin Spec 并存，边界靠一张关系图约定** | **S3** | `docs/PLUGIN_SPEC.md`（平台级）与 `docs/strategy/PLUGIN_SPEC.md`（策略级），后者 §1 有"Relationship to the platform plugin spec"，但是**文档约定而非类型约束** |
| **A-9** | **`websocket.event_buffer` 被校验但从不被读** | **S3** | `config.rs` 有该字段且有校验；`ARCHITECTURE_DEBT_FOR_M3.md:328` D-21 |
| **A-10** | **协议版本 minor 在三端不一致** | **S3** | `python/quant_runtime/src/quant_runtime/client.py:39` minor=0；`models.py` 的 `ProtocolVersion` 默认 minor=1。行为正确但默认值是坑 |

---

## 8. 13 个特别检查项逐项结论

| # | 检查项 | 结论 | 证据 |
| --- | --- | --- | --- |
| 1 | **Event Bus 是否具备跨进程能力** | **否**。明确不具备，且不是疏忽而是记录在案的决定 | `events.rs:81-82` 具体类型 + `broadcast::Sender`；ADR-0008 Proposed；`ARCHITECTURE.md:113-117` |
| 2 | **Task Queue 与 Event Bus 是否明确分离** | **无 Task Queue**，因此不存在混用。但也没有"分离"这件事本身 | 全仓 `queue` 仅命中 `session.rs:1` 的发送缓冲注释 |
| 3 | **数据存储是否有统一规范** | **有规范，无实现**。规范质量好（表形状、分区、UTC+ULID、`synthetic` 列、迁移策略、保留策略全部钉死） | `DATA_SCHEMA.md` 284 行；`ARCHITECTURE.md:273` "The deferred items are all *implementation*" |
| 4 | **大型行情数据是否错误地通过事件总线传输** | **当前无法传输**（无行情）。但**设计上存在这个风险**：`MarketTick` 被定义为 WS 消息，若未来 tick 高频推入 `EventBus`（`BUS_CAPACITY=1024`），慢订阅者会 `Lagged` 丢数据 | `events.rs:8` 自述丢包行为；`events.proto:70` MarketTick 在 WS 通道 |
| 5 | **Prediction 与 Strategy 是否真正解耦** | **无意义**（二者都不存在）。解耦是**已声明未验证** | 见 §6.1 |
| 6 | **Trade Intent 是否与真实订单分离** | **设计上分离，实现上都不存在**。设计是对的：`TradeIntent` 明确不含 account/broker/credential 字段（`ACCEPTANCE.md:69` 甚至有一条结构测试要求） | `ACCEPTANCE.md:69`；`DATA_CONTRACTS.md §3` |
| 7 | **Risk Gateway 是否拥有最终否决权** | **设计上拥有，实现上不存在**。8 份文档一致声明，无代码 | 见 A-3 |
| 8 | **MT5 Adapter 是否独立于策略和预测模块** | **无 MT5 Adapter**。但**架构上已经预留**：`MarketTick.source` 是自由字符串、`ComponentHealth.component` 是自由字符串，无 MT5 类型泄漏 | `events.proto:79`；`test_models.py:90` 用 `"connector.mt5"` 作为自由字符串测试 |
| 9 | **Backtest 与 Live 是否共享数据契约和策略逻辑** | **设计上共享，实现上都不存在**。共享点已明确：策略插件 SDK 只吃 `Bar`（`strategy/PLUGIN_SPEC.md:239`），回测与实盘喂同一个 `Bar` | `strategy/PLUGIN_SPEC.md:239-264` |
| 10 | **是否具备完整决策链路追踪** | **部分具备**。基础设施有（`request_id` 贯穿 + `#[instrument]` span + 审计日志），但**没有业务链路可追**——因为无决策 | `context.rs:139`；`service.rs` 6 处 instrument |
| 11 | **是否具备 TLS、认证、授权、密钥管理** | **全部不具备**。TLS ✗、认证 ✗、授权 ✗、密钥管理 ✗。仅有日志脱敏与安全开关默认值 | `SECURITY.md:207-220` 自陈 |
| 12 | **是否具备异常恢复与状态重建** | **部分具备**。进程级优雅关闭 + kill -9 恢复 + epoch 判定 + journal 重放**已实现且有测试**；**状态重建**（交易状态）不存在 | `real_process.rs` 7 例；ADR-0007 |
| 13 | **是否存在未来数据泄漏风险** | **存在，且已被显式设计规避**。`Bar` 的 `synthetic` 强制标注、回测 worker 独立进程、`RunSpec` 可复现描述，都是为了防泄漏。但**无代码验证这些约束** | `events.proto:76-78`；`BACKTEST_DOMAIN_MODEL.md §3.6` |

补充一项（用户未列但审计中发现）：

| # | 检查项 | 结论 |
| --- | --- | --- |
| 14 | **模型 / 数据集 / 策略 / 实验 版本管理** | **完全缺失**。`DATA_CONTRACTS.md` 的 6 张表无 model/dataset 表；无 `ModelRegistry` 概念 |

---

## 9. 审计结论

### 9.1 当前平台能承载 Strategy Engine 吗

**分两层回答：**

- **架构层：能。** 依赖方向无环（`engine-server → engine-api → engine`，两个下层不依赖 tonic），协议单一来源，事件 Journal 的序号+epoch 语义可被策略信号直接复用，`HealthSnapshot.components` 的聚合形状**正好是"多进程上报健康"所需**——策略插件、MT5 Adapter、回测 worker 都可以作为 component 上报。M0/M1 的打底工作是有效的。
- **实现层：不能。** Strategy Engine 需要的 11 个接口、`TradeIntent`、`Risk Gateway`、`Bar` 数据供给、`Position` 投影、事件总线跨进程——**全部为 0**。按 `docs/strategy/IMPLEMENTATION_PLAN.md` 自身的划分，第一个阶段（Phase 2 领域模型）之前还有 M2 未完成。

### 9.2 是否具备进入正式开发的条件

**否。** 三个硬条件：

1. **M2 未完成**：TLS、鉴权、性能基线、跨进程事件总线决策（ADR-0008 仍 Proposed）、集成回归、验收报告——6 个 Phase 只完成 1 个。
2. **业务地基缺失**：Data Infrastructure 与 Feature Engine 完全无设计。策略要吃 `Bar`，Bar 从哪来、怎么存、怎么校验、怎么防未来数据泄漏——只有 `DATA_SCHEMA.md` 的表形状，没有实现设计。
3. **两条顶层决策没有落点**：Prediction Engine 与 Strategy Engine 的"独立"边界未定义；`TradeIntent` 与 `OrderIntent` 的转换契约未定义。

### 9.3 推荐的下一个动作

**不是写策略引擎**，而是按此顺序补齐地基（详见 `IMPLEMENTATION_ROADMAP.md`）：

```
M2 收尾（TLS/鉴权/性能/总线 ADR/回归/验收）
  → Data Infrastructure 设计 + Bar 供给最小闭环
  → Feature Engine 设计
  → Strategy Engine Phase 2（领域模型，纯类型无逻辑）
```

理由：`docs/strategy/` 已经把这批设计**想到了策略组合器、Shadow Mode、Regime 识别**这个深度，但它脚下的 Bar 数据层和特征层是空的。继续往上堆设计会放大返工面——这是本审计最需要说清的一点。

---

## 10. 本文件的范围声明

- 本文件是**审计结论**，不是验收。M2 未验收，M1 之后无代码变更。
- 文中"已实现"仅指**代码存在且当前测试通过**，不代表生产就绪。
- 文中所有行号基于 `master @ 3403005`。
- 本审计未运行交易、未连接 MT5、未安装依赖、未修改任何文件。

关联文档：

- [MODULE_STATUS_MATRIX.md](MODULE_STATUS_MATRIX.md) — 18 个模块 × 8 项检查的完整矩阵
- [DEPENDENCY_MATRIX.md](DEPENDENCY_MATRIX.md) — 模块依赖关系与依赖图
- [ARCHITECTURE_GAP_REPORT.md](ARCHITECTURE_GAP_REPORT.md) — 差距与冲突详述
- [TECHNICAL_DEBT_REGISTER.md](TECHNICAL_DEBT_REGISTER.md) — P0/P1/P2 技术债登记
- [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) — 推荐建设顺序
- [ACCEPTANCE_MASTER_PLAN.md](ACCEPTANCE_MASTER_PLAN.md) — 每阶段验收条件
