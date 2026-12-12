# M3.4 前置条件检查清单

> **状态**：清单，**M3.4 未开工、未授权**。BLOCKER 项（B-1…B-6、B-10）已于 2026-12-11 清零。2026-12-12 收尾审查结论为 **READY WITH TECHNICAL DEBT**：可以进入实施准备，但须人工明确授权，并显式接受 B-7（D-28）等非阻断技术债；详见 [`PUBLIC_MIGRATION_CLOSEOUT.md`](PUBLIC_MIGRATION_CLOSEOUT.md)。
> **基线**：公开迁移后 main `81f0ccc`（2026-12-12；B-3 收尾时历史基线为 `d4a4cd8`，D-13-B 修复历史基线为 `65bfe63`）。
> **来源**：第五轮裁决 J-1…J-5；[`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md) v3.1；[`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md)（Accepted）
> **用途**：M3.4（首个真实 worker spawn）开工前的准入核对表。任何一项 BLOCKER 未满足，M3.4 不得开工。

---

## 0. 结论

**审查结论：READY WITH TECHNICAL DEBT（2026-12-12）。** 硬性 BLOCKER（B-1…B-6、B-10）均已关闭，证据见 §1 与 [`PUBLIC_MIGRATION_CLOSEOUT.md`](PUBLIC_MIGRATION_CLOSEOUT.md) §4。B-7（D-28：Linux CI）尚未完成，作为 P1 技术债被显式接受：它不阻断 M3.4 开工，但在首个真实 worker spawn 合并前必须完成或由人工再次书面接受；B-8 已随 B-3 关闭，B-9（D-31）保留 P3。§4 的 40 项历史矩阵没有全部执行，关键验收项已有证据，余项按技术债处理（D-39）。§6 是 M3.4 的完成判据（DoD），不是准入清单；§6.4 的首个真实 spawn E2E 和 D-27 是 M3.4 交付物。M3.4 仍未授权，需人工审查与明确授权。

> **B-10（本次新增 BLOCKER）已关闭**：D-13-B 让服务端学会拒绝不可证明的恢复，Web 客户端
> 曾把"被拒绝"当成网络抖动，形成恒定 1 次/秒的无限重握手（债号 **D-32**，S1/P0）。
> 设计见 [`D30_CLIENT_RESYNC_DESIGN.md`](D30_CLIENT_RESYNC_DESIGN.md)；实现与正式验收记录见该文档 §9.2/§9.4（PASS / Closed，2026-12-11）。
>
> **B-5（D-30-A）已关闭**：客户端把 `received` 与 `applied` 分离，只推进连续成功应用前缀，恢复位置取 `max(applied, retentionFloor)`；2026-12-11 实施并通过本地门禁与 CI。B-4 已于 2026-12-11 关闭；B-6 随后于同日关闭（见下）。

| 类别 | 数量 |
| --- | --- |
| BLOCKER（硬性，不清零不得开工） | 7（B-1…B-6、B-10，均已关闭） |
| 建议（可不阻塞，但需显式接受风险） | 3（B-7、B-9 开放；B-8 已关闭） |
| 本轮核验结论 | **READY WITH TECHNICAL DEBT** |

> 注：上一版 §0 把建议项 `B-7` 误计入"未满足 BLOCKER"，本次一并纠正——`B-7` 仍是建议。

---

## 1. BLOCKER

### B-1 · ADR-0016 被接受

| 项 | 内容 |
| --- | --- |
| 状态 | ✅ **已满足**（2026-12-09 人工批准，`docs/adr/0016-journal-sequence-model.md` §10） |
| 证明 | ADR 头部状态行 = `Accepted`；§10.1 裁决表 J-1…J-5 齐全 |

### B-2 · D-13-A：序号模型

