# D-13-B — `ReplayComplete` 最终设计（v3.2，已实施）

| 项 | 值 |
|---|---|
| 状态 | **设计收口（v3.1）→ 已实施 → 阻断修复（v3.2）**（见 §13） |
| 基线 | `main` @ `0ad0124`（设计要求基线）；实施基线同 |
| 前序 | ADR-0016（Accepted）、B-2 / D-13-A（已验收）、`docs/JOURNAL_GAP_PROTOCOL.md` v3.1、本文件 v1（`2aafaa8`）、v2（`5ac3ad8`）、v3（`94434ab`） |
| 本轮任务（v3.1） | ①N1 与初始重放的原子性；②N2 与桥接内容的原子性；③Fresh + 淘汰场景的 N1 定义错误；④订阅顺序在设计文档内部的冲突；⑤测试矩阵统计；⑥与 D-30 的边界（`resume_scope` 只解决收缩，不解决扩张补偿） |
| 实施状态 | 本文 §2–§10 的服务端契约已按原样落地；§12 的"不声称"是**设计时**的历史陈述，实施结果以 §13 为准 |
| 本轮任务（v3.2，阻断修复） | ①`ReplayOutcome::Unavailable` 不得进入成功恢复流程（不得订阅、桥接、发 `ReplayComplete`）；②`resume_scope` 必须做**集合覆盖**判定而不是非空判定（§3.8） |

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

### 2.1 定义（v3.1：水位只能来自原子快照）

```
T1  replay_snapshot(resume_after, epoch, keep) —— 在**一次** Journal lock 内完成：
      ① 读 last_sequence → N1
      ② 判 epoch 不匹配 / 位置超前 / 淘汰边界 / Fresh 短路
      ③ 复制 (resume_after, N1] 中 keep 接受的消息
    初始重放集合 = (resume_after, N1]
T2  frames.subscribe()
T3  bridge_snapshot(N1, keep) —— 在**一次** Journal lock 内完成：
      ① 读 last_sequence → N2
      ② 判 N1 >= evicted_before（即 (N1, N2] 是否仍完整保留）
      ③ 复制 (N1, N2] 中 keep 接受的消息
    桥接集合 = (N1, N2]
through := N2
```

- **N1**——`replay_snapshot()` 返回的 `through`，[设计]。
  **禁止** `N1 = hub.last_sequence()` 之后再单独调用 `replay_after()`：两次 `lock()` 之间可以发生 `push()`，于是 N1 与重放内容来自不同时刻（v3 的缺陷，见 §2.5）。
- **N2**——`bridge_snapshot(N1)` 返回的 `through`，[设计]。
  **禁止** `N2 = hub.last_sequence()` 之后再单独调用 `journal.after()`：两次 `lock()` 之间可以发生淘汰，返回的帧可能已缺前段（v3 的缺陷，见 §2.5）。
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
| Q-11 | **N1、N2 必须由原子快照产生**，不得用「读 `last_sequence()` + 另调 `replay_after()` / `after()`」拼装 | §2.5（v3.1 新增） |
| Q-12 | 快照交给调用方的消息与其返回水位，必须来自**同一次锁** | §2.5（v3.1 新增） |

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
| Fresh，历史已被淘汰 | **快照末号**（**≠ `first_available-1`**） | ≥N1 | N2 | 同上 | 是（`contains_gap=false`；`history_complete=false` 在 Welcome；初始重放只含保留区间） |
| 空重放（`resume_after == last_sequence`） | =`resume_after` | ≥N1 | N2 | 0+BridgeWritten | 是 |
| 正常重放 | >`resume_after` | ≥N1 | N2 | Initial+Bridge | 是 |
| 正常桥接（N2 > N1） | >`resume_after` | >N1 | N2 | Initial+Bridge | 是 |
| 部分通道订阅 | 同正常 | 同正常 | N2（全局） | 仅过滤后 | 是 |
| 历史不完整（非 Fresh） | — | — | — | — | **否**（`Unavailable` → `GoingAway(ResyncRequired)`，见 §5） |
| 覆盖失败（范围扩张 / 空或不可读的 `resume_scope`，非 Fresh） | — | — | — | — | **否**（`Welcome.history_complete=false` + `GoingAway(ResyncRequired)`，见 §3.8） |
| 桥接期间 Lagged（阶段 4 探针） | 已定 | 已定 | 未发 | 部分 | **否**（`GoingAway`） |
| 桥接发送失败（`send` 返回 `Err`） | 已定 | 已定 | 未发 | 部分 | **否**（连接结束） |
| Journal 淘汰（桥接读越界） | 已定 | 已定 | 未发 | 部分 | **否**（`GoingAway`） |
| 客户端断线 | 任意 | 任意 | 未发或已发 | 视时点 | 视时点（§5.3） |

### 2.5 原子快照接口（v3.1 新增）

`SharedJournal` 现在每个方法各自 `lock()`（[代码] `hub.rs:369-458`），所以 `last_sequence()` 与 `replay_after()` 之间**不是同一个时间点**。v3.1 要求把"读水位 + 判定 + 复制"合并成**单锁**操作。

**接口（[前提] P-6，未实现）**

