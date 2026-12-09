# M0–M3 全项目历史阶段一致性审计

- 版本：**1.5**（第五轮裁决后记录）
- 日期：2026-12-09
- 类型：独立只读审计（架构 → 文档 → 接口 → 代码 → 测试 → CI → 运行行为 → 验收记录）
- 范围：M0、M1、M2、M3（M3.1–M3.3）
- 代码基准：`3b5149c2b555795127794824b6860dd15d3b9942`（自 v1.0 起未变，本仓库未修改任何代码）
- 文档基线：`27ac80a`（本报告 v1.0 的归档提交）
- 性质：**只读**。审计与复核过程未修改任何代码、测试、CI、Proto 或配置，未创建功能提交，未切换分支，未删除或关闭任何技术债，未改变任何 ADR 与阶段验收状态，未进入 M3.4。

> 本文件是审计结论的归档。除本文件自身外，审计未对仓库做任何改动。
> 文档中的"发现"不改变任何已通过阶段的验收结论。

---

## 0. 基线与修订记录

### 0.1 修订记录

| 版本 | 日期 | 修订前提交 | 代码基准 | 修改的 AUD | 修订性质 |
| --- | --- | --- | --- | --- | --- |
| 1.0 | 2026-12-09 11:31 | —（初次成文） | `3b5149c` | AUD-01…AUD-14 | 初次审计 |
| 1.1 | 2026-12-09 | `27ac80a` | `3b5149c`（未变） | AUD-02、AUD-03、AUD-05、AUD-11、**AUD-13（撤回）**、AUD-12（新增 §3 完整设计） | 修正统计与引用错误、撤回误报、补协议级设计 |
| 1.2 | 2026-12-09 | `ead330c` | `3b5149c`（未变） | **AUD-15、AUD-16、AUD-17（新增）**；AUD-12 §3.2 范围语义与 §3.3 判定顺序被推翻，改写为 §6 摘要并外链新文档 | 第三轮协议复核：推翻初稿两处结论、补三项新发现 |
| 1.3 | 2026-12-09 | `b27dd09` | `3b5149c`（未变） | **AUD-18、AUD-19、AUD-20（新增）**；§6.5 问题四的六态机被三维状态机取代；`reserve()` 调用点 8→7 更正 | 第四轮协议复核：读码取证，发现活锁、重复投递、连接内乱序三个新缺陷 |
| 1.4 | 2026-12-09 | `0b8169a` | `3b5149c`（未变） | **AUD-21（新增）**；方案 D 升格为 ADR-0016；协议文档升到 3.0；撤回 `Welcome.replayed_through`，改用 `ReplayComplete`；测试矩阵 24→34 | 第五轮定稿：方案 D 的 ADR 化、统一序号模型、ReplayComplete 设计 |
| 1.5 | 2026-12-09 | `bea58fe` | `3b5149c`（未变） | 无新增 AUD；AUD-12 补 §5.6.3 竞态 B；AUD-15 明确**不阻塞** D-13 | 第六轮：J-1…J-5 裁决落实为文档，ADR-0016 转 Accepted，新增 M3.4 前置清单 |
| 1.6 | 2026-12-09 | `be7cfb5` | `be7cfb5`（未变） | 无新增 AUD；回填 AUD-18 的代码侧状态（D-13-A 已实现序号模型）；条目总数不变 | 第七轮：D-13-A 实施后回填审计记录 |
| 1.7 | 2026-12-09 | `1c151f7` | `1c151f7`（未变） | 无新增 AUD；S-02 覆盖到第五类控制帧 `Error`；`sequence = 0` 的语义从「控制帧」收窄为「不携带 Journal 序号」，并分出非 Journal 数据帧 | B-2 收尾：补 `Error` 用例、明确三类帧分类 |
| 1.8 | 2026-12-09 | `0ad0124` | `0ad0124`（未变） | 无新增 AUD；回填 **AUD-18（服务端闭合）、AUD-19（闭合）、AUD-20（闭合）、AUD-21（闭合）** 的实施状态；D-13-B 落地 | D-13-B 实施后回填审计记录 |

### 0.1.1 v1.2 复核的方式与边界

第三轮复核的产物是**独立的协议规范文档** [`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md)：它承载 Proto 字段级新增、四象限兼容矩阵、客户端三维状态机、测试矩阵与任务拆分，属"待批准规范"而非"审计发现"。审计文档只保留问题登记与本轮推翻/新增的结论摘要，二者不再混写。

v1.3 把同一文档升级到 **2.0**：它新增"方案 D（根除 `reserve()`）"作为推荐路径，并据此删除了 v1.0 中 `gap_watermark` 的核心地位（降级为"若 D 被拒则必需"的补偿项）。验收标准没有变化——变化的是**达到该标准所需的机制**。

v1.4 把同一文档升级到 **3.0**，并新增 [`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md)（状态 Proposed）。三处实质变更：①方案 D 从"建议"升格为**需人工批准的 ADR**，因为 `Welcome.sequence` 由正整数变 0 是线上可见的行为变更；②撤回 `Welcome.replayed_through`，改用独立的 `ReplayComplete` 控制帧——因为"等一个更大的序号"在重放为空或重放末尾恰好是最后一帧时**无法终止**；③新增 AUD-21，指出 `Welcome.sequence` 的字段注释与 `Hello.resume_after` 的实际用途分属两个序号空间。

v1.2 **没有**改动任何生产代码、测试、Proto、CI，**没有**关闭 D-13 / D-30，**没有**批准 M3.4。全部结论为设计推演，零运行验证。

**本轮（v1.1）各项修改的证据性质：**

| 修改内容 | 属于 |
| --- | --- |
| AUD-05 测试统计重测（Rust/Python/Web 三套现场重跑） | **重新验证** |
| AUD-03 精确化（区分"六条校验规则"与"六条验收命令"） | **重新验证**（原引用错误） |
| AUD-11 精确化（两处 sleep，仅一处成立） | **重新验证**（原引用不全） |
| AUD-13 撤回（`expect` 位于 `#[cfg(test)]`，非生产路径） | **重新验证**（原判定错误） |
| AUD-02 平台矩阵变更的事实核对 | **重新验证** |
| AUD-12 的 Gap 契约、`replay_after` 行为表、客户端恢复契约、测试矩阵 | **设计建议**（不含实现） |
| AUD-12 的现状缺陷描述（pump lag、序号不推进、`resyncRequired` 未被客户端响应） | **重新验证**（读源码确认） |

### 0.1.2 裁决记录（J-1…J-5，2026-12-09）

第五轮把方案 D 提交人工裁决，五项全部获批。本审计文档只记录**裁决对审计结论的影响**，设计细节在协议文档与 ADR。

| # | 裁决 | 对审计结论的影响 |
| --- | --- | --- |
| J-1 | ADR-0016 **批准** | AUD-12 的推荐修法由"建议"变为"确定方案"；D-13-A 解锁 |
| J-2 | `sequence = 0` **接受** | AUD-16 / AUD-17 的处理方式确定；AUD-21 的修补方向确定（`Welcome.sequence` 恒为 0，位置由 `ReplayComplete.through` 携带） |
| J-3 | 撤回 `replayed_through`，采用 `ReplayComplete` | 影响到 AUD-18 的活锁修法：`Fresh` 短路仍是必需，但不再依赖 `sequence >= 1` |
| J-4 | 旧客户端首个 Gap **主动断开**（Fail Closed） | AUD-12 的风险由"静默漏数据"降为"可见断开"；新增已知限制 **D-31** |
| J-5 | D-30-A 列为 **M3.4 硬性 Blocker** | 新增 BLOCKER 项；M3.4 的开工门禁从 4 条增至 6 条 |

**新增发现（v1.5）**：读码推导出一处此前未记录的竞态——握手期间会话不 poll 广播总线，而 `event_buffer`(256) < `journal_capacity`(512)，满环重放期间的发布即可让该会话在进入实时循环前 `Lagged`，进而可能形成自持重连循环。证据标签 `suspected`，记入协议文档 §5.6.3、`TECHNICAL_DEBT.md` §3ter.1，建议并入 D-13-B。**它不是 AUD 编号的新条目**，因为尚未复现。

**仍未改变的事**：AUD 发现总数仍是 **20 条有效**（AUD-13 已于 v1.1 撤回）。裁决不关闭任何 AUD 条目，也不改变任何已通过阶段的验收结论。

### 0.2 测试统计（v1.1 现场实测）

三套测试于 **HEAD = `27ac80a`**（代码与 `3b5149c` 相同）现场重跑，结果如下。**本轮未混用任何历史结果。**

| 套件 | Passed | Skipped | Failed | Total | 统计口径 |
| --- | --- | --- | --- | --- | --- |
| Rust | 307 | 0 | 0 | 307 | `cargo test --workspace` 全部 `test result:` 行求和（含 `bench-harness` 10、`worker-supervisor` 16、`engine-server` 集成 66；doc-tests 均为 0，不计入） |
| Python | 111 | 10 | 0 | 121 | `pytest tests -q` 摘要行；10 项因未提供 `QUANT_GRPC_ENDPOINT` 而跳过 |
| Web | 47 | 26 | 0 | 73 | `vitest run` 摘要行；`Test Files 3 passed \| 1 skipped (4)`，其中一个测试文件整体跳过 |
| **合计** | **465** | **36** | **0** | **501** | 三套直接相加 |

Rust 分项（便于复核，均为实测）：

| 目标 | 数量 |
| --- | --- |
| `quant-engine` lib | 94 |
| `quant-engine-api` lib | 47 |
| `quant-engine-server` lib | 74 |
| `quant-worker-supervisor` lib | 16 |
| `quant-bench-harness` | 10 |
| `engine-server` 集成（auth 5 / auth_enforcement 4 / grpc_web 5 / journal_contract 8 / protocol_compat 9 / push_channel 17 / real_process 7 / system_service 6 / tls_e2e 5） | 66 |
| 合计 | **307** |

### 0.3 本轮执行的验证

| 命令 | 结果 |
| --- | --- |
| `cargo test --workspace` | 307 passed, 0 failed |
| `pytest tests -q`（cwd=`python/quant_runtime`） | 111 passed, 10 skipped |
| `npx vitest run`（cwd=`web`） | 47 passed, 26 skipped |
| `cargo fmt --all -- --check` | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | 零告警 |

**未执行**：`bash scripts/integration.sh`（需启动真实引擎且耗时较长）。因此该项命令在当前基准上的通过状态仍无本轮证据。

### 0.4 证据等级图例

本报告对每条发现标注且仅标注以下五类之一：

| 等级 | 含义 |
| --- | --- |
| `confirmed` | 有直接代码或运行证据确认 |
| `suspected` | 有迹象但未证伪，不作为缺陷断言 |
| `documentation-only` | 仅文档与实现/彼此不一致，无运行时后果 |
| `design recommendation` | 对未来实现的设计建议，当前代码尚无对应行为 |
| `insufficient evidence` | 当前仓库无法下结论（见 G 节） |

### 0.5 方法

以真实源代码为证据，逐项核对"架构决策 → 设计文档 → 接口规范 → 实际代码 → 自动化测试 → CI 执行 → 实际运行行为 → 阶段验收记录"这条链。不因某阶段已通过人工验收而跳过该阶段。不把推测写成已确认缺陷。

阶段边界 commit：

