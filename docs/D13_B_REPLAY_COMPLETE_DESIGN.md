# D-13-B · `ReplayComplete` 设计

> **状态**：**设计完成，未实现。** 本文不声称任何代码、Proto 或测试存在。
> **基线**：`c087c340a5896136ce9ecea1f8dd6b09ea95a209`
> **依据**：[`adr/0016-journal-sequence-model.md`](adr/0016-journal-sequence-model.md)（Accepted）、[`JOURNAL_GAP_PROTOCOL.md`](JOURNAL_GAP_PROTOCOL.md) v3.1 §5
> **范围**：只设计 D-13-B。不实现 Gap（D-13-C）、不改客户端消费位置语义（D-30）、不动 M3.4。
> **配套**：[`D13_B_TEST_MATRIX.md`](D13_B_TEST_MATRIX.md)

---

## 0. 结论速览

1. **ADR-0016 与现有实现不冲突**，方案 D 可以按原样落地。逐条核对见 §2。
2. **当前代码在结构上无法产出 `through`**：`Replay` 的三个出口都没有携带快照水位，`handshake()` 也只返回 `granted`。这不是缺陷，是"尚未实现"（F-1）。实施第一步必须改这个返回形状，而不是在别处重新读一次 `last_sequence`（那会引入漂移）。
3. **`subscribe` 早于快照，重复窗口真实存在；但丢帧在结构上不可能**——§1.3 给出证明。因此 `ReplayComplete.through` 必须能同时充当"重放终止信号"和"去重上界"。
4. **一个灰色地带需要裁决**：是否在服务端顺手丢弃 `sequence <= through` 的实时帧。这能把 AUD-19 在 D-13-B 内关掉，但比 ADR 现有文字更进一步（§4 Q9、§7 R-01）。**未获批准前不实施。**
5. **`contains_gap` 在 D-13-B 中没有代码路径能置为 `true`**。这是刻意的：它与 `Welcome.history_complete` 是两个不同的事实（§4 Q3/Q4）。矩阵中对应项标记为**阻塞于 D-13-C**，不以假绿充数。

---

## 1. 代码路径与实际行为（实测，非注释推导）

### 1.1 握手顺序

```text
session::run()                                     session.rs:106
  bus = frames.subscribe()          ← ① 先订阅广播
  read_hello()                                       session.rs:112
  handshake()
    epoch = journal.epoch()                          session.rs:321
    replay = journal.replay_after(...)  ← ② 后取快照（同锁克隆）
    send(Welcome)                                    session.rs:381
    for frame in missed { send(frame) }              session.rs:401
    return granted                                   session.rs:409
  info!("session established")
  loop { select! { bus.recv() ... } }  ← ③ 才进实时循环
```

三点是**结构保证**，不是约定：

- ① 在 ② 之前 → 任何在 ② 之后发布的帧都进得了 `bus` 队列；
- ③ 在 ① 之后 → 不存在"订阅之前发布、因此永久丢失"的窗口；
- `handshake` 是 `await` 调用的，返回前不可能进入实时循环 → 线上不会有实时帧穿插在 `Welcome` 与重放之间。协议 §5.4 的硬约束**已满足**。

### 1.2 写者顺序

```text
pump::record_and_publish()                         pump.rs:72-75
  message = journal.push(at, body)   ← 取号 + 入环（持锁，返回时已解锁）
  frames.publish(message)            ← 广播
```

先记录后广播，顺序不可反（否则客户端可能先见到后号帧）。两行之间**锁已释放**，因此存在一个"已入环、未广播"的微窗口。它对正确性的影响见 §1.3。

### 1.3 重复窗口：证明

设订阅时刻 `T0`（`:106`）、快照时刻 `T1`（`:322`），`T0 < T1`。任一记录帧 `f`，要么已入环（记为 `push ≤ T1`），要么未入环。

