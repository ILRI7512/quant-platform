# Journal Gap Protocol（事件流缺口协议）

- **状态**：设计规范，**待人工裁决**（第四轮复核后）
- **版本**：2.0（取代 1.0）
- **基线提交**：`b27dd09`
- **关联问题**：D-13（pump 丢事件不可检测）、D-30（客户端不响应 `resync_required`）、AUD-12、AUD-15、AUD-16、AUD-17、AUD-18、AUD-19、AUD-20
- **本文性质**：设计建议与代码事实的混合体。每一条结论都带证据标签（§13 定义）。**没有任何一条是实现或测试结果。**

---

## 0. 为什么独立成文，以及 v2.0 推翻了什么

### 0.1 独立成文的必要性

1. **职责不同**。`M0_M3_CONSISTENCY_AUDIT.md` 的产物是"发现"——某处言行不一致、某处缺测试。本文的产物是"规范"——字段叫什么、取值域是什么、判定顺序如何、状态如何迁移。混写会让读者分不清哪句是既成事实、哪句是提案。
2. **需要承载字段级新增**。本文包含 Proto 新字段编号、判定伪代码、24 项测试矩阵、依赖图。这些内容放进审计文档会让后者失去"可快速浏览"的性质。
3. **需要被独立证伪**。规范一旦进入实现，评审对象就是本文而不是审计结论；它必须有稳定的版本号和自己的变更记录。

### 0.2 v2.0 相对 v1.0 的推翻与修正

| # | v1.0 的说法 | v2.0 的结论 | 原因 |
| --- | --- | --- | --- |
| 1 | 保留 `reserve()`，用 `gap_watermark` 补偿它造成的空洞 | **建议根除 `reserve()`**（方案 D，§4.5）：控制帧不占序号 | `reserve()` 制造了本文一半的复杂度，且引入无法用测试兜底的投递乱序（P-5） |
| 2 | `gap_watermark` 是判定核心 | 方案 D 下**冗余**，降级为"若 D 被拒则必需"的补偿项（§4.5.3） | Gap 本身是入环帧，`evicted_before` 已能覆盖淘汰；环内缺口由 Gap 帧**带内**报告 |
| 3 | `reserve()` 有 8 个调用点 | **7 个**（§1.2） | v1.0 把 `send_going_away` 的函数签名行当成了调用点 |
| 4 | 六态客户端状态机 | **三维正交状态**（传输 / 事件流 / 应用状态，§6.3） | 六态把"连接恢复""流完整""业务状态完整"压进一个枚举，导致 `state_incomplete → live` 这种语义矛盾的迁移 |
| 5 | 20 项测试矩阵 | **24 项**（§9） | 新增 Fresh/淘汰组合、重复投递、控制帧乱序 |
| 6 | — | 新增 **AUD-18 / AUD-19 / AUD-20** | 本轮读码发现，见 §4.3.2、§7.5、§1.3 |

---

## 1. 序号分配模型（现状，全部由代码证实）

### 1.1 一个计数器，两个写操作

`EventJournal` 只有一个 `last_sequence: u64`（`hub.rs:61`），两个方法推进它：

```rust
// hub.rs:104 —— 推进 + 入环
pub fn push(&mut self, at, body) -> ServerMessage {
    self.last_sequence = self.last_sequence.saturating_add(1);
    let message = ServerMessage { sequence: self.last_sequence, .. };
    self.entries.push_back(message.clone());
    while self.entries.len() > self.capacity {
        if let Some(dropped) = self.entries.pop_front() {
            self.evicted_before = self.evicted_before.max(dropped.sequence);
        }
    }
    message
}

// hub.rs:130 —— 只推进，不入环
pub fn reserve(&mut self) -> u64 {
    self.last_sequence = self.last_sequence.saturating_add(1);
    self.last_sequence
}
```

两个操作都在 `SharedJournal::push` / `SharedJournal::reserve`（`hub.rs:339` / `hub.rs:352`）里持同一把 `Mutex`，因此**单次调用是原子的**。但"分配序号"与"把帧送到某个连接"不是一个原子步骤，这一点是 P-5 的根源。

`hub.rs:64-72` 的字段注释已经把这个问题写对了一半：

> The retained set is a suffix of the *recorded* frames, but the sequence space itself has holes: per-connection control frames (Welcome, Ack, Pong) take a number without being recorded, because replaying them to a different client would be wrong. Resumability therefore cannot be decided from `oldest_sequence` alone.

M2 在这里已经意识到"空洞"会破坏可恢复性判定，并为此加了 `evicted_before`。v2.0 的结论是：**当初应该消除空洞，而不是加一个水位去补偿它。**

### 1.2 `reserve()` 的调用点：7 处

| # | 位置 | 帧 | 触发条件 | 是否发给单个连接 |
| --- | --- | --- | --- | --- |
| 1 | `session.rs:359` | `Welcome` | 每次握手 | 是 |
| 2 | `session.rs:384` | `Error`（协议不兼容） | 版本不符 | 是 |
| 3 | `session.rs:425` | `Pong` | 客户端 `Ping` | 是 |
| 4 | `session.rs:443` | `Ack`（订阅） | 客户端 `Subscribe` | 是 |
| 5 | `session.rs:458` | `Health`（订阅后即时快照） | 客户端 `Subscribe` | 是 |
| 6 | `session.rs:481` | `Ack`（退订） | 客户端 `Unsubscribe` | 是 |
| 7 | `session.rs:606` | `GoingAway` | 任何终止路径 | 是 |

全部 7 处都是**连接私有**帧。没有任何一处是广播的。这与"它们不该进 Journal"是一致的——问题只在于它们**仍然占用了共享计数器**。

> v1.0 记作 8 处，其中 `session.rs:596` 是 `send_going_away` 的签名行，不是调用点。本轮更正。

### 1.3 六条性质

| 编号 | 性质 | 标签 | 证据 |
| --- | --- | --- | --- |
| **P-1** | 一个计数器被 `push()` 与 `reserve()` 共享 | confirmed | `hub.rs:104-133` |
| **P-2** | 环内序号是**稀疏子序列**（控制帧占号留空洞） | confirmed | 由 P-1 + §1.2 |
| **P-3** | 序号连续性**不能**作为"记录完整"的信号 | confirmed | 由 P-2；且 `pump.rs:44` 丢事件时根本不分配序号 |
| **P-4** | 被 pump 丢弃的事件**不消耗序号**，在计数器上完全无痕 | confirmed | `pump.rs:44-49` 的 `Lagged` 分支不调用 `push` |
| **P-5** | **同一连接内，控制帧可能先于序号更小的业务帧送达** | confirmed（无排序机制）；suspected（实际可达性） | 见下 |
| **P-6** | **握手窗口内发布的帧会被投递两次**（重放一次 + 总线一次） | confirmed | 见下 |

#### P-5 的展开：目前没有任何机制保证单连接内的序号与投递顺序一致

- `push()` 按序推进计数器，`pump` 随后 `frames.publish()`（`pump.rs:72-75`）。
- `reserve()` 只推进计数器，**不 publish**——它的结果由会话在自己的任务里直接写到 socket。
- 会话是一个 `select!` 循环（`session.rs:148`），"客户端帧"和"总线帧"是两个分支。当 `Ping` 先被选中时，会话立刻 `reserve()` 并 `send()`；而此时总线里可能已经有序号更小的业务帧尚未被该会话取出。

