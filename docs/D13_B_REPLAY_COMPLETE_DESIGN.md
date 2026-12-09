# D-13-B — `ReplayComplete` 最终设计（v3）

| 项 | 值 |
|---|---|
| 状态 | **设计收口（第三轮）**，未实现 |
| 基线 | `main` @ `3128b3f` |
| 前序 | ADR-0016（Accepted）、B-2 / D-13-A（已验收）、`docs/JOURNAL_GAP_PROTOCOL.md` v3.1、本文件 v1（`2aafaa8`）、v2（`5ac3ad8`） |
| 本轮任务 | 统一 N1/N2/`through`/`replayed`；解决订阅范围与全局水位；阶段性不变量；`Unavailable` 与 `ReplayComplete` 的关系；桥接伪代码与有界终止性；R-01 重新锚定；矩阵扩充 |
| 不包含 | 任何生产代码、`.proto`、生成代码、CI 改动；`ReplayComplete` / 桥接 / R-01 / `Gap` / D-30 三水位均**未实现** |

## 0. 证据标签

本文件每一处断言都带下列标签之一，不得混用：

- **[代码]** 当前仓库 `main` @ `3128b3f` 的实际行为，附文件、函数、行号。
- **[设计]** 本文件推荐、尚未写进生产代码的机制。
- **[前提]** 实施所必需、但当前协议或代码**不存在**的东西。
- **[阻塞]** 必须由 D-13-C 或 D-30 提供才能闭环的问题。

v2 的错误做法是把 [设计] 伪代码写成 [代码] 行为。本轮逐条纠正，行号全部重新核对。

## 1. 代码事实（第三轮重新核对）

### 1.1 会话建立与订阅

| 事实 | 位置 | 标签 |
|---|---|---|
| 帧总线订阅发生在读 Hello **之前** | `crates/engine-server/src/ws/session.rs:106` `let mut bus = frames.subscribe();` —— **这是 v3 要改掉的次序**，见 §6.1 | [代码] |
| `handshake` 线性 `await`：`replay_after` → `send(Welcome)` → 逐条 `send` | `session.rs:130`（调用）、`:321`（`replay_after`）、`:322`（`send(Welcome)`）、`:401`、`:409` | [代码] |
| 请求期 `bus` 从不被轮询，首次 `recv()` 在 `:199` | `session.rs:199` | [代码] |
| 通道由客户端请求决定，服务端只过滤未知值，空则回默认（Health + System） | `session.rs:321` → `channels::normalize`（`ws/channels.rs`） | [代码] |
| 授予集写回 `Welcome.channels` | `session.rs:322` | [代码] |
| `normalize` 的返回是 `BTreeSet<i32>`，**天然有序去重** | `ws/channels.rs` `normalize` | [代码] |
| 服务端**不保存**任何跨连接的订阅记录 | 全仓库无会话级订阅状态 | [代码] |

### 1.2 序号与重放

| 事实 | 位置 | 标签 |
|---|---|---|
| 正序号唯一由 `JournalBridge::publish` 分配 | `crates/engine-server/src/ws/pump.rs:72` `self.journal.push(event)` → `:75` `self.frames.publish(message)` | [代码] |
| 单写者：先入环、后广播（因此"子上限 ≤ 环上限"成立） | `pump.rs:36-62` | [代码] |
| 重放三出口：`UpToDate` / `Messages{messages, history_complete}` / `Unavailable{oldest}` | `crates/engine-server/src/ws/hub.rs:239-283` | [代码] |
| `Messages` **不携带 `last_sequence`** | `hub.rs:239-283` 返回类型 | [代码] |
| 广播容量 `event_buffer` 默认 **256**；重放环 `journal_capacity` 默认 **512**，且校验 `>= event_buffer` | `config/mod.rs:143`、`:182`、`:424` | [代码] |
| `Lagged` → `GoingAway(SubscriberOverflow)` 并结束会话 | `session.rs:209-227` | [代码] |
| `send()` 无超时 | `session.rs:578` `socket.send(...).await` | [代码] |
| 请求期 Health 快照 `sequence = 0`，不入环 | `session.rs:459-477` | [代码] |
| Health **事件**入环且带正序号 | `pump.rs:36-62`（`is_pushable` 当前恒 `true`） | [代码] |

### 1.3 `Hello` / `Welcome` 现有字段

