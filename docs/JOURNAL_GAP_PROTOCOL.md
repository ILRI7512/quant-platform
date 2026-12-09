# Journal Gap 协议设计（D-13 / D-30）

- 状态：**设计定稿，未实现**
- 基线提交：`ead330c`（`Docs: refine M0-M3 audit findings and journal gap design`）
- 适用范围：`crates/engine-server/src/ws/`（hub / pump / session）、`proto/quant/v1/events.proto`、`web/src/api/`
- 关联：`docs/M0_M3_CONSISTENCY_AUDIT.md` §3（v1.1 初稿，本文取代其 §3.2 范围语义与 §3.3 判定顺序）、`docs/TECHNICAL_DEBT.md` D-13 / D-30

> **本文不含任何实现。** 生产代码、测试、Proto、CI 均未改动；D-13 与 D-30 状态未关闭；M3.4 未开始。

---

## 0. 为什么独立成文

`docs/M0_M3_CONSISTENCY_AUDIT.md` 的职责是"发现与登记问题"，其 §3 已包含 AUD-12 的初稿设计。但第三轮复核发现该初稿有两处**结论性错误**（详见 §4.2、§4.3），必须重写而不是增补；同时本文需要承载 Proto 字段级别的新增、20 项测试矩阵、四象限兼容矩阵与客户端六态机——这些是**规范**，不是审计发现。

放进审计文档会让"审计结论"与"待批准规范"混在同一份文件的同一节里，读者无法判断哪一段是既成事实、哪一段是待决提案。因此拆为两份：

- 审计文档保留问题登记与新发现（AUD-12 / AUD-15 / AUD-16 / AUD-17），并在 §3 标注已被本文取代的段落；
- 本文只回答"协议应当长什么样"，每条结论带证据标签。

**未做**：本文没有在 `README.md` 的文档索引表中登记。本轮任务边界只允许改审计文档与本设计文档，`README.md` 不在其中，留待批准后一次补齐。

---

## 1. 序号分配模型（现状，全部代码证实）

这是四个问题的共同地基，必须先钉死。**初稿的多数错误源于没有先描述这个模型。**

### 1.1 一个计数器，两个写操作

`crates/engine-server/src/ws/hub.rs` 的 `Journal` 只有一个 `last_sequence: u64`，被两个方法推进：

| 操作 | 位置 | 是否入环 | 可否被重放 | 调用者 |
| --- | --- | --- | --- | --- |
| `push(at, body)` | `hub.rs:104-127` | 是 | 是 | 仅 pump（`pump.rs:72`） |
| `reserve()` | `hub.rs:130-133` | **否** | **否** | 会话任务（每连接控制帧） |

`push()` 内部：`last_sequence += 1` → 构造 `ServerMessage{sequence, at, request_id, body}` → `entries.push_back` → 超容量 `pop_front` 并抬高 `evicted_before`。

`reserve()` 内部：`last_sequence += 1` 后直接返回，**不入环**。

### 1.2 `reserve()` 的全部调用点（8 处，逐条核对）

| 帧 | 位置 | 说明 |
| --- | --- | --- |
| `Welcome` | `session.rs:359` | 握手响应 |
| 协议不兼容的 `Error` | `session.rs:384` | 拒绝前仍回一帧，让客户端读到版本 |
| `Pong` | `session.rs:425` | 应答客户端 `Ping` |
| 订阅 `Ack` | `session.rs:443` | 应答 `Subscribe` |
| 订阅后的即时 `Health` | `session.rs:458` | 让频道"可观察地活着"，不广播、不入环 |
| 退订 `Ack` | `session.rs:481` | 应答 `Unsubscribe` |
| `GoingAway` | `session.rs:596`（`send_going_away`）| 关停/溢出/协议错误 |
| 协议错误 `Error` | `session.rs:606` | `fail_protocol` |

`hub.rs:357` 的 `reserve()` 在 `#[cfg(test)]` 内，不计。

### 1.3 由此得出四条不可再商量的性质

**P-1（`confirmed`）序号是"全局流位置"，不是"已记录帧计数"。** 计数器由 `push` 与 `reserve` 共享，因此 `ServerMessage.sequence` 单调递增、全局唯一，但**跨越了可重放与不可重放两类帧**。

**P-2（`confirmed`）Journal 中的序号是稀疏子序列。** 环里的 `entries` 只包含 `push` 的帧，被 `reserve` 拿走的位置在环里是**空洞**。例如：`Welcome(1) → event(2) → Pong(3) → event(4)`，环里只有 `{2, 4}`。

**P-3（`confirmed`）编号连续性不是完整性信号。** 因为 P-2，任何基于"序号是否连续"的丢失检测都必然误报——两个相邻的环内条目之间天然可能缺号，且缺号原因是**控制帧**，与丢失无关。

**P-4（`confirmed`）丢失的事件不消耗序号。** `pump.rs:44-49` 的 `Lagged` 分支不调用 `push`，因此被覆盖的事件**从未获得任何位置**。丢失在计数器上是完全无痕的。

> P-3 与 P-4 合起来判定了初稿方案 A 死刑；P-4 判定了初稿的 `from`/`to` 范围语义是范畴错误。两者都在 §4 展开。

### 1.4 环外帧也会推进客户端位置

客户端 `advanceTo()` 只在 `welcome`/`error`/`goingAway`/`event` 四类上推进（`web/src/api/pushChannel.ts:350-407`、`:412-421`），`ignore` 分支**不推进**（`:404-405`）。因此客户端的 `resume_after` 可能落后于服务端 `last_sequence`，这是正常的、不是错误。

由此得一条关键推论，后文 §4.4 依赖它：

> **推论 R-1**：序号全局唯一且客户端只为"实际收到的帧"推进位置，故 `resume_after == N` 蕴含"该客户端处理过编号 `N` 的那一帧"。编号 `N` 若属于 Gap，则客户端必然已处理该 Gap。

---

## 2. 四个缺失语义必须分开

`confirmed`。现有实现与初稿都把不同的"缺"揉在一起了。

| 编号 | 语义 | 现实现 | 客户端能否发现 |
| --- | --- | --- | --- |
| L-1 | **传输缺号**：控制帧占用编号，无事件丢失 | 正常 | 不需要发现 |
| L-2 | **事件丢失**：EventBus 环覆盖，pump 收到 `Lagged` | 仅 `warn!`（`pump.rs:44-49`） | **不能** |
| L-3 | **重放窗口淘汰**：`resume_after < evicted_before` | `Unavailable`（`hub.rs:221-227`） | 能（`resync_required`） |
| L-4 | **Epoch 变化**：进程重启，序号空间换了 | `Unavailable`（`hub.rs:201-210`） | 能（`resync_required`） |

