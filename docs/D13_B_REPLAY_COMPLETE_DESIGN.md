# D-13-B：ReplayComplete 设计（v2）

> 范围：本文件只描述 D-13-B。不实现 Gap（D-13-C）、不改客户端消费位置（D-30）、不动 M3.4。
> 基线：`2aafaa8`（v1）→ 本轮修订基于 `c087c34` + `2aafaa8` 之后的 `main`。
> 代码事实全部来自本轮重读，行号对应当前 `main`。

## 修订记录

| 版本 | 提交 | 变更 |
|---|---|---|
| v1 | `2aafaa8` | 首轮：字段定义、十个问题、边界场景、16 项测试矩阵 |
| v2 | 本轮 | ①修正 `through <= 客户端位置` 的位置语义（部分通道订阅）；②把 `replayed` 锁定到「服务端发送通道写入成功」这一层；③新增 §1.4 与 §4.3 的**广播 Lagged 分析**，推翻 v1「订阅早于快照 ⇒ 不会丢」的完备性主张；④最终裁决 R-01；⑤按 v2 重排测试矩阵 |

v1 中有效的部分（代码路径、协议字段、Fresh 短路、`contains_gap` 与 `history_complete` 的区分）全部保留。

---

## §0 结论速览

1. **协议字段不变**：`ReplayComplete{through=1, replayed=2, contains_gap=3}`，`ServerMessage` 取 **14**（13 留给 D-13-C 的 `Gap`），`Welcome.first_available_sequence=10`、`history_complete=11`。
2. **v1 的核心论证不完整**。`subscribe(T0) < snapshot(T1)` 只证明**次序**（不会有实时帧插进重放中间），**不证明容量**：接收端在重放期间完全不被轮询，而广播环只有 `event_buffer`（默认 256）格、重放最多 `journal_capacity`（默认 512）帧、每帧 `send` **没有超时**。三者叠加，长重放期间溢出是**可构造的**，不是理论风险。
3. **因此 ReplayComplete 的发送条件必须加一条前置**：只有在「重放 + 桥接」把 `last_sequence` 追平、且期间未观察到 `Lagged` 之后，才允许发送成功终止帧；否则必须走失败路径。
4. **R-01 裁定：纳入 D-13-B**，过滤点在实时分支的 `bus.recv()` 之后、`message_in` 之前。
5. **位置语义修正**：`through` 是**全局**水位，可以大于客户端实际收到的最高序号；客户端**可以**把 `resume_after` 推进到 `through`，但**不得**由 `through - received` 推断丢帧。

三个仍未闭合的点（不阻塞设计，阻塞实施完整性）：

- **B-1** 「重放 + 桥接」结构改造需要改 `handshake` 的签名与返回（见 §8 步骤 2–3），属生产代码，本轮不写。
- **B-2** `contains_gap` 的真实路径要等 D-13-C。
- **B-3** 确定性触发 `Lagged` 的测试设施不存在（见 §5.6、测试矩阵 LB 组）。

---

## §1 代码事实（本轮重读）

### 1.1 关键路径

| 环节 | 位置 | 事实 |
|---|---|---|
| 订阅帧总线 | `session.rs:106` | `let mut bus = frames.subscribe();` —— 在 `read_hello` **之前** |
| 读 Hello | `session.rs:110` | 自己的超时；期间 `bus` 不被轮询 |
| 握手 + 重放 | `session.rs:130` | `handshake(...)`，内部完成取快照与全部重放写 |
| 进入实时循环 | `session.rs:148` 起 | 才第一次轮询 `bus` |
| 实时帧过滤 | `session.rs:202` | `message_in(&subscribed, &message)` |
| 实时 Lagged | `session.rs:209` | 发 `GoingAway(SubscriberOverflow)` 后结束会话 |
| 单帧发送 | `session.rs:578-588` | `socket.send(...).await`，**无超时** |
| 请求期 Health 快照 | `session.rs:459-477` | `sequence = SEQUENCE_CONTROL(0)`，`send_quiet`，**不入环** |
| Health 事件 | `session.rs:526-534` → `pump.rs:record_and_publish` | **入环**，带正序号 |
| 帧总线容量 | `hub.rs:303` | `broadcast::channel(capacity.max(1))` |
| 容量来源 | `ws/mod.rs:73` ← `server.rs:83` ← `config.websocket.event_buffer` | 默认 **256**（`config/mod.rs:143`） |
| 重放环容量 | `SharedJournal::with_capacity(journal_capacity)` | 默认 **512**（`config/mod.rs:182`），且校验 `>= event_buffer`（`:424`） |
| 单写者 | `pump.rs:36-62` | 独立任务：`journal.push` 后 `frames.publish` |
| 重放出口 | `hub.rs:239-283` | `UpToDate` / `Messages{messages, history_complete}` / `Unavailable{oldest}` |

