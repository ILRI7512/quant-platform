# M0–M3 全项目历史阶段一致性审计

- 版本：1.0
- 日期：2026-12-09
- 类型：独立只读审计（架构 → 文档 → 接口 → 代码 → 测试 → CI → 运行行为 → 验收记录）
- 范围：M0、M1、M2、M3（M3.1–M3.3）
- 基线：`main` @ `3b5149c2b555795127794824b6860dd15d3b9942`
- 性质：**只读**。审计过程未修改任何代码、文档、配置，未创建提交，未切换分支，未删除或关闭任何技术债，未进入 M3.4。

> 本文件是审计结论的归档。除本文件自身的创建之外，审计未对仓库做任何改动。
> 文档中的"发现"不改变任何已通过阶段的验收结论。

---

## 0. 审计基线与方法

### 0.1 基线

| 项 | 值 |
| --- | --- |
| HEAD | `3b5149c2b555795127794824b6860dd15d3b9942` |
| 分支状态 | `main...origin/main` 同步，工作树干净 |
| commit 总数 | 35 |
| tag | `m2-p0-start`、`m2-lean-audit-checkpoint`（**无 M1/M2 阶段末 tag**） |
| crate 数 | 6：`bench-harness`、`engine`、`engine-api`、`engine-server`、`proto-gen`、`worker-supervisor` |

阶段边界 commit：

| 阶段 | commit |
| --- | --- |
| M0 | `c33245c` |
| M1 | `1119b79..1377a7b` |
| M2 | `4caf6cf`、`9e7e80e` |
| M3.1 | `e471de0`、`3407232`、`4670f8f` |
| M3.2 | `5ee5e1e` |
| M3.3 | `84e333f`、`dc97ae3`、`eb2e0bd` |

### 0.2 本轮实际执行的验证

| 命令 | 结果 |
| --- | --- |
| `cargo test --workspace` | 307 passed |
| `pytest python/quant_runtime/tests` | 111 passed, 10 skipped |
| `npm --prefix web test` | 47 passed, 26 skipped |
| `cargo fmt --all -- --check` | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | 零告警 |

**未执行**：`scripts/integration.sh`（需启动真实引擎且耗时较长；按只读约束跳过）。因此该项命令在当前 HEAD 上的通过状态无本轮证据。

### 0.3 方法

以真实源代码为证据，逐项核对"架构决策 → 设计文档 → 接口规范 → 实际代码 → 自动化测试 → CI 执行 → 实际运行行为 → 阶段验收记录"这条链。不因某阶段已通过人工验收而跳过该阶段。不把推测写成已确认缺陷。

---

## A. 总体结论

**架构骨架成立，历史阶段验收状态可信，但文档体系已开始系统性落后于实现。**

三条主干没有断裂：

1. **分层没有被破坏。** `engine-api` 的依赖只有 `quant-engine`、`tokio`、`tracing`，没有 tonic/axum/prost 的踪迹（ADR-0002 守住）；`engine` 的 `tempfile`/`serde_json` 只在 `dev-dependencies`，领域层没有反向依赖传输实现。
2. **安全边界站得住。** 认证单点在 `engine-api/src/auth.rs`，gRPC 走 tower layer、WS 握手走同一策略，`debug_never_prints_the_token` 有测试；TLS 材料在 bind 前加载，坏证书让启动失败；`Config::validate_exposure` 拒绝非 loopback 且明文。
3. **错误码的两套数字空间是分离的**，并有 `the_platform_code_never_travels_as_the_status_number` 守着。

**主要风险集中在三个地方，都不是"代码写错了"，而是"证据与实际脱节"：**

- **CI 只剩 Windows 一个平台**（AUD-02）。这是最实质性的一条：仓库里存在 `#[cfg(unix)]` 的分支和测试，它们在当今 CI 上根本不参与编译。而删掉 Linux 的那个 commit 自身就在修一个 Windows 绿、Linux 红的 unix-only 回归——即削减动机正确，但削减之后这条风险没有任何登记。
- **验收报告的"门禁"与"证据"不是同一份清单**（AUD-10）。M3 定义六条验收命令，现场重跑只给了四条。
- **文档里的计数是手写的**（AUD-03、AUD-05）。规则数写「六条」而代码有七条；README 的测试总数、执行数、跳过数三个数互相算不通。