`Hello`：`protocol=1`、`client=2`、`subscribe=3`、`resume_after=4`、`epoch=5`。
`Welcome`：`client=1`、`protocol=2`、`channels=3`、`connection_id=4`、`resync_required=5`、`replayed_from=6`、`epoch=7`。

**[前提]** 两者都**没有**任何"订阅范围"字段。这是本轮第二项问题的根，见 §3。

## 2. N1 / N2 / `through` / `replayed`

### 2.1 定义

```
T1  初始重放开始时刻：读取全局 last_sequence = N1
    初始重放集合 = (resume_after, N1]
T2  接收端建立时刻：`frames.subscribe()`（v3 要求从 :106 推迟到此处）
T3  桥接快照时刻：读取全局 last_sequence = N2
    桥接集合 = (N1, N2]
through := N2
```

- **N1**——初始重放水位，[设计]。当前 `Replay::Messages` 不返回水位（[代码]，`hub.rs:239-283`），N1 必须由调用方在 `replay_after` 前自行采样 `hub.clock()`（或由 `hub` 一并返回，见 §8 前提 P-1）。
- **N2**——最终恢复水位，[设计]。桥接快照读到的 `last_sequence`。
- **`through` = N2**，**唯一关系**。`through = N1` 被否决，理由见 §2.3。
- **`replayed` = `initial_replay_written + bridge_written`**，[设计]。
  - 只统计**服务端 WebSocket 发送通道 `send()` 返回 `Ok`** 的 Journal 事件帧（层级①）。
  - 不含：控制帧（`sequence == 0`，含请求期 Health 快照）、`ReplayComplete` 自身、被通道过滤丢弃的帧、被 R-01 去重的帧。
  - 不含层级②（`send()` 返回 `Ok` 只代表写入 socket，不代表对端收到）、层级③（客户端应用）。

### 2.2 强制约束

| 编号 | 约束 | 依据 |
|---|---|---|
| Q-1 | `through >= N1`，且 `N2 == through` | 单调时钟 |
| Q-2 | `N2 >= N1`；若桥接期间无新发布则 `N2 == N1` | 单调时钟 |
| Q-3 | `replayed` 的两个加数都只统计层级①，且 `u32` 必须 `try_from` | 防止静默截断 |
| Q-4 | `replayed` 可以为 **0**（Fresh + 全被过滤） | 合法 |
| Q-5 | `ReplayComplete.sequence == SEQUENCE_CONTROL (0)` | 控制帧 |
| Q-6 | `through` 可以为 **0**（Fresh 且 Journal 为空） | 合法 |
| Q-7 | `contains_gap == false` 不表示 `through` 之后无缺口（live 缺口由 `GoingAway` 表达） | §5 |
| Q-8 | `replayed != through - resume_after`，任何时刻都不得用差值推导计数 | 通道过滤 |
| Q-9 | `through` 是**全局**水位，与客户端实收无关；`replayed` 是**过滤后**计数 | 部分通道订阅 |
| Q-10 | `through` 一旦定值，本次连接生命周期内不再变化 | §4 实时阶段 |

### 2.3 为什么 `through = N2` 而不是 `N1`

若 `through = N1`：

- 桥接集合 `(N1, N2]` 里的帧序号全部 `> through`，客户端无法区分"本次恢复投递的"与"实时到达的"。R-01 的过滤条件 `sequence <= through` 会把桥接帧**全部放行**，于是重复投递（同一帧既被桥接发送、又被 `bus` 广播）无法被过滤掉——**这正是 R-01 要消除的重复**。
- `replayed` 会统计出大于 `through` 范围的帧数，`replayed > through - resume_after` 成为常态，终止帧自相矛盾。

若 `through = N2`：桥接帧全部 `<= through`，R-01 精确去重；`replayed` 与 `(resume_after, through]` 范围自洽。**故取 N2。** 未发现该定义的反例。

### 2.4 最终状态表（每个单元格必须有确定语义）

