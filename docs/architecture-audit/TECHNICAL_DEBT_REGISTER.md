# Quant Platform — 技术债登记册

- 审计日期：2026-12-08
- 基线：`master @ 3403005`
- 性质：只读审计（本文件是登记，不是修复）
- 合并来源：`docs/M2_TECHNICAL_DEBT_AUDIT.md`（D-01~D-12）、`docs/ARCHITECTURE_DEBT_FOR_M3.md`（D-13~D-21）、本次全平台审计新增（DEBT-*）

---

## 0. 编号与去重规则

| 前缀 | 来源 | 说明 |
| --- | --- | --- |
| `D-01` … `D-21` | M2 Phase1 / Phase2 审计 | **沿用原编号，不重编号**，避免与既有文档冲突 |
| `DEBT-*` | 本次全平台审计 | 新发现项 |

**不重复登记**：本次审计发现的与 D-01~D-21 相同的项，只写"合并说明"，不再给新编号。

### 严重度

| 级别 | 含义 | 处理期限 |
| --- | --- | --- |
| **P0** | 阻塞当前阶段验收，或安全-critical | 当前阶段内必须解决 |
| **P1** | 阻塞下一阶段开工 | 进入下一阶段前解决 |
| **P2** | 会造成可预见返工或维护成本 | 排期解决 |
| **P3** | 文档/整洁性问题 | 随手下修 |

---

## 1. P0 技术债（阻塞级）

### D-01【P0 / S2】两个 listener 都没有 TLS

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine-server/src/server.rs`（gRPC）、`crates/engine-server/src/ws/mod.rs`（WS） |
| 证据 | `Cargo.toml` 无 `rustls`/`tls` 依赖；`SECURITY.md:207-215` 自陈 "No TLS — Traffic is loopback-only; a remote bind needs a proxy" |
| 影响 | 引擎一旦绑定非 loopback 地址即为明文传输。MT5 Adapter（M3）若在同机但跨用户上下文，或未来远程部署，直接暴露 |
| M2 要求 | M2 Phase 2 交付项，**未开始** |
| 修复要点 | 单一 `serve_on` 接受已包好 TLS acceptor 的 listener，明文路径是同一份代码的 pass-through（`M2_TECHNICAL_DEBT_AUDIT.md:291` R-2） |
| 风险 | R-2：若 TLS 加在 adapter 之下，明文与加密路径分叉，未测的那条会腐坏 |

---

### D-02【P0 / S2】无服务认证与授权

| 项 | 内容 |
| --- | --- |
| 位置 | 所有 RPC + WS 握手 |
| 证据 | `SECURITY.md:208` "No authentication — Any local process can call the engine"；`security` 无 auth 中间件 |
| 现状 | `redact.rs` 的 `AUTH_SCHEMES` 是**日志脱敏**，不是认证 |
| 影响 | 本机任意进程可调用任何 RPC。`ping` 是唯一不过鉴权门的 RPC（`grpc/service.rs`），其余都走 `authorize_context` 但**第二参数为 `None`**——即凭据位已存在、尚未实现 |
| M2 要求 | 未开始。`LEAN_INTEGRATION_PREREQUISITES.md` 记其为 **A2 的 blocker** |
| 修复要点 | 单一共享门，非逐方法代码；并加一个**枚举所有 RPC 并断言无凭据即拒绝**的测试（R-1） |
| 备注 | 这是"业务执行前置条件"的典型：`ARCHITECTURE` 层已有位置（`authorize_context(ctx, None, deadline)`），只缺实现 |

---

### C-1【P0 / S1】`EngineEvent` 封闭 enum 阻断跨进程总线

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine-api/src/events.rs:29` |
| 证据 | 3 变体封闭 enum，无 `#[non_exhaustive]`；`engine-api` 无 serde/protobuf；`EventBus` 是具体类型 |
| 关联 | D-04（同一问题的另一面：总线无跨进程能力）、D-14（`EngineEvent` 无边界表示） |
| 影响 | ADR-0008 的 trait 抽象若暴露此 enum，跨进程实现无法扩展新变体 |
| 修复要点 | 见 `ARCHITECTURE_GAP_REPORT.md §C-1` 的三种解法；建议方案 1（`#[non_exhaustive]` + 独立可序列化 `BusMessage`） |
| 阻塞 | **M2 的 D-04 决策因此无法落地** |