```rust
/// 一次 `lock()` 内得到：水位、判定、以及该水位所描述的消息。
pub struct ReplaySnapshot {
    pub through: u64,            // N1
    pub evicted_before: u64,
    pub outcome: ReplayOutcome,
}

pub enum ReplayOutcome {
    UpToDate,                       // 无可发送消息；through = last_sequence
    Messages(Vec<ServerMessage>),   // (resume_after, through] ∩ keep
    Unavailable { oldest: u64 },    // epoch 不匹配 / 位置超前 / 非 Fresh 且历史不完整
}

pub struct BridgeSnapshot {
    pub through: u64,               // N2
    pub frames: Vec<ServerMessage>, // (after, through] ∩ keep
    pub complete: bool,             // (after, through] 在快照时刻是否完整保留
}
```

```rust
impl SharedJournal {
    pub fn replay_snapshot(
        &self,
        resume_after: u64,
        epoch: &str,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> ReplaySnapshot;

    pub fn bridge_snapshot(
        &self,
        after: u64,
        keep: impl Fn(&pb_events::ServerMessage) -> bool,
    ) -> BridgeSnapshot;
}
```

**锁定边界**：两个方法体内各自只有**一次** `self.inner.lock()`。水位读取、判定、消息复制全部在这一个临界区内完成；退出前按值把结果拷出。临界区内**不得**调用 `send()`、`await`、`try_recv()` 或任何可能阻塞的操作——否则 `push()` 会被整段重放卡住。

**为什么是单锁，而不是"读水位 + 事后校验"**：乐观做法（先读 N1，再在发送前校验 `last_sequence` 仍是 N1）在环满时会反复自旋，而且校验通过也不代表两份数据同源。单锁把窗口**消掉**，而不是缩小它。

**代价**：临界区内最多克隆 `capacity = 512` 条 `ServerMessage`。可接受——每次恢复只做两次，且这些消息本来就要逐条编码发送。若要继续降低，可把环内元素改为 `Arc<ServerMessage>`，属实施选项，不改变本契约。

**并发写入下的正确性**

1. 设 `replay_snapshot()` 在锁内读到 `last_sequence = N1`，并复制集合 `S`。
2. `push()` 在**同一把锁**内完成取号与入环（[代码] `hub.rs:143-160`），因此任何在快照之后写入的事件序号都 `> N1`；`S` 中既不可能混入快照后的消息，也不可能漏掉快照前已在环内的消息。
3. 于是"水位与内容同源"成立：`S` 中每条序号 `<= N1`，且 `(resume_after, N1] ∩ keep` 在快照时刻的内容就是 `S`。
4. 桥接同理：`bridge_snapshot(N1)` 在同一次锁内同时得到 `N2`、`(N1, N2]` 的复制件、以及 `N1 >= evicted_before` 的真值——三者不可能错位。

**数字示例（Fresh + 历史已淘汰；v3 的错误正落在这一格）**

```
first_available = evicted_before + 1 = 400
初始重放快照：N1 = 512，复制 400..=512
桥接快照：    N2 = 520，复制 513..=520
through = 520
```

- 初始重放发 400…512，桥接只发 513…520：**区间不重叠**。
- 若按 v3 的 `N1 = first_available - 1 = 399`，桥接区间变成 `(399, 520]`，会把 400…512 **再发一遍**。v3.1 修正为 `N1 = 快照末号`。
- Fresh 客户端不会因为更早历史被淘汰而被要求 resync：`history_complete=false` 只表示"400 之前已经没了"。

**边界**

| 场景 | `replay_snapshot` | `bridge_snapshot` |
|---|---|---|
| Journal 空（`last_sequence = 0`） | `UpToDate`，N1 = 0 | `complete=true`，N2 = 0，空帧 |
| 只有一条记录（seq 1） | Fresh → `Messages([1])`，N1 = 1 | N2 = 1，空帧，`complete=true` |
| Fresh，环已满（512 条） | `Messages(400..=512)`，N1 = 512 | 空帧，`complete=true` |
| 初始重放期间发生淘汰 | 不影响本次快照（已复制） | `N1 < evicted_before` → `complete=false` |
| 桥接区间被淘汰 | 不受影响 | `complete=false`，**不得发送终止帧** |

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
| `O ⊂ G`（扩张） | 新增通道历史未被覆盖 | **false** | **拒绝推进**（v3.2 收紧；v3.1 曾写"允许推进"） | **C**：由 D-30 独立回补，本轮不实现 |
| `O` 与 `G` 交集但不包含 | 部分新增、部分移除 | **false** | **拒绝推进** | 同上 |
| `resume_after > 0` 且 `O` **缺失**或**不可读**（空 / 含未知枚举） | **无法证明覆盖** | **false** | **拒绝推进** | 客户端须全量重同步 |
| `resume_after == 0`（Fresh） | 位置无意义 | 按窗口判定 | 允许（Fresh 从 `first_available` 起） | 无 |

覆盖失败（`O` 缺失/不可读、或 `G ⊄ O`）且 `resume_after > 0` 时**拒绝推进**，是关掉「静默跳过新增通道历史」的唯一开关；旧客户端因此收到 `history_complete=false` **并且** `resync_required=true`，语义诚实（见 §3.8、§3.6）。