L-1 与 L-2 在**序号上不可区分**，这是整个设计必须解决的矛盾。L-3 / L-4 已有可用信号，不需要新协议——它们各自有独立的恢复语义（§7.3），不应与 L-2 合并成同一个 `resync_required`。

---

## 3. 问题一：Gap 与频道过滤

### 3.1 现状：Gap 会被业务过滤器静默吞掉

`confirmed`。两处过滤器都按"消息属于哪个业务频道"决定去留：

```rust
// session.rs:322-324 —— 重放路径
journal.replay_after(hello.resume_after, &hello.epoch, |message| {
    message_channel(message).is_some_and(|channel| granted.contains(&channel))
})

// session.rs:568-570 —— 实时路径（message_in）
message_channel(message).is_some_and(|channel| subscribed.contains(&channel))
```

而 `message_channel()`（`session.rs:549-561`）是一个**穷尽匹配**，`None` 的语义是"丢弃"：

```rust
fn message_channel(message: &ServerMessage) -> Option<i32> {
    match message.body.as_ref()? {          // ← body 为 None 或无匹配分支 → None → 丢弃
        Body::Log(_)        => Some(Channel::Log as i32),
        Body::Health(_)     => Some(Channel::Health as i32),
        Body::MarketTick(_) => Some(Channel::Market as i32),
        Body::OrderStatus(_)=> Some(Channel::Orders as i32),
        Body::GoingAway(_) | Body::Welcome(_) | Body::Error(_)
          | Body::Pong(_) | Body::Ack(_)    => Some(Channel::System as i32),
    }
}
```

于是有两条都会丢 Gap 的路径：

1. **若 Gap 映射到 `Channel::System`**：客户端只订阅 `[CHANNEL_LOG]` 时 `granted = {LOG}`，Gap 被过滤。`channels::normalize()`（`channels.rs:41-55`）只保留请求的频道，`Hello.subscribe` 为空才回落到 `{HEALTH, SYSTEM}`（`channels.rs:17`）——**单频道订阅是合法且被文档鼓励的用法**（`events.proto:147-167` 说明每个频道独立）。
2. **若 Gap 未被 `message_channel` 映射**：`match` 直接编译失败（穷尽匹配），所以这条路径不会静默发生——但它意味着"加一个 oneof 变体"这件事**在编译期被强制要求表态**，这是既有设计的优点，应保留。

实时路径同样有该问题：`session.rs:206-209` 在 `continue` 前不做任何分类，Gap 被 `message_in` 判 false 后静默丢弃，且**此时它已经占了一个序号**，客户端位置不会停在它上面。

### 3.2 结论：Gap 是传输控制消息，不属于任何业务频道

`design recommendation`。

- **它是控制消息**：它描述的是"这条流是否完整"，不是业务状态。与 `Welcome` / `Error` / `GoingAway` 同类，而不是与 `Log` / `Health` 同类。
- **它必须绕过业务频道过滤**：任何订阅组合都不能让 Gap 消失。验收条件即用户所提："任何业务频道订阅组合都不能使 Gap 被静默过滤"。
- **它必须有自己的 oneof 类型**：不能复用 `Error`。`Error` 的语义是"这个请求失败了"（`events.proto:132-144`），会触发客户端 `failCurrent`（`pushChannel.ts:380-385`），而 Gap 之后流仍然是可用的——只是位置不可信。复用会让客户端在应当重同步时直接判定连接失败。
- **它不受订阅权限控制**：Gap 不携带业务内容，不受频道授权约束；它也**不应**因为客户端没订阅某个频道而不发——否则"完整"这个判断会被数据按频道的可见性污染。

### 3.3 服务端过滤规则（伪代码）

```text
# 唯一谓词，重放与实时共用，避免两条路径再次分叉
is_control(msg) := msg.body ∈ { Welcome, Error, GoingAway, Pong, Ack, Gap }

keep(msg, granted) :=
    is_control(msg)                       # 控制帧永不被业务过滤
    OR ( channel_of(msg) ∈ granted )      # 业务帧照旧

# 重放：session.rs:322
journal.replay_after(resume_after, epoch, |m| keep(m, granted))

# 实时：session.rs:208
if !keep(message, subscribed) { continue }
```

**注**：`keep()` 把 `Pong`/`Ack`/`Error`/`GoingAway` 也列为控制帧，这是对**既有行为**的修正而非新增——现在它们被映射到 `CHANNEL_SYSTEM`，只订阅 `[LOG]` 的客户端收不到 `Pong`，会误判心跳超时。仓库当前的 Web 客户端订阅 `{HEALTH, LOG, SYSTEM}`（`web/src/hooks/usePlatformConnection.ts:98`），恰好躲开了这个缺陷，因此从未暴露。登记为 **AUD-16**（见审计文档）。

### 3.4 顺序保证

`design recommendation`。Gap 与普通事件混合重放时，顺序由三条不变式保证，全部来自单写者（§8）：

- **I-1**：Gap 由 pump 在观测到 `Lagged` 的**同一次迭代内、读取下一条事件之前**写入，因此 Gap 在环中的位置严格介于"丢失前的最后一条正常事件"与"丢失后的第一条正常事件"之间。
- **I-2**：不存在任何环内条目落在开区间 `(gap.after_sequence, gap.sequence)` 中。理由：该区间内的编号只能由 `reserve()` 产生（P-2），而 `reserve()` 不入环。
- **I-3**：重放按 `entries` 的物理顺序（`VecDeque` 迭代序）输出，即序号严格递增，无需二次排序。

### 3.5 能力不足的客户端不得被"安全地静默"

`design recommendation`。若客户端未声明支持 Gap，服务端**不能**简单地"不发送 Gap"——那正是当前缺陷本身。可行做法有两条，本文推荐第二条：

- 方案 α（静默跳过）：等同现状，只是把缺陷从"未检测"变成"已知未检测"。不采纳。
- 方案 β（升级为连接级失败）：首个 Gap 出现时，向该客户端发 `GoingAway(CLOSE_REASON_SUBSCRIBER_OVERFLOW, "stream has a hole; reconnect with gap-frames support")` 并结束会话。**这与会话侧已有的溢出处理完全一致**（`session.rs:212-232` 在今天就是这样处理的：`GoingAway(SubscriberOverflow)` + `SessionEnd::ProtocolViolation`），因此不是新语义，只是把泵侧丢失也纳入同一契约。采纳。

---

## 4. 问题二：序号分配与范围语义

### 4.1 初稿错在哪

初稿（`docs/M0_M3_CONSISTENCY_AUDIT.md` §3.2 方案 B）提议：Gap 帧"落在最后一个丢失序号上"，`from = last + 1`、`last += skipped`、`to = last`，帧自身 `sequence = to`。