| 阶段 | commit |
| --- | --- |
| M0 | `c33245c` |
| M1 | `1119b79..1377a7b` |
| M2 | `4caf6cf`、`9e7e80e` |
| M3.1 | `e471de0`、`3407232`、`4670f8f` |
| M3.2 | `5ee5e1e` |
| M3.3 | `84e333f`、`dc97ae3`、`eb2e0bd` |

仓库 tag 只有 `m2-p0-start`、`m2-lean-audit-checkpoint`，**无 M1/M2 阶段末 tag**——这是 G 节"历史快照不可整体还原"的直接原因。

---

## A. 总体结论

**架构骨架成立，历史阶段验收状态可信，但文档体系已开始系统性落后于实现。**

三条主干没有断裂：

1. **分层没有被破坏。** `engine-api` 的依赖只有 `quant-engine`、`tokio`、`tracing`，没有 tonic/axum/prost 的踪迹（ADR-0002 守住）；`engine` 的 `tempfile`/`serde_json` 只在 `dev-dependencies`，领域层没有反向依赖传输实现。
2. **安全边界站得住。** 认证单点在 `engine-api/src/auth.rs`，gRPC 走 tower layer、WS 握手走同一策略，`debug_never_prints_the_token` 有测试；TLS 材料在 bind 前加载，坏证书让启动失败；`Config::validate_exposure` 拒绝非 loopback 且明文。
3. **错误码的两套数字空间是分离的**，并有 `the_platform_code_never_travels_as_the_status_number` 守着。

**主要风险集中在三处，都不是"代码写错了"，而是"证据与实际脱节"：**

- **CI 只剩 Windows 一个平台**（AUD-02）。仓库里存在 `#[cfg(unix)]` 的分支和测试，它们在当今 CI 上根本不参与编译。删掉 Linux 的那个 commit 自身就在修一个 Windows 绿、Linux 红的 unix-only 回归——削减动机正确，但削减之后这条风险没有任何登记。
- **验收报告的"门禁"与"证据"不是同一份清单**（AUD-10）。M3 定义六条验收命令，现场重跑只给了四条。
- **文档里的计数是手写的**（AUD-03、AUD-05）。配置校验规则写「六条」而代码有七条；README 的测试总数、执行数、跳过数互不相容。

**没有任何一条发现会推翻某个阶段的验收结论。** M0–M3 的既有批准在各自的证据范围内成立。但有一条必须在 M3.4 之前处理：**AUD-12 / D-13**（见 §3 与 F 节）。

**v1.1 的自我修正**：上一版把一条测试代码里的 `.expect(...)` 当成生产 panic 路径（AUD-13），本轮核实后**撤回**；AUD-03 与 AUD-11 的引用范围有误，本轮收窄。

**v1.2 的修订**：第三轮协议复核**推翻了自己初稿的两处结论**（AUD-12 的 Gap 范围语义与"编号连续"论证），并新增三条发现——AUD-15（WS 与 gRPC 版本规则不一致）、AUD-16（控制帧被业务频道过滤）、AUD-17（`Welcome` 缺重放边界）。有效发现由 13 条增至 **16** 条。推翻的原因不是判断漂移：初稿没有先描述"序号是怎么分配的"，而 `reserve()` 让控制帧共享计数器却不入环这一事实，直接使"用序号连续性判断丢失"不成立。详见 §6 与 [`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md)。

---

## B. 阶段审计表

| 阶段 | 范围 | 发现数 | 最高等级 | 结论 |
| --- | --- | --- | --- | --- |
| M0 | 工程基础设施 | 2（AUD-04、AUD-14） | S3 | 交付完整，两处文档状态位停在 M0 |
| M1 | 架构验收与稳定化 | 0 | — | 无发现；`M1_ACCEPTANCE.md` 状态位正确 |
| M2 | 传输安全、身份、性能基线 | 2（AUD-05、AUD-06） | S3 | 实现与 ADR-0008/0013/0014 一致；遗留两处文档滞后 |
| M3（M3.1–M3.3） | 配置校验、状态模型、Python worker | 11（AUD-01/03/07/08/09/10/12/18/19/20/21） | **S1** | 代码质量高；文档计数、分层声明与验收证据三处未跟上；`reserve()` 是协议层结构性缺陷源 |

跨阶段：M1→M2 无遗留丢失；M2→M3 的技术债接收完整（D-13/D-19/D-21/D-26 均在 [`TECHNICAL_DEBT.md`](TECHNICAL_DEBT.md) 有归属）；**M2 承诺给 M3 的两项（证书轮换、密钥轮换）在 M3 计划里没有对应任务**（AUD-07）。

发现总数（v1.4）：**20 条有效**（AUD-01…AUD-12、AUD-14…AUD-21）＋ **1 条已撤回**（AUD-13）。等级分布：**S1 一条**（AUD-18）、S2 七条、S3 十二条。

**v1.3 的修订**：第四轮复核以读码方式补三条发现，并把协议文档升到 2.0。三条新发现指向同一个根因——`reserve()` 让控制帧占用共享计数器却不入环、也不经过 `broadcast`。它造成 AUD-20（单连接内序号与投递顺序不一致）、AUD-18（`last_sequence` 可超过环内最大序号，使 `resume_after == 0` 的淘汰判定失效）、AUD-19（订阅早于重放快照）。因此 v2.0 的核心建议从"补字段"变为"**删掉 `reserve()`**"（`JOURNAL_GAP_PROTOCOL.md` §4.5 方案 D），并据此把 `gap_watermark` 从核心降级为"若方案 D 被拒则必需"的补偿项。

**v1.4 的修订**：第五轮把方案 D 写成独立 ADR（[`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md)，Proposed），并新增 AUD-21——它是 AUD-20 的**文档面**：`events.proto:76-77` 承诺 `sequence` 是"per connection stream"的严格递增位置，而 `Hello.resume_after` 实际拿去索引的是**全局** Journal。当前不出错，是因为 `replay_after` 用 `>` 而非 `==`，且环为空时的 `UpToDate` 分支恰好吸收了这个值——这是靠比较运算符的宽松性意外成立的正确性，不是设计。另外 v3.0 撤回了 v2.0 的 `Welcome.replayed_through`：它无法在"重放为空"与"重放末尾恰为最后一帧"两种情形下给客户端一个终止信号，故由 `ReplayComplete` 取代。

---

## C. 问题登记表

### AUD-01 · S2 · documentation-only · M1–M3

- **文件**：[`ARCHITECTURE.md:3`](ARCHITECTURE.md)、`:56-61`、`:117`
- **设计依据**：该文档自称 "describes what the repository actually contains today"
- **实际实现**：状态仍写 `Status: M0 (engineering foundation)`；crate 清单只有 engine / engine-api / engine-server，缺 `worker-supervisor`、`proto-gen`、`bench-harness`
- **证据**：根 `Cargo.toml` 有六个成员，文档列三个
- **冲突**：主架构文档落后三个里程碑，却声明描述当前仓库
- **修复建议**：状态改为 M3 进行中，补三个 crate 与 `worker-supervisor` 的层级位置
- **阻塞后续**：否（但 M4 之前必须修）

### AUD-02 · S2 · confirmed · CI

- **文件**：`.github/workflows/ci.yml:29,63,120,163`；`crates/engine-server/src/main.rs:100`；`crates/engine-server/tests/real_process.rs:38`、`:711`
- **设计依据**：`eefdda3` 之前的平台分配
- **实际实现**：四个 job 全部 `runs-on: windows-latest`
- **`eefdda3` 的真实变更**（`git show eefdda3 -- .github/workflows/ci.yml` 核对）：
  - Rust job：`name: Rust (${{ matrix.os }})` + `matrix.os: [ubuntu-latest, windows-latest, macos-latest]` → 单一 `windows-latest`
  - Python / Web / End-to-end 三个 job：`runs-on: ubuntu-latest` → `windows-latest`
  - 即：**改前只有 Rust job 是三平台，另三个是 Linux-only；改后四个全 Windows**
- **`#[cfg(unix)]` 代码**（`grep -rn "cfg(unix)" crates/` 的完整结果）：
  - `crates/engine-server/src/main.rs:100` — SIGTERM handler 分支
  - `crates/engine-server/tests/real_process.rs:38` — `const GRACEFUL_TIMEOUT`
  - `crates/engine-server/tests/real_process.rs:237` — 优雅退出的用例属性
  - `crates/engine-server/tests/real_process.rs:711` — 另一处 unix-only 用例
- **证据**：`eefdda3` 提交正文自证——"The regression test that covered this is `#[cfg(unix)]`, which is why Windows passed on every run while Linux failed on every run."
- **冲突**：削减平台覆盖是用户明确要求，但削减后"unix 路径零编译、零测试证据"这一事实未登记为技术债或风险
- **修复建议**：见 §4 的最小成本方案；登记为 D-28
- **阻塞后续**：**是**。M3.4 起要真实 spawn 子进程，SIGTERM、进程组、退出码语义全是 unix 与 Windows 分叉处

### AUD-03 · S3 · documentation-only · M3

**（v1.1 精确化：上一版把"六条验收命令"误并入本条的引用范围）**

- **实际规则数：七条。** `crates/engine/src/config/workers.rs` 的 `pub const RULE_*`：
  | 行 | 常量 | 值 |
  | --- | --- | --- |
  | 34 | `RULE_NAME` | `name` |
  | 36 | `RULE_HEARTBEAT_WINDOW` | `heartbeat-window` |
  | 38 | `RULE_START_TIMEOUT` | `start-timeout` |
  | 40 | `RULE_COMMAND` | `command` |
  | 42 | `RULE_RESTART_BOUNDS` | `restart-bounds` |
  | 44 | `RULE_CREDENTIALS` | `credentials` |
  | 50 | `RULE_CWD` | `cwd` |
- **写「六条校验规则」的位置（应改为七条）**：
  - `crates/engine/src/config/workers.rs:6` — 模块注释 "the six rules that decide whether that description is usable"
  - [`ARCHITECTURE.md:379`](ARCHITECTURE.md) — "the `[[workers]]` config schema and its six validation rules"
  - [`M3_ACCEPTANCE.md:96`](M3_ACCEPTANCE.md) — "六条配置校验规则每个至少一正一反两例"
  - [`M3_ACCEPTANCE.md:149`](M3_ACCEPTANCE.md) — "M3.1（`[[workers]]` 配置 schema 与六条校验规则）"
  - [`M3_ACCEPTANCE.md:158`](M3_ACCEPTANCE.md) — 表行 "六条校验规则 \| 全部实现"
  - [`M3_ACCEPTANCE.md:163`](M3_ACCEPTANCE.md) — "六条规则标识符"
  - [`M3_IMPLEMENTATION_PLAN.md:387`](M3_IMPLEMENTATION_PLAN.md) — M3.1 行 "六条校验规则各有正反用例"
  - [`M3_IMPLEMENTATION_PLAN.md:411`](M3_IMPLEMENTATION_PLAN.md) — "六条校验规则各有一个通过用例与一个拒绝用例"
- **不得改动的位置（是"六条验收命令"，不是规则）**：`docs/M3_ACCEPTANCE.md:23`、`:118`、`:487`；`docs/M3_IMPLEMENTATION_PLAN.md:314`、`:394`、`:470`。这些指的是 §3.4 的六条命令，数字正确。
- **冲突**：`RULE_CWD` 是 M3.1 复审（`3407232`）新增的第七条，所有"规则计数"未同步
- **修复建议**：仅改上表八处为「七条」；验收命令相关六处保持不动
- **性质**：这类手写计数无任何自动守护（见 E 节 E-3）

### AUD-04 · S3 · documentation-only · M0