| 项 | 内容 |
| --- | --- |
| 内容 | 删 `reserve()`；六类控制帧 `sequence = 0`；`Fresh` 在淘汰判定前短路；`history_complete`；`first_available_sequence ≡ evicted_before + 1` |
| 位置 | `crates/engine-server/src/ws/hub.rs`、`session.rs` |
| 验收 | S-01…S-05 全绿；特别是 S-05 以"调用 `journal.reserve()` 编译失败（E0599）"为证，而非 `grep` 命中 |
| 状态 | ✅ **已实现**（2026-12-09）。证据见 §4.1 |

### B-3 · D-13-B：`ReplayComplete`

| 项 | 内容 |
| --- | --- |
| 内容 | `Proto` 字段 + 发送边界 + `through` 与快照**同锁**取值 |
| 位置 | `proto/quant/v1/events.proto`、`session.rs`、`hub.rs` |
| 验收 | R-01…R-06 全绿；**G-07**（重放期间广播溢出）已落为矩阵 `LB-03` / `BR-01` |
| 风险 | 若 `through` 与快照不同锁，会静默丢一帧 → 见 `TECHNICAL_DEBT.md` §3ter.1 |
| 设计 | ✅ **设计收口**（2026-12-09 v3.1，基线 `0ad0124`）→ [`D13_B_REPLAY_COMPLETE_DESIGN.md`](D13_B_REPLAY_COMPLETE_DESIGN.md)；测试清单 → [`D13_B_TEST_MATRIX.md`](D13_B_TEST_MATRIX.md)（53 项设计清单；B-3 收尾执行 RB-08/LB-03/BR-01 三项，见矩阵 §7） |
| 设计期发现（v1） | `Replay` 三出口均不携带 `through`，`handshake` 只返回 `granted`——实施第 2 步必须先扩返回结构，否则只能二次读水位（漂移） |
| 设计期发现（v2） | ①v1 不变量 `through <= 客户端位置` **错误**：`through` 是全局水位，部分通道订阅下可大于客户端实收序号；②「订阅早于快照 ⇒ 不会丢帧」**只证次序、不证容量**——重放期间接收端零轮询，环容量 `event_buffer`(256) < 重放上限 `journal_capacity`(512)，且 `send` 无超时，长重放可构造 `Lagged`；③因此终止帧发送需新增前置 I-8（重放+桥接追平且无 `Lagged`），否则会出现「成功终止帧 + `GoingAway`」背靠背 |
| 设计期发现（v3） | ①`through` 取值定案为 **N2**（桥接快照水位），`through=N1` 会使桥接帧全部 `> through`、R-01 无法去重；②`replayed = initial + bridge`，只计 `send()` 返回 `Ok`；③**订阅必须推迟到初始重放之后**（现 `session.rs:106` 订阅早于 `read_hello`，重放期间零轮询必然积满环）；④新增协议前提 `Hello.resume_scope`（字段 6，`features` 让位到 7），用于解决"订阅范围变化后仍推进全局水位"的不安全假设；⑤`ReplayComplete` 语义定为"恢复事务成功"，失败路径**不发**终止帧（推翻 v1 的"总是发送"）；⑥v2 的前置 I-8 由「订阅后置 + 阶段 4 溢出探针 + 终止帧仅成功路径」取代 |
| 设计期发现（v3.1） | ①**N1 与初始重放不同源**：`last_sequence()` 与 `replay_after()` 各自 `lock()`，两次锁之间可 `push()` → 禁止该拼装，改为单锁 `replay_snapshot()`（设计 §2.5，前置 P-6）；②**N2 与桥接内容不同源**：同理，`bridge_snapshot()` 必须单锁返回 `{through, frames, complete}`；③**Fresh + 淘汰的 N1 定义错误**：v3 写 `N1 = first_available-1`，会让桥接区间把初始重放已发的消息再发一遍，改为 `N1 = 快照末号`；④**文档内部订阅顺序冲突**：§6.1 要求后移、§6.2 却写"保留现状"，v3.1 全文统一；⑤测试矩阵统计笔误（`I` 类 38 → 42），v3.1 改为脚本机械重算并附可执行校验 |
| 新增前置（v3.1） | **P-6 `SharedJournal::replay_snapshot()` / `bridge_snapshot()`**：单锁返回水位+判定+消息；临界区内禁止 `send()`/`await`/`try_recv()`。v3 的"调用方可自行采样 `last_sequence()`"已作废——该路径必然产生竞态 |
| 状态 | ✅ **已关闭（2026-12-11）**：服务端契约（`replay_snapshot()` / `bridge_snapshot()` 单锁、订阅后置、桥接补发、R-01 过滤、`ReplayComplete`、`resume_scope`、`first_available_sequence`、`history_complete`）此前已落地；本轮补齐 G-07（LB-03，以及 BR-01 的独立 Tokio 持续发布用例，确定性 `RecoveryGate` 注入）并核对 RB-08（复用 D-37 真实 socket 用例）。`cargo test -p quant-engine-server --test push_channel` 43 passed；工作区 362 passed；Python 111 passed + 10 skipped；Web 256 passed + 28 skipped；集成全阶段通过。`contains_gap=true` 的生产路径由 B-4 提供。 |
| 阻断修复（v3.2） | ①`ReplayOutcome::Unavailable` 不再进入成功恢复流程：`handshake()` 返回 `HandshakeOutcome::Resynchronise`，`run()` 只发 `GoingAway(ResyncRequired)`，不订阅、不桥接、不发 `ReplayComplete`；②`resume_scope` 改为**集合覆盖**判定（`declared_scope` / `scope_proves_coverage`）：空集或含未知枚举一律不可读，`G ⊆ P` 才算覆盖，Fresh 豁免。新增 10 项 Rust 集成用例；旧客户端行为约定同步写入 `JOURNAL_GAP_PROTOCOL.md` §7.2 与 `CHANGELOG.md` |