| 场景 | N1 | N2 | `through` | `replayed` | 发 `ReplayComplete` |
|---|---|---|---|---|---|
| Fresh，Journal 空 | 0 | 0 | 0 | 0 | 是 |
| Fresh，有历史且完整 | N1=末号 | ≥N1 | N2 | InitialWritten+BridgeWritten | 是 |
| Fresh，历史已被淘汰 | =`first_available-1` | ≥N1 | N2 | 同上 | 是（`contains_gap=false`；`history_complete=false` 已在 Welcome） |
| 空重放（`resume_after == last_sequence`） | =`resume_after` | ≥N1 | N2 | 0+BridgeWritten | 是 |
| 正常重放 | >`resume_after` | ≥N1 | N2 | Initial+Bridge | 是 |
| 正常桥接（N2 > N1） | >`resume_after` | >N1 | N2 | Initial+Bridge | 是 |
| 部分通道订阅 | 同正常 | 同正常 | N2（全局） | 仅过滤后 | 是 |
| 历史不完整（非 Fresh） | — | — | — | — | **否**（`Unavailable`，见 §5） |
| 桥接期间 Lagged（阶段 4 探针） | 已定 | 已定 | 未发 | 部分 | **否**（`GoingAway`） |
| 桥接发送失败（`send` 返回 `Err`） | 已定 | 已定 | 未发 | 部分 | **否**（连接结束） |
| Journal 淘汰（桥接读越界） | 已定 | 已定 | 未发 | 部分 | **否**（`GoingAway`） |
| 客户端断线 | 任意 | 任意 | 未发或已发 | 视时点 | 视时点（§5.3） |

## 3. 订阅范围与全局恢复水位（第二轮结论的修正）

### 3.1 先回答代码问题

| 问题 | 答案 | 标签 |
|---|---|---|
| 1. 订阅通道由谁决定？ | 客户端 `Hello.subscribe` 请求，服务端 `channels::normalize` 只过滤未知值 | [代码] `session.rs:321` |
| 2. 来自客户端、授权还是组合？ | **仅客户端**。RBAC/Scope 未实现，无授权层 | [代码] |
| 3. 重连后是否允许通道集合变化？ | **允许**。协议不禁止，`Welcome.channels` 每次重新公布 | [代码] |
| 4. 服务端是否保存上次订阅集合？ | **不保存**。无会话级订阅状态 | [代码] |
| 5. 授权范围是否可能变化？ | 当前恒为全集；未来 RBAC 引入收缩 | [设计] |
| 6. 是否有稳定可比较的规范化表示？ | **有**：`normalize` 返回 `BTreeSet<i32>`，已排序去重 → 精确集合比较即可 | [代码] `ws/channels.rs` |
| 7. 是否有订阅版本 / 指纹？ | **没有**。协议无此字段 | [前提] |

### 3.2 因此 v2 的结论不成立

v2 断言"客户端可以把 `resume_after` 推进到全局 `through`，因为未订阅通道的事件属于确定性过滤"。该推理成立**当且仅当**：

> 下一次恢复时生效的订阅范围，与本次 `through` 所覆盖的订阅范围一致；否则新增通道的历史从未被投递过，而全局位置已经越过它。

问题 3（重连可改集合）、4（服务端不记）、7（协议无指纹）三条同时表明：**当前协议无法保证这个前提**。所以 v2 的结论在现有协议下不安全，必须补齐信息，不能靠"要求客户端自觉"。

### 3.3 三种设计

**方案 A —— 恢复位置绑定订阅范围（客户端携带上次授予集）**

- 客户端在 `Hello` 里回传上次 `Welcome.channels` 的授予集；服务端与本次授予集比较，分三种情形处理（见 §3.5）。
- 优点：服务端**零状态**；精确集合比较无哈希碰撞；与现有 `BTreeSet` 表示天然吻合；对旧客户端可退化（见 §3.6）。
- 缺点：多一个请求字段；通道数量增长后字段变大（当前 5 个枚举，可忽略）。

**方案 B —— 每通道独立恢复水位**

- 为每个通道维护独立位置。
- 缺点：需要客户端持久化 N 份位置；多通道之间无原子性，崩溃后可能出现"通道 A 已推进、通道 B 未推进"的半状态；与服务端**全局单调序号**模型冲突（序号不是每通道独立的）；授权收缩/扩张时还要迁移位置。**复杂度换取的信息量为零**——因为全局序号已经唯一确定每条事件，通道只是过滤谓词。
- 结论：**拒绝**。

**方案 C —— 新增通道独立补偿起点**

- 保留全局位置，对新增通道单独建立一个补偿范围（从 `Welcome.first_available_sequence` 起回补）。
- 优点：不拒绝已覆盖的部分，只补差异，最省流量。
- 缺点：补偿流与实时流要合并排序，复杂度高；需要客户端为"每个新增通道"维护一个待补区间。

### 3.4 推荐：**A 为正确性基线，C 为新增通道的补偿机制，B 拒绝**