> **v3.2 修正**：v3.1 只把扩张记成 `history_complete=false` 而仍允许推进到 `through`，等于让客户端越过一段它没收到的历史去发 `ReplayComplete`——那正是本设计要消灭的"成功边界盖在洞上"。既然 `contains_gap` 恒为 `false`（D-13-C 未实施），服务端没有任何诚实的方式表达"我推进了，但中间有洞"，因此只能拒绝恢复。

**「空 `O`」不是一个状态（v3.1 澄清）**：`channels::normalize()` 在结果为空时会回退到 `default_channels()`（[代码] `channels.rs:60-73`），所以线上的 `[]`、`[未知枚举值…]` 与 `[Health, System]` 在服务端**完全等价**，规范化后都是 `{Health, System}`。「空订阅范围」在当前协议下不可表达，本表因此只有「`O` 缺失」与「`O` 规范化后与 `G` 比较」两类情形。指纹的计算基准见 §8.1。

### 3.8 集合覆盖判定（v3.2 新增，[代码] 已实现）

v3.1 把 `resume_scope` 的判定写成"非空即可"，这挡不住最危险的一种输入：客户端**扩张**了订阅范围却回传了一个看起来合法的旧集合。非空判定会认为"范围已知"，于是 `history_complete=true`，客户端随即被推进到 `through`——而它在新增通道上从未收到过任何帧。

**判定规则（[代码] `crates/engine-server/src/ws/session.rs`：`declared_scope` / `scope_proves_coverage`）**

设 `G` = 本次授予集（`channels::normalize` 之后），`P` = 客户端回传的 `resume_scope` 原始值。

| 步骤 | 规则 |
|---|---|
| 可读性 | `P` 为空 ⇒ 不可读；`P` 含任何**当前服务端不认识**的枚举值 ⇒ 不可读 |
| 判定 | 可读时，`G ⊆ P` ⇒ 覆盖成立；否则 `G ⊄ P` ⇒ 覆盖失败 |
| Fresh | `resume_after == 0` 时**跳过**本判定（没有旧范围可违背） |
| 失败后果 | `Welcome.history_complete=false` **且** `Welcome.resync_required=true`，随后 `GoingAway(ResyncRequired)`，**不发** `ReplayComplete`、不订阅、不桥接 |

三条设计约束：

1. **必须用规范化之后的服务端集合 `G`**，不能用原始 `subscribe`。`normalize` 会丢弃未知值并在空集时回退默认集（[代码] `channels.rs`），拿原始请求算等于把"客户端发了看不懂的通道"当成"范围没变"。
2. **不可读 ≠ 覆盖一切**。含未知枚举的 `P` 一律判失败，不静默过滤成子集——否则"新客户端用了本端不认识的通道"会伪造出覆盖证明。
3. **不做扩张补偿**。本轮只保证"扩张时拒绝恢复"，`G \ P` 的历史回补仍归 D-30（§3.7），本文件不假装已闭环。

**为什么选择拒绝而不是继续**：继续恢复的唯一诚实表达是 `ReplayComplete{contains_gap=true}`，而 `contains_gap` 属于 D-13-C、本轮恒为 `false`。用 `contains_gap=false` 的完成帧去盖一段已知缺失的区间，比直接拒绝更有害——客户端没有别的信号可以识别它。

### 3.6 与 `through` 的关系、对 D-30 的接口要求、向后兼容

- `through` 只在**本次授予集 G** 下有语义。客户端推进 `resume_after := through` 时，必须同时持久化 `O := G`，否则下次无法证明覆盖。
- 对 D-30 的接口要求（[阻塞] D-30 实现）：
  1. 持久化二元组 `(resume_after, O)`，二者必须**原子**写入（崩溃时不得只写其一）。
  2. 收到 `history_complete == false` 时，为 `G \ O` 建立回补区间并驱动 C。
  3. 收到 `contains_gap == true`（D-13-C）时，按 §5 处理，不得与"新增通道"混为一谈。
- 向后兼容：旧客户端不发 `O`（空集）且 `resume_after > 0` → `history_complete = false`。**这是行为变更**，必须进协议 CHANGELOG；Fresh 客户端不受影响。
- 未来新增通道：`G` 里出现旧枚举外的新值，`normalize` 已丢弃未知值（[代码]），因此 `G` 永远在当前服务端可理解的集合内；客户端升级后 `O` 里的新值同理。

### 3.7 方案 A 的适用范围、限制与 D-30 边界（v3.1 新增）

**它解决什么**：只有一件事——判断"客户端声称的全局恢复位置，对本次授予集是否仍然有效"。A 提供的是**可验证性**，不是"恢复得更快"。