**没有任何一条发现会推翻某个阶段的验收结论。** M0–M3 的既有批准在各自的证据范围内成立。但有两条必须在 M3.4 之前处理（见 F 节）。

---

## B. 阶段审计表

| 阶段 | 范围 | 发现数 | 最高等级 | 结论 |
| --- | --- | --- | --- | --- |
| M0 | 工程基础设施 | 2（AUD-04、AUD-14） | S3 | 交付完整，两处文档状态位停在 M0 |
| M1 | 架构验收与稳定化 | 0 | — | 无发现；`M1_ACCEPTANCE.md` 状态位正确 |
| M2 | 传输安全、身份、性能基线 | 2（AUD-05、AUD-06） | S3 | 实现与 ADR-0008/0013/0014 一致；遗留两处文档滞后 |
| M3（M3.1–M3.3） | 配置校验、状态模型、Python worker | 7（AUD-01/03/07/08/09/10/12） | S2 | 代码质量高；文档计数、分层声明与验收证据三处未跟上 |

跨阶段：M1→M2 无遗留丢失；M2→M3 的技术债接收完整（D-13/D-19/D-21/D-26 均在 [`TECHNICAL_DEBT.md`](TECHNICAL_DEBT.md) 有归属）；**M2 承诺给 M3 的两项（证书轮换、密钥轮换）在 M3 计划里没有对应任务**（AUD-07）。

---

## C. 问题登记表

### AUD-01 · S2 · documentation-only · M1–M3

- **文件**：[`ARCHITECTURE.md:3`](ARCHITECTURE.md)、`:56-61`、`:117`
- **设计依据**：该文档自称 "describes what the repository actually contains today"
- **实际实现**：状态仍写 `Status: M0 (engineering foundation)`；crate 清单只有 engine / engine-api / engine-server，缺 `worker-supervisor`、`proto-gen`、`bench-harness`
- **证据**：根 `Cargo.toml` 有六个成员，文档列三个
- **冲突**：主架构文档落后三个里程碑，却声明描述当前仓库
- **修复建议**：状态改为 M3 进行中，补三个 crate 与 `worker-supervisor` 的层级位置
- **阻塞后续**：否（但 M4 之前必须修，否则新读者会以为进程监管不存在）

### AUD-02 · S2 · confirmed · CI

- **文件**：`.github/workflows/ci.yml:29,63,120,163`；`crates/engine-server/src/main.rs:100`；`crates/engine-server/tests/real_process.rs:43`
- **设计依据**：`eefdda3` 之前是 `ubuntu-latest, windows-latest, macos-latest` matrix
- **实际实现**：四个 job 全部 `runs-on: windows-latest`；`main.rs:100` 的 SIGTERM 分支与 `real_process.rs:43` 的 `GRACEFUL_TIMEOUT` 都是 `#[cfg(unix)]`，在 Windows 上不编译
- **证据**：`eefdda3` 提交正文自证——"The regression test that covered this is `#[cfg(unix)]`, which is why Windows passed on every run while Linux failed on every run."
- **冲突**：削减平台覆盖是用户明确要求，但削减后"unix 路径零证据"这一事实未登记为技术债或风险
- **修复建议**：登记为 D-28（见 E 节）；或在 M3.4 之前恢复一个 Linux job 只跑 `cargo test --workspace`
- **阻塞后续**：**是**。M3.4 起要真实 spawn 子进程，SIGTERM、进程组、`/proc` 语义全是 unix 与 Windows 分叉处

### AUD-03 · S3 · documentation-only · M3

- **文件**：代码 `crates/engine/src/config/workers.rs:34-52`（7 个 `RULE_*`）；文档 `workers.rs:5`、[`ARCHITECTURE.md:379`](ARCHITECTURE.md)、[`M3_ACCEPTANCE.md:96,149,158,163`](M3_ACCEPTANCE.md)、[`M3_IMPLEMENTATION_PLAN.md:387,411`](M3_IMPLEMENTATION_PLAN.md)（均写「六条」）
- **冲突**：`RULE_CWD` 是 M3.1 复审（`3407232`）新增的第七条，所有计数未同步
- **修复建议**：统一为「七条」。这类手写计数无任何自动守护（见 E 节 E-3）

### AUD-04 · S3 · documentation-only · M0

