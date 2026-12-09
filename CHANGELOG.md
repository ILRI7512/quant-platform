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
  客户端声明**上一次**被授予的通道集合。服务端按**集合覆盖**判定：只有本次授予集
  `G` 是 `resume_scope` 的子集时，才认为历史覆盖成立。`resume_scope` 为空、含服务端
  不认识的枚举值、或 `G ⊄ resume_scope`，都返回 `history_complete = false`。
  **注意这是行为收紧**：v3.0 只要求"非空"。
- **`Welcome.first_available_sequence`（字段 `10`）**
  恒等于 `evicted_before + 1`。`first_available_sequence > last_sequence` 是
  "Journal 当前为空"的唯一判据。
- **`Welcome.history_complete`（字段 `11`）**
  本次恢复交付的历史是否完整。`false` 表示保留策略或订阅范围变化使客户端请求位置
  之后的部分帧无法交付。Fresh 客户端可以 `history_complete=false` 而
  `resync_required=false`（更早的历史没了，但它本来就从零开始）；对
  `resume_after > 0` 的客户端，`false` 一律伴随 `resync_required=true`。
- **`CloseReason.CLOSE_REASON_RESYNC_REQUIRED = 5`**
  恢复不可用时使用。服务端此时发送 `GoingAway`，**不发送 `ReplayComplete`**，也不
  伪造一个"成功"的 `through`。

### 变更

- **不可恢复的握手不再"继续恢复"**（`resume_after > 0`）
  以下四种情形现在都会在 `Welcome` 之后以 `GoingAway(RESYNC_REQUIRED)` 结束会话：
  ①`resume_after` 超前于服务端 `last_sequence`；②`epoch` 不匹配（位置来自另一个进程）；
  ③`resume_after` 早于 `evicted_before`（已被环淘汰）；④`resume_scope` 不覆盖本次
  授予集。此前①②③只置 `resync_required=true` 却仍继续订阅、桥接并发送
  `ReplayComplete`，等于把一段已知缺失的历史盖在"成功"边界之下。
  客户端必须把 `resync_required=true` 视为"本次恢复没有发生"，丢弃旧位置并以
  `resume_after = 0` 重连。**Fresh（`resume_after = 0`）不受影响**：历史残缺时仍
  正常重放并完成。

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
   （**Web 客户端目前尚未实现这一条**，见下方「已知缺陷（D-32）」。）
3. 重连时携带 `resume_scope`，否则历史永远显示为不完整。

### 已修复（D-32 → D-30-D，2026-12-10）

上一版登记的 D-32「Web 客户端把 `RESYNC_REQUIRED` 当成网络抖动」**已修复**。客户端现在：

- `Welcome.resync_required = true` **不再进入** `open`（也不启动心跳），而是进入
  `resync_required`；服务端用 `GoingAway(RESYNC_REQUIRED)` 表达同一件事时走同一分支，
  两者连续出现只通知一次。
- 拒绝后**不再提交失效位置**：下一次 `Hello.resume_after = 0`，且 `resume_scope` 一并清零
  （新会话无从证明覆盖）。`epoch` 仍照常回显，服务端重启仍可被发现。
- 重同步有界：连续 `maxResyncAttempts`（默认 5）次被拒后进入 `failed`，不再重连。
- 新增上层闸门：只有应用确认状态已重建（`resumeConsumption()`）后，通道才以 Fresh
  身份重连。**Fresh 连接本身不代表业务状态已恢复。**
- `Welcome.history_complete = false` 走独立通知（`onHistoryIncomplete`），不当作失败，
  也不触发重同步。

**不兼容提醒**：`PushState` 取值集合扩展为
`idle | connecting | recovering | open | reconnecting | resync_required | resyncing | closed | failed`。
按字面量穷举 `PushState` 的界面代码需要跟进；`resync_required` 不是错误态，是"等待上层确认"。

**仍未验证**：`usePlatformConnection` 的闸门行为（设计文档 C-26）缺 DOM 测试环境，
登记为 `docs/TECHNICAL_DEBT.md` D-33，**不得**读作已验证。

### 未包含

- `Gap` 帧（`oneof 13` 保留）与 `contains_gap = true` 的生产路径：**未实现**，属 D-13-C。
- 客户端三水位：**未实现**，属 D-30。
- ~~Web 客户端重同步闭环~~：已在 D-30-D 完成（见「已修复」），余 C-26…C-28 见 D-33。
- 实时阶段总线溢出（`Lagged`）的可观测化：**未实现**，仍只写 `warn!` 日志。