**丢帧不可能。** 若 `f` 不在快照里，则 `push > T1 > T0`，而 `publish` 在 `push` 之后，故 `publish > T0`，`f` 必在该会话的 `bus` 队列中。故"既不在快照、也不在队列"的帧不存在。

**重复可能。** 若 `push < T1`（在快照内）且 `publish > T0`（在队列内），同一帧既被重放、又被实时投递。这就是 AUD-19，也是矩阵 `R-03`/`G-07` 的对象。它的窗口是 `(T0, T1)`，随握手耗时增大而增大——重放帧多、写入慢时窗口更宽。

**推论**：客户端不能靠"实时队列只含新帧"来去重，服务端也不能（除非显式做，见 Q9）。`through` 是唯一可用的上界。

### 1.4 `replay_after` 的四个出口

| 出口 | 触发 | 现有载荷 | 缺什么 |
| --- | --- | --- | --- |
| `Unavailable { oldest }` | epoch 不匹配 / `resume_after > last_sequence` / 且非 Fresh 且 `resume_after < evicted_before` | `oldest` | `through` |
| `UpToDate` | `resume_after == last_sequence` | **无** | `through`、`first_available` |
| `Messages { messages, history_complete }` | 其余 | 帧 + 布尔 | `through`、`first_available` |
| （Fresh 短路） | `resume_after == 0` | 走 `Messages`，`history_complete` 可为 false | 同上 |

`history_complete` 已在 `Messages` 里算出（`hub.rs`，`resume_after >= evicted_before`），但 `Unavailable` 与 `UpToDate` 拿不到 `first_available_sequence`。因此 §8 第 2 步必须把三出口收敛成一个带水位的结构体。

### 1.5 与文档直接冲突/易误用的地方

| 编号 | 事实 | 影响 |
| --- | --- | --- |
| **F-1** | `Replay` 无 `through`；`handshake` 返回 `BTreeSet<i32>` | 实施必须先扩结构，否则只能二次读 `last_sequence`（漂移风险） |
| **F-2** | `events.proto:125-126` 注释仍写 "1-based and strictly increasing per connection stream" | **已失真**（D-13-A 后控制帧为 0，且 §1.3 允许同帧重投）。本轮禁改 `proto/`，登记为实施期首项修正 |
| **F-3** | `Welcome.replayed_from`（字段 6）是"本次重放**首帧**序号"，不是边界 | 与 `through` 不是同一事实的两个副本（有 channel 过滤时二者不可互推）。它不是 D-12 撤回对象的复活，但注释必须写明，防止被当成边界用 |
| **F-4** | `message_in()`（`:573`）与 `keep` 闭包（`:322`）是同一谓词 | 重放与实时的可见性判据一致，`replayed` 与线上可观察帧数可对齐 |
| **F-5** | `frames.ts:216` `default: { kind: "ignore" }` | 旧/现客户端会**静默丢弃** `ReplayComplete`。这不是缺陷，是 D-13-B 的服务端行为不破坏既有客户端的依据；但意味着 D-13-B 单独上线**不改变任何用户可见行为** |
| **F-6** | `pushChannel.ts:410-417` `advanceTo` 只前移、无去重 | `onEvent` 对重复帧会被调用两次。AUD-19 的客户端侧修复属 D-30（§6） |

---

## 2. ADR-0016 逐条核对

| 决策 | 与实现的关系 | 本轮 |
| --- | --- | --- |
| D-1 正序号唯一来源 `push()` | 已满足（D-13-A） | — |
| D-2 六类控制帧 `sequence == 0` | 五类已验证；`ReplayComplete` 待建 | 设计见 §3 |
| D-3 删 `reserve()` | 已满足 | — |
| D-4 Fresh 先于淘汰判定 | 已满足（`hub.rs` 注释标 AUD-18） | — |
| D-5 `sequence == 0` 语义 | 已落地，协议 §9.7.0 三类帧 | 引用不重述 |
| D-6 `first_available ≡ evicted_before + 1` | 已满足 | `Welcome` 新字段取其值 |
| D-7 能力走 `features` | 未实现 | 属 D-13-C/D-13-E，本轮不碰 |
| D-12/D-12a 重放边界唯一真值是 `through` | 待实现 | 全文围绕它 |
| 方案 A/B/C 已否决 | — | 未复活 |