于是同一条连接上可能出现 `Pong(seq 11)` 先于 `Event(seq 10)` 到达。客户端的 `advanceTo` 只前进不后退（`pushChannel.ts:410-418`），因此 `lastSequence` 会被推到 11；若此时断线，`Hello.resume_after = 11`，而序号 10 的帧**永远不会再被重放**（`replay_after` 过滤条件是 `sequence > resume_after`，`hub.rs:232`）。

这是**静默丢帧**，与 D-13 同类但成因不同：D-13 是 pump 丢，这里是会话乱序。它无法靠"客户端更小心"修复——客户端没有信息判断 10 是否存在。

> 可达性标 suspected：需要一个 `Ping`/`Subscribe` 恰好落在 `push` 与 `publish` 之间。当前测试没有覆盖，也没有人为复现。但机制上不存在任何阻止它发生的东西，因此不能按"大概不会发生"处理。

#### P-6 的展开：`subscribe()` 早于重放快照

`session.rs:106` 先 `frames.subscribe()`，之后才 `read_hello()`（`session.rs:110`，可能因网络延迟任意长）与 `handshake()`（`session.rs:131`，内部调用 `replay_after`）。

在这段窗口里被 `pump` 发布的帧：

1. 在 `replay_after` 的快照里（因为 `resume_after` 小于它们），会被重放；
2. 同时也已经进入该会话的 `broadcast` 接收缓冲，会在主循环里再发一次。

客户端 `case "event"` 对 `decoded.sequence` **不做任何去重**就调用 `onEvent`（`pushChannel.ts:396-402`），`advanceTo` 只保护恢复位置，不保护业务消费者。因此**消费方会看到重复事件**。

### 1.4 环外帧也会推进客户端位置

`Welcome`、`Pong`、`Ack` 都带正序号，客户端对它们同样调用 `advanceTo`（`pushChannel.ts:369`、`381`、`387`、`400`）。因此：

```
客户端 lastSequence 可能是某个"只存在于该连接"的序号，
这个序号在本进程的 Journal 里从来没有对应条目。
```

这不是错误——`replay_after` 只返回 `> resume_after` 的条目，恰好跳过它。但它意味着 **`resume_after` 不能用来推断"客户端处理过哪些内容"**，只能用来推断"客户端处理过的最大位置"。§4.7 与 §5.1 都依赖这个区别。

---

## 2. 四个缺失语义必须分开

| 编号 | 语义 | 现状 | 后果 |
| --- | --- | --- | --- |
| **L-1** | 传输缺号（连接断了，帧没送达） | 由 `resume_after` + 重放覆盖 | 可恢复，且已工作 |
| **L-2** | **记录缺失**（pump 丢事件，从未入环） | **完全不可见**（`pump.rs:44` 只 `warn!`） | D-13 本体 |
| **L-3** | 保留缺失（入环了但被淘汰） | `evicted_before` 覆盖 | 可检测，已工作 |
| **L-4** | 序号空间变化（进程重启，epoch 变） | `epoch` 覆盖 | 可检测，已工作 |

**L-2 必须由显式的 Gap 帧承担**，因为它在计数器上不留痕（P-4）。L-1/L-3/L-4 已经有机制，Gap 设计不得与它们重叠。

---

## 3. 问题一：Gap 与频道过滤

### 3.1 现状：Gap 会被业务过滤器静默吞掉

`message_channel()`（`session.rs:549-561`）是穷尽 `match`，把 `GoingAway`/`Welcome`/`Error`/`Pong`/`Ack` 全部映射到 `Channel::System`。两条投递路径都按订阅集合过滤：

- 重放：`replay_after(..., |m| message_channel(m).is_some_and(|c| granted.contains(&c)))`（`session.rs:327-329`）
- 实时：`if !message_in(&subscribed, &message) { continue; }`（`session.rs:205`）

`channels::normalize()`（`channels.rs:41-55`）只保留请求的频道；只有请求为空时才回落到 `{HEALTH, SYSTEM}`（`channels.rs:17`）。

**结论（AUD-16，confirmed）**：`Hello.subscribe = [CHANNEL_LOG]` 的客户端**收不到 `Pong`、`Ack`、`Error`、`GoingAway`**。心跳应答被静默丢弃，客户端只能靠超时判死。

未暴露的唯一原因：仓库里唯一的 Web 客户端订阅 `{HEALTH, LOG, SYSTEM}`（`usePlatformConnection.ts:101`），恰好包含 `SYSTEM`。这是配置掩盖缺陷。

### 3.2 结论：Gap 是传输控制消息，不属于任何业务频道

Gap 不描述业务事实，它描述**流本身的状态**。把它映射成任何业务频道都是范畴错误：

- 映射到 `SYSTEM` → 不订阅 SYSTEM 的客户端永远不知道流坏了；
- 映射到"所有已订阅频道" → 一个只订 `LOG` 的客户端会收到与它无关的缺口；
- 新增一个 `GAP` 频道并要求客户端订阅 → 忘记订阅就是静默丢数据，等于把缺陷外化成配置项。

### 3.3 服务端过滤规则

```text
is_control(frame) := Welcome | Error | Pong | Ack | GoingAway | Gap

// 实时路径 session.rs:205
if is_control(frame) || granted.contains(channel_of(frame)) { send }

// 重放路径 session.rs:327
replay_after(resume_after, epoch, |m| is_control(m) || granted.contains(channel_of(m)))
```

两条路径**必须共用同一谓词**。现状是两处独立的过滤逻辑（`session.rs:205` 与 `:327`），这正是 Gap 会重蹈覆辙的地方——修一处、漏一处。

`message_channel()` 保持穷尽 `match`（新增 `Gap` 变体会强制编译期表态），但它只回答"这个帧属于哪个业务频道"，**不再承担投递决策**。

### 3.4 顺序保证

- **Gap 与普通事件的相对顺序**：由单写者保证。pump 在 `Lagged` 分支内同步 `push()` Gap，然后继续处理下一条事件——Gap 的序号必然小于其后所有事件的序号（§7.5）。
- **Gap 与重放批次的相对顺序**：Gap 是入环帧，按序号位置出现在重放序列里，不需要特殊插入。
- **Gap 与同连接控制帧的顺序**：**目前没有保证**（P-5）。方案 D 消除它。

### 3.5 能力不足的客户端不得被"安全地静默"

见 §5.3：不支持 Gap 的客户端在收到第一个 Gap 时被 `GoingAway` 断开，而不是继续跑在一个它看不见空洞的流上。

---

## 4. 问题二：序号、范围与 Fresh

### 4.1 v1.0 错在哪

两处，都是范畴错误：

1. **范围语义**。v1.0 写"Gap 帧落在最后一个丢失序号上，`from = last + 1`、`to = last`"。但 `pump.rs:44` 的 `Lagged` 分支不调用 `push`，**丢失的事件从未获得任何序号**（P-4），因此不存在"最后一个丢失序号"。
2. **连续性论证**。v1.0 以"编号保持连续"论证方案 B。但 `reserve()` 让控制帧共享计数器且不入环（P-1/P-2），**编号本来就从不连续**。该论证撤回。

### 4.2 正确语义：Gap 锚定在"已记录位置"上

```proto
message GapFrame {
  // 丢失发生前，最后一个已记录的序号；0 表示"从流起点就丢了"。
  uint64 after_sequence = 1;
  // 丢失的事件条数（不含任何控制帧）。
  uint64 lost_count = 2;
  GapReason reason = 3;
}
```

