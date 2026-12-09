# Journal Gap 协议 · 第五轮定稿复核报告

- **基线提交**：`0b8169a`（工作树干净，`main...origin/main` 差 `0 0`）
- **本轮性质**：只读复核 + 文档定稿。**未修改任何生产代码、测试、Proto、CI、依赖清单。**
- **产物**：ADR-0016（新增）、`JOURNAL_GAP_PROTOCOL.md`（2.0 → 3.0）、`M0_M3_CONSISTENCY_AUDIT.md`（1.3 → 1.4）、本报告
- **未做**：未关闭 D-13 / D-30，未修改 `TECHNICAL_DEBT.md` 状态，未开始 M3.4，未运行任何测试
- **后续状态（2026-12-09）**：本报告 §7 的五项待裁决 **J-1…J-5 已全部获批**。落实记录见 [`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md) §14（裁决记录）、[`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md) §10.1、[`M3_4_PRECONDITIONS.md`](M3_4_PRECONDITIONS.md)。**获批不等于实现**——本报告描述的所有机制至今仍无一落地。

---

## 1. 范围与方法

第五轮的任务不是"再找一个缺陷"，而是把前四轮的结论收敛成**可以直接开工的规范**。因此本轮的工作量集中在三件事：

1. **把方案 D 变成可裁决的载体**——它改变对外可见行为（`Welcome.sequence` 由正整数变 0），不能只写在设计文档里。
2. **补掉 ReplayComplete 这个洞**——第四轮用"`sequence > replayed_through`"作重放终止条件，在有后续事件时成立，在重放为空或末尾恰为最后一帧时**无法终止**。
3. **诚实标注哪些是设计、哪些是现状**——最典型的是 `resume_after` 的"已应用"语义，代码里并不成立。

方法：读码取证（`hub.rs`、`session.rs`、`pump.rs`、`channels.rs`、`events.proto`、`system.proto`、`pushChannel.ts`、`frames.ts`），交叉核对四份文档的每一条可验证断言，再用同一套断言回扫审计文档的计数与引用。

---

## 2. 九项交付核对