- **文件**：[`M0_ACCEPTANCE.md:5`](M0_ACCEPTANCE.md)「状态 | **待人工验收**」
- **冲突**：[`M1_ACCEPTANCE.md:5`](M1_ACCEPTANCE.md) 写「前置：M0 已通过人工验收」，README 阶段表 M0 为 ✅ 已验收
- **修复建议**：改为「通过」

### AUD-05 · S3 · documentation-only · M2–M3

**（v1.1 已用现场实测重写）**

- **文件**：[`README.md:109-110`](../README.md)
- **文档现值**：「离线套件 **487 项**（Rust 307 / Python 107 / Web 73），其中 **444 项直接执行**、36 项跳过」
- **v1.1 实测**（见 §0.2）：Rust 307 / Python **111** / Web 73，合计 **501**；passed **465**、skipped **36**、failed **0**
- **两处错误**：
  1. Python 数字停在上一次统计（107），实测 111，总数应为 501 而非 487
  2. **原式自身不成立**：487 − 36 = 451 ≠ 444。旧文案里"直接执行"与"跳过"两个数字不是从总数减出来的
- **修复建议**：改为「离线套件 **501 项**（Rust 307 / Python 111 / Web 73），其中 **465 项直接执行**、36 项因未提供服务端而跳过（Python 10、Web 26）」
- **校验方法**：Python 与 Web 的跳过原因不同——Python 是 `QUANT_GRPC_ENDPOINT` 未设；Web 是一个测试文件整体跳过 + 单个用例 `it.skip`。README 若写成"因未提供真实引擎而跳过"对 Web 不准确
- **状态（2026-12-09，D-13-A）**：**已修**。README 改为「511 项（Rust 316 / Python 121 / Web 74），475 项直接执行、36 项跳过」，三项相加自洽，且把此前漏计的 Python 10 项跳过计入总数。

### AUD-06 · S3 · documentation-only · M3

- **文件**：[`TECHNICAL_DEBT.md:48`](TECHNICAL_DEBT.md)（D-21 `open`）；`crates/engine-server/src/server.rs:83`；`crates/engine-server/src/ws/mod.rs:74`
- **冲突**：D-21 的关闭条件（"接线或删除"）已由接线满足，登记未关闭
- **修复建议**：D-21 改 `closed` 并注明关闭 commit

### AUD-07 · S3 · documentation-only · 跨 M2→M3

- **文件**：[`SECURITY.md:374`](SECURITY.md) 小节标题 "Known gaps in M0"；`:381`「No certificate rotation … M3」；`:385`「No secret rotation … M3」
- **冲突**：该节把证书轮换与密钥轮换归属 **M3**，但 [`M3_IMPLEMENTATION_PLAN.md`](M3_IMPLEMENTATION_PLAN.md) §9 的 M3.1–M3.10 无任何轮换任务
- **修复建议**：要么在 M3 计划里补两项，要么改归属到 M4 并登记
- **性质**：跨阶段计划冲突——M2 的承诺在 M3 计划里蒸发

### AUD-08 · S3 · confirmed · M3 分层

- **文件**：[`M3_IMPLEMENTATION_PLAN.md:67`](M3_IMPLEMENTATION_PLAN.md)；`crates/worker-supervisor/Cargo.toml`；`crates/engine-api/src/usecases/mod.rs:55`；根 `Cargo.toml:9,22`
- **设计依据**：计划声明 `engine-server → worker-supervisor → engine-api → engine`
- **实际实现**：`worker-supervisor` 只依赖 `quant-engine`，不依赖 `quant-engine-api`；`HealthProbe` 在 `engine-api` 里，因此 M3.8 想让 supervisor 成为第二个实现必须先加一条依赖边
- **更严重的一点**：全仓库除 `members` 与 `workspace.dependencies` 外，没有任何 crate 依赖 `quant-worker-supervisor`。它被编译、有 16 个测试，但不参与任何运行时路径
- **冲突**：不是缺陷，是"计划的依赖链还没建起来"。当前 crate 是孤儿
- **修复建议**：在 M3.8 任务书里显式写明"新增 `quant-engine-api` 依赖边"，并列为该任务的验收项
- **阻塞后续**：M3.8 之前不阻塞

### AUD-09 · S3 · documentation-only · M3

- **文件**：[`M3_IMPLEMENTATION_PLAN.md:74`](M3_IMPLEMENTATION_PLAN.md)「`engine` 与 `engine-api` **一个字符都不改**。若发现必须改，先停下写 ADR。」
- **冲突**：同文档 §3.1 与 M3.1 任务本身就是在改 `crates/engine/src/config/workers.rs`（926 行），且**没有为此写 ADR**。按该条自己的规则，M3.1 属于"未按约定先写 ADR 就改了 engine"
- **修复建议**：把约束改为"engine 的领域语义与公开类型不改；config 作为装配层可扩展"，或补一份 ADR 说明 config 归 engine 的理由
- **性质**：这是本轮唯一一条"未经批准的设计偏移"候选项；考虑到 M3.1 任务书由用户直接授权，更准确的定性是"计划条款未被兑现，而非实现越界"

### AUD-10 · S2 · confirmed · M3 验收证据

- **文件**：[`M3_ACCEPTANCE.md:107-118`](M3_ACCEPTANCE.md)（§3.4 六条命令）；`:312-317`（现场重跑表四条）
- **设计依据**：§1 条件 5 与 §3.4 末句「六条全绿是必要条件」
- **实际实现**：证据表缺 `npm --prefix web test` 与 `bash scripts/integration.sh`
- **证据**：两处清单直接对不上
- **冲突**：门禁声明与门禁证据不是同一份清单。这不代表那两条没通过（v1.1 实测 web 为 47 passed），但**报告本身没有证明**
- **修复建议**：补两条的本轮实测记录，或把 §3.4 缩到实际执行的四条并说明另两条由 CI 承担
- **阻塞后续**：否

### AUD-11 · S3 · suspected · 测试时序

**（v1.1 精确化：上一版只引用了一处 sleep，实际有两处，性质不同）**

- **文件**：`crates/engine-server/tests/journal_contract.rs:160` 与 `:171`
- **`:160` — 成立**：`for i in 0..5 { publish; sleep(20ms) }`，注释自陈 "Yield so the single writer actually records each event before the next is published; without this the assertion would race the pump."
  - 该用例的断言对象是"容量为 3 的环最终恰好保留 3 条"。若泵慢于 20 ms，两次发布之间可能被合并处理，淘汰次序就会不同——**用时间假设保住了一个关于顺序的断言**
  - 另注：[`M3_ACCEPTANCE.md:104`](M3_ACCEPTANCE.md) 自定规则「不得用 sleep 代替同步原语（超过 100 ms 的固定 sleep 视为不合格）」。20 ms 未越过 100 ms 门槛，但"用 sleep 代替同步原语"这半句是被违反的
- **`:171` — 不成立，属正确写法**：`while Instant::now() < deadline { if journal.len() == 3 { break } sleep(20ms) }` —— 有 5 s 截止与显式失败信息的有界轮询，不是固定等待
- **判断**：`:160` 为 **suspected**（未见假绿证据，20 ms 余量在本地充足）；`:171` 从发现清单中移除
- **修复建议**：把 `:160` 改为发布后轮询 `journal.len()` 达到目标值再发下一条

### AUD-12 · S2 · confirmed（现状缺陷）+ design recommendation（修复设计）· M3–M4

现状缺陷与协议级修复设计见 **§3 整节**。要点：

- `crates/engine-server/src/ws/pump.rs:44-49` 在 `BusError::Lagged` 时只 `warn!`，**不推进也不记录**
- 因此丢失事件既不进 journal，也不占用序号——序号保持连续，无空洞可检测
- `replay_after` 只依据 `last_sequence` / `epoch` / `evicted_before` 判定，三者在丢失期间均未变化 → 误判为可完整恢复
- 「Gap 后无新事件」时 `resume_after == last_sequence` → **错误返回 `UpToDate`**
- 已登记为 [`TECHNICAL_DEBT.md:40`](TECHNICAL_DEBT.md) D-13（P1，open），R-10 明确"M3.4 之前必须关"

### AUD-13 · 已撤回 · v1.1

**上一版把 `crates/engine/src/error.rs:206,215` 的 `.expect("build.rs must inject QUANT_GIT_SHA")` / `.expect("build.rs must inject QUANT_BUILD_TIME")` 判为生产 panic 路径，这是误判。**

- `crates/engine/src/error.rs:196` 起是 `#[cfg(test)] mod tests`，`:197` 是 `mod tests {`。这两个 `expect` 位于测试内，紧跟其后的 `assert!(!sha.is_empty(), ...)` 也证明它是断言构建元数据被注入，而非生产错误路径
- 生产代码中不存在同类 `expect`
- **结论**：本条撤回，不计入发现总数，也不再出现在 F、E 两节

### AUD-14 · S3 · documentation-only · M0

- **文件**：[`DATA_SCHEMA.md:3`](DATA_SCHEMA.md)
- **实际实现**：`Status: design only. M0 reads and writes no database and no data file.`
- **判断**：内容仍准确（至今确实没有数据库），但阶段标签停在 M0
- **修复建议**：把"stage"与"status"分开写

---

### AUD-15 · S2 · confirmed · M3 协议协商

- **文件**：[`error.rs:126-138`](../crates/engine/src/error.rs)、[`session.rs:318`](../crates/engine-server/src/ws/session.rs)
- **实际实现**：gRPC 的 `ProtocolRevision::check` 要求 `client.major == self.major && client.minor <= self.minor`（`error.rs:132`），即**拒绝比自己更新的 minor**；WebSocket 握手只用 `revision.major == ProtocolRevision::CURRENT.major`（`session.rs:318`），**完全忽略 minor**。
- **判断**：同一个二进制在两条入口上执行两套不同的相容规则。`crates/engine-server/tests/protocol_compat.rs:110` 的 `a_newer_client_minor_is_refused_rather_than_mis_handled` 只守护 gRPC 一侧，WS 侧没有等价断言。后果不是理论性的：若将来用 minor 表达任何能力（例如 Gap 支持），WS 客户端会绕过该门槛，gRPC 客户端却被拒绝。
- **修复建议**：让 `session.rs` 显式调用 `ProtocolRevision::CURRENT.check(revision)`，或（本轮推荐）**不把能力绑定到 minor**，改用 `Hello.features` 显式声明（见 `JOURNAL_GAP_PROTOCOL.md` §5.3）。无论选哪条，都必须为 WS 侧补一条与 `protocol_compat.rs:110` 对称的测试。
- **关联**：`JOURNAL_GAP_PROTOCOL.md` §5.2、§12 风险 4

### AUD-16 · S3 · confirmed · M3 频道过滤