- **A** 负责"这个全局位置对哪些通道有效"这个判定；
- **C** 负责 A 判定为"新增"时如何补历史；
- 二者不冲突：A 决定**能不能推进**，C 决定**推进之前要补什么**。

### 3.5 处理规则（[设计]，均为 D-13-B 契约）

设 `O` = 上次授予集（客户端回传），`G` = 本次授予集（`normalize` 结果）。

| 情形 | 判定 | `history_complete` | `resume_after` 推进 | 新增通道补偿 |
|---|---|---|---|---|
| `O == G` | 范围不变 | 按窗口判定 | 允许推进到 `through` | 无 |
| `O ⊃ G`（收缩） | 被移除通道客户端已不关心 | 按窗口判定 | 允许推进到 `through` | 无 |
| `O ⊂ G`（扩张） | 新增通道历史未被覆盖 | **false** | 允许推进（旧通道已覆盖），但同时记录新增通道补偿起点 = `first_available_sequence` | **C**：由 D-30 独立回补 |
| `O` 与 `G` 交集但不包含 | 部分新增、部分移除 | **false** | 同上 | 仅对 `G \ O` 回补 |
| `resume_after > 0` 且 `O` 为空 | **无法证明覆盖** | **false** | **拒绝推进**（保守） | 客户端须全量重同步或显式提供 `O` |
| `resume_after == 0`（Fresh） | 位置无意义 | 按窗口判定 | 允许（Fresh 从 `first_available` 起） | 无 |

`O` 为空且 `resume_after > 0` 时**拒绝推进**，是关掉"静默跳过新增通道历史"的唯一开关；旧客户端因此收到 `history_complete=false`，语义诚实（见 §3.6）。

### 3.6 与 `through` 的关系、对 D-30 的接口要求、向后兼容

- `through` 只在**本次授予集 G** 下有语义。客户端推进 `resume_after := through` 时，必须同时持久化 `O := G`，否则下次无法证明覆盖。
- 对 D-30 的接口要求（[阻塞] D-30 实现）：
  1. 持久化二元组 `(resume_after, O)`，二者必须**原子**写入（崩溃时不得只写其一）。
  2. 收到 `history_complete == false` 时，为 `G \ O` 建立回补区间并驱动 C。
  3. 收到 `contains_gap == true`（D-13-C）时，按 §5 处理，不得与"新增通道"混为一谈。
- 向后兼容：旧客户端不发 `O`（空集）且 `resume_after > 0` → `history_complete = false`。**这是行为变更**，必须进协议 CHANGELOG；Fresh 客户端不受影响。
- 未来新增通道：`G` 里出现旧枚举外的新值，`normalize` 已丢弃未知值（[代码]），因此 `G` 永远在当前服务端可理解的集合内；客户端升级后 `O` 里的新值同理。

## 4. 客户端三水位的阶段性不变量

v2 的 `applied <= received <= through` **不能**作为连接生命周期不变量。按阶段拆开：

### 4.1 恢复阶段（`Welcome` 已收，`ReplayComplete` 未处理）

| 量 | 含义 | 约束 |
|---|---|---|
| `received` | 已从 socket 读到的 Journal 帧数（层级③） | 单调增长，可超过 `through`（若实时帧已到达） |
| `applied` | 已并入业务状态的事件数 | `applied <= received` |
| `through` | **未知**（客户端不得在收到终止帧前假设任何终值） | — |
| `resume_after` | **冻结**，不得推进 | VC-1 |

不变量：**VC-1** `resume_after` 在恢复事务期间不可变；**VC-2** `applied <= received`。

### 4.2 恢复完成边界（`ReplayComplete` 被成功验证并处理）

允许推进 `resume_after` 的条件（全部满足）：

1. `contains_gap == false` 且帧校验通过（§5.2）；
2. 订阅范围情形为 §3.5 的"允许推进"；
3. `applied` 覆盖本次所有**应应用**事件（即 `G` 内、且 `<= through` 的最后一个事件已应用）。

不满足则**不推进**，并按 §5 分别处理。特别地：`applied` 未覆盖时不得"只推进到 applied 对应的序号"——`resume_after` 的语义是"已成功处理"，而序号是全局稠密的，客户端自己的 `applied` 序位与全局序号之间隔着被过滤的通道事件，无法由客户端换算。**故只能整体推进到 `through`，否则不推进。**

### 4.3 实时阶段（`ReplayComplete` 之后）

