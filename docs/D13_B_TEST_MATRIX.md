# D-13-B 测试矩阵（v2）

> 配套 `docs/D13_B_REPLAY_COMPLETE_DESIGN.md` v2。
> **本轮不执行任何 D-13-B 测试**：字段、过滤、桥接都尚未实现。凡标「现在可执行」的，只是对**当前已存在行为**的回归，不代表 D-13-B 已被验证。

## 口径

- **层级**：`U` 单元（crate 内 `#[cfg(test)]`）｜`I` Rust 集成（`crates/engine-server/tests/`，真实二进制 + 真实 socket）｜`W` Web（`web/src/api/*.test.ts`，vitest）｜`E` 端到端（`scripts/`，真实进程 + 独立客户端）
- **现在可执行**：`是` = 现在就能跑且应当通过；`否` = 依赖实施；`设施` = 需要新增测试设施才能确定性触发。
- **去重**：本文件与 `JOURNAL_GAP_PROTOCOL.md` §10 的 `S/R/F/G/C/K/M` 矩阵是**不同视角**：那边按设计项，这边按可执行用例。两处**不相加**，本文件的总数即 D-13-B 的测试口径。
- 与 v1 的 16 项映射见 §4。

## 1. 汇总

| 组 | 范围 | 数量 | 现在可执行 | 依赖实施 | 需新设施 | 阻塞他阶段 |
|---|---|---|---|---|---|---|
| RB | 终止帧基本契约 | 8 | 0 | 7 | 0 | 1 |
| PS | 部分订阅与水位 | 4 | 0 | 4 | 0 | 0 |
| LB | Lagged 与实时边界 | 8 | 0 | 4 | 4 | 0 |
| FR | 过滤豁免 | 4 | 2 | 1 | 1 | 0 |
| FL | 失败路径 | 4 | 0 | 4 | 0 | 0 |
| W | Web 客户端 | 2 | 0 | 2 | 0 | 0 |
| E2E | 真实进程 | 1 | 0 | 0 | 1 | 0 |
| **合计** | | **31** | **2** | **22** | **6** | **1** |

四栏互斥且合计等于总数：`2 + 22 + 6 + 1 = 31`。

层级分布：`U` 3 ｜ `I` 22 ｜ `W` 4 ｜ `E` 2。

## 2. 用例

### RB — 终止帧基本契约

| ID | 名称 | 层级 | 前置与步骤 | 预期 | 现在可执行 | 依赖 | 新设施 |
|---|---|---|---|---|---|---|---|
| RB-01 | `a_normal_replay_ends_with_a_terminator` | I | 发布 3 条事件；`resume_after=0` 连接；读帧直到 `replay_complete` | 收到终止帧；`Welcome` → 3 条事件 → `ReplayComplete` | 否 | 实施步骤 5 | — |
| RB-02 | `the_terminator_carries_no_journal_sequence` | I | 同上 | `ServerMessage.sequence == 0`；且终止帧后下一条 Journal 帧序号 > 0 | 否 | 实施步骤 5 | — |
| RB-03 | `the_terminator_is_not_journaled_and_not_replayed` | I | 连一次拿完终止帧；断开；用 `through` 再连 | 第二次不重放终止帧；`journal.len()` 未因终止帧增加 | 否 | 实施步骤 5 | — |
| RB-04 | `the_terminator_does_not_advance_the_client_position` | W | 构造 `replayComplete` 帧喂给 `PushChannel` | `lastSequence` 不变 | 否 | 实施步骤 6 | — |
| RB-05 | `through_is_the_watermark_at_replay_start` | I | 发布 5 条；连接；读到终止帧后再发布 2 条 | `through == 5` | 否 | 实施步骤 5 | — |
| RB-06 | `replayed_counts_only_events_written_to_the_socket` | I | 授予 2 个通道，只发其中 1 个通道的事件（3 条），另 2 条在他通道 | `replayed == 3`（不是 5、不是控制帧数） | 否 | 实施步骤 5 | — |
| RB-07 | `contains_gap_is_false_in_d13b` | I | 正常重放 | `contains_gap == false` | 否 | 实施步骤 5 | — |
| RB-08 | `contains_gap_true_path` | I | 需要制造重放区间内的空洞 | `contains_gap == true` 且客户端不宣告完整 | 否 | **阻塞 D-13-C** | — |

### PS — 部分订阅与水位

