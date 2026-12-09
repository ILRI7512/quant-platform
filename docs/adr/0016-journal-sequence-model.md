# ADR-0016：事件流序号模型按语义分区

- **状态**：**Accepted**（2026-12-09）
- **日期**：2026-12-09
- **关联**：D-13、D-30、AUD-12、AUD-18、AUD-19、AUD-20、AUD-21
- **取代**：无
- **被取代**：无

> **本文不声称任何内容已实现。** 全部结论为设计决策或待实现约束，证据标签见第 11 章。

---

## 1. Context

`crates/engine-server/src/ws/hub.rs` 用一个 `u64` 计数器 `last_sequence` 同时服务两类帧：

- **Journal 帧**——广播给所有连接、写入环形缓冲、可被重放（`push()`，`hub.rs:106-127`）；
- **连接私有控制帧**——不需要、也不允许被重放（`reserve()`，`hub.rs:134-138`）。

`reserve()` 只有两行：`last_sequence = last_sequence.saturating_add(1); self.last_sequence`。它推进全局计数器，但**不入环、不广播**。七个生产调用点全部是控制帧（`session.rs:359/384/425/443/458/481/606`）。

`shared_epoch`（`hub.rs:26-27`）与 `evicted_before`（`hub.rs:69`）的注释已经降级了序号的承诺：

> `shared_sequence` is "1-based within an epoch and only used for ordering and resumption; gaps are expected and rotation is expected."

但 `events.proto:76-77` 仍然声称 `sequence` 是 "1-based and **strictly increasing** per connection stream"。两处契约互相矛盾（AUD-21）。

---

## 2. 问题（根因）

### 2.1 一个计数器服务两种语义

| 语义 | 谁需要 | 写入环形缓冲 | 可重放 | 共享 |
| --- | --- | --- | --- | --- |
| 流位置（可续传） | 所有客户端 | 是 | 是 | 是 |
| 连接内顺序（仅当次连接） | 单个客户端 | 否 | 否 | 否 |

用同一个 `u64` 表达两者，导致 `last_sequence` 的两种解释都不可靠：

- 当作"已记录帧数"——不成立，控制帧也推进了它；
- 当作"流位置"——控制帧的号永远不可能出现在任何其它客户端的历史里。

### 2.2 由此产生的三个已确认缺陷

| 编号 | 缺陷 | 位置 | 机制 |
| --- | --- | --- | --- |
| AUD-20 | 单连接内控制帧可越过更小序号的业务帧 | `session.rs:148` 的 `select!` | 控制帧由会话内急发路径写出（`send` 直接调用），业务帧来自 `bus.recv()`；前者不等后者。客户端按 `sequence` 排序时看到 `N+1` 后跟 `N`，于是把 `N` 丢掉 |
| AUD-19 | 握手窗口内发布的帧被投递两次 | `session.rs:106` 先 `subscribe()`，`:131` 才快照 | 订阅先于快照 → 窗口内发布的帧既在 broadcast 队列里，也在重放快照里 |
| AUD-18 | `resume_after == 0` 被活锁式地判为不可恢复 | `hub.rs:223` + `session.rs:327` | `0 < evicted_before` 恒真；`Fresh` 客户端永远拿 `resync_required` |

### 2.3 四种补偿机制里有三种是为此而生

| 机制 | 位置 | 它真正在补偿什么 |
| --- | --- | --- |
| `evicted_before` | `hub.rs:69` | 序号空间本身会跳号（保留策略）——**这是合理的**，与本文无关 |
| `SparseSequence` 状态跟踪 | `web/src/api/pushChannel.ts:490-526` | 客户端必须猜测"号跳了是正常的还是丢了"——**为 `reserve()` 而存在** |
| `resync_required` | `session.rs:327`、`hub.rs:223-232` | 猜不出来时退回到"求服务端重来一遍"——**为猜测失败而存在** |
| `gap_watermark`（第四轮建议） | 未实现 | 记录"事实上的损失水位"——**真实需求**，但当时挂在了错误的层 |

