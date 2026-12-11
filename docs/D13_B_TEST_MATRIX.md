# D-13-B — `ReplayComplete` 测试矩阵 v3.1

| 项 | 值 |
|---|---|
| 版本 | v3.1（第四轮：原子快照与统计修正） |
| 基线 | `main` @ `0ad0124` |
| 设计依据 | `docs/D13_B_REPLAY_COMPLETE_DESIGN.md` v3.1 |
| 条目数 | **53**（v2 的 31 项全部保留，其中 4 项修订；v3 新增 19 项；v3.1 新增 3 项） |
| 执行数 | **3**——仅 B-3 收尾的 RB-08/LB-03/BR-01；其余条目仍为设计快照，见 §7 |

> **首要口径**：本矩阵主体是 2026-12-09 的**设计测试清单**，状态列保留设计时判定。D-13-B 已实现；2026-12-11 的 B-3 收尾只执行并核对了 RB-08、LB-03、BR-01 三项（见 §7），其余条目未在本轮重新执行，不得由本矩阵推算通过数。

## 1. 图例

**层级**：`U` 单元 / `I` Rust 集成 / `W` Web 客户端 / `E` 真实进程端到端 / `P` 属性测试

**可执行状态**（互斥，四选一）：
- `now` —— 现在就能跑，只验证**当前**行为（不含未实现机制）
- `impl` —— 依赖 D-13-B 实施后才能跑
- `blk-C` —— 阻塞于 D-13-C（`Gap`）
- `blk-30` —— 阻塞于 D-30（客户端持久化与幂等）

**依赖阶段**：`D13B` / `D13C` / `D30` / `M3.4`

**设施**（独立维度，不与状态混算）：所需测试设施，`-` 表示用现有设施即可。故障注入类设施不改变状态判定——一条 `impl` 用例同时需要新设施时，状态仍是 `impl`。

## 2. 主矩阵

### RB — 终止帧与语义（8 项，全部 `impl`）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| RB-01 | `a_normal_replay_ends_with_a_terminator` | I | 订阅后发布若干事件，客户端从 `resume_after` 恢复 | 完成重放与桥接 | 收到恰好一帧 `ReplayComplete` | impl | D13B | - |
| RB-02 | `the_terminator_carries_no_journal_sequence` | I | 同上 | 检查终止帧 | `sequence == SEQUENCE_CONTROL(0)` | impl | D13B | - |
| RB-03 | `the_terminator_is_not_journaled_and_not_replayed` | I | 发终止帧后重连并重放 | 请求 `(resume_after, …]` | 重放结果不含 `ReplayComplete` | impl | D13B | - |
| RB-04 | `the_terminator_does_not_advance_the_client_position` | W | 客户端 `pushChannel` 收到终止帧 | 检查 `resume_after` | 位置仅在 §4.2 三条件满足时推进，帧本身不推进 | impl | D13B+D30 | - |
| RB-05 | `through_is_the_bridge_watermark`（**v3 修订**，原 `through_is_the_watermark_at_replay_start`） | I | 桥接快照时 `last_sequence = N2 > N1` | 读取终止帧 | `through == N2`；`through != N1` | impl | D13B | - |
| RB-06 | `replayed_counts_only_events_written_to_the_socket`（**v3 修订**：两段计数） | I | 初始重放 k 帧、桥接 j 帧 | 读取终止帧 | `replayed == k + j`；不含控制帧/Health 快照/终止帧自身 | impl | D13B | - |
| RB-07 | `contains_gap_is_false_in_d13b` | I | 正常恢复 | 读取终止帧 | `contains_gap == false` | impl | D13B | - |
| RB-08 | `contains_gap_true_path` | I | 构造 `(resume_after, N2]` 内部缺口 | 读取终止帧 | `contains_gap == true` | blk-C | D13C | 缺口注入 |