### 1.2 握手期间接收端发生了什么

`session.rs:106` 拿到 `Receiver` 之后，直到 `session.rs:199` 才第一次 `recv()`。中间要跑完：

1. `read_hello`（客户端可以拖到超时）；
2. `handshake`：`journal.replay_after` → `send(Welcome)` → 逐条 `send(missed_message)`。

`send` 无超时，所以这整段的耗时**上界不存在**。这段里泵仍在按事件到达速率 `publish`。

### 1.3 重放出口的返回值

```
Replay::UpToDate
Replay::Messages { messages: Vec<ServerMessage>, history_complete: bool }
Replay::Unavailable { oldest: u64 }
```

`Messages` **不携带 `last_sequence`**。`handshake` 返回 `BTreeSet<i32>`（被授权通道），水位在 `session.rs:344` 之后即被丢弃。这是 v1 的 F-1，本轮依然成立。

### 1.4 广播容量与 Lagged —— 本轮核心

`tokio::sync::broadcast` 的语义：每个接收端有自己的游标；环写满时，**最旧的未读项被覆盖**，随后 `recv()` 返回 `Err(Lagged(skipped))`，游标前移到当前最旧项。

把四项事实叠起来：

1. 环容量 `C = event_buffer`（默认 256）；
2. 重放长度 `R ≤ journal_capacity`（默认 512），且 `R` 可以**大于** `C`；
3. 重放期间接收端**零次** `recv()`，这是代码结构决定的（`handshake` 是 `await` 的线性函数）；
4. 每帧写入无超时，慢客户端可以把窗口拉长到任意长度。

⇒ 只要「重放期间发布的事件数 > C」，首帧 `recv()` 必然 `Lagged`，`session.rs:209` 直接 `GoingAway(SubscriberOverflow)` 并结束会话。注意触发条件是**重放期间的新发布量**，不是重放本身的帧数：如果重放期间一条事件都不发布，再长的重放也不会溢出。但 `R` 上限（512）大于 `C`（256）说明窗口**足够长**，一个慢客户端（`send` 无超时）在此期间累积超过 256 条新事件并不需要高负载。

这带来一个 v1 没写清的结论：**ReplayComplete 与 GoingAway 可以背靠背出现**。如果按 v1 的直觉「重放成功就发终止帧」，客户端会先收到「你的历史到 N 为止是完整的」，再收到「你掉队了」。前者是谎言——`N` 之后的实时流已经出现未声明的空洞。

三个必须区分的「不完整」：

| 名字 | 含义 | 表达手段 |
|---|---|---|
| `history_complete=false` | **重放窗口之前**的历史已被淘汰 | `Welcome.history_complete`（D-13-B 新增字段） |
| `contains_gap=true` | **重放区间内部**有空洞 | `ReplayComplete.contains_gap`（D-13-C 才有真实路径） |
| `live gap` | 终止帧**之后**实时流掉队 | `GoingAway(SubscriberOverflow)`，**不属于 ReplayComplete 语义** |

v1 把第三种混进第二种的表述是不成立的，v2 明确分开。

### 1.5 v1 结论的修正清单

| 编号 | v1 说法 | 现状 | v2 处置 |
|---|---|---|---|
| F-1 | `Replay` 应携带水位 | 仍然没有 | 保留，实现步骤 2 |
| F-2 | `events.proto` 注释过时 | 未改 | 保留，实现步骤 1 |
| F-3 | 字段不存在 | 未改 | 保留 |
| F-4 | Fresh 未发终止帧 | 未改 | 保留 |
| F-7 | 「订阅早于快照 ⇒ 不会丢帧」 | **只对次序成立** | **本轮修正**：补容量分析，见 §1.4 |
| F-8 | `through <= 客户端位置` | **错误**（部分通道订阅下 `through` 可以更大） | **本轮修正**，见 §3.3 |
| F-9 | `replayed` 定义含混 | 未锁定层级 | **本轮锁定**，见 §3.2 |