第二、三项的存在本身就说明计数器被复用了。它们不是设计，是补丁。

---

## 3. Decision

**序号空间按语义分区。**

| 规则 | 内容 |
| --- | --- |
| D-1 | 正号（`>= 1`）**只**由 `EventJournal::push()` 分配，只被 Journal 帧使用 |
| D-2 | 所有连接私有控制帧 `sequence == 0`：`Welcome`、`Error`、`Pong`、`Ack`、`GoingAway`、`ReplayComplete`，以及订阅时的即时 `Health` 快照 |
| D-3 | 删除 `reserve()`。控制帧不再经过 Journal |
| D-4 | `last_sequence` 因此等于**已记录帧数**——不再是"已发送帧数" |
| D-5 | `evicted_before` 精确等于"最老可恢复位置 − 1"；环空时等于 `last_sequence`。`Fresh` 分支（`resume_after == 0`）在所有淘汰判定之前短路，永不返回 `resync_required` |
| D-6 | `0` 是一个**有定义的取值**（控制帧没有 Journal 位置），不是"未设置"的哨兵。任何把 `0` 当作 missing 的代码都是错的 |
| D-7 | 能力（capability）**不进** `minor` 版本号，走 `features` 字段。理由见 §6.2 |

### 3.1 与第四轮建议的差异

第四轮（v2.0）推荐 D，但保留了"Gap 入环后序号会跳"的说法。本轮明确：

- D 之后，**普通事件与 Gap 共用同一个稠密序号空间**，跳号只来自保留策略淘汰（`evicted_before`），不再来自 GAP；
- 因此客户端判断"历史是否完整"只有一个依据：`history_complete` 与 `Gap` 帧，**不需要**再维护 `SparseSequence` 那套启发式。

### 3.2 客户端位置语义（新增约束，不是"已满足"）

任务书要求证明 `resume_after = N` 表示客户端**确实已成功处理**到 N。核查结论：**不成立**。

```ts
// web/src/api/pushChannel.ts:396-402
case "event": {
  this.advanceTo(decoded.sequence);   // ← 在 onEvent 之前
  this.options.onEvent?.(decoded.event);
  return;
}
```

这证明的是"收到"，不是"已应用"。ADR 因此把强语义作为**待实现约束**（D-30-A），而不是描述现状：

| 规则 | 内容 |
| --- | --- |
| D-8 | `resume_after` 的语义是"已应用的最后一帧"，不是"收到的最后一帧" |
| D-9 | 推进顺序必须是：解码 → 交给消费方 → 消费方确认成功 → 才推进 |
| D-10 | 消费方失败时**不推进**位置，切断连接并以旧位置重连——宁可从旧位置重复应用，也不跳过未应用的帧 |
| D-11 | 由 D-10 导出：消费者必须幂等（同一帧应用两次不产生副作用）。这是一条**向上传导的契约**，必须写进客户端 API 文档 |

### 3.3 重放边界的唯一真值

| 规则 | 内容 |
| --- | --- |
| D-12 | 重放边界的**唯一**真值是 `ReplayComplete.through`。`Welcome` **不**携带重放边界——第四轮规划的 `Welcome.replayed_through`（字段 9）撤回且**编号不复用** |
| D-12a | 撤回理由：数值边界不是终止信号。重放为空、或重放末尾恰为最后一帧时，客户端拿不到"更大的序号"可等，`while seq <= replayed_through` 型判定无法退出 |

若保留两个来源，就产生一个必须永远与 `ReplayComplete` 相等的第二真值，而它换不来任何能力——`Welcome` 与 `ReplayComplete` 之间不可能有帧上线（会话此时尚未进入实时循环），客户端无法利用"提前知道边界"做任何事。

---

## 4. Alternatives

### 方案 A：继续使用序号跳号

保留 `reserve()`，客户端用 `SparseSequence` 区分"跳号"与"丢失"。

- 优点：零协议变更、零客户端变更、零迁移。
- 缺点：见 §5.1。