### NX — N1/N2/`through`/`replayed` 一致性与原子快照（5 项：新增 3 项 + v3.1 新增 2 项）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| NX-01 | `n1_and_n2_can_differ` | I | 重放期间持续发布，使桥接快照 > 初始快照 | 读取终止帧与两次水位 | `N2 > N1`；初始重放止于 `N1`，桥接覆盖 `(N1, N2]` | impl | D13B | 发布节流 |
| NX-02 | `through_is_fixed_when_the_bridge_snapshot_is_taken` | I | 终止帧发出后继续发布 | 比较终止帧前后 `through` | 后续实时事件序号 `> through`，`through` 不变 | impl | D13B | - |
| NX-03 | `replayed_sums_initial_and_bridge_writes` | I | 使两段都有可投递帧 | 读取终止帧 | `replayed == initial + bridge`，且 `replayed != through - resume_after` | impl | D13B | - |
| NX-04 | `the_replay_snapshot_carries_the_watermark_of_what_it_copied` | I | 快照取走后再 `push()` 一条 | 比较快照水位与内容 | 副本中最大序号 `<= through`；快照后写入的消息**不在**副本中；`through == 快照时刻的 last_sequence` | impl | D13B | - |
| NX-05 | `the_bridge_snapshot_refuses_an_interval_it_no_longer_holds` | I | 小环，使 `(N1, N2]` 在快照时已被淘汰 | 取桥接快照 | `complete == false`，且**不返回**被截断的帧集；据此不发送终止帧 | impl | D13B | 小环容量 |

### PS — 位置语义（7 项：保留 4 项 + 新增 3 项）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| PS-01 | `through_may_exceed_the_highest_sequence_the_client_receives` | I | 只订阅 `SYSTEM`，发布 Log/Market 事件 | 恢复 | `through` 为全局水位，客户端实收最大序号 `< through` | impl | D13B | - |
| PS-02 | `an_empty_replay_can_still_advance_through` | I | `resume_after == last_sequence` | 恢复 | `replayed == 0`，仍发终止帧，位置可推进至 `through` | impl | D13B | - |
| PS-03 | `replayed_zero_does_not_imply_through_equals_resume_after` | I | 重放区间全被通道过滤 | 恢复 | `replayed == 0` 但 `through > resume_after` | impl | D13B | - |
| PS-04 | `advancing_to_through_is_idempotent` | I | 位置已推进至 `through` | 重复恢复同一区间 | 无重复业务效果，返回空重放 | impl | D13B+D30 | - |
| PS-05 | `an_epoch_mismatch_sends_no_terminator`（新增） | I | `Hello.epoch` 与服务端不同 | 连接 | `Welcome.resync_required == true`，**无** `ReplayComplete` | impl | D13B | 可控 epoch |
| PS-06 | `a_resume_position_ahead_of_the_journal_sends_no_terminator`（新增） | I | `resume_after > last_sequence` | 连接 | `resync_required == true`，**无**终止帧 | impl | D13B | - |
| PS-07 | `an_unavailable_history_sends_no_terminator`（新增） | I | `0 < resume_after < evicted_before` | 连接 | `Unavailable` → `resync_required == true`，**无**终止帧 | impl | D13B | 小环容量 |

### SC — 订阅范围（5 项，新增）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| SC-01 | `an_unchanged_scope_allows_advancing_to_through` | I | `Hello.resume_scope == 本次授予集` | 恢复 | `history_complete` 按窗口判定；位置可推进 | impl | D13B | - |
| SC-02 | `an_added_channel_marks_history_incomplete` | I | `O = {SYSTEM}`，本次请求 `{SYSTEM, LOG}` | 恢复 | `history_complete == false`；新增通道补偿起点 = `first_available_sequence` | impl | D13B+D30 | - |
| SC-03 | `a_removed_channel_still_allows_advancing` | I | `O = {SYSTEM, LOG}`，本次请求 `{SYSTEM}` | 恢复 | `history_complete` 按窗口判定；位置可推进 | impl | D13B | - |
| SC-04 | `a_scope_authorisation_expansion_is_treated_as_an_added_channel` | I | 模拟授权由 `{SYSTEM}` 扩到 `{SYSTEM, HEALTH}` | 恢复 | 与 SC-02 同判定（新增即不完整） | impl | D13B | 授权桩 |
| SC-05 | `a_scope_authorisation_shrinkage_is_treated_as_a_removed_channel` | I | 模拟授权收缩 | 恢复 | 与 SC-03 同判定 | impl | D13B | 授权桩 |