---

## §2 与 ADR-0016 的一致性

逐条核对 D-1…D-12a：**无实质冲突**。

- ADR 要求「正序号唯一来源 `push()`」「控制帧 `sequence=0`」「Fresh 先于淘汰判定」——均已在 B-2 落地。
- ADR D-8/D-9 要求 `ReplayComplete` 携带边界与计数，**没有规定**接收端在重放期间如何避免溢出。§1.4 的发现是 **ADR 的实现层面漏洞**，不是设计冲突：ADR 没禁止订阅后置，也没承诺容量足够。
- R-01 是 ADR 明确留给实现侧的决定（ADR §11 列为开放项），本轮给出裁决。

⇒ 本轮**不修改 ADR-0016**。若后续要把「订阅后置 + 桥接」写成规范，应另开 ADR（预计 0017），不在本轮范围。

---

## §3 协议契约

### 3.1 消息定义

```protobuf
message ReplayComplete {
  uint64 through      = 1;  // 本次重放固定的全局 Journal 水位
  uint32 replayed     = 2;  // 成功写入该连接发送通道的 Journal 事件数
  bool   contains_gap = 3;  // 本段重放内部是否存在空洞（D-13-B 恒 false）
}

message ServerMessage {
  // ... body 已占 4..=12
  ReplayComplete replay_complete = 14;  // 13 预留给 D-13-C 的 Gap
}

message Welcome {
  // ... 现有 1..=8；9 不复用（原 replayed_through 规划位）
  uint64 first_available_sequence = 10;
  bool   history_complete         = 11;
}
```

字段号理由见 v1 §3.1，未变。

### 3.2 字段定义

| 字段 | 类型 | 语义 | 允许 0 | 约束 |
|---|---|---|---|---|
| `through` | `uint64` | 重放集合被固定那一刻的 Journal `last_sequence`（**全局**） | 是（环为空/首次启动） | 一旦确定不再变化；`>= resume_after`，唯一例外是 epoch 不匹配的 resync 路径 |
| `replayed` | `uint32` | **服务端成功写入该连接发送通道**的 Journal 事件条数（已按授权通道过滤） | 是 | `<= through`；`<= journal_capacity` |
| `contains_gap` | `bool` | 本段重放内部存在服务端已知的空洞 | — | D-13-B 恒 `false` |

#### `replayed` 的层级（本轮锁定）

四个层级必须区分，`replayed` 只对应第一层：

| 层级 | 定义 | 是否是 `replayed` |
|---|---|---|
| ① 发送通道写入成功 | `send()` 返回 `Ok`（`session.rs:578`） | **是** |
| ② WebSocket 网络发送成功 | 对端 TCP 确认 + 浏览器收到 | 否 |
| ③ 客户端收到 | 客户端 `onmessage` 触发 | 否 |
| ④ 客户端应用成功 | `onEvent` 处理完毕、位置已推进 | 否 |

理由：②③④ 服务端**不可观测**。选②会让 `replayed` 依赖内核缓冲，选③④会让它永远无法在终止帧里给出。①是服务端能自证的最强语义，并且与「终止帧由服务端发出」这件事同源。

由此得到 10 条细则：

1. **按授权通道过滤后计数**。未授权的通道事件在服务端就被丢弃，不算「发送成功」。
2. 统计**写入发送通道成功**的事件（①）。
3. 不统计网络发送。
4. 不统计客户端应用。
5. **不统计控制帧**（Welcome、Ack、Error、GoingAway、Health 快照、ReplayComplete 自身）。
6. **不统计请求期 Health 快照**（`session.rs:462-477`，`sequence=0`，`send_quiet`）。
7. 不统计 `ReplayComplete` 自身。
8. **发送失败时不存在 `replayed`**：任一帧写失败即 `SessionEnd::TransportError`，连接结束，终止帧不发，计数不对外可见。
9. `uint32` 溢出：`replayed <= journal_capacity <= u32::MAX`，但实现必须 `u32::try_from(n)` 并在失败时返回内部错误，**不得 `as` 截断**。
10. 歧义场景：重放被断线/关停打断时同样不发终止帧，因此不存在「部分发送的 `replayed`」。