**无需要变更的 ADR。** 本轮不修改 ADR-0016。

---

## 3. `ReplayComplete` 协议定义

### 3.1 消息（草案，未落地）

```proto
// proto/quant/v1/events.proto（草案，本轮不修改该文件）
message ReplayComplete {
  uint64 through   = 1;
  uint32 replayed  = 2;
  bool   contains_gap = 3;
}

message Welcome {
  // ... 既有 1..7 不变
  // 8  reserved：features（D-13-C）
  // 9  永久保留：撤回的 replayed_through，编号不复用
  uint64 first_available_sequence = 10;
  bool   history_complete         = 11;
}

message ServerMessage {
  // ... 既有 4..12 不变
  quant.v1.common.Gap gap = 13;    // D-13-C
  ReplayComplete replay_complete = 14;
}
```

编号依据：`ServerMessage.body` 现占 4–12（`events.proto:132-143`），`Welcome` 现占 1–7（`:168-185`）。13/14 与 8/10/11 均空闲，9 不复用。

### 3.2 字段表

| 字段 | 类型 | 语义 | 可否为零 | 约束 | 与正序号关系 |
| --- | --- | --- | --- | --- | --- |
| `through` | `uint64` | 本连接重放快照的 `last_sequence`；"服务端已把 Journal 覆盖到 `through` 为止" | 可以（服务端从未 push 过任何帧） | `through >= resume_after`，**唯一例外**：resync 且 epoch 不匹配时 `through` 可小于 `resume_after`（客户端必须接受回退） | 与正序号同域；`through == 0` 当且仅当本进程尚无任何记录帧 |
| `replayed` | `uint32` | 本连接**实际写出**的重放帧数（已过 channel 过滤），不含 `Welcome`/`ReplayComplete` 自身 | 可以（空重放） | `0 <= replayed <= journal_capacity`，默认容量 512，不会溢出 `uint32`（需断言） | 与正序号无等式关系：`replayed` 计的是**发送了多少**，不是**收到多少号** |
| `contains_gap` | `bool` | 本次重放区间 `(resume_after, through]` 内**是否含 `Gap` 帧** | 可以为 false | 只能由"重放帧序列里出现 `Gap`"置 true；**不得**由 `history_complete == false` 推导（Q3/Q4） | 与正序号无关；Gap 自身带正序号（D-13-C） |

**帧分类**（沿用协议 §9.7.0，不重述）：本消息属**① 连接私有控制帧**——`sequence = 0`、不入 `EventJournal`、不参与 replay、不推进客户端 Journal 位置、不计入 Gap。

### 3.3 不变量

| 编号 | 不变量 | 违反后果 |
| --- | --- | --- |
| **I-1** | 每条完整握手的连接**恰好**写出一次 `ReplayComplete`（含空重放、含 resync） | 客户端永远停在 `replay_pending` |
| **I-2** | `ReplayComplete` 写在**所有**重放帧之后、`run()` 进入 `select!` 之前 | 实时帧穿插 → 边界失去意义 |
| **I-3** | `through` 与 `messages` 在**同一次持锁**内取值 | 静默丢一帧（见 `TECHNICAL_DEBT.md` §3ter.1） |
| **I-4** | 帧写出失败即终止连接，**不得**补发 `ReplayComplete` | 客户端会以为重放完整 |
| **I-5** | `ReplayComplete` 的构造只读一个变量（`through`），不重新查 Journal | 边界与去重上界漂移 |
| **I-6** | 旧客户端把未知 oneof 丢进 `ignore` 而**不无界等待** | 已由 F-5 保证：现有客户端不解析 `body` 未知分支即返回，不阻塞 |