- 新实时事件序号可以 `> through`；`received`、`applied` 继续增长。
- `through` **冻结**为本次恢复事务常量。
- **不得**再用 `received <= through`；有效不变量只剩 `applied <= received`。
- `sequence <= through` 的实时帧由 R-01 丢弃（见 §7）——这是去重，不是"实时缺口"。

### 4.4 崩溃与重连矩阵

| # | 崩溃时点 | 重连后行为 | 风险 | 归属 |
|---|---|---|---|---|
| C-1 | 收到事件但未应用 | `resume_after` 未变 → 重收该事件 | 重复应用 | D-30 必须保证幂等（按全局序号去重） |
| C-2 | 已应用但 `resume_after` 未持久化 | 同上，重收 | 重复应用 | D-30 |
| C-3 | `resume_after` 已持久化但业务状态未提交 | 序号已越过、状态缺失 | **丢更新** | D-30：位置与业务状态必须同一事务提交 |
| C-4 | 收到 `ReplayComplete` 但未持久化 | 位置可能未推进 → 重收 `(resume_after, through]` | 重复应用 | D-30 幂等吞掉 |
| C-5 | 订阅范围变化后重连 | `O` 与 `G` 比较，走 §3.5 | 新增通道缺口 | D-13-B 定义，D-30 实现 |

**D-13-B 只定义**：终止帧语义、`through` 定值、推进许可条件、`O` 比较规则。
**D-30 必须实现**：位置与业务状态的原子提交、按序号幂等、`O` 的持久化、新增通道回补驱动。

## 5. `Unavailable` / `resync_required` / `ReplayComplete` 的关系

### 5.1 核心裁定

> **`ReplayComplete` 是"本次恢复事务成功完成"的证明，不是"服务端已停止发送"的通知。**

推论（[设计]，与 v1 相反，v1 要求"总是发送"）：

- 凡恢复事务**失败**的路径（历史不可用、epoch 不匹配、位置超前、桥接 Lagged、发送失败），**不得**发送成功语义的 `ReplayComplete`。
- 若"总是发送"，客户端无法区分"成功终止"与"失败终止"，而失败后再收到 `GoingAway` 就构成"成功终止帧 + 断开"的背靠背矛盾（第二轮已指出）。
- 终止帧的唯一性由"**每次恢复事务至多一帧**"保证，而不是"每个连接一帧"：成功则恰好一帧，失败则零帧。客户端用 `Welcome.resync_required` 得知失败，不依赖终止帧。

### 5.2 帧校验（客户端，[设计]）

收到 `ReplayComplete` 时客户端**必须**校验：

1. `sequence == SEQUENCE_CONTROL (0)`；
2. 本连接此前收到过 `Welcome`，且 `through >= 上次 resume_after`；
3. 本连接尚未处理过 `ReplayComplete`（重复帧丢弃并记日志）。

任一不满足 → 视为协议错误，按 §5.3 的"失败"处理，**不推进位置**。

### 5.3 状态表

| 状态 | `Welcome` | `ReplayComplete` | `resume_after` 推进许可 | 处理方式 |
|---|---|---|---|---|
| Fresh 正常 | 是 | 是 | 允许（Fresh 无历史位置可失） | 正常进入实时 |
| 正常恢复 | 是 | 是 | 允许 → `through` | 正常进入实时 |
| 历史不完整（非 Fresh） | 是，`resync_required=true` | **否** | 否 | 客户端全量重同步；`resume_after` 保持 |
| epoch 不匹配 | 是，`resync_required=true` | **否** | 否 | 清空本地位置，按 Fresh 重连 |
| `resume_after` 超前 | 是，`resync_required=true` | **否** | 否 | 同上 |
| 桥接失败（Lagged / 淘汰） | 是 | **否** | 否 | 收 `GoingAway`，重连 |
| 发送失败 | 已发或未发 | **否** | 否 | socket 错误，连接结束 |
| 客户端断线（已收终止帧） | 是 | 已发 | 已推进 | 正常 |

### 5.4 `resync_required` 语义

- `resync_required=true` 表示"你的 `resume_after` 没有被采纳，缓存状态视为陈旧"。
- 它是**结果标志**，载荷是 `Welcome`；与 `ReplayComplete` 互斥（二者不会同时表达成功）。
- `history_complete` 与 `resync_required` 正交：前者"窗口之前有淘汰，但恢复照做"，后者"恢复根本没做"。