**B-3 的依赖与阻塞**：

| 方向 | 内容 |
| --- | --- |
| 依赖 | B-2（D-13-A）已 ✅ |
| 原阻塞项已解除 | `contains_gap=true` 的真实路径需要 `Gap` 帧（B-4 提供）；RB-08 已由 D-37 的真实 socket 回放用例覆盖，未构造假绿（矩阵 §7.1） |
| R-01 裁决 | **已裁定并实施**（过滤点：`bus.recv()` 的 `Ok(message)` 分支、`message_in()` 之前；`sequence==0` 豁免；`Lagged` 不受过滤影响） |
| 结构改造（已实施） | 「订阅后置 + 单次 Journal 桥接」：`frames.subscribe()` 已从 `run()` 开头移到初始重放成功之后，`Handshake` 交出 `granted/through/initial_written`；两次快照各自单锁。**未引入 ADR-0017**——未改变 ADR-0016 的任何决定 |
| 测试设施 | 已补 `RecoveryGate`（`session.rs`，`SessionConfig` 默认 `None`，无配置/环境入口）：在订阅后/桥接快照前、桥接快照后/写入前两个阶段暂停真实会话，配合小 `event_buffer` 确定性触发 `Lagged`；未 `arm()` 时为空操作。矩阵其余需新设施的条目本轮未重新核对 |
| 被 B-3 阻塞 | B-6（客户端三水位需要去重上界）；B-4 已于 2026-12-11 独立实现 |

### B-4 · D-13-C / D-13-D / D-13-E：Gap 写入、能力协商、控制帧谓词