**两处错误：**

1. **前提错误（违反 P-4）**：丢失的事件从未被编号，因此"最后一个丢失序号"不存在。给它们凭空分配编号，等于伪造一段从未发生过的位置区间；而客户端持有这些编号时，`replay_after` 的 `filter(seq > resume_after)` 会按这些编号做算术，产生无法解释的结果。
2. **理由错误（违反 P-3）**：初稿称方案 B 的好处是"编号保持连续、不破坏既有契约"。**编号本来就从不连续**（控制帧占号），连续性从来不是既有契约的一部分。以错误前提论证正确结论，必须撤回。

### 4.2 正确语义：Gap 锚定在"已记录位置"上，而不是"序号区间"

`design recommendation`。

Gap 携带的不是"丢了哪一段编号"，而是"**在哪个已记录位置之后丢了东西、丢了多少**"：

```proto
message Gap {
  // 丢失发生前，环中最后一个已记录条目的序号。
  // 这是一个真实存在、客户端可能已经处理过的位置。
  uint64 after_sequence = 1;
  // 被 EventBus 覆盖、从未获得序号的条目数。
  uint64 lost_count = 2;
  GapReason reason = 3;
}
enum GapReason {
  GAP_REASON_UNSPECIFIED = 0;
  GAP_REASON_LAGGED = 1;   // EventBus 环覆盖
}
```

Gap 帧自身的 `sequence` 由 `push()` 正常分配，是它**自己的位置**，与 `after_sequence` 是两个概念。由 I-2，二者之间只会隔着控制帧。

**为什么这样表述是正确的**：`after_sequence` 总是一个环内真实条目的序号，客户端"是否越过了这个洞"可以纯粹用它自己的 `resume_after` 与 Gap 的位置比较来判断，不需要对丢失事件做任何编号假设。

### 4.3 判定规则：水位先于一切

`design recommendation`。Journal 增加一个标量字段：

```rust
gap_watermark: u64,   // 已记录 Gap 帧中最大的 sequence；初值 0
```

它由 `push()` 在同一临界区内更新（与 `last_sequence`、`entries`、`evicted_before` 同一次 `&mut self`）。`replay_after` 的判定顺序改为：

```text
1. resume_after == 0                        → Fresh：返回当前环内容，resync_required = false
2. resume_after > 0 且 epoch 不同            → Unavailable(oldest=evicted_before)，resync = true
3. resume_after > last_sequence             → Unavailable(oldest=0)，resync = true
4. resume_after < gap_watermark             → Unavailable(oldest=evicted_before)，resync = true   ← 新增，且必须在此处
5. resume_after == last_sequence            → UpToDate
6. resume_after < evicted_before            → Unavailable(oldest=evicted_before)，resync = true
7. 否则                                      → Messages(entries.filter(seq > resume_after).filter(keep))
```

三处相对现状的改动：

- **新增第 1 条**（`resume_after == 0` 视为"全新会话"）。现状会把 0 落到第 6 条，在发生过淘汰时返回 `Unavailable` → `resync_required = true`。客户端收到 true 的标准反应是"清零位置重连"，而它本来就已经是 0——**这会形成重同步死循环**（用户问题四明确要求分析这一点）。全新会话没有可作废的缓存，因此 `resync_required` 必须为 false；"你错过了历史"这一事实由 `replayed_from == 0` 与 `first_available_sequence` 表达，不由 `resync_required` 表达。**此改动会让一条既有测试的期望值改变**，实现时需一并更新并说明。
- **新增第 4 条**，且**必须排在 `UpToDate` 之前**。若排在之后，`resume_after == last_sequence` 但水位更高（Gap 之后又有一帧控制帧占号）时会被误判 `UpToDate`，正是用户列出的"Gap 后没有任何新业务事件、客户端重连"场景。由推论 R-1，`resume_after == gap_watermark` 蕴含客户端已处理该 Gap，因此用严格小于 `<` 是正确的，不会误伤已处理的客户端。
- **第 5 条保留 `UpToDate`**：当且仅当客户端已在全部 Gap 之后，且位置恰为流尾。

### 4.4 三个完整时间线（不使用任何预设公式）

以下例子全部从"谁的 `push`/`reserve` 在何时发生"推导，不套 `from = resume+1` 之类公式。环容量取 512（`hub.rs:21`），无淘汰。

#### 时间线 A — 正常事件、Lagged、Gap

```text
t0  push(e1)                → seq 1   entries=[1]              last=1  wm=0
t1  push(e2)                → seq 2   entries=[1,2]            last=2  wm=0
t2  bus.Lagged(skipped=3)   → e3,e4,e5 被覆盖，从未编号
t3  push(gap)               → seq 3   entries=[1,2,3]          last=3  wm=3
       gap.after_sequence = 2（t2 时刻环中最后一个已记录条目）
       gap.lost_count     = 3
t4  push(e6)                → seq 4   entries=[1,2,3,4]        last=4  wm=3
```

| 输入 | 命中规则 | 输出 | resync |
| --- | --- | --- | --- |
| `resume_after=2` | 规则 4（`2 < 3`） | `Unavailable(oldest=0)` | **true** |
| `resume_after=3` | 规则 7（`3 < 4`，非 UpToDate） | `Messages([e6@4])` | false |
| `resume_after=4` | 规则 5 | `UpToDate` | false |

`resume_after=3` 说明客户端**已处理 Gap 并选择了重同步**，故不再报。`resume_after=2` 的客户端从未见过编号 3 的帧（R-1），因此必然未处理 Gap。

#### 时间线 B — 两次 Lagged，中间存在正常事件

```text
t0  push(e1)                → 1  [1]           last=1 wm=0
t1  bus.Lagged(2)           → e2,e3 丢失
t2  push(gap1)              → 2  [1,2]         last=2 wm=2   after=1, lost=2
t3  push(e4)                → 3  [1,2,3]       last=3 wm=2
t4  push(e5)                → 4  [1,2,3,4]     last=4 wm=2
t5  bus.Lagged(1)           → e6 丢失
t6  push(gap2)              → 5  [1,2,3,4,5]   last=5 wm=5   after=4, lost=1
t7  push(e7)                → 6  [1,2,3,4,5,6] last=6 wm=5
```

| 输入 | 命中规则 | 输出 | resync |
| --- | --- | --- | --- |
| `resume_after=1` | 规则 4（`1 < 5`） | Unavailable | true |
| `resume_after=2` | 规则 4（`2 < 5`） | Unavailable | true（已处理 gap1，但未处理 gap2） |
| `resume_after=3` | 规则 4（`3 < 5`） | Unavailable | true |
| `resume_after=5` | 规则 7 | `Messages([e7@6])` | false |
| `resume_after=6` | 规则 5 | `UpToDate` | false |