注意：**Health *事件* 走 `pump.rs:record_and_publish`，会入环并带正序号**（`session.rs:526-534` + `pump.rs:is_pushable` 当前恒 `true`）。它与「Health 快照」不是一回事；`replayed` 会统计前者，不统计后者。

### 3.3 四个水位（本轮修正）

| 名字 | 定义 | 由谁维护 |
|---|---|---|
| `through` | 本次重放固定的**全局** Journal 水位 | 服务端 |
| `received` | 该连接**已经收到**的最高 Journal 序号（经通道过滤） | 客户端可观测 |
| `applied` | 客户端**已经应用**的最高 Journal 序号 | 客户端 |
| `resume_after` | 客户端下一次恢复会发送的位置 | 客户端 |

**`through` 可以大于 `received`。** 因为 `through` 是全局水位，而通道过滤会让中间序号根本不发。

**`resume_after` 可以推进到 `through`**，条件全部满足时：

1. 本次会话的 ReplayComplete 已收到且 `contains_gap == false`；
2. `through >= resume_after`；
3. 客户端没有在 `through` 之后观察到序号回退（`received` / `applied` 单调）。

理由是**过滤是确定性的**：把 `resume_after` 设为 `through` 之后，下次重放会重新对 `(through, last]` 应用同一个过滤器，被过滤掉的序号再被跳过一次，结果相同（幂等）。这与「跳过未授权通道」不矛盾。

**但客户端不得由 `through - received` 推断丢帧。** 丢帧只能由服务端声明的 `contains_gap` / `Gap`（D-13-C）给出。这条是本轮对 v1 不变量 I-4 的替换。

#### 示例（任务书给出的）

- `resume_after=80`、`through=100`、该客户端通道只命中序号 85 与 92。
- `ReplayComplete.through = 100`。
- `replayed = 2`。
- 客户端**可以**把 `resume_after` 提升到 100。
- 客户端**不得**认为 81–84、86–91、93–100 丢帧：它们不属于本连接的通道，服务端从未承诺发送，且下次重放仍会跳过。

#### D-13-B ↔ D-30 边界

- D-13-B **提供**：`through`（全局边界）+ `replayed`（本段计数）+ `contains_gap`（本段空洞声明）。
- D-13-B **提供但要求**：`resume_after` 推进到 `through` 的**许可条件**（上面三条）；**不要求**客户端必须推进。
- D-30 **拥有**：三个水位的持久化、推进时机、崩溃恢复、跨重连的一致性。
- D-13-B **不破坏** D-30：`received` / `applied` 的分离在 D-13-B 中不需要实现，`through` 只是给 D-30 多一个可用的下界，不改变现有 `advanceTo(sequence)` 语义（`pushChannel.ts:410-417`）。

### 3.4 不变量（v2）

| 编号 | 不变量 |
|---|---|
| I-1 | `sequence == 0`（`SEQUENCE_CONTROL`），与全部控制帧一致 |
| I-2 | 本次重放投递的每条 Journal 事件满足 `sequence <= through`；`> through` 的帧只可能经实时/桥接路径到达 |
| I-3 | `replayed` 等于该连接本次经①层成功写入的 Journal 事件数，**不含**控制帧、Health 快照、终止帧自身 |
| I-4 | `applied <= received <= through`（客户端侧）；`resume_after <= through`。**不再有** `through <= 客户端位置` |
| I-5 | 无 Journal 语义：不产生序号、不入环、不参与重放、不推进客户端位置、不计入 Gap 统计 |
| I-6 | `contains_gap == true` ⇒ 本段重放存在空洞，客户端不得由 `through` 宣告流完整；`contains_gap == false` **不**蕴含实时流之后不会掉队 |
| I-7 | 空重放且无空洞：`through == resume_after`；否则 `through >= resume_after` |
| I-8 | 终止帧之前，服务端必须已观察到「重放 + 桥接追平水位」且期间无 `Lagged`（见 §3.5） |