**I-6 的边界**：`frames.ts` 的 `default` 覆盖未知分支，因此旧客户端会忽略 `ReplayComplete` 并继续。这意味着**新服务端 + 旧客户端不会断线**，也不会收到终止信号——这与今天的行为一致，属可接受的回退。

### 3.4 发送时序

```rust
// handshake() 内（伪代码；未实现）
let outcome = journal.replay_after(...);      // 同一把锁内取 messages + through + first_available
let welcome = build_welcome(&outcome);        // sequence = 0
send(socket, welcome).await?;
for frame in &outcome.messages {
    send(socket, frame).await.map_err(...)?;   // 失败 → 直接断开，不补发
}
send(socket, replay_complete(&outcome)).await.map_err(...)?;   // sequence = 0，见 I-1
Ok(HandshakeOutcome { channels: granted, through: outcome.through })
// —— 到此才允许进入实时循环（I-2）
```

`run()` 目前就等到 `handshake()` 返回才进循环（`session.rs:130` → `:140`），I-2 无需额外机制，但必须保留注释以防将来改成后台任务。

### 3.5 状态跃迁（客户端视角）

| 条件 | `Stream` | `Application` |
| --- | --- | --- |
| `ReplayComplete` 且 `contains_gap == false` 且 `resync_required == false` | `complete` | 由 `history_complete` 决定：true → `complete`，false → `incomplete` |
| `ReplayComplete` 且 `contains_gap == true` | `incomplete` | `incomplete` |
| `ReplayComplete` 且 `resync_required == true` | `incomplete` | `incomplete` |

第二行是矩阵 `R-04` 的依据：**含 Gap 的重放不得把流标记为 complete**——Gap 是"这段流有洞"，与"历史被淘汰"（`history_complete`）不是一回事。这也是 `contains_gap` 不能由 `history_complete` 推导的第二个理由（第一个见 Q4）。

---

## 4. 十个核心问题

### Q1 `through` = 快照水位，还是实际覆盖的最后一帧？

- **代码事实**：`Replay::Messages` 的最后一帧可能远小于 `last_sequence`——channel 过滤会跳过整段（`hub.rs` 的 `keep`），`replay_after` 也不返回 `last_sequence`（F-1）。
- **推荐**：`through` = 快照时刻的 `last_sequence`（全局水位），**不是**最后一帧发送序号。
- **理由**：① `through` 同时是去重上界。若取"最后一帧"，`T1` 之后到该帧之间的已发布帧（属于未订阅 channel）不在重放里，客户端位置会停在旧值，下次重连只会在同一批无关帧上反复空转。② ADR D-12 已定义此语义，§5.2 明写"不是 `through` 之前的帧你都收到了"。③ 取水位是单调的，不随过滤结果抖动。
- **代价**：客户端可能"推进越过未订阅 channel 的帧"。若它在同一连接中途 `Subscribe` 新 channel，`(through, 现在]` 之外的更早帧永远拿不到——但**今天也拿不到**（重放只在握手发生一次），故不构成回归。
- **风险**：epoch 不匹配时 `through < resume_after`，客户端必须容忍位置回退（`resync_required` 已要求丢弃缓存）。
- **未解决**：`Subscribe` 后新 channel 无回填，属既存语义，登记于 §7 R-03。

### Q2 `replayed` = 实际发送，还是理论应发？

- **代码事实**：`messages` 是过滤后克隆（`hub.rs`），长度即实际发送数。
- **推荐**：实际写出数。
- **理由**：它是诊断字段，用来回答"这次握手发出了多少帧"。理论数在客户端无法验证，在服务端需要重新扫环（多一次遍历、且与 I-3 冲突）。
- **代价**：`replayed == 0` 同时覆盖"没有可重放"和"有但全被过滤"，客户端无法区分。可接受：这两者对客户端的行为相同（都没有待应用帧）。
- **未解决**：是否另加 `matched_but_filtered`？建议不加——诊断价值低于第二个真值的维护成本。