> SC-04 / SC-05 用**请求集**模拟授权变化：当前无 RBAC（[代码]），授权维度恒为全集；两例验证的是"集合比较规则"对收缩/扩张的判定，不依赖真实授权层。

### PH — 阶段不变量与崩溃（4 项，新增，全部 `blk-30`）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| PH-01 | `a_crash_between_receipt_and_application_replays_the_event` | W | 收到事件未应用即切进程 | 重连 | 事件被重收，按序号自动去重，无重复应用 | blk-30 | D30 | 进程重启夹具 |
| PH-02 | `a_crash_after_application_without_persisting_the_position_replays` | W | 已应用但未持久化位置 | 重连 | 事件被重收，业务状态幂等 | blk-30 | D30 | 夹具 |
| PH-03 | `persisting_the_position_without_the_business_state_loses_an_update` | W | 位置已提交、业务未提交 | 重连 | **必须暴露为失败**——证明位置与业务状态必须同事务 | blk-30 | D30 | 夹具 |
| PH-04 | `a_crash_after_receiving_the_terminator_replays_the_window` | W | 收终止帧未持久化 | 重连 | 重收 `(resume_after, through]`，无重复应用 | blk-30 | D30 | 夹具 |

> PH-03 是**反向证据测试**：它断言当前"位置与业务分离提交"会丢更新。D-30 修好后本用例转为正向。

### LB — Lagged 与实时边界（8 项保留，其中 LB-03 v3 修订）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| LB-01 | `live_events_published_during_replay_are_not_lost` | I | 重放期间持续发布 | 恢复完成后比对 | 无丢失（经桥接覆盖 `(N1, N2]`） | impl | D13B | 发布节流 |
| LB-02 | `an_overflowing_receiver_does_not_receive_a_success_terminator` | I | 实时阶段使接收端溢出 | 恢复 | 收 `GoingAway(SubscriberOverflow)`，**无**终止帧 | impl | D13B | 溢出注入 |
| LB-03 | `a_lagged_receiver_during_the_bridge_is_detected_before_the_terminator`（**v3 修订**，原 `a_lagged_bridge_is_recovered_from_the_journal`） | I | 桥接发送期间使接收端溢出 | 恢复 | 阶段 4 探针检出 `Lagged`，不发终止帧，`GoingAway` | impl | D13B | 溢出注入 |
| LB-04 | `the_bridge_closes_the_gap_between_replay_and_live` | I | 重放与实时之间有空档 | 恢复 | `(resume_after, through]` 无空洞 | impl | D13B | - |
| LB-05 | `a_live_frame_equal_to_through_is_dropped` | I | 实时帧 `sequence == through` | 投递 | 被 R-01 丢弃 | impl | D13B | - |
| LB-06 | `a_live_frame_below_through_is_dropped` | I | 实时帧 `sequence < through` | 投递 | 被 R-01 丢弃 | impl | D13B | - |
| LB-07 | `a_live_frame_above_through_is_delivered` | I | 实时帧 `sequence > through` | 投递 | 正常送达 | impl | D13B | - |
| LB-08 | `a_live_lag_ends_with_going_away_not_a_terminator` | I | 实时阶段 `Lagged` | 恢复 | `GoingAway`，无第二个终止帧 | impl | D13B | 溢出注入 |

> **LB-03 的修订理由**：v2 假设"桥接 Lagged 后从 Journal 恢复"，但 v3 的桥接是单次 Journal 快照（设计 §6.3），不靠重试恢复。v3 中接收端在桥接**之前**建立（`frames.subscribe()` 推迟到初始重放之后），所以桥接发送期间确实可能积累溢出；该溢出必须在终止帧**之前**被阶段 4 的探针检出，否则会退化成"成功终止帧 + `GoingAway`"。本用例断言的正是这条次序。