**这张表直接证伪了 `gap2.after_sequence = gap1.to + 1` 之类公式**：`gap2.after_sequence = 4`，而 `gap1` 之后贴着的正常条目是 3 和 4——`gap2` 锚在 4，不是锚在"gap1 的位置 + 1 = 3"。若按公式推导，`resume_after=4` 会被误判为"已越过 gap2"（实际它只越过了 gap1，漏掉了 e5 之后的 e6）。

补一个越界核验：`resume_after=4` 命中规则 4（`4 < 5`）→ true。正确：客户端处理过 e5@4，但从未处理 gap2@5。

#### 时间线 C — Gap 后没有任何新业务事件，客户端重连

```text
t0  push(e1)                → 1  [1]      last=1 wm=0
t1  bus.Lagged(4)           → e2..e5 丢失
t2  reserve()  ← 另一连接的 Pong，先于 Gap 写入
                            → 2  （不入环）last=2 wm=0
t3  push(gap)               → 3  [1,3]    last=3 wm=3   after=1, lost=4
（此后无任何事件）
```

| 输入 | 命中规则 | 输出 | resync |
| --- | --- | --- | --- |
| `resume_after=1` | 规则 4（`1 < 3`） | Unavailable | **true** |
| `resume_after=2`（持有 Pong 的位置） | 规则 4（`2 < 3`） | Unavailable | true |
| `resume_after=3` | 规则 5 | `UpToDate` | false |

`resume_after=1` 是初稿最担心的"误判已最新"场景：`last=3 ≠ 1`，本就进不了 `UpToDate`，现状代码会返回 `Messages([gap@3])`。加了规则 4 后直接返回 `Unavailable`，客户端不必先收一个 Gap 帧再做判断——**更早失败、更少状态**。

`resume_after=2` 是初稿完全没覆盖的边界：控制帧占掉了 2，客户端位置停在 2 且从未见过 gap。若用"批次里有没有 Gap 帧"作为判据，`filter(seq>2)` 仍会取到 gap@3，结论也正确；但用水位判断更稳（不依赖批次内容），且对"Gap 已被淘汰"的批次同样成立（§4.6）。

### 4.5 方案比较（A / B / C）

| 维度 | A：纯跳号 | B：显式 Gap 帧 + 水位 | C：仅连续性水位 |
| --- | --- | --- | --- |
| 与 P-3 兼容 | **否**，跳号是常态 | 是，不依赖连续 | 是 |
| 与 P-4 兼容 | **否**，凭空编号 | 是，只锚 recorded 位置 | 是 |
| 能报告丢失量 | 仅 `skipped` 的间接值 | 是（`lost_count`） | **否** |
| 能定位空洞 | 否 | 是（`after_sequence`） | 否 |
| 需改 Proto | 是 | 是 | **否** |
| 旧客户端可解析 | 跳号无害 | 未知字段→`ignore`（危险，见 §5） | 完全无感 |
| 实现改动面 | hub + 客户端 | hub + pump + session + 客户端 | hub |
| 对"全新会话死循环" | 无解决 | 规则 1 解决 | 无解决 |

**结论（`design recommendation`）：采用 B，并且 B 内含 C。**

不是二选一：B 的水位（`gap_watermark`）就是 C 的机制，B 只是在 C 之上增加了一个可观测的帧。C 单独不可用，因为它只能回答"要不要重同步"，无法回答"丢了多少"，也无法让客户端在**已经在线**时立即得知（在线客户端看不到水位，只能通过帧得知）。

A 双重不可用：违反 P-3（跳号本是常态，无法据此判断丢失）与 P-4（丢失事件无号可跳）。

### 4.6 Gap 被淘汰后如何判断

`design recommendation`。`gap_watermark` 是 `Journal` 的标量字段，**不随 `entries` 淘汰而回退**。因此即使承载空洞的那条 Gap 帧已被 `pop_front` 移除，规则 4 依然成立，客户端仍会得到 `resync_required = true`。

代价：此时 `lost_count` 已不可见（帧没了），客户端只知道"有洞"，不知道多大。这是可接受的降级——重同步本来就不会用到这个数字。

### 4.7 控制帧是否破坏连续性判断

**会，而且这正是 A 不可用的原因。** 结论已并入 P-2 / P-3。补一条实现约束（`design recommendation`）：

> `reserve()` 不得参与任何完整性判定。它只能推进计数器；任何"缺口"逻辑必须只看 `entries` 与 `gap_watermark`。

---

## 5. 问题三：新旧客户端兼容

### 5.1 Protobuf 解析兼容 ≠ 业务语义兼容

`confirmed`。旧客户端遇到未知 oneof 分支时的**实际**行为，逐行可查：

1. `frames.ts:fromFrame()` 用 `fromBinary(ServerMessageSchema, bytes)` 解码。未知字段编号进入 `unknownFields`，**不抛错**；`message.body.case` 保持 `undefined`。
2. `frames.ts:classify()` 的 `switch (body.case)` 走到 `default:` → 返回 `{ kind: "ignore" }`（`frames.ts:216-217`）。
3. `pushChannel.ts:404-405`：`case "ignore": return;` —— **不调用 `advanceTo`，不通知消费者，不触发 `onResync`。**

于是完整故障链为：

```text
Gap 帧到达 → 解码成功（无异常）→ classify 归为 ignore → 静默丢弃
→ 连接继续、后续事件继续 advanceTo
→ 客户端位置越过 Gap → 空洞永久不可见
→ 下次重连 resume_after 已 > gap_watermark → 规则 4 不再命中
→ 数据静默缺失，永不修复
```

**这不是理论推演**：`ignore` 分支的存在正是为 `pong`/`ack`/`marketTick`/`orderStatus` 设计的，语义是"收到但不影响状态"；Gap 落进同一个分支，恰好得到最坏语义。因此"未知消息可以被解析"绝不等于"客户端能够正确重同步"。

### 5.2 当前版本协商不足以识别 Gap 能力

`confirmed`。能力判定在两处，**且两处规则不一致**：

| 路径 | 规则 | 位置 |
| --- | --- | --- |
| gRPC `Negotiate` | `client.major == self.major && client.minor <= self.minor` | `crates/engine/src/error.rs:132` |
| WebSocket `Hello` | `revision.major == ProtocolRevision::CURRENT.major`（**忽略 minor**） | `crates/engine-server/src/ws/session.rs:318` |