| ID | 名称 | 层级 | 前置与步骤 | 预期 | 现在可执行 | 依赖 | 新设施 |
|---|---|---|---|---|---|---|---|
| PS-01 | `through_may_exceed_the_highest_sequence_the_client_receives` | I | `resume_after=80`，`through=100`，通道只命中 85、92 | `through==100`、`replayed==2`、客户端最高收到 92；**不产生 Gap** | 否 | 实施步骤 5 | — |
| PS-02 | `an_empty_replay_can_still_advance_through` | I | 区间内全部事件被通道过滤；`resume_after < through` | `replayed==0` 且 `through > resume_after` | 否 | 实施步骤 5 | — |
| PS-03 | `replayed_zero_does_not_imply_through_equals_resume_after` | I | 同上，另加一例「区间无事件」 | 第二种 `through == resume_after`；两者可通过 `through` 值区分，客户端不得只凭 `replayed==0` 推断 | 否 | 实施步骤 5 | — |
| PS-04 | `advancing_to_through_is_idempotent` | I | 用 `through` 作 `resume_after` 再连一次 | 不重复投递；`replayed==0`；无 Gap | 否 | 实施步骤 3+5 | — |

### LB — Lagged 与实时边界

| ID | 名称 | 层级 | 前置与步骤 | 预期 | 现在可执行 | 依赖 | 新设施 |
|---|---|---|---|---|---|---|---|
| LB-01 | `live_events_published_during_replay_are_not_lost` | I | `resume_after=0`；重放期间持续发布；读到终止帧后继续读到全部实时 | 终止帧后无空洞；`> through` 全部到达 | 否 | 实施步骤 3 | — |
| LB-02 | `an_overflowing_receiver_does_not_receive_a_success_terminator` | I | `event_buffer=1`、`journal_capacity=8`；重放期间发布远超容量 | **收不到** `replay_complete`；收到 `GoingAway(SubscriberOverflow)` 或先补齐成功 | 设施 | 实施步骤 3+5 | **需要可注入的发送延迟/容量钩子** |
| LB-03 | `a_lagged_bridge_is_recovered_from_the_journal` | I | 同上，但期望走方案 B 补拉 | 客户端最终收到全部事件；终止帧 `through == last_sequence` | 设施 | 实施步骤 3 | 同上 |
| LB-04 | `the_bridge_closes_the_gap_between_replay_and_live` | I | 在 T1/T2 之间发布事件 | 该事件只投递一次，且 `<= through` | 设施 | 实施步骤 3 | 同上 |
| LB-05 | `a_live_frame_equal_to_through_is_dropped` | I | 构造 `sequence == through` 的实时帧 | 客户端收不到该帧 | 否 | 实施步骤 4 | — |
| LB-06 | `a_live_frame_below_through_is_dropped` | I | `sequence < through` | 收不到 | 否 | 实施步骤 4 | — |
| LB-07 | `a_live_frame_above_through_is_delivered` | I | `sequence == through + 1` | 收到 | 否 | 实施步骤 4 | — |
| LB-08 | `a_live_lag_ends_with_going_away_not_a_terminator` | I | 终止帧发送后让实时接收端掉队 | 收到 `GoingAway(SubscriberOverflow)`；**之前已发的终止帧不被追溯改写** | 设施 | 实施步骤 4 | 需要容量钩子 |

### FR — 过滤豁免

| ID | 名称 | 层级 | 前置与步骤 | 预期 | 现在可执行 | 依赖 | 新设施 |
|---|---|---|---|---|---|---|---|
| FR-01 | `control_frames_are_never_watermark_filtered` | I | 让 `through > 0`，触发 `Ack`/`Error` 等 `sequence==0` 帧 | 全部到达 | 否 | 实施步骤 4 | — |
| FR-02 | `a_request_scoped_health_snapshot_is_not_journaled` | I | 发 `Subscribe` | 收到 `Health`，`sequence==0`；`journal.len()` 不变 | **是（现状）** | — | — |
| FR-03 | `a_health_event_is_journaled_with_a_positive_sequence` | U | 经泵发布 `EngineEvent::Health` | `journal.last_sequence()` 递增；该帧 `sequence > 0` | **是（现状）** | — | — |
| FR-04 | `watermark_filtering_does_not_mask_lagged` | I | 容量 1 且持续发布 | 仍走 `Lagged` 分支，不被过滤吞掉 | 设施 | 实施步骤 4 | 容量钩子 |

### FL — 失败路径