| 项 | 内容 |
| --- | --- |
| 内容 | pump `Lagged` 分支写 Gap；Gap 无条件放行；`Hello/Welcome.features`；`is_control` 统一两条路径 |
| 验收 | G-01…G-06、K-01…K-02 全绿；未声明能力的连接收到 `GoingAway(PROTOCOL_ERROR)` 且**不写** Gap |
| 状态 | ✅ **已实现**（2026-12-11，B-4）。pump `Lagged` 写入正号 `Gap`（锚点 + 累计丢失），Gap 绕过频道订阅过滤；`Hello.features` / `Welcome.features` 协商 `gap-frames`，已协商但缺能力者在握手前 `GoingAway(PROTOCOL_ERROR, retry=0)`，旧客户端在首个 Gap 前 fail-closed；`protocol.rs` 的单一 `classify_body` 供回放过滤、实时过滤与频道映射共用，控制帧不推进水位。G-01…G-06、K-01…K-02 全绿；Rust `push_channel` 39 passed、真实 pump Lagged 单测通过；Web 234 passed + 28 skipped；CI Run `48710358822` 四 Job 全绿。B-6 随后于 2026-12-11 关闭；B-3 的 G-07/RB-08 也已于 2026-12-11 补齐。 |

### B-5 · D-30-A：位置只在应用成功后推进（J-5）

| 项 | 内容 |
| --- | --- |
| 内容 | 三水位（`received` / `applied` / `resume_after`）；连续前缀推进；背压不丢帧；重放与实时同一路径 |
| 位置 | `web/src/api/pushChannel.ts:879-905`（事件入队/去重/背压）、`:918-1024`（`resumeAfter` 与单飞 drain）；`web/src/hooks/usePlatformConnection.ts:544-566`（消费结果）、`:690-702`（消费恢复触发） |
| 验收 | C-01 + **C-05…C-09**（本轮识别缺口；C-10 原拟"控制帧不推进位置"与 S-03 重复，已合并，见 §4 注） |
| 为什么是 BLOCKER | 若位置在应用前推进，Gap 修好了也会因重连越过未应用事件而漏——D-13 的修复被位置语义打折 |
| 状态 | ✅ **已实现**（2026-12-11）。三水位、连续前缀、有界 pending（默认 1024）、单飞代际 drain、Fresh `retentionFloor`、控制帧不推进均已落地；新增 5 组 D-30-A 测试（连续前缀/恢复位置/消费与积压/异步代际/控制帧）。Web 228 passed + 28 skipped；CI Run `48698393058` 四 Job 全绿。B-4/B-6 随后均已关闭；B-3 的 G-07/RB-08 也已于 2026-12-11 补齐。 |

### B-6 · D-30-B / D-30-C：三维状态机与三条路径统一

| 项 | 内容 |
| --- | --- |
| 内容 | `Stream` / `Application` / `Transport` 三维状态；`mustResync` 统一契约；`Gap`、`ReplayComplete`、`resync_required` 三条路径同一恢复契约 |
| 验收 | C-02…C-04、F-07…F-10 全绿；`resync_required` 与 `Gap` 不得出现两套语义 |
| 状态 | ✅ **已实现**（2026-12-11，B-6）。新增 `web/src/state/recoveryDimensions.ts`（Stream/Application/Transport 三维投影）与 `pendingGapQueue.ts`（Gap 证据区间合并、超限折叠为保守 hull）；`recoveryController.ts` 新增唯一 `requestResync` 入口，`Gap`、`ReplayComplete.contains_gap`/不完整窗口、`Welcome.resync_required`/`GoingAway` 全部经同一事务（不自动确认、不推业务水位）；D-34/D-35/D-37 关闭。Web 250 passed + 28 skipped（`pushChannel` 87、`recoveryController` 104、`pendingGapQueue`/`recoveryDimensions` 新增）；Rust `push_channel` 含真实 socket 回放 Gap 用例；CI Run `48725078727` 四 Job 全绿。验收前补修 pending Gap 与 `resumeDrain` 的时序竞态（`settleRecoveryConsumption` + `onEvent` 消费闸门，T1–T5 回归；Web 256 passed + 28 skipped）。B-3 的 G-07/RB-08 已于 2026-12-11 补齐，B-6 关闭。 |

### B-10 · D-30-D / D-32：Web 客户端重同步闭环（本轮新增 BLOCKER）