| 维度 | 内容 |
| --- | --- |
| 适用范围 | 全局单调序号 + 服务端按订阅集过滤 + 客户端持久化上一次授予集的模型。当前仓库三条前提全部成立（[代码] ADR-0016 / `session.rs:321` / §2） |
| 不解决 | 范围**扩张**（`G \ O` 新增通道的历史缺口）→ C，[阻塞] D-30 驱动回补 |
| 不解决 | 客户端"收到了但没应用"、"应用了但没持久化位置"→ C-1…C-4，[阻塞] D-30 的原子提交与幂等 |
| 依赖 | 客户端必须持久化二元组 `(resume_after, O)` 且**原子**写入；服务端无法替客户端证明 |
| 限制 1 | 指纹只能按**规范化之后**的集合算（§8.1），否则"新客户端用了本端不认识的通道"会伪造范围变化 |
| 限制 2 | 「空订阅范围」不可表达（`normalize` 空集回退默认集），设计不得为它单列状态 |
| 限制 3 | 旧客户端不发 `O` + `resume_after > 0` → 保守拒绝推进；这是**可观察的行为变更**，须进协议 CHANGELOG |
| 限制 4 | A 只校验"位置与范围是否匹配"，**不校验**客户端实际应用进度；后者是 D-30 的职责 |

**与 D-30 的边界，一句话**：D-13-B 定义**判定规则与协议字段**（何时可信、不可信时怎么告知），D-30 实现**位置与业务状态的原子提交、按序号幂等、`O` 的持久化、扩张回补驱动**。二者不在同一处开口：D-13-B 改服务端发送与 `Welcome`/`ReplayComplete` 的字段，D-30 改客户端存储。

**阻塞判断**：A 的**判定闭环在 D-13-B 内可完成**（字段 + 规则 + `history_complete`），不阻塞 D-13-B 实施；**扩张补偿与崩溃一致性闭环阻塞于 D-30**，本设计只登记接口要求，不假装已闭环（§12 第 3 条）。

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
- `history_complete` 与 `resync_required` **曾经**正交（v3.1）：前者"窗口之前有淘汰，但恢复照做"，后者"恢复根本没做"。
- **v3.2 起不再正交**：只要 `resume_after > 0` 且本次恢复无法证明完整（`Unavailable` 三种情形，或覆盖失败），服务端就置 `resync_required=true` 并在 `Welcome` 之后发 `GoingAway(ResyncRequired)` 结束会话。`history_complete=false` 只在 **Fresh** 客户端上单独出现（"更早的历史没了，但你本来就从头开始"），此时仍照常重放并完成。

### 5.5 失败语义全表（v3.1 新增）

列义固定：**发 RC** = 服务端是否发 `ReplayComplete`；**发 UA** = 是否发 `Unavailable`；**可推进** = 客户端是否被**许可**把位置推进到 `through`；**重连起点** = 下次 `Hello.resume_after`；**重复/漏** = 该场景下**是否可能出现**；**全量 resync** = 是否必须丢掉本地位置。

| # | 场景 | 发 RC | 发 UA | 可推进 | 重连起点 | 重复 | 漏 | 全量 resync |
|---|---|---|---|---|---|---|---|---|
| 1 | 初始重放发送失败 | 否 | 否 | 否 | 旧 `resume_after` | 可能（重连重放未应用尾段） | 否 | 否 |
| 2 | 初始重放期间 Journal 淘汰 | 否 | 是（`Unavailable{oldest}`） | 否 | `oldest` | 视客户端 | 可能（被淘汰段） | 是（`oldest` 之前无来源） |
| 3 | `bridge_snapshot` 返回 `complete=false` | 否 | 建议（`GoingAway(ResyncRequired)`） | 否 | 旧 `resume_after` 或全量 | 视客户端 | 可能（缺口段） | 是 |
| 4 | 桥接发送失败 | 否 | 否 | 否 | 旧 `resume_after` | 可能（重放段重发） | 否 | 否 |
| 5 | 探针 `try_recv` 返回 `Lagged` | 否 | 否（`GoingAway(SubscriberOverflow)`） | 否 | 旧 `resume_after` | 可能 | 可能（丢弃的实时帧仍可从 Journal 补） | 视丢弃范围 |
| 6 | 终止帧发送失败 | **否**（未写出） | 否 | 否 | 旧 `resume_after` | 可能 | 否 | 否 |
| 7 | 终止帧写出后立即 `Lagged` | 是（已发） | 否（`GoingAway`） | **是**（`through` 已可信） | `through` | 可能（重连会重放 `>through` 段的一部分） | 否 | 否 |
| 8 | 实时阶段客户端断线 | 已发 | 否 | 是 | 最后**应用**的位置 | 可能 | 否 | 否 |
| 9 | 收到 RC 但恢复位置未持久化 | 已发 | 否 | 服务端视角"已许可"，客户端**未落地** | 崩溃前持久化的位置 | 可能（重放已应用段） | 否 | 否 |
| 10 | 业务状态已应用但恢复位置未持久化 | 已发 | 否 | 同上 | 同上 | 可能 | 否 | 否 |

三条硬约束：

- **`send()` 返回 `Ok` 既不等于客户端收到，也不等于客户端应用。** 表中"可推进"只是**许可**；第 9、10 行正是"许可已给、客户端未落地"的两个崩溃点，必须由 D-30 的原子提交消除。
- 第 5 行与第 7 行的区别：第 7 行的 `through` 已经可信、客户端能从 `through` 重连；第 5 行的 `through` **从未发出**，客户端只能从旧位置重来。
- 表中任何"可能重复"由 D-30 的按序号幂等吸收。D-13-B 只承诺**服务端不重复发送**，不承诺客户端侧去重。

## 6. 桥接算法（最终伪代码）

### 6.1 时序（v3.1 统一，全文唯一版本）