### BR — 桥接终止性（5 项：新增 4 项 + v3.1 新增 1 项）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| BR-01 | `a_bridge_terminates_while_a_continuous_publisher_is_running`（原 `a_bridge_under_continuous_writes_terminates` 见 §7） | I | 桥接期间持续发布（不停） | 恢复 | 在有限步内进入实时阶段；`through` 取桥接快照值 | impl | D13B | 持续发布 |
| BR-02 | `the_bridge_is_bounded_by_the_journal_capacity` | P | 任意发布速率 | 统计桥接投递帧数 | `bridge_written <= journal_capacity` | impl | D13B | 属性测试 |
| BR-03 | `an_eviction_during_the_bridge_sends_no_terminator` | I | 桥接快照后 `(N1, N2]` 被淘汰 | 恢复 | 失败，不发终止帧 | impl | D13B | 小环容量 |
| BR-04 | `a_frame_held_by_the_probe_is_sent_after_the_terminator` | I | 阶段 4 探针取到一帧 `> through` | 恢复 | 该帧在终止帧**之后**按序投递，不丢不重 | impl | D13B | 发布节流 |
| BR-05 | `an_event_written_after_the_bridge_watermark_reaches_the_live_path` | I | 桥接快照取完后立即 `push()` | 恢复并观察投递 | 该帧**只**经实时路径送达一次（不经桥接、不丢） | impl | D13B | 发布节流 |

### FR — 过滤豁免（4 项保留）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| FR-01 | `control_frames_are_never_watermark_filtered` | I | 投递 `sequence == 0` 控制帧 | 实时阶段 | 不被 R-01 丢弃 | impl | D13B | - |
| FR-02 | `a_request_scoped_health_snapshot_is_not_journaled` | I | 连接（`resume_after == 0`） | 检查 Journal | 无 `sequence == 0` 条目 | impl | D13B | - |
| FR-03 | `a_health_event_is_journaled_with_a_positive_sequence` | U | 发布 Health 事件 | 检查 Journal | 带正序号、可被重放 | now | - | - |
| FR-04 | `watermark_filtering_does_not_mask_lagged` | I | 同时存在旧帧与 `Lagged` | 实时阶段 | `Lagged` 仍走失败分支 | impl | D13B | 溢出注入 |

### FL — 失败路径（4 项保留，FL-01 v3 修订）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| FL-01 | `a_failed_write_before_the_terminator_sends_none`（**v3 修订**：覆盖初始重放与桥接两段） | I | `send()` 在任一阶段失败 | 恢复 | 无终止帧；连接结束 | impl | D13B | 写失败注入 |
| FL-02 | `a_disconnect_before_the_terminator_sends_nothing` | I | 客户端在终止帧前断开 | 断开 | 无终止帧副作用 | impl | D13B | - |
| FL-03 | `a_failed_terminator_write_ends_the_session` | I | 终止帧写失败 | 恢复 | 会话结束，无重试 | impl | D13B | 写失败注入 |
| FL-04 | `a_replayed_count_beyond_u32_is_rejected_not_truncated` | U | 构造 `replayed > u32::MAX` | 编码 | 返回错误，不静默截断 | now | - | - |

### W — Web 客户端（2 项保留）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| W-01 | `a_replay_complete_frame_does_not_move_the_resume_position` | W | 收到终止帧 | 检查 `resume_after` | 帧本身不推进；推进由 §4.2 三条件决定 | impl | D13B+D30 | - |
| W-02 | `an_unknown_oneof_is_ignored_without_closing` | W | 收到未知 oneof 分支 | 解码 | 忽略且不关连接 | now | - | - |

### E — 端到端（1 项保留）

| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |
|---|---|---|---|---|---|---|---|---|
| E2E-01 | `a_reconnect_resumes_from_the_declared_through` | E | 真实进程，客户端记账 | 断开→重连 | 从 `through` 之后恢复，无重复无丢失 | impl | D13B | 现有 e2e |

## 3. 任务书 22 条要求映射

