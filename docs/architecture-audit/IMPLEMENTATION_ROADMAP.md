# Quant Platform — 实施路线图

- 审计日期：2026-12-08
- 基线：`master @ 3403005`
- 性质：只读审计产出的**建议**，不是排期承诺，不含工时估算
- 前置：本路线图假设 M2 的 P0 项（D-01/D-02/C-1）按预期完成

---

## 0. 排序原则

路线图不是按"模块重要性"排的，是按**四道约束**依次穿过后的唯一可行顺序：

| 约束 | 含义 | 后果 |
| --- | --- | --- |
| **C1 数据先于策略** | 策略吃 Bar，Bar 无来源时策略只能读假数据 | Data Infrastructure 必须早于 Strategy Engine |
| **C2 特征先于识别** | Regime 识别与信号生成都吃特征 | Feature Engine 必须早于 Market Regime |
| **C3 否决先于执行** | "所有交易必须经过 Risk Gateway" | Risk Gateway 必须早于任何下单路径 |
| **C4 协议先于实现** | 三端生成链不一致，后加 proto 会漏 | 新增 wire 类型必须先修生成链（DEBT-BUILD-01） |

> 违反任一条的代价：C1 → 造临时数据源再返工；C2 → 两套特征实现漂移；C3 → 加了下单 API 后才补风控，中间窗口期无保护；C4 → Rust 有类型、Python 静默缺失。

---

## 1. 依赖拓扑（10 层）

从 [DEPENDENCY_MATRIX.md §6](DEPENDENCY_MATRIX.md) 的拓扑排序得出。**同层可并行，跨层严格串行**。

| 层 | 模块 | 当前状态 |
| ---: | --- | --- |
| **L0** | Platform Core（协议 / 配置 / 错误 / 版本 / 事件类型 / 上下文） | IMPLEMENTED |
| **L0** | 传输层（gRPC-Web + WebSocket） | IMPLEMENTED |
| **L1** | Security（TLS / 认证 / 授权 / 密钥） | MISSING |
| **L1** | Observability（指标 / 追踪 / 审计） | PARTIAL（日志/追踪有，指标无） |
| **L2** | Data Infrastructure（存储 / Bar / 数据契约） | DESIGNED（仅形状） |
| **L3** | Task Queue / Job Scheduler | MISSING |
| **L3** | Plugin Infrastructure | DESIGNED |
| **L4** | Feature Engine | MISSING |
| **L5** | Market Regime | DESIGNED |
| **L5** | Backtest Engine | DESIGNED |
| **L6** | Prediction Engine | MISSING |
| **L6** | Strategy Engine | DESIGNED |
| **L7** | Risk Management | DESIGNED（仅被引用） |
| **L8** | Execution Engine | MISSING |
| **L8** | MT5 Adapter | MISSING |
| **L9** | Research & Experiment | MISSING |
| **L9** | Platform Orchestrator | MISSING |
| **L9** | Frontend / Dashboard | PARTIAL |

**关键推论**：`L6 Strategy Engine` 前面压着 **L1 Security、L2 Data、L4 Feature、L5 Regime、L5 Backtest** 五层。这就是为什么 `docs/strategy/` 的 11 份文档（4154 行）无法直接开工——**它们描述的是 L6 的模块，而 L2/L4 还是空的**。

---

## 2. 阶段划分

### M2（当前）：架构稳定化

**范围**：只做 P0 债项，**不碰业务模块**。

| 序 | 任务 | 交付 | 闭环债项 |
| ---: | --- | --- | --- |
| 1 | TLS 双 listener | `serve_on` 单一实现 + 明文 pass-through | D-01 |
| 2 | 认证与授权 | 单一共享门 + "枚举所有 RPC 断言无凭据即拒绝"的测试 | D-02 |
| 3 | 事件总线类型设计 | `#[non_exhaustive]` + `BusMessage` 边界类型 | C-1, D-14 |
| 4 | ADR-0008 定稿 | 从 Proposed → Accepted 或 Rejected | D-04 |
| 5 | 性能基线 | `benches/` + 数字落盘 | D-03 |
| 6 | 集成回归 + 验收报告 | `docs/M2_ACCEPTANCE.md` | — |