- **文件**：[`M0_ACCEPTANCE.md:5`](M0_ACCEPTANCE.md)「状态 | **待人工验收**」
- **冲突**：[`M1_ACCEPTANCE.md:5`](M1_ACCEPTANCE.md) 写「前置：M0 已通过人工验收」，README 阶段表 M0 为 ✅ 已验收
- **修复建议**：改为「通过」

### AUD-05 · S3 · documentation-only · M2–M3

- **文件**：[`README.md:109-110`](../README.md)
- **实际实现**：文档写「487 项（Rust 307 / Python 107 / Web 73），其中 444 项直接执行、36 项跳过」
- **证据（本轮实测）**：Rust 307、Python **111**、Web **47 passed / 26 skipped**
- **冲突**：总数应为 491、直接执行 465；且旧数 487−36=451≠444，算式本身也不成立
- **修复建议**：改为「491 项（Rust 307 / Python 111 / Web 73），其中 465 项直接执行、26 项因未提供真实端点跳过」

### AUD-06 · S3 · documentation-only · M3

- **文件**：[`TECHNICAL_DEBT.md:48`](TECHNICAL_DEBT.md)（D-21 `open`）；`crates/engine-server/src/server.rs:83`；`crates/engine-server/src/ws/mod.rs:74`
- **冲突**：D-21 的关闭条件（"接线或删除"）已由接线满足，登记未关闭
- **修复建议**：D-21 改 `closed` 并注明关闭 commit

### AUD-07 · S3 · documentation-only · 跨 M2→M3

- **文件**：[`SECURITY.md:374`](SECURITY.md)（小节标题 "Known gaps in M0"）
- **冲突**：该节把 "No certificate rotation" 与 "No secret rotation" 归属 **M3**，但 [`M3_IMPLEMENTATION_PLAN.md`](M3_IMPLEMENTATION_PLAN.md) §9 的 M3.1–M3.10 无任何轮换任务
- **修复建议**：要么在 M3 计划里补两项，要么改归属到 M4 并登记
- **性质**：这是跨阶段计划冲突——M2 的承诺在 M3 计划里蒸发

### AUD-08 · S3 · confirmed · M3 分层

- **文件**：[`M3_IMPLEMENTATION_PLAN.md:67`](M3_IMPLEMENTATION_PLAN.md)；`crates/worker-supervisor/Cargo.toml`；`crates/engine-api/src/usecases/mod.rs:55`；根 `Cargo.toml:9,22`
- **设计依据**：计划声明 `engine-server → worker-supervisor → engine-api → engine`
- **实际实现**：`worker-supervisor` 只依赖 `quant-engine`，不依赖 `quant-engine-api`；`HealthProbe` 在 `engine-api` 里，因此 M3.8 想让 supervisor 成为第二个实现必须先加一条依赖边
- **更严重的一点**：全仓库除 members 与 `workspace.dependencies` 外，没有任何 crate 依赖 `quant-worker-supervisor`。它被编译、有 16 个测试，但不参与任何运行时路径
- **冲突**：不是缺陷，是"计划的依赖链还没建起来"。当前 crate 是孤儿
- **修复建议**：在 M3.8 任务书里显式写明"新增 `quant-engine-api` 依赖边"，并把它列为该任务的验收项之一
- **阻塞后续**：M3.8 之前不阻塞

### AUD-09 · S3 · documentation-only · M3

- **文件**：[`M3_IMPLEMENTATION_PLAN.md:74`](M3_IMPLEMENTATION_PLAN.md)「`engine` 与 `engine-api` **一个字符都不改**」
- **冲突**：同文档 §3.1 与 M3.1 任务本身就是在改 `crates/engine/src/config/workers.rs`（926 行）
- **修复建议**：把该约束限定为"engine 的领域语义与公开类型不改"，或直接删掉，因为它与自己交付的第一个任务矛盾

### AUD-10 · S2 · confirmed · M3 验收证据

- **文件**：[`M3_ACCEPTANCE.md:107-118`](M3_ACCEPTANCE.md)（§3.4 六条命令）；`:312-317`（现场重跑表四条）
- **设计依据**：§1 条件 5 要求六条全绿才可判通过
- **实际实现**：证据表缺 `npm --prefix web test` 与 `bash scripts/integration.sh`
- **证据**：两处清单直接对不上
- **冲突**：门禁声明与门禁证据不是同一份清单。这不代表那两条没通过（本轮实测 web 为 47 passed），但报告本身没有证明
- **修复建议**：补两条的本轮实测记录，或把 §3.4 缩到实际执行的四条并说明另两条由 CI 承担
- **阻塞后续**：否