```
serve(conn):
  (现有) disabled? interrupt.recv -> 0

  Welcome = read_hello() ................... :110 现状
  G = channels::normalize(Hello.subscribe) . [代码] channels.rs:60
  resume = Hello.resume_after ; O = Hello.resume_scope   [前提 P-5]
  scope_ok = 见 §3.5
  send Welcome{resync_required, channels=G, first_available_sequence, history_complete}

  # ---- 阶段 1：初始重放快照（单锁；此刻还没有接收端）----
  snap = hub.replay_snapshot(resume, Hello.epoch, G)      [前提 P-6]
  N1 = snap.through
  match snap.outcome:
    Unavailable      -> send GoingAway(ResyncRequired); return          §5.3
    UpToDate         -> initial_written = 0
    Messages(msgs)   -> for m in msgs: send(m)?; initial_written += 1

  # ---- 阶段 2：订阅（必须在初始重放成功之后，理由见 §6.6）----
  bus = frames.subscribe()

  # ---- 阶段 3：桥接快照（单锁；水位与帧同源）----
  bridge = hub.bridge_snapshot(N1, G)                     [前提 P-6]
  if !bridge.complete:
      send GoingAway(ResyncRequired); return              # (N1,N2] 已被淘汰，不发终止帧
  N2 = bridge.through ; through = N2
  for m in bridge.frames:
      if m.sequence == SEQUENCE_CONTROL: continue
      if !channels::accepts(G, m): continue
      send(m)?; bridge_written += 1

  # ---- 阶段 4：终止前溢出探针（有界，最多清一遍环）----
  pending = None
  loop:
    match bus.try_recv():
      Err(Lagged) -> send GoingAway(SubscriberOverflow); return       # 不发终止帧
      Err(Empty)  -> break
      Ok(f) if f.sequence != SEQUENCE_CONTROL && f.sequence <= through -> continue  # 已被桥接覆盖
      Ok(f)       -> { pending = Some(f); break }   # 必为 > through 的实时帧，暂存一帧

  # ---- 阶段 5：终止帧（仅成功路径）----
  send ReplayComplete{through, replayed=initial_written+bridge_written, contains_gap=false}
  if let Some(f) = pending: send(f)?

  # ---- 阶段 6：实时 ----
  loop:
    match bus.recv().await:
      Err(Lagged) -> send GoingAway(SubscriberOverflow); return        :209 现状
      Ok(f) if f.sequence != SEQUENCE_CONTROL && f.sequence <= through -> continue  # R-01
      Ok(f) -> send(f)?
```

### 6.2 14 项要求对应（v3.1 修正）

| # | 要求 | 落点 |
|---|---|---|
| 1 | 初始订阅/快照顺序 | `:106` 的订阅**必须后移**到阶段 2；读取 Hello 与初始重放期间**不得**持有订阅者（v3 此处误写"保留现状"，v3.1 修正） |
| 2 | 初始水位 N1 固定 | 阶段 1 `replay_snapshot().through`（单锁），**不得**由 `last_sequence()` 拼装 |
| 3 | 初始重放 | `replay_snapshot()` 的三态输出 |
| 4 | 桥接订阅建立 | 阶段 2，且**必须早于**桥接快照：否则快照之后、订阅之前写入的事件（序号 `> N2`）既不在任何快照里，也没有订阅者接住，会**永久丢失**。见 §6.6 第 5 问 |
| 5 | 桥接补拉 | `bridge_snapshot(N1)`，单锁，返回 `complete` |
| 6 | 实时广播消费 | 阶段 6 `bus.recv()` |
| 7 | Lagged 检测 | 阶段 4 探针 + 阶段 6 循环，各一次 |
| 8 | Journal 淘汰检测 | `bridge_snapshot().complete == false` → 失败，不发终止帧 |
| 9 | 重复事件过滤 | R-01 `sequence <= through`（阶段 6） |
| 10 | 通道过滤 | 两个快照的 `keep` 参数 + 阶段 6 的 `channels::accepts` |
| 11 | `replayed` 累加 | 两个计数器，只在 `send() == Ok` 之后 `+= 1` |
| 12 | N2 固定 | 阶段 3 `bridge_snapshot().through`（单锁） |
| 13 | `ReplayComplete` 发送 | 阶段 5，仅成功路径 |
| 14 | 进入实时循环 | 阶段 6 |
| 15 | `> N2` 的事件不丢 | 订阅在 N2 之前已建立，故 `(N2, ∞)` 全部落在 `bus` 上，由实时路径送达 |

### 6.3 有界终止性

**桥接不需要循环，因此终止性是结构性的，不是概率性的。**

论证：

1. 阶段 3 只做 **一次** `bridge_snapshot(N1)`（单锁）快照，遍历长度 `N2 - N1`，上界为环容量 `journal_capacity = 512`（[代码] `config/mod.rs:182`）。
2. 快照之后新写入的事件序号 `> N2 = through`，由阶段 6 的实时循环接收，不需要在桥接里追平。**不存在"追不断移动的目标"的问题**——这是把 `through` 定为 N2 的直接收益。
3. 因此桥接阶段的总工作量上界 `journal_capacity`，发送次数上界 `journal_capacity`。
4. **订阅推迟到阶段 2 是关键**：接收端在初始重放期间不存在，环不会累积；从订阅到第一次读取之间只隔着阶段 3 的桥接发送，窗口长度上界 `journal_capacity` 次发送。