> 说明：C-1 与 D-04 是同一问题的两个层面。**D-04 是"跨进程总线没有"，C-1 是"就算想做也做不了"**。修复顺序：先 C-1（类型设计），再 D-04（实现）。

---

### C-3【P0 / S1】`TradeIntent` 有设计无 wire 类型

| 项 | 内容 |
| --- | --- |
| 位置 | `docs/strategy/DATA_CONTRACTS.md §3` 描述了 `quant.v1.strategy` 包；`proto/quant/v1/` 无此文件 |
| 证据 | `ls proto/quant/v1/` → `common.proto`、`events.proto`、`system.proto` |
| 影响 | 策略输出无法离开进程；Strategy Engine 的第一块砖缺失 |
| 修复要点 | 加 `strategy.proto`，**只加协议不加实现**（与 M0"先定形状"一致）；同时更新 Rust/Python 两个硬编码生成清单（见 DEBT-BUILD-01） |
| 联动 | C-4（TradeIntent↔OrderIntent 转换）、D-18（Order intent / broker order / fill 三者混淆） |

---

## 2. P1 技术债（阻塞下一阶段）

### D-03【P1 / S2】无性能基线

| 项 | 内容 |
| --- | --- |
| 证据 | 无 `benches/` 目录；`Cargo.toml` 无 `criterion`；全仓无任何延迟/吞吐数字 |
| 影响 | 无法证明任何优化有效；`ARCHITECTURE_DEBT_FOR_M3.md:66` 标注 "open and **overdue**" |
| 修复要点 | 只**测量**不改生产代码（R-3）；基线指标至少覆盖：unary 延迟 p50/p99、server streaming 帧间隔、WS 往返、journal 重放开销 |
| 备注 | 与"无指标"（D-03 同源但不同物：基线是基准数字，指标是运行时观测）互为补充 |

---