- **不使用 `from` / `to`**：它们会诱使读者把区间当成"丢失事件原本拥有的序号"，而这种序号不存在。
- `after_sequence` 是一个**真实存在**的位置（要么是 0，要么是某条入环帧的 `sequence`），因此可以被 `resume_after` 比较。
- `after_sequence` **不唯一**：两次连续 `Lagged` 之间若没有事件，两条 Gap 的 `after_sequence` 相同。这正是 `from = resume + 1` 公式失效的地方（§4.4 时间线 2）。
- Gap 帧自身的 `sequence` 由 `push()` 正常分配，是唯一的。

**不变式 I-2**：对任意已记录 Gap，开区间 `(gap.after_sequence, gap.sequence)` 内不存在任何环内条目。原因是 Gap 在 `Lagged` 分支内立即写入，而该分支不产生其他条目。

### 4.3 判定规则

#### 4.3.1 前置：Fresh 必须先于一切

```text
if resume_after == 0:
    return Fresh            // 见 4.3.2：Fresh ≠ 历史完整
```

**这是重同步死循环的唯一出口。** 客户端在收到 `resync_required` 后按 D-30 的契约把位置清零重连；若 `resume_after == 0` 仍被判为 `Unavailable`，它会永远重连下去。

#### 4.3.2 AUD-18（confirmed）：现状下 Fresh 客户端会被判为需要重同步

`session.rs:327` 对**所有**客户端调用 `replay_after`，包括 `resume_after == 0`。而 `hub.rs:223` 的判定是：

```rust
if resume_after < self.evicted_before { return Replay::Unavailable { .. } }
```

当 `resume_after == 0` 且 `evicted_before > 0`（即 Journal 曾淘汰过任何条目）时，`0 < evicted_before` 成立 → `Unavailable` → `Welcome.resync_required = true`。

**后果**：一个全新的浏览器（没有任何历史位置、没有任何缓存状态）连接到一个运行了一段时间的引擎，会被告知"需要重同步"；它清零重连，再次被告知同样的话。这是**活锁**，且 `push_channel.rs:196` 的 `assert!(!welcome.resync_required, "a fresh session needs no resync")` 只在空 Journal 上验证过，覆盖不到。

`journal_contract.rs:134` 的 `the_configured_journal_capacity_reaches_the_ring` 确实制造了淘汰（断言 `evicted_before() > 0`），但它之后没有再握手。

#### 4.3.3 完整判定顺序

```text
Fresh     : resume_after == 0                                  → Fresh
Epoch     : resume_after > 0 && epoch != current               → Unavailable
Future    : resume_after > last_sequence                        → Unavailable
Retention : resume_after < evicted_before                       → Unavailable
UpToDate  : resume_after == last_sequence                       → UpToDate
Messages  : 其余                                                → 环内 sequence > resume_after，按频道过滤
```

与 v1.0 的差别：**没有 `gap_watermark` 分支**。理由见 §4.5.3——在方案 D 下，Gap 是普通入环帧，淘汰它会让 `evicted_before` 越过它，`Retention` 分支自动覆盖。

`Retention` 与 `UpToDate` 的先后不影响结果：`evicted_before <= last_sequence` 恒成立，若 `resume_after == last_sequence` 则 `resume_after < evicted_before` 必为假。保留该顺序只为可读性。

#### 4.3.4 `history_complete`：Fresh 不能等于"历史完整"

新增字段（`Welcome.history_complete = 10`）。**定义**：

> `history_complete` 为真，当且仅当"本进程记录过的帧中，属于这次重放范围的那些，没有任何一条因**保留策略**而不可获得"。

关键点：

- 它**只回答保留（L-3）**，不回答记录缺失（L-2）。记录缺失由 Gap 帧**带内**报告——客户端在重放流里看到 Gap 就知道有洞。把 L-2 也算进 `history_complete` 会造出两个真相源。
- 计算方式：`resume_after == 0 ? (evicted_before == 0) : (resume_after >= evicted_before)`；判为 `Unavailable` 时恒为 `false`。
- 新增字段 `Welcome.first_available_sequence = 11`（= `oldest_sequence()`，空环时为 0），让客户端知道"fresh 重放能回溯到哪"，而不是只能看到一个布尔。

**三个概念必须分开**（任务书 §三 的要求）：

| 概念 | 谁判定 | 含义 | 误用后果 |
| --- | --- | --- | --- |
| `position_valid` | 服务端 | 客户端给的 `resume_after`/`epoch` 是否可用 | 把它当"状态完整"，会掩盖 L-2 |
| `history_complete` | 服务端 | 返回的历史是否因保留策略残缺 | 把它当"业务状态完整"，会掩盖 L-2 且越权 |
| `state_complete` | **仅客户端** | 本地业务状态是否可信 | 服务端**不得**替客户端下这个结论 |

**对任务书 A–F 的直接回答**：

- **A**：可以。`resume_after == 0` 豁免重同步，同时用 `history_complete = false` 明确告知"你拿到的历史不全"。二者不矛盾，因为一个说的是"要不要重来"，另一个说的是"重来之后是否完整"。
- **B**：`gap_watermark` **不够也不需要**（方案 D 下冗余）。需要的是 `history_complete` + `first_available_sequence`，因为它们表达的是"范围"，而水位只表达"是否踩过"。
- **C**：`evicted_before` 单独决定 `Retention`；与 Gap 无交集（Gap 被淘汰即等价于普通帧被淘汰）。见 §4.6。
- **D**：Gap 帧被淘汰时，`evicted_before` 必然已经越过它，因此 `resume_after < evicted_before` 会命中 `Retention`，客户端得到 `Unavailable` + `history_complete = false`。**不需要额外记录"曾经发生过 Gap"**——这是方案 D 相对 v1.0 的主要收益。
- **E**：**不需要不同的握手语义**。服务端无法区分"全新客户端"与"自己清零的客户端"，也不应信任客户端的自述（完整性判定不能建立在客户端声明上）。做法是：服务端只报告 `history_complete`，客户端自己记住"我曾经有过位置"（`hadPosition`），两者合成 `state_complete`。
- **F**：需要三个字段——`history_complete`(10)、`first_available_sequence`(11)、`replayed_through`(9)。语义与计算方式见上及 §6.1。

#### 4.3.5 场景结果表

> `gap_watermark` 列在方案 D 下**不参与判定**（保留仅为与 v1.0 对照及裁决参考）。