I-8 是本轮新增的**发送前置**，也是 §1.4 的直接后果。

### 3.5 发送条件（本轮的实质变化）

服务端**仅当**下列全部成立时发送成功终止帧：

1. 重放集合已全部写入发送通道（`replayed` 已达终值）；
2. 桥接阶段已把 `(through, last_sequence]` 补齐，且桥接期间未发生 `Lagged`；
3. 重放与桥接期间未发生 Journal 淘汰导致的区间缺失（若发生，走 `contains_gap=true` 或失败路径，取决于 D-13-C 是否就绪）；
4. 协议版本兼容（不兼容走 Error 分支，不发终止帧）。

任一条不成立：

| 情况 | 服务端行为 |
|---|---|
| 桥接阶段 `Lagged` | 用 Journal 重补（方案 B，可重试）；重补后仍不成立 → `GoingAway(SubscriberOverflow)`，**不发终止帧** |
| Journal 已淘汰所需区间 | `contains_gap=true`（D-13-C 就绪后）或 `GoingAway`；**不发**「成功」终止帧 |
| 单帧写失败 | `SessionEnd::TransportError`，连接结束，**不发** |
| 协议不兼容 | Error 帧后结束，**不发** |

### 3.6 目标时序（含桥接，方案 D）

```
客户端                     服务端 session            pump
  |  Hello(resume_after)  ->   |
  |                            | T1: snapshot last_sequence = N1
  |                            |     replay (resume_after, N1]  ---- send ----> 客户端
  |                            | T2: frames.subscribe()
  |                            |     bridge (N1, N2]  where N2 = last_sequence now
  |                            |     loop until (N2 == last_sequence) and bus 已排空
  |                            | T3: send ReplayComplete{through=N2, replayed=R}
  |                            | 进入实时循环 ---- live frames (seq > N2) ----> 客户端
```

与当前实现的差别只在**订阅时机**与**桥接环**：订阅从 T0 挪到 T2。已发布的 (T0,T2) 事件都在 Journal 里（`pump.rs` 先 `push` 后 `publish`），所以由桥接覆盖；桥接窗口短，环容量足够。

### 3.7 客户端需要什么

- 识别 `case "replayComplete"`，**不推进** `lastSequence`（`sequence=0`，现有 `advanceTo` 已自动忽略）。
- 记录 `through` 作为可用下界；按 §3.3 三条件决定是否把 `resume_after` 提到 `through`。
- 当前 Web 客户端对未知 oneof 是静默忽略（`pushChannel.ts:380-405` 的 switch 无 default 分支），所以**改进向后兼容**。

---

## §4 五个问题

### 4.1 问题一：`through` 与客户端位置

**结论**：v1 的 I-4（`through <= 客户端位置`）**错误**，已由 §3.3 的 I-4 替代。

| 子问题 | 结论 |
|---|---|
| `through` 能否大于客户端实收最高序号？ | **能**，且是常态（部分通道订阅） |
| 未收到的全局序号如何处理？ | 视为「本连接不关心」，由服务端通道过滤丢弃；不构成丢帧 |
| ReplayComplete 能否作为推进位置的依据？ | **能**，但只在 §3.3 三条件成立时，且推进目标是 `through` 而非 `received` |
| 推进前置条件？ | 见 §3.3 三条件 |
| 能否仅凭 `replayed=0` 推断 `through==resume_after`？ | **不能**。`replayed=0` 还可能是「区间内全部被通道过滤」或「bridge 补齐后无新增」|
| D-13-B 与 D-30 边界 | §3.3 末段 |

### 4.2 问题二：`replayed`

已由 §3.2 锁定。要点复述：层级①、按授权通道过滤、不含控制帧与 Health 快照、失败即无终止帧、`u32` 用 `try_from` 不得截断。

### 4.3 问题三：Broadcast Lagged（本轮最高优先级）

#### 事实链

1. 容量 = `event_buffer`（默认 256，`hub.rs:303` / `server.rs:83`）。
2. 重放长度上限 = `journal_capacity`（默认 512），**大于**环容量 256，说明窗口足以让新发布量超过容量（注意：填满环的是重放期间的**新发布**，不是重放帧本身）。
3. 重放期间接收端零轮询（`session.rs:106` 订阅，`:199` 才 `recv`）。
4. 每帧写无超时（`session.rs:578-588`），慢客户端可无限拉长窗口。
5. `Lagged` 的现行处置是结束会话（`session.rs:209-227`）。