### D-04【P1 / S2】事件总线仅进程内

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine-api/src/events.rs:81-82` |
| 证据 | `EventBus{broadcast::Sender<EngineEvent>}`，`BUS_CAPACITY=1024`（`:25`）；`M2_TECHNICAL_DEBT_AUDIT.md:147` 记为本阶段最重要的决定 |
| 决策状态 | ADR-0008 **Proposed**，决策内容为"保持进程内 + trait 抽象 + 跨进程 opt-in" |
| 影响 | 行情、订单状态、策略信号、回测进度四条实时链路全部无法跨进程 |
| 风险 | R-4（抽象暴露 transport 概念变成新耦合）、R-5（跨进程使本地部署变重） |
| 备注 | 与 C-1 联动：C-1 不解决，D-04 无法实现 |

---

### B-3【P1 / S2】Risk Gateway 无设计文档

| 项 | 内容 |
| --- | --- |
| 证据 | 8 份策略文档引用 Risk Gateway，**无 `RISK_GATEWAY_SPEC.md`**；`IRiskAnalyzer` 仅在 `STRATEGY_API.md` 出现 |
| 影响 | "所有交易必须经过 Risk Gateway"这条铁律**无实体**。当前只靠"没有下单 API"来保证——一旦加订单 API 即失效 |
| 修复要点 | 补 `RISK_GATEWAY_SPEC.md`：接口签名、否决规则、限额模型、审计格式、与 `RISK_REJECTED=6` 的映射 |
| 优先级理由 | **安全-critical 且是策略链路唯一否决点**。虽非"当前阶段验收"项，但风险高于任何业务模块 |
| 关联 | C-2（错误码 6 有号无码）、C-4（Intent 转换） |

---

### C-4【P1 / S2】`TradeIntent` 与 `OrderIntent` 无转换契约

| 项 | 内容 |
| --- | --- |
| 位置 | `strategy/COMPOSER_SPEC.md:367`（TradeIntent）vs `backtest/BACKTEST_DOMAIN_MODEL.md:3.1`（OrderIntent） |
| 证据 | `strategy/README.md:71` 承认差异："`TradeIntent` — what the platform should hold; `OrderIntent` — what to send" |
| 影响 | Strategy→Execution 链路缺一层翻译（目标仓位→具体指令，含拆单/价格类型/滑点容忍）。**这是真实断点** |
| 修复要点 | 补 `INTENT_TRANSLATION_SPEC.md`（或并入 `POSITION_SPEC.md`） |

---

### C-5【P1 / S2】两套数据库表定义无交叉校验

| 项 | 内容 |
| --- | --- |
| 位置 | `docs/DATA_SCHEMA.md §2`（7 表）vs `docs/strategy/DATA_CONTRACTS.md §6`（6 表，自称 additive） |
| 证据 | 两份文档各有独立 Migration policy（`DATA_SCHEMA.md §5` vs `DATA_CONTRACTS.md §8`），**互不引用** |
| 影响 | 首次建库才暴露冲突，届时已有数据 |
| 修复要点 | Data Infrastructure 落地前做 schema 合并评审，产出权威 DDL |

---

### DEBT-DATA-01【P1 / S1】Data Infrastructure 只有表形状，无实现设计

| 项 | 内容 |
| --- | --- |
| 证据 | 无存储依赖（`sqlite/rusqlite/parquet/duckdb/arrow/polars` 0 命中）；`DATA_SCHEMA.md` 284 行只定义形状 |
| 影响 | **Strategy Engine 的第一道硬墙**：策略吃 Bar，Bar 无来源 |
| 与 D-08 区别 | D-08 是"没有持久化"（决策层面的延期）；DEBT-DATA-01 是"没有实现设计"（连怎么做都没定） |
| 修复要点 | 需补：写入路径、读取路径、Bar 对齐规则、数据版本、校验与回填、与 `RunSpec` 的引用关系 |

---

### DEBT-FEAT-01【P1 / S1】Feature Engine 完全空白

| 项 | 内容 |
| --- | --- |
| 证据 | 全仓 `grep "Feature Engine"` 为空；无特征计算代码、无特征存储设计 |
| 影响 | 三重后果：①Regime 识别的输入缺失 ②策略信号的特征缺失 ③**回测与实盘的特征漂移风险**（最大隐患） |
| 修复要点 | 需补设计：特征定义、计算图、存储、版本化、时点正确性（point-in-time）、回测/实盘一致性验证 |
| 关联 | R-6（Regime 特征 vs Feature Engine 潜在重复） |

---

### DEBT-BUILD-01【P1 / S2】三端 proto 生成链不一致

| 项 | 内容 |
| --- | --- |
| 位置 | Rust `crates/proto-gen/src/lib.rs`（手写 `pub mod`）；Python `scripts/gen_proto.py` 的 `PROTO_FILES` 三元素列表；Web `web/scripts/gen-proto.mjs`（自动扫描） |
| 证据 | 见 `DEPENDENCY_MATRIX.md §2.3` |
| 影响 | 加新 proto 文件时，Rust 与 Python **必须记得手改清单**，否则静默不一致（Rust 有、Python 没有） |
| 触发条件 | C-3 落地时立即触发 |
| 修复要点 | 统一为扫描式生成；或在 build script 中校验"proto 目录文件集 == 生成清单"并让其失败 |

---

### DEBT-ORCH-01【P1 / S2】无 Platform Orchestrator，多进程无法被编排

| 项 | 内容 |
| --- | --- |
| 证据 | `orchestrat` 在代码 0 命中；ADR-0010 定义 backtest worker 独立进程、`PLUGIN_SPEC.md` 定义单插件生命周期，**但无多进程编排** |
| 影响 | 回测 worker、策略插件、MT5 adapter 三类进程的启动顺序、依赖、故障传播、重启风暴抑制无设计 |
| 关联 | R-2 的重复风险：Plugin Manager（M5）与 Orchestrator 边界未定 |
| 修复要点 | 明确"Plugin Supervisor 管单插件，Orchestrator 管进程图"的分工 |

---

### C-2【P1 / S2】`RISK_REJECTED=6` 有号无码

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine-server/src/grpc/status.rs` 映射缺 6；`EngineError` 无 `RiskRejected` 变体 |
| 证据 | 现有映射：`1,2,3,4,5,7,8` |
| 影响 | Risk Gateway 建成时拒绝请求无处映射 |
| 修复要点 | 加 `EngineError::RiskRejected{reason}` + 映射；**但必须与 Risk Gateway 语义一起定**——业务上拒绝需携带原因（哪条限额/规则） |

---

## 3. P2 技术债（返工风险与维护成本）

### D-05【P2 / S3】Journal 环形容量是编译期常量

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine-server/src/ws/hub.rs:21` `DEFAULT_JOURNAL_CAPACITY` |
| 证据 | `websocket.event_buffer` 配置字段存在但**从不被读**（D-21） |
| 影响 | 无法按部署调整重放窗口 |
| 修复要点 | 从配置注入；同时修复 D-21 |

---

### D-06【P2 / S3】`version_to_proto` 丢弃 `git_sha` 与 `build_time`

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine-server/src/conversion.rs` |
| 影响 | 客户端无法精确识别构建版本，问题定位困难 |
| 修复要点 | 补字段映射；或明确声明这两个字段不在 wire 上 |