| 场景 | resume_after | epoch | evicted_before | gap_watermark | 预期结果 | history_complete | state_complete |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 全新，无淘汰无 Gap | 0 | 空 | 0 | 0 | `Messages(全部保留)` | true | complete |
| 2 全新，普通淘汰 | 0 | 空 | 5 | 0 | `Messages(first_available..)` | false | incomplete |
| 3 全新，Gap 存在未淘汰 | 0 | 空 | 0 | 7 | `Messages(..含 Gap 帧)` | true | incomplete（客户端看到 Gap 后自降） |
| 4 全新，Gap 已被淘汰 | 0 | 空 | 9 | 7 | `Messages(first_available..)` | false | incomplete |
| 5 续传，位置在淘汰前 | 3 | 正确 | 5 | 0 | `Unavailable(oldest)` | false | incomplete |
| 6 续传，位置在 Gap 前 | 3 | 正确 | 0 | 7 | 现状 `UpToDate`←错；D 下 `Messages[Gap..]` | 现状 true / D 下 true | 现状 complete←错 / D 下 incomplete |
| 7 续传，位置在淘汰与 Gap 之后 | 8 | 正确 | 5 | 7 | `Messages` | true | complete |
| 8 续传，位置等于 last | 12 | 正确 | 5 | 7 | `UpToDate` | true | complete |
| 9 续传，位置停在 Gap 帧本身 | 7 | 正确 | 0 | 7 | `Messages(7 之后)` | true | complete（已消费 Gap 证据） |
| 10 全新，Journal 为空 | 0 | 空 | 0 | 0 | `UpToDate` | true | complete |
| 11 Epoch 变化 | 5 | 错误 | 2 | 0 | `Unavailable` | false | incomplete |
| 12 位置超出 last | 99 | 正确 | 2 | 0 | `Unavailable` | false | incomplete |
| 13 只收到过 Welcome/Pong，无业务帧 | 2 | 正确 | 0 | 0 | `UpToDate` | true | complete |

**关于场景 6 的自我更正**：v1.0 断言"Gap 之后没有新事件时，`replay_after` 会把客户端误判为 `UpToDate`，从而吞掉 Gap"。本轮逐步核对判定顺序后确认该断言**不成立**——当 `resume_after` 小于 Gap 的序号时，`UpToDate` 分支要求 `resume_after == last_sequence`，而 Gap 本身已经把 `last_sequence` 推到自己的序号上，因此客户端只要还没消费 Gap，就不会命中 `UpToDate`；若 `resume_after` 恰好等于 Gap 的序号，那说明它**已经消费**了 Gap，此时返回 `UpToDate` 是正确的。

该误判只在 **Gap 不入环**时才会出现。因此"Gap 是不是一条 Journal 条目"这一前提，直接决定了 §4.3 整张表的结论——这也是本轮把 Gap 明确定义为普通入环帧的原因。


### 4.4 五条时间线

> 下列均为**方案 D 之前**的现状推演（`reserve` 存在），用于审计"现有代码能否保证顺序"。
> 记 `P(n)` = pump 入环帧，`R(n)` = 连接私有帧（reserve，不入环）。

#### 时间线 1：正常事件 + 控制帧 + Gap

| 顺序 | 操作 | 全局 seq | Journal entries | 客户端 A 已处理 | 客户端 B 已处理 |
| --- | --- | --- | --- | --- | --- |
| 1 | B 握手，`Welcome` | R(1) | `[]` | — | 1 |
| 2 | pump 记录 `e1` | P(2) | `[2]` | — | 1 |
| 3 | B 收到 `e1` | — | `[2]` | — | 2 |
| 4 | pump `Lagged{skipped:3}`，现状无动作 | — | `[2]` | — | 2 |
| 5 | pump 记录 `e2` | P(3) | `[2,3]` | — | 2 |
| 6 | A 握手 `resume_after=0` | — | `[2,3]` | — | 2 |
| 7 | A 的 `Welcome` | R(4) | `[2,3]` | 4 | 2 |
| 8 | A 收到重放 `[2,3]` | — | `[2,3]` | 4 | 2 |

六个失败面：序号推进但帧未送达 → **是**（第 4 步的 3 个事件）；客户端越过未处理 Gap → 现状无 Gap，方案 D 后不成立；重放漏 Gap → 若 `message_channel` 把它映射成 `SYSTEM` 则**会漏**；重放结束插入错误 → 见时间线 4；重复投递 → **是**（P-6，第 2/3 步若发生在 A 订阅之后）；跨连接控制帧影响完整性 → **否**（各自 socket）。

#### 时间线 2：两次 Lagged，中间无正常事件（证明 `after_sequence` 不唯一）

| 顺序 | 操作 | 全局 seq | Journal entries | A 已处理 |
| --- | --- | --- | --- | --- |
| 1 | pump 记录 `e1` | P(1) | `[1]` | — |
| 2 | `Lagged{skipped:2}` → Gap₁ `after=1` | P(2) | `[1,2]` | — |
| 3 | `Lagged{skipped:1}` → Gap₂ `after=1` | P(3) | `[1,2,3]` | — |
| 4 | pump 记录 `e2` | P(4) | `[1,2,3,4]` | — |
| 5 | A 以 `resume_after=1` 重连 | — | 同上 | 1 |
| 6 | 返回 `[2,3,4]` | — | — | 4 |

**结论**：`Gap₂.after_sequence = 1`，等于 `Gap₁.after_sequence`，而**不是** `Gap₁.sequence + 1 = 3`。任何"下一个范围从上一个范围末尾 +1 开始"的公式在这里失效。两个 Gap 必须各自携带 `after_sequence` 与 `lost_count`，不能靠序号算术合并。

#### 时间线 3：Gap 写入后，另一连接连续产生控制帧

| 顺序 | 操作 | 全局 seq | Journal entries | A 已处理 | B 已处理 |
| --- | --- | --- | --- | --- | --- |
| 1 | pump 记录 `e1` | P(1) | `[1]` | — | — |
| 2 | `Lagged` → Gap | P(2) | `[1,2]` | — | — |
| 3 | B 发 `Ping` | R(3) | `[1,2]` | — | 3 |
| 4 | B 发 `Ping` | R(4) | `[1,2]` | — | 4 |
| 5 | pump 记录 `e2` | P(5) | `[1,2,5]` | — | 4 |
| 6 | A 收到 `[2,5]` | — | — | 5 | 4 |

**结论**：B 的控制帧推进了全局计数器但不入环，A 的流因此出现空洞 `3,4`（P-2）。A 以 `resume_after=5` 重连时 `5 == last_sequence` → `UpToDate`，判定正确，因为 A 确实处理了 2 和 5。**跨连接控制帧不会让 A 误判已越过 Gap**——Gap 是入环帧且按序到达。这里真正的风险是 P-5（同一连接内），不是跨连接。

#### 时间线 4：`Welcome` 分配序号但不入环，随后实时推送

| 顺序 | 操作 | 全局 seq | Journal entries | A 已处理 |
| --- | --- | --- | --- | --- |
| 1 | A 握手，空环 → `UpToDate` | — | `[]` | 0 |
| 2 | `Welcome` | R(1) | `[]` | 1 |
| 3 | pump 记录 `e1` | P(2) | `[2]` | 1 |
| 4 | A 收到 `e1` | — | `[2]` | 2 |
| 5 | A 断线（在 4 之前） | — | `[2]` | 1 |
| 6 | A 以 `resume_after=1` 重连 | — | `[2]` | 1 |
| 7 | `1 != last(2)`，`1 >= evicted(0)` → `Messages[2]` | — | — | 2 |

**结论**：`reserve` 让 `last_sequence` 可以超过环内最大序号（第 2 步后 `last=1`、环空）。此时 `resume_after == last_sequence` 意味着"没有任何入环帧"，返回 `UpToDate` 正确。**但这也说明 `last_sequence` 不能代表"已记录了多少帧"**——它是"分配了多少序号"。方案 D 后两者一致。

#### 时间线 5：多连接并发 reserve / push / 重放 / 实时