### Q3 `contains_gap` 是否只反映本次重放？

- **推荐**：是。只描述 `(resume_after, through]` 内的 `Gap` 帧。
- **理由**：`Gap` 是 Journal 里的**普通正序号帧**（D-13-C），它出现在重放里就该被报出来；`history_complete` 描述的是"重放区间**之前**被淘汰"，两者位置不同、补救方式不同（前者重同步，后者接受不完整）。
- **代价**：D-13-B 中该字段恒为 false（`Gap` 尚不存在），看上去"死字段"。这是**刻意的**：先定契约再落地，避免 D-13-C 再改一次 Proto。
- **未解决**：矩阵 `R-04` 在 D-13-B 内**无法执行**，标记为阻塞于 D-13-C（见测试矩阵 `RB-12`）。不以"临时让 fresh+淘汰 置 true"制造假绿。

### Q4 `history_complete` 如何映射到 `contains_gap`？

- **代码事实**：`history_complete = resume_after >= evicted_before`（`hub.rs`），Fresh 时恒为 `resume_after(0) >= evicted_before`，故 Fresh 且发生过淘汰 → false。
- **推荐**：**不映射**。`history_complete` 进 `Welcome`（字段 11），`contains_gap` 只反映 Gap 帧。
- **理由**：若 `contains_gap := !history_complete`，则 §3.5 第一行会把"Fresh 且历史被淘汰"的流判为 `incomplete`——但它的实时流是连续的，只是没有开头。客户端应显示"状态不完整"，而不是"连接有问题"。混同会让 UI 把两种情况画成一个红点。
- **代价**：客户端需要读两个字段。已由 `Welcome` 承载，不新增往返。
- **未解决**：无。

### Q5 Fresh 短路是否发送 `ReplayComplete`？

- **推荐**：**发送**。`through` = 快照水位，`replayed` = 实际帧数，`contains_gap` = false。
- **理由**：终止条件必须唯一。Fresh 不是"不需要终止信号"，而是"不需要 resync"。若 Fresh 不发，客户端要多一条"我是 Fresh 所以我自己认为结束了"的规则，而这条规则在"Fresh 且环为空"时不产生任何可观测帧，客户端只能靠"等不到帧"超时来判定结束——那会把"重放很慢"和"已经结束"混成一件事。
- **代价**：每次新连接多一帧（几十字节）。可接受。
- **风险**：`RESYNC` 路径（`Unavailable`）同样必须发（I-1），此时 `replayed = 0` 且 `resync_required = true` — **两个信号不重复**：`resync_required` 说"你的缓存作废"，`ReplayComplete` 说"重放结束"。
- **未解决**：无。

### Q6 是否必须在所有重放帧之后？

- **推荐**：**是**，且由结构保证（I-2），不靠约定。
- **理由**：它是"边界值"，本身就是终止信号；若允许后续重放帧，`through` 立刻变成谎言。
- **代价**：无（现有 `handshake` 已是同步返回）。
- **未解决**：若将来自动化重放（后台任务），必须同步改造终止信号，否则 I-2 破裂。已在 §8 步骤里写死"不得改为后台任务"。

### Q7 `ReplayComplete` 与实时事件之间的边界如何保证？

- **推荐**：`through` 即边界。判据只有一条：`sequence > through` 的帧属于实时阶段，`<= through` 的帧属于重放阶段（已在重放里发过，或按 channel 过滤主动跳过）。
- **理由**：§1.3 证明不会丢帧，因此"≤ through 的帧要么已发、要么不该发"，边界闭合。
- **代价**：客户端必须实现这一条（D-30）。在 D-30 完成前，重复帧仍会到达 `onEvent` 两次。
- **未解决**：服务端是否代劳（Q9）。

### Q8 是否需要固定重放水位（snapshot watermark）？

