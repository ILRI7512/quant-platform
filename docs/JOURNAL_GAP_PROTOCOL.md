# Journal Gap Protocol（事件流缺口协议）

- **状态**：**已批准**（2026-12-09，第五轮裁决 J-1…J-5）— 本文是实施依据（v3.1）
- **基线提交**：`0b8169a`（设计基线）；`bea58fe`（第五轮定稿）
- **关联 ADR**：[`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md)（方案 D，**Accepted**）
- **关联问题**：D-13、D-30、AUD-12、AUD-15、AUD-16、AUD-17、AUD-18、AUD-19、AUD-20、AUD-21
- **实施检查清单**：[`M3_4_PRECONDITIONS.md`](M3_4_PRECONDITIONS.md)
- **实施状态（2026-12-11，B-4）**：**D-13-A、D-13-B 与 D-13-C/D/E 均已落地**（B-4，commit `ccb2391`，CI Run `48710358822` 四 Job success）——§4 序号模型、§4.3.1 Fresh 短路、§5 `ReplayComplete`、§5.4 订阅后置、§6 恢复边界、§6.1 R-01、§7 `resume_scope`、§8 桥接快照，以及 **§9 `Gap`**（pump `Lagged` 写正号 Gap、Gap 不受频道过滤、`Hello/Welcome.features` 能力协商、单一 `is_control` 分类）均已实现并有测试；§10 的 G-01…G-06、K-01…K-02 全绿。协议变更对外统一记入 [`CHANGELOG.md`](../CHANGELOG.md)。
- **本文性质**：规范。每一条结论带证据标签（§12）。**"实施状态"一行是唯一会随实施推进而更新的地方；正文仍按设计时点陈述。**

---

## 0. 本轮做了什么

第四轮（v2.0）找到了根因并推荐"删掉 `reserve()`"，但没有把代价说完整，也留下一个真实缺口：重放最后一帧之后若没有新的实时事件，客户端无法判断重放已经结束。本轮把三件事补齐：

1. **方案 D 升格为独立 ADR**（[ADR-0016](adr/0016-journal-sequence-model.md)），因为它是一次**线上可见的行为变更**，不是内部重构——`Welcome.sequence` 从正整数变 0。
2. **新增 `ReplayComplete`** 控制帧，把"重放结束"从一个可推断的副作用变成一个显式信号（§5）。这同时修掉 AUD-19（重复投递）。
3. **统一序号模型**（§4），逐个字段定义，并回答"`resume_after = N` 到底证明了什么"——答案是：**当前客户端证明不了**，这是本轮最重要的一条诚实结论。

### 0.1 v3.0 相对 v2.0 的变更

| # | v2.0 | v3.0 | 原因 |
| --- | --- | --- | --- |
| 1 | 用 `Welcome.replayed_through` 划重放边界 | **撤回该字段**，改用 `ReplayComplete.through` | 重放为空或重放末尾恰好是最后一帧时，客户端没有可推断的终止点；数值边界不等于终止信号 |
| 2 | `resume_after` 被视为"已处理" | 明确定义为"已**应用**"，并标记当前客户端**不满足** | `pushChannel.ts:396-402` 在 `onEvent` **之前**调 `advanceTo`，证明的是"收到" |
| 3 | 测试矩阵 24 项 | **34 项**，每项带 7 个属性 | 新增 ReplayComplete、客户端位置推进、多连接隔离 |
| 4 | 方案 D 是建议 | 方案 D 有独立 ADR，状态 Proposed | 需要可裁决的载体 |
| 5 | — | 新增 AUD-21（`Welcome.sequence` 语义矛盾） | 本轮读码发现 |

### 0.2 v3.1 相对 v3.0 的变更（批准后落实）

| # | v3.0 | v3.1 | 依据 |
| --- | --- | --- | --- |
| 1 | 状态"待批准" | **已批准**，ADR-0016 Accepted | J-1 |
| 2 | 旧客户端断开用 `SUBSCRIBER_OVERFLOW` | 改用 `CLOSE_REASON_PROTOCOL_ERROR`（既有枚举 `events.proto:48`，无需改 Proto） | J-4 |
| 3 | 兼容性只讲到"能解析≠能理解" | 新增 §9.7 sequence=0 兼容规范、§9.8 旧客户端断开处理细则 | J-2、J-4 |
| 4 | 重放边界只给了发送位置 | 新增 §5.6 六问逐答（含一个**新发现的竞态**：重放期间的广播溢出） | J-3 |
| 5 | `resume_after` 语义标为"待实现" | 新增 §6.7 D-30-A 的完整修复方案与验收标准 | J-5 |
| 6 | §14 五个待裁决项 | 全部**已裁决**，保留作决策记录 | J-1…J-5 |

---

## 1. 现状（`0b8169a` 实测，全部 confirmed）

### 1.1 一个计数器，两个写操作

| 方法 | 行 | 推进计数器 | 入环 | 广播 |
| --- | --- | --- | --- | --- |
| `push()` | `hub.rs:106-127` | 是 | 是 | 由调用方 |
| `reserve()` | `hub.rs:134-138` | 是 | **否** | **否** |

`reserve()` 的七个生产调用点（`session.rs:359/384/425/443/458/481/606`）全部是连接私有帧。它自己的注释（`hub.rs:129-133`）承认了这件事，但保留了"取号"这一步。

### 1.2 六条性质（沿用 v2.0，编号不变）

| 编号 | 性质 | 标签 |
| --- | --- | --- |
| P-1 | 一个计数器被 `push()` 与 `reserve()` 共享 | confirmed |
| P-2 | 环内序号是稀疏子序列 | confirmed |
| P-3 | 序号连续性不能作为"记录完整"的信号 | confirmed |
| P-4 | 被 pump 丢弃的事件不消耗序号，在计数器上完全无痕 | confirmed（`pump.rs:44-49`） |
| P-5 | 同一连接内，控制帧可能先于序号更小的业务帧送达 | confirmed（机制）/ suspected（可达性） |
| P-6 | 握手窗口内发布的帧会被投递两次 | confirmed |

### 1.3 三个新发现（第四轮已登记，本轮补充证据）

**AUD-18（S1）活锁**：`session.rs:327` 对所有客户端调用 `replay_after`；`hub.rs:223` 的 `resume_after < evicted_before` 在 `resume_after == 0` 且 `evicted_before > 0` 时恒真 → `resync_required = true`。清零重连后再得同样答复。

**AUD-19（S2）重复投递**：`session.rs:106` 先 `subscribe()`，`:131` 才快照 `replay_after`。

**AUD-20（S2）位置越界**：`reserve()` 不 publish，`session.rs:148` 的 `select!` 让控制帧可越过更小序号的业务帧。

### 1.4 本轮新增 AUD-21（confirmed）：`Welcome.sequence` 的语义矛盾

`ServerMessage.sequence` 的字段注释（`events.proto:76-77`）写着：

> Stream position, 1-based and strictly increasing per connection stream. Reconnecting clients send the last value they processed in `Hello.resume_after`.

但 `Welcome.sequence` 是一个**每连接**分配的值（`session.rs:359` 调 `reserve()`），而 `Hello.resume_after` 是拿去和**全局** Journal 比较的（`hub.rs:223-232`）。这两个空间不是一回事：`Welcome` 的号只在这一条连接上递增，别人的 `Pong` 也吃同一个计数器。因此把 `Welcome.sequence` 当作 `resume_after` 回传，在语义上等于"用一个连接私有的偏移去索引一个全局数组"。

目前不出错，是因为 `replay_after` 用 `>` 而非 `==`，且环为空时 `UpToDate` 分支恰好吸收了这个值。这是**靠比较运算符的宽松性意外成立的正确性**，不是设计。方案 D 直接消除它（`Welcome.sequence = 0`，`advanceTo(0)` 是 no-op）。

---

## 2. 四个缺失语义（沿用）

| 编号 | 语义 | 现状 | 承载机制 |
| --- | --- | --- | --- |
| L-1 | 传输缺号（连接断了） | 可恢复 | `resume_after` + 重放 |
| L-2 | **记录缺失**（pump 丢事件） | **完全不可见** | **Gap 帧（待实现）** |
| L-3 | 保留缺失（入环但被淘汰） | 可检测 | `evicted_before` |
| L-4 | 序号空间变化（进程重启） | 可检测 | `epoch` |

---

## 3. Gap 与频道过滤（结论不变）

Gap 是传输控制消息，不属于任何业务频道。过滤规则：

```text
is_control(frame) := Welcome | Error | Pong | Ack | GoingAway | ReplayComplete

// 实时路径 session.rs:205
if is_control(frame) || granted.contains(channel_of(frame)) { send }

// 重放路径 session.rs:327
replay_after(resume_after, epoch, |m| is_control(m) || granted.contains(channel_of(m)))
```

**Gap 不在 `is_control` 里**——它是入环帧，按正常频道规则走，但 `message_channel(Gap)` 必须返回 `SYSTEM` 并且在 `granted` 里没有 `SYSTEM` 时**仍然放行**。原因见 §3.1。

### 3.1 Gap 必须无条件放行，但理由与其它控制帧不同

其它控制帧（`Pong`/`Ack`/`Error`/`GoingAway`/`ReplayComplete`/`Welcome`）是**连接私有**的，它们对这条连接永远有意义，所以 `is_control` 一票放行。Gap 不同：它是**广播**的、入环的、对所有客户端都成立的事实。它之所以也要无条件放行，是因为**它描述的是流本身的状态**，而任何一条订阅组合都必须知道自己的流有没有洞——一个只订 `LOG` 的客户端如果收不到 Gap，它就会把自己那部分日志当成连续的。

因此：

```text
Gap 的投递规则：无条件放行（不走 granted 判断），但走正常的重放/实时两条路径。
Gap 的频道归属：SYSTEM（仅供日志与诊断分类使用，不用于过滤决策）。
```

**实现约束**：`message_channel()` 必须仍然穷尽 `match`（新增变体强制编译期表态），但它的返回值**不再决定 Gap 是否投递**。这一点要写进代码注释，否则下一个改过滤器的人会把它"顺手"改成受 `granted` 约束。

### 3.2 顺序

- Gap 与后续事件：单写者保证，Gap 的序号小于其后事件（§8）。
- Gap 与重放批次：Gap 按自己的序号位置出现在重放序列里，不特殊插入。
- Gap 与同连接控制帧：方案 D 下控制帧无号，不存在顺序问题。

---

## 4. 统一序号模型

### 4.1 字段定义

| 字段 | 所在 | 定义 | 取值域 |
| --- | --- | --- | --- |
| `sequence` | `ServerMessage.sequence`（`events.proto:79`） | 帧在本 epoch Journal 中的位置。**正号只由 `EventJournal::push` 分配**；控制帧恒为 `0` | `0` 或 `[1, last_sequence]` 中的密集值 |
| `last_sequence` | 服务端 `hub.rs:61` | 本 epoch 已分配的最大序号。D 之后等于已记录帧数 | `>= 0` |
| `evicted_before` | 服务端 `hub.rs:69` | 因保留策略被丢弃的最大序号，单调不减。D 之后精确等于"最老可恢复位置 − 1" | `>= 0`，`<= last_sequence` |
| `first_available_sequence` | `Welcome`（新增，= 10） | 环内最老条目的序号，恒等于 `evicted_before + 1`。`first_available_sequence > last_sequence` 表示当前无任何历史 | `>= 1` |
| `resume_after` | `Hello.resume_after`（`events.proto:107`） | 客户端**已应用**的最后一个 Journal 位置 | `0` 或正整数 |
| `position_valid` | 服务端派生，不新增字段 | 客户端给的 `resume_after`/`epoch` 是否可用于续传 | 由 `Welcome.resync_required` 取反表达 |
| `history_complete` | `Welcome`（新增，= 11） | 本次返回的历史是否因**保留策略**残缺 | 布尔 |
| `through` | `ReplayComplete`（新增，= 14） | 重放快照覆盖到的最后序号 | `>= 0` |

字段编号规划（**本轮不修改 `.proto`**，仅供实现轮）：

| Message | 新字段 | 编号 | 备注 |
| --- | --- | --- | --- |
| `Hello` | `repeated string features` | 7 | `resume_scope` 已占用 6 |
| `Welcome` | `repeated string features` | 8 | 既有 1–7 |
| `Welcome` | `uint64 first_available_sequence` | 10 | 9 保留不用（避免与已撤回的 `replayed_through` 混淆） |
| `Welcome` | `bool history_complete` | 11 | |
| `ServerMessage.body` | `ReplayComplete replay_complete` | 14 | 14 为下一个空位；13 留给 `Gap` |
| `ServerMessage.body` | `Gap gap` | 13 | |
| `ReplayComplete` | `uint64 through` | 1 | 重放快照覆盖到的最后序号 |
| `ReplayComplete` | `uint32 replayed` | 2 | 本次重放的帧数 |
| `ReplayComplete` | `bool contains_gap` | 3 | 重放区间内是否含 Gap |
| `Gap` | `uint64 after_sequence` | 1 | 已记录的锚点，**不是**"第一个丢失帧的序号" |
| `Gap` | `uint64 lost_count` | 2 | 自锚点之后丢失的**事件**条数（不含控制帧） |

> **不连续编号是刻意的**：`replayed_through` 曾被规划为 9，本轮撤回。跳号而非复用，避免任何半更新的生成物把 9 误当成有效字段。

### 4.2 十个必须回答的问题

| # | 问题 | 回答 | 标签 |
| --- | --- | --- | --- |
| 1 | 正序号的唯一分配入口 | `EventJournal::push`（`hub.rs:106`）。它是**唯一**推进 `last_sequence` 的地方；`reserve()` 删除后无第二入口 | design recommendation（D） |
| 2 | push 与序号分配是否原子 | **是**。取号、构造帧、入环、淘汰在同一个 `&mut self` 中完成（`hub.rs:110-126`），`SharedJournal` 用 `Mutex` 串行化（`hub.rs:339`）。但"分配"与"送达某连接"**不**原子——这正是 P-5 | confirmed（原子性范围） |
| 3 | Gap 如何进入 Journal | 与普通事件完全相同的 `push()` 路径，在 pump 的 `Lagged` 分支内。见 §8 | design recommendation |
| 4 | 控制帧 `sequence = 0` 的适用范围 | `Welcome`、`Error`、`Pong`、`Ack`、`GoingAway`、`ReplayComplete`，以及**订阅时的即时 `Health` 快照**（`session.rs:458`）——它是连接私有的应答，不是广播事件 | design recommendation |
| 5 | 上述控制帧是否占用正序号 | **否**。全部 `0` | design recommendation |
| 6 | 不同客户端之间是否共享控制帧序号 | **不共享，因为不再有序号**。这是与现状最实质的差别：现状下 A 的 `Ping` 会让全局计数器前进，B 的流里出现空洞 | design recommendation |
| 7 | 客户端如何推进 `last_sequence` | 只在**消费方确认应用完成后**推进，且只前不后。见 §4.3——**当前客户端不满足** | design recommendation（约束待实现） |
| 8 | `resume_after` 的准确语义 | "我已应用到此位置"。不是"我收到了"、不是"服务端分配了"、不是"我尝过" | design recommendation |
| 9 | 淘汰后如何判断历史完整性 | `history_complete = (resume_after == 0 ? evicted_before == 0 : resume_after >= evicted_before)`。判为 `Unavailable` 时恒 `false` | design recommendation |
| 10 | Epoch 改变后的恢复行为 | 服务端 `Unavailable`；客户端清 `resume_after`、记 `hadPosition = true`、`ApplicationState.incomplete`、以 `resume_after = 0` 重连；**不得**因重连成功而转 `complete` | design recommendation |

### 4.3 `resume_after = N` 证明不了"已处理"——这是本轮的诚实结论

任务要求必须证明 `resume_after = N` 表示客户端**确实已经成功处理**到 N。核查现状：

```ts
// web/src/api/pushChannel.ts:396-402
case "event": {
  // Advancing on every frame — not just health — is what makes
  // resumption correct: the client must resume after the last frame it
  // actually consumed, whatever its type.
  this.advanceTo(decoded.sequence);
  this.options.onEvent?.(decoded.event);
  return;
}
```

`advanceTo` 在 `onEvent` **之前**调用。因此当前实现证明的是"**收到并即将派发**"，而不是"**已成功应用**"：

- `onEvent` 若同步抛错，位置已经推进；
- `onEvent` 若是异步且失败，位置早已推进；
- 多个事件并发应用时，位置反映的是最后一个**到达**的帧，不是最后一个**成功**的帧。

注释里写的 "actually consumed" 与代码顺序不符——这是一处**注释与实现不一致**，且实现偏向更弱的语义。

**结论**：`resume_after` 的强语义（已应用）**当前不成立**，必须作为**待实现的协议约束**，而不是已经满足的事实。修法：

```text
推进规则（待实现）：
  1. 解码得到帧，但**不**推进位置；
  2. 交给消费方；
  3. 消费方返回成功（同步）或 resolve（异步）后，才 advanceTo(sequence)；
  4. 失败则：不推进，切断连接，以旧位置重连——宁可从旧位置重复应用，也不要跳过未应用的帧。
```

代价是消费者必须具备幂等性（同一条日志被应用两次不应产生副作用）。这是一个**向上传导的契约**，必须写进客户端 API 文档，否则实现者会为了"性能"把 `advanceTo` 移回前面。

### 4.4 Fresh 与 `history_complete` 是两件事

| 概念 | 谁判定 | 回答的问题 | 误用的后果 |
| --- | --- | --- | --- |
| `position_valid` | 服务端 | 这个续传位置还能不能用？ | 当成"状态完整"会掩盖 L-2 |
| `history_complete` | 服务端 | 这次给你的历史是否因保留而残缺？ | 当成"业务状态完整"会越权 |
| `state_complete` | **仅客户端** | 我本地的业务状态可信吗？ | 服务端**不得**替客户端下结论 |

`resume_after == 0` 只说明"没有旧位置"，**不说明历史完整**。判定顺序：

```text
if resume_after == 0:                      → Fresh      （history_complete = evicted_before == 0）
elif epoch != current:                     → Unavailable
elif resume_after > last_sequence:         → Unavailable
elif resume_after < evicted_before:        → Unavailable
elif resume_after == last_sequence:        → UpToDate
else:                                      → Messages（sequence > resume_after）
```

`Fresh` 分支**必须**在淘汰判定之前，否则就是 AUD-18 的活锁。

---

## 5. ReplayComplete

### 5.1 为什么需要它

第四轮的方案是"客户端在 `sequence > replayed_through` 时认为重放结束"。这在**有后续实时事件**时成立，在以下三种情况下不成立：

1. 重放结束后没有任何新事件——客户端永远等不到"更大的序号"；
2. 重放为空（`resume_after == last_sequence`）——连边界值都等于当前位置；
3. 重放的最后一帧刚好是 `last_sequence`——同上。

一个"等待下一个事件"的终止条件是**无法终止的终止条件**。因此必须有显式信号。

### 5.2 定义

| 属性 | 定义 |
| --- | --- |
| 是否连接私有控制帧 | **是**。不入环、不广播、不参与重放 |
| `sequence` | **`0`**（方案 D 下所有控制帧均为 0） |
| 字段 | `through`（uint64，= 本连接重放快照的 `last_sequence`）、`replayed`（uint32，本次重放帧数）、`contains_gap`（bool，重放区间内是否含 Gap） |
| `through` 的准确语义 | "重放已经覆盖到 Journal 序号 `through` 为止"。**不是**"你的状态完整性到此为止"，也**不是**"`through` 之前的帧你都收到了"——它只描述服务端发到哪里 |
| 发送时机 | 在 `handshake()` 内，**所有重放帧写完之后、进入实时循环之前**，且每条连接**恰好一次** |
| 与 `Welcome` 的关系 | `Welcome` 先行（携带 `epoch`、`channels`、`history_complete`、`first_available_sequence`），随后重放帧，最后 `ReplayComplete`。`Welcome` **不**携带重放边界（撤回 `replayed_through`） |
| 与实时事件的顺序 | 见 §5.4：本条连接在 `ReplayComplete` 写出之前**不得**进入实时循环 |
| 重放为空 | **仍然发送**，`through = last_sequence`、`replayed = 0`。客户端逻辑因此只有一条 |
| 重放中出现 Gap | Gap 是普通帧，按位置出现在重放里；`contains_gap = true`；`ReplayComplete` 照常发送 |
| 断线发生在 `ReplayComplete` 之前 | 客户端停在 `replay_pending`，`resume_after` 未变，重连后**重放同一区间**——幂等 |
| 旧客户端如何兼容 | 未知 oneof 分支 → `frames.ts` 的 `default` → `ignore`（`frames.ts:216-217`）→ 无需处理，不影响既有行为 |

### 5.3 为什么撤回 `Welcome.replayed_through`

`ReplayComplete` 与它携带同一份信息（重放边界）。保留两个来源会引入一个必须永远保持一致的第二真值，而它换来的收益为零：在 `Welcome` 与 `ReplayComplete` 之间**不可能有任何帧上线**（会话此时还没进实时循环），所以客户端无法利用"提前知道边界"去做任何去重或进度判断。

唯一可能的用途是 UI 进度条。为此付出的代价是一个必须与 `ReplayComplete` 永远相等的字段——正是 §10 明令禁止的那类不一致（"Gap 写入 Journal 但没有实时投递路径"同族）。所以撤回，字段编号 9 **不复用**。

### 5.4 发送边界的硬约束

```rust
// handshake() 内的顺序（伪代码，未实现）
welcome = build_welcome(...)            // sequence = 0
send(socket, welcome).await?;
for frame in replay_after(...) {        // 已带正序号
    send(socket, frame).await?;
}
send(socket, replay_complete(            // sequence = 0
    through = snapshot_last_sequence,
    replayed = replay_count,
    contains_gap = replay_contains_gap,
)).await?;
// —— 只有到这里，调用方才可以进入实时循环
```

**约束**：`run_session` 必须等到 `handshake()` 返回后才进入 `select!`。现状已经是这样（`session.rs:131` 之后才进循环），因此这条约束**已满足**，但必须显式记录——若将来有人把重放改成"后台任务边发边进循环"，`ReplayComplete` 的边界就会被实时帧穿插，信号失去意义。

### 5.5 四条时序

#### 时序 1：有历史，重放成功

| 步 | 服务端动作 | 线上帧 | 客户端 Transport | Stream | Application |
| --- | --- | --- | --- | --- | --- |
| 1 | 接受连接 | — | connecting | replay_pending | incomplete（沿用旧值） |
| 2 | 建 Welcome（`history_complete=true`） | `Welcome(seq 0)` | connected | replay_pending | incomplete |
| 3 | 写重放帧 `[11..14]` | `Event(11..14)` | connected | replay_pending | incomplete |
| 4 | 写 ReplayComplete | `ReplayComplete(through=14)` | connected | **complete** | incomplete → **complete** |
| 5 | 进入实时循环 | — | connected | complete | complete |

第 4 步是唯一的状态跃迁点。第 5 步之后没有新事件也不影响——这正是要修的那个缺口。

#### 时序 2：没有历史

| 步 | 服务端动作 | 线上帧 | Stream | Application |
| --- | --- | --- | --- | --- |
| 1 | `resume_after == last_sequence` → `UpToDate` | `Welcome(seq 0, history_complete=true)` | replay_pending | incomplete |
| 2 | 无重放帧 | — | replay_pending | incomplete |
| 3 | 写 ReplayComplete | `ReplayComplete(through=14, replayed=0)` | **complete** | **complete** |

**这是 v2.0 的致命用例**：按"等 `sequence > replayed_through`"的规则，客户端永远停在 `replay_pending`。显式信号是唯一解。

#### 时序 3：重放期间发生实时事件

"期间"在这里必须精确定义：**线上不可能有帧穿插**（§5.4）。真实情形是**事件在握手期间被 `pump` 发布**，于是：

| 步 | 事件 | 是否在重放快照内 | 客户端行为 |
| --- | --- | --- | --- |
| a | 在 `subscribe()` 之前发布 | 在 | 重放一次，正常 |
| b | 在 `subscribe()` 与快照之间发布（AUD-19 的窗口） | **在**（既在环形缓冲，也在该会话的 broadcast 队列） | 重放里收到一次；`ReplayComplete` 之后又从总线收到一次 → **客户端必须丢弃 `sequence <= through` 的帧** |
| c | 在快照之后发布 | 不在 | `ReplayComplete` 之后按正常实时投递，序号 `> through` |

第 b 步是 AUD-19 的修法：`through` 给了客户端一个明确的去重上界，而这个上界**与"重放结束"是同一个信号**。v2.0 用 `Welcome.replayed_through` 也能做到，但那个值在时序 2 里没有终止能力；`ReplayComplete` 一个信号同时承担两件事，因此更少。

#### 时序 4：重放期间出现 Gap 或连接中断

**情形 A：重放快照内含 Gap。**

| 步 | 服务端动作 | 线上帧 | Stream | Application |
| --- | --- | --- | --- | --- |
| 1 | 快照含 `[Gap(12), Event(13)]` | `Welcome` | replay_pending | incomplete |
| 2 | 写 Gap | `Gap(12, after=11, lost=7)` | replay_pending | incomplete |
| 3 | 写 Event | `Event(13)` | replay_pending | incomplete |
| 4 | 写 ReplayComplete | `ReplayComplete(through=13, contains_gap=true)` | **incomplete** | **incomplete** |
| 5 | 即使此后流完全连续 | — | incomplete | incomplete + `awaiting_snapshot` |

第 4 步**不得**转 `complete`：`contains_gap` 说明这段历史有洞，重放"成功结束"不等于"历史完整"。这一点是 §6 不变量的直接应用。

**情形 B：`ReplayComplete` 写出前连接中断。**

| 步 | 事件 | Stream | `resume_after` |
| --- | --- | --- | --- |
| 1 | 已收到 `Welcome`、重放到第 3 帧 | replay_pending | 仍是握手前的旧值（客户端只在应用后推进） |
| 2 | socket 断开 | disconnected | 旧值 |
| 3 | 重连 | replay_pending | 同一旧值 → **重放同一区间** |

幂等性来自两个事实：位置只随已应用的帧前进；重放是确定性快照。**若客户端在收到 ReplayComplete 之前就推进位置（❌），重连会跳帧**——这正是 §4.3 那条约束不能打折的原因。

### 5.6 重放边界六问（J-3 逐答）

| # | 问题 | 结论 | 证据 |
| --- | --- | --- | --- |
| 1 | 是否严格位于全部历史重放帧之后 | **是**，构造保证 | `session.rs:131` 的 `handshake()` 顺序写完重放帧后才返回；`ReplayComplete` 是该函数最后一个写操作 |
| 2 | 是否严格位于实时事件循环之前 | **是** | `session.rs:148` 的 `select!` 只在 `handshake()` 返回后进入；握手期间不 poll `frames` |
| 3 | 空重放是否发送 | **是**，无条件发送 | §5.4；`replayed=0` 是合法值，不是"省略"的理由 |
| 4 | 最后一条历史帧恰为当前最后一帧时能否正确终止 | **能** | 终止不依赖"还有更大的序号"，只依赖这一帧本身。这正是撤回 `replayed_through` 的直接原因（§5.3） |
| 5 | `contains_gap` 与 `history_complete` 是否歧义 | **不歧义**，但组合语义必须写死 | 见下表 |
| 6 | 重放期间发生新事件是否存在竞态 | **存在两个**，一个是已知的、一个是本轮新发现 | 见下方"竞态 A / 竞态 B" |

#### 5.6.1 `contains_gap` × `history_complete`

| `history_complete` | `contains_gap` | 唯一合法结论 | 理由 |
| --- | --- | --- | --- |
| `true` | `false` | 可转 `complete` | 区间完整且无洞 |
| `true` | `true` | **`incomplete`** | 区间完整，但区间内有已知洞 |
| `false` | `true` | **`incomplete`** | 既有保留缺失又有洞 |
| `false` | `false` | **`incomplete`** | 保留缺失本身就是不完整 |

**判定是合取，不是析取**：`complete ⟺ history_complete && !contains_gap && 本次重放未收到 Gap`。

`contains_gap` 在这里是**刻意的冗余**：客户端已经收到 `Gap` 帧了，理论上可以自己记住。保留它是因为它把"这段历史有没有洞"变成**单帧可读的事实**，而不是要求客户端跨越 N 帧维持状态。对从检查点恢复的客户端尤其重要——它可能没有重放全部帧。

#### 5.6.2 竞态 A（已知，AUD-19）：`subscribe` 与快照之间

见时序 3 第 b 步。**已有解**：`through` 是去重上界。补充一条 v3.0 未写明的要求：

> **去重必须延续到实时阶段。** 客户端在收到 `ReplayComplete` 之后、收到第一个 `sequence > through` 的帧之前，仍必须丢弃 `sequence <= through` 的帧。

原因是 `ReplayComplete` 之后紧接的几帧可能正是时序 3-b 里那批被重复投递的帧。只在重放循环里做去重是不够的。

**证据标签**：`design recommendation`（机制未实现）。

#### 5.6.3 竞态 B（本轮新发现）：重放期间的广播队列溢出

**机制**：握手期间会话不 poll `frames`（问题 2 的答案），但它已经在 `session.rs:106` 订阅了广播总线。此时若 `pump` 持续发布，该会话的接收队列会被填满；`broadcast::Sender::send` 不阻塞、只覆盖最旧并置 lagged 标记。于是握手结束后**第一次** `frames.recv()` 就返回 `Lagged`。

**触发条件的量级**：`config/auth.toml:29` `event_buffer = 256`、`:33` `journal_capacity = 512`，即一次满环重放要写 512 帧，而队列只能存 256 帧。**只要重放写入期间新发布的事件数 > 256，本会话必然 lagged。**

**后果**：`Lagged` → 发 `GoingAway` → 客户端重连 → 再次重放 → 负载持续则再次溢出。**这是一个可能自持的重连循环。**

**证据标签**：`suspected`——机制从代码可推导，但未复现、未测量。它取决于"重放 512 帧的耗时内能否发布超过 256 个事件"，而 `M2_BASELINE` 显示推送侧是微秒级，因此在实际负载下并非不可能。

**建议的处置（不在本轮实施）**：

| 选项 | 说明 | 代价 |
| --- | --- | --- |
| B-1 | 配置校验要求 `event_buffer >= journal_capacity` | 最便宜；但**不构成上界**——重放越慢，期间发布越多，仍可溢出 |
| B-2 | 握手期间并发 drain 总线 | 会破坏"重放帧先于实时帧"，需要额外的排序逻辑 |
| B-3 | 握手结束后遇到 `Lagged` 不再断开，而是**从 `through` 再重放一次** | 消除自持循环；但要限次数，否则又是活锁 |
| B-4 | 握手期间暂停 `pump` | 全局停顿，为单个慢客户端牺牲所有人，不可接受 |

推荐 **B-1 + B-3 组合**：B-1 降低发生率并让最坏情况有名义上界；B-3 保证即使发生也不会变成重连风暴（配合"同一连接内最多重放 N 次，超出则断开"）。该项应并入 **D-13-B**。**本轮 34 项矩阵中没有覆盖它的用例**（G-06 只覆盖"session 正常 lagged"，不覆盖"握手期间排队溢出"），需在 D-13-B 开工时增补为 **G-07**，并配一个负载测试来构造 `发布速率 × 重放耗时 > event_buffer`。

**不得**用"重放通常很快"来关闭这个问题——那是概率论证，不是正确性论证。

---

## 6. 三维客户端状态机

不允许退回单一枚举。三个维度正交，各自表达一件独立的事。

### 6.1 状态定义

**TransportState**

| 状态 | 含义 | 进入条件 |
| --- | --- | --- |
| `disconnected` | 无 socket | 初始；任何断开 |
| `connecting` | 已发起连接，未收到 `Welcome` | 调用 connect |
| `connected` | 已收到 `Welcome` | `Welcome` 到达 |

**StreamState**

| 状态 | 含义 | 进入条件 |
| --- | --- | --- |
| `replay_pending` | 尚未确认重放结束 | 每次连接建立 |
| `complete` | 重放结束且无洞 | `ReplayComplete` 且 `history_complete && !contains_gap` 且未收到过 Gap |
| `incomplete` | 已知流有洞 | `resync_required`、`history_complete == false`、收到 `Gap`、`contains_gap == true` |
| `unverified` | 无法判断 | 服务端未声明 `gap-frames` 能力（旧服务端） |

**ApplicationState**

| 状态 | 含义 |
| --- | --- |
| `complete` | 本地业务状态可信 |
| `incomplete` | 本地业务状态不可信，但可继续接收 |
| `awaiting_snapshot` | 迫切需要快照；当前协议**没有**快照 RPC，因此这是**终态** |

### 6.2 不变量

| 编号 | 不变量 | 违反后果 |
| --- | --- | --- |
| INV-1 | `ApplicationState.complete ⇒ StreamState.complete` | 把有洞的流当成完整状态，静默丢数据 |
| INV-2 | `TransportState != connected ⇒ StreamState != complete` | 断线后仍宣称流完整 |
| INV-3 | `StreamState != complete ⇒ ApplicationState != complete`（INV-1 的逆否） | 同上 |
| INV-4 | `awaiting_snapshot` 不能因重连成功而转 `complete` | 无快照即无恢复，见 §6.5 |

### 6.3 转换表（合法）

| 触发 | Transport | Stream | Application |
| --- | --- | --- | --- |
| `connect()` | `connecting` | `replay_pending` | 保持（不清空旧结论） |
| `Welcome`，`resync_required=false` | `connected` | `replay_pending` | 保持 |
| `Welcome`，`resync_required=true` | `connected` | `incomplete` | `incomplete` |
| `Welcome`，`history_complete=false` | `connected` | `incomplete` | `incomplete` |
| `Welcome`，无 `features`（旧服务端） | `connected` | `unverified` | `incomplete` |
| `ReplayComplete` 且 `history_complete && !contains_gap` | `connected` | `complete` | 保持；若此前 `incomplete` 且无快照则转 `awaiting_snapshot` |
| `ReplayComplete` 且 `contains_gap` | `connected` | `incomplete` | `incomplete` |
| `Gap` | 不变 | `incomplete` | `incomplete` |
| Epoch 变化 | 不变 | `replay_pending` | `incomplete` |
| 断开 | `disconnected` | `replay_pending` | `incomplete` |
| 需要快照 | 不变 | 不变 | `awaiting_snapshot` |

### 6.4 非法转换（必须由测试守住）

| 非法转换 | 为什么非法 | 守它的测试 |
| --- | --- | --- |
| `replay_pending → complete` 而不经过 `ReplayComplete` | 等于用"猜"代替证据 | C-01 |
| `incomplete → complete` 而未经快照 | 洞不会自己长好 | C-04 |
| `unverified → complete` 而未声明能力 | 旧服务端可能正在静默丢帧 | K-01 |
| `awaiting_snapshot → complete` 因重连成功 | 重连只恢复传输，不恢复状态 | C-02 |
| `complete → complete` 时把 `StreamState` 留在 `incomplete`（INV-1 反向违反） | 状态自相矛盾 | C-03 |

### 6.5 十条要求逐条回答

1. **每个状态的含义**：见 §6.1。
2. **合法转换**：见 §6.3。
3. **非法转换**：见 §6.4。
4. **断开后状态保持规则**：`Transport → disconnected`；`Stream → replay_pending`（下次连接重新判定，不继承旧结论）；`Application → incomplete`（**不保留 `complete`**——断线期间的状态是不可知的）。唯一保留的是 `hadPosition` 布尔与 `epoch` 字符串，因为它们描述历史而非当前。
5. **Epoch 变化**：`resume_after` 立即清零（`pushChannel.ts:358-368` 已实现），`epoch` 更新为新值，`Stream = replay_pending`，`Application = incomplete`，`hadPosition = true`。
6. **Gap 到达**：`Stream = incomplete`、`Application = incomplete`，保留 `after_sequence`/`lost_count` 供诊断，触发 `mustResync("gap-frame")`（§7）。
7. **Retention 导致历史不完整**：`Welcome.history_complete == false` → 与 Gap 相同的降级路径，但 `cause = "history-incomplete"`。
8. **ReplayComplete 到达**：唯一允许 `replay_pending → complete` 的入口；同时 `through` 成为实时帧的去重上界。
9. **无 Snapshot 的终态**：`awaiting_snapshot`。**不得**自动转为任何其它状态。
10. **重连后如何避免误标完整**：三条并用——(a) `Stream` 每次连接重置为 `replay_pending`；(b) `Application` 不继承旧的 `complete`；(c) `complete` 只能由 `ReplayComplete` + `history_complete` + 无洞三者同时成立时给出。

### 6.6 三个"不等于"（任务书明确要求）

- **Transport connected ≠ Stream complete**：连上了但重放没结束，或重放里有洞。
- **Stream complete ≠ Application complete**：流从此刻起连续，不等于之前没有洞（`history_complete`），更不等于业务状态正确（`state_complete` 是客户端的事）。
- **没有 Snapshot RPC 时，不能宣称业务状态已恢复完整**：`awaiting_snapshot` 是终态。

---

### 6.7 D-30-A：`resume_after` 的应用确认语义（M3.4 硬性前置）

J-5 把这一项定为 M3.4 Blocker。以下是完整修复方案与验收标准——**方案是设计，不是实现**。

#### 6.7.1 缺陷现状

| 位置 | 代码 | 问题 |
| --- | --- | --- |
| `pushChannel.ts:396-403` | `case "event": this.advanceTo(decoded.sequence); this.options.onEvent?.(decoded.event);` | **先推进、后应用**。`onEvent` 抛异常或消费者尚未落盘时，位置已经前移 |
| `pushChannel.ts:410-417` | `advanceTo` 只做 `if (next > this.lastSequence)` | 只能单调前进，无法表示"已收到但未应用" |

后果：`resume_after` 的语义是"**收到过**"，而协议 §4 要求它是"**已成功应用**"。重连时会越过未应用的事件，形成静默缺口。

#### 6.7.2 修复方案：三水位 + 提交式推进

| 水位 | 含义 | 推进条件 |
| --- | --- | --- |
| `received` | 已解析的最新序号 | 每帧解析后 |
| `applied` | **连续**前缀中最后一个已成功应用的序号 | 见 6.7.3 |
| `resume_after`（= `applied`） | 断线重连时上报的唯一值 | 同上 |

**关键点：`received` 与 `applied` 必须分开存。** 只保留一个变量无法表达"收到但未应用"。

#### 6.7.3 连续前缀推进（这是最容易做错的地方）

`onEvent` 一旦允许异步/可能失败，**完成顺序就不等于到达顺序**。因此不能"每应用成功一帧就 `applied = 该帧序号`"——那会让 `applied` 越过一个尚未应用的中洞。

正确算法：

```ts
// 到达即入队，保持到达顺序
enqueue(frame): queue.push(frame)

// 消费端串行按序应用
async function drain():
  while queue.head is next-after-applied:
    try:
      await onEvent(queue.head.event)
      markApplied(queue.head.sequence)
      queue.popHead()
    catch (err):
      // 不前进，不丢弃，转交上层
      reportFatal(err); transitionTo(incomplete); return
```

`markApplied(n)` 只在 `n == applied + 1` 时才把 `applied` 置为 `n`；否则记入 `pending` 集合，等待前方补齐后再连续推进。**等价表述**：`applied = max{k : 所有 ≤ k 的帧都已成功应用}`。

**语义一致性要求**：重放帧与实时帧走**同一条** `enqueue → drain` 路径，不设两条分支。否则"重放可靠、实时不可靠"或反之。

#### 6.7.4 背压策略

队列必须有界。**不得丢帧**（丢帧即制造缺口），因此队列满时只能**停止读取 socket**，让 TCP 窗口施压。若底层库的内部缓冲仍然溢出并被关闭，按连接丢失处理——重连时 `resume_after = applied`，未应用的事件被重新投递。这是安全的降级。

#### 6.7.5 与重放的关系

重连后 `Hello.resume_after = applied`，服务端从 `applied + 1` 开始重放，因此**不会越过未应用事件**。这条保证完全依赖 6.7.3 的连续前缀语义，任何"跳过失败帧继续"的实现都会破坏它。

#### 6.7.6 验收标准

| # | 标准 | 证明方式（测试，均未执行） |
| --- | --- | --- |
| 1 | 成功应用后位置前进 | 单帧，`onEvent` resolve → `applied` 增加 |
| 2 | `onEvent` 抛错时位置**不**前进 | 单帧，`onEvent` reject → `applied` 不变 |
| 3 | 乱序完成不越过中洞 | 序号 2 的应用在 1 之前完成 → `applied` 仍停在 0；1 完成 → 跳到 2 |
| 4 | 重放路径与实时路径语义一致 | 同一组帧分别走两条入口，`applied` 序列相同 |
| 5 | 重连不越过未应用事件 | 应用到 5、收到 6..10、6 失败 → 重连 `resume_after = 5` |
| 6 | 背压不丢帧 | 慢消费者，队列满 → 读取暂停；恢复后无缺口 |
| 7 | 未知 `sequence = 0` 控制帧不推进位置 | 混合流，`applied` 只随业务帧前进（沿用 `pushChannel.ts:411` 现有守卫） |

对应矩阵条目：现有 **C-01** 已覆盖标准 2（失败不推进）。其余六条标准**不在本轮 34 项矩阵内**——D-30-A 开工时需增补 **C-05…C-10**（成功推进 / 乱序连续前缀 / 重放与实时一致性 / 重连不越过 / 背压不丢帧 / 控制帧不推进）。这是本轮识别出的**矩阵缺口**，不是已完成的工作。

---

## 7. Fresh / Gap / Retention / Epoch 行为矩阵

| 场景 | 服务端判定 | `history_complete` | 客户端 Stream | 客户端 Application | 是否需废弃旧状态 |
| --- | --- | --- | --- | --- | --- |
| Fresh，无历史淘汰 | `Fresh` | `true` | `complete`（收到 ReplayComplete 后） | `complete` | 否 |
| Fresh，普通历史淘汰 | `Fresh` | `false` | `incomplete` | `incomplete` | 否（本来就没有旧状态） |
| Fresh，Gap 仍在 Journal | `Fresh` | `true` | `incomplete`（重放里见到 Gap） | `incomplete` | 否 |
| Fresh，Gap 已被淘汰 | `Fresh` | `false` | `incomplete` | `incomplete` | 否 |
| Resume 位置仍有效 | `Messages` / `UpToDate` | 依 `evicted_before` | 依是否有洞 | 依是否有洞 | 否 |
| Resume 位置被淘汰 | `Unavailable` | `false` | `incomplete` | `incomplete` | **是** |
| Resume 覆盖失败（范围扩张 / `resume_scope` 空或含未知枚举） | `Unavailable`（覆盖判定，非环淘汰） | `false` | `replay_pending` → 重连 | `incomplete` | **是** |
| Epoch 改变 | `Unavailable` | `false` | `replay_pending` → 重连后重判 | `incomplete` | **是** |
| Replay 中出现 Gap | 正常 `Messages` | 依保留 | `incomplete`（`contains_gap`） | `incomplete` | 否 |
| 重放期间断线 | — | — | `replay_pending`（保持） | `incomplete` | 否 |
| 旧客户端不支持 Gap | 服务端发 `GoingAway` | — | — | — | 是（连接级） |

### 7.1 三个判断必须分开

任务书特别要求："`resume_after = 0` 只代表客户端没有旧恢复位置，不能直接推导历史完整。"矩阵里已经体现，这里再明确成三条独立判断：

1. **是否需要废弃旧客户端状态** — 由 `resume_after`/`epoch` 的有效性 + `history_complete` 共同决定。`Fresh` 且 `history_complete=false` **不需要废弃**（没有旧状态可废），但**必须**让客户端知道它拿到的历史是残缺的。
2. **当前 Journal 历史是否完整** — 由 `history_complete` 单独回答，**与 `resume_after` 无关**。
3. **客户端业务状态是否完整** — **只能由客户端回答**。服务端最多提供证据（`history_complete`、Gap 帧），不能下结论。

### 7.2 不得再次引入活锁

四条同时成立才安全：

- `resume_after == 0` **恒** → `Fresh`，永不给 `resync_required`；
- 客户端在 `mustResync` 后**一定**用 `resume_after = 0` 重连（§8.3）；
- 服务端在 `Fresh` 下**一定**发 `ReplayComplete`，使客户端能离开 `replay_pending`；
- `resync_required` 与 `history_complete` 是**两个字段**，不得互相推导。

**v3.2 补充（服务端侧的单向规则，不破坏上一条）**：当 `resume_after > 0` 且本次恢复无法证明完整（`Unavailable` 三种情形，或覆盖判定失败），服务端置 `resync_required = true` 并在 `Welcome` 之后以 `GoingAway(RESYNC_REQUIRED)` 结束会话，**不再**继续订阅/桥接/发 `ReplayComplete`。反方向仍不成立——Fresh 客户端可以 `history_complete = false` 且 `resync_required = false`，因为"更早的历史没了"和"你的位置没被采纳"是两件事。客户端因此仍须读两个字段，不得用一个去推另一个。

任一条被违反，活锁就会以新的形状回来。

---

## 8. Gap 实时投递与单写者

### 8.1 两条路径必须分开

| 维度 | 路径 A：pump 的 EventBus `Lagged` | 路径 B：session 的 FrameBus `Lagged` |
| --- | --- | --- |
| 代码 | `pump.rs:44-49` | `session.rs:212-231` |
| 谁落后 | 单写者相对事件总线 | 单个连接相对帧总线 |
| 影响范围 | **全局**（所有现在与未来的客户端） | 仅该连接 |
| Journal 是否受损 | **是**（永久缺口） | 否（条目齐全） |
| 重连能否修复 | **否** | **能**（重放该连接的缺口区间） |
| 正确响应 | 写 Gap + 客户端 `incomplete` | `GoingAway(SUBSCRIBER_OVERFLOW)` + 重连重放 |
| 现状 | **只 `warn!`，无任何帧** | 已实现 |

**合并二者是错的**：路径 A 的重连不会让客户端变完整，路径 B 会。合并后客户端会反复重连并误以为每次都修好了。

### 8.2 八个问题逐条回答

| # | 问题 | 回答 | 标签 |
| --- | --- | --- | --- |
| 1 | pump 如何检测 `Lagged` | `RecvError::Lagged(skipped)` 分支（`pump.rs:44`），现状只记日志 | confirmed |
| 2 | Gap 如何原子写入 Journal | 在 `Lagged` 分支内调用 `journal.push(at, Body::Gap(...))`。`push` 内部取号、构造、入环在同一 `&mut self` 中完成 | design recommendation |
| 3 | Gap 如何获得正序号 | 由 `push` 分配，与普通事件同路径。因此 Gap 的序号大于它之前的一切、小于它之后的一切 | design recommendation |
| 4 | Journal 更新如何通知已存在连接 | `frames.publish(message)`，与普通事件完全相同（`pump.rs:72-75` 的 `record_and_publish` 已经是这个形状） | confirmed（机制已存在） |
| 5 | 已连接客户端如何收到 Gap | 会话 `bus.recv()`（`session.rs:202`）→ 过滤（Gap 无条件放行）→ 发送（`session.rs:208`） | design recommendation |
| 6 | 客户端不支持 Gap 时如何安全断开 | 服务端在写 Gap 前检查该连接的能力；不支持则发 `GoingAway(SUBSCRIBER_OVERFLOW)` 并终止 | design recommendation |
| 7 | session 自身 `Lagged` | 已有路径 B，不改 | confirmed |
| 8 | 多连接并发如何保持一致 | 单写者（pump）是唯一 `push` 调用方；`SharedJournal` 的 `Mutex` 保证单次调用原子。会话只读 | confirmed（原子性）/ design recommendation（约束） |

### 8.3 单写者约束

```text
唯一写者：pump 任务（pump.rs:39-61 的顺序循环）。
唯一入口：EventJournal::push。
禁止：任何会话、任何 RPC handler、任何后台任务调用 push。
```

- Gap 的创建与序号分配**在同一次** `select!` 迭代内**同步**完成，因此 Gap 与后续事件的相对顺序由程序顺序保证。
- 多个 `Lagged` 各写一条 Gap，**不合并**。合并会丢失"丢失发生在不同时刻"的信息，且合并本身需要额外状态。
- **先后关系**：先 `push`（入环、得号），再 `publish`（广播）。顺序不能反——否则客户端可能先收到 Gap 再收到一个序号更小的帧，无法排序。

### 8.4 当前闭环缺口（必须显式标注）

```text
EventBus → pump 检测 Lagged        [既有]
        → Gap 构造                  [待实现]
        → Journal 原子写入          [机制既有，调用点待实现]
        → publish 广播              [机制既有]
        → 会话 recv                 [既有]
        → 能力检查                  [待实现]
        → 发送 / 断开                [既有发送路径]
        → 客户端识别 Gap             [待实现]
        → 停止增量应用并重同步       [待实现]
```

**"写入 Journal"不等于"在线客户端已收到"**。两者之间隔着 `publish` 与 `bus.recv`；重连仍可从 Journal 拿到 Gap，所以记录与通知可以分离，但文档不得把它们等同。

---

## 9. 兼容性与 Proto 设计

### 9.1 四层区分

任务书要求把"能解析"与"能理解"分开。四层缺一不可：

| 层 | 问题 | 当前实现 | 结论 |
| --- | --- | --- | --- |
| L-parse | protobuf 能否解析未知字段？ | 能（wire format 跳过未知 tag） | **不能**作为兼容性依据 |
| L-oneof | 客户端能否识别未知 oneof 分支？ | **不能**——`frames.ts:216-217` 的 `default` 返回 `{kind:"ignore"}` | 未知分支被**静默丢弃** |
| L-semantics | 客户端是否理解协议语义？ | 不能——`ignore` 分支不调 `advanceTo`（`pushChannel.ts:404-405`），位置继续被后续帧推进 | 空洞永久不可见 |
| L-silent | 旧客户端是否会静默忽略 Gap？ | **会**，且这正是 D-13 想消灭的东西 | 必须由服务端主动断开 |

因此：**"protobuf 向前兼容"这一事实对本文的问题没有任何帮助。** 一个能解析 Gap 帧但把它丢进 `ignore` 的客户端，比一个解析失败的客户端更危险——后者至少会断线。

### 9.2 能力协商

```proto
message Hello {
  repeated string features = 7;   // 客户端声明，例如 "gap-frames"
}
message Welcome {
  repeated string features = 8;   // 服务端回显双方共有的能力
}
```

规则：

- 服务端只认自己实现的能力名；未知名忽略。
- **缺席即不支持**，不依赖默认值、不依赖 minor。
- 客户端把 `Welcome.features` 缺少 `"gap-frames"` 解释为"服务端不会发 Gap" → `StreamState.unverified`。
- 服务端把 `Hello.features` 缺少 `"gap-frames"` 解释为"不得向该连接发送 Gap"。
- 客户端**声明了**能力清单但其中不含 `"gap-frames"`：握手阶段即拒绝（见 §9.7.3），不进入业务流。
- 客户端**完全没有** `features` 字段（旧客户端）：保留连接，但按 §9.8 fail-closed——首个 Gap 到来时断开。

### 9.3 旧客户端的安全策略

**新服务端 + 旧客户端**：在第一次需要写 Gap 时，若该连接未声明能力，服务端发送 `GoingAway(CLOSE_REASON_PROTOCOL_ERROR, retry_after_ms=0)` 并终止连接。**新客户端**若声明了能力清单但缺少 `gap-frames`，服务端在握手阶段直接拒绝（§9.7.3）。

理由：旧客户端一定会把 Gap 丢进 `ignore`（L-oneof），然后继续推进位置并应用不完整的增量。继续服务等于放任静默漏数据。终止连接至少让客户端看到一次普通断线，而普通断线它会处理。

**为什么用 `PROTOCOL_ERROR` 而不是 `SUBSCRIBER_OVERFLOW`**：这不是"你太慢了"，而是"你理解不了这条流"。`CLOSE_REASON_PROTOCOL_ERROR = 2` 是既有枚举值（`events.proto:48`），**本设计不需要新增任何 Proto 字段**。用 `OVERFLOW` 会把两种完全不同的原因混成一个，运维无法区分。

**旧服务端 + 新客户端**：`Welcome.features` 为空 → `StreamState.unverified`、`ApplicationState.incomplete`，继续接收但**不声称完整**。

### 9.4 兼容矩阵

| | 旧服务端（无 features） | 新服务端（有 features） |
| --- | --- | --- |
| **旧客户端** | 现状：静默丢（唯一既存行为，不修复） | `features` 不含 `gap-frames` → 旧客户端忽略未知字段继续跑；首个 Gap 时服务端发 `GoingAway(PROTOCOL_ERROR)` 断开 |
| **新客户端** | `features` 为空 → `unverified` + `incomplete`；不声称完整 | `features` 含 → 收到 Gap 转 `incomplete`，收到 `ReplayComplete` 转 `complete`/`incomplete` |

**矩阵的两个空白格**（旧服务端 + 任一客户端）不是"兼容"，是"无法协商"：旧服务端根本不会发 Gap（它没有 Gap 概念），所以也不会触发断开；两格里的客户端只会看到普通断线重连。这属于历史行为，不由本设计修复。

### 9.7 `sequence = 0` 的兼容规范（J-2）

#### 9.7.0 三类帧：`sequence = 0` 的含义是"不携带 Journal 序号"

前几轮把 `sequence = 0` 口头等价于"这是一帧控制帧"。那是个过强的等式，D-13-A 实施后必须拆开：

> **`sequence == 0` 只表示"这帧不携带 Journal 序号"，不表示"这帧是控制帧"。**

线上实际有三类帧，判据是**它有没有 Journal 位置**，而不是它是不是控制帧：

| 类别 | 例子 | `sequence` | 入 EventJournal | 参与 replay | 推进客户端位置 | 计入 Gap |
| --- | --- | --- | --- | --- | --- | --- |
| ① 连接私有控制帧 | `Welcome`、`Error`、`Pong`、`Ack`、`GoingAway`、`ReplayComplete` | `0` | 否 | 否 | 否 | 否 |
| ② 非 Journal 数据帧 | `Subscribe` 之后补发的 `Health` 快照 | `0` | **否** | **否** | **否** | **否** |
| ③ Journal 事件帧 | `log`、`health`（总线发布）、`lifecycle`、`marketTick` 等 | `>= 1` | 是 | 是 | 是 | 是 |

第 ② 类是本轮澄清的重点：它**携带业务数据**（一个当次连接专属的健康快照），不是控制帧，
但它同样不占序号。理由是它只对当次连接有意义——若入 Journal，任何一个客户端订阅都会
给全局序号表凭空加一条，别的客户端重放时就会看到一条从未发生的事件。

它因此具备了 ① 的全部序号性质，但不具备 ① 的语义（它不是连接管理信号，客户端不应据此
判断会话状态）。把两类混为一谈会导出错误结论，例如"收到 sequence = 0 的帧就说明握手/关闭
正在发生"。

**当前实现（`session.rs`）**：在 `Subscribe` 的 `Ack` 之后立刻发送这一帧，注释为"让频道在
下一个总线周期之前就可观测"。它取 `SEQUENCE_CONTROL`。

**仍未复核的一点**：是否要保留这一帧。可选做法是让 Health 频道真正周期发布后删掉它，
或把它并入 `Welcome`（都要改 Proto，属后续阶段）。本轮**保持当前行为，不改协议**，
只把分类写清——这正是 S-02 与 S-03 断言能够成立的前提。


`sequence = 0` 是一个**对外可见的行为变更**：v2.0 之前 `Welcome.sequence` 是正整数，v3.x 起为 0。因此必须逐类说明旧客户端会怎样。

#### 9.7.1 旧客户端的实际行为（不是理论推演）

| 代码位置 | 行为 | 结果 |
| --- | --- | --- |
| `pushChannel.ts:410-417` | `if (sequence <= 0) return;` | 控制帧上的 `advanceTo(0)` 是 **no-op**，位置不动 ✅ |
| `pushChannel.ts:369/381/387` | `Welcome` / `Error` / `GoingAway` 分支各自调 `advanceTo` | 这些帧原本带正序号，现在带 0 → **前进行为消失** |
| `frames.ts:216-217` | 未知 oneof 分支 → `ignore` | 旧客户端对 `Gap` / `ReplayComplete` 静默丢弃 ⚠️ |

**关键结论：旧客户端不会因为 `sequence = 0` 而崩溃或错乱，因为唯一的消费者 `advanceTo` 对 `≤ 0` 是显式空操作。** 但它的"控制帧也推进位置"这一副作用会消失——而那个副作用本身从来不是正确性依赖（P-5 已因此不再成立）。

#### 9.7.2 复核过的三个风险

| 风险 | 是否成立 | 依据 |
| --- | --- | --- |
| 旧客户端假定"第一帧序号必为 1" | **不成立** | 全仓仅一处对序号做比较：`pushChannel.ts:411` 的 `≤ 0`。无 `=== 1`、无 `< 1` |
| 旧客户端把控制帧当业务事件处理 | **不成立** | 分发按 oneof 分支（`frames.ts:216` 起），不按序号 |
| 旧客户端因序号不递增而拒绝帧 | **不成立** | 没有单调性断言，`advanceTo` 只做 `>` 比较 |

#### 9.7.3 Gap 能力协商

| 项 | 规范 |
| --- | --- |
| 声明位置 | `Hello.features = 7`（`repeated string`） |
| 能力串 | `"gap-frames"`（新客户端） |
| 服务端回显 | `Welcome.features = 8` 回显**双方交集** |
| 服务端判定点 | ①握手阶段：`Hello.features` **存在**但缺少 `gap-frames` → 立即拒绝；②写 Gap 前：`Hello.features` **完全缺席**（旧客户端）→ 首次需要写 Gap 时拒绝 |
| 未声明时 | 发 `GoingAway(PROTOCOL_ERROR, retry_after_ms=0)` 并终止，**不写该 Gap、不写 ReplayComplete** |
| 为什么保留"第一次"判定 | 旧客户端没有 `features` 字段，无法在握手时表达"我支持"；对它只能在首次真实出现 Gap 时 fail-closed。已参与协商的新客户端缺失必需能力则没有继续服务的理由 |

#### 9.7.4 为什么能力不进 `minor`

若把 "gap-frames" 编进 minor：WS 客户端**绕过**门槛（只比 major，`session.rs:318`），gRPC 客户端**被拒**（要求 `client.minor <= self.minor`，`error.rs:132`）。同一能力在两套传输上得出相反结论——这正是 AUD-15 的问题被放大的方式。`features` 是一份**显式的、双方都读同一个字段**的清单，没有这种歧义。

### 9.8 旧客户端首次收到 Gap 的处置（J-4）

J-4 裁决：**Fail Closed**。细则分两端。

#### 9.8.1 服务端（实施方：D-13-B）

| # | 要求 |
| --- | --- |
| 1 | 检测到该连接未声明 `gap-frames` |
| 2 | **不写** Gap 帧、**不写** ReplayComplete |
| 3 | 发 `GoingAway{reason: CLOSE_REASON_PROTOCOL_ERROR, message: "gap-frames capability not declared", retry_after_ms: 0}` |
| 4 | 关闭连接 |
| 5 | 记录一条 `warn` 日志，含连接 id 与原因，**不含事件内容** |
| 6 | 该连接立即停止接收后续帧（不"发完继续跑"） |

#### 9.8.2 客户端（实施方：D-30 系列）

| # | 要求 |
| --- | --- |
| 1 | 收到 `GoingAway.reason == PROTOCOL_ERROR` 时**不得**静默重连 |
| 2 | 立即停止消费该连接的任何后续数据（先解绑 `onEvent`，再关 socket） |
| 3 | 记录**协议不兼容**原因并上报给上层消费者（不是只写日志） |
| 4 | 状态置为 `failed`（终态），不进入 `reconnecting` |
| 5 | 重连（若上层显式要求）时按 §9.7.3 声明能力；不得伪装成未声明能力重连 |

#### 9.8.3 一个必须承认的限制

`GoingAway.retry_after_ms` 是 `uint32`，**无法表达"不要重连"**——`0` 在现有客户端里会回退到指数退避（`pushChannel.ts:390-394` + `retry.ts` 的 `backoffDelay`，起始 250 ms、上限 30 s）。

因此：

- **服务端无法强制一个不合作的对端停止重连。** 它只能拒绝以不完整的方式服务该对端。
- 当前 Web 客户端收到 `PROTOCOL_ERROR` 时走 `enterFatal`（终态），不会自动重连；B-4 的集成测试也从服务端侧断言了这一点。
- 对于**旧构建/第三方**，行为是"以指数退避重连"，即**频率有界、次数无界**，不是紧凑循环。

D-31 仅剩"第三方客户端不合作"这一外部限制；本项目客户端已按 9.8.2 第 4 条把 `PROTOCOL_ERROR` 定为终态。若将来需要服务端强制终止第三方重连，则需要一个"不要重连"的显式字段——那是 Proto 变更，不在本阶段。

### 9.5 AUD-15 重审

| 入口 | 规则 | 位置 |
| --- | --- | --- |
| gRPC | `client.major == self.major && client.minor <= self.minor` | `error.rs:132` |
| WebSocket | `revision.major == ProtocolRevision::CURRENT.major` | `session.rs:318` |

**不一致**（confirmed）：gRPC **拒绝更新的 minor**，WS **忽略 minor**。同一份二进制对两种传输给出不同的版本语义。

对方案 D 的影响：**能力不进 minor**。若把 "gap-frames" 编进 minor，WS 客户端会绕过门槛、gRPC 客户端会被拒——同一能力两种行为。因此 D 用 `features` 而不是版本号，AUD-15 由此降级为独立的清理项（不阻塞 D-13）。

建议（不本轮实施）：WS 侧改调 `ProtocolRevision::check`，并补一条与 `protocol_compat.rs:110` 对称的 WS 测试。

### 9.6 `sequence == 0` 的语义约定

```text
0 是一个**有定义的取值**，不是"未设置"的哨兵。
任何把 0 当作 missing 的代码都是错的。
```

理由：protobuf 的 `uint64` 无 presence 语义，`0` 与"未赋值"在线上无法区分。既然无法区分，就必须选一个含义并贯彻——选"控制帧没有 Journal 位置"。

---

## 10. 测试矩阵（34 项；`S-01`…`S-05` 已执行，其余未执行）

属性列：**层级**（unit / integration / e2e / web）、**覆盖**（E 已有 / M 需改 / N 新增 / U 当前无法验证）、**阶段**（M3.4 / 后续）、**门禁**（是否 M3.4 前置）。

### 10.1 序号模型（S）

| # | 目标 | 层级 | 覆盖 | 断言 | 阶段 | 门禁 |
| --- | --- | --- | --- | --- | --- | --- |
| S-01 | 记录帧序号稠密且 +1 | unit + integration | **E** | 相邻保留条目 `seq` 差恰为 1，含跨淘汰场景 | M3.4 | **是** |
| S-02 | 六类控制帧 `sequence == 0` | integration + web | **M**（五类已覆盖） | `Welcome`/`Ack`/`Pong`/`GoingAway`/`Error` 已验证为 0；`ReplayComplete` 待 D-13-B | M3.4 | **是** |
| S-03 | 控制帧不推进客户端位置 | web | **E** | `lastSequence` 在只收到控制帧后保持不变 | M3.4 | **是** |
| S-04 | 并发 push 无重复号 | unit + integration | **E** | N 个并发发布后集合大小 == 条目数，且连续 | M3.4 | 否 |
| S-05 | 无第二个取号入口 | 编译探针 | **E** | 调用 `journal.reserve()` 必须编译失败（E0599），而非 `grep` 命中 | M3.4 | **是** |

> **D-13-A 落地状态（2026-12-09）**：`S-01`…`S-05` 已实现并通过。
> `reserve()` 与 `record()` 已从 `EventJournal` / `SharedJournal` 删除，正序号只有一个来源 `push()`；
> `SEQUENCE_CONTROL = 0` 定义在 `crates/engine-server/src/ws/hub.rs`；
> `S-05` 的证据是一次真实的编译失败（`no method named reserve found`），不是源码扫描。
> `S-02` 覆盖**五类**：`Welcome`/`Ack`/`Pong`/`GoingAway`（`push_channel.rs` 的
> `s02_control_frames_carry_no_stream_position`）与 `Error`（同文件的
> `s02b_an_incompatible_protocol_ends_with_a_sequence_free_error`，用 `Hello.protocol.major = 2`
> 构造协议不兼容分支）。
> 第六类 `ReplayComplete` 属 D-13-B，**仍不声称覆盖**。

### 10.2 ReplayComplete（R）

| # | 目标 | 层级 | 覆盖 | 断言 | 阶段 | 门禁 |
| --- | --- | --- | --- | --- | --- | --- |
| R-01 | 有历史 → 重放后转 complete | e2e | N | 收到 `ReplayComplete` 后 `Stream == complete` | M3.4 | **是** |
| R-02 | 无历史也发 ReplayComplete | e2e | N | `through == last_sequence`、`replayed == 0`、客户端离开 `replay_pending` | M3.4 | **是** |
| R-03 | 握手窗口发布不重复投递 | integration | N | 同一 seq 的 `onEvent` 只调用一次 | M3.4 | **是** |
| R-04 | 重放含 Gap → 不转 complete | e2e | N | `contains_gap == true` → `Stream == incomplete` | M3.4 | **是** |
| R-05 | ReplayComplete 前断线可幂等重放 | e2e | N | 重连重放同一区间，无跳帧 | 后续 | 否 |
| R-06 | 每连接恰好一次 | integration | N | 一次握手只观察到一条 `ReplayComplete` | M3.4 | **是** |

### 10.3 Fresh / Retention / Epoch（F）

| # | 目标 | 层级 | 覆盖 | 断言 | 阶段 | 门禁 |
| --- | --- | --- | --- | --- | --- | --- |
| F-01 | Fresh + 无淘汰 → 完整 | integration | E | `history_complete == true` 且最终 `complete` | M3.4 | 否 |
| F-02 | **Fresh + 淘汰 → 不得 resync** | integration | N | `resync_required == false`，`history_complete == false` | M3.4 | **是（AUD-18）** |
| F-03 | Fresh + Gap 在环内 | integration | N | `history_complete == true`，重放含 Gap，客户端 `incomplete` | M3.4 | **是** |
| F-04 | Fresh + Gap 已淘汰 | integration | N | `history_complete == false` | M3.4 | **是** |
| F-05 | 位置有效 → 重放区间正确 | integration | E | 返回 `(resume_after, last]` | M3.4 | 否 |
| F-06 | 位置被淘汰 → Unavailable | integration | E | `resync_required == true` | M3.4 | 否 |
| F-07 | Epoch 变化 → 清位置但不完整不变 | web + integration | N | `lastSequence == 0`、`Application == incomplete` | M3.4 | **是** |
| F-08 | 重放含 Gap → 客户端 incomplete | web | N | 收到 Gap 后 `Stream == incomplete` | M3.4 | **是** |
| F-09 | 重放中断线 → 保持 replay_pending | web | N | 重连前 `Stream == replay_pending`，位置未变 | 后续 | 否 |
| F-10 | 旧客户端不支持 Gap → 断开 | integration | N | 首个 Gap 时观察到 `GoingAway` 且连接关闭 | M3.4 | **是** |

### 10.4 Gap 写入与投递（G）

| # | 目标 | 层级 | 覆盖 | 断言 | 阶段 | 门禁 |
| --- | --- | --- | --- | --- | --- | --- |
| G-01 | pump Lagged → Gap 入环得正号 | integration | N | 环内出现 `Gap` 且 `sequence > 0` | M3.4 | **是** |
| G-02 | Gap 广播且不受频道过滤 | integration | N | 只订 `LOG` 的连接仍收到 Gap | M3.4 | **是** |
| G-03 | Gap 与后续事件序号有序 | integration | N | `gap.seq < next_event.seq` | M3.4 | **是** |
| G-04 | 连续 Lagged 的 `after_sequence` 可重复 | unit | N | 两条 Gap 的 `after_sequence` 相同而序号不同 | M3.4 | **是** |
| G-05 | Gap 被淘汰后判定正确 | integration | N | `evicted_before >= gap.seq` 时后续 Fresh 得 `history_complete == false` | M3.4 | 否 |
| G-06 | session 自身 Lagged → 断连不写 Gap | integration | E | 观察到 `GoingAway` 且 Journal 无新条目 | M3.4 | 否 |
| G-07 | **握手窗口发布不溢出**（竞态 B） | integration | N | `event_buffer >= journal_capacity`，且满环重放期间不发生 `Lagged` | M3.4 | **是** |

### 10.5 客户端位置与状态（C）

| # | 目标 | 层级 | 覆盖 | 断言 | 阶段 | 门禁 |
| --- | --- | --- | --- | --- | --- | --- |
| C-01 | 位置仅在应用成功后推进 | web | N | `onEvent` 抛错时 `lastSequence` 不变 | M3.4 | **是** |
| C-02 | INV-1：Application.complete ⇒ Stream.complete | web | N | 构造违反场景，断言不可达 | M3.4 | **是** |
| C-03 | `resync_required` 与 Gap 走同一契约 | web | N | 两条路径都触发 `mustResync` 且清位置 | M3.4 | **是** |
| C-04 | `awaiting_snapshot` 不因重连转 complete | web | N | 断线重连后仍为 `awaiting_snapshot` | M3.4 | **是** |
| C-05 | 应用成功后位置前进 | web | N | `onEvent` 成功后 `lastSequence == seq` | M3.4 | **是** |
| C-06 | 乱序完成不越过中洞 | web | N | 空洞未补齐前 `lastSequence` 停在洞前 | M3.4 | **是** |
| C-07 | 重放与实时同一路径 | web + integration | N | 两条路径都经 `advanceTo`/`onEvent`，语义一致 | M3.4 | **是** |
| C-08 | 重连不越过未应用事件 | e2e | N | `onEvent` 失败后重连的 `resumeAfter` 仍是已应用水位 | M3.4 | **是** |
| C-09 | 背压不丢帧 | web | N | 消费端变慢时停止读取而非丢弃帧 | M3.4 | **是** |

> **C-10 未列入**：原拟"控制帧不推进客户端位置"与 `S-03` 是同一断言，已合并计一次（详见 `M3_4_PRECONDITIONS.md` §4）。

### 10.6 兼容（K）

| # | 目标 | 层级 | 覆盖 | 断言 | 阶段 | 门禁 |
| --- | --- | --- | --- | --- | --- | --- |
| K-01 | 旧服务端 → `unverified` | web | N | `Welcome.features` 为空时 `Stream == unverified` | M3.4 | **是** |
| K-02 | 新服务端 + 旧客户端 → 断开 | integration | N | 见 F-10（同一用例的相反视角，断言服务端侧日志） | M3.4 | **是** |

### 10.7 多连接隔离（M）

| # | 目标 | 层级 | 覆盖 | 断言 | 阶段 | 门禁 |
| --- | --- | --- | --- | --- | --- | --- |
| M-01 | 一条连接的控制帧不影响另一条的判定 | integration | N | A 静默、B 连发 Ping，A 的 `resume_after` 与判定不变 | M3.4 | **是** |

### 10.8 统计与对第四轮 24 项的映射

分类统计：`E` 已有覆盖 **4**（F-01、F-05、F-06、G-06）、`M` 需修改 **2**（S-01、S-04）、`N` 新增 **28**、`U` **0**。合计 **34**。

第四轮 24 项的处置：

| 第四轮 # | 处置 | 落点 |
| --- | --- | --- |
| 1–6 | 保留 | F-01、F-02、F-03、G-05、F-07 |
| 7 | **删除**（方案 D 下无"控制帧越过小序号"问题——控制帧已无序） | 由 S-03 取代 |
| 8 | **删除**（`reserve` 不存在） | 由 S-04 取代（并发 push） |
| 9 | 保留 | S-04 |
| 10、11 | 保留 | G-02 |
| 12 | 保留并细化 | R-03 |
| 13 | 保留并强化 | G-04 |
| 14 | 保留 | G-02 |
| 15 | 保留 | K-02 |
| 16 | 保留 | R-01 |
| 17 | 保留 | C-03 |
| 18 | 保留 | G-06 |
| 19 | 保留 | C-04 |
| 20 | 合并进 | R-03（去重即幂等） |
| 21 | 保留 | G-05 |
| 22 | **升级** | S-02（覆盖全部六类控制帧，不再只测 `Welcome`） |
| 23 | 保留 | M-01 |
| 24 | **移除**（Windows/Linux 双平台属 D-28 CI 范围，不是本协议矩阵项） | D-28 |

**没有一项被静默丢弃**：删除 3 项（7、8、24），合并 1 项（20），升级 1 项（22），其余 19 项保留。

---

## 11. 依赖与阶段门禁

### 11.1 任务拆分

| 任务 | 内容 | 依赖 | 门禁 |
| --- | --- | --- | --- |
| **D-13-A** | 序号模型：删 `reserve()`、`sequence = 0`、`Fresh` 短路、`history_complete`、`first_available_sequence` | ADR-0016 批准 | **M3.4 前置** |
| **D-13-B** | `ReplayComplete`：Proto 字段 + 发送边界 + 客户端处理 | A | **M3.4 前置** |
| **D-13-C** | Gap 写入与广播：pump `Lagged` 分支、无条件放行、能力检查 | A | **M3.4 前置** |
| **D-13-D** | 能力协商：`Hello.features` / `Welcome.features`、旧客户端断开 | A | **M3.4 前置** |
| **D-13-E** | `is_control` 谓词统一两条路径（修 AUD-16） | A | **M3.4 前置** |
| **D-30-A** | 客户端 `last_sequence` 只在应用成功后推进（修 §4.3）；方案与验收见 §6.7 | — | **M3.4 硬性 Blocker**（J-5；否则重放不幂等） |
| **D-30-B** | 三维状态机 + `mustResync` 统一契约 | D-30-A | **M3.4 前置** |
| **D-30-C** | Gap / ReplayComplete / `resync_required` 三条路径统一 | D-30-B、D-13-B | **M3.4 前置** |
| **D-28** | Linux CI 最小覆盖 | — | 建议在 M3.4 前 |
| **Snapshot-RPC** | 快照同步能力 | D-13 全部 + 领域模型 | **M4**（M3 无交易域类型） |

### 11.2 门禁图

```text
ADR-0016 (批准)
      │
      ├── D-13-A ──┬── D-13-B ──┬── D-30-C
      │            ├── D-13-C ──┤
      │            ├── D-13-D ──┤
      │            └── D-13-E   │
      │                         │
      └── D-30-A ── D-30-B ─────┘
```

### 11.3 不得为了缩小 M3.4 而推迟的项

任务书明确禁止把数据完整性问题推迟到 M4。因此以下**必须**是 M3.4 前置门禁：

- D-13-A（含 AUD-18 活锁——它是登录路径上的 bug）
- D-13-C（Gap 写入与投递——D-13 的本体）
- D-30-A（位置语义——否则重放不幂等，Gap 修了也会因位置提前推进而漏）
- D-30-C（三条路径统一——否则客户端仍会静默漏）

可以推迟的只有 **Snapshot-RPC**，理由不是"省事"，而是 `engine` 现在**零交易域类型**：`MarketTick.source`、`ComponentHealth.component` 都是自由字符串，没有可快照的业务状态。这不是范围裁剪，是依赖倒置。

---

## 12. 证据标签

| 标签 | 含义 | 本轮使用次数 |
| --- | --- | --- |
| `confirmed` | 代码或文件直接证实，附路径与行号 | 大部分 §1、§9.5 |
| `suspected` | 机制成立但可达性未构造 | P-5、R-2、**§5.6.3 竞态 B（重放期间广播溢出）** |
| `design recommendation` | 设计建议，未实现 | §4、§5、§6、§7、§8 全部；§9.7/§9.8 全部；§6.7 修复方案 |
| `documentation-only` | 纯文档一致性 | AUD-21 的一部分 |
| `insufficient evidence` | 现有材料无法判断 | AR-1、AR-3 |

---

## 13. 本轮未做的事

- 未修改任何 `.proto`、Rust、Python、TypeScript、CI、依赖清单。
- 未关闭 D-13 / D-30；`TECHNICAL_DEBT.md` 只**登记**新增条目与前置关系，未把任何未解决项标为完成。
- 未开始 M3.4。
- 未运行任何测试；§10 的 34 项全部是设计矩阵。**本文件不含任何"已通过"的测试结论。**
- 未验证方案 D 对既有测试的影响（本阶段禁止改测试，属 `insufficient evidence`）。
- 未实施 §5.6.3 竞态 B 的任何缓解措施（B-1/B-3 均为建议）。

## 14. 裁决记录（J-1…J-5，2026-12-09 已闭环）

| # | 事项 | **裁决** | 落点 |
| --- | --- | --- | --- |
| **J-1** | ADR-0016 是否批准 | **批准** → Accepted | ADR §10、§10.1 |
| **J-2** | `sequence = 0` 是否接受 | **接受** | §4.2、§9.7 |
| **J-3** | 撤回 `replayed_through` 是否同意 | **同意**；`ReplayComplete` 批准 | §5.3、§5.4 |
| **J-4** | 旧客户端首个 Gap | **主动断开，Fail Closed**（`PROTOCOL_ERROR`） | §9.3、§9.8 |
| **J-5** | D-30-A 是否列入 M3.4 前置 | **列入，且为硬性 Blocker** | §6.7、§11.1 |

**遗留未裁决项**：无。新增的待决事项见 `TECHNICAL_DEBT.md` 的 D-31（旧客户端"次数无界"重连）与 §5.6.3 的 B-1/B-3 组合方案——它们需要在 D-13-B 开工时定，不阻塞本阶段。