| 顺序 | 操作 | 全局 seq | Journal entries | A 已处理 | B 已处理 |
| --- | --- | --- | --- | --- | --- |
| 1 | pump `push(e1)`（持锁） | P(1) | `[1]` | — | — |
| 2 | pump `publish(1)` | — | `[1]` | — | — |
| 3 | A 处理 `Ping`，`reserve` | R(2) | `[1]` | 2 | — |
| 4 | A 发 `Pong(2)` | — | `[1]` | 2 | — |
| 5 | A 取总线，发 `e1(1)` | — | `[1]` | 2（收到 1，`advanceTo` 不回退） | — |
| 6 | B 握手快照 | — | `[1]` | 2 | — |
| 7 | pump `push(e2)` | P(3) | `[1,3]` | 2 | — |

**结论**：第 3–5 步是 **P-5 的实例**——A 先发 `Pong(2)` 后发 `e1(1)`。`lastSequence` 停在 2；若 A 在第 4 步后断线，`resume_after=2`，而 `e1(1)` 永远不会被重放 → **静默丢帧**。

`replay_after` 本身取锁后计算，快照是一致的；第 6 步之后 push 的 `e2` 不在快照里，但已在 B 的总线缓冲中，会实时送达——**这部分是正确的**。风险集中在 P-6（重复）与 P-5（乱序）。

**明确标注**：现有代码**无法**保证单连接内的序号顺序等于投递顺序。这是**设计缺陷**，不是"实现碰巧会保证"。

### 4.5 方案比较：A / B / C / D

| 方案 | 做法 | 评估 |
| --- | --- | --- |
| **A** 序号跳号即视为缺口 | 客户端用 `prev + 1 != next` 判丢失 | **不可用**。P-2 使它必然误报；P-4 使它必然漏报 |
| **B** Journal 显式 Gap 帧 | 丢失时写一条 Gap，客户端见 Gap 即知 | 可用，但**保留 `reserve()` 时不完备**：无法解决 P-5，且必须叠加 `gap_watermark` |
| **C** 独立连续性水位 | 只维护"是否可续传"的标量 | 可用但不够：无法报告丢失量，在线客户端无从得知 |
| **D** **根除 `reserve()` + B** | 控制帧序号恒为 0；Gap 为普通入环帧 | **推荐**。见下 |

#### 4.5.1 方案 D 的做法

```rust
// 删除 EventJournal::reserve / SharedJournal::reserve
// 7 处调用点改为 sequence: 0
```

控制帧 `sequence = 0`。客户端 `advanceTo(0)` 已经是 no-op（`pushChannel.ts:411-413`），因此 `lastSequence` 只在真正消费业务帧时前进。

#### 4.5.2 方案 D 的收益（逐条对应本文的缺陷）

| 缺陷 | D 下的状态 |
| --- | --- |
| P-2 稀疏子序列 | **消失**。环内序号连续 |
| P-5 单连接内乱序 | **消失**。控制帧不占号，业务帧全部来自同一个 `broadcast`，顺序天然保持 |
| `resume_after` 可能是环外序号 | **消失**。`resume_after` 只能是入环帧序号或 0 |
| `gap_watermark` 的必要性 | **消失**。Gap 被淘汰 ⇔ `evicted_before` 越过它 |
| `last_sequence` 语义含混（时间线 4） | **消失**。`last_sequence` == 已记录帧数 |
| Gap 与 `UpToDate` 的判定顺序陷阱 | **消失**。不存在"Gap 之后无事件但水位已推进"的情形 |

#### 4.5.3 为什么 v1.0 的 `gap_watermark` 是补偿而非设计

v1.0 需要 `gap_watermark` 的唯一原因是：`reserve()` 让环内序号稀疏，导致 `evicted_before` 无法单独回答"客户端的范围是否踩过 Gap"。一旦 `reserve()` 被移除，Gap 就是普通入环帧，`evicted_before` 的语义重新变得精确，水位失去存在理由。

**若 D 被拒绝**，则 `gap_watermark` 与"连接内发送顺序屏障"**两者都必需**：前者保证淘汰后仍能判定，后者保证 `resume_after` 不会越过未送达的 Gap。二者都要新增状态与测试，成本高于 D。

#### 4.5.4 方案 D 的迁移成本（诚实评估）

- **生产代码**：删除 `EventJournal::reserve`（`hub.rs:130-133`）与 `SharedJournal::reserve`（`hub.rs:352-358`）；7 处调用点改 `sequence: 0`。改动小且有界。
- **Proto**：无字段变化，但**线上语义变化**——`Welcome.sequence` 从正整数变为 0。这是一个**对外行为变更**，需要 ADR 批准，不能用"内部优化"名义发布。
- **测试影响（本轮未验证，因禁止修改测试）**：`journal_contract.rs:185` 的 `sequence_numbers_are_dense_and_strictly_increasing_across_a_burst` 只收集 `Log` 事件，控制帧不进收集集，预计不受影响；`real_process.rs:632` 的 `frame.sequence > 0` 断言的对象是审计记录，不是控制帧。**但这只是纸面推断**，实施时必须逐条核。
- **客户端**：`advanceTo(0)` 已是 no-op；`frames.ts` 不校验 `sequence > 0`。预计无改动。

### 4.6 淘汰

- 普通帧淘汰：`evicted_before = max(evicted_before, dropped.sequence)`（`hub.rs:119`）。
- Gap 淘汰：与普通帧完全同路径。**方案 D 下不需要特殊处理**；若保留 `reserve()`，则必须让 `gap_watermark` 单调不减且不随淘汰回退。
- 空环时 `oldest_sequence()` 返回 0（`hub.rs:170`），客户端不得把 0 解释成"存在序号 0 的帧"。

### 4.7 控制帧与连续性判断

- 控制帧**不携带内容**（`Pong`/`Ack` 的语义只对单个连接成立），因此不能入环、不能跨连接重放——这一点现有设计正确。
- 控制帧**不应占用共享计数器**——这是方案 D 的论点。
- 即便保留 `reserve()`，`reserve` 也**不得参与完整性判定**。证明：`resume_after = R`（R 为保留号）时，`replay_after` 返回 `> R` 的入环条目，恰好正确；保留号的存在只会让 `last_sequence` 偏大，而所有比较都用 `>` 而非 `==`，因此不改变结论。**但 P-5 证明它会破坏"投递顺序"，从而间接让客户端越过 Gap**——所以"不参与判定"不等于"无害"。

---

## 5. 问题三：新旧客户端兼容

### 5.1 Protobuf 解析兼容 ≠ 业务语义兼容

**现状链（AUD-12 补充，confirmed）**：

1. 旧客户端收到含未知 `oneof` 分支的 `ServerMessage`；
2. `frames.ts:216-217` 的 `default:` 返回 `{kind: "ignore"}`；
3. `pushChannel.ts:404-405` 的 `case "ignore": return;` **不调用 `advanceTo`**；
4. 后续业务帧继续推进 `lastSequence`；
5. 空洞永久不可见。

因此"protobuf 能解析未知字段"只保证**不崩溃**，不保证**能正确重同步**。任何把"向前兼容"建立在解析器宽容度上的方案都是错的。

### 5.2 当前版本协商不足以识别 Gap 能力

- gRPC：`ProtocolRevision::check` 是 `client.major == self.major && client.minor <= self.minor`（`error.rs:132`），**拒绝更新的 minor**。
- WS：`revision.major == ProtocolRevision::CURRENT.major`（`session.rs:318`），**忽略 minor**。

两条入口规则不一致（AUD-15）。若把"支持 Gap"编码进 minor，WS 客户端会绕过门槛、gRPC 客户端却被拒——同一二进制两种行为。