| # | 要求 | 落点 |
|---|---|---|
| 1 | N1 与 N2 不相等 | NX-01 |
| 2 | `through` 固定为 N2 | RB-05（修订）、NX-02 |
| 3 | `replayed` 统计初始重放 + 桥接总数 | RB-06（修订）、NX-03 |
| 4 | 部分通道订阅 | PS-01 |
| 5 | 订阅范围保持不变 | SC-01 |
| 6 | 新增订阅通道 | SC-02 |
| 7 | 删除订阅通道 | SC-03 |
| 8 | 授权范围扩张 | SC-04 |
| 9 | 授权范围收缩 | SC-05 |
| 10 | 收到事件但未应用时崩溃 | PH-01 |
| 11 | 已应用但恢复位置未持久化 | PH-02 |
| 12 | 恢复位置持久化但业务状态未提交 | PH-03 |
| 13 | `ReplayComplete` 已收到但未持久化 | PH-04 |
| 14 | epoch 不匹配 | PS-05 |
| 15 | `resume_after` 超前 | PS-06 |
| 16 | 历史不完整 | PS-07 |
| 17 | 桥接持续写入 | BR-01 |
| 18 | 桥接有界终止 | BR-02 |
| 19 | 桥接期间 Journal 淘汰 | BR-03 |
| 20 | 桥接期间 `Lagged` | LB-03（修订，说明结构性不可能） |
| 21 | 桥接发送失败 | FL-01（修订） |
| 22 | `ReplayComplete` 发送失败 | FL-03 |

**22/22 全部有落点**；其中 4 条通过**修订既有用例**落点（#2、#3、#20、#21），未新增重复用例。

## 4. v2 → v3 变更

| 类型 | 编号 | 变更 | 理由 |
|---|---|---|---|
| 修订 | RB-05 | 标题与预期由"重放起点水位（N1）"改为"桥接水位（N2）" | `through = N2` 定案 |
| 修订 | RB-06 | 明确两个计数相加 | `replayed = initial + bridge` |
| 修订 | LB-03 | 由"桥接 Lagged 后从 Journal 恢复"改为"终止帧前任何 Lagged 都不产出终止帧" | v3 桥接不消费 `bus`，原前提失效 |
| 修订 | FL-01 | 覆盖初始重放与桥接两段 | 两段都可能写失败 |
| 新增 | NX-01…03 | N1/N2/through/replayed 一致性 | 消除 v2 定义冲突 |
| 新增 | PS-05…07 | epoch / 超前 / 历史不完整均**不发**终止帧 | §5.1 核心裁定 |
| 新增 | SC-01…05 | 订阅范围比较规则 | §3.5 |
| 新增 | PH-01…04 | 崩溃与持久化不变量 | §4.4 |
| 新增 | BR-01…04 | 桥接有界终止与探针暂存 | §6.3 / §6.4 |
| 未删 | 全部 31 项 | 无一删除 | — |

## 5. 汇总（v3.1 机械重算）

**按可执行状态**（四值互斥）：

| 状态 | 数量 | 条目 |
|---|---|---|
| `now` | **3** | FR-03、FL-04、W-02 |
| `impl` | **45** | 其余 45 条 |
| `blk-C` | **1** | RB-08 |
| `blk-30` | **4** | PH-01…04 |
| **合计** | **53** | |

校验：`3 + 45 + 1 + 4 = 53`。

**按层级**：

| 层级 | 数量 | 条目 |
|---|---|---|
| `U` | 2 | FR-03、FL-04 |
| `I` | 42 | 其余 |
| `W` | 7 | RB-04、PH-01…04、W-01、W-02 |
| `P` | 1 | BR-02 |
| `E` | 1 | E2E-01 |
| **合计** | **53** | |

校验：`2 + 42 + 7 + 1 + 1 = 53`。

> v3 的这一行误写成 `2 + 38 + 7 + 1 + 1 = 49`：`I` 类实为 42，`38` 是笔误，且合计因此与上表的 50 不一致。v3.1 由 §6 的脚本从表格本身重算，不再手写。

**按依赖阶段**：`D13B` 41 / `D13B+D30` 4 / `D30` 4 / `D13C` 1 / 无依赖 3 → 53。