- **推荐**：**需要**，且与 `messages` 同锁取值（I-3），只取一次，之后不再查 Journal。
- **理由**：`through` 被用于两个用途（终止、去重），若分两次取值会漂移，且漂移方向不可控（第二次更大 → 客户端跳过一段从未收到的帧；更小 → 重复）。
- **代价**：`replay_after` 的返回类型必须扩（F-1），这是本轮唯一"看起来像重构"的改动，实际是必要前提。
- **未解决**：无。

### Q9 重放与实时如何合并，避免重复与遗漏？

- **代码事实**：遗漏不可能（§1.3）；重复窗口存在于 `(T0, T1)`。
- **推荐（分两层，第二层需批准）**：
  1. **必需**：`through` 作为客户端去重上界（D-30）。
  2. **建议**：服务端在实时循环里丢弃 `sequence <= through` 的帧——`handshake` 返回 `through`，循环入口加一次比较。三行代码，把 AUD-19 在 D-13-B 内关掉，且对旧客户端同样生效。
- **理由（第 2 层）**：客户端去重是"防御"，服务端去重是"根治"。ADR 只规定了客户端义务，没有禁止服务端不做无意义的重投。
- **代价（第 2 层）**：会改变一个边角行为——若客户端在握手后立即 `Subscribe` 新 channel，队列里属于该 channel 且 `sequence <= through` 的帧，今天可能"侥幸"被投递，去重后确定不投。以确定性换侥幸，方向正确，但**属行为变更**，故列为需批准项。
- **未解决**：批准与否。不批准则 AUD-19 保持 open，等待 D-30（§6）。

### Q10 现有代码无法保证时应增加什么机制？

- **代码事实**：三项欠缺——`through` 无处可取（F-1）；`ReplayComplete` 无 Proto；`Unavailable` 无 `first_available_sequence` 出口。
- **推荐机制**（按最小侵入排序）：
  1. 把 `Replay` 扩为单一结构体 `ReplayOutcome { resync_required, through, first_available_sequence, history_complete, messages }`，三个出口共用，杜绝"某出口忘带字段"。
  2. `handshake` 返回 `(channels, through)`，供实时循环去重（若 Q9 第 2 层获批）。
  3. `Welcome` 增 `first_available_sequence`、`history_complete` 两个字段。
- **理由**：结构体比枚举更难漏字段；`handshake` 返回值是 I-5 的物理保障（循环拿不到别的 `through`）。
- **代价**：`hub.rs` 现有单测要改断言形状；`session.rs` 的 `match replay` 三臂合并为一次解构。约 60 行净改动。
- **未解决**：无技术阻塞，只等授权。

---

## 5. 边界场景

约定：`W` = 快照水位 `through`；`F` = `first_available_sequence`；`E` = `evicted_before`；`X` = 客户端 `resume_after`。

### A. Fresh（`X = 0`）

| 子场景 | 服务端行为 | 客户端行为 | 序号语义 | 发 `ReplayComplete` | 风险 |
| --- | --- | --- | --- | --- | --- |
| A1 `E == 0`（无淘汰） | 重放 `(0, W]` 过滤后 | 应用全部，位置 → `W` | 连续 | 是，`through=W`、`replayed=n`、`contains_gap=false` | 无 |
| A2 `E > 0`（已淘汰） | **不 resync**（Fresh 短路，AUD-18）；重放 `(0, W]` 但环内已无 `1..E` | 应用可得部分，`Application = incomplete` | 起点不连续：`1..E` 永不可得 | 是，`contains_gap=false`、`Welcome.history_complete=false` | 若客户端把 `history_complete` 当 `contains_gap` 会误判为流损坏（Q4） |
| A3 环为空（`W == 0`） | 无重放帧 | 位置保持 0 | 空 | 是，`through=0`、`replayed=0` | 旧客户端会忽略它；`through=0` 与"无快照"同值，但 `replayed=0` 且后继帧必 `>0` |

### B. 正常恢复（`X` 在保留区间内）