**出口条件**：5 项 P0 全部关闭，CI 全绿，验收报告结论为"通过"。

**明确不做**：任何业务模块、任何存储、任何 LEAN 接入、任何交易路径。

---

### M3：数据与可观测地基

**主题**：**让策略有真实数据可吃，且过程可观测。**

这是整个路线图里最关键的一次顺序决策：**先数据、后策略**。

| 序 | 任务 | 前置 | 交付 |
| ---: | --- | --- | --- |
| 1 | DEBT-BUILD-01：统一 proto 生成链 | M2 | 扫描式生成 + 文件集校验 |
| 2 | C-5：两套 schema 合并评审 | — | 权威 DDL（单一份） |
| 3 | Data Infrastructure 实现 | 1, 2 | SQLite 元数据 + Parquet Bar 存储 + 读取路径 |
| 4 | DEBT-OBS-01：运行时指标 | M2 | `/metrics` 或等价 + 延迟/队列/错误率 |
| 5 | D-05/D-21：journal 容量可配 | — | 配置生效 |
| 6 | D-13：落后 pump 显式告知 | — | 客户端能感知缺口 |
| 7 | D-15：注入式时钟 | — | ADR-0012 落地 |

**出口条件**：能从 Parquet 读出 Bar，并能证明读出的 Bar 与写入的一致（round-trip 测试）；指标端点可抓取。

**为什么存储排在这里而不是 M6**：见 §4 "被推迟的三项"。

---

### M4：策略引擎底座（无信号，无交易）

**主题**：**让策略能注册、能配置、能输出 Trade Intent，但还不能下单。**

| 序 | 任务 | 前置 | 交付 |
| ---: | --- | --- | --- |
| 1 | C-3：`strategy.proto` | M3-1 | `TradeIntent` 等 wire 类型 |
| 2 | 策略 Registry + 生命周期 | M3 | 注册/发现/启停 |
| 3 | 策略 SDK（只吃 Bar） | M3-3 | Python/Rust 两侧 |
| 4 | C-4：Intent 转换契约 | 1 | `TradeIntent` → `OrderIntent` 规格 |
| 5 | D-16：生命周期 component identity | — | 多策略可区分 |
| 6 | 策略级审计格式 | M2-2 | 谁在何时产出什么 Intent |

**出口条件**：一个示例策略能注册、吃到真实 Bar、产出 `TradeIntent`，且**全链路无下单能力**。

**明确不做**：不做组合（Composer）、不做 Regime、不做 Shadow。这些依赖 L5，此处只做底座。

---

### M5：特征与市场状态

**主题**：**让"现在是什么市场"这个问题有答案。**

| 序 | 任务 | 前置 | 交付 |
| ---: | --- | --- | --- |
| 1 | Feature Engine 设计定稿 | M3 | 特征定义/计算图/存储/版本 |
| 2 | Feature Engine 实现 | 1 | 计算 + 缓存 + 时点正确性 |
| 3 | R-6 边界裁定：Regime 特征 vs Feature Engine | 2 | 明确谁算特征 |
| 4 | Market Regime（Rule-based） | 2, 3 | 规则引擎 + 输出 |
| 5 | Regime 持久化 | 4 | `regime_observation` 表落地 |

**出口条件**：特征可复算（同样输入同样输出）；Regime 输出可回溯（能回答"上周三几点是什么状态"）。

**ML 部分留到 M7**：Rule-based 先上，因为 ML 需要训练数据管道和版本管理，两者都还没有。

---

### M6：回测引擎

**主题**：**让策略能在历史上跑，且成交逻辑可审计。**