### 方案 B：Journal 显式 Gap 帧

保留 `reserve()`，另写一条 `Gap` 帧记录"这里丢了 N 条"。

- 优点：能表达真实缺口（D-13 的目标）；不动序号空间。
- 缺点：见 §5.2。

### 方案 C：独立连续性水位

在 `Welcome` 上增加 `gap_watermark`，描述"事实上的损失水位"。

- 优点：不改变既有帧；语义清晰；改动面最小（一个字段）。
- 缺点：见 §5.3。

### 方案 D：序号空间按语义分区（**本文选择**）

删除 `reserve()`，控制帧 `sequence = 0`，正号只由 `push()` 分配。

- 优点：根因消失而非被补偿；AUD-18/19/20 一并消除；`SparseSequence` 那套启发式可以被删除（不是必须，但不再必要）。
- 缺点：`Welcome.sequence` 从正整数变 0，**是线上可见的行为变更**（本 ADR 存在的主要理由）。

---

## 5. 为什么废弃其它方案

### 5.1 为什么废弃 A

它不解决问题，只让问题可被猜测。`SparseSequence` 需要预设"跳号是正常的"，那么当跳号**真的**意味着丢失时，客户端无法区分——这正是 D-13 要消灭的东西。同时 A 保留 AUD-20（控制帧越过业务帧）与 AUD-18（活锁）。

### 5.2 为什么废弃 B

B 解决了 Gap 的表达，但把两个语义继续压在一个计数器上：

1. **Gap 自己的号没有意义**。Gap 说"在 `after_sequence = N` 之后丢了 M 条"，而它自己获得的是 `push` 分配的连续号 `N+1`。客户端看到 `N+1`，无法判断这是"Gap 帧"还是"第 N+1 条真实事件"——必须看 `body` 变体。这可以做到，但意味着**序号不再自描述**。
2. **Gap 与普通事件混在一条流里**，重放时客户端必须逐帧分支判断，而方案 D 下同理——所以 B 并没有比 D 更简单，只是保留了额外的复杂性（`reserve` 依然存在，AUD-18/20 依然存在）。
3. **B 与 C 的组合**（Gap 帧 + 水位）才是完整的，那等于同时做 D 的工作量加上一层补偿。

### 5.3 为什么废弃 C

C 是最小改动，但它把"完整性"表达成一个**水位**，而水位只能回答"最坏情况下缺到哪"，不能回答"缺了什么、为什么缺、能不能恢复"。更关键的是：C 不触碰 `reserve()`，因此 AUD-18/19/20 全部保留。

C 在**D 被拒绝时**是最佳补偿项——这是它在本 ADR 中仍然出现的原因：它是 Plan B，不是被丢弃的选项。

### 5.4 为什么不引入 NATS / Redis / 跨进程事件总线

超出本阶段范围，且 ADR-0008 已明确把跨进程事件总线的实现推迟到 M4。D-13 是**进程内**的完整性问题，用外部组件解决属于范围扩大。

---

## 6. 对协议兼容性的影响

### 6.1 谁会受影响