## 6. 桥接算法（最终伪代码）

### 6.1 时序

```
serve(conn):
  (现有) disabled? interrupt.recv -> 0

  Welcome = read_hello() ................... :110 现状
  scope G = channels::normalize(Hello.subscribe)     [代码]
  resume = Hello.resume_after ; O = Hello.resume_scope (新)   [前提 P-5]
  scope_ok = 见 §3.5
  send Welcome{resync_required, channels=G, first_available_sequence, history_complete}   [前提 P-1/P-2]

  # ---- 阶段 1：初始重放（此时还没有接收端，环不会累积）----
  N1 = hub.clock()                                     [设计]
  match replay_after(resume, N1):                      [代码 hub.rs:239-283]
    UpToDate           -> initial_written = 0
    Messages{msgs, hc} -> for m in msgs: send(m)?; initial_written += 1
    Unavailable        -> send GoingAway(ResyncRequired); return       §5.3

  # ---- 阶段 2：订阅（关键次序）----
  bus = frames.subscribe()          # 推迟到初始重放之后，见 §6.3
  N2 = hub.clock()                                     [设计]
  through = N2

  # ---- 阶段 3：桥接（单次快照，不循环）----
  bridge = journal.after(N1, N2)   # 若 N1..N2 已被淘汰 -> 失败，不发终止帧
  for m in bridge:
     if m.sequence > N2: break        # 防御：快照后被写入
     if !channels::accepts(G, m): continue
     if m.sequence == SEQUENCE_CONTROL: continue
     send(m)?; bridge_written += 1

  # ---- 阶段 4：终止前溢出探针（有界，最多清一遍环）----
  pending = None
  loop:
    match bus.try_recv():
      Err(Lagged) -> send GoingAway(SubscriberOverflow); return   # 不发终止帧
      Err(Empty)  -> break
      Ok(f) if f.sequence != SEQUENCE_CONTROL && f.sequence <= through -> continue  # T2..T3 窗口内的帧，已被桥接覆盖
      Ok(f)       -> { pending = Some(f); break }   # 必为 > through 的实时帧，暂存一帧

  # ---- 阶段 5：终止帧（仅成功路径）----
  send ReplayComplete{through, replayed=initial+bridge, contains_gap=false}
  if let Some(f) = pending: send(f)?

  # ---- 阶段 6：实时 ----
  loop:
    match bus.recv().await:
      Err(Lagged) -> send GoingAway(SubscriberOverflow); return    :209 现状
      Ok(f) if f.sequence != SEQUENCE_CONTROL && f.sequence <= through -> continue   # R-01
      Ok(f) -> send(f)?
```

### 6.2 14 项要求对应

| 要求 | 落点 |
|---|---|
| 1. 初始订阅/快照顺序 | `:106` 订阅早于 `read_hello`（现状，**保留**） |
| 2. 初始水位 N1 固定 | 阶段 1 起点 `hub.clock()` [设计] |
| 3. 初始重放 | `replay_after(resume, N1)` |
| 4. 桥接订阅建立 | **必须把 `:106` 的 `frames.subscribe()` 推迟到初始重放之后**（阶段 2），否则接收端在整个初始重放期间无人读取，环必然积累到溢出，`Lagged` 会紧跟在终止帧之后出现 |
| 5. 桥接补拉 | `journal.after(N1, N2)`，单次快照 [设计] |
| 6. 实时广播消费 | 阶段 6 `bus.recv()` |
| 7. Lagged 检测 | `Err(Lagged)` → `GoingAway`（现状 `:209`）；阶段 4 的探针与阶段 6 的循环各检一次 |
| 8. Journal 淘汰检测 | `journal.after` 返回缺口 → 失败，不发终止帧 |
| 9. 重复事件过滤 | R-01 `sequence <= through`（阶段 6） |
| 10. 通道过滤 | `channels::accepts(G, m)`——阶段 1 与 2 都必须过滤（`replay_after` 现状已过滤，[代码]） |
| 11. `replayed` 累加 | 两个计数器，只在 `send() == Ok` 后 `+= 1` |
| 12. N2 固定 | 阶段 2 订阅后一次采样，写入 `through` |
| 13. `ReplayComplete` 发送 | 阶段 5，仅成功路径 |
| 14. 进入实时循环 | 阶段 6 |

### 6.3 有界终止性

**桥接不需要循环，因此终止性是结构性的，不是概率性的。**

论证：