### AUD-11 · S3 · suspected · 测试时序

- **文件**：`crates/engine-server/tests/journal_contract.rs:160`
- **实际实现**：`tokio::time::sleep(Duration::from_millis(20))` 作同步屏障，注释自陈 "Yield so the single writer actually records each event before the next is published"
- **冲突**：一个主题就是"顺序"的测试，用时间假设来保证顺序
- **判断**：**suspected 而非 confirmed**——20ms 相对本地调度余量充足，未见假绿证据；但它不是同步原语
- **修复建议**：改为订阅 `EventBus` 的确认信号，或轮询 journal 长度到目标值

### AUD-12 · S2 · confirmed（已知，登记正确，未修）· M3–M4

- **文件**：`crates/engine-server/src/ws/pump.rs:44-49`；`crates/engine-server/src/ws/hub.rs:196-215`；[`TECHNICAL_DEBT.md:40`](TECHNICAL_DEBT.md)（D-13，P1，open）
- **实际实现**：`BusError::Lagged` 时只 `warn!(skipped, ...)`；被跳事件从未入 journal，序号由 journal 自增，因此 `replay_after` 只比 `resume_after`/`epoch`/`evicted_before`，无法发现内容空洞
- **冲突**：重连客户端会收到连续序号却缺事件——"序号连续"被当作"内容完整"用了
- **修复建议**：R-10 已定"M3.4 之前必须关"。最小修法是 lag 时打断序号（跳号并在 journal 记一条 gap 标记），而不是静默跳过
- **阻塞后续**：**是**，且是 R-10 明写的硬前置

### AUD-13 · S3 · confirmed · 异常处理

- **文件**：`crates/engine/src/error.rs:206,215`
- **实际实现**：`.expect("build.rs must inject QUANT_GIT_SHA")` / `.expect("build.rs must inject QUANT_BUILD_TIME")`
- **冲突**：缺构建元数据时是 panic，不走错误路径
- **判断**：可接受（构建脚本必然运行），但属于"未处理异常"清单里应当被记录的一条
- **修复建议**：改为编译期失败，或退化为 `unknown`

### AUD-14 · S3 · documentation-only · M0

- **文件**：[`DATA_SCHEMA.md:3`](DATA_SCHEMA.md)
- **实际实现**：`Status: design only. M0 reads and writes no database and no data file.`
- **判断**：内容仍准确（至今确实没有数据库），但阶段标签停在 M0
- **修复建议**：把"stage"与"status"分开写

---

## D. 关键链路追踪表

| 链路 | 实现位置 | 测试位置 | 有效性判断 |
| --- | --- | --- | --- |
| 请求与响应 | proto `SystemService` 6 RPC → `engine-server/src/grpc/service.rs` → `engine-api` usecases → `engine` | `engine-server/tests/*.rs`（76 个集成测试） | **有效**。真实 socket，不是 mock |
| 身份认证 | `engine-api/src/auth.rs`；gRPC tower layer；WS 走 `Sec-WebSocket-Protocol` | `auth_enforcement.rs` 枚举全部 RPC；`debug_never_prints_the_token` | **有效且防回归**。加 RPC 不保护会双测同时失败 |
| WebSocket 推送 | `ws/hub.rs`（事件日志）+ `ws/mod.rs:74` `FrameBus` | `push_channel.rs`（含 1200ms 冻结标签页模拟） | **有效**，但背压空洞见 AUD-12 |
| 事件 Journal | `ws/pump.rs` 单写者 | `journal_contract.rs` | **部分有效**——`journal_contract.rs:160` 的 20ms sleep 是时序假设 |
| HealthSnapshot | `engine` 值对象；`HealthProbe` 在 `engine-api/src/usecases/mod.rs:55`；`CoreOnlyProbe` 是唯一生产实现 | `app.rs` 内 `Degraded` 测试替身 | **有效但只覆盖核心引擎**。worker 上报不存在（M3.8） |
| Python Runtime | `quant_runtime/client.py`（7 处 metadata 注入）；`worker.py` 行读取 | `test_auth.py`、`test_transport.py`、`test_worker.py` | **有效**。`test_worker.py` 的门控超时会在 `__exit__` 抛错，不静默通过 |
| Worker 生命周期 | `worker-supervisor/src/state.rs`（8 变体状态机 + `report()`） | 16 个 lib 测试（纯映射） | **只到状态机**。spawn/握手/心跳/停止全未实现，且 crate 无依赖者 |
| 配置加载 | `engine/src/config/mod.rs` + `config/workers.rs`（7 规则） | `config/workers.rs` 内 36 个测试 | **有效**。含相对路径正反用例、凭据不泄漏断言 |
| 错误处理 | 平台 `ErrorCode` 与 gRPC 状态码分离；`the_platform_code_never_travels_as_the_status_number` | `engine-server` 错误映射测试 | **有效**。这是 M2 复检修出的真实碰撞（`6` 既 `RISK_REJECTED` 又 `ALREADY_EXISTS`） |
| CI | `.github/workflows/ci.yml` 四 job（rust / python / web / end-to-end） | 端到端 job 调 `scripts/integration.ps1:103-112,127-131,222-226` 起真实引擎跑 `live.test.ts` | **部分有效**。覆盖真实，但只有 Windows 一个平台；且 web job 尾部注释误称自己验证了浏览器传输——真正跑 live 的是 end-to-end job |