**探针的界**：阶段 4 的 `try_recv` 循环最多清空一个环（`event_buffer = 256`），命中 `Err(Empty)` 或第一帧 `> through` 即退出，因此是有界的。

**不需要重试机制**：`bridge_snapshot` 要么 `complete=true`，要么 `complete=false`（区间已被淘汰）→ 失败。`Lagged` 在阶段 4 被检出则失败、在阶段 6 被检出则 `GoingAway`。

若实施时出于其他原因引入重试（例如桥接期间被淘汰后可从不早于 `first_available` 处重取），则必须同时给出：

- 重试上限 `K`（建议 3）与总时限（建议 500 ms）；
- 每次重试的起点**严格大于**上次已投递的最大序号（进度单调，否则允许无限重试）；
- 重试期间 `through` 仍取**第一次**快照的 N2（不得移动），否则终止帧水位失去意义。

**明确驳回**：不得用 `tokio::task::yield_now()` 代替上述论证。问题的根因是"接收端在被推迟之前根本没有存在"，与调度公平无关；`yield_now()` 改变不了订阅与快照的相对次序。

### 6.4 终止帧之后不会发现本次恢复区间的缺口

- 阶段 3 的缺口检测（`bridge_snapshot().complete == false`）发生在终止帧**之前**。
- 阶段 4 的溢出探针发生在终止帧**之前**。
- 阶段 6 的 `Lagged` 发生在终止帧**之后**，用 `GoingAway` 表达，**不修改** `through`，也不追加第二个终止帧。

因此"本次恢复区间 `(resume_after, N2]` 内存在未被投递的事件"在结构上不可能：该区间在阶段 3 已完整遍历，阶段 4 又确认接收端未落后。

残留窗口只有"探针之后、终止帧写出之前"这一瞬：此时若发布速率超过消费速率，环可能在终止帧被写出后才表现出 `Lagged`。该情形**可恢复**：客户端从 `through` 重连，`(through, 新水位]` 仍在 Journal 保留区内，重放即可补齐；若已超出保留区，客户端收到 `resync_required` 并全量重同步。见 §11 R-7。

### 6.6 订阅顺序七问（v3.1 新增）

1. **为什么不能在读 Hello 之前订阅？** 订阅集合来自 `Hello.subscribe`；在读到它之前建立订阅，等于为一个未知集合缓冲。更直接的问题是现状（[代码] `session.rs:106`）：`frames.subscribe()` 早于 `read_hello`，于是**整个初始重放期间没有消费者**，环（`event_buffer = 256`）必然填满——这正是 AUD-18 之后仍存在的活锁来源。
2. **为什么重放期间不需要持有订阅者？** 重放内容来自 Journal 快照，不来自广播。持有只会把"快照已覆盖的帧"再缓冲一份，换来溢出风险。
3. **为什么订阅后必须补拉 `(N1, N2]`？** 订阅建立之前的发布不会进 `bus`，只存在于 Journal；不补拉就是永久空洞。
4. **为什么 N2 之后由实时接收端处理？** `bridge_snapshot` 之后写入的事件序号 `> N2`，不属于任何快照，只可能经 `bus` 到达。
5. **`subscribe` 与 N2 快照之间的事件为什么不会丢？** 该窗口内的事件 `e` 有两种命运：`e.seq <= N2` → 被桥接快照复制并按 R-01/探针在 `bus` 侧被当重复丢弃；`e.seq > N2` → 不在桥接范围内，但已在 `bus` 上，由阶段 4 的 `pending` 或阶段 6 送达。两条路必居其一，不存在无主区间。
6. **终止帧前已积压如何探测？** 阶段 4 的有界 `try_recv`：`Lagged` 直接失败，`> through` 的帧暂存一帧，其余丢弃。
7. **`Lagged` 为什么必须直接失败、不能当普通重复帧过滤？** `Lagged` 表示环**已经丢弃了不知道哪些**帧。把它当重复滤掉，等于宣布"丢的都不重要"；而客户端位置是连续的——一旦真丢了 `<= through` 的帧，`replayed` 与客户端实收就永久不一致，而终止帧会被误读成"这段已经完整"。失败是唯一诚实的处理。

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
| P-6 | `SharedJournal::replay_snapshot()` / `bridge_snapshot()` | **单锁**返回「水位 + 判定 + 该水位描述的消息」，见 §2.5；取代「调用方自行采样 `last_sequence()`」 | [前提] **v3.1 新增** |

P-1…P-4 第二轮已定；P-5 为第三轮解决 §3 新增；**P-6 在 v3.1 从「可选」升级为必需**——v3 允许调用方自行采样 `last_sequence()`，那是一条必然产生竞态的路径，v3.1 已禁止（§2.1、§2.5）。

**跨文档一致性待办**：`docs/JOURNAL_GAP_PROTOCOL.md` §9 目前把 `Hello.features` 编在 6。P-5 占用 6 之后，该处必须改为 7。本轮按任务边界**未修改**协议文档，只在此登记。