1. 阶段 3 只做 **一次** `journal.after(N1, N2)` 快照，遍历长度 `N2 - N1`，上界为环容量 `journal_capacity = 512`（[代码] `config/mod.rs:182`）。
2. 快照之后新写入的事件序号 `> N2 = through`，由阶段 6 的实时循环接收，不需要在桥接里追平。**不存在"追不断移动的目标"的问题**——这是把 `through` 定为 N2 的直接收益。
3. 因此桥接阶段的总工作量上界 `journal_capacity`，发送次数上界 `journal_capacity`。
4. **订阅推迟到阶段 2 是关键**：接收端在初始重放期间不存在，环不会累积；从订阅到第一次读取之间只隔着阶段 3 的桥接发送，窗口长度上界 `journal_capacity` 次发送。

**探针的界**：阶段 4 的 `try_recv` 循环最多清空一个环（`event_buffer = 256`），命中 `Err(Empty)` 或第一帧 `> through` 即退出，因此是有界的。

**不需要重试机制**：`journal.after` 要么成功，要么返回缺口（淘汰）→ 失败。`Lagged` 在阶段 4 被检出则失败、在阶段 6 被检出则 `GoingAway`。

若实施时出于其他原因引入重试（例如桥接期间被淘汰后可从不早于 `first_available` 处重取），则必须同时给出：

- 重试上限 `K`（建议 3）与总时限（建议 500 ms）；
- 每次重试的起点**严格大于**上次已投递的最大序号（进度单调，否则允许无限重试）；
- 重试期间 `through` 仍取**第一次**快照的 N2（不得移动），否则终止帧水位失去意义。

**明确驳回**：不得用 `tokio::task::yield_now()` 代替上述论证。问题的根因是"接收端在被推迟之前根本没有存在"，与调度公平无关；`yield_now()` 改变不了订阅与快照的相对次序。

### 6.4 终止帧之后不会发现本次恢复区间的缺口

- 阶段 3 的缺口检测（`journal.after` 返回淘汰）发生在终止帧**之前**。
- 阶段 4 的溢出探针发生在终止帧**之前**。
- 阶段 6 的 `Lagged` 发生在终止帧**之后**，用 `GoingAway` 表达，**不修改** `through`，也不追加第二个终止帧。

因此"本次恢复区间 `(resume_after, N2]` 内存在未被投递的事件"在结构上不可能：该区间在阶段 3 已完整遍历，阶段 4 又确认接收端未落后。

残留窗口只有"探针之后、终止帧写出之前"这一瞬：此时若发布速率超过消费速率，环可能在终止帧被写出后才表现出 `Lagged`。该情形**可恢复**：客户端从 `through` 重连，`(through, 新水位]` 仍在 Journal 保留区内，重放即可补齐；若已超出保留区，客户端收到 `resync_required` 并全量重同步。见 §11 R-7。

## 7. R-01 最终契约

**裁定：R-01 纳入 D-13-B**（与 v2 一致），但过滤锚点从"未知水位"改为**确定的 `through = N2`**。

| 阶段 | 实时事件处理 |
|---|---|
| 重放期间（阶段 1） | 不消费 `bus`，无过滤需求（现状 `:130` 线性 `await`） |
| 桥接期间（阶段 3） | 接收端已存在但**不消费** `bus`；桥接帧来自 Journal 快照。此期间积累的溢出由阶段 4 探针检出 |
| 终止帧之前（阶段 4） | 只做一次有界 `try_recv` 探测：`<= through` 的丢弃，首个 `> through` 的暂存 |
| 终止帧之后 | **R-01 生效**：`sequence != 0 && sequence <= through` → 丢弃 |

- `sequence == 0` 控制帧：豁免（它们本来就不占 Journal 序号）。
- 请求期 Health 快照：不来自 `bus`，天然豁免。
- Health **事件**（正序号、入环）：受过滤。它 `> through` 时正常投递，`<= through` 时被 R-01 丢弃（已在阶段 1/2 投递过）。
- `Lagged` 是 `Err` 分支，独立于过滤，不得被"重复过滤"掩盖。
- **不得**用 R-01 掩盖实时广播缺口：`Lagged` 永远是失败信号，不是可忽略的丢帧。

伪代码（一张条件，两处语义）：

```
if frame.sequence != SEQUENCE_CONTROL && frame.sequence <= through {
    continue;            // 去重：本次恢复已投递过
}
```

## 8. 协议前置条件与字段