**按测试设施**（独立维度，不与状态混算）：需**新建**设施的 23 条，其余 30 条用现有设施（含 `E2E-01` 的「现有 e2e」）→ 53。

**矩阵状态列没有「已执行」项**：`now` 的 3 条验证的是设计时的**当前**行为（`FR-03` 的 Journal 行为、`FL-04` 的截断拒绝、`W-02` 的未知 oneof 容忍），不是 D-13-B 的实现。B-3 收尾实际执行的 RB-08、LB-03、BR-01 是状态列之外的三条例外，见 §7；它们不改变本节 53 项设计计数。

## 6. 机械校验（v3.1 新增）

本矩阵的每一行都是一个 `| 编号 | 测试名 | 层 | 前置 | 操作 | 预期 | 状态 | 依赖 | 设施 |` 表格行。下面的脚本直接解析本文件，不依赖任何手工维护的汇总数字：

```python
import io, re, collections
rows = [l.rstrip("\n") for l in io.open("docs/D13_B_TEST_MATRIX.md", encoding="utf-8")]
ID = re.compile(r"(?:[A-Z0-9]{2,4}|W)-\d{2}")
ids, layers, status = [], collections.Counter(), collections.Counter()
for l in rows:
    if not l.startswith("|"):
        continue
    c = [x.strip() for x in l.strip().strip("|").split("|")]
    if len(c) < 7 or not ID.fullmatch(c[0]):
        continue
    ids.append(c[0]); layers[c[2]] += 1; status[c[6]] += 1
assert len(ids) == len(set(ids)), "duplicate test ids"
assert set(layers) <= set("UIWPE"), layers
assert set(status) <= {"now", "impl", "blk-C", "blk-30"}, status
print("total", len(ids))
print("layers", {k: layers[k] for k in "UIWPE"}, sum(layers.values()))
print("status", {k: status[k] for k in ("now", "impl", "blk-C", "blk-30")}, sum(status.values()))
assert sum(layers.values()) == len(ids)
assert sum(status.values()) == len(ids)
```

实际输出（本文件 v3.1，2026-12-09）：

```
total 53
layers {'U': 2, 'I': 42, 'W': 7, 'P': 1, 'E': 1} 53
status {'now': 3, 'impl': 45, 'blk-C': 1, 'blk-30': 4} 53
```

两条不变量由 `assert` 保证，任一不成立脚本即失败：**总数 = 各状态之和 = 各层级之和**。

### 6.1 v2 → v3.1 的保留与新增核对

- v2 的 31 项：**全部保留**，编号不变；其中 4 项内容修订（RB-05、RB-06、LB-03、FL-01）。
- v3 新增 19 项：NX-01…03、PS-05…07、SC-01…05、PH-01…04、BR-01…04。
- v3.1 新增 3 项：**NX-04、NX-05**（原子快照 §2.5）、**BR-05**（`> N2` 走实时路径）。
- 迁移等式：`31 + 19 + 3 = 53`。

## 7. 2026-12-11 B-3 收尾执行记录（RB-08 / LB-03 / BR-01）

本轮基线 `d4a4cd89f5e47075f49a28d25ab31ec856f4583b`。只执行并核对三项，
**不改写上面 53 项的状态列，也不据此宣称其余条目已执行**。

| 矩阵项 | 实际执行的测试 | 位置 | 结果 |
|---|---|---|---|
| RB-08 | `d37_a_replayed_gap_makes_the_terminator_report_an_incomplete_window` | `crates/engine-server/tests/push_channel.rs` | ✅ 复用 D-37，不重复计测试 |
| LB-03 | `a_lagged_receiver_during_the_bridge_is_detected_before_the_terminator` | 同上 | ✅ 本轮新增 |
| BR-01 | `a_bridge_terminates_while_a_continuous_publisher_is_running`（原 `a_bridge_under_continuous_writes_terminates` 保留为有界辅助用例） | 同上 | ✅ 本轮新增持续发布用例 |

### 7.1 RB-08 与 D-37 的逐条映射