| 角色 | 影响 | 理由 |
| --- | --- | --- |
| 仓库内的 Web 客户端 | **无影响** | `advanceTo(0)` 是 no-op（`pushChannel.ts:410` 的 `if (sequence <= 0) return;`） |
| 仓库内的 Python 客户端 | **无影响** | 不消费 WS 帧 |
| `crates/engine-server/tests/*` | **需改** | 多个测试断言 `Welcome.sequence` 为正整数或首帧序号为 1 |
| 未知的第三方 WS 消费者 | **行为变更** | 若其依赖"首个 `sequence == 1"`，会看到 0。这是本 ADR 需要批准的核心原因 |

### 6.2 为什么能力用 `features` 而不是 `minor`

gRPC 的检查是 `client.major == self.major && client.minor <= self.minor`（`error.rs:132`），WS 的检查只比 `major`（`session.rs:318`）——**同一份二进制对两种传输给出不同的版本语义（AUD-15）**。

若把 "gap-frames" 编进 `minor`：WS 客户端会绕过门槛，gRPC 客户端会被拒。同一能力，两种行为。因此：

- 能力走 `Hello.features`（字段 6）与 `Welcome.features`（字段 8）；
- **缺席即不支持**，不依赖默认值；
- AUD-15 由此降级为独立的清理项，不阻塞 D-13。

### 6.3 旧客户端

详见协议文档 §9.3。要点：新服务端在**第一次需要写 Gap** 时检查该连接是否声明能力；未声明则发 `GoingAway(CLOSE_REASON_PROTOCOL_ERROR)` 并终止。

`CLOSE_REASON_PROTOCOL_ERROR` 是既有枚举值（`events.proto:48`），**不需要新增 Proto 字段**。`retry_after_ms` 是 `uint32`，无法表达"不要重连"——已知限制，见协议 §9.8.3 与债务 **D-31**。

理由：旧客户端把未知 oneof 分支丢进 `ignore`（`frames.ts:216-217`），并继续推进位置（`pushChannel.ts:404-405` 不调 `advanceTo`，但后续帧会推）。继续服务等于放任静默漏数据。**解析兼容不等于语义兼容**。

---

## 7. 迁移路径

**分七步，每步独立可测、可回滚。**

| 步 | 内容 | 回滚方式 |
| --- | --- | --- |
| 1 | 加 `ReplayComplete` 与 `Gap` 的 Proto 定义、`features` 字段；**不接线** | 删字段，无运行时影响 |
| 2 | 客户端支持 `ReplayComplete`（收到即 `Stream = complete`/`incomplete`）；服务端仍不发 | 客户端忽略未知分支，行为回退 |
| 3 | 服务端开始发 `ReplayComplete` | 关闭发送开关 |
| 4 | 服务端开始发 `Gap`（pump `Lagged` 分支）+ 能力检查 | 关闭 Gap 发送 |
| 5 | 客户端支持 `Gap` 与三维状态机 | 客户端回退到二维 |
| 6 | 删除 `reserve()`，控制帧 `sequence = 0` | **不可平滑回滚**——需要一次性切换（见 R-2） |
| 7 | 删除 `SparseSequence` 启发式（可选） | 保留死代码即可 |

**第 6 步是唯一不可平滑回滚的一步**，因为它是线上可见的行为变更。必须与客户端第 2/5 步一起发布。

---

## 8. 测试要求

完整矩阵见协议文档 §10（**34 项**：S 5 / R 6 / F 10 / G 6 / C 4 / K 2 / M 1，其中 28 项新增、2 项需改、4 项已有覆盖）。

本 ADR 直接要求的**最低**集合（M3.4 前置门禁）：

| # | 要求 |
| --- | --- |
| S-01 | 记录帧序号稠密且 +1 |
| S-02 | 六类控制帧 `sequence == 0` |
| S-03 | 控制帧不推进客户端位置 |
| S-05 | `crates/` 内无 `reserve` 残留 |
| F-02 | `Fresh + 淘汰` 不得返回 `resync_required`（守 AUD-18） |
| R-02 | 无历史时仍发 `ReplayComplete`（守 §5.2 时序 2） |
| R-03 | 握手窗口不重复投递（守 AUD-19） |
| M-01 | 控制帧不影响其它连接的判定（守 AUD-20） |
| C-01 | 位置只在应用成功后推进（守 D-8..D-11） |

**不要求**在 M3.4 完成 Snapshot-RPC 相关测试（无快照能力，`awaiting_snapshot` 是终态）。

---

## 9. 风险

| # | 风险 | 可能被打断的功能 | 缓解 | 残强度 |
| --- | --- | --- | --- | --- |
| R-1 | 旧客户端把控制帧的 0 当成"未收到任何帧"，从而不推进位置 | 重连续传 | `advanceTo(0)` 是 no-op；未知第三方需评估 | 低（仓库内） |
| R-2 | 第 6 步不可平滑回滚 | 所有 WS 消费者 | 与客户端一起发布；保留 `master` 上一个可回滚的 tag | 中 |
| R-3 | 删除 `reserve()` 遗漏某个调用点 | 编译失败（**这是好事**） | 编译器会指出全部调用点；不存在运行时遗漏 | 低 |
| R-4 | `SparseSequence` 保留但不更新，积累死代码 | 无 | 迁移第 7 步删除，或明确标注 deprecated | 低 |
| R-5 | 客户端 `advanceTo` 移到 `onEvent` 之后引入性能回退 | 高频事件吞吐 | 位置推进本身是整数赋值，非热点；先用基准确认 | 低 |
| R-6 | `features` 被当作版本号使用，重演 AUD-15 | 未来能力协商 | ADR 正文与协议文档双重声明"能力不进 minor" | 中 |

---

## 10. 决策状态

- **状态**：**Accepted**（2026-12-09 人工批准）。
- **批准记录**：见 §10.1。
- **被拒绝时的分支（已不适用）**：采用方案 C 作为补偿（§5.3），AUD-18/19/20 需单独修复，D-13 拆成三个独立任务。该分支保留作历史记录。
- **不会自行变更**：状态变更须由人明确要求。

### 10.1 批准与落实范围

| 裁决 | 结论 | 在本 ADR 中的落点 |
| --- | --- | --- |
| **J-1** | ADR-0016 **批准** | 本状态行；D-13-A 解锁 |
| **J-2** | `sequence = 0` **接受** | D-2、D-6、§6.1；兼容细则见协议 §9.7 |
| **J-3** | `ReplayComplete` **批准**，撤回 `replayed_through` | D-12、D-12a、§3.3 |
| **J-4** | 旧客户端首次收到 Gap **主动断开**（Fail Closed） | §6.3；实施细则见协议 §9.8 |
| **J-5** | D-30-A 列为 **M3.4 硬性前置** | §3.2 的 D-8…D-11；修复方案见协议 §6.7 |

**批准不等于实现。** 本 ADR 被接受只意味着"这组规则被确定下来"，不意味着任何一条已经落地。D-1…D-12 的实现状态见协议 §13 与检查清单 [`M3_4_PRECONDITIONS.md`](../M3_4_PRECONDITIONS.md)。

---

## 11. 明确声明：本文不代表已实现

| 类别 | 内容 |
| --- | --- |
| **设计决策** | D-1…D-7（序号分区、删 `reserve`、`Fresh` 短路、`0` 语义、能力走 `features`）、D-12/D-12a（重放边界唯一真值是 `ReplayComplete.through`，撤回 `Welcome.replayed_through`） |
| **待实现约束** | D-8…D-11（位置只在应用成功后推进、失败不推进、消费方幂等）——**当前不满足** |
| **未验证假设** | R-1、R-2 的实际影响面；第三方消费者是否存在 |
| **证据不足** | 方案 D 对既有测试的具体影响（禁止改测试，未能验证）；`AUD-15` 是否有其它下游依赖 |
| **已实现** | **无。本 ADR 未修改任何代码、Proto、配置或测试。** |

---

## 12. 参考

- 协议设计定稿：[`docs/JOURNAL_GAP_PROTOCOL.md`](../JOURNAL_GAP_PROTOCOL.md)（v3.0）
- 审计：[`docs/M0_M3_CONSISTENCY_AUDIT.md`](../M0_M3_CONSISTENCY_AUDIT.md)（AUD-12/18/19/20/21）
- 技术债：[`docs/TECHNICAL_DEBT.md`](../TECHNICAL_DEBT.md)（D-13、D-30）
- 相关 ADR：[0007 epoch-required-for-resume](0007-epoch-required-for-resume.md)、[0013 browser-credential-transport](0013-browser-credential-transport.md)、[0014 tls-optional-but-coupled-to-bind](0014-tls-optional-but-coupled-to-bind.md)