| 子场景 | 服务端 | 客户端 | 序号 | `ReplayComplete` |
| --- | --- | --- | --- | --- |
| B1 有可重放 | 重放 `(X, W]` | 应用，位置 → `W` | 连续 | 是 |
| B2 无（全被过滤） | 重放空 | 位置 → `W`（接受跳过） | 语义连续、可见不连续 | 是，`replayed=0` |
| B3 `X == W` | `UpToDate` | 立即 complete | 无帧 | 是，`replayed=0` |
| B4 `X > W` | `Unavailable` | `resync_required` | 位置回退到 `W` | 是（I-1），`replayed=0` |

### C. 历史不完整（`X < E`，非 Fresh）

| 子场景 | 服务端 | 客户端 | 序号语义 | 发 | 风险 |
| --- | --- | --- | --- | --- | --- |
| C1 `resume_after < evicted_before` | `Unavailable { oldest: F }` | 清缓存，从 `W` 之后接续 | 中间空洞 `(X, E]` 不可补 | 是 | `through < X` 的位置回退 |
| C2 epoch 不匹配 | `Unavailable { oldest: 0 }` | 同上 | 两套序号空间不可比 | 是 | 客户端必须忽略 `resume_after` |

### D. 并发事件

| 时刻 | 是否在快照 | 是否在队列 | 客户端见到 | 结论 |
| --- | --- | --- | --- | --- |
| `publish < T0` | 是（若 `< T1`） | 否 | 仅重放 | 正常 |
| `T0 < push < T1` 且 `publish > T0` | 是 | **是** | 重放一次 + 实时一次 | **AUD-19**；靠 `through` 或 Q9 第 2 层消除 |
| `push > T1` | 否 | 是 | 仅实时 | 正常 |
| 重放进行中发布 | 否 | 是 | 实时，`> W` | 正常（`select!` 未启动，队列积压） |
| 重放刚结束发布 | 否 | 是 | 实时 | 正常 |

### E. 异常

| 场景 | 服务端 | 客户端 | 是否发 `ReplayComplete` |
| --- | --- | --- | --- |
| 重放帧写出失败 | 断开（I-4） | 停在 `replay_pending`，位置未变 | **否** |
| `Welcome` 写出失败 | 断开 | 未进 `replay_pending` | 否 |
| 客户端中途断线 | 会话结束 | 重连重放同一区间（幂等，矩阵 `R-05`） | 否（本次未发） |
| 重放期间 Journal 淘汰推进 | 无影响：`messages` 已在锁内克隆 | 不受影响 | 是 |
| Session 关闭信号 | `GoingAway(Shutdown)` | 正常断线重连 | 否 |
| 客户端重连后 `X == W` | `UpToDate` | complete | 是 |
| 队列 `Lagged` | `GoingAway(SUBSCRIBER_OVERFLOW)` | 重同步 | 否（本次未发） |

**`Lagged` 的时序风险（登记，不修）**：`frame_buffer` 默认 256，而握手期间（含重放发送）不做 `bus.recv()`，积压超过容量即在进入循环后立即 `Lagged`。今天同样存在（无 `ReplayComplete` 也如此），不是 D-13-B 引入，见 §7 R-02。

---

## 6. 与 D-13-C / D-30 的边界

```text
D-13-A（已完成）
   └── D-13-B（本轮设计）
          ├── D-13-C（Gap）      依赖：contains_gap 字段、through 边界、Welcome 新字段
          └── D-30（客户端三水位） 依赖：through 去重上界、Stream/Application 跃迁表（§3.5）
                    └── M3.4（worker 生命周期）
```