| 编号 | 字段 | 说明 | 状态 |
|---|---|---|---|
| P-1 | `Welcome.first_available_sequence = 10` | 保留区间下界，`evicted_before + 1` | [前提] 未实现 |
| P-2 | `Welcome.history_complete = 11` | 窗口之前有淘汰 | [前提] 未实现 |
| P-3 | `ServerMessage.replay_complete = 14` | 终止帧（13 留给 D-13-C 的 `Gap`） | [前提] 未实现 |
| P-4 | `ReplayComplete{through=1, replayed=2, contains_gap=3}` | 承载 §2 定义 | [前提] 未实现 |
| P-5 | `Hello.resume_scope = 6` | 上次授予集，`repeated Channel`；`features` 让位到 7 | [前提] **本轮新增** |
| P-6 | `Replay::Messages` 返回 `last_sequence` | 让调用方拿到 N1 而不必二次采样 | [前提] 未实现（或调用方自行采样，二选一） |

P-1…P-4 第二轮已定；**P-5 是本轮为解决 §3 新增**；P-6 是为消除 N1 采样竞态的可选前提。

**跨文档一致性待办**：`docs/JOURNAL_GAP_PROTOCOL.md` §9 目前把 `Hello.features` 编在 6。P-5 占用 6 之后，该处必须改为 7。本轮按任务边界**未修改**协议文档，只在此登记。

`resume_scope` 为空且 `resume_after > 0` → `history_complete = false`（§3.5）。

## 9. 与 ADR-0016 的一致性

- ADR-0016 D-11 规定"正序号唯一由 `push()` 分配、控制帧 `sequence = 0`"——本设计不改变，`ReplayComplete` 用 0。
- ADR-0016 规定 `ReplayComplete.through` 而非 `Welcome.replayed_through`——本设计沿用。
- ADR-0016 未规定 `through` 是 N1 还是 N2；本轮确定 **N2**，属于 ADR 之下的实现契约，**不构成 ADR 变更**。
- ADR-0016 未涉及订阅范围；P-5 是**新增协议能力**，不修改 ADR-0016 的任何决定。
- **结论：无需 ADR-0017，本轮不修改 ADR-0016。**

## 10. 测试矩阵

见 `docs/D13_B_TEST_MATRIX.md` v3：**50 项**（保留 v2 的 31 项，其中 4 项修订、无一删除；新增 19 项）。

- 状态：`now` 3 / `impl` 42 / `blk-C` 1 / `blk-30` 4 = 50。
- 层级：`U` 2 / `I` 39 / `W` 7 / `P` 1 / `E` 1 = 50。
- **D-13-B 语境下已执行 0 项**；`now` 的 3 项只验证当前行为，不是本设计的实现。
- 任务书的 22 条要求在 §3 映射表中 22/22 有落点，其中 4 条通过修订既有用例落点。

## 11. 未解决问题与风险

| 编号 | 问题 | 级别 | 状态 |
|---|---|---|---|
| R-1 | `Replay::Messages` 不返回 N1，采样点若不在 `replay_after` 内会引入竞态 | 中 | P-6 待定 |
| R-2 | `Hello.resume_scope` 是**协议变更**，需客户端同步升级；旧客户端退化为 `history_complete=false` | 高 | 需协议评审 |
| R-3 | 桥接期"单次快照"依赖 `journal.after` 能返回缺口；若实现只返回 `Messages` 则可能静默漏 | 高 | 实施时校验 |
| R-4 | 订阅范围扩张的补偿（C）依赖 D-30，D-13-B 自身不闭环 | 中 | [阻塞] D-30 |
| R-5 | `contains_gap` 在 D-13-B 恒为 false，真路径要到 D-13-C | 中 | [阻塞] D-13-C |
| R-6 | 通道数量增长后 `resume_scope` 字段大小 | 低 | 未来可换指纹 |
| R-7 | 终止帧写出后立即 `Lagged`：探针与写终止帧之间存在瞬时窗口 | 中 | 语义可恢复（客户端从 `through` 重连，靠 Journal 补齐；超出保留区则 `resync_required`）；**不是**"成功帧 + 断开"的定义矛盾 |

## 12. 明确不声称

- 不声称 `ReplayComplete` 已实现。
- 不声称桥接、R-01、`resume_scope` 已存在。
- 不声称 `contains_gap` 有生产路径。
- 不声称客户端三水位已实现（D-30）。
- 不声称本设计已通过实施验证。