- **文件**：[`session.rs:549-570`](../crates/engine-server/src/ws/session.rs)、[`channels.rs:41-55`](../crates/engine-server/src/ws/channels.rs)
- **实际实现**：`message_channel()` 把 `Welcome` / `Error` / `Pong` / `Ack` / `GoingAway` 一律映射到 `Channel::System`；实时路径 `message_in()`（`:568-570`）与重放闭包（`:322-324`）都按订阅集合过滤。`channels::normalize()`（`:41-55`）只保留请求的频道，只有请求为空时才回落到 `{HEALTH, SYSTEM}`。
- **判断**：**订阅了非 `SYSTEM` 频道的客户端收不到控制帧**。具体地，`Hello.subscribe = [CHANNEL_LOG]` 的客户端不会收到 `Pong`、`Ack`、`GoingAway` 与 `Error`——心跳应答被静默丢弃，客户端只能靠超时判死。这是"控制帧被当业务帧过滤"的既有缺陷；Gap 若照抄该映射，会以同样方式消失。
- **未暴露的原因**：仓库当前唯一的 Web 客户端订阅 `{HEALTH, LOG, SYSTEM}`（[`usePlatformConnection.ts:98`](../web/src/hooks/usePlatformConnection.ts)），恰好包含 `SYSTEM`，因此从未触发。这是"配置恰好掩盖缺陷"，不是"缺陷不存在"。
- **修复建议**：引入 `is_control()` 谓词，控制帧不受业务频道过滤；重放与实时两条路径共用同一谓词，避免再次分叉。见 `JOURNAL_GAP_PROTOCOL.md` §3.3。
- **关联**：`JOURNAL_GAP_PROTOCOL.md` §3.1–3.3、测试矩阵第 12 项

### AUD-17 · S3 · confirmed · M3 协议缺口

- **文件**：[`events.proto:168-186`](../proto/quant/v1/events.proto)、[`session.rs:395-407`](../crates/engine-server/src/ws/session.rs)
- **实际实现**：`Welcome` 只有 `replayed_from`（"本次重放的第一帧"），**没有"重放的最后一帧"**。而重放帧是在握手阶段逐条写出（`session.rs:395-407`），之后才进入主循环接收实时帧。
- **判断**：客户端无法判断"重放何时结束、实时何时开始"。两个直接后果：(1) 客户端状态机无法定义 `replay_pending → live` 的转换点；(2) 若客户端在重放途中把 `resume_after` 推进到某条重放帧，而该帧之后紧接实时帧，客户端无法确认自己是否已经越过重放边界。当前实现"能工作"仅因为客户端把重放帧和实时帧按同一方式处理（`pushChannel.ts:396-402` 对两者一视同仁地 `advanceTo`），但这使"重放阶段"在客户端不可观测。
- **修复建议**：`Welcome` 增加 `uint64 replayed_through = 9`，服务端以握手时的 `last_sequence` 取值；客户端在 `sequence >= replayed_through` 后进入 `live`。见 `JOURNAL_GAP_PROTOCOL.md` §6.1。
- **关联**：`JOURNAL_GAP_PROTOCOL.md` §6.1、§6.3

### AUD-18 · S1 · confirmed · M3 活锁

- **文件**：[`session.rs:327`](../crates/engine-server/src/ws/session.rs)、[`hub.rs:223`](../crates/engine-server/src/ws/hub.rs)
- **实际实现**：`handshake()` 对**所有**客户端调用 `replay_after(...)`，包括 `resume_after == 0` 的全新客户端。而 `replay_after` 的第一个淘汰判定是 `if resume_after < self.evicted_before { return Replay::Unavailable { .. } }`。
- **判断**：当 `evicted_before > 0`（Journal 曾经淘汰过任何条目）时，`0 < evicted_before` 恒成立，全新客户端被判为 `Unavailable`，`Welcome.resync_required = true`。客户端按 D-30 契约清零重连后又得到同样的答复——**这是活锁**，且它不是理论推演：`journal_contract.rs:134` 的 `the_configured_journal_capacity_reaches_the_ring` 已经制造了 `evicted_before > 0` 的状态，只是没有在该状态之后再握手。
- **为什么现有测试没抓到**：`push_channel.rs:196` 的 `assert!(!welcome.resync_required, "a fresh session needs no resync")` 只在**空** Journal 上验证；它守住了"空环不误报"，但没守住"淘汰后不误报"。
- **修复建议**：`resume_after == 0` 必须**先于**淘汰判定短路为 `Fresh`，并另用 `history_complete` 表达"你拿到的历史因保留策略而残缺"。见 `JOURNAL_GAP_PROTOCOL.md` §4.3.1–4.3.4。
- **关联**：`JOURNAL_GAP_PROTOCOL.md` §4.3.2、测试矩阵第 2 项
- **状态（2026-12-09，D-13-B）**：**服务端已闭合**。`history_complete` 现在到达客户端两条路径：`Welcome.history_complete`（11）与 `ReplayComplete`（`ServerMessage` oneof 14）。回归测试 `a_resume_without_a_scope_reports_incomplete_history`。客户端"收到 `false` 后做什么"仍未实现，属 D-30，因此 AUD-18 在消费侧保持 `open`，但不阻塞 D-13 的服务端解除条件。

### AUD-19 · S2 · confirmed · 重复投递

- **文件**：[`session.rs:106`](../crates/engine-server/src/ws/session.rs)、[`session.rs:110`](../crates/engine-server/src/ws/session.rs)、[`session.rs:131`](../crates/engine-server/src/ws/session.rs)、[`pushChannel.ts:396-402`](../web/src/api/pushChannel.ts)
- **实际实现**：会话在读 `Hello` **之前**就 `frames.subscribe()`（`:106`），随后 `read_hello()`（可能因网络延迟任意长）与 `handshake()`（内部才快照 `replay_after`）。
- **判断**：该窗口内被 pump 发布的帧既在重放快照里，也已经在会话的总线缓冲中——**同一帧被投递两次**。客户端 `case "event"` 对 `decoded.sequence` 不做去重就调用 `onEvent`，因此业务消费者会看到重复事件。`advanceTo` 只保护恢复位置，不保护消费者。
- **后果范围**：重复应用（幂等事件无害，非幂等事件有害）。当前事件类型都是状态快照类（Health/Log），观察不到伤害；但这不能作为"所以没关系"的理由——它是由实现顺序决定的契约缺口。
- **修复建议**：~~`Welcome` 增加 `replayed_through`~~ —— 该方案在第五轮被撤回（它无法区分"重放为空"与"重放末尾恰为最后一帧"）。**实际采用**：订阅延后 + 桥接快照 + `ReplayComplete` 边界，见 `JOURNAL_GAP_PROTOCOL.md` §6.1。
- **状态（2026-12-09，D-13-B）**：**已闭合**。`session.rs` 不再在读 `Hello` 之前订阅：初始重放成功后才 `frames.subscribe()`，随后按 `bridge_snapshot(through, keep)` 逐帧补发 `(through, ...]`，实时分支再以 `sequence <= through` 丢弃重复（R-01）。回归测试 `the_recovery_boundary_does_not_duplicate_live_frames`。
- **关联**：`JOURNAL_GAP_PROTOCOL.md` §1.3 P-6、测试矩阵第 12 项

### AUD-20 · S2 · confirmed（机制）/ suspected（可达性）· 单连接内序号与投递顺序不一致

- **文件**：[`hub.rs:130-133`](../crates/engine-server/src/ws/hub.rs)、[`session.rs:148`](../crates/engine-server/src/ws/session.rs)、[`pushChannel.ts:410-418`](../web/src/api/pushChannel.ts)
- **实际实现**：`reserve()` 只推进 `last_sequence` 且**不 publish**，其结果由会话在自己的任务里直接写 socket；而业务帧经 `frames.publish()` 到 `broadcast`。会话是一个 `select!` 循环，"客户端帧"与"总线帧"是两个竞争分支。
- **判断**：当 `Ping` 分支先被选中时，会话立即 `reserve()` 并发送 `Pong(seq N+1)`；此时总线里可能存有序号更小的 `Event(seq N)` 尚未被取出。客户端 `advanceTo` 只前进不后退，`lastSequence` 会停在 `N+1`；若此刻断线，`resume_after = N+1`，而 `replay_after` 的过滤条件是 `sequence > resume_after`——**序号 N 的帧永远不会被重放**。这是与 D-13 同类的静默丢帧，但成因是投递乱序而非入队溢出。
- **可达性**：`suspected`。需要一个 `Ping`/`Subscribe` 恰好落在 `push` 与 `publish` 之间，当前无任何测试覆盖，也没有人为复现。但代码中**不存在任何阻止它发生的机制**（没有连接级发送队列、没有序号排序、没有单调屏障）。
- **修复建议**：根除 `reserve()`——控制帧 `sequence = 0`，`advanceTo(0)` 已是 no-op。这是 `JOURNAL_GAP_PROTOCOL.md` 的**方案 D**。若拒绝方案 D，则必须新增连接级发送顺序屏障与 `gap_watermark` 双保险。
- **状态（2026-12-09，D-13-A/B）**：**已闭合**。`reserve()` 与 `record()` 均已删除，控制帧 `sequence = 0`；`Welcome.sequence` 不再冒充位置，`resume_after` 只索引 Journal。`events.proto:76-77` 的注释已改写为"正号只由 Journal 分配，控制帧为 0"。
- **关联**：`JOURNAL_GAP_PROTOCOL.md` §1.3 P-5、§4.5、测试矩阵第 7、22 项

---

### AUD-21 · S3 · confirmed · M3

- **文件**：[`events.proto:76-77`](../proto/quant/v1/events.proto)、[`events.proto:107`](../proto/quant/v1/events.proto)、[`session.rs:359`](../crates/engine-server/src/ws/session.rs)、[`hub.rs:223-232`](../crates/engine-server/src/ws/hub.rs)
- **实际实现**：`ServerMessage.sequence` 的字段注释写的是 "Stream position, 1-based and strictly increasing per connection stream. Reconnecting clients send the last value they processed in `Hello.resume_after`。"，而 `Welcome.sequence` 由 `reserve()` 按连接分配、与全局 Journal 无关；`Hello.resume_after` 却被 `replay_after` 拿去和**全局** `last_sequence` / `evicted_before` 比较。
- **判断**：这是一个字段同时被当作两个空间的坐标。`Welcome.sequence`（连接私有）被客户端当作 `resume_after`（全局）回传，等于用一条连接的私有偏移去索引一个全局数组。当前不产生错误，只因 `replay_after` 用 `>` 而非 `==`，且环为空时 `UpToDate` 分支恰好吸收了这个值——**正确性来自比较运算符的宽松性，不是设计**。
- **为什么不是 AUD-20 的重复**：AUD-20 是**运行时**的投递乱序后果；AUD-21 是**契约**层面的语义错配。即使侥幸不发生乱序，字段注释仍然在误导实现者。
- **修复建议**：方案 D 直接消除它（`Welcome.sequence = 0`，`advanceTo(0)` 是 no-op）。同时修正 `events.proto:76-77` 的注释，明确"正号只由 Journal 分配，控制帧为 0"。
- **状态（2026-12-09，D-13-A）**：**已闭合**。`welcome.sequence` 恒为 `SEQUENCE_CONTROL = 0`；`ServerMessage.sequence` 的注释与 `Hello.resume_after` 的注释现在都指向同一个全局 Journal。
- **关联**：`JOURNAL_GAP_PROTOCOL.md` §1.4、§9.6、ADR-0016 §3

---

## 3. AUD-12 协议级修复设计