| 关系 | 说明 |
| --- | --- |
| D-13-B → D-13-C | `contains_gap` 先在 D-13-B 定契约、恒 false；D-13-C 让它有代码路径。`Gap` 的写入点（pump `Lagged`）与 `through` 无关。 |
| D-13-B → D-30 | 客户端的去重上界与状态跃迁必须由 `through` 驱动。**在 D-30 之前，重复帧仍会到达 `onEvent` 两次**（除 Q9 第 2 层获批）。 |
| D-13-B ↛ D-13-C | 不实现 `Gap` 帧、不动 `features`、不改 `pump`。 |
| D-13-B ↛ D-30 | 不改 `pushChannel.ts` 的 `advanceTo`、不改 `lastSequence` 语义。 |
| 阻塞 | `R-04`（含 Gap 的重放）阻塞于 D-13-C；`R-03`/`G-07` 的客户端侧阻塞于 D-30（服务端侧取决于 Q9 裁决）。 |

---

## 7. 未解决问题与风险

| 编号 | 问题 | 严重度 | 处理 |
| --- | --- | --- | --- |
| **R-01** | 是否允许服务端在实时循环丢弃 `sequence <= through`（Q9 第 2 层） | 中 | **待裁决**。批准 → AUD-19 在 D-13-B 内关闭；不批准 → 保持 open 至 D-30 |
| **R-02** | 握手期间广播积压可触发 `Lagged`，与重放时长正相关 | 中 | 登记；D-13-B 不修（非本轮引入）。缓解候选：握手后重建订阅、按重放帧数放大 `frame_buffer`、Q9 去重降低有效积压 |
| **R-03** | 同一连接中途 `Subscribe` 新 channel 无回填（既存语义） | 低 | 登记；`through` 语义已明确"不代表你都收到了" |
| **R-04** | `contains_gap` 在 D-13-B 恒 false，可能被误读为"永远完整" | 低 | 字段注释 + 本文 §3.2；`R-04` 验收项标注阻塞 |
| **R-05** | `events.proto:125` 注释失真（F-2） | 低 | 实施期首项修正（本轮禁改 `proto/`） |
| **R-06** | `Welcome.replayed_from` 可能被误当边界（F-3） | 低 | 实施期加注释，不删字段（删字段是 Proto 变更） |

---

## 8. 实施计划（**未获授权前不执行**）

| 步 | 动作 | 位置 | 门禁 |
| --- | --- | --- | --- |
| 1 | 修 `ServerMessage.sequence` 注释（F-2）；加 `ReplayComplete` 与 `ServerMessage.replay_complete = 14`；加 `Welcome.first_available_sequence = 10`、`history_complete = 11`。**`gap = 13` 属 D-13-C，本步不加**（§3.1 里的 `gap` 只是预留位示意） | `proto/quant/v1/events.proto` | 三端生成链重跑，`grep` 确认字段号 |
| 2 | `Replay` → `ReplayOutcome { resync_required, through, first_available_sequence, history_complete, messages }` | `crates/engine-server/src/ws/hub.rs` | 现有 hub 单测改形状后全绿 |
| 3 | `handshake` 发 `ReplayComplete`，返回 `through` | `session.rs` | 矩阵 `RB-01…RB-11` |
| 4 | （待 R-01 批准）实时循环丢弃 `<= through` | `session.rs` | `RB-09` |
| 5 | `cargo fmt/clippy/test` + Web/Python/集成回归 | — | 报告实测数字 |

**硬性要求**：步骤 3 不得改成"后台任务边发边进循环"（I-2）；`through` 不得二次读取（I-3/I-5）。

---

## 9. 本设计不声称的事

- 不声称 `ReplayComplete` 已实现、已发上线或已有测试。
- 不声称 AUD-19 已关闭——本节只提供关闭路径（Q9），且第 2 层未获批准。
- 不声称 `contains_gap` 的 true 路径已被验证（阻塞于 D-13-C）。
- 不声称客户端（Web）已能识别 `ReplayComplete`——当前客户端会静默忽略（F-5），这属 D-30。
- 不声称 `Lagged` 期间的积压问题已解决（R-02）。
- 不声称 ADR-0016 需要修改——本轮核对结论是无需修改。