⇒ v1 的「不会丢」只在 `重放期间发布数 <= C` 时成立。这是**条件性结论**，v1 当成无条件用了。

#### 四个方案

| 维度 | A 直接结束 | B Journal 补拉 | C 重放期间暂存 | D 订阅后置 + 桥接 |
|---|---|---|---|---|
| 丢帧风险 | 无（客户端重连后从 Journal 恢复） | 无（Journal 是权威） | 无，但暂存区满时需兜底 | 无 |
| 重复投递 | 无 | 有（补拉区间可能与在途重叠）→ 需 R-01 | 有（暂存与实时拼接处）→ 需 R-01 | 有（桥接与实时重叠）→ 需 R-01 |
| 内存 | O(1) | O(1)（逐帧补发） | **O(C)** 暂存区 + 合并逻辑 | O(1) |
| 延迟 | 一次重连往返 | 补拉 pass 数（通常 1） | 无额外 | 无额外 |
| 复杂度 | 最低 | 中（要能重入 replay） | **高**（双源合并、边界、背压） | 中（改 handshake 结构） |
| 与现有架构 | 完全兼容 | 兼容（`replay_after` 已可重入） | 需新缓冲区类型 | 兼容（复用同一套 replay/send） |
| 对 D-13-C | 依赖（空洞要靠 Gap 表达） | 中立 | 中立 | 中立，且**减少** Gap 的产生场景 |
| 对 D-30 | 中立 | 中立 | 中立 | 中立 |

#### 推荐：**D 作为结构修复 + B 作为残余策略 + R-01 必做**

理由：

1. **D 消除的是根因**。当前设计的脆弱点不是「Lagged 处理得不好」，而是「在不可控长度的窗口里订阅却不消费」。把订阅挪到重放之后，窗口从 `read_hello + 全部重放` 缩到「桥接一次」。
2. **D 不引入新缓冲**。C 需要第二份数据结构与合并算法，而它解决的问题 D 已经结构性消掉了。
3. **B 保留为兜底**。桥接本身也可能 `Lagged`（重载/慢 socket），此时用 Journal 重补 `(last_delivered, last_sequence]`；Journal 是权威且容量 512，通常一次即追平。
4. **A 单独不可接受**：它是当前行为，会让「重放成功但连接立刻死」，且终止帧语义无法自洽。作为 B 与 D 都失败时的终点仍然正确。
5. **R-01 是前三个方案共同的前提**：没有水位过滤，D 的桥接重叠、B 的补拉重叠、C 的拼接重叠都会产生重复。

#### 逐条回答任务书的十问

1. **当前容量**：`event_buffer`，默认 256（`hub.rs:303`、`server.rs:83`、`config/mod.rs:143`）。
2. **重放期间实时事件是否被消费**：**不消费**。`handshake` 是线性的 `await` 序列，`bus` 只是被持有。
3. **是否可能 `Lagged`**：**可能**，条件见事实链第 2、4 点；R > C 时只要有慢客户端即可。
4. **当前如何处理**：`session.rs:209` 发 `GoingAway(SubscriberOverflow)` 并结束会话。
5. **能否「重放正常完成但实时已丢」**：**能**，这正是当前的缺陷形态，也是不许先发终止帧的原因。
6. **能否发送成功终止帧**：只有在 I-8 成立时；否则不得发。
7. **`yield_now()` 能否解决**：**不能**。它只影响任务内调度公平性；这里的接收端是**根本没被轮询**，与调度公平无关。
8. **是否需要暂存队列**：方案 D 不需要；方案 C 需要。
9. **是否需要 Journal 水位重新补偿**：**需要**，这是方案 B 与 D 的桥接环。
10. **是否把 `Lagged` 当不可恢复错误**：**不**。桥接/补拉阶段可恢复（重试 B）；实时阶段当前语义（`GoingAway` + 重连）保留，但重连可从 Journal 补齐，因此对客户端整体是**可恢复**的。

#### 两种「不完整」不可混用