| # | 任务要求 | 交付位置 | 状态 |
| --- | --- | --- | --- |
| 1 | 方案 D 的独立 ADR（11 章，区分决策/待实现/未验证） | [`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md) | ✅ 11 章齐全，§11 逐类声明 |
| 2 | 统一序号模型（8 字段 + 10 问 + 证明"已处理"） | 协议 §4 | ✅ 8 字段定义表 + 字段编号表 + 10 问逐答 + §4.3 承认证明不了并给修法 |
| 3 | ReplayComplete（11 属性 + 4 时序） | 协议 §5 | ✅ 11 属性 + §5.3 撤回论证 + §5.4 发送边界 + 4 条时序 |
| 4 | 三维状态机（10 项 + 不变量 + 三个"不等于"） | 协议 §6 | ✅ 状态定义 / INV-1..4 / 合法与非法转换 / 十条逐答 / §6.6 |
| 5 | Fresh/Gap/Retention/Epoch 矩阵（10 场景，三判断分开） | 协议 §7 | ✅ 10 行矩阵 + §7.1 三条判断 + §7.2 防活锁四条件 |
| 6 | Gap 实时投递与单写者（8 项，两条路径不混谈） | 协议 §8 | ✅ 两路径对照表 + 8 问逐答 + 单写者约束 + 闭环缺口逐行标注 |
| 7 | 兼容性与 Proto（8 字段/消息，四层区分） | 协议 §9 + ADR §6 | ✅ L-parse/L-oneof/L-semantics/L-silent + 兼容矩阵 + AUD-15 重审 |
| 8 | 测试矩阵（重排 24 项 → 新矩阵） | 协议 §10 | ✅ **34 项**，含第四轮 24 项的逐项映射 |
| 9 | 依赖与阶段门禁（不得把完整性问题推到 M4） | 协议 §11 + ADR §8 | ✅ 任务表 + 门禁图 + "不得推迟"清单 + Snapshot-RPC 的倒置理由 |

**最终报告要求的九项内容**（提交 SHA / 文件清单 / CI 状态 / ADR 决策 / ReplayComplete 设计 / 三维状态机 / 矩阵数量与分类 / 未决问题 / D-13·D-30 状态 / M3.4 未启动）见 §7。

---

## 3. 自查中发现并修正的三处问题

这三处都是**我自己在第二轮写下的内容**，属于本轮自查的净收益，不是外部指正。

### 3.1 `first_available_sequence` 的 `0` 与"无历史"语义冲突

v3.0 初稿定义为"环内最老条目的序号；**环空时为 0**"。问题是：环空有两种成因——从未写入过（`last_sequence == 0`），以及全部被淘汰（`last_sequence > 0`）。两者都返回 `0` 时，客户端无法区分"这台服务器刚起来"和"你的全部历史已被淘汰"。

**修正**：定义为恒等于 `evicted_before + 1`。于是：

- 从未写入：`evicted_before = 0` → `first_available = 1` > `last_sequence = 0` → 空，判据唯一；
- 全部淘汰：`evicted_before = last_sequence` → `first_available = last_sequence + 1` > `last_sequence` → 也是空，但 `last_sequence > 0` 已说明"曾经有过"。

一个表达式同时表达两种情况，且 `first_available > last_sequence` 成为唯一的空判据。

### 3.2 `ReplayComplete` 与 `Gap` 的子字段编号缺失

字段编号表只给了顶层（`Gap = 13`、`ReplayComplete = 14`），没给子字段。实现轮会临时编，而 `.proto` 一旦发布编号就不可改。**修正**：补齐 `through = 1` / `replayed = 2` / `contains_gap = 3`、`after_sequence = 1` / `lost_count = 2`。

### 3.3 ADR 与协议文档对"重放边界"的表述不一致

ADR 初稿只写了"用 `ReplayComplete`"，没有写"撤回 `Welcome.replayed_through`"，而协议文档 §5.3 用了整整一节论证撤回。四份文档交叉核对时这条不一致会直接暴露。**修正**：ADR 增补 D-12 / D-12a（重放边界唯一真值 + 撤回理由），并在 §11 归类为"设计决策"。

---

## 4. 四份文档的一致性核对

对每一条**同时出现在两处以上**的断言，逐一回扫。

| 断言 | ADR | 协议 | 审计 | 一致 |
| --- | --- | --- | --- | --- |
| 正号只由 `push()` 分配，`reserve()` 删除 | D-1、D-3 | §4.1、§4.2#1 | E-8/E-9/E-10/E-11 | ✅ |
| 六类控制帧 `sequence = 0` | D-2 | §4.1、§4.2#4、§9.6、S-02 | AUD-21 | ✅ |
| `Fresh` 在淘汰判定前短路，永不 `resync` | D-5 | §4.4、§7.2、F-02 | AUD-18 | ✅ |
| 重放边界唯一真值是 `ReplayComplete.through` | D-12、D-12a | §5.2、§5.3 | v1.4 修订段 | ✅ |
| `resume_after` = 已应用（**当前不满足**） | D-8…D-11 | §4.3 | v1.4 §6.8 | ✅ |
| 能力走 `features` 不进 `minor` | §6.2、R-6 | §9.2、§9.5 | AUD-15 | ✅ |
| 旧客户端首个 Gap 时断开 | §6.3 | §9.3、§9.4、F-10/K-02 | AUD-16 邻接 | ✅ |
| Gap 无条件放行、频道归属 `SYSTEM` | — | §3.1 | AUD-16 | ✅ |
| 两条 `Lagged` 路径不得混谈 | — | §8.1 | E-8/E-9 | ✅ |
| 矩阵 34 项 = 5+6+10+6+4+2+1 | §8 引用 9 项门禁 | §10.8 | 无计数 | ✅ 算术核对通过 |
| 钱包字段编号 6/8/10/11/13/14 | §6.2（features 6/8） | §4.1 | — | ✅ |

**未发现残留的第三轮/第四轮旧结论**：全文检索 `replayed_through` 只剩"撤回/不复用"语境的四处；`六态机` 只剩"已废弃"语境的引用；`24 项` 已全部替换为 34。

---

## 5. 已知弱项（诚实清单）

以下四条**不是通过项**，是实现轮必须处理或评审必须知道的风险。

### 5.1 F-10 与 K-02 是同一场景的两个断言

F-10（"旧客户端不支持 Gap → 断开"）与 K-02（"新服务端 + 旧客户端 → 断开"）描述的是**同一个集成测试**，只是断言位置不同（客户端观察到 `GoingAway` / 服务端记录断开原因）。若评审要求严格去重，矩阵的**独立用例数是 33，不是 34**。

本报告保留 34 的计数，因为两处断言确实独立失败；但不应把它当作"34 个不同的 bug 面"。

### 5.2 S-05（`grep reserve`）的断言太粗

`grep -r reserve crates/` 会命中注释、文档字符串、以及 `Vec::reserve`（虽然本项目未见）。真正要断言的是 `EventJournal::reserve` 这个符号不存在。实现轮应改为：

```text
1. 编译期：删除该 fn 后剩余调用点全部编译失败（最可靠）；
2. 或：`pub fn reserve` 在 hub.rs 中零命中。
```

**"编译失败即证明"优于"grep 零命中"**，因为前者覆盖了全部调用面。

### 5.3 `Gap.lost_count` 依赖一个未写进契约的前提

`lost_count` 定义为"丢失的**事件**条数"。这成立的前提是：**pump 的 broadcast 总线上只承载 Journal-bound 帧**。当前成立（`pump.rs:72-75` 的 `record_and_publish` 是唯一发布点），但没有任何东西强制它继续成立——若将来有人往那条总线发一条不入环的诊断帧，`Lagged(skipped)` 就会把诊断帧算进丢失数，`lost_count` 变成谎报。

**建议**：在 `pump.rs` 的发布函数上加注释锁定该前提，或让 `lost_count` 改名为 `skipped` 并在文档里注明"包含总线上的所有被跳过消息"。

### 5.4 窗口与平台

- **Windows/Linux 行为差异无验证**：CI 只有 Windows（AUD-02 / D-28）。本协议涉及的 `broadcast` 与 `select!` 语义跨平台一致，但"未验证"就是未验证。
- **`replay_after` 需要签名变更**：`ReplayComplete.through` 要的是**快照时刻**的 `last_sequence`，而当前 `replay_after` 只返回帧序列。实现轮必须让它同时返回快照水位，否则调用方只能事后重读——而事后读到的是更大的值，`through` 就会失真。**这是本轮发现但未写进任务拆分的实现约束**，已记入 §6。
- **`SparseSequence` 的处置未定**：方案 D 之后它不再必要，但删除它属于客户端重构，不在 D-13 范围内。保留则积累死代码（ADR R-4）。留待 D-30 收尾时决定。

---

## 6. 补充到任务拆分的一条

| 任务 | 新增内容 | 原因 |
| --- | --- | --- |
| **D-13-B**（原：ReplayComplete） | **追加**：`replay_after` 必须一并返回"快照时刻的 `last_sequence`"，作为 `ReplayComplete.through` 的唯一来源 | 事后重读 `journal.last_sequence()` 拿到的是**更大**的值（重放期间仍在 push），`through` 会虚高，客户端的去重上界与终止判定同时失真 |

这不是新任务，是 D-13-B 的**实现约束**。已在本节记录，未改动协议 §11 的任务表（避免把"实现细节"写进"依赖与门禁"）。

---

## 7. 最终报告

### 7.1 提交

| 项 | 值 |
| --- | --- |
| 基线 | `0b8169a` |
| 本轮提交 | 由交付报告给出——文档无法包含自身的提交 SHA（写入即改变 SHA） |
| 修改文件 | `docs/adr/0016-journal-sequence-model.md`（新增）、`docs/JOURNAL_GAP_PROTOCOL.md`、`docs/M0_M3_CONSISTENCY_AUDIT.md`、`docs/JOURNAL_GAP_REVIEW_ROUND5.md`（新增） |
| 生产代码 / 测试 / Proto / CI | **零改动** |

### 7.2 方案 D 的 ADR 决策

[ADR-0016](adr/0016-journal-sequence-model.md)，**状态 Proposed**。核心：正号只由 `EventJournal::push()` 分配；六类控制帧 `sequence = 0`；删除 `reserve()`；`Fresh` 在淘汰判定前短路；能力走 `features` 而非 `minor`；重放边界唯一真值是 `ReplayComplete.through`。**待人工批准**（J-1）。

### 7.3 ReplayComplete 的最终设计

独立控制帧（`body = 14`），`sequence = 0`，不入环、不广播、不参与重放。字段 `through` / `replayed` / `contains_gap`。每条连接**恰好一次**，在全部重放帧之后、进入实时循环之前发出。**重放为空时仍然发送**（`through = last_sequence`、`replayed = 0`）——这是它相对 `Welcome.replayed_through` 的唯一实质优势：终止条件不再依赖"后面还有事件"。

### 7.4 三维状态机

`TransportState`(disconnected/connecting/connected) × `StreamState`(replay_pending/complete/incomplete/unverified) × `ApplicationState`(complete/incomplete/awaiting_snapshot)。不变量 `ApplicationState.complete ⇒ StreamState.complete`（INV-1）、`Transport ≠ connected ⇒ Stream ≠ complete`（INV-2）、`awaiting_snapshot` 不因重连成功转 `complete`（INV-4）。`complete` 的唯一入口是 `ReplayComplete` 且 `history_complete && !contains_gap` 且从未收到 Gap。

### 7.5 测试矩阵

**34 项**：S 5 / R 6 / F 10 / G 6 / C 4 / K 2 / M 1。覆盖分布：**E 4**（已有）/ **M 2**（需改）/ **N 28**（新增）/ **U 0**。第四轮 24 项：删 3（#7/#8/#24）、合并 1（#20）、升级 1（#22）、保留 19，逐项映射见协议 §10.8。**全部未执行。**

### 7.6 尚未解决的问题

| # | 问题 | 归属 |
| --- | --- | --- |
| 1 | `resume_after` 的"已应用"语义当前不成立（`advanceTo` 在 `onEvent` 之前） | D-30-A，M3.4 前置 |
| 2 | `replay_after` 必须返回快照水位（§6） | D-13-B 实现约束 |
| 3 | `Gap.lost_count` 依赖"总线只承载 Journal 帧"这一未写进契约的前提 | D-13-C |
| 4 | `SparseSequence` 保留还是删除 | D-30 收尾 |
| 5 | Snapshot-RPC 缺失，`awaiting_snapshot` 是终态 | M4 独立立项 |
| 6 | WS 的版本检查仍只比 `major`（AUD-15） | 独立清理项，不阻塞 D-13 |
| 7 | Linux CI 覆盖（AUD-02 / D-28） | 建议 M3.4 前 |

### 7.7 D-13 / D-30 状态

**两者均保持开放。** `TECHNICAL_DEBT.md` 未改动。协议定稿不等于问题关闭——关闭条件是 M3.4 的实现与测试落地。

### 7.8 M3.4

**未启动。** 未创建任何代码、未运行任何测试、未修改任何 Proto 或 CI 配置。

---

## 8. 结论

第五轮把前四轮的结论收敛成了一份**可执行**的规范，并修掉了自己留下的三个不一致（§3）。最重要的产出不是新增的字段，而是**两条诚实的否定**：

1. **`Welcome.replayed_through` 不够用**——数值边界不是终止信号，必须换成显式帧。
2. **`resume_after` 的强语义当前不成立**——代码证明的是"收到"，不是"已应用"。若不修，Gap 机制就位后重放仍会跳帧。

这两条都是"原以为已经解决、实际没有"的问题。把它们写进待实现约束，比假装它们不存在更有价值。

**下一步**：等待人工裁决 J-1…J-5（协议 §14）。J-1 是闸门——ADR-0016 不批准，D-13-A 无法开工。