**对任务书"是否应在 D-13 实现前先统一 AUD-15"的回答**：**不必阻塞，但必须在 D-13-D 落地前决定方向**。推荐的方向是"能力不进 minor"（§5.3），那样 AUD-15 就降级为独立的清理项，不与 Gap 耦合。

### 5.3 能力协商：显式声明，缺席即不支持

```proto
message Hello {
  // ... 既有 1-5 ...
  repeated string features = 6;   // 客户端声明，例如 "gap-frames"
}
message Welcome {
  // ... 既有 1-7 ...
  repeated string features = 8;              // 服务端回显其支持且双方共有的能力
  uint64 replayed_through = 9;               // §6.1
  bool history_complete = 10;                // §4.3.4
  uint64 first_available_sequence = 11;      // §4.3.4
}
```

规则：

- 服务端**只认自己实现的能力名**，未知能力名忽略。
- 客户端**必须**把 `Welcome.features` 里没有 `"gap-frames"` 解释为"服务端不会发 Gap"，并进入 `StreamState.unverified`。
- **缺席即不支持**，不依赖默认值、不依赖 minor。

### 5.4 兼容矩阵

| | 旧服务端（无 features） | 新服务端（有 features） |
| --- | --- | --- |
| **旧客户端** | 现状：静默丢（唯一既存行为） | `features` 不含 `gap-frames` → 旧客户端忽略未知字段继续跑；**首个 Gap 时服务端发 `GoingAway(SUBSCRIBER_OVERFLOW)` 并关闭**。客户端看到的是一次普通断线重连，不是静默漏数据 |
| **新客户端** | `Welcome.features` 为空 → `StreamState.unverified`，`ApplicationState.incomplete`；继续接收，但不声称状态完整 | 正常：`features` 含 `gap-frames`；Gap → `StreamState.incomplete` → `ApplicationState.incomplete` → 重连 |

**关键点**：`新服务端 + 旧客户端` 必须**主动断开**，不是礼貌性提示。旧客户端一定会把 Gap 吞掉（§5.1 的链），继续服务等于放任静默漏数据。

---

## 6. 问题四：重同步与无快照

### 6.1 一个被忽略的协议缺口：`replayed_through`

`Welcome` 只有 `replayed_from`（重放的第一帧），**没有"重放的最后一帧"**（`events.proto:180`）。而重放帧是在握手阶段逐条写出（`session.rs:395-401`），之后才进入主循环。

后果：

1. 客户端无法定义"重放结束、实时开始"的转换点；
2. 结合 P-6，客户端无法用序号去重（不知道该去重到哪）。

**修法**：`Welcome.replayed_through = 9`，取值 = 握手时快照的 `last_sequence`。客户端规则：

```text
在 StreamState.replay_pending 期间，丢弃 seq <= replayed_through 的实时帧（它们已在重放里）
一旦收到 seq > replayed_through → StreamState 迁移到 complete 或 incomplete
```

这一条**同时修掉 P-6**，因此 `replayed_through` 不是装饰字段，它承担去重与切换两个职责。

### 6.2 无快照时不得声称"已恢复"

当前 Proto **不存在**任何快照同步 RPC（`system.proto` 只有 6 个一元/流式健康类方法）。因此：

- 客户端可以知道"流完整/不完整"，但**无法**从"流不完整"恢复出完整业务状态；
- 不得把"重连成功 + 后续事件连续"表述为"状态已恢复"；
- `ApplicationState.awaiting_snapshot` 是**终态**，不是过渡态。

### 6.3 三维客户端状态机

六态机的问题是它用单一枚举表达三件正交的事，于是必然出现 `resync_required → live` 这类语义矛盾的迁移。改为三个正交维度：

```text
TransportState      : disconnected | connecting | connected
StreamState         : replay_pending | complete | incomplete | unverified
ApplicationState    : complete | incomplete | awaiting_snapshot
```

**不变量**：

- `ApplicationState.complete ⇒ StreamState.complete`（流不完整时状态不可能完整）
- `TransportState != connected ⇒ StreamState != complete`（连接断了就无从谈完整）

**迁移表**：

| 触发 | Transport | Stream | Application |
| --- | --- | --- | --- |
| 发起连接 | `connecting` | `replay_pending` | 保持（不清空旧状态） |
| 连接建立 | `connected` | `replay_pending` | 保持 |
| `Welcome` 且 `resync_required` | `connected` | `incomplete` | `incomplete` |
| `Welcome` 且 `history_complete=false` | `connected` | `incomplete` | `incomplete` |
| `Welcome` 无 `features`（旧服务端） | `connected` | `unverified` | `incomplete` |
| 收到 `seq > replayed_through` 且此前 `history_complete=true` 且无 Gap | `connected` | `complete` | 保持 |
| 收到 `seq > replayed_through` 且此前 `history_complete=false` | `connected` | `incomplete` | `incomplete` |
| 收到 `Gap` | `connected` | `incomplete` | `incomplete` |
| Epoch 变化 | `connected` | `replay_pending` | `incomplete` |
| 断开 | `disconnected` | `replay_pending`（下次连接重启判定） | `incomplete` |
| 需要快照 | — | — | `awaiting_snapshot` |

**死循环的排除**：`resume_after == 0 ⇒ 永不 resync_required`（§4.3.1）。客户端清零重连后必然得到 `Fresh`/`UpToDate`，因此 `resync_required` 不可能连续触发第二次。

### 6.4 重连期间再次 Lagged

- 若发生在 **pump**：写入 Gap（§7.1），Journal 记录真实缺口；客户端下次重连拿到 `history_complete=false` 或直接看到 Gap。
- 若发生在 **session 的总线**（`session.rs:212`）：该连接已被 `GoingAway` 终止，不存在"间隙中再 Lagged"的持续状态——下一轮重连是干净的新会话。
- 若发生在**客户端重连过程中**（新连接刚建立又 Lagged）：同上，会话终止，客户端退避重试。不会进入 `resync_required` 抖动，因为 `GoingAway` 不走重同步路径。

### 6.5 避免旧事件覆盖新状态 / 避免重复应用

- **防覆盖**：`resume_after` 只在**前向**推进（`advanceTo` 只增大）；Epoch 变化时**先清零再比较**（`pushChannel.ts:358-368` 已实现）。
- **防重复**：由 `replayed_through` 去重（§6.1）解决 P-6。这是目前**唯一**能同时解决"重复"与"不知道重放边界"的办法。
- **防乱序**：方案 D 消除 P-5；未采用 D 时必须加连接内发送屏障。

---

## 7. Gap 写入后的实时投递闭环

### 7.1 路径 A：pump 的 EventBus `Lagged`

现状（`pump.rs:41-55`）：`Lagged` 分支只 `warn!`，**不产生任何帧**。

要闭环，只需在该分支内复用既有路径：

```text
pump 检测 Lagged(skipped)
  → journal.push(GapFrame { after_sequence: <当前 last_sequence>, lost_count: skipped })
  → frames.publish(该 Gap 帧)          // 与普通事件完全相同的两行
  → 各会话的 bus.recv() 收到           // session.rs:202
  → message_in / is_control 放行        // §3.3
  → 会话发送                            // session.rs:208
```

**关键：不需要任何新机制。** `record_and_publish`（`pump.rs:65-76`）已经是"push 再 publish"；Gap 只是换一个 `body`。