---

## E. 技术债补充建议

只列**现有 [`TECHNICAL_DEBT.md`](TECHNICAL_DEBT.md) 没登记**的。

- **D-28（S2）· CI 平台覆盖削减未记账**：四 job 全部 `windows-latest`，`#[cfg(unix)]` 代码与测试在其他平台上永不编译。M3.4 起子进程生命周期（SIGTERM、进程组、退出码语义）正是平台分叉最剧烈处。建议在 M3.4 任务书里列为前置，或恢复一个只跑 `cargo test --workspace` 的 Linux job。
- **D-29（S3）· `worker-supervisor` 是孤儿 crate**：无任何 crate 依赖它，`HealthProbe` 在 `engine-api` 而它不依赖 `engine-api`。M3.8 需新增依赖边，应写进任务书而非留待发现。
- **E-3（S2，系统性）· 文档计数无自动守护**：M2 已因同类问题吃过一次亏（[`API_SPEC.md`](API_SPEC.md) 错误表停在 8 项），M3 又重复（规则数六/七、测试总数 487/491）。建议加一个 grep 级 CI 校验：从 `workers.rs` 数出 `RULE_*` 常量个数，与文档中的「N 条」比对；测试总数由 `cargo test` 输出解析后与 README 比对。成本极低，能一次性关掉这一类漂移。
- **E-4（S3）· 阶段验收报告状态位无收口流程**：[`M0_ACCEPTANCE.md`](M0_ACCEPTANCE.md) 至今停在「待人工验收」而 M1 已引用它「已通过」。

以下**不建议**新增：`expect` panic（AUD-13，可接受）；`journal_contract.rs` 的 20ms sleep（AUD-11，未证伪）。

---

## F. 修复优先级

### 必须修复（M3.4 之前）

1. **AUD-12 / D-13** — pump lag 导致序号连续而内容空洞。R-10 已硬性要求。这是唯一可能造成"客户端以为数据完整其实不完整"的项，属数据正确性。
2. **AUD-02 / D-28** — CI 平台覆盖。要么恢复 Linux job，要么在 M3.4 任务书里显式接受"unix 路径无 CI 证据"并说明如何补测。

### 建议修复（成本都在分钟级）

3. **AUD-10** — M3 验收报告的门禁清单与证据清单对齐。
4. **AUD-03 + AUD-05 + E-3** — 统一规则数为七、修正 README 三个测试数、加文档计数校验。
5. **AUD-01** — ARCHITECTURE 状态与 crate 清单更新。
6. **AUD-06** — 关闭 D-21。
7. **AUD-07** — 轮换任务的归属二选一。
8. **AUD-08** — 把"新增 `quant-engine-api` 依赖边"写进 M3.8 任务书。

### 接受风险（记录即可）

9. AUD-09（计划自相矛盾，历史文档，改了反而抹掉决策痕迹——建议加一行更正注记而非删改）
10. AUD-11（20ms 屏障，未证伪）
11. AUD-13（`expect` 构建元数据）
12. AUD-14（DATA_SCHEMA 阶段标签）