| 项 | 内容 |
| --- | --- |
| 内容 | `Welcome.resync_required` 不得进 `open`；`GoingAway(RESYNC_REQUIRED)` 不进普通重试；拒绝后不得重提同一位置；上层重同步确认闸门；`PushState` 扩展 |
| 位置 | `web/src/api/pushChannel.ts:354-398`、`web/src/hooks/usePlatformConnection.ts:96-112`、`web/src/models.ts:59-64` |
| 设计 | [`D30_CLIENT_RESYNC_DESIGN.md`](D30_CLIENT_RESYNC_DESIGN.md)（设计 + §9.2 实施记录） |
| 验收 | C-11…C-25 ✅ 全绿；C-26 ✅（D33-F，happy-dom 真实 DOM）；C-27/C-28 ✅（D-30-D 专用 live 阶段，2026-12-10）；**C-17 已先红（61 socket）后绿（1 socket）**；D-30-D 于 2026-12-11 正式关闭（PASS / Closed） |
| 为什么是 BLOCKER | D-13-B 的拒绝语义在 Web 端曾长期不可用：服务端正确拒绝，客户端却无限重试且业务状态不动。M3.4 曾会在这种"假装重连"的状态下引入子进程生命周期；该阻断已于 2026-12-11 随 D-30-D 关闭 |
| 与 B-5 的关系 | B-5 的验收第 5 条（重连不越过未应用事件）需要"拒绝后不得重试原位置"这一前提，**B-10 必须先于 B-5** |
| 触发难度 | 低：客户端离线期间 `subscribe()` 新频道即触发（`pushChannel.ts:262-271` + v3.2 覆盖判定） |
| 状态 | ✅ **正式关闭（PASS / Closed，2026-12-11）** — D-32 关闭；C-26…C-28 已由 D33-F / D-30-D live 阶段完成 |

---

## 2. 建议（不阻塞，但需在开工说明里显式接受或排期）

| ID | 内容 | 建议 | 若延后的后果 |
| --- | --- | --- | --- |
| **B-7** | D-28：Linux CI 最小覆盖 | **M3.4 前** | unix-only 路径（`main.rs:100` 的 `#[cfg(unix)]` 信号处理、`real_process.rs:43`）继续无编译证据；M3.4 引入子进程管理，正是这些路径第一次被真正执行的地方 |
| **B-8** | 竞态 B 的缓解（B-1 配置约束 + B-3 有界重放） | 并入 D-13-B | 高负载下可能自持重连循环；属于 `suspected`，但正确性不能靠"重放通常很快"论证 |
| **B-9** | D-31：旧客户端"次数无界"重连 | 随 D-30 收尾 | 无功能影响，仅运维可见性 |

---

## 3. 开工顺序

```text
B-1 (ADR Accepted) ✅
   │
   ├── B-2 (D-13-A) ✅ ──┬── B-3 (D-13-B) ✅ ──┐
   │                     ├── B-4 (C/D/E)  ✅ ──┤
   │                     │                     ├── B-6 (D-30-B/C) ✅ ── M3.4
   │                     └─────────────────────┤
   │                                           │
   └── B-10 (D-30-D) ✅ ── B-5 (D-30-A) ✅ ────┘

B-7 (D-28) 非阻断技术债：M3.4 合并前必须完成或书面接受
```

**顺序不是建议，是约束**：B-10 必须先于 B-5（否则位置语义的验收在拒绝场景下无法通过）；B-6 依赖 B-3 与 B-5；M3.4 依赖 B-6。把 M3.4 插到 B-6 之前，等于在"客户端还会静默漏数据"的状态下引入子进程生命周期——两件事的错误会互相掩盖。

---

## 4. 未执行的测试（诚实计数）