`resume_scope` **缺失**（字段不在线上）且 `resume_after > 0` → `history_complete = false` 且拒绝推进（§3.5）。线上的空列表不是「空范围」，规范化后等于默认集合（§8.1）。

### 8.1 指纹的计算基准与「空范围」（v3.1 新增）

`channels::normalize()` 的两个行为必须被设计正面处理（[代码] `channels.rs:60-73`）：

1. **丢弃未知枚举值**，而不是拒绝连接——为的是让「更新过的客户端」仍能连上旧服务端。
2. **结果为空时回退到 `default_channels()`** = `{Health, System}`。

由此确定：

- **指纹基于规范化之后的集合**（丢弃未知 + 空集回退之后），因为那才是服务端实际执行的订阅范围。若基于原始请求集合，两个有效范围相同的客户端会得到不同指纹，而一个「新客户端用了本服务端不认识的通道」会被误判成范围变化。
- **「空订阅范围」不可表达**：`[]`、`[未知值…]`、`[Health, System]` 三者规范化后等价。设计不得把空集合当作「客户端不要任何事件」，也不得为它单独定义指纹。
- **`O` 缺失 ≠ `O` 为空**：前者是「旧客户端没有这个字段」，按 §3.5 保守拒绝推进；后者规范化后是默认集合，是正常的有效范围。
- 未知通道被 `normalize` 丢弃时，指纹**按规范化后集合计算**——即「客户端请求了服务端不认识的通道」不构成范围变化。

## 9. 与 ADR-0016 的一致性

- ADR-0016 D-11 规定"正序号唯一由 `push()` 分配、控制帧 `sequence = 0`"——本设计不改变，`ReplayComplete` 用 0。
- ADR-0016 规定 `ReplayComplete.through` 而非 `Welcome.replayed_through`——本设计沿用。
- ADR-0016 未规定 `through` 是 N1 还是 N2；本轮确定 **N2**，属于 ADR 之下的实现契约，**不构成 ADR 变更**。
- ADR-0016 未涉及订阅范围；P-5 是**新增协议能力**，不修改 ADR-0016 的任何决定。
- **结论：无需 ADR-0017，本轮不修改 ADR-0016。**

## 10. 测试矩阵

见 `docs/D13_B_TEST_MATRIX.md` v3.1：**53 项**（v2 的 31 项全部保留，其中 4 项修订；v3 新增 19 项；v3.1 新增 3 项——覆盖 §2.5 的原子快照接口）。

- 状态：`now` 3 / `impl` 45 / `blk-C` 1 / `blk-30` 4 = 53。
- 层级：`U` 2 / `I` 42 / `W` 7 / `P` 1 / `E` 1 = 53。
- **D-13-B 语境下已执行 0 项**；`now` 的 3 项只验证**当前**行为，不是本设计的实现。
- 任务书 22 条要求在 §3 映射表中 22/22 有落点，其中 4 条通过修订既有用例落点。
- 两套统计（状态、层级）由脚本从矩阵表格机械重算，结果见矩阵文件 §6。

## 11. 未解决问题与风险

| 编号 | 问题 | 级别 | 状态 |
|---|---|---|---|
| R-1 | `Replay::Messages` 不返回 N1，采样点若不在 `replay_after` 内会引入竞态 | 中 | P-6 待定 |
| R-2 | `Hello.resume_scope` 是**协议变更**，需客户端同步升级；旧客户端退化为 `history_complete=false` | 高 | 需协议评审 |
| R-3 | 桥接期「单次快照」依赖 `bridge_snapshot()` 如实返回 `complete`；若实现只返回帧集而不报缺口，则会静默漏 | 高 | 实施时校验（NX-05 守护） |
| R-4 | 订阅范围扩张的补偿（C）依赖 D-30，D-13-B 自身不闭环 | 中 | [阻塞] D-30 |
| R-5 | `contains_gap` 在 D-13-B 恒为 false，真路径要到 D-13-C | 中 | [阻塞] D-13-C |
| R-6 | 通道数量增长后 `resume_scope` 字段大小 | 低 | 未来可换指纹 |
| R-7 | 终止帧写出后立即 `Lagged`：探针与写终止帧之间存在瞬时窗口 | 中 | 语义可恢复（客户端从 `through` 重连，靠 Journal 补齐；超出保留区则 `resync_required`）；**不是**「成功帧 + 断开」的定义矛盾 |
| R-8 | 原子快照在锁内克隆至多 512 条消息，会短暂阻塞 `push()` | 中 | 一次恢复两次，量级可接受；可用 `Arc<ServerMessage>` 降低，属实施选项 |
| R-9 | `resume_scope` 指纹若基于原始请求集合，会因 `normalize` 丢未知值而误判范围变化 | 中 | §8.1 已规定按规范化后集合计算；实施时必须遵守 |

## 12. 明确不声称

- 不声称 `ReplayComplete` 已实现。
- 不声称桥接、R-01、`resume_scope` 已存在。
- 不声称 `contains_gap` 有生产路径。
- 不声称客户端三水位已实现（D-30）。
- 不声称本设计已通过实施验证。
- 不声称 `replay_snapshot()` / `bridge_snapshot()` 已存在（[前提] P-6）。
- 不声称订阅范围扩张的补偿已闭环（[阻塞] D-30）。

## 13. 实施状态（D-13-B 已落地）