---

### D-07【P2 / S3】协议版本只作响应字段，未参与协商决策

| 项 | 内容 |
| --- | --- |
| 证据 | `protocol_compat.rs` 9 例覆盖协商，但服务端不因版本拒绝业务调用 |
| 影响 | 客户端版本不兼容时**能握手成功但业务行为未定义** |
| 关联 | D-19（WS 握手只强制 major） |
| 修复要点 | 明确：不满足业务执行前置条件时用哪个 gRPC 状态码（这正是用户任务书"协议兼容性"要求的结构化版本协商） |

---

### D-08【P2 / S3】无任何持久化

| 项 | 内容 |
| --- | --- |
| 证据 | `events.rs` 注释 "M0 has no durable store"；`ARCHITECTURE.md:319` 明确延期 |
| 决策性质 | **业务决策，已 re-confirm**，不是疏忽 |
| 影响 | 重启后事件不重放、状态不恢复 |
| 与 DEBT-DATA-01 | D-08 是"不做"；DEBT-DATA-01 是"连设计都没有"。两者独立 |

---

### D-09【P2 / S2】Python runtime 无进程模型

| 项 | 内容 |
| --- | --- |
| 证据 | `python/quant_runtime/` 只有 `__main__.py` 的 check/version/stream 三个 CLI 子命令；无 server |
| 影响 | **MT5 Adapter 无法落地**（必须以常驻 server 形态主动推行情） |
| 关联 | B-4（MT5 Adapter 被 Execution 阻塞，同时被 Python 无 server 阻塞） |
| 修复要点 | 定 Python 的 server 骨架（gRPC server？还是 stdio worker？） |

---

### D-10【P2 / S3】Web ESLint 规则集刻意最小

| 项 | 内容 |
| --- | --- |
| 状态 | **accepted**（已接受，非待修） |
| 影响 | 无 lint 强制的一致性；随代码增长风险上升 |
| 备注 | 建议在业务界面出现前收紧 |

---

### D-11【P2 / S3】teardown 路径吞错

| 项 | 内容 |
| --- | --- |
| 影响 | 关闭阶段真实错误被忽略，故障排查困难 |
| 修复要点 | 区分"关闭时预期失败"与"意外失败"，后者应记 warn |

---

### D-12【P2 / S3】`real_process` 套件存在端口占用竞态

| 项 | 内容 |
| --- | --- |
| 影响 | CI 偶发失败，降低对测试的信任 |
| 备注 | 这是**唯一一个"测试自身有缺陷"**的债项，其他都是产品代码 |

---

### D-13【P2 / S2】落后的 pump 让重连客户端误以为"已是最新"

| 项 | 内容 |
| --- | --- |
| 影响 | 数据静默丢失，客户端不知情 |
| 关联 | 与 §4 特别检查项 4（大行情误走事件总线）同源 |

---

### D-14【P2 / S2】`EngineEvent` 是封闭 enum，无边界表示

| 项 | 内容 |
| --- | --- |
| 关联 | **与 C-1 是同一个问题的不同描述**。C-1 从"跨进程是否可行"角度，D-14 从"类型是否可序列化"角度 |
| 处理 | 合并修复：加 `#[non_exhaustive]` + 引入 `BusMessage` |

---

### D-15【P2 / S3】无注入式时钟

| 项 | 内容 |
| --- | --- |
| 证据 | 代码用 `time::OffsetDateTime::now_utc()`；ADR-0012 **Proposed** |
| 影响 | 回测可复现性无保障（`RunSpec` 要求完整可复现） |
| 关联 | T-3 |

---

### D-16【P2 / S3】生命周期事件无 component identity

| 项 | 内容 |
| --- | --- |
| 影响 | 多组件场景无法区分"谁启动了" |
| 关联 | C-7（词汇漂移），L-1 |

---

### D-17【P2 / S3】只有推送 listener 能独立停止

| 项 | 内容 |
| --- | --- |
| 影响 | gRPC listener 与 WS listener 生命周期耦合，无法只重启一个 |
| 关联 | 与 Orchestrator 需求相关 |

---