> **2026-12-11 更新**：本节的 40 项计数是 2026-12-09 的历史快照；其后 B-3/B-4/B-5/B-6 已实施多项。本轮只核对并关闭 B-3 的 G-07 / RB-08（§4.3），不重算整张历史表，也不据此宣称其余矩阵项已执行。
> **2026-12-12 收尾审查**：该表继续按历史快照保留，不重算；未执行项不作为 M3.4 准入的静默门禁，已登记为技术债 D-39（见 [`PUBLIC_MIGRATION_CLOSEOUT.md`](PUBLIC_MIGRATION_CLOSEOUT.md) §4/§8）。

| 来源 | 数量 | 状态 |
| --- | --- | --- |
| `JOURNAL_GAP_PROTOCOL.md` §10 矩阵（原始） | **34** | 其中 `S-01`…`S-05` 已执行（见 §4.1），其余 29 项未执行 |
| 本轮识别的新增缺口 | **6** | `G-07` + `C-05`…`C-09`，全部未执行 |
| 合计 | **40** | 已执行 **5** 项，待建 **35** 项 |

**计数更正（第六轮写错，本轮核实）**：原文写"新增 8 项 / 合计 42 项"，是把同一要求数了两遍：

- 原 `C-10`"控制帧不推进客户端位置"与既有矩阵 **`S-03`"控制帧不推进客户端位置"** 是同一个断言，重复计数 1 次；
- 原文另列的"标准 7 的用例"没有独立断言、独立层级，只是在复述 `C-05`…`C-09` 那六条验收标准，重复计数 1 次。

因此新增由 8 降为 6，合计由 42 降为 40。**这不是删除测试要求**：被删的两条没有各自的断言，其覆盖全部落在 `S-03` 与 `C-05`…`C-09` 上。`G-07` 原编号 `G-07` 保留不变。

**§4.1 D-13-A 的实测状态（2026-12-09）**

D-13-A 已实现并有测试，但**只覆盖 `S-01`…`S-05` 这五项**；矩阵其余 35 项仍是设计条目。

| 项 | 测试 | 位置 | 状态 |
| --- | --- | --- | --- |
| S-01 | `s01_recorded_sequences_are_dense_across_eviction` | `crates/engine-server/src/ws/hub.rs` | ✅ |
| S-01 | `s01_consecutive_pushes_never_leave_a_hole` | 同上 | ✅ |
| S-01 | `s01_an_empty_journal_reports_first_available_after_last` | 同上 | ✅ |
| S-01 | `s01_control_frames_are_outside_the_sequence_space` | 同上 | ✅ |
| S-02 | `s02_control_frames_carry_no_stream_position`、`s02b_an_incompatible_protocol_ends_with_a_sequence_free_error` | `crates/engine-server/tests/push_channel.rs` | ✅ **五类**（`Welcome`/`Ack`/`Pong`/`GoingAway`/`Error`）；`ReplayComplete` 的 `sequence == 0` 已由 D-13-B 实施并覆盖（`a_recovery_ends_with_a_sequence_free_replay_complete`） |
| S-03 | `does not advance its position for connection-private control frames`、`does not advance its position for an Error frame` | `web/src/api/pushChannel.test.ts` | ✅ |
| S-04 | `s04_concurrent_pushes_never_repeat_or_regress` | `crates/engine-server/src/ws/hub.rs` | ✅ |
| S-05 | 删除 `reserve()`/`record()` 后调用点编译失败（E0599） | 编译器 | ✅（已实测后恢复删除状态） |
| Fresh 短路面 | `f02_eviction_does_not_resync_a_fresh_client` | 同上 | ✅ |
| `history_complete` | `f01_a_fresh_client_within_retention_has_complete_history`、`a_position_that_is_still_retained_has_complete_history` | 同上 | ✅ |

**§4.2 D-13-B 的实测状态（2026-12-09）**

D-13-B 的服务端契约已实现并测到边界，下表六项为 2026-12-09 的实测状态；
其后 B-5、B-6 已于 2026-12-11 实施，B-3 的 G-07/RB-08 也已于 2026-12-11 补齐（§4.3）。
矩阵其余条目未在本轮重新审计。