RB-08 原始要求是“真实 Gap 路径下，终止帧的 `contains_gap` 与回放内容一致”。
D-37 用例逐条覆盖如下，因此不另写第二份等价测试：

| RB-08 断言 | D-37 中的证据 |
|---|---|
| Gap 确实进入服务端 Journal | 在建立任何订阅者之前调用 `journal_handle().push_gap(None, 0, 2)` |
| Gap 确实进入重放路径 | 客户端以 fresh 握手连接，Gap 不是实时帧 |
| 回放过滤不会意外排除 Gap | `recover()` 收集到的 `before` 中实际存在 `Body::Gap`；该断言同时守住了 D-37 修复的 `keep` 过滤缺陷 |
| `ReplayComplete.contains_gap` 与回放内容一致 | 同时断言 `complete.contains_gap == true` 与前置帧含真实 `Gap` |
| 有 Gap 的不完整历史不能被解释为完整恢复 | 服务端以 `contains_gap=true` 明确标注；Web 侧由 `pushChannel.test.ts` 的 “keeps the stream incomplete when ReplayComplete reports contains_gap (D-37)” 守住 |
| 断言真实协议帧，不构造预设对象 | 真实 socket + `ServerMessage::decode`；没有手工构造 `contains_gap=true` 的对象 |

### 7.2 G-07 的触发机制与断言

测试注入点为 `crates/engine-server/src/ws/session.rs` 的 `RecoveryGate`：
只在 `SessionConfig.recovery_gate = Some(gate)` 时生效，生产默认 `None`，配置文件和
环境变量都无法设置；未调用 `arm()` 时 `pause` 直接返回，所以同一测试可以先建立
普通连接。两个阶段分别是订阅后/桥接快照前、桥接快照后/桥接写入前。

- **LB-03**：`event_buffer = 1`；在桥接快照已取走、桥接帧尚未写出的位置暂停，
  向真实 Journal 发布 3 条事件并等待 Journal 前进，再放行。断言客户端**没有**
  收到 `ReplayComplete`，只收到 `GoingAway(SubscriberOverflow)`，且 message 含
  `during recovery`。
- **BR-01**：新增用例 `a_bridge_terminates_while_a_continuous_publisher_is_running`，
  `event_buffer = 64`。独立 Tokio 发布器在第二次握手前启动，以 20 ms 间隔持续发布
  真实 log 事件，最多 512 条；每个事件等待 Journal 前进后才发布下一条，测试用原子
  停止信号收尾，不靠随机 sleep。两个阶段各在暂停点等待 Journal 再前进 3 条，随后
  读取 8 条实时帧；停止发布器后一直读到 `final_sequence`。断言：发布器在快照阶段
  仍在运行、`through == gate.snapshot()`、`replayed == 实际写出数`、桥接帧严格递增
  且落在 `(resume_after, through]`、桥接帧中包含 `> bridge_base` 的持续发布帧、
  终止帧后的实时帧从 `through+1` 起稠密无缺，且最终恰好收到
  `final_sequence - through` 条。原 `a_bridge_under_continuous_writes_terminates`
  只发布快照前后各两条，已不足以单独满足矩阵的“持续发布（不停）”，保留为回归
  辅助，不删除、不弱化。

### 7.3 本轮执行结果

| 层级 | 命令 | 结果 |
|---|---|---|
| Rust（目标套件） | `cargo test -p quant-engine-server --test push_channel` | 43 passed, 0 failed |
| Rust（工作区） | `cargo test --workspace` | 362 passed, 0 failed |
| Python | `python -m pytest tests -q`（`python/quant_runtime`） | 111 passed, 10 skipped |
| Web | `npm run typecheck` / `npm run lint` / `npm test` / `npm run build` | 通过；256 passed, 28 skipped |
| 集成 | `pwsh -File scripts/integration.ps1` | All integration stages passed |

其余矩阵条目（含 BR-02…BR-05、LB-01…LB-02、LB-04…LB-08 等）本轮**没有重新执行**，
仍按设计清单处理；不得把本节三项的结果外推为它们已完成。