### D-18【P2 / S1】Order intent / broker order / fill 三者在 wire 上混淆

| 项 | 内容 |
| --- | --- |
| 证据 | `events.proto` 的 `OrderStatus` 一个类型承担多义 |
| 影响 | 未来接入真实订单时，无法区分"策略意图""券商确认""实际成交" |
| 关联 | **C-4 的根源**。`BACKTEST_DOMAIN_MODEL.md` 五层模型正是为解决此问题而设计，但 wire 层未跟上 |

---

### D-19【P2 / S3】WS 握手只强制 protocol major

| 项 | 内容 |
| --- | --- |
| 影响 | minor 不兼容时握手仍成功 |
| 关联 | D-07 |

---

### D-20【P2 / S3】`HealthProbe` 只有一个实现

| 项 | 内容 |
| --- | --- |
| 证据 | 仅 `CoreOnlyProbe` |
| 影响 | 抽象未被验证；多进程上报时可能发现接口不足 |
| 备注 | `HealthSnapshot.components` 的形状**是对的**（BTreeMap<String, ComponentReport>），问题只是未被真实使用 |

---

### D-21【P2 / S3】`websocket.event_buffer` 被校验但从不读

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine/src/config.rs` 字段 + 校验 |
| 关联 | D-05（同一常量的可配置化） |
| 修复 | 与 D-05 一并修 |

---

### DEBT-PROTO-01【P2 / S3】协议 minor 三端默认值不一致

| 项 | 内容 |
| --- | --- |
| 位置 | `python/quant_runtime/src/quant_runtime/client.py:39` minor=0；`models.py` 的 `ProtocolVersion` 默认 minor=1 |
| 影响 | 行为正确（显式传值），但默认值会误导 |
| 修复 | 统一默认值或明确"默认值不可依赖" |

---

### DEBT-UI-01【P2 / S2】前端只有健康面板，无业务界面

| 项 | 内容 |
| --- | --- |
| 证据 | `web/src/App.tsx 275`：单页无路由，只有组件表/帧列表/日志列表 |
| 正面 | 传输层（`pushChannel.ts 498` + `grpcWeb.ts 288` + `retry.ts 71`）质量高，可复用 |
| 风险 | 498 行推送逻辑**尚无业务事件验证过 shape**；未来行情推送可能要求改动 |
| 修复 | 等 Data Infrastructure 有真实 Bar 后再验证，不急于重写 |

---

### DEBT-OBS-01【P2 / S2】无运行时指标

| 项 | 内容 |
| --- | --- |
| 证据 | `metrics`/`prometheus`/`otel` 0 依赖 0 代码；无 `/metrics` 端点 |
| 影响 | 只能看日志，无法看延迟分布、队列深度、错误率 |
| 与 D-03 区别 | D-03 是"没有基准数字"，DEBT-OBS-01 是"没有运行时观测" |
| 修复 | 至少在 Risk Gateway / Execution 之前补上延迟与错误率指标 |

---

## 4. P3 技术债（文档与整洁性）

### DEBT-DOC-01【P3】`engine/src/lib.rs` 的分层图画错

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine/src/lib.rs` 模块文档 |
| 证据 | 图画的是 `engine-server → engine → proto`，但 `engine` 的 `Cargo.toml` **不依赖** `proto`，`engine/src/` 无任何 prost 类型 |
| 实际 | `engine-server → engine-api → engine` 与 `engine-server → proto` 两条独立支路 |
| 影响 | 会误导新人以为领域层可直接用 wire 类型 |
| 修复 | 改图，3 行 |

---

### DEBT-DOC-02【P3】生命周期词汇注释与实现不一致

| 项 | 内容 |
| --- | --- |
| 位置 | `crates/engine-api/src/events.rs:61` 注释 `starting\|ready\|stopping`；`crates/engine-server/src/main.rs` 实发 `starting\|running\|stopping\|stopped` |
| 关联 | C-7、D-16 |
| 修复 | 改为枚举常量 + 修正注释 |

---

### DEBT-DOC-03【P3】`docs/strategy/` 的两条设计假设未标注为"待验证"

| 项 | 内容 |
| --- | --- |
| 证据 | `STRATEGY_API.md:400` 写 `IExecutionModel::execute(intent: OrderIntent, book: BookState, cfg: ExecutionConfig) -> ExecutionDecision`——这些类型全不存在 |
| 影响 | 读者可能误以为接口已定稿 |
| 修复 | 在 `strategy/README.md` 顶部加一段"本目录所有接口均为草案，零实现代码" |