`ProtocolRevision::CURRENT = { major: 1, minor: 0 }`（`error.rs:124`），Web 客户端宣布 `PROTOCOL_MAJOR=1 / PROTOCOL_MINOR=0`（`web/src/api/frames.ts:25-26`）。

推论：

- 仅靠 minor **无法**表达 Gap 能力。服务端把 minor 升到 1 时，旧客户端（1.0）在 gRPC 侧仍被接受（`0 <= 1`），WS 侧更是只要 major 相同就接受——**两种路径都不会拒绝它**。
- 反之，若把服务端 minor 升到 1 而客户端也升到 1，面对**旧服务端 1.0** 时会 `1 <= 0` 为假 → gRPC 直接拒绝；但 WS 侧仍放行。同一个二进制在新旧服务端间表现不一致。
- `crates/engine-server/tests/protocol_compat.rs:110` 的 `a_newer_client_minor_is_refused_rather_than_mis_handled` 断言的是 gRPC 侧行为，WS 侧没有等价断言。

**登记为 AUD-15**（WS 与 gRPC 的版本相容规则不一致，`confirmed`）。

### 5.3 能力协商：显式声明，缺席即不支持

`design recommendation`。新增两个字段（**只新增，不改既有字段编号**）：

```proto
message Hello {
  // ...既有 1-5...
  // 客户端声明的可选能力。服务端不得把"字段缺席"解释为"支持"。
  repeated string features = 6;   // "gap-frames"
}
message Welcome {
  // ...既有 1-7...
  // 服务端接受的能力集合，供客户端确认协商结果。
  repeated string features = 8;
}
```

规则：

- **服务端默认判定为"不支持"**，只有 `features` 中显式包含 `"gap-frames"` 才算支持。这样旧客户端无需改动即落到安全分支。
- **服务端必须在 `Welcome.features` 回显**。新客户端连上旧服务端时，回显为空 → 客户端知道"对端不会发 Gap"，从而把本会话的完整性保证降级为 1.0 语义并如实告知上层。
- **能力与版本解耦**：不把 `gap-frames` 绑定到 major/minor。版本号回答"能不能说同一种话"，能力回答"会不会用某个可选机制"。混在一起会在 §5.2 的不一致规则下产生歧义。

### 5.4 兼容矩阵

`design recommendation`（基于 §5.3 的规则与 §3.5 的方案 β）。

| 服务端 | 客户端 | 握手 | 出现 L-2 丢失时 | 是否静默漏数据 |
| --- | --- | --- | --- | --- |
| 旧（无 Gap） | 旧 | 成功 | 现状：仅 `warn!`，客户端无感 | **是**（既有缺陷，本设计不回溯修复） |
| 旧（无 Gap） | 新（声明 `gap-frames`） | 成功，但 `Welcome.features` 为空 | 服务端不发 Gap | **是**，但客户端**已知**：`features` 无回显 → 降级为"本会话完整性未保证"并上报 `state_incomplete` |
| 新（有 Gap） | 旧（不声明） | 成功（WS 侧规则 5.2 允许） | 首个 Gap → `GoingAway(SUBSCRIBER_OVERFLOW)` + 关连接 | **否**（失败显式） |
| 新（有 Gap） | 新（声明） | 成功，回显 `gap-frames` | 写入并投递 Gap 帧 | **否** |

补充两条：

- 矩阵第一行的"是"是**存量缺陷**，不是本设计引入的回归；它在 M3.4 之前不存在可部署的旧服务端。
- 混合连接（同一时刻新旧客户端并存）不会互相影响：Gap 是**全局**写入环的（pump 单写者），而"是否投递/是否升级为关连接"是**每连接**判定（session）。因此新客户端的重同步不会被旧客户端的存在干扰。

---

## 6. 问题四：重同步流程与无快照

### 6.1 一个被忽略的协议缺口

`confirmed`。`Welcome` 只有 `replayed_from`（`events.proto:178-181`），**没有"重放到哪里结束"**。而重放帧是先于实时帧、在同一连接上顺序写出的（`session.rs:395-407` 循环写 `missed`，之后才进入主循环）。客户端无法区分"这条是重放补发的"还是"这条是新产生的"，也就无法定义 `replay_pending → live` 的转换点。

`design recommendation`：`Welcome` 增加

```proto
// 本次重放的最后一帧序号；0 表示无重放。客户端处理到 sequence >= replayed_through
// 之后即进入 live。服务端在握手时以当时的 last_sequence 取值。
uint64 replayed_through = 9;
```

登记为 **AUD-17**（`confirmed` 缺口）。

### 6.2 无快照时不得声称"已恢复"

`confirmed`。`system.proto:101-111` 只有 `GetVersion` / `Negotiate` / `GetHealth` / `Ping` / `Echo` / `StreamHealth`，**没有任何快照 RPC**。

因此：

- 客户端清零 `resume_after` 后重连，得到的只是**环中剩余的那一段尾部**，起点由 `evicted_before` 决定，不是流起点。
- 它补不回 Gap 之前的状态，也补不回丢弃的 `lost_count` 条事件。
- **无状态事件**（`Log` / `Health` / `Lifecycle`）在缺失后仍然自洽——丢了几条日志不会使后续日志错误。
- **有状态事件**（`OrderStatus` 及未来的组合/持仓快照）在缺失后**无法自洽**——后续事件是相对前态的增量，缺一段就永久错位。

今天的生产事件只有前一类（`channel_of` 只映射 `Log`/`Health`/`Lifecycle`，`channels.rs:63-72`；`OrderStatus` 无生产者），所以"清空重来"在 M3 是可接受的。**但这不能写成通用结论**：一旦 `Orders` 频道上线，当前恢复流程必须改为"等快照"。

### 6.3 客户端状态机（六态）

`design recommendation`。状态定义与迁移：

```text
状态
  connected           TCP/WS 已建立，Hello 已发出，等待 Welcome
  replay_pending      已收到 Welcome，正在消费重放帧（sequence <= replayed_through）
  resync_required     已判定位置不可信（三种原因之一）
  state_incomplete    本地状态被判定为不完整，且无快照可补
  awaiting_snapshot   等待快照 RPC（当前不可达）
  live                已越过重放，正在消费实时帧，完整性未受损

迁移
  connected        --Welcome(resync_required=false, replayed_through>0)--> replay_pending
  connected        --Welcome(resync_required=false, replayed_through=0)-->  live
  connected        --Welcome(resync_required=true)-->                       resync_required
  replay_pending   --任意帧 sequence >= replayed_through-->                 live
  replay_pending   --收到 Gap 帧-->                                          resync_required
  live             --收到 Gap 帧-->                                          resync_required
  live             --GoingAway-->                                           connected（重连后）
  resync_required  --本地动作：清零 resume_after、冻结旧位置、通知消费者-->   state_incomplete
  state_incomplete --重新连接并完成握手-->                                   replay_pending | live
  state_incomplete --快照 RPC 可用-->                                        awaiting_snapshot
  awaiting_snapshot--快照应用完成，resume_after = snapshot_sequence-->        replay_pending
  state_incomplete --同一次连接内再次收到 Gap-->                             state_incomplete（幂等，不重复通知）
```