| 序 | 任务 | 前置 | 交付 |
| ---: | --- | --- | --- |
| 1 | 五层模型落地（Order/Execution/Fill/Account/Position） | M3, M4 | 领域模型 + 不变量测试 |
| 2 | `IExecutionModel` 等 6 个接口实现 | 1 | 与 `strategy/STRATEGY_API.md:400` 对齐 |
| 3 | Bar 歧义三模式 | M3 | Conservative（唯一可准入）/ Optimistic / Ambiguous |
| 4 | 向量化回测 | 2, 3 | 快速路径 |
| 5 | 事件驱动回测 | 4 | 精确路径 |
| 6 | 八类压力场景 | 5 | `IStressScenario` |
| 7 | 尾部风险 | 6 | `ITailRiskModel` |
| 8 | D-18：wire 层区分 intent/order/fill | 1 | 协议修正 |

**出口条件**：同一策略、同一数据、同一配置，两次回测结果逐字节一致（`RunSpec` 可复现要求）。

**为什么回测在策略之后**：回测要跑策略。反过来会让策略为了适配回测而变形。**Backtest 持有 Strategy 接口，Strategy 不知道 Backtest 存在**——这是 `DEPENDENCY_MATRIX.md §5` 里唯一潜在环的解法。

---

### M7：风控与执行（MT5 只读）

**主题**：**第一次碰真实账户，但只能看不能动。**

| 序 | 任务 | 前置 | 交付 |
| ---: | --- | --- | --- |
| 1 | B-3：`RISK_GATEWAY_SPEC.md` | M4 | 接口/规则/限额/审计格式 |
| 2 | C-2：`RISK_REJECTED=6` 落地 | 1 | 错误码 + 拒绝原因 |
| 3 | Risk Gateway 实现 | 2 | **唯一否决点** |
| 4 | D-09：Python 进程模型 | M3 | 常驻 server 骨架 |
| 5 | MT5 Adapter（只读） | 4, M2-2 | 行情订阅 + 账户读取，**无下单** |
| 6 | Execution Engine 骨架 | 3, 5 | 只做 intent→order 翻译，**不发送** |
| 7 | MT5 Adapter 行情接入总线 | 5 | MARKET 通道首次有真实事件 |

**出口条件**：能看到真实 MT5 行情与账户余额；能对一条 Trade Intent 得出 Risk Gateway 的**通过/拒绝判定**（但不发送）。

**硬约束**：`live_trading_enabled=false` + `read_only_account=true` 保持默认，且 `config.rs:250` 的互斥校验不得放松。**M7 不产生任何真实订单。**

---

### M8：组合、影子与预测

**主题**：**让策略从"一个"变成"一组"，并引入学习但不让它直接影响交易。**

| 序 | 任务 | 前置 | 交付 |
| ---: | --- | --- | --- |
| 1 | Strategy Composer（Independent + Weighted + Conditional） | M4, M5 | 三种组合模式 |
| 2 | Shadow Adaptation | 1 | Baseline 只读、Candidate 并行、差异记录 |
| 3 | Prediction Engine 接口 | M5 | 与 Strategy 严格隔离 |
| 4 | 模型/数据集版本管理 | 3 | 表结构 + 注册/回滚 |
| 5 | Regime ML 部分 | 2, 3 | 模型训练与推理 |
| 6 | 影子准入评审流程 | 2 | 从 Shadow 到 Baseline 的审批 |

**出口条件**：Shadow Candidate 无法修改 Baseline（代码级保证，非约定）；预测输出**不能**直接成为交易指令（有类型隔离证明）。

---

### M9：编排、研究与管理界面

**主题**：**把散装进程变成可运维的平台。**

| 序 | 任务 | 前置 | 交付 |
| ---: | --- | --- | --- |
| 1 | DEBT-ORCH-01：Orchestrator | M7 | 进程图 / 依赖 / 故障传播 / 重启抑制 |
| 2 | Research & Experiment | M6, M8 | 实验记录 / 对比 / 复现 |
| 3 | 前端业务界面 | M3–M8 | 行情 / 策略 / 回测 / 风控 / 审计面板 |
| 4 | LEAN Adapter（opt-in） | M6 | 独立进程，不替换自建引擎 |
| 5 | D-17：listener 独立生命周期 | 1 | 单 listener 可重启 |
| 6 | 运维手册 + 灾备 | 1 | 恢复流程 |