- 重放区间内的 Journal 历史不完整 → `contains_gap`（D-13-C 之前恒 false，绝不假报）。
- 重放完成后的实时流 `Lagged` → `GoingAway(SubscriberOverflow)`，**不写进终止帧**。

### 4.4 问题四：R-01 最终裁决

**裁定：纳入 D-13-B。**

- **位置**：`session.rs:199` 的 `Ok(message)` 分支内，**`message_in` 之前**（`session.rs:202`）。
- **只针对 Journal 事件**：条件是 `message.sequence != SEQUENCE_CONTROL && message.sequence <= through`。
- **控制帧**：`sequence == 0`，永不满足上述条件，天然豁免。
- **Health 快照**：`sequence == 0`，且走 `send_quiet`，不经过该分支 → 豁免。
- **Health *事件***：带正序号、入环，属 Journal 事件 → **受过滤**（正确：它 <= through 时已在重放中发过）。
- **会不会误删合法实时事件**：不会。`through` 是「重放固定时刻的水位」，`> through` 全部保留；`<= through` 的实时帧只可能是快照前已入环的重复。
- **竞争**：桥接与实时之间按 `> through` 保留、`<= through` 丢弃；两侧都单调，无锁窗口。
- **边界测试**：`sequence == through` 丢弃、`== through+1` 保留。
- **是否掩盖 Lagged**：不会。过滤发生在 `recv()` **成功返回之后**；`Lagged` 是 `Err`，走 `:209` 独立分支。

伪代码（实施参考）：

```
// session.rs，握手返回后
let through = handshake(...)?;            // F-1：需要把水位带出来

loop {
    match bus.recv().await {
        Ok(frame) => {
            if frame.sequence != SEQUENCE_CONTROL && frame.sequence <= through {
                continue;                  // R-01：重复，丢弃
            }
            if !message_in(&subscribed, &frame) { continue; }
            send(&mut socket, &frame, &config).await?;
        }
        Err(Lagged(skipped)) => { /* 方案 B：从 Journal 重补 */ }
        Err(Closed) => return SessionEnd::ServerShutdown,
    }
}
```

### 4.5 问题五：协议复核

逐项复核任务书列出的 14 条：

| 项 | 结论 |
|---|---|
| `through` 是重放开始固定水位 | **是**（T1 或桥接后的 N2，取「终止帧发出前最后一次固定」） |
| `replayed` 是发送通道成功写入数 | **是**（§3.2 层级①） |
| `contains_gap` D-13-B 恒 false | **是** |
| `sequence` 固定 0 | **是** |
| 是否进入 Journal | **否** |
| 是否参与 Replay | **否** |
| 是否推进客户端位置 | **否**（`advanceTo` 对 0 直接返回） |
| 是否影响 Gap 统计 | **否** |
| Fresh 是否发送 | **是** |
| 空重放是否发送 | **是** |
| `history_complete=false` 如何处理 | **仍然发送**；缺失在 `Welcome.history_complete`，不在终止帧 |
| 发送失败如何处理 | 连接结束，无终止帧 |
| Lagged 时是否禁止发送成功帧 | **禁止**（I-8） |
| 字段号/兼容 | 14 空闲，13 预留给 Gap；旧客户端静默忽略未知 oneof |

---

## §5 边界场景

### 5.1 Fresh

| 子场景 | 服务端 | 终止帧 | 序号语义 |
|---|---|---|---|
| 空环、`evicted_before=0` | `UpToDate` | 发，`through=last_sequence=0`、`replayed=0` | 无事件 |
| 环有历史、未淘汰 | `Messages`（全部） | 发，`history_complete=true` | 正常 |
| 已淘汰（`evicted_before>0`） | `Messages`（从最旧开始） | 发，`history_complete=false` | `through=last_sequence` |

三种都不 resync（B-2 已确立）。

### 5.2 正常恢复

| 子场景 | 出口 | 终止帧 |
|---|---|---|
| `resume_after < last_sequence`，区间保留 | `Messages` | 发 |
| `resume_after == last_sequence` | `UpToDate` | 发，`through==resume_after`、`replayed=0` |
| `resume_after > last_sequence`（同 epoch） | `Unavailable` | 发，`through=last_sequence`、`replayed=0`，`Welcome.resync_required=true` |
| epoch 不匹配 | `Unavailable` | 同上 |