> 本节由实施轮写入。它只记录"实际发生了什么"，不修改 §1–§12 的设计结论。

### 13.1 线上编号（与 §10.1 一致，无改动）

| 字段 / 消息 | 编号 | 说明 |
| --- | --- | --- |
| `Hello.resume_scope` | 6 | `repeated Channel`；空 + `resume_after > 0` ⇒ 更窄的未知范围 |
| `Welcome.first_available_sequence` | 10 | `evicted_before + 1` |
| `Welcome.history_complete` | 11 | 恢复后历史是否完整 |
| `ServerMessage.replay_complete` | 14 | oneof 新分支；13 显式留给 D-13-C 的 `Gap` |
| `ReplayComplete.through` / `.replayed` / `.contains_gap` | 1 / 2 / 3 | `contains_gap` 当前恒为 `false`（无生产路径，D-13-C） |
| `CloseReason.RESYNC_REQUIRED` | 5 | 恢复不可用（三种 `Unavailable` 或覆盖失败）时使用；v3.2 起不再只在桥接区间淘汰时出现 |

编号 8（`Welcome` 的 `features`）与 9（被撤回的 `replayed_through`）保持保留，不复用。

### 13.2 代码落点

| 契约 | 落点 |
| --- | --- |
| 原子重放快照（N1） | `crates/engine-server/src/ws/hub.rs` · `EventJournal::replay_snapshot()`，`SharedJournal::replay_snapshot()` |
| 原子桥接快照（N2） | 同文件 · `EventJournal::bridge_snapshot(after, keep)`，`SharedJournal::bridge_snapshot()` |
| 订阅延后 | `crates/engine-server/src/ws/session.rs` · `run()`：初始重放成功后才 `frames.subscribe()` |
| 桥接逐帧补发 + 有界探针 | 同文件 · 恢复段 |
| R-01 边界过滤 | 同文件 · 实时 `bus.recv()` 分支，`message.sequence <= through` 丢弃 |
| `resume_scope` / 能力协商 | `crates/engine-server/src/ws/session.rs` · `handshake()`；`Hello` 由 protobuf 解码 |
| 集合覆盖判定（v3.2） | 同文件 · `declared_scope()` / `scope_proves_coverage()`；空或含未知枚举 ⇒ 不可读 ⇒ 不覆盖 |
| 恢复不可用即结束（v3.2） | 同文件 · `HandshakeOutcome::{Recovered, Resynchronise}`；`run()` 在 `Resynchronise` 分支只发 `GoingAway(ResyncRequired)` |
| 客户端字段与 `ReplayComplete` 识别 | `web/src/api/frames.ts`、`web/src/api/pushChannel.ts`（只记日志，不动 `advanceTo`） |

### 13.3 测试

| 类别 | 用例 |
| --- | --- |
| 并发/边界（hub 单测） | `a_snapshot_watermark_is_never_below_the_frames_it_describes` |
| Rust 集成 | `a_recovery_ends_with_a_sequence_free_replay_complete`、`the_replay_complete_frame_never_enters_the_journal`、`a_resume_without_a_scope_reports_incomplete_history`、`the_recovery_boundary_does_not_duplicate_live_frames` |
| Rust 集成（v3.2 阻断修复） | `a_position_beyond_the_journal_ends_the_session_with_a_resync`、`a_position_from_another_epoch_ends_the_session_with_a_resync`、`a_position_the_ring_has_evicted_ends_the_session_with_a_resync`、`an_equal_resume_scope_keeps_the_history_complete`、`a_narrowed_resume_scope_keeps_the_history_complete`、`a_widened_resume_scope_reports_incomplete_history`、`a_partially_overlapping_resume_scope_reports_incomplete_history`、`an_empty_resume_scope_reports_incomplete_history`、`an_unknown_channel_in_the_resume_scope_reports_incomplete_history`、`a_fresh_client_is_not_bound_by_a_previous_scope` |
| Web 端到端（v3.2 跟进） | `live.test.ts` 的 `PushProbe` 现在把上一次 `Welcome.channels` 作为 `resume_scope` 回传——真实客户端必须这样做，否则会被判为覆盖失败 |
| 回归保持 | S-01…S-05、既有 331 项（v3.2 后 Rust 共 341 项） |

矩阵中仍未实现的项（B-3…B-5、NX-05 的一部分、G-07 的负载版、D-30 全部）保持未实现，
不得据此声称 D-13-B 的测试矩阵已满编。

### 13.4 未实现 / 未验证（诚实清单）

- `Gap` 帧与 `contains_gap = true` 的生产路径：**未实现**（D-13-C）。
- 高并发下重放与实时投递的乱序验证（G-07 的负载版）：**未实现**。
- 客户端三水位与"收到 `history_complete == false` 后的行为"：**未实现**（D-30）。
- 桥接探针的独立发送超时：**未实现**，仍复用 `send_timeout`（与 `G-02` 同类）。
- 范围扩张后的历史回补：**未实现**，本轮只做到"扩张即拒绝恢复"（§3.8 约束 3）。
- `resume_scope` 的语义是"集合"，不是"指纹"：客户端把奖励集原样回传即可，尚无压缩形式。
- Windows 之外平台：**未验证**（D-28）。