三条约束：

- **`resync_required → live` 不存在直接迁移。** 必须经过 `state_incomplete`，否则"通知消费者"这一步会被跳过（这正是 D-30 的缺陷形态）。
- **无快照时 `state_incomplete` 是终态**（就本会话而言），只能靠"重新连接 + 接受部分历史"离开。必须如实向上层报告，不得宣称已恢复完整状态。
- **重复 Gap 幂等**：`state_incomplete` 下再收到 Gap 只更新 `lost_total`，不重复触发消费者回调，避免重连风暴。

### 6.4 重连期间再次 Lagged

`design recommendation`。重连不是瞬时的：客户端可能在 `state_incomplete` 停留一段时间，期间服务端继续丢失。处理方式是**单调累加 + 只认最新水位**：

- 每次重连都以**当时**的 `gap_watermark` 重新判定，旧的水位结论不缓存。
- 客户端在 `state_incomplete` 期间收到的新 Gap 只增加"本次会话累计丢失"，不改变状态。
- 反复进入 `resync_required` 的唯一入口是"清零后重连仍命中规则 4"。规则 1（`resume_after == 0 → resync=false`）已经切断了这条回路：清零后重连不会再被要求重同步。

### 6.5 避免旧事件覆盖新状态 / 避免重复应用

`design recommendation`。两条都与状态机绑定：

- **旧事件覆盖新状态**：`state_incomplete` 期间必须**冻结**（不是清空）旧位置并丢弃所有在途帧。冻结是为了保留 `lost_total` 等诊断信息，同时禁止其参与任何状态写入。
- **重复应用**：客户端绝不能把 `resume_after` 设成"清零前的旧值"。清零即 `0`，重连后 `Fresh` 分支只回放环尾；即使该尾部与"已应用过的部分"重叠，也因 `state_incomplete` 期间已丢弃本地状态而不会重复累加。

---

## 7. 单写者与并发约束

### 7.1 职责归属

`confirmed`（现状）+ `design recommendation`（Gap 部分）。

| 动作 | 唯一执行者 | 依据 |
| --- | --- | --- |
| 从 EventBus 读事件、检测 `Lagged` | pump 任务 | `pump.rs:38-49` |
| 创建并写入 Gap | pump 任务，同一个 `record_and_publish` 临界区 | 本文新增 |
| 分配 `sequence` | `Journal::push` / `Journal::reserve`（同一 `Mutex`） | `hub.rs:104-133` |
| 维护 `gap_watermark` | `Journal::push` | 本文新增 |
| 投递/过滤帧 | 各会话任务（只读 `Journal`） | `session.rs` |

### 7.2 六条并发不变式

```text
C-1  Gap 只能由 pump 通过 journal.record_gap() 写入；会话任务永不写环。
C-2  Gap 的写入与 last_sequence、entries、evicted_before、gap_watermark 的更新
     处于同一个 &mut self 临界区（现有 Mutex 已保证）。
C-3  Gap 必须在检测到 Lagged 的同一次迭代内、读取下一条事件之前写入。
C-4  不合并多个 Gap：Gap 之间必然间隔至少一条正常条目或被淘汰，合并会丢失
     各自的位置（见时间线 B 的 after_sequence=4）。
C-5  gap_watermark 单调不减，不随 entries 淘汰而回退。
C-6  会话任务可以调用 reserve()（推进计数器），但该操作不得影响任何完整性判定。
```

### 7.3 三类终止条件的处理

| 事件 | 处理 |
| --- | --- |
| EventBus 关闭（`RecvError::Closed`） | pump 退出（`pump.rs:50`），不再产生新 Gap；已有 `gap_watermark` 保留至进程结束 |
| Journal 淘汰 | 抬高 `evicted_before`，`gap_watermark` 不变（C-5） |
| Epoch 变化 | 仅发生在进程重启：全新 `Journal`，`gap_watermark = 0`，`last_sequence = 0`，`evicted_before = 0`；旧 epoch 的位置由规则 2 拒绝 |

---

## 8. D-30 客户端处理设计

### 8.1 现状（`confirmed`）

| 触发 | 现有处理 | 位置 |
| --- | --- | --- |
| Epoch 变化 | 清零 `lastSequence`、告警、`onResync(epoch)` | `pushChannel.ts:358-367` |
| `Welcome.resync_required = true` | **只拼进日志字符串**，不清位置、不通知 | `pushChannel.ts:375` |
| Gap 帧 | 归为 `ignore`，静默丢弃 | `frames.ts:216-217`、`pushChannel.ts:404-405` |

两条触发路径的恢复契约**不一致**，且 `resyncRequired` 那条根本未实现。

### 8.2 统一契约

`design recommendation`。抽出单一入口：

```ts
type ResyncCause = "epoch-changed" | "gap-frame" | "replay-unavailable";

private mustResync(cause: ResyncCause, detail: { lostTotal?: bigint; epoch?: string }): void
```

必须完成五件事，缺一即视为未实现：

```text
R-1  冻结旧位置：把 lastSequence 复制到 frozenPosition，然后 lastSequence = 0n
     （冻结而非丢弃，用于诊断与上报；0 保证重连走 Fresh 分支，不触发规则 4 死循环）
R-2  丢弃在途：清空已排队未应用的事件缓冲
R-3  通知上层：options.onResync({ cause, frozenPosition, lostTotal, epoch })
R-4  迁移状态：setState("resync_required") → 立即 setState("state_incomplete")
R-5  明确重连：按现有退避策略重连，Hello 携带 resume_after = 0、旧 epoch 丢弃
```

三类原因只影响 `detail`，不影响上述五步——这是"一致契约"的含义。

### 8.3 Gap 与 `resync_required` 的差异

`design recommendation`。二者都导致重同步，但携带的信息不同，上层必须能区分：

| 来源 | 已知信息 | 允许的宣称 |
| --- | --- | --- |
| `Welcome.resync_required` | 服务端拒绝了重放请求（原因可能是 L-3 或 L-4） | "位置不可用，需重新开始" |
| Gap 帧 | 位置可用，但 `after_sequence` 之后丢了 `lost_count` 条 | "**流有洞**，少于 N 条事件未被观察" |
| `features` 无回显 | 对端不会报告空洞 | "本会话完整性**未保证**（可能静默缺失）" |

