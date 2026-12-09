# Changelog

本文件记录**对外可见的行为变化**：协议字段、帧、错误码、配置项、以及客户端必须
跟进的事项。内部重构不在此列——它们属于提交信息与 `docs/TECHNICAL_DEBT.md`。

版本号与 `proto/quant/v1` 的 `ProtocolVersion` 保持同步。

---

## [Unreleased] — D-13 / D-13-B（Journal 恢复边界）

### 新增

- **`ReplayComplete` 帧**（`ServerMessage` oneof `14`）
  `{ through: uint64 = 1, replayed: uint32 = 2, contains_gap: bool = 3 }`。
  它标志一次恢复事务**成功结束**：`sequence == 0`，不进入 `EventJournal`，不参与
  重放，自身不推进客户端消费位置。**失败路径不发送该帧**——客户端必须把
  "握手成功但没有 `ReplayComplete`" 视为恢复未完成（服务端会以 `GoingAway` 关闭）。
- **`Hello.resume_scope`（字段 `6`，`repeated Channel`）**
  客户端声明本次恢复关注哪些通道。`resume_after > 0` 但 `resume_scope` 为空时，
  服务端无法判断历史是否覆盖这些通道，**保守返回 `history_complete = false`**。
- **`Welcome.first_available_sequence`（字段 `10`）**
  恒等于 `evicted_before + 1`。`first_available_sequence > last_sequence` 是
  "Journal 当前为空"的唯一判据。
- **`Welcome.history_complete`（字段 `11`）**
  本次恢复交付的历史是否完整。`false` 表示保留策略已经丢掉了客户端请求位置之后的
  部分帧，**但不代表必须重同步**——`resync_required` 仍是独立字段。
- **`CloseReason.CLOSE_REASON_RESYNC_REQUIRED = 5`**
  恢复期间桥接区间被淘汰时使用。服务端此时发送 `GoingAway`，**不发送
  `ReplayComplete`**，也不伪造一个"成功"的 `through`。

### 变更（行为）

- **`Hello.resume_after` 的语义收窄**：它现在**只**索引全局 Journal 序号。
  旧实现里 `Welcome.sequence` 曾按连接分配、可能被客户端当作恢复位置回传；
  该路径已不存在——`Welcome.sequence` 恒为 `0`。
- **重放与实时的边界由服务端排序**：会话在初始重放成功后才订阅总线，随后补发
  `(through, ...]` 的桥接帧，实时分支丢弃 `sequence <= through` 的重复帧。
  客户端**不再需要**自行去重（但保留去重不会有害）。
- **`resume_after > 0` 且未声明 `resume_scope` 的客户端，`history_complete` 恒为 `false`。**
  这是唯一会让**现有客户端**看到新值的地方。它不会导致重同步，也不会断开连接。

### 兼容性

| 场景 | 结果 |
| --- | --- |
| 旧客户端（不发 `resume_scope`，不认识 `ReplayComplete`） | 正常连接；`history_complete` 恒 `false`；`ReplayComplete` 落入客户端的未知帧分支（Web 客户端为 `{kind:"ignore"}`） |
| 新客户端 + 旧服务端 | `Welcome` 缺 `history_complete` ⇒ 默认 `false`（保守）；收不到 `ReplayComplete` ⇒ 恢复视为未完成，需按超时处理 |
| 新旧混跑 | 协议 `major` 未变，握手不受影响 |

### 客户端必须跟进的事项

1. 收到 `ReplayComplete` 后才把恢复标记为完成（当前 Web 客户端只记日志）。
2. `history_complete == false` 时**不要**当作错误；只有 `resync_required` 才要求清零重连（D-30）。
3. 重连时携带 `resume_scope`，否则历史永远显示为不完整。

### 未包含

- `Gap` 帧（`oneof 13` 保留）与 `contains_gap = true` 的生产路径：**未实现**，属 D-13-C。
- 客户端三水位：**未实现**，属 D-30。
- 实时阶段总线溢出（`Lagged`）的可观测化：**未实现**，仍只写 `warn!` 日志。
