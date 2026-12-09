# D-13-B 测试矩阵

> **状态**：**全部未执行。** 本文是设计阶段的测试清单，不代表任何测试已写或已通过。
> **基线**：`c087c340a5896136ce9ecea1f8dd6b09ea95a209`
> **设计依据**：[`D13_B_REPLAY_COMPLETE_DESIGN.md`](D13_B_REPLAY_COMPLETE_DESIGN.md)
> **上游矩阵**：[`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md) §10 的 `R-01…R-06`、`F-01…F-06`、`S-02`、`G-07`

---

## 0. 计数与去重声明

| 项 | 数量 | 说明 |
| --- | --- | --- |
| 本矩阵条目 | **16** | `RB-01…RB-16` |
| 其中 D-13-B 内可执行 | **11** | `RB-01…RB-08`、`RB-10`、`RB-14`、`RB-15` |
| 条件执行（取决于裁决 R-01） | **1** | `RB-09`：服务端是否代做去重未定，两套断言互斥 |
| 阻塞于 D-13-C | **1** | `RB-12`：没有 `Gap` 帧，`contains_gap == true` 无法构造 |
| 需要尚未具备的测试设施 | **2** | `RB-13`（重放中途杀进程）、`RB-16`（握手期广播溢出） |
| 已执行 | **0** | — |

**不重复计数**：本矩阵**不新增**验收概念，只是把上游矩阵里与 `ReplayComplete` 直接相关的行拆成可执行的测试。对应关系见每行"验收编号"列。上游 `R-01…R-06` 的六项要求全部落在本矩阵内（`RB-01/02/03/09/12/13/15`），不另计。

`RB-08` 是唯一没有上游编号的条目——它守的是 `TECHNICAL_DEBT.md` §3ter.1 记的"`through` 与快照不同锁会静默丢一帧"。

---

## 1. 层级定义

| 代号 | 层级 | 位置 | 说明 |
| --- | --- | --- | --- |
| **U** | 单元 | `crates/engine-server/src/ws/hub.rs` `mod tests` | 只碰 `EventJournal`，不起 socket |
| **I** | Rust 集成 | `crates/engine-server/tests/push_channel.rs` | `TestEngine::start()` + 真实 WebSocket |
| **W** | Web 客户端 | `web/src/api/pushChannel.test.ts` | 假 socket，验证客户端状态机 |
| **E** | 真实进程端到端 | `scripts/integration.ps1` / 新增 `e2e` 步骤 | 出货二进制 + 真 socket |

---

## 2. 矩阵

### 2.1 基本发送与终止

| 编号 | 测试名称 | 层级 | 前置条件 | 操作步骤 | 预期结果 | 验收编号 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **RB-01** | `a_resuming_client_receives_replay_complete_after_the_replayed_frames` | I | 环内已有 ≥3 帧；客户端 `resume_after = 第1帧` | 连接 → 读 `Welcome` → 依次读帧直到 `ReplayComplete` | 顺序为 `Welcome(seq 0)` → `Event(>resume_after)` ×n → `ReplayComplete(seq 0)`；`through >= 已收到帧的最大序号`；`replayed == 实际收到的 Event 帧数`（**不能**断言 `through == 最后一帧`：握手期间可能仍有帧发布。） | R-01、R-02 | ❌ 未执行 |
| **RB-02** | `replay_complete_carries_no_journal_position` | I | 同 RB-01 | 检查 `ReplayComplete.sequence` | `== 0`（`SEQUENCE_CONTROL`），且该帧不出现在后续重放中 | S-02 | ❌ 未执行 |
| **RB-03** | `an_up_to_date_client_still_receives_replay_complete` | I | `resume_after == journal.last_sequence` | 连接 | 收到 `Welcome` 后**立即**收到 `ReplayComplete`；`replayed == 0`；`through == resume_after` | R-02 | ❌ 未执行 |
| **RB-10** | `replay_complete_is_sent_exactly_once_per_connection` | I | 正常握手 | 读完握手期所有帧后，进入实时阶段再发布 5 帧并读取 | 全过程中 `ReplayComplete` 计数恰为 1 | R-06 | ❌ 未执行 |
| **RB-15** | `replay_complete_precedes_any_live_frame` | E | 出货二进制；订阅产生周期事件的 channel | 真实连接并保持 2s，抓完整帧序列 | `ReplayComplete` 出现在所有 `sequence > through` 的帧之前；无穿插 | R-01 | ❌ 未执行 |

### 2.2 Fresh 与历史完整性

| 编号 | 测试名称 | 层级 | 前置条件 | 操作步骤 | 预期结果 | 验收编号 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **RB-04** | `a_fresh_client_is_told_its_history_is_complete` | I | `TestEngine` 刚启动且**未发生淘汰**（`evicted_before == 0`）；环内可以已有帧，不要求空环 | `resume_after = 0` 连接 | `Welcome.history_complete == true`；`Welcome.first_available_sequence == 1`；`ReplayComplete.contains_gap == false` | F-01 | ❌ 未执行 |
| **RB-05** | `a_fresh_client_after_eviction_is_not_resynced_but_is_told_history_is_incomplete` | I | 发布次数 > `journal_capacity`，使 `evicted_before > 0`。注意 `TestEngine::start()` 无容量入口，需按配置注入小容量（`websocket.journal_capacity`）而不是真的发 512+ 帧 | `resume_after = 0` 连接 | `Welcome.resync_required == false`；`history_complete == false`；`first_available_sequence == evicted_before + 1`；`ReplayComplete` **仍然发送**，且 `contains_gap == false` | F-02 | ❌ 未执行 |
| **RB-06** | `a_position_before_the_retained_range_requires_resync` | I | `evicted_before > 0` | `resume_after = 1`（< evicted_before，非 0）连接 | `Welcome.resync_required == true`；无重放帧；`ReplayComplete` 仍发送且 `replayed == 0` | F-06 | ❌ 未执行 |

### 2.3 计数、边界与一致性

| 编号 | 测试名称 | 层级 | 前置条件 | 操作步骤 | 预期结果 | 验收编号 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **RB-07** | `replayed_counts_only_frames_on_granted_channels` | I | 发布两类 channel 各 3 帧 | 只订阅其中一类后连接 | `replayed == 3`；`through` 仍等于全局水位（**大于**最后一帧已发序号）；实际收到恰 3 帧 | F-05 | ❌ 未执行 |
| **RB-08** | `through_is_taken_from_the_same_snapshot_as_the_replayed_frames` | U | `EventJournal::with_capacity(n)` | 并发 `push` 的同时调用 `replay_after`，重复 100 次 | 每次 `through >= messages.last().sequence`；`messages` 连续无洞；`through` 不超过调用时刻的 `last_sequence` | 新增（§3ter.1） | ❌ 未执行 |
| **RB-11** | `replay_complete_is_never_journaled` | U | — | 用 `through` 作为 `resume_after` 再取一次 `replay_after` | 返回 `UpToDate`（或空 `Messages`）；`ReplayComplete` 不作为 Journal 条目出现在任何重放里 | S-01/S-02 扩展 | ❌ 未执行 |
| **RB-14** | `an_unknown_server_message_does_not_move_the_position` | W | 现有 `pushChannel.test.ts` 设施 | 投递一个 `replayComplete` 分支（当前解码为 `ignore`）后检查状态 | `lastSequence` 不变；连接保持 `open`；无异常抛出不重连 | 冻结现状（D-30 前置） | ❌ 未执行 |

### 2.4 竞态、Gap 与异常

| 编号 | 测试名称 | 层级 | 前置条件 | 操作步骤 | 预期结果 | 验收编号 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **RB-09** | `a_frame_published_during_the_handshake_reaches_the_client_once` | I | 能在 `subscribe` 与快照之间注入一次 `push`（测试用钩子） | 连接并统计 `onEvent`/帧接收次数 | **裁决 A（批准服务端去重）**：该帧只出现 1 次，且 `sequence <= through`。**裁决 B（不批准）**：该帧出现 2 次——测试须断言"重复存在"并把 AUD-19 标为 open，**不得**通过删除断言变绿 | R-03 / G-07 | ⏸ 条件 |
| **RB-12** | `a_replay_containing_a_gap_does_not_report_complete` | I + W | **需要 `Gap` 帧存在（D-13-C）** | 构造重放区间内含 `Gap` | `contains_gap == true`；`Stream` 落 `incomplete` 而非 `complete` | R-04 | 🚫 阻塞 |
| **RB-13** | `a_client_disconnected_mid_replay_replays_the_same_range_on_reconnect` | E | 需能在重放写入中途终止连接 | 断开 → 重连（`resume_after` 未变） | 重放区间与首次完全一致；无跳帧、无重复应用 | R-05 | ⚠ 设施缺失 |
| **RB-16** | `a_backlog_during_the_handshake_ends_in_going_away` | I | 发布速率超过 `frame_buffer`（默认 256） | 握手期间持续发布，随后进入实时循环 | 会话以 `GoingAway(SUBSCRIBER_OVERFLOW)` 结束——**记录现状**，不声称已修复 | G-07 | ⚠ 设施缺失 |

---

## 3. 执行顺序建议（获授权后）

```text
U 层先做：RB-08、RB-11        ← 不依赖 socket，最快反馈
   ↓
I 层：RB-01、RB-02、RB-03、RB-10、RB-04、RB-05、RB-06、RB-07
   ↓
裁决 R-01 → RB-09（二选一断言）
   ↓
W 层：RB-14（冻结现状）
   ↓
E 层：RB-15；RB-13/RB-16 待设施
   ↓
D-13-C 完成后：RB-12
```

## 4. 本矩阵不声称的事

- 不声称任何一项已执行、已通过或已写测试代码。
- 不声称 `RB-12` 可在 D-13-B 内完成——它**依赖 D-13-C**。
- 不声称 `RB-09` 有唯一正确断言——它取决于尚未裁决的 R-01。
- 不声称 `RB-13`/`RB-16` 可以在现有设施下运行——两者都缺前置能力。