---

## 5. 债项汇总

### 5.1 按严重度

| 级别 | 登记数 | 其中已接受/已合并 | **实际待修** | 编号 |
| --- | ---: | ---: | ---: | --- |
| **P0** | 4 | 0 | **4** | D-01, D-02, C-1, C-3 |
| **P1** | 10 | 0 | **10** | D-03, D-04, B-3, C-2, C-4, C-5, DEBT-DATA-01, DEBT-FEAT-01, DEBT-BUILD-01, DEBT-ORCH-01 |
| **P2** | 20 | 2 | **18** | D-05…D-21（17 项）+ DEBT-PROTO-01, DEBT-UI-01, DEBT-OBS-01 |
| **P3** | 3 | 0 | **3** | DEBT-DOC-01, DEBT-DOC-02, DEBT-DOC-03 |
| **合计** | **37** | **2** | **35** | — |

> **P2 的 2 项"已接受/已合并"**：
> - `D-10`（Web ESLint 规则集）状态为 **accepted**——这是刻意选择，不待修。
> - `D-14`（封闭 enum 无边界表示）与 `C-1` 是**同一缺陷的两个视角**，修复动作合并到 C-1 一次完成，不单独计一次工。
>
> 其余 18 项 P2 均为实际待修。**总数 37 是登记条目数，35 是待修条目数**；引用时请明确用哪一个，不要互相替代。

### 5.2 按"是否阻塞 M2 验收"

| 类别 | 债项 |
| --- | --- |
| **M2 验收必须解决** | D-01（TLS）、D-02（认证）、D-03（性能基线）、D-04（总线 ADR 定稿）、C-1（总线类型设计） |
| **M2 之后、下一阶段前** | B-3（Risk Gateway 规格）、C-2、C-3、C-4、C-5、DEBT-DATA-01、DEBT-FEAT-01、DEBT-BUILD-01 |
| **可排期** | 其余 P2/P3 |

### 5.3 债项与用户 13 项特别检查的对应

| 检查项 | 对应债项 |
| --- | --- |
| Event Bus 跨进程能力 | D-04, C-1, D-14 |
| Task Queue 与 Event Bus 分离 | （无 Task Queue，故无债项，见完整性审计 §8） |
| 数据存储统一规范 | C-5, DEBT-DATA-01 |
| 大行情误走事件总线 | D-13, D-18 |
| Prediction 与 Strategy 解耦 | （二者皆无，见完整性审计 §6.1） |
| Trade Intent 与真实订单分离 | C-3, C-4, D-18 |
| Risk Gateway 最终否决权 | B-3, C-2 |
| MT5 Adapter 独立性 | D-09, B-4 |
| Backtest 与 Live 共享契约 | C-4, D-18, DEBT-FEAT-01 |
| 决策链路追踪 | D-06, D-16, D-07 |
| TLS / 认证 / 授权 / 密钥 | D-01, D-02 |
| 异常恢复与状态重建 | D-08, D-17 |
| 未来数据泄漏风险 | DEBT-FEAT-01（特征时点正确性）、D-15（时钟） |
| 模型/数据集/策略/实验版本管理 | （完全缺失，无债项，见完整性审计 §6 第 8 项） |

---

## 6. 本文件声明

- 本文件是**登记**，不是修复计划。修复排期见 [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md)。
- D-01~D-21 的编号与描述沿用既有文档，未重新表述其内容，只补充"当前状态"与"关联"。
- 本次审计**未修改任何代码**，所有债项均处于登记时的状态。
- 严重度判定以"是否阻塞阶段验收或安全"为准，不以"代码量"为准。

---

## 7. 关联文档

- [PLATFORM_COMPLETENESS_AUDIT.md](PLATFORM_COMPLETENESS_AUDIT.md)
- [MODULE_STATUS_MATRIX.md](MODULE_STATUS_MATRIX.md)
- [DEPENDENCY_MATRIX.md](DEPENDENCY_MATRIX.md)
- [ARCHITECTURE_GAP_REPORT.md](ARCHITECTURE_GAP_REPORT.md)
- [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md)
- [ACCEPTANCE_MASTER_PLAN.md](ACCEPTANCE_MASTER_PLAN.md)
- 原始来源：`docs/M2_TECHNICAL_DEBT_AUDIT.md`、`docs/ARCHITECTURE_DEBT_FOR_M3.md`