### 7.2 路径 B：session 自身的 FrameBus `Lagged`

现状（`session.rs:212-231`）：发 `GoingAway(SUBSCRIBER_OVERFLOW)` 并终止会话。**已实现，不需要改。**

### 7.3 两条路径不得合并

| 维度 | 路径 A（pump 丢） | 路径 B（会话丢） |
| --- | --- | --- |
| 谁落后 | 单写者相对 EventBus | 单个连接相对 FrameBus |
| 影响范围 | **全局**：所有现在与未来的客户端 | 仅该连接 |
| Journal 是否受损 | **是**（永久缺口） | 否（条目齐全） |
| 重连能否修复 | **否**（缺口已入环且不可回溯） | **能**（重放该连接的缺口区间） |
| 正确响应 | 写 Gap + 让客户端进入 `incomplete` | 断开 + 让客户端重连重放 |

因此**不能**把二者统一为 `SUBSCRIBER_OVERFLOW`：路径 A 的重连**不会**让客户端变完整，路径 B 会。若合并，客户端在路径 A 的情形下会反复重连并误以为每次都修好了。

### 7.4 完整时序（每个箭头都要有真实机制或明确标注待实现）

```text
EventBus
   ↓  [既有] broadcast::channel，容量由应用配置
pump 检测 Lagged
   ↓  [既有] pump.rs:44 分支
Gap 创建
   ↓  [待实现] 新代码，仅构造 body
Journal 原子写入
   ↓  [既有] journal.push（持锁，序号与入环同一步）
实时会话通知
   ↓  [既有] frames.publish → broadcast
会话读取 Gap
   ↓  [既有] session.rs:202 bus.recv()
能力协商检查
   ↓  [待实现] features 判定
发送 Gap 或 GoingAway
   ↓  [既有] session.rs:208 / send_going_away
客户端识别
   ↓  [待实现] pushChannel.ts 新增 case
停止增量应用
   ↓  [待实现] 清空在途缓冲
触发重同步
   ↓  [待实现] mustResync("gap-frame")
```

**"写入 Journal"不等于"在线客户端已收到"。** 二者之间隔着 `publish` 与 `bus.recv`，任一环节失败（`publish` 无订阅者、会话 `Lagged`）都会让"已记录但未通知"成立。这不是缺陷——重连时仍能从 Journal 拿到 Gap——但设计文档不得把二者等同。

### 7.5 单写者与原子性

- **谁检测**：pump 任务，唯一。
- **谁创建**：pump，在同一次 `select!` 迭代内同步创建。
- **谁分配序号**：`journal.push`，与入环同一步（`hub.rs:109-116`）。
- **排序**：pump 是单任务顺序循环（`pump.rs:39-61`），Gap 与其后事件的序号关系由程序顺序保证。
- **多个 `Lagged`**：各写一条，**不合并**。合并会丢失"丢失发生在不同时刻"的信息，且合并逻辑本身需要额外状态。
- **禁止第二个写入者**：`SharedJournal` 的 `Mutex` 保证单次调用原子，但**不保证跨调用的顺序**——这正是 P-5 的成因。除 pump 外，任何地方都不得调用 `push`。

---

## 8. D-30 客户端处理设计

### 8.1 现状（confirmed）

- `pushChannel.ts:375`：`resyncRequired` 只被拼进一行日志。
- `pushChannel.ts:358-367`：清缓存逻辑只在 **epoch 变化**时触发。
- 因此服务端判定"必须重同步"时，客户端**继续沿用旧 `lastSequence` 应用增量**。

### 8.2 统一契约

单一入口：

```text
mustResync(cause, detail)
  cause ∈ { epoch-changed | gap-frame | resync-required | history-incomplete }

  R-1 冻结当前位置到 frozenPosition（用于诊断，不用于恢复）
  R-2 清空在途缓冲与解码队列
  R-3 通知上层 onResync(cause) —— 不得只写日志
  R-4 三维状态：Stream = replay_pending, Application = incomplete
  R-5 关闭连接，以 resume_after = 0、epoch = "" 重连
```

三类原因只影响 `detail`，不影响五步。`resume_after = 0` 保证重连后不会二次触发（§4.3.1）。

### 8.3 Gap 与 `resync_required` 的差异

| 维度 | `Welcome.resync_required` | `Gap` 帧 |
| --- | --- | --- |
| 何时到达 | 握手时 | 流中任意时刻 |
| 信息量 | 只有布尔 | 有 `after_sequence` / `lost_count` / `reason` |
| 客户端动作 | 同 `mustResync` | 同 `mustResync`，但保留 `after_sequence` / `lost_count` 供诊断 |
| 是否可忽略 | 否 | 否 |

两者走**同一契约**，只有 `cause` 不同。这满足"两条触发路径使用一致的恢复契约"的要求。

---

## 9. 测试矩阵（24 项，全部待实现）

> 下列**没有一项**已执行。分类列：`E` 已有覆盖 / `M` 需修改 / `N` 新增 / `U` 当前无法验证。

| # | 场景 | 前置 / 操作 | Journal 状态 | 预期 replay | 三态 | 失败断言 | 类 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Fresh + 无淘汰无 Gap | 空环，`resume=0` | `[1..3]` | `Messages` 全部 | S=complete A=complete | `resync_required` 为真即失败 | E |
| 2 | Fresh + 普通淘汰 | 容量 3，推 5 条，`resume=0` | `[3,4,5]`, `evicted=2` | `Messages[3,4,5]` | S=incomplete A=incomplete | `history_complete` 为真即失败 | **N** |
| 3 | Fresh + Gap 存在 | 推 2 条，Lagged，`resume=0` | `[1,Gap2,...]` | `Messages` 含 Gap | S=incomplete | 重放缺 Gap 即失败 | N |
| 4 | Fresh + Gap 已淘汰 | Gap 入环后被挤出 | `evicted>=Gap.seq` | `Unavailable` | S=incomplete | 返回 `Messages` 即失败 | N |
| 5 | 普通淘汰 + Gap 同时 | 容量 3，Gap + 5 条 | `evicted` 越过 Gap | `Unavailable` | S=incomplete | `history_complete` 为真即失败 | N |
| 6 | Epoch 变化 | 正确 `resume` + 错 epoch | 任意 | `Unavailable` | S=incomplete | 返回 `UpToDate` 即失败 | E |
| 7 | 控制帧不得越过更小的业务序号 | 总线里挂一条未取事件，同时让会话处理 `Ping` | `[1,2]` | §4.4 时间线 5 | S=complete | 客户端 `lastSequence` 前进到控制帧序号、从而跳过未送达事件即失败（P-5） | **N** |
| 8 | 多连接并发 reserve | 3 连接同时 Ping | 计数递增 | — | — | 序号重复或回退即失败 | E |
| 9 | 多连接并发 push | pump 单写者 | 无重复条目 | — | — | 两条目同号即失败 | E |
| 10 | Gap 写入后实时通知 | 在线会话 + Lagged | 含 Gap | 会话收到 Gap | S=incomplete | 在线会话收不到即失败 | **N** |
| 11 | 通知丢失后恢复 | 会话在 publish 与 recv 间 Lagged | 含 Gap | 重连重放含 Gap | S=incomplete | 重放缺 Gap 即失败 | N |
| 12 | 重放到实时的原子切换 | 握手期间持续 publish | — | 无重复、无漏 | S=complete | 同一 seq 出现两次即失败 | **N** |
| 13 | 两次 Lagged 中间有事件 | 见时间线 2 | 两条 Gap | `Messages` 含两条 | S=incomplete | `after_sequence` 用 `+1` 推导即失败 | N |
| 14 | Gap 被频道过滤的防护 | 只订阅 `LOG` | 含 Gap | 仍收到 Gap | S=incomplete | 被过滤即失败 | **N** |
| 15 | 旧客户端不支持 | `features` 不含 | 含 Gap | 连接被关 | — | 静默继续即失败 | N |
| 16 | 新客户端支持 | `features` 含 | 含 Gap | 收到 Gap | S=incomplete | 未迁移即失败 | N |
| 17 | `Welcome.resync_required` | 不可续传位置 | — | `Unavailable` | A=incomplete | 仅记日志即失败 | N |
| 18 | 重连期间再次 Lagged | 连续两次超限 | — | — | 不抖动 | 进入死循环即失败 | N |
| 19 | 无 Snapshot 时的完整性 | 全新客户端 | 有历史 | `Messages` | A=`awaiting_snapshot` | 声称 complete 即失败 | N |
| 20 | 重复 Gap 幂等 | 同一 Gap 送两次 | — | — | 状态不重复下降 | 重复触发 `onResync` 即失败 | N |
| 21 | Gap 与普通消息同时淘汰 | 容量边界 | 混合淘汰 | `Unavailable` | S=incomplete | 水位不回退 | N |
| 22 | `Welcome` 不占序号（方案 D） | 握手后空环 | `[]` | `UpToDate` | — | `last_sequence` 被 Welcome 推进即失败 | **M** |
| 23 | 控制帧不导致他人误判 | 两连接，A 静默，B 连发 Ping | A 位置不变 | — | — | A 被判 `Unavailable` 即失败 | N |
| 24 | Windows/Linux 子进程与总线行为 | CI 双平台 | — | — | — | 任一平台超时即失败 | **U**（当前 CI 无 Linux） |