第三行是新增的，也是唯一能让新客户端在旧服务端上保持诚实的手段。

---

## 9. 20 项测试矩阵

`design recommendation`。**全部为待实现用例，本文一条都未运行。** 表中"wm"指 `gap_watermark`，"last"指 `last_sequence`。

| # | 用例 | 前置 | 操作 | 预期 Journal | 预期 `replay_after` | 预期客户端 | 失败断言 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 正常连续重放 | 环内 5 条，无 Gap | `replay_after(2)` | last=5, wm=0 | `Messages([3,4,5])` | live，无重同步 | 返回条数≠3 |
| 2 | 单次 Lagged | 先 2 条，再 `Lagged(3)`，再 1 条 | `replay_after(0)` | entries=[1,2,3(gap),4], wm=3 | `Fresh`，含 gap | state_incomplete | 环中无 Gap 帧 |
| 3 | Gap 前存在正常消息 | 同时间线 A | `replay_after(2)` | wm=3 | `Unavailable` | resync_required | 返回 UpToDate |
| 4 | 两次 Lagged 中间有事件 | 同时间线 B | `replay_after(4)` | wm=5 | `Unavailable` | resync_required | `4` 被判为已越过 gap2 |
| 5 | Gap 后无新事件 | 同时间线 C | `replay_after(1)` | entries=[1,3], wm=3 | `Unavailable` | resync_required | 返回 `Messages([gap])` 而非 Unavailable |
| 6 | resume 在 Gap 前 | wm=3 | `replay_after(1)` | — | `Unavailable` | resync_required | 无 resync |
| 7 | resume 在 Gap 区间内 | 时间线 C，控制帧占 2 | `replay_after(2)` | wm=3 | `Unavailable` | resync_required | 规则 4 未生效 |
| 8 | resume 在 Gap 后 | 时间线 A | `replay_after(3)` | wm=3 | `Messages([4])` | live | 误报 resync |
| 9 | Gap 被淘汰 | 容量 2，写入 `[e1,gap,e2,e3]` | `replay_after(1)` | wm 仍为 gap 的 seq | `Unavailable` | resync_required | wm 随淘汰回退 |
| 10 | Gap 与普通消息同时淘汰 | 同上，`evicted_before > after_sequence` | `replay_after(1)` | wm 不变 | `Unavailable` | resync_required | 两个判定顺序颠倒 |
| 11 | Epoch 不一致 | `resume_after>0` 且 epoch 不同 | `replay_after(5)` | — | `Unavailable{oldest}` | resync（cause=epoch） | 规则 2 被规则 4 抢先 |
| 12 | 多频道下 Gap 不被过滤 | `granted={LOG}` | 重放含 Gap | — | Gap 出现在结果中 | 收到并重同步 | Gap 被 `keep` 判 false |
| 13 | 旧客户端不支持 Gap | 服务端新、客户端无 `features` | 产生 Lagged | 环中出现 Gap | 服务端投递前判定不支持 | 收到 `GoingAway(SUBSCRIBER_OVERFLOW)` | 客户端收到 Gap 帧后被 `ignore` |
| 14 | 新客户端支持 Gap | `features=["gap-frames"]` | 产生 Lagged | 同上 | Gap 正常投递 | resync_required | `Welcome.features` 未回显 |
| 15 | `Welcome.resync_required` 处理 | 服务端拒绝重放 | 收到 Welcome(resync=true) | — | — | 冻结位置、`onResync` 被调用、状态 `state_incomplete` | 仅写日志（当前缺陷） |
| 16 | Gap 帧客户端处理 | 已 `live` | 收到 Gap | — | — | 同上五步 R-1..R-5 | 归为 `ignore` |
| 17 | 重连过程中再次 Lagged | 客户端 `state_incomplete` | 期间再产生 Lagged | wm 再抬高 | — | 只累加 `lostTotal`，状态不变 | 重复触发 `onResync` |
| 18 | EventBus 关闭 | 订阅端被 drop | pump 收到 `Closed` | 不再新增条目 | — | `ServerShutdown`，无新 Gap | pump panic |
| 19 | 多个 Gap 排序与范围 | 时间线 B + 第三次 Lagged | `replay_after(0)` | 三个 Gap 按位次递增 | 顺序递增、`after_sequence` 各自锚定 | 只报一次重同步 | 顺序错乱或合并 |
| 20 | 单写者序号一致性 | 并发：pump 写事件 + 10 会话发 Ping | 持续 1000 次 | `entries` 序号严格递增且互不重复 | 全部可解析、无重复 | — | 出现重复/回退序号 |

**关于用例 1 — 8 的执行方式**：`replay_after` 的判定可在 `crates/engine-server/src/ws/hub.rs` 的 `#[cfg(test)] mod tests` 内直接构造（现有 20 个单测已在此文件），无需起进程。用例 12 — 18 需要 `crates/engine-server/tests/push_channel.rs` 级别的进程内会话。用例 20 属并发压力，建议放 `real_process.rs`。

---

## 10. 后续任务拆分

`design recommendation`。**均未开始。** 依赖用 `→` 表示"必须先完成"。

### D-13-A · Journal Gap 数据模型与序号语义
- 依赖：无
- 影响：`crates/engine-server/src/ws/hub.rs`、`proto/quant/v1/events.proto`（新增 `Gap`、`GapReason`、`ServerMessage.body` 第 13 项、`Hello.features`、`Welcome.features`/`replayed_through`）
- 内容：`gap_watermark` 字段；`record_gap(after, lost, reason)`；`push()` 内更新水位；`Replay` 枚举新增 `Fresh` 分支
- 测试：矩阵 1、2、9、10、19、20
- 验收：`cargo test --workspace` 全绿；新增用例覆盖 I-2 不变式

### D-13-B · Lagged 检测与单写者 Gap 写入
- 依赖：D-13-A
- 影响：`crates/engine-server/src/ws/pump.rs`
- 内容：`Lagged` 分支改为 `journal.record_gap(...)` 后继续泵；保持 C-3 顺序
- 测试：矩阵 2、4、19
- 验收：pump 不 panic；Gap 出现位置满足 I-1

### D-13-C · `replay_after` 完整性判定
- 依赖：D-13-A
- 影响：`crates/engine-server/src/ws/hub.rs`、`session.rs`（`handshake` 的 `match`）
- 内容：实现 §4.3 的七条有序判定；`resume_after==0 → Fresh`
- 测试：矩阵 3、5、6、7、8、11
- 验收：判定顺序有专门用例守护（尤其规则 4 在规则 5 之前）