**出口条件**：能从界面完成"看行情 → 选策略 → 跑回测 → 看风控结论"的完整闭环（**仍不下单**）。

---

### M10：实盘准入（需单独授权）

**不在本路线图范围内。** 进入条件至少包括：

- M2–M9 全部验收通过
- 真实 MT5 只读运行 ≥ 一个完整交易周期无异常
- Risk Gateway 有独立的安全评审
- 有明确的"人工确认后才发送订单"流程
- `live_trading_enabled` 的开启需要**独立审批 + 审计留痕**

**本审计不建议给出 M10 的时间点**——它不是技术问题。

---

## 3. 并行与串行

### 3.1 可并行的组合

| 并行组 | 条件 |
| --- | --- |
| TLS（D-01） ‖ 认证（D-02） | 都改同一批入口，**建议同一人做**，但可分工设计 |
| 性能基线（D-03） ‖ ADR-0008 定稿 | 测量与决策互不依赖 |
| 指标（DEBT-OBS-01） ‖ Data Infrastructure | 一个加观测点，一个加存储 |
| Feature Engine ‖ Backtest 五层模型 | 前者算特征，后者定义成交，无交集 |
| Risk Gateway 规格 ‖ Python 进程模型 | 一个写文档，一个改骨架 |

### 3.2 必须串行的关键路径

```
M2 P0 (TLS/Auth/Bus类型)
  → proto 生成链统一
  → schema 合并
  → Data Infrastructure
  → Feature Engine
  → Strategy 底座
  → Backtest
  → Risk Gateway
  → MT5 只读
```

这条路径上任何一环跳过，下游都会返工。**特别注意**：`Strategy 底座` 排在 `Feature Engine` 之后——若倒过来，策略会先写一套临时特征计算。

---

## 4. 被推迟的三项决策

这三项在既有 M0 决策中被明确推迟，本审计同意推迟，但**改变其落地位置**。

### 4.1 存储：从"以后再说"改为"M3 必做"

- **原决策**：`ARCHITECTURE.md:319` "No storage"（M0 non-goal）+ D-08 "无持久化"（业务决策，已 re-confirm）
- **审计意见**：作为 M0 non-goal **正确**；作为 M3 的延后项**不成立**。
- **理由**：`docs/strategy/` 4154 行设计全部假设 Bar 存在。M4 若在无数据的情况下开工，只有两条路——造假数据（违反约束）或写死数据（后续返工）。**M3 是这条路线图的分水岭。**

### 4.2 跨进程总线：从"待定"改为"M2 定稿、按需实现"

- **原状态**：ADR-0008 **Proposed**，内容为"保持进程内 + trait 抽象 + 跨进程 opt-in"
- **审计意见**：**决策本身正确**，问题在 C-1（类型设计）让这个决策悬空。
- **建议**：M2 内把 C-1 修掉并让 ADR-0008 转 Accepted；**实现仍是 opt-in，不预先做**。理由：`M2_TECHNICAL_DEBT_AUDIT.md` R-4 的风险（抽象暴露 transport 概念变成新耦合）是真实的。

### 4.3 LEAN：从"后续集成"改为"M9 opt-in"

- **原状态**：ADR-0010 定义 backtest worker 独立进程，`LEAN_INTEGRATION_PREREQUISITES.md` 列 A1/A2 blocker
- **审计意见**：**M9 之前不碰**。ADR-0009/0010 已明确"自建引擎是默认，LEAN 是 opt-in"。
- **理由**：LEAN 需要真实数据（M3）、需要回测契约（M6）、需要认证（M2）。**它依赖整条关键路径**，提前接入只会被反复打断。

---