### 后续阶段处理

13. AUD-08 的依赖边 → M3.8
14. AUD-07 若选"推后" → M4

---

## G. 证据不足清单

以下问题**无法**用当前仓库证据下结论，不写成缺陷：

1. **历史阶段代码快照不可整体还原。** 仓库只有 35 个 commit、两个检查点 tag（`m2-p0-start`、`m2-lean-audit-checkpoint`），没有 M1/M2 阶段末 tag。历史状态只能 `git show <commit>:<path>` 逐文件局部还原，不能整体签出比较。因此"某个当前问题是否在 M1 就已存在"这类问题不断言。
2. **性能基线的可重复性未验证。** 有 `crates/bench-harness` 与 [`performance/M2_BASELINE.md`](performance/M2_BASELINE.md)，但无 CI 回归门禁。本轮未重跑（耗时长，且只读审计不宜压机器），故"M2 基线今天是否仍成立"无证据。
3. **Windows 上 `.cmd` / `.bat` 的真实启动行为（D-27）未验证。** M3.1 约束禁止启动子进程，本审计同样只读。`workers.rs` 只做了"文件存在 + 可解析"判定，不能推出"一定可以执行"，这一点代码注释已如实标注。
4. **跨语言 golden contract 无法评估。** Rust supervisor ↔ Python worker 的 JSONL 契约在 M3.4 才落地，当前 Python 端协议与 Rust 端状态机之间没有任何契约测试。
5. **Unix 行为无法证伪。** CI 只有 Windows，本地也只有 Windows。AUD-02 说的是"无证据"，不是"必然出错"。
6. **`docs/backtest/` 与 `docs/strategy/` 的规划一致性无法审计**——两者都只规划未实现，没有代码可对照。
7. **`scripts/integration.sh` 本轮未执行**，故 AUD-10 中该条命令的当前通过状态无本轮证据（CI 的 end-to-end job 用的是等价的 `integration.ps1`，但那是另一个脚本）。

---

## H. 未发现问题的检查项

以下检查项经过排查**未发现问题**，一并记录以说明覆盖面：

- **ADR 状态一致性**：ADR-0001 至 0011、0013 至 0015 均为 Accepted（0009 附 "pending the v2 GA gate"）；ADR-0012（可注入时钟）为 Proposed，且 `grep "trait Clock"` 在 `crates/` 零命中，与 Proposed 相符。
- **分层依赖**：`engine-api` 未触 tonic/axum/prost；`engine` 的 `tempfile`/`serde_json` 仅在 `dev-dependencies`。
- **死代码标记**：全仓 `TODO` / `FIXME` / `unimplemented!` / `todo!` / `#[ignore]` 零命中。
- **认证不落日志**：`crates/engine-api/src/auth.rs:39` 有明确注释与 `debug_never_prints_the_token` 测试；未发现把 token 写进 trace/debug/info 的调用点。
- **Python 客户端认证覆盖**：`python/quant_runtime/src/quant_runtime/client.py` 的 7 处调用点全部注入 `metadata=self._channel.metadata()`（`:105,141,171,193,216,250` 等），认证没有漏掉的 RPC。
- **TS proto 生成链**：`web/package.json` 已有 `pretypecheck` / `prebuild` / `pretest` → `gen:proto:if-needed`，早期 `TS2307 找不到模块 '../gen/quant/v1/*_pb'` 的问题已被 `eefdda3` 修掉，不是现存缺陷。
- **M1 / M2 验收状态位**：[`M1_ACCEPTANCE.md:6`](M1_ACCEPTANCE.md)、[`M2_ACCEPTANCE.md:6`](M2_ACCEPTANCE.md) 的结论与 README 阶段表一致。

---

## 附录：证据命令

```bash
git log --oneline -40
git status --porcelain=v1
cargo test --workspace
cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings
cd python/quant_runtime && python -m pytest tests -q
npm --prefix web test
grep -rn "trait HealthProbe\|impl HealthProbe" --include=*.rs crates/
grep -rn "cfg(unix)" --include=*.rs crates/
grep -n "runs-on" .github/workflows/ci.yml
grep -n "RULE_" crates/engine/src/config/workers.rs
```

> Python 测试必须从 `python/quant_runtime` 目录执行；从 `python/` 执行会报
> `ModuleNotFoundError: No module named 'quant_runtime.transport'`。