分类统计（24 项）：`E` 已有覆盖 **4**（#1、#6、#8、#9）、`M` 需修改 **1**（#22）、`N` 新增 **18**、`U` 当前无法验证 **1**（#24）。


---

## 10. 任务依赖

```text
D-13-A (Proto + 数据模型 + 判定语义)
  ├─ D-13-B (pump：Lagged 检测 + Gap 写入 + publish)
  ├─ D-13-C (replay_after：Fresh 豁免 + history_complete + first_available)
  ├─ D-13-D (频道过滤 is_control + features 能力协商 + 不支持则断开)
  └─ D-13-E (【新拆】根除 reserve()：控制帧 sequence=0)   ← 方案 D 获批后才有此项

D-30-A (Welcome.resync_required → mustResync)           ← 可并行
D-30-B (Gap 帧处理)                                      ← 依赖 D-13-A
D-30-C (三维状态机 + replayed_through 去重)              ← 依赖 D-30-A + D-30-B

D-28 (Linux CI 最小覆盖)                                 ← 可并行，或至少在 #24 前完成
Snapshot-RPC (独立立项)                                  ← 依赖 D-13 全部
```

**必须先完成设计的**：D-13-A（它定义所有字段语义）。本轮本文即为该设计。
**必须先完成测试的**：#2/#4/#5/#14/#22 是 D-13-A/C/D 的准入测试，须先红后绿。
**属于 M3**：D-13-A/B/C/D、D-30-A/B/C、D-28。
**必须留到 M4 或独立阶段**：Snapshot-RPC（依赖领域模型，M3 没有交易域类型）。
**D-13-E 的定位**：它是**方案 D 的落地项**，在 D 获批前不存在。若 D 被拒，改为"连接内发送顺序屏障 + `gap_watermark`"，工作量更大。

---

## 11. 快照 RPC：独立立项建议

建议**独立立项**，不塞进 D-13。理由：

1. 快照需要"某一序号处的业务状态投影"，而 `engine` 现在**零交易域类型**（`MarketTick.source`、`ComponentHealth.component` 都是自由字符串）。做快照等于先把领域模型定下来，那是 M4 的事。
2. 快照的失败模式与 Gap 完全不同（一致性与原子性 vs 可见性），混在一个任务里会让验收标准互相稀释。
3. 在它存在之前，`ApplicationState.awaiting_snapshot` 必须是**诚实的终态**。

---

## 12. 风险与待裁决

### 12.1 待人工裁决（必须先决定）

| # | 事项 | 选项 | 影响 |
| --- | --- | --- | --- |
| **J-1** | 是否采用方案 D（根除 `reserve()`） | 采纳 / 拒绝 | 采纳则设计大幅简化；拒绝则必须新增发送屏障与 `gap_watermark` |
| **J-2** | `Welcome.sequence` 由正整数变 0 属对外行为变更 | 接受 / 需要 ADR | 影响所有未来客户端 |
| **J-3** | "新服务端 + 旧客户端"是否主动断开 | 断开 / 仅警告 | 断开更安全，但会切断未知第三方消费者 |
| **J-4** | AUD-15 是否与 D-13 合并处理 | 合并 / 独立 | 建议独立（能力不进 minor） |
| **J-5** | `history_complete` 只表达"保留残缺"是否符合预期 | 是 / 否 | 若要求它也表达记录缺失，则需引入 `gap_watermark` 作为第二真相源 |

### 12.2 技术风险

1. **方案 D 的测试影响未经运行验证**（禁止改测试）。§4.5.4 的推断是纸面的，实施时必须逐条核。
2. **P-5 的可达性未复现**。机制上无屏障，但没有构造出触发用例。若实施 D 前仍无法复现，不能据此声称"当前生产中正在丢帧"。
3. **本文全部为推演**。§9 的 24 项一项未跑，所有 `replay_after` 输出都是手算。
4. **AUD-15 的后果未验证**：WS 忽略 minor 是代码事实，但"某个具体 minor 升级会产生什么错误行为"没有构造出来。
5. **`gap_watermark` 的删除依赖 D 被采纳**。若 D 被拒而文档仍按 D 写，实现者会漏掉必需的水位。
6. **场景 6 的 v1.0 论断已被本轮自我更正**（§4.3.5 注），说明"Gap 是否入环"这一前提对结论影响极大——任何复述本文结论的人都必须同时复述该前提。

---

## 13. 证据标签

| 标签 | 含义 |
| --- | --- |
| `confirmed` | 已由当前代码或测试直接证实，附文件与行号 |
| `documentation-only` | 纯文档一致性问题 |
| `suspected` | 存在合理怀疑，缺少完整证据 |
| `design recommendation` | 设计建议，尚未实现 |
| `insufficient evidence` | 现有材料无法判断 |

本文中所有 `confirmed` 均给出路径与行号；所有 `design recommendation` 均未实现；`§9` 全部用例均未执行。

---

## 附：本轮相对 v1.0 的自我更正清单

1. `reserve()` 调用点 8 → **7**（§1.2）。
2. 删除"Gap 后无新事件会误判 `UpToDate`"的论断——该论断只在 Gap **不入环**时成立；Gap 入环后 `Retention`/`Messages` 已覆盖（§4.3.5 注）。
3. `gap_watermark` 由核心降为"D 被拒时的补偿"（§4.5.3）。
4. 六态机改为三维状态（§6.3）。
5. 新增 P-5、P-6、AUD-18、AUD-19、AUD-20。