### 5.3 历史不完整

`history_complete=false` 表达「窗口之前被淘汰」。它与 `contains_gap` 独立：前者可以伴随成功的终止帧，后者不能。

### 5.4 并发事件

重放期间、桥接期间、终止帧前后发布的帧，只有 `> through` 的会经实时/桥接路径到达；`<= through` 被 R-01 丢弃。**终止帧之前必须已完成桥接**（I-8），否则不发。

### 5.5 异常

| 场景 | 行为 |
|---|---|
| 客户端中途断线 | `TransportError`，无终止帧 |
| 重放发送失败 | 同上 |
| 重放期间 Journal 淘汰 | 若影响 `(resume_after, through]`：`contains_gap` 或失败路径 |
| 桥接期间 Lagged | 方案 B 重补 |
| Session 关闭 | 不发 |
| 客户端重连 | 用最后 `applied`（或按 §3.3 的 `through`）作为 `resume_after` |

### 5.6 测试设施现状（诚实标注）

- `TestEngine::start_with(Config)` 存在，可以设 `websocket.event_buffer` 很小、`journal_capacity` 更大，**但无法确定性触发 `Lagged`**：需要让重放窗口被拉长，而现有工具无法注入 `send` 延迟或让客户端停止读。
- 因此 LB 组测试标为「需要新增测试设施」，不在本轮声称可执行。

---

## §6 依赖

```
B-2 (D-13-A) ✅ ──► D-13-B ◄── R-01（本轮已裁：纳入）
                       ├──► D-13-C（Gap，提供 contains_gap=true 路径）
                       └──► D-30（客户端三水位与恢复）
D-13-B 的 I-8（订阅后置）与 B 组（桥接）互相依赖，必须同批实施
```

---

## §7 风险

| 编号 | 内容 | 级别 | 处置 |
|---|---|---|---|
| R-01 | 实时水位过滤 | — | **已裁定纳入**（§4.4） |
| R-03 | `handshake` 返回值需扩展（水位）；会影响 7 处调用方签名 | 中 | 实施步骤 2 |
| R-04 | 订阅后置改变 `handshake` 结构，需谨慎保持 Fresh 短路与 resync 路径 | **高** | 实施步骤 3，需独立回归 |
| R-05 | 桥接环的重入条件与终止判据必须写死，否则可能活锁 | 中 | 以 `last_sequence` 单调 + 有界重试 |
| R-06 | `replayed` 在 bridge 阶段是否累加：**是**，`replayed` 统计「本次重放 + 桥接」两段 | 低 | 契约写死，测试覆盖 |
| R-07 | 部分通道订阅下客户端误判丢帧 | 中 | §3.3 明确禁止推断 |
| R-08 | 确定性 `Lagged` 测试设施缺失 | 中 | 记为设施缺口，不假装可测 |
| R-02 | `u32` 截断 | 低 | `try_from` |

---

## §8 实施计划（供后续授权，本轮不执行）

| 步 | 内容 | 触及 | 验证 |
|---|---|---|---|
| 1 | 修 `events.proto` 注释（F-2）；加 `ReplayComplete`、`ServerMessage.replay_complete=14`、`Welcome` 10/11 | `proto/` | 三端生成链、字段号 grep |
| 2 | `Replay::Messages` 携带 `last_sequence`；`handshake` 返回 `(channels, through, replayed)` | `hub.rs`、`session.rs` | 现有 317 项全绿 |
| 3 | 订阅后置 + 桥接环（方案 D）；Fresh 短路保持在快照之前 | `session.rs` | 新增 CB 组测试 |
| 4 | R-01 实时过滤 | `session.rs` | 边界测试 |
| 5 | 发送 ReplayComplete（I-8 前置） | `session.rs` | RB 组 |
| 6 | Web 客户端识别 `replayComplete`（不推进位置） | `pushChannel.ts` | W 组 |

---

## §9 本文件不声称

- 不声称已实现任何字段或行为。
- 不声称 `contains_gap` 在 D-13-B 有真实路径。
- 不声称确定性 `Lagged` 已可测。
- 不声称「订阅后置」已获批准——它是本轮推荐，需要单独授权（可能触发 ADR-0017）。