### D-13-D · 频道过滤绕过与能力门（本轮新增）
- 依赖：D-13-A
- 影响：`session.rs`（`message_channel`、`message_in`、`replay_after` 的闭包）
- 内容：`is_control` 谓词；Gap 不受 `granted` 约束；不支持能力的客户端在首个 Gap 时 `GoingAway`
- 测试：矩阵 12、13、14
- 验收：任意 `granted` 组合下 Gap 均不被过滤（表驱动）

### D-30-A · 客户端 `resync_required` 处理
- 依赖：无（可并行）
- 影响：`web/src/api/pushChannel.ts`
- 内容：抽 `mustResync(cause, detail)`；R-1..R-5 全实现
- 测试：矩阵 15
- 验收：`onResync` 被调用、`lastSequence === 0n`、状态进入 `state_incomplete`

### D-30-B · Gap 帧客户端处理
- 依赖：D-13-A 的 proto、D-30-A
- 影响：`web/src/api/frames.ts`（新增 `kind: "gap"`）、`pushChannel.ts`
- 内容：`classify` 识别 `gap`；交给 `mustResync("gap-frame")`
- 测试：矩阵 16
- 验收：不再落入 `ignore`

### D-30-C · 客户端状态机与旧位置失效
- 依赖：D-30-A、D-30-B
- 影响：`pushChannel.ts`、`web/src/models.ts`（若需暴露状态）
- 内容：§6.3 六态机；`replayed_through` 驱动的 `replay_pending → live`
- 测试：矩阵 17；状态迁移表驱动
- 验收：`resync_required → live` 不存在的断言成立；重复 Gap 幂等

### D-28 · Linux CI 最小覆盖
- 依赖：无（可并行）
- 影响：`.github/workflows/ci.yml`
- 内容：新增一个 `ubuntu-latest` job，仅 `cargo test --workspace`，显式 `apt-get install -y protobuf-compiler`；Windows 四 job 不动
- 测试：该 job 本身
- 验收：至少一个含 `#[cfg(unix)]` 的用例在 Linux 上真实执行（`tests/real_process.rs:38,237,711`）

### Snapshot-RPC（独立立项）
- 依赖：D-13 全部完成
- 见 §11

---

## 11. 快照 RPC：独立立项建议

`design recommendation`。**不建议纳入 M3，也不建议与 D-13 合并。**

**必要性**：D-13 只解决"发现流不完整"。一旦 `Orders` 频道上线，客户端发现不完整之后**没有任何办法**恢复正确状态——见 §6.2。当前可接受只是因为生产事件全部无状态。

**最小形态草案**（仅示意边界，不是定稿）：

```proto
service SnapshotService {
  // 在服务端选定的一个序号上给出各频道的当前状态，供客户端建立新起点。
  rpc GetSnapshot(GetSnapshotRequest) returns (GetSnapshotResponse);
}
message GetSnapshotResponse {
  uint64 snapshot_sequence = 1;   // 快照对应的流位置
  repeated ChannelState states = 2;
}
```

三条必须成立的性质（否则等于没做）：

1. **原子性**：`snapshot_sequence` 与状态内容必须在同一临界区取得，不得"先读状态再读序号"。
2. **可衔接**：客户端应用快照后必须能从 `snapshot_sequence + 1` 继续重放，且其间不得有洞。若环已淘汰到 `snapshot_sequence` 之前，该快照作废并重取。
3. **与 Gap 的关系**：快照只能修"客户端状态"，不能修"流曾丢帧"这一事实；`Gap` 仍必须报告。

**立项门槛建议**：`Orders` 频道出现第一个真实生产者之前完成设计，之后完成实现。在它落地前，`state_incomplete` 必须保持为对外可见的终态。

---

## 12. 残余风险与未决问题

| # | 风险 | 标签 | 影响 | 处置 |
| --- | --- | --- | --- | --- |
| 1 | Gap 帧本身被淘汰后 `lost_count` 不可见 | `confirmed` | 只影响诊断精度，不影响正确性 | 接受；`gap_watermark` 保留 |
| 2 | 无快照时有状态频道无法恢复 | `confirmed` | `Orders` 上线后为阻断级 | 见 §11 立项 |
| 3 | `resume_after==0 → resync=false` 改变既有测试期望 | `confirmed` | 需同步改一条测试 | 在 D-13-C 内一并处理并说明理由 |
| 4 | WS 与 gRPC 版本规则不一致（AUD-15） | `confirmed` | 能力协商必须独立于版本 | D-13-D 之前先对齐或明确记录 |
| 5 | 旧客户端（1.0 无 `features`）只能被关闭，无法被修复 | `confirmed` | 存量不可用 | 当前无部署，可接受 |
| 6 | 本文全部结论未实现，未经运行验证 | `confirmed` | 设计风险 | 实现阶段以 §9 矩阵为准 |
| 7 | Windows/macOS 上 `broadcast` 时序是否有差异 | `insufficient evidence` | 未知 | 无 CI 于 unix；本轮无法验证 |
| 8 | `Lagged(skipped)` 的计数是否严格等于被覆盖条数 | `suspected` | 影响 `lost_count` 语义 | 实现时以 `tokio` 文档为准并加断言 |
| 9 | 事件总线未来跨进程（ADR-0008 的 M4 议题）后，`Lagged` 语义可能改变 | `insufficient evidence` | 设计可能需重做 | 留 M4，届时重审本文 |

**未决问题（需人工裁决）**：

- **Q-1**：是否接受"旧客户端在首个 Gap 时被强制断开"（§3.5 方案 β）。替代方案是允许其继续（保持存量缺陷）。
- **Q-2**：`resume_after == 0` 时 `resync_required=false` 是否批准（§4.3 规则 1）。它会改变一条既有测试的期望。
- **Q-3**：`Hello.features` 用 `repeated string` 还是位掩码 `uint64`。文本更易扩展、更难压缩；位掩码更省字节但需要集中登记位号。本文倾向前者。
- **Q-4**：是否在 D-13 落地前先修 AUD-15（WS/gRPC 版本规则不一致）。

---

## 13. 证据标签汇总

| 标签 | 条目 |
| --- | --- |
| `confirmed` | P-1..P-4、R-1、L-1..L-4、§3.1 过滤缺陷、§5.1 故障链、§5.2 版本规则不一致、§6.1 缺 `replayed_through`、§6.2 无快照 RPC、§8.1 三条现状、§12 风险 1/2/3/4/5/6 |
| `design recommendation` | §3.2–3.5、§4.2–4.3、§4.5–4.7、§5.3–5.4、§6.3–6.5、§7、§8.2–8.3、§9、§10、§11 |
| `suspected` | §12 风险 8 |
| `insufficient evidence` | §12 风险 7、9 |

未使用 `documentation-only`：本文全部条目或指向代码，或指向明确的未实现建议。