| ID | 名称 | 层级 | 前置与步骤 | 预期 | 现在可执行 | 依赖 | 新设施 |
|---|---|---|---|---|---|---|---|
| FL-01 | `a_failed_replay_write_sends_no_terminator` | I | 重放中途关闭客户端读端 | 服务端报 `TransportError`；客户端从未收到 `replay_complete` | 否 | 实施步骤 3+5 | — |
| FL-02 | `a_disconnect_before_the_terminator_sends_nothing` | I | 握手后立刻断开 | 无终止帧；服务端不 panic | 否 | 实施步骤 5 | — |
| FL-03 | `a_failed_terminator_write_ends_the_session` | I | 断开后服务端仍尝试写终止帧（竞态） | `SessionEnd::TransportError`，不重试 | 否 | 实施步骤 5 | — |
| FL-04 | `a_replayed_count_beyond_u32_is_rejected_not_truncated` | U | 直接构造计数超过 `u32::MAX` 的路径（或 mock） | 返回内部错误，**不** `as u32` 回绕 | 否 | 实施步骤 5 | — |

### W — Web 客户端

| ID | 名称 | 层级 | 前置与步骤 | 预期 | 现在可执行 | 依赖 | 新设施 |
|---|---|---|---|---|---|---|---|
| W-01 | `a_replay_complete_frame_does_not_move_the_resume_position` | W | 喂 `replayComplete` 帧 | `lastSequence` 不变；`through` 可读 | 否 | 实施步骤 6 | — |
| W-02 | `an_unknown_oneof_is_ignored_without_closing` | W | 喂未知 body 变体 | 连接保持，无异常 | 否 | 实施步骤 6 | — |

### E2E — 真实进程

| ID | 名称 | 层级 | 前置与步骤 | 预期 | 现在可执行 | 依赖 | 新设施 |
|---|---|---|---|---|---|---|---|
| E2E-01 | `a_reconnect_resumes_from_the_declared_through` | E | 真实引擎 + 独立 WS 客户端；断开后用 `through` 重连 | 不重复、不丢失；`replayed==0` 或只补 `(through, now]` | 否 | 实施步骤 6 | 需要脚本内 WS 客户端 |

## 3. 与任务书 16 条要求的映射

| 任务书要求 | 用例 |
|---|---|
| 1 部分通道订阅，`through` 大于最后收到序号 | PS-01 |
| 2 空重放但 `through` 大于 `resume_after` | PS-02 |
| 3 `replayed=0` 时不得推导 `through` | PS-03 |
| 4 重放期间持续产生实时事件 | LB-01 |
| 5 重放期间广播缓冲区溢出 | LB-02 |
| 6 `Lagged` 后不得错误发送成功终止帧 | LB-02、LB-08 |
| 7 实时序号等于 `through` | LB-05 |
| 8 实时序号小于 `through` | LB-06 |
| 9 实时序号大于 `through` | LB-07 |
| 10 `sequence=0` 控制帧不受过滤 | FR-01 |
| 11 Health 快照不受过滤 | FR-02（快照）+ FR-03（事件，受过滤） |
| 12 重放发送失败 | FL-01 |
| 13 WebSocket 断线 | FL-02 |
| 14 ReplayComplete 发送失败 | FL-03 |
| 15 大规模重放与 `replayed` 溢出保护 | FL-04 |
| 16 重连后从正确水位补偿 | E2E-01、PS-04 |

## 4. 与 v1（16 项）的映射

| v1 | v2 |
|---|---|
| RB-01…RB-08 | RB-01…RB-08（措辞收紧，RB-08 仍阻塞 D-13-C） |
| RB-09（取决于 R-01） | **已裁决**：拆为 LB-05、LB-06、LB-07 |
| RB-10、RB-11 | PS-02、PS-04 |
| RB-12（`contains_gap`） | RB-08 |
| RB-13（无损坏连接器） | 移除；`Lagged` 不需要损坏连接器，改用容量钩子（LB-02） |
| RB-14 | FL-02 |
| RB-15 | FL-04 |
| RB-16（E2E 无 WS 客户端） | E2E-01 |

**删除项说明**：v1 的 RB-13 以「连接器损坏」为前提，与实际 `Lagged` 成因（接收端未被轮询 + 容量不足）不符，故不保留；由 LB-02 替代，并明确记为设施缺口。

## 5. 未执行声明

本文件 31 项中，**0 项在 D-13-B 语境下被执行**。标「是（现状）」的 2 项只证明**当前**行为（Health 快照不入环、Health 事件入环），不证明终止帧、过滤或桥接的任何部分。