| 项 | 测试 | 位置 | 状态 |
| --- | --- | --- | --- |
| 恢复终点有显式信号 | `a_recovery_ends_with_a_sequence_free_replay_complete` | `crates/engine-server/tests/push_channel.rs` | ✅ |
| 终止帧不入 Journal | `the_replay_complete_frame_never_enters_the_journal` | 同上 | ✅ |
| 范围未知 ⇒ 历史不完整 | `a_resume_without_a_scope_reports_incomplete_history` | 同上 | ✅ |
| 恢复边界不重复投递（R-01） | `the_recovery_boundary_does_not_duplicate_live_frames` | 同上 | ✅ |
| 重放水位原子（N1） | `a_snapshot_watermark_is_never_below_the_frames_it_describes` | `crates/engine-server/src/ws/hub.rs` | ✅ |
| 桥接水位不早于重放水位（N2） | 同上（`bridge.through >= snapshot.through`） | 同上 | ✅ |

**未覆盖**：桥接区间被淘汰的路径（`ResyncRequired`）只有构造代码，**没有端到端用例**——
它需要把 `journal_capacity` 压到极小并在恢复中途淘汰，现有测试设施做不到稳定复现。
该路径因此**列为未验证**，不计入 ✅。

> **`sequence = 0` 不等于"控制帧"**：它只表示"这帧不携带 Journal 序号"。线上有三类帧——
> ① 连接私有控制帧、② 非 Journal 数据帧（`Subscribe` 后补发的 `Health` 快照）、③ 正序号 Journal 事件帧。
> 只有 ③ 入 Journal、可重放、推进客户端位置、计入 Gap。分类表见
> [`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md) §9.7.0。S-02/S-03 的断言以"有无 Journal 位置"
> 为判据，因此对 ② 同样成立。

**截至 2026-12-09，这 5 项之外没有运行任何测试。** 其余 45 项当时是协议文档里的设计矩阵；2026-12-11 的 B-3 收尾另执行 RB-08 / LB-03 / BR-01 三项（§4.3），不改变本表的历史计数。

### §4.3 B-3 收尾的 G-07 / RB-08（2026-12-11）

| 项 | 原始要求 | 实际证据 | 结果 |
| --- | --- | --- | --- |
| G-07 | 重放期间广播溢出/接收端 `Lagged` 时，服务端不得错误宣告恢复成功；落为矩阵 LB-03 / BR-01 | 新增 `a_lagged_receiver_during_the_bridge_is_detected_before_the_terminator`、`a_bridge_terminates_while_a_continuous_publisher_is_running`（`crates/engine-server/tests/push_channel.rs`；原 `a_bridge_under_continuous_writes_terminates` 保留为有界辅助） | ✅ |
| RB-08 | 真实 Gap 路径下 `ReplayComplete.contains_gap` 与回放内容一致 | 复用 D-37 用例 `d37_a_replayed_gap_makes_the_terminator_report_an_incomplete_window`；逐条映射见矩阵 §7.1 | ✅ 不重复计测试 |

**G-07 的确定性触发**：新增测试专用 `RecoveryGate`（`crates/engine-server/src/ws/session.rs`），
仅在 `SessionConfig.recovery_gate = Some(...)` 时暂停真实会话；生产默认 `None`，配置文件、
环境变量和 server 启动路径都无法设置，未 `arm()` 时为空操作。两个暂停点分别位于
“订阅后、桥接快照前”和“桥接快照后、桥接写入前”，因此测试发布的事件确实进入
真实 Journal / 广播总线，而不是模拟一个失败结果。

- LB-03：`event_buffer=1`，桥接帧写出前发布 3 条真实事件；断言无 `ReplayComplete`，
  仅 `GoingAway(SubscriberOverflow)` 且 message 含 `during recovery`。
- BR-01：`event_buffer=64`；独立 Tokio 发布器在第二次握手前启动，20 ms 间隔持续
  发布真实事件（最多 512 条，每个事件等 Journal 前进），两个暂停点各再前进 3 条，
  读到 8 条实时帧后以原子信号停止并排空到最终序号。断言 `through == gate.snapshot()`、
  `replayed == 实际写出数`、桥接帧严格递增且落在 `(resume_after, through]` 并含
  `> bridge_base` 的持续发布帧、实时帧从 `through+1` 起稠密，最终帧数恰为
  `final_sequence - through`。原 `a_bridge_under_continuous_writes_terminates` 保留，
  但其“前后各两条”不足以单独满足矩阵的持续发布要求。

**结果**：`cargo test -p quant-engine-server --test push_channel` 43 passed, 0 failed
（B-3 收尾时 42 项 + 本轮新增持续发布 1 项）；工作区 362 passed；其余门禁结果见
§4.3 对应提交与 CI。
矩阵其余 50 项本轮未重新执行，仍按设计清单处理。

---

## 5. 本清单不声称的事

- ~~**不声称任何代码已实现或已修复。** B-2…B-6 全部是 ❌。~~ **已过期**：B-2 ✅、B-3 ✅（D-13-B；G-07/RB-08 于 2026-12-11 补齐）、B-4 ✅（D-13-C/D/E，2026-12-11）、B-5 ✅（D-30-A，2026-12-11）、B-6 ✅（D-30-B/C，2026-12-11）。
- **不声称 §4 的 53 项历史矩阵已全部执行。** 除 S-01…S-05（D-13-A）、D-13-B 的 4 项集成用例、1 项并发用例、2 项 hub 快照用例，以及 2026-12-11 的 RB-08 / LB-03 / BR-01 之外，其余仍只有设计条目。
- ~~**不声称 B-1 让 D-13 前进了一步。**~~ 已过期：B-1 后经 B-2、B-3 两轮实施，D-13 的服务端部分已落地。
- **不声称竞态 B 已全面复现。** G-07 的“桥接期 `Lagged`”已由 LB-03 确定性复现并验证失败路径；更广泛的生产负载证据仍未采集。
- **不声称 D-13 / D-30 可以整体关闭。** B-3 关闭只表示 D-13-B 的验收补齐；`TECHNICAL_DEBT.md` 中 D-13 的状态与 D-30 的收尾决定不由本轮代替。

---

## 6. M3.4 的完成判据（Definition of Done，供开工时对齐；不是准入清单）

> **注意**：本节是 M3.4 交付完成标准。准入结论见 §0；第 4 项（首个真实 spawn E2E）属于 M3.4 实施交付物，不是开工前门禁。D-27 也在 M3.4 内关闭。

1. B-2…B-6 全部 ✅，且每项有对应测试通过；
2. §4 的 40 项全部有实现并通过，或有书面理由降级（不得静默减少）；
3. `cargo fmt --all -- --check` / `cargo clippy --workspace --all-targets -- -D warnings` / `cargo test --workspace` / Python 全套 / Web 全套全绿；
4. 首个真实 worker 的 spawn 有端到端证据（含 D-27 的 `.cmd`/`.bat` 实测）；
5. D-13 / D-30 在 `TECHNICAL_DEBT.md` 中**当场**由 open 改为 closed，且解除条件逐条对应到测试名。

第 5 条是顺手记下的一条规矩：本轮之前的教训是"文档说了、代码没守"反复出现，因此关闭债务时必须能指出**哪一条测试**守住了它。

---

## 7. 签字位

| 角色 | 结论 | 日期 |
| --- | --- | --- |
| 设计（第五轮） | 方案 D 定稿，ADR-0016 Accepted | 2026-12-09 |
| 收尾审查（2026-12-12） | **READY WITH TECHNICAL DEBT**；建议批准进入实施准备 | 2026-12-12 |
| 人工审查 | **待签** | — |
| 开工授权 | **未授权**（M3.4 未启动） | — |