## 5. 每个阶段的验收条件（摘要）

完整版见 [ACCEPTANCE_MASTER_PLAN.md](ACCEPTANCE_MASTER_PLAN.md)。

| 阶段 | 一句话验收 |
| --- | --- |
| M2 | 5 项 P0 债全部关闭，CI 全绿，验收报告通过 |
| M3 | Bar 从写入到读出的 round-trip 一致；指标端点可抓 |
| M4 | 示例策略吃到真实 Bar 并产出 Trade Intent，全链路无下单能力 |
| M5 | 特征可复算；Regime 输出可回溯到任一时点 |
| M6 | 同策略同数据同配置两次回测逐字节一致 |
| M7 | 能看到真实行情与账户；能得出风控判定但不发送 |
| M8 | Shadow 无法改 Baseline（代码级）；预测不能直接成指令（类型级） |
| M9 | 界面完成"行情→策略→回测→风控"闭环，仍不下单 |

---

## 6. 与用户问题的对应

| 用户问题 | 答案所在 |
| --- | --- |
| 全平台完整度 | 完整性审计 §1（代码 5–8%，文档 45%） |
| 已实现模块清单 | 状态矩阵 §2（Platform Core、传输层） |
| 已设计未实现清单 | 状态矩阵 §2（Data、Strategy、Backtest、Regime、Plugin、Risk） |
| 完全缺失清单 | 状态矩阵 §2（Feature、Prediction、Execution、MT5、Research、Orchestrator） |
| 关键架构缺陷 | 完整性审计 §5（A-1~A-10）+ 差距报告 §C |
| P0/P1/P2 技术债 | 债项登记册 §5 |
| 模块开发依赖关系 | 依赖矩阵 §5–§7 + 本文件 §1 |
| 推荐建设顺序 | **本文件 §2** |
| M2 完成前必须解决的问题 | 本文件 §2 M2 表（5 项 P0） |
| M2 完成后第一个正式开发阶段 | **M3 数据与可观测地基** |

---

## 7. 本文件声明

- 本文件是审计建议，**未排期、未估工时**。
- 阶段编号 M3–M10 是**建议编号**，与既有 `README.md:152` 的阶段表（M0–M7）不冲突但需重新对齐——既有 M3 是"MT5 Connector"，本路线图中 MT5 在 M7。**这是一个需要开发者确认的编号分歧**，见 §8。
- 本审计**未修改任何代码或配置**。

---

## 8. 待开发者裁决的一处分歧

**既有阶段表**（`README.md:152-166`）：

```
M0 工程基础设施 ✅
M1 核心引擎       ✅
M2 Python Runtime + gRPC
M3 MT5 Connector
M4 行情和数据中心
M5 插件管理器
M6 指标/策略/回测/模型
M7 管理界面
```

**本路线图建议**：M3 = 数据与可观测，M7 = MT5 只读。

**分歧点**：既有排序把 MT5（M3）排在数据中心（M4）之前，即**先接券商、后有数据**。

**本审计认为既有顺序有风险**：MT5 Connector 需要认证（M2 交付）、需要 Python 进程模型（D-09）、需要数据落盘（否则行情只能进内存总线），三者都在它之后或同期。若按既有顺序，MT5 Connector 会被迫自己造临时存储——**这正是 §0 C1 约束要防的返工**。

**但这属于既定架构决策，本审计不自行推翻。** 两种可选：

| 选项 | 内容 | 影响 |
| --- | --- | --- |
| **A（建议）** | 采纳本路线图：先数据后 MT5 | 需修订 `README.md` 阶段表 + 可能需 ADR |
| **B** | 保持既有顺序，MT5 先上但**只做行情接收、不落盘**（落盘留 M4） | 改动小，但 MT5 行情的消费方只能是内存总线，恰好触碰"大行情误走事件总线"隐患 |

**建议选 A，但需开发者确认。** 在确认前，M3 的任务清单按本文件执行（因其为最小返工路径），阶段**编号**可另行对齐。