> **⚠ v1.2 修订说明：本节已被第三轮复核部分推翻，保留作历史记录。**
>
> 被推翻的两处结论：
>
> 1. **§3.2 方案 B 的范围语义错误。** 初稿写"Gap 帧落在最后一个丢失序号上，`from = last + 1`、`to = last`"。但 `pump.rs:44-49` 的 `Lagged` 分支不调用 `push`，**丢失的事件从未获得任何序号**，因此不存在"最后一个丢失序号"。正确语义是以"已记录位置"锚定的 `after_sequence` + `lost_count`，见 `JOURNAL_GAP_PROTOCOL.md` §4.2。
> 2. **§3.2 论证理由错误。** 初稿称方案 B 的好处是"编号保持连续、不破坏既有契约"。但 `reserve()`（`hub.rs:130-133`）让控制帧共享同一计数器却不入环，**编号本来就从不连续**（`Welcome`/`Pong`/`Ack`/`GoingAway` 各自占号）。用连续性作为判据必然误报，见 `JOURNAL_GAP_PROTOCOL.md` §1.3 P-2/P-3。
>
> 仍然成立的部分：§3.1 的现状缺陷描述、§3.4 的客户端"四条带偏"分析、§3.5 单写者原则。
>
> 修订后的完整设计见 [`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md)，冲突处以该文档为准。本节不再更新。

### 3.1 问题模型

#### 3.1.1 `BusError::Lagged` 的触发条件

`pump.rs:38` 用 `app.events().subscribe()` 拿到 `tokio::sync::broadcast::Receiver`。broadcast 是固定容量的环形缓冲；接收者落后超过容量时，`recv()` 返回 `Err(Lagged { skipped })`，其中 `skipped` 是被覆盖掉的条数。

触发条件因此有三个，缺一不可：环满、某接收者在该环上落后超过容量、且后续仍有发布。生产上对应"泵任务被调度延迟/阻塞一段时间"。

#### 3.1.2 丢失的事件为什么没有进入 Journal

`pump.rs:41-49` 只在 `Ok(event)` 分支调用 `record_and_publish`（`:65-76`），后者调用 `journal.push(...)`。`Lagged` 分支（`:44-49`）只写了 `warn!`，**没有任何 journal 调用**。

所以被覆盖的事件从未经过 `push()`，从未入环，也从未被任何人观察到内容。

#### 3.1.3 Journal 序号为什么仍可能连续

`hub.rs:109` 是 `self.last_sequence = self.last_sequence.saturating_add(1)`，即序号在**`push()` 内部**、由"被记录成功的帧"驱动。

于是序号的语义是**"已记录帧的计数"**，不是"事件计数"。丢失的 N 个事件根本没走到 `push()`，序号自然一个都不涨——下一条成功记录的事件直接拿到 `last+1`。

**这一点比"会跳号"更糟**：不是"客户端看到跳号可以推断丢失"，而是"编号上完全无痕"。

#### 3.1.4 `replay_after()` 为什么可能误判为可完整恢复

`hub.rs:195-237` 的判定只看四个量：`epoch`、`resume_after`、`last_sequence`、`evicted_before`。丢失期间四个量全都未变，于是：

- `resume_after > last_sequence`？否
- `resume_after == last_sequence`？**是 → 提前返回 `UpToDate`**（此分支在 `:216`，早于任何淘汰判定）
- `resume_after < evicted_before`？否（没有淘汰）
- 否则 → `Messages(entries.filter(seq > resume_after))`

在"丢失后仍有新事件"的情形下，返回的是从 `last+1` 开始的连续帧，客户端得到的序号恰好接续它自己的位置——**看起来完美可恢复**。

#### 3.1.5 客户端为什么可能收到"已最新"但数据不完整

两条独立路径：

1. **`UpToDate` 路径**：丢失后没有任何新事件发布时，`last_sequence` 停留在丢失前的值，客户端重连带 `resume_after == last_sequence`，`:216` 直接返回 `UpToDate`。
2. **`Messages` 空集路径**：若存在按频道过滤（`:192-193` 的 `keep`），`Messages` 可能为空数组；`session.rs:333-336` 把空数组当作 `(false, 0, vec![])`，`resync_required=false`。**契约上"空 Messages"与"真的没有遗漏"不可区分。**

#### 3.1.6 四类"缺失"必须分开

| 类别 | 触发 | 是否可检测 | 现状处理 |
| --- | --- | --- | --- |
| **① EventBus 丢失** | pump 收到 `Lagged` | **不可检测** | 仅 `warn!`，无任何协议信号（**AUD-12 本体**） |
| **② Journal 淘汰** | 环容量不足，挤出旧条目 | 可检测 | `evicted_before` 水位 → `Unavailable{oldest}`（`hub.rs:223-227`） |
| **③ 客户端断线期间的事件缺失** | 客户端离线 | 可检测 | 泵持续记录，重连靠 `replay_after` 补齐（`pump.rs:11-15` 的设计意图） |
| **④ Epoch 变化** | 进程重启 | 可检测 | `hub.rs:201-208` → `Unavailable{oldest:0}` |

另有一类**不是丢失**的编号空洞：`hub.rs:130-133` 的 `reserve()` 为每连接控制帧（Welcome / Ack / Pong）分配序号但不入环。这类空洞只出现在该连接自己的流上，客户端必然已收到，**不需要也不应该**被当成 gap。

**结论：① 是唯一既不检测也不上报的类别，且它会伪装成"完整"。**

### 3.2 Gap 契约方案对比

#### 方案 A：编号跳号

`Lagged{skipped}` 时把 `last_sequence` 推进 `skipped`，但不记录任何条目。

| 维度 | 评价 |
| --- | --- |
| 数据完整性保证 | 弱。仅"编号有洞"这一线索，且依赖客户端主动校验连续性 |
| 序号语义 | 从"已记录帧计数"变为"事件计数"；与 `reserve()` 的控制帧编号混在同一空间，语义更复杂 |
| 重放兼容性 | 不可靠。`entries` 里仍是从 `last+1` 开始的条目，`filter(seq > resume_after)` 返回的帧序号不接续，但服务端**仍返回 `Messages` 且 `resync_required=false`** |
| 客户端改动 | 必须新增连续性校验；当前 `pushChannel.ts` 无此校验 |
| 单写者约束 | 仍需 `&mut`，可满足 |
| 存储开销 | 0 |
| 失败恢复能力 | 无。不能自愈，只能整体重同步 |
| 协议向后兼容性 | 破坏"序号连续"这一既有隐含契约，旧客户端静默漏数据 |

**额外致命点**：丢失后若无新事件，`last_sequence` 被推进后 `resume_after < last_sequence`，`Messages` 过滤结果为空数组 → `resync_required=false`。**A 方案单独使用仍然产生"空集即完整"的假象。** 这正是"简单跳号不足以解决问题"的实证。

#### 方案 B：显式 Gap 记录（journaled gap frame）

`Lagged{skipped}` 时，在单个临界区内：`from = last+1`，`last += skipped`，`to = last`，并向环里推入一个 **Gap 帧**，其 `sequence = to`，载荷含 `{from_sequence, to_sequence, lost_count, reason}`。

| 维度 | 评价 |
| --- | --- |
| 数据完整性保证 | 强。丢失范围被显式表述，服务端与客户端都能判定 |
| 序号语义 | 保持"已记录帧计数"不变——Gap 帧本身是一条被记录的帧，占 `to`。**编号仍然连续**，不破坏既有契约 |
| 重放兼容性 | 优。Gap 帧就在环里，`replay_after` 无需额外索引即可把它交给客户端；被淘汰后由 `evicted_before` 兜底 |
| 客户端改动 | 新增一种 `body` 分支；未知类型降级为重同步 |
| 单写者约束 | 完全满足——只有泵能看到 `Lagged` |
| 存储开销 | 每条 Gap 一帧，O(1) |
| 失败恢复能力 | 可定位、可审计、可指示重同步 |
| 协议向后兼容性 | `server_message.Body` 是 oneof，新增变体属加法；**需协议 minor 版本提升**，且客户端必须把"未知 body"当重同步而非忽略 |

#### 方案 C：连续性水位（不可恢复标记）

维护 `gap_watermark`，凡是 `resume_after < gap_watermark` 一律 `Unavailable`。

| 维度 | 评价 |
| --- | --- |
| 数据完整性保证 | 中。只能回答"能不能完整恢复"，不告诉丢了什么 |
| 序号语义 | 不变 |
| 重放兼容性 | 过度保守：任何早于最近 gap 的位置都被判不可恢复，哪怕它只差几个正常事件 |
| 客户端改动 | 0（复用 `resync_required`） |
| 单写者约束 | 满足 |
| 存储开销 | O(1) |
| 失败恢复能力 | 可恢复但信息不足，无法审计"丢了多少、什么范围" |
| 协议向后兼容性 | 完全兼容 |

#### 推荐：B，并把 C 降级为可选只读摘要

**理由：**

1. **B 修好了"空集即完整"**——Gap 帧本身在环里，`Messages` 不再为空，`resync_required` 可以如实置位。
2. **B 保持编号连续**，因此不破坏任何既有客户端契约，也不需要客户端新增连续性校验（A 的强制要求）。
3. **B 让 `UpToDate` 分支自然失效**：丢失后 `last_sequence` 已被推进到 `to`，客户端带着旧位置重连时 `resume_after < to`，`:216` 的 `UpToDate` 分支不会被命中。
4. **B 的可审计性**是 C 给不出的：`lost_count` 与 `from/to` 可进日志与指标。
5. **C 仍有价值但降级**：无需单独维护 `gap_watermark`——把"环里最老的 Gap 帧"读出来就是水位；若嫌扫描昂贵，可缓存 `last_gap_to` 作为 O(1) 快路径。

**关于"是否允许 coalesce"**：不合并已发布的帧（已推送的内容不可改写）。多次 `Lagged` 各产生一帧；后一帧的 `from` 自然等于前一帧的 `to + 1`。若泵长期落后，Gap 帧本身会挤占环容量——这是正确的压力信号，不应掩盖。

### 3.3 `replay_after()` 行为契约

下表为**契约定义**（当前实现只满足第 1、3、5、6、10、11 行）。

记 `p = resume_after`，`L = last_sequence`，`E = evicted_before`，`G = 环内最早未越过的 Gap 区间 [f,t]`。

| # | 情形 | 条件 | 返回值 | 客户端动作 |
| --- | --- | --- | --- | --- |
| 1 | 正常连续 | `E ≤ p < L`，中间无 Gap | `Messages(非空)` | 顺序应用 |
| 2 | EventBus 丢失，恢复点在 Gap 之前 | `p < f ≤ t` | `Messages` 以 Gap 帧开头 | **必须重同步** |
| 3 | 恢复点在 Gap 范围内 | `f ≤ p < t` | `Messages` 含该 Gap 帧（因 `t > p`） | **必须重同步** |
| 4 | 恢复点在 Gap 之后 | `p ≥ t` 且后续无 Gap | `Messages` 或 `UpToDate` | 正常应用 |
| 5 | Journal 淘汰导致不可用 | `p < E` | `Unavailable{oldest}` | 重同步 |
| 6 | Epoch 不一致（含缺 epoch） | `p > 0 && epoch ≠ E` | `Unavailable{oldest:0}` | 重同步 |
| 7 | **Gap 后暂无新事件** | `p < t == L` | `Messages([Gap])` | **必须重同步**（不得 `UpToDate`） |
| 8 | 连续多个 Gap | `p` 早于两个 Gap | `Messages` 含多个 Gap 帧，按序号递增 | 取第一个即重同步 |
| 9 | Gap 与淘汰交叉 | `p < E` 且存在 Gap | `Unavailable`（淘汰优先，因其时间上更早） | 重同步 |
| 10 | 已越过一切 Gap 且无新事件 | `p == L` | `UpToDate` | 无动作 |
| 11 | 位置超出本进程已发行范围 | `p > L` | `Unavailable{oldest:0}` | 重同步 |

**对"没有新事件时是否可能错误返回 `UpToDate`"的直接回答：**

- **当前实现：会。** `hub.rs:216-218` 的 `resume_after == last_sequence → UpToDate` 位于所有 gap 判定之前，而 `Lagged` 分支（`pump.rs:44-49`）不推进 `last_sequence`，于是丢失后该分支恰好成立。
- **采用 B 之后：不会。** 丢失会把 `last_sequence` 推进到 `to`，客户端带旧位置重连必然 `p < L`，直接跳过 `:216` 分支，落入第 7 行。

**对"空 Messages 与真的没有遗漏不可区分"的回答**：B 之后仍然存在 `Messages(vec![])` 的可能（`keep` 过滤把全部命中项滤掉）。契约上必须把它定义成"**本订阅频道无新增**"，而**不是**"无遗漏"；遗漏由 Gap 帧表述。这条必须写进 `events.proto` 注释与客户端实现。

### 3.4 客户端恢复契约

**现状（v1.1 实测，`web/src/api/pushChannel.ts`）**：

- `:357-367` —— 只在 **epoch 变化**时 `this.lastSequence = 0n` 并调用 `options.onResync?.(decoded.epoch)`
- `:375` —— `decoded.resyncRequired` **只用于拼日志字符串**，不改变任何状态
- 因此：**服务端在 `session.rs:337-346` 置 `resync_required=true` 时，客户端不会清空缓存、不会通知消费者**，只是打一行日志然后接着用旧 `lastSequence` 应用后续帧

这是与 AUD-12 同源的**客户端侧 confirmed 缺陷**，且它独立存在：即使服务端把 Gap 修对，当前客户端也不会响应。

**目标契约：**

| 要求 | 设计 |
| --- | --- |
| 收到 Gap 或不可恢复结果时停止应用增量 | 立即置 `resyncRequired=true`，后续帧暂存丢弃（不应用），直到重同步完成 |
| 清除或标记本地同步状态 | `lastSequence = 0n`；事件缓存标记 `incomplete`；向 UI 暴露 `resyncRequired` |
| 如何发起完整快照同步 | **设计缺口**：当前 proto 只有 `GetVersion` / `Negotiate` / `GetHealth` / `Ping` / `Echo` / `StreamHealth`，**没有任何快照 RPC**（`proto/quant/v1/system.proto:101-111` 已核对）。建议在后续阶段新增 `GetEventSnapshot`，本轮不设计其字段 |
| 防止旧事件覆盖新快照 | 以 `epoch + connectionId` 作为代际标记；跨代际的帧一律丢弃 |
| 恢复增量订阅 | 以新连接的 `Welcome.sequence` 为新起点 |
| 避免重复应用 | 只接受 `sequence > lastSequence`；Gap 帧自身的序号计入已消费 |

**必须如实声明**：由于不存在快照同步，当前"重同步"只能做到"清空本地并从此之后重来"，**重同步窗口内发生的事件会被永久丢弃且不被告知**。这是**设计缺口**，不得假设已有机制填补。

### 3.5 单写者与并发安全

**现状核实**：编号分配并非严格单写者。

- `push()`（记录帧）由泵调用：`pump.rs:72`
- `reserve()`（控制帧占号，不入环）由会话调用：`session.rs:360`（Welcome），Ack / Pong 同理
- 两者都要 `&mut EventJournal`，由 `SharedJournal` 的互斥锁串行化

因此准确表述是：**"journal 内容单写者 + 编号受控预留者"**。设计必须建立在这个事实上。

| 约束 | 设计 |
| --- | --- |
| Gap 由谁创建 | **只能由泵**——它是唯一观察 `BusError::Lagged` 的地方（`pump.rs:44`） |
| Gap 与正常事件如何排序 | 同一 `&mut` 临界区内完成"推进 `last_sequence` + 入环"，与 `push()` 天然互斥有序 |
| 是否允许其他组件分配序号 | 只有 `reserve()` 允许，且仅限每连接控制帧；**禁止**任何组件用 `reserve()` 伪造或跳过事件 |
| 连续性状态如何原子更新 | `from` / `to` / 入环三件事必须在同一临界区；不得分两次加锁 |
| 多次 Lagged 如何合并 | 不合并已发布帧；每次 `Lagged` 各出一帧，`from` 自动接续前一帧的 `to + 1` |
| Gap 记录自身是否可能被淘汰 | 可能。淘汰后由 `evicted_before ≥ to` 兜底为 `Unavailable`，语义仍然正确（但丢失范围的信息随帧消失） |

### 3.6 测试设计矩阵

下表为设计建议，**本轮不新增任何测试**。

| # | 用例 | 前置状态 | 操作 | 预期结果 |
| --- | --- | --- | --- | --- |
| T1 | Lagged 后后续事件不得被误判为完整历史 | 环容量小，泵订阅后不消费 | 触发 `Lagged{skipped:5}`，随后发布 1 条事件 | `replay_after(p_before_gap)` 返回的帧序列含 Gap 帧；`resync_required` 为 true 或首帧即 Gap |
| T2 | Gap 前的恢复点必须发现 Gap | 同上，客户端位置 `p < f` | `replay_after(p)` | 首帧为 Gap，且 `from = p+1`、`lost_count == skipped` |
| T3 | Gap 范围内的恢复点必须要求重同步 | 客户端位置 `f ≤ p < t` | `replay_after(p)` | 返回含 Gap 帧；不得返回 `UpToDate` |
| T4 | Gap 之后的恢复点可恢复 | 客户端位置 `p ≥ t` | `replay_after(p)` | 返回正常 `Messages`，不含该 Gap 帧 |
| T5 | **Gap 后无新事件不得返回 `UpToDate`** | 触发 `Lagged` 后不发布任何事件 | `replay_after(p_before_gap)` | 返回 `Messages([Gap])`；**断言不是 `UpToDate`** |
| T6 | 多个 Gap 行为正确 | 连续触发两次 `Lagged` | `replay_after(p_before_both)` | 两个 Gap 帧按序号递增；`from₂ == to₁ + 1` |
| T7 | Gap 与淘汰边界交叉 | 环满 + `Lagged` + 继续发布直至淘汰 Gap 帧 | `replay_after(p)` | 返回 `Unavailable{oldest}` |
| T8 | Epoch 变化 | 新建 journal（新 epoch） | 用旧 epoch 的 `p` 请求 | `Unavailable{oldest:0}` |
| T9 | 实时推送与断线重连结果一致 | 一个活跃会话 + 一个断线会话同时经历同一 `Lagged` | 分别收集帧序列 | 两者看到的 Gap 帧 `from/to/lost_count` 完全一致 |
| T10 | 序号单调性与单写者约束 | 并发：泵发布 + 会话 `reserve()` | 收齐所有帧 | 序号严格递增；无重复；Gap 帧不破坏单调性 |
| T11 | 空 Messages 不等于完整 | `keep` 过滤掉全部命中项 | `replay_after(p)` | 返回 `Messages([])`；文档与实现都明确它表示"本频道无新增"，不是"无遗漏" |

**另需一条守护性测试**（对应 E-3 的系统性建议）：断言 `RULE_*` 常量个数与文档中声明的规则条数相等，防止计数再次漂移。

---

## 4. AUD-02：CI 平台覆盖建议

> 只提方案，不改 Workflow。

### 4.1 现状核对

- 四个 job 全部 `windows-latest`（`ci.yml:29,63,120,163`）
- `eefdda3` 的真实变更：Rust job 从 `matrix.os: [ubuntu-latest, windows-latest, macos-latest]` 降为单 `windows-latest`；Python / Web / End-to-end 三个 job 从 `ubuntu-latest` 改为 `windows-latest`
- 全仓 `#[cfg(unix)]` 共 4 处（`main.rs:100`、`real_process.rs:38,237,711`），在 Windows 上**不参与编译**
- M3.4 起要真实 spawn 子进程：信号（SIGTERM/Ctrl+C）、进程组、`wait` 语义、退出码约定、孤儿进程回收——每一项在 unix 与 Windows 上行为都不同

### 4.2 最小成本方案

**保留 Windows 现有四个 job 不动**，新增**一个** Linux job：

| 项 | 建议 |
| --- | --- |
| Job 名 | `rust-linux` |
| `runs-on` | `ubuntu-latest` |
| 步骤 | checkout → 安装 Rust → **显式安装 protobuf 工具链** → `cargo test --workspace` |
| 不做什么 | 不跑 fmt（平台无关，Windows 已覆盖）、不跑 clippy（同上）、不跑 Python/Web/E2E（与平台无关） |
| 预计成本 | 单次约 5–7 分钟；仅 `Cargo.lock` 变化或 Rust 路径变更时才可能失败 |
| 为何要显式装 protoc | 不能依赖 runner 镜像预置；用 `apt-get install -y protobuf-compiler` 或 setup-protoc action，与 Web job 的 `Install protobuf toolchain` 步骤保持同一依赖假设 |

### 4.3 是否需要 macOS

**不必。** 全仓没有任何 `cfg(target_os = "macos")` 分支（`grep -rn "cfg(target_os" crates/` 零命中），也没有 macOS 专有 API。需要区分的只有 unix 与 Windows 两个族，Linux 覆盖前者。恢复 macOS 只增加成本、不增加证据。

### 4.4 Unix 特有测试必须在哪个平台执行

| 测试 | 位置 | 必须在 |
| --- | --- | --- |
| SIGTERM 优雅退出（`GRACEFUL_TIMEOUT` 路径） | `real_process.rs:237` | **Linux**（或任意 unix） |
| 信号不可用时的降级行为 | `real_process.rs:711` | **Linux** |
| 引擎的 SIGTERM handler | `main.rs:100` | 编译期即需要 unix |
| `tls_e2e` / `push_channel` / `journal_contract` | 对应 `tests/*.rs` | 双平台皆可（无 cfg 分支），Linux 上跑一遍等于免费回归 |

### 4.5 与 M3.4 的关系

若决定**不**恢复 Linux job，则 M3.4 任务书必须显式写明：unix 路径在当前 CI 下无证据，并在验收时说明如何补测（例如在 Linux 容器内手工执行 `cargo test --workspace` 并附记录）。**"默认 Windows 绿即通过"是不能接受的替代。**

---

## 5. 其它发现的复核结果

| 编号 | v1.0 判定 | v1.1 复核 | 说明 |
| --- | --- | --- | --- |
| AUD-01 | 成立 | **仍成立** | `ARCHITECTURE.md:3` 仍为 M0；crate 清单仍缺三个 |
| AUD-02 | 成立 | **仍成立，且事实更精确** | 三个 job 原来就是 ubuntu-only，不止 Rust job 变化 |
| AUD-03 | 成立 | **成立但引用需收窄** | 规则计数 8 处需改；"六条验收命令"6 处不得改 |
| AUD-04 | 成立 | **仍成立** | `M0_ACCEPTANCE.md:5` 未变 |
| AUD-05 | 成立 | **已用实测重写** | Python 107→111；总数 487→501；原算式 487−36≠444 |
| AUD-06 | 成立 | **仍成立** | `TECHNICAL_DEBT.md:48` 仍为 open |
| AUD-07 | 成立 | **仍成立** | `SECURITY.md:381,385` 仍指 M3，M3 计划仍无轮换任务 |
| AUD-08 | 成立 | **仍成立** | `worker-supervisor` 仍只依赖 `quant-engine` |
| AUD-09 | 成立 | **仍成立，定性更准** | 该条自带"须先写 ADR"，M3.1 未写 ADR 即改了 engine |
| AUD-10 | 成立 | **仍成立** | 六条 vs 四条的证据差依旧 |
| AUD-11 | 成立 | **收窄** | 仅 `:160` 成立；`:171` 是有界轮询，移出清单 |
| AUD-12 | 成立 | **成立，并新增 §3 完整设计** | 另发现客户端不响应 `resyncRequired`（3.4） |
| AUD-13 | 成立 | **撤回（误报）** | 位于 `#[cfg(test)]`，非生产路径 |
| AUD-14 | 成立 | **仍成立** | `DATA_SCHEMA.md:3` 未变 |

---

## 6. 第三轮复核结论摘要（v1.2）

> 完整规范见 [`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md)。本节只记录**推翻了什么、新增了什么**。

### 6.1 序号分配模型的三个新事实（本轮首次系统描述）

复核发现初稿的多数错误源于**没有先描述序号是怎么分配的**。代码证实：

| 编号 | 事实 | 证据 |
| --- | --- | --- |
| P-1 | 一个计数器，`push()` 与 `reserve()` 共享；前者入环可重放，后者不入环不可重放 | `hub.rs:104-133`；`reserve()` 的 8 个调用点见 `JOURNAL_GAP_PROTOCOL.md` §1.2 |
| P-2 | 环内序号是**稀疏子序列**（控制帧占号留空洞） | 同上 |
| P-3 | **编号连续性不是完整性信号**，基于它的丢失检测必然误报 | 由 P-2 直接推出 |
| P-4 | 丢失的事件**不消耗序号**，计数器上完全无痕 | `pump.rs:44-49` 无 `push` 调用 |

P-3 判定了方案 A 不可用，P-4 判定初稿的 `from`/`to` 范围语义是范畴错误——两者都在 §3 的修订说明中登记。

### 6.2 推翻的两条结论

1. **范围语义**：Gap 不携带"丢失事件的序号区间"，因为没有这样的区间。改为 `after_sequence`（一个**真实存在**的已记录位置）+ `lost_count`。
2. **连续性理由**：初稿以"编号保持连续"论证方案 B。编号从不连续，该论证撤回。方案 B 的成立理由改为：它不依赖连续性、能报告丢失量、能与 `gap_watermark` 配合把"是否越过空洞"化简为一次标量比较。

### 6.3 方案 B 与 C 的关系修正

初稿把 C（连续性水位）降级为"可选只读摘要"。修正为：**B 内含 C**——`gap_watermark` 就是 C 的机制，B 只是在 C 之上增加了一条可观测的帧。C 单独不可用（无法报告丢失量、无法让在线客户端立即得知），A 双重不可用（违反 P-3 与 P-4）。

### 6.4 七条新增发现

- **AUD-15**（S2）：WS 与 gRPC 的版本相容规则不一致，WS 忽略 minor。
- **AUD-16**（S3）：控制帧被业务频道过滤，单频道订阅者收不到 `Pong`/`Ack`/`Error`/`GoingAway`。
- **AUD-17**（S3）：`Welcome` 缺 `replayed_through`，客户端无法观测重放边界。**v1.4 修正**：v3.0 撤回该方案，改由 `ReplayComplete` 承担——因为"等一个更大的序号"在重放为空或末尾恰为最后一帧时无法终止。AUD-17 的问题成立，v2.0 的修法不成立。
- **AUD-18**（S1，v1.3）：`resume_after == 0` 未豁免淘汰判定，全新客户端在 Journal 淘汰过条目后被告知必须重同步，清零重连后再次被告知——活锁。
- **AUD-19**（S2，v1.3）：会话先 `subscribe()` 后快照重放，窗口内发布的帧被投递两次；客户端不去重。
- **AUD-20**（S2，v1.3）：`reserve()` 占号但不 publish，会话 `select!` 两分支竞争可让控制帧越过序号更小的业务帧，客户端恢复位置随之前进，导致该业务帧永不再重放。
- **AUD-21**（S3，v1.4）：`events.proto:76-77` 把 `sequence` 描述为"per connection stream"的位置，但 `Hello.resume_after` 实际用于索引**全局** Journal。两个序号空间被同一个字段承载，当前靠 `>` 而非 `==` 意外成立。

### 6.5 对用户四个问题的直接回答

| 问题 | 结论 | 标签 |
| --- | --- | --- |
| 一、Gap 是否绕过频道过滤 | **必须绕过**。Gap 是传输控制消息，不属于任何业务频道；`is_control()` 谓词须同时接入重放与实时两条路径。任何订阅组合下 Gap 都不得被过滤 | `design recommendation`（缺陷部分 `confirmed`：AUD-16） |
| 二、序号与范围语义 | 不得使用序号区间。用 `after_sequence` 锚定已记录位置 + `lost_count`；**不得预设 `from = resume+1`**——v1.3 的时间线 2 给出更强的证伪：两次连续 `Lagged`（中间无事件）会让两条 Gap 的 `after_sequence` **相同**，任何"从上一范围末尾 +1"的算术都失效 | `design recommendation` |
| 三、新旧客户端兼容 | 现存兼容性是**假的**：未知 oneof 分支 → `frames.ts` 的 `default` → `ignore` → 不推进位置 → 空洞永久不可见。必须用 `Hello.features` 显式声明能力，缺席即不支持；不支持的客户端在首个 Gap 时升级为 `GoingAway` 关连接 | `confirmed`（故障链）+ `design recommendation`（方案） |
| 四、重同步与无快照 | **v1.3 起改为三维正交状态**：`TransportState`(disconnected/connecting/connected) × `StreamState`(replay_pending/complete/incomplete/unverified) × `ApplicationState`(complete/incomplete/awaiting_snapshot)，不变量 `ApplicationState.complete ⇒ StreamState.complete`。六态机把三件事压进一个枚举，必然出现 `resync_required → live` 这类语义矛盾的迁移，已废弃。无快照时 `awaiting_snapshot` 是**终态**；`resume_after == 0` 必须豁免重同步，否则死循环（AUD-18） | `design recommendation` |

> v1.3 对第「四」问的回答整体作了重构：六态机 → 三维状态机。原六态机的缺陷在于它用单一枚举同时表达"连接是否活着""流是否完整""业务状态是否可信"，于是无法表达"已连接、流不完整、但仍在收数据"这种完全合法的中间态。


### 6.6 本轮没有做的事

- 没有修改任何生产代码、测试、Proto、CI。
- 没有关闭 D-13 / D-30，没有开始 M3.4。
- 没有运行任何新测试——`JOURNAL_GAP_PROTOCOL.md` 的 34 项矩阵全部是待实现用例。
- 没有在 `README.md` 文档索引中登记新文档（超出本轮允许的改动范围，批准后补齐）。
- v1.3 同样没有修改这些——本轮只改两份文档。

### 6.7 v1.3 第四轮复核的增量

第四轮不新增章节结构，只在既有 AUD 下补三条发现并重写协议文档。三条发现都由**读码**（不是推演）得出，都指出现有实现在某个具体场景下会给出错误结论：

| 发现 | 违反的性质 | 是否可被现有测试发现 |
| --- | --- | --- |
| AUD-18 | 新客户端不得被判为"需要重同步" | 否——`push_channel.rs:196` 只在空环验证 |
| AUD-19 | 同一帧不得被投递给同一客户端两次 | 否——无去重断言 |
| AUD-20 | 序号顺序 = 投递顺序 | 否——无乱序构造用例 |

这三条合起来支持一个结论：**`reserve()` 是这个协议里唯一的结构性缺陷源**。它同时制造了 AUD-20 的乱序、AUD-18 的 `last_sequence` 语义含混（`last_sequence` 可超过环内最大序号），并迫使设计引入 `gap_watermark` 去补偿稀疏序号。因此 v2.0 的核心建议不是"再补一个字段"，而是**删掉它**（`JOURNAL_GAP_PROTOCOL.md` §4.5 方案 D）。

### 6.8 v1.4 第五轮定稿的增量

第五轮不新增问题类别，只做三件事：

| 变更 | 内容 | 影响 |
| --- | --- | --- |
| 方案 D 升格为 ADR | [`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md)，状态 **Proposed** | 因为 `Welcome.sequence` 由正整数变 0 是**线上可见**的行为变更，不能只写在设计文档里 |
| 撤回 `Welcome.replayed_through` | 改由 `ReplayComplete` 控制帧承担重放边界 | 撤回理由：数值边界不是终止信号。重放为空、或重放末尾恰为最后一帧时，客户端没有可推断的终点 |
| 新增 AUD-21 | 见上 | `sequence` 的字段注释与 `resume_after` 的实际用途分属两个空间 |

本轮还明确了一条**此前没有说清的事实**：`resume_after` 的强语义（"已成功应用"）**当前不成立**。`pushChannel.ts:396-402` 在 `onEvent` **之前**调用 `advanceTo`，证明的是"收到"。ADR-0016 因此把 D-8…D-11 列为**待实现约束**而非现状描述——若不修，即使 Gap 机制就位，重放仍可能因位置提前推进而跳帧。


---

## D. 关键链路追踪表

| 链路 | 实现位置 | 测试位置 | 有效性判断 |
| --- | --- | --- | --- |
| 请求与响应 | proto `SystemService` 6 RPC → `engine-server/src/grpc/service.rs` → `engine-api` usecases → `engine` | `engine-server/tests/*.rs`（66 个集成测试） | **有效**。真实 socket，不是 mock |
| 身份认证 | `engine-api/src/auth.rs`；gRPC tower layer；WS 走 `Sec-WebSocket-Protocol` | `auth_enforcement.rs` 枚举全部 RPC；`debug_never_prints_the_token` | **有效且防回归**。加 RPC 不保护会双测同时失败 |
| WebSocket 推送 | `ws/hub.rs`（事件日志）+ `ws/mod.rs:74` `FrameBus` | `push_channel.rs`（17 例，含 1200ms 冻结标签页模拟） | **有效**，但背压空洞见 AUD-12 |
| 事件 Journal | `ws/pump.rs` 单写者；`hub.rs:104-127` `push` / `:130-133` `reserve` | `journal_contract.rs`（8 例） | **部分有效**——`:160` 的 20ms 是时序假设；且无用例覆盖 `Lagged` |
| HealthSnapshot | `engine` 值对象；`HealthProbe` 在 `engine-api/src/usecases/mod.rs:55`；`CoreOnlyProbe` 是唯一生产实现（`usecases/mod.rs:133`） | `app.rs:77` 内 `Degraded` 测试替身 | **有效但只覆盖核心引擎**。worker 上报不存在（M3.8） |
| Python Runtime | `quant_runtime/client.py`（7 处 metadata 注入）；`worker.py` 行读取 | `test_auth.py`、`test_transport.py`、`test_worker.py` | **有效**。`test_worker.py` 的门控超时会在 `__exit__` 抛错，不静默通过 |
| Worker 生命周期 | `worker-supervisor/src/state.rs`（8 变体状态机 + `report()`） | 16 个 lib 测试（纯映射） | **只到状态机**。spawn/握手/心跳/停止全未实现，且 crate 无依赖者 |
| 配置加载 | `engine/src/config/mod.rs` + `config/workers.rs`（7 规则） | `config/workers.rs` 内 36 个测试 | **有效**。含相对路径正反用例、凭据不泄漏断言 |
| 错误处理 | 平台 `ErrorCode` 与 gRPC 状态码分离；`the_platform_code_never_travels_as_the_status_number` | `engine-server` 错误映射测试 | **有效**。M2 复检修出的真实碰撞（`6` 既 `RISK_REJECTED` 又 `ALREADY_EXISTS`） |
| CI | `.github/workflows/ci.yml` 四 job（rust / python / web / end-to-end），全 Windows | 端到端 job 调 `scripts/integration.ps1:103-112,127-131,222-226` 起真实引擎跑 `live.test.ts` | **部分有效**。覆盖真实，但只有 Windows 一个平台；web job 尾部注释误称自己验证了浏览器传输——真正跑 live 的是 end-to-end job |

---

## E. 技术债补充建议

只列**现有 [`TECHNICAL_DEBT.md`](TECHNICAL_DEBT.md) 没登记**的。

- **D-28（S2）· CI 平台覆盖削减未记账**：四 job 全部 `windows-latest`，`#[cfg(unix)]` 代码与测试在其他平台上永不编译。M3.4 起子进程生命周期正是平台分叉最剧烈处。方案见 §4。
- **D-29（S3）· `worker-supervisor` 是孤儿 crate**：无任何 crate 依赖它，且不依赖 `engine-api`。M3.8 需新增依赖边。
- **D-30（S2，新，v1.1 发现）· 服务端 `resync_required` 未被客户端响应**：`web/src/api/pushChannel.ts:375` 只把它拼进日志，`:357-367` 的清缓存逻辑只对 epoch 变化生效。即使服务端判定"必须重同步"，客户端仍沿用旧 `lastSequence` 继续应用增量。这是与 D-13 同源但**独立**的缺陷，须单独立项。
- **E-3（S2，系统性）· 文档计数无自动守护**：M2 已在 [`API_SPEC.md`](API_SPEC.md) 错误表上吃过一次同类亏（停在 8 项），M3 又重复（规则数六/七、测试总数 487/501）。建议加 grep 级 CI 校验：`RULE_*` 常量个数 ↔ 文档"七条"；测试总数由输出解析后 ↔ README。成本极低。
- **E-4（S3）· 阶段验收报告状态位无收口流程**：[`M0_ACCEPTANCE.md`](M0_ACCEPTANCE.md) 至今停在「待人工验收」而 M1 已引用它「已通过」。
- **E-5（S2，v1.2 发现）· 控制帧受业务频道过滤**：见 AUD-16。`session.rs` 的过滤谓词把 `Pong`/`Ack`/`Error`/`GoingAway` 当 `SYSTEM` 频道业务帧处理，非 `SYSTEM` 订阅者收不到。当前被"Web 客户端恰好订阅了 SYSTEM"掩盖。与 D-13-D 同一处代码，必须合并修。
- **E-6（S3，v1.2 发现）· WS 与 gRPC 版本规则不一致**：见 AUD-15。`session.rs:318` 忽略 minor，`error.rs:132` 拒绝更新的 minor。任一方改动版本语义前必须对齐。
- **E-7（S3，v1.2 发现）· 重放边界不可观测**：见 AUD-17。`Welcome` 只有 `replayed_from`，没有 `replayed_through`，客户端状态机无法定义 `replay_pending → live`。
- **E-8（S1，v1.3 发现）· Fresh 客户端被判为必须重同步**：见 AUD-18。`resume_after == 0` 未在淘汰判定之前短路，Journal 淘汰过条目后全新客户端即进入重同步活锁。
- **E-9（S2，v1.3 发现）· 握手窗口重复投递**：见 AUD-19。`subscribe()` 早于 `replay_after` 快照，窗口内发布的帧既重放又实时投递；客户端无去重。
- **E-10（S2，v1.3 发现）· `reserve()` 造成的连接内乱序**：见 AUD-20。控制帧占号但不 publish，会话 `select!` 竞争可让控制帧越过业务帧，客户端恢复位置随之前进导致该业务帧永久丢失。**根因与 E-8/E-9 同源，建议一并以"删掉 `reserve()`"解决。**
- **E-11（S3，v1.4 发现）· 序号字段的空间错配**：见 AUD-21。`events.proto:76-77` 承诺 `sequence` 是连接内位置，`Hello.resume_after` 实际索引全局 Journal；`Welcome.sequence` 的连接私有号被当作全局位置回传。修法同 E-8…E-10（方案 D）。


**不建议新增**：`journal_contract.rs:160` 的 20 ms（AUD-11，未证伪，且已在本报告登记为 suspected）。

**已撤回**：v1.0 的"AUD-13 `expect` panic"——那是测试代码，不构成技术债。

---

## F. 修复优先级

### 必须修复（M3.4 之前）

1. **AUD-18（v1.3 新增，S1）** — 全新客户端在 Journal 淘汰过条目后被判为必须重同步，清零重连后再被告知，形成活锁。`resume_after == 0` 必须在淘汰判定之前短路。这是**新装用户第一次打开界面就可能撞上的路径**，等级最高。
2. **AUD-12 / D-13** — pump lag 导致内容空洞且不可检测。R-10 已硬性要求。设计见 [`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md)（§3 的 v1.1 版本已被 v2.0 全面取代）。
3. **D-30** — 客户端不响应 `resyncRequired`，与 D-13 同源、独立存在。若只修服务端，客户端仍会静默漏数据。
4. **AUD-19（v1.3 新增）** — 握手窗口重复投递。与 AUD-17 的 `replayed_through` 同一处修（§6.1）。
5. **AUD-20（v1.3 新增）** — 连接内序号与投递顺序不一致，可造成永久静默丢帧。与 AUD-18/AUD-19 同源，一并由"删掉 `reserve()`"解决。
6. **AUD-21（v1.4 新增，S3）** — 序号字段的空间错配。不单独修，与 E-8…E-10 一并由方案 D 消除；但 `events.proto:76-77` 的注释必须在实现轮同步改正，否则下一个实现者会照着错的注释写。
6. **AUD-02 / D-28** — CI 平台覆盖。按 §4 恢复一个 Linux job，或在 M3.4 任务书里显式接受"unix 路径无 CI 证据"并说明补测方式。
7. **AUD-16（v1.2 新增）** — 控制帧被业务频道过滤。**与 D-13 同一处代码**（`session.rs` 的过滤谓词），必须与 D-13-D 一并修，否则 Gap 会被同一过滤器吞掉。

### 建议修复（成本都在分钟级）

8. **AUD-10** — 验收报告的门禁清单与证据清单对齐。
9. **AUD-03 + AUD-05 + E-3** — 改八处"六条规则"为七条（**不动六处"六条命令"**）、修正 README 三个测试数、加文档计数校验。
10. **AUD-01** — ARCHITECTURE 状态与 crate 清单更新。
11. **AUD-06** — 关闭 D-21。
12. **AUD-07** — 轮换任务的归属二选一。
13. **AUD-08** — 把"新增 `quant-engine-api` 依赖边"写进 M3.8 任务书。
14. **AUD-15（v1.2 新增）** — WS 侧改调 `ProtocolRevision::check`，或明确决定"能力不进 minor"并补一条与 `protocol_compat.rs:110` 对称的 WS 测试。
15. **AUD-17（v1.2 新增）** — `Welcome` 增加 `replayed_through`，否则客户端状态机无法观测重放边界。与 AUD-19、D-30-C 同一批完成。

### 接受风险（记录即可）

16. AUD-09（计划条款未兑现，历史文档——建议加更正注记而非删改）
17. AUD-11（`:160` 的 20 ms，未证伪）
18. AUD-14（DATA_SCHEMA 阶段标签）

### 后续阶段处理

19. AUD-08 的依赖边 → M3.8
20. AUD-07 若选"推后" → M4
21. 快照同步 RPC → 需单独立项（当前不存在），边界见 `JOURNAL_GAP_PROTOCOL.md` §11

### 已撤回

- **AUD-13**（v1.0 误报，见 C 节 AUD-13）

---

## G. 证据不足清单

以下问题**无法**用当前仓库证据下结论，不写成缺陷。

1. **历史阶段代码快照不可整体还原。** 仓库只有 35 个 commit、两个检查点 tag（`m2-p0-start`、`m2-lean-audit-checkpoint`），没有 M1/M2 阶段末 tag。历史状态只能 `git show <commit>:<path>` 逐文件局部还原，不能整体签出比较。因此"某个当前问题是否在 M1 就已存在"这类问题不断言。
2. **性能基线的可重复性未验证。** 有 `crates/bench-harness` 与 [`performance/M2_BASELINE.md`](performance/M2_BASELINE.md)，但无 CI 回归门禁。本轮未重跑（耗时长），故"M2 基线今天是否仍成立"无证据。
3. **Windows 上 `.cmd` / `.bat` 的真实启动行为（D-27）未验证。** M3.1 约束禁止启动子进程，本审计同样只读。`workers.rs` 只做"文件存在 + 可解析"判定，**不能**推出"一定可以执行"，这一点代码注释已如实标注。
4. **跨语言 golden contract 无法评估。** Rust supervisor ↔ Python worker 的 JSONL 契约在 M3.4 才落地，当前 Python 端协议与 Rust 端状态机之间没有任何契约测试。
5. **Unix 行为无法证伪。** CI 只有 Windows，本地也只有 Windows。AUD-02 说的是"无证据"，不是"必然出错"。
6. **`docs/backtest/` 与 `docs/strategy/` 的规划一致性无法审计**——两者都只规划未实现，没有代码可对照。
7. **`bash scripts/integration.sh` 本轮未执行**，故 AUD-10 中该条命令的当前通过状态无本轮证据（CI 的 end-to-end job 用的是等价的 `integration.ps1`，但那是另一个脚本）。
8. **§3 的 Gap 设计未经验证。** 它是纸面设计：没有实现、没有测试、没有性能测量。其"编号保持连续"的推论基于当前 `push()` 语义（`hub.rs:104-127`），若未来有人改变序号分配方式，该推论需重新论证。
9. **客户端缺陷 D-30 只在 TypeScript 一侧核实。** 未检查是否存在其他消费者（例如未来的桌面端）也忽略 `resyncRequired`。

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
- **序号空洞的已知类型**：`hub.rs:62-72` 的注释已正确解释"控制帧占号不入环"，并说明 `evicted_before` 为何不能用手 `oldest_sequence` 判定——这段注释准确，不是缺陷。

---

## 附录：证据命令

```bash
git log --oneline -40
git status --porcelain=v1

# 测试统计（v1.1 实测）
cargo test --workspace
cd python/quant_runtime && python -m pytest tests -q
npm --prefix web test
cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings

# AUD-02
grep -n "runs-on" .github/workflows/ci.yml
git show eefdda3 -- .github/workflows/ci.yml | grep -E "^[-+].*(runs-on|matrix|os:)"
grep -rn "cfg(unix)\|cfg(target_os" --include=*.rs crates/

# AUD-03
grep -nE "^pub const RULE_" crates/engine/src/config/workers.rs
grep -n "six\|六条" docs/ARCHITECTURE.md docs/M3_ACCEPTANCE.md docs/M3_IMPLEMENTATION_PLAN.md crates/engine/src/config/workers.rs

# AUD-08
grep -n "quant-engine" crates/worker-supervisor/Cargo.toml
grep -rn "trait HealthProbe" --include=*.rs crates/

# AUD-13（撤回证据）
awk 'NR<=210 && /^#\[cfg\(test\)\]|^mod tests/ {print NR": "$0}' crates/engine/src/error.rs

# AUD-12
grep -n "Lagged" -A4 crates/engine-server/src/ws/pump.rs
grep -n "resyncRequired\|onResync" web/src/api/pushChannel.ts
grep -n "rpc " proto/quant/v1/system.proto
```

> Python 测试必须从 `python/quant_runtime` 目录执行；从 `python/` 执行会报
> `ModuleNotFoundError: No module named 'quant_runtime.transport'`。
