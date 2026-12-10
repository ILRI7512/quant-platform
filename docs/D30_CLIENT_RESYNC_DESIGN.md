# D-30 前置：Web 客户端重同步闭环设计审查

| 项 | 值 |
| --- | --- |
| 状态 | **设计审查完成；D-30-D 已实施并正式关闭（PASS / Closed，2026-12-11）；C-11…C-28 已执行并通过，详见 §9.4** |
| 基线提交 | `65bfe63`（设计复审时）；实施基于 `5be9a89` |
| 实施提交 | 见 `CHANGELOG.md` 的 D-30-D 条目 |
| 覆盖范围 | `web/src/api/pushChannel.ts`、`frames.ts`、`hooks/usePlatformConnection.ts`、`App.tsx` 的状态消费面 |
| 不在本轮范围 | D-30-A 三水位实现、D-30-B/C、D-13-C Gap、M3.4、Proto 任何改动 |
| 结论 | **无限重试真实存在，且是 D-13-B 新引入的客户端可见缺陷**；建议以 D-30-D 单独立项先修 |

**证据标签**（全文强制使用，禁止越级）：

- 【代码】已由代码逐步证实，附 `文件:行号`。
- 【测试】已由现有自动化测试证实（给出用例名）。
- 【建议】设计建议，**尚未实现**。
- 【未验证】推理成立但本机未执行、或依赖未构建的环境。

---

## 1. 结论摘要

| # | 结论 | 证据 | 严重度 |
| --- | --- | --- | --- |
| 1 | `Welcome.resync_required = true` 被当作正常连接成功，客户端直接进入 `open` 并启动心跳 | 【代码】`pushChannel.ts:374`、`:381` | **高** |
| 2 | `GoingAway(RESYNC_REQUIRED)` 与普通关闭走同一条重试路径，`reason` 被完全忽略 | 【代码】`pushChannel.ts:390-398` | **高** |
| 3 | 因此存在**恒定 1 次/秒、永不终止**的重握手循环 | 【代码】`session.rs:838` + `pushChannel.ts:355` | **高（已在线）** |
| 4 | 退避不生效：`attempt` 在每次 `Welcome` 被清零，循环内永远是第 1 次重试的延迟 | 【代码】`pushChannel.ts:355`、`:488` | 高 |
| 5 | 上层完全没有重同步通知通道：`onResync` 全仓**零调用点** | 【代码】全仓 grep | **高** |
| 6 | 旧业务状态无人清理，UI 在拒绝瞬间仍显示"已连接" | 【代码】`usePlatformConnection.ts:96-112` | 中 |
| 7 | 现有 live 测试只断言服务端拒绝，**没有任何测试驱动真实客户端穿过拒绝** | 【代码】`live.test.ts:548-573` | **高（覆盖缺口）** |
| 8 | 该缺陷在"离线期间新增订阅"这一**普通用户操作**下即可触发，不是边角场景 | 【代码】`pushChannel.ts:262-271` + v3.2 覆盖判定 | **高** |

> 一句话：D-13-B 让服务端学会了拒绝不可证明的恢复，但客户端仍然把"被拒绝"当成"网络抖动"。服务端每拒绝一次，客户端就带着同一个失效位置再问一次，一秒一问，永不停止。

---

## 2. 实际调用链（逐行）

### 2.1 连接建立

```
PushChannel.connect()            pushChannel.ts:225-232
  └ if state ∈ {connecting, open} → return          // 幂等
  └ attempt = 0
  └ openOnce()                   pushChannel.ts:286-333
      ├ setState(attempt === 0 ? "connecting" : "reconnecting")
      ├ socket = socketFactory(url)
      ├ onopen → send(Hello{resumeAfter: lastSequence, epoch, resumeScope: grantedChannels})
      │                                       pushChannel.ts:291-302（字段见 :297-300）
      └ 启动 handshake 超时定时器               pushChannel.ts:305-308
```

### 2.2 服务端拒绝的完整链路

```
session.rs:131  handshake() → HandshakeOutcome
session.rs:554-574  Welcome{sequence: SEQUENCE_CONTROL(=0), resync_required, first_available_sequence, history_complete}
session.rs:576+     if !compatible / resync_required → 直接 return Resynchronise
session.rs:133-147  发 GoingAway(CloseReason::RESYNC_REQUIRED, reason) 然后结束会话
session.rs:835-839  GoingAway 固定 retry_after_ms = 1_000
```

关键：`Welcome` 的 `ServerMessage.sequence` 是 `SEQUENCE_CONTROL`（`session.rs:567`），即 **0**。所以客户端 `advanceTo(0)` 是空操作（`pushChannel.ts:427`）——**位置不会被 Welcome 污染**，这是唯一的好消息；也意味着循环不会因为"位置被推到服务端头部"而意外自愈。

### 2.3 客户端处理

```
onFrame → case "welcome"          pushChannel.ts:354-382
  ├ attempt = 0                                       :355   ← 退避归零
  ├ clearHandshakeTimer()                             :356
  ├ restarted = epoch !== "" && decoded.epoch !== epoch       :361
  │   └ 若 restarted：lastSequence = 0n; onResync?.(epoch)    :362-370
  ├ epoch = decoded.epoch                             :371
  ├ grantedChannels = decoded.grantedChannels         :372
  ├ advanceTo(decoded.sequence)   // 恒为 0，空操作     :373
  ├ setState("open")              // ← 无视 resyncRequired  :374
  └ startPing()                                        :381

onFrame → case "goingAway"        pushChannel.ts:390-398
  ├ advanceTo(decoded.sequence)   // 0，空操作           :391
  ├ log(`server going away: ${decoded.message}`)        :392
  └ failCurrent("going away", retryAfterMs)             :394-397
        └ scheduleRetry(retryAfterMs)   // = 1000ms      :481-483

scheduleRetry(delay)              pushChannel.ts:487-498
  ├ attempt += 1                                       :488
  ├ setState("reconnecting")                           :489
  └ delay 后 openOnce()                                :491-497
```

**`decoded.reason` 在整个 `case "goingAway"` 里一次都没被读**（`frames.ts:195-202` 明明解出了 `reason`）。这是"无法区分 `RESYNC_REQUIRED` 与普通重启"的直接原因。

### 2.4 上层接线

```
usePlatformConnection.ts:96-112
  new PushChannel({ clientId, channels, onLog, onStateChange, onEvent })
```

**没有 `onResync`**。全仓检索 `onResync` 只有两处：定义 (`pushChannel.ts:99`) 与 epoch 变化时的调用 (`:369`)，没有任何消费者。`App.tsx:118` 用 `PushBadge state={view.pushState}` 直接展示状态，而 `PushState` 目前只有 `idle|connecting|open|reconnecting|closed`（`models.ts:59-64`）——没有"需要重同步"这个可显示的状态。

---

## 3. 无限重试：真实存在

### 3.1 是否存在

【代码】**存在。** 循环体：

```
Hello(resume_after=P) → Welcome{resync_required=true} → GoingAway(RESYNC_REQUIRED) → 等 1000ms
   ↓                                                                                    ↑
   └──────────────── openOnce() 再次 Hello(resume_after=P) ─────────────────────────────┘
```

`P` 在整个循环中不变：拒绝路径上没有任何一处修改 `lastSequence`（`Welcome` 的 `advanceTo(0)` 是空操作，`GoingAway` 的也是），`epoch` 只在真的换了进程时才变。因此客户端每一轮提交的都是**同一个已知失效的位置**。

### 3.2 为什么退避拦不住

【代码】`attempt` 在两个地方被清零/递增：

| 位置 | 动作 | 后果 |
| --- | --- | --- |
| `pushChannel.ts:355` | `Welcome` 到达即 `attempt = 0` | 每次被拒前，退避计数已经归零 |
| `pushChannel.ts:488` | `scheduleRetry` 里 `attempt += 1` | 只加 1，下一次 `Welcome` 又清零 |

所以即便服务端把 `retry_after_ms` 改成 0 走 fallback，`backoffDelay(1)` 也永远是**第一档**（`DEFAULT_BACKOFF.initialMs = 250`、`jitterMs = 250`，`retry.ts:49-54`）。当前服务端固定发 1000ms（`session.rs:838`），于是实际节奏是**精确的 1 次/秒**。

### 3.3 触发条件（全部【代码】可证）

服务端 `resync_required = unavailable || (hello.resume_after != 0 && !history_complete)`（`session.rs`，v3.2）。因此只要满足"有旧位置 + 恢复不可证明"且 **epoch 未变**，就会进入循环：

| 条件 | 触发难度 | 说明 |
| --- | --- | --- |
| `resume_after < evicted_before` | 中 | 客户端离线足够久，恢复位置被环淘汰 |
| **`resume_scope` 扩张（离线期间 `subscribe()` 新频道）** | **低（普通操作）** | `pushChannel.ts:262-271` 改了 `channelSet`；下次 `Hello` 携带更宽的 `resumeScope`，服务端判 `!is_subset` → 拒绝。**用户只要在断线时点一下"多看一个频道"就进入死循环** |
| `resume_after > last_sequence` | 低（难实际发生） | 需要服务端回退到更早的位置 |
| `epoch` 缺失（客户端 bug 或第三方客户端） | 低 | 位置无归属 → 拒绝 |
| `epoch` 变化 | **不会死循环** | `:361-370` 会清 `lastSequence`，下一次是 Fresh，Fresh 豁免 → 一轮后自愈 |

### 3.4 用户可见症状

【代码】`Welcome` 到达后 `setState("open")`（`:374`）→ `PushBadge` 显示已连接 → 约 1 秒后 `GoingAway` → `reconnecting`。于是**徽章以 1Hz 在"已连接/重连中"之间闪烁**，日志每秒刷一条"server going away"，而页面数据永远停在旧值。这是"看起来在工作、实际一条数据都不进来"的最坏形态。

---

## 4. 五个场景逐项分析

### A. 历史位置不可恢复

| 维度 | 现状 | 期望（【建议】） |
| --- | --- | --- |
| 服务端 | `Welcome{resync_required=true, first_available_sequence, history_complete=false}` + `GoingAway(RESYNC_REQUIRED)`【代码】 | 不变（已验收） |
| 客户端 | 进入 `open` 1 秒 → `reconnecting` → 用原位置重试，无限循环【代码】 | 进入 `resync_required`，**不重试原位置**；至多一次 Fresh 尝试；通知上层 |
| 序号 | `lastSequence` 不变【代码】 | 不变，但标记 `hadPosition=true` |
| 是否发 ReplayComplete | 否（服务端 `:131-147` 直接返回）【代码】 | 不变 |
| 风险 | 恒定 1Hz 空转；上层不知道 | — |

### B. 订阅范围扩张

| 维度 | 现状 | 期望【建议】 |
| --- | --- | --- |
| 触发 | `subscribe()` 改 `channelSet`，`Hello.resumeScope = grantedChannels`（上一次的授予集） | 同 |
| 服务端 | 判 `!granted.is_subset(previous)` → `resync_required` | 不变 |
| 客户端 | 与 A 完全相同的死循环【代码】 | 区分"需要补历史"与"需要重同步"：范围扩张**必须**走重同步，且要把 `G \ P` 的记录回补说清楚（D-30-B） |
| 数据风险 | **不能把残缺状态当完整**——当前客户端既没重同步也没标记残缺【代码】 | `Application.incomplete` 保持，直到上层确认 |

### C. 服务端普通重启（epoch 变化）

| 维度 | 现状 | 期望【建议】 |
| --- | --- | --- |
| 客户端 | `:361-370` 检测 epoch 变化 → `lastSequence = 0n`、调 `onResync` | 保留 |
| 重试 | 下一轮 Fresh（`resume_after=0`，`epoch` 已是新值）→ Fresh 豁免 → 成功【代码】 | 保留 |
| 缺陷 | `onResync` **无人消费**，业务状态根本没清【代码】 | 走同一套 `resync_required` 通道，让"需要重新加载"成为可见事件 |
| 结论 | 传输层自愈，业务层不自愈 | 修复点是"通知与确认"，不是重连逻辑 |

### D. 网络临时中断

| 维度 | 现状 | 期望【建议】 |
| --- | --- | --- |
| 能否恢复 | 能：`resume_after` 在保留区间内 → 服务端重放 → 客户端续播【代码】+【测试】`pushChannel.test.ts:207`（resumes from the last frame it actually consumed） | 保留，不得把断线一律降级为 Fresh |
| 风险 | 无 | 三水位（D-30-A）改造时须保证此路径不退化 |

### E. 上层重同步未完成

| 维度 | 现状 | 期望【建议】 |
| --- | --- | --- |
| 状态暴露 | `PushState` 无对应值；上层拿不到任何信号【代码】 | 新增 `resync_required` / `resyncing` |
| 事件消费 | 服务端拒绝后不发事件，所以"没消费"是**副作用**而非**保证**【代码】 | 显式的 `mustResync` 闸门：确认前不得回调 `onEvent` |
| 位置推进 | 无事件 → 不推进，但同样是副作用 | 显式禁止 |
| 旧状态 | 不清、不标记 | 上层负责清；客户端负责"不许假装完整" |

---

## 5. 客户端状态机（【建议】，未实现）

### 5.1 状态与迁移

```
idle ──connect()──▶ connecting ──Welcome(ok, 无重放)──▶ open
                        │                                  │
                        │                                  ├─断线──▶ connecting（退避后，原位置）
                        ├─Welcome(ok, 有重放)──▶ recovering ─ReplayComplete─▶ open
                        │
                        ├─Welcome(resync_required=true)──┐
                        ├─GoingAway(RESYNC_REQUIRED)─────┤
                        │                                ▼
                        │                        resync_required ──startResync()──▶ resyncing
                        │                                │                          │
                        │                                │ 放弃                     ├ Fresh Welcome(ok) ─▶ (等确认)
                        │                                ▼                          │
                        │                             closed/failed                 └ resume() ─▶ open
                        │
                        └─连接失败/超时──▶ connecting（退避，attempt+1）
```

`reconnecting` 保留为 `connecting` 的"退避等待中"子状态（`PushState` 已有消费者：`App.tsx:118` 的 `PushBadge`、`pushChannel.test.ts` 的 6 处断言）。丢弃它会无谓地扩大改动面；语义上它就是"connecting 且 attempt > 0"，与现有 `:287` 的三元表达式一致。

### 5.2 每个状态的约束

| 状态 | 进入条件 | 退出条件 | 自动重连 | 消费事件 | 推进水位 | 通知上层 |
| --- | --- | --- | --- | --- | --- | --- |
| `idle` | 构造完成 | `connect()` | 否 | 否 | 否 | 否 |
| `connecting` | `connect()` / 重试计时器触发 | 收到 `Welcome` / 连接失败 | **是**（退避 250ms→30s） | 否 | 否 | `onStateChange` |
| `recovering` | `Welcome` 成功且需要重放 | `ReplayComplete` / 断线 | 是 | **仅重放帧**（同一条 drain 路径，见 D-30-A） | 是（按 `applied`） | `onStateChange` |
| `open` | Fresh 完成 / `UpToDate` / `ReplayComplete` 后 | 断线 / 拒绝 / `close()` | 是 | 是 | 是 | `onStateChange` |
| `resync_required` | `Welcome.resyncRequired` **或** `GoingAway(RESYNC_REQUIRED)` | `startResync()` / 放弃 / 上层 `close()` | **否**（停止一切自动重连） | 否 | 否 | **`onResynchronisationRequired`** |
| `resyncing` | 上层调用 `startResync()` 后发起 Fresh 连接 | 上层 `resumeConsumption()` / Fresh 被拒达到上限 / 放弃 | **是**（Fresh 连接失败时退避重试，次数有界） | 否（不得缓冲后回放，见 §7.4） | 否 | `onStateChange` |
| `closed` | `close()` | `connect()`（重置为 Fresh） | 否 | 否 | 否 | `onStateChange` |
| `failed` | Fresh 连接**再次**被拒 ≥ `maxResyncAttempts` / 致命解码错误 | 上层 `reset()` | **否** | 否 | 否 | `onStateChange` + `onFatal` |

三条硬规则：

1. **`Welcome.resyncRequired = true` 不算连接成功。** 不得进入 `open`，不得启动心跳，不得推进水位。
2. **`GoingAway(RESYNC_REQUIRED)` 不进普通重试路径。** 若前一个 `Welcome` 已经置起 `mustResync`，这一帧只是确认，不得再造一次重连。
3. **Fresh 重连 ≠ 业务已重同步。** 只有上层确认，才回到 `open`。

---

## 6. 重同步协议与上层接口（【建议】）

### 6.1 客户端对外新增面

```ts
export interface ResynchronisationRequest {
  /** 服务端在 Welcome 里给的原因（越界/异 epoch/被淘汰/范围扩张）。 */
  readonly reason: "position_unavailable" | "epoch_changed" | "scope_widened" | "protocol_error";
  /** 服务端保留区间起点，便于上层判断要补多少。 */
  readonly firstAvailableSequence: number;
  /** 本连接之前是否真的有过位置（决定是否需要"丢弃旧状态"）。 */
  readonly hadPosition: boolean;
  /** 只有 epoch 变化时才非空。 */
  readonly previousEpoch: string | null;
}

export interface PushChannelOptions {
  // …… 现有字段不变 ……
  /**
   * 服务端拒绝续传，或进程换了。上层必须重新加载完整状态，
   * 加载完成后调用 `channel.resumeConsumption()`。
   * 在本回调被调用期间通道处于 `resync_required`，不消费事件。
   */
  readonly onResynchronisationRequired?: (request: ResynchronisationRequest) => void;
  /** 重同步本身也失败（Fresh 连续被拒）。终态，需要人工或上层重置。 */
  readonly onFatal?: (error: Error) => void;
}

/** 上层确认状态已重新加载完毕；此前的调用均为 no-op 并记日志。 */
public resumeConsumption(): void;

/** 放弃当前连接并从头开始（Fresh），用于"重试"按钮。 */
public reset(): void;
```

### 6.2 兼容性处理

- `onResync(epoch)` 保留一个版本周期：epoch 变化时**同时**触发 `onResynchronisationRequired({reason:"epoch_changed"})` 与旧的 `onResync`，避免既有集成断裂。
- `resumeConsumption()` 在上层未走完重同步时调用，不得静默放行——记 `warn` 并保持 `resync_required`。

### 6.3 与服务端契约的对应

| 服务端事实 | 客户端动作 |
| --- | --- |
| `Welcome.resync_required = true` | → `resync_required`，`mustResync = true` |
| `GoingAway(reason = RESYNC_REQUIRED)` | 若 `mustResync` 已置起，仅记录；否则同样进入 `resync_required` |
| `GoingAway(reason = RESTART/SHUTDOWN)` | 走普通重试（保留现有行为） |
| `GoingAway(retry_after_ms)` | **仅**在普通重试路径使用；重同步路径忽略（不重试原位置） |
| `Welcome.history_complete = false` | `Application.incomplete`，即使 `resync_required = false` 也要通知上层 |

最后一行是本轮新发现的必要补充：**`history_complete = false` 但没有 `resync_required`** 是合法组合（Fresh 遇到淘汰，F-02/F-04），此时不需要重同步握手，但业务上确实缺了历史。当前客户端对此**完全无感**（`decoded.historyComplete` 在 `pushChannel.ts` 里一次都没被读）。

---

## 7. 数据一致性：三个位置各归谁

### 7.1 四个概念，不得合并

| 名称 | 定义 | 谁拥有 | 当前状态 |
| --- | --- | --- | --- |
| `transport sequence` | 服务端 Journal 分配的正序号 | 服务端 | 已实现（D-13-A） |
| `received` | 客户端解析到的最大序号 | PushChannel | **不存在**（只有 `lastSequence`） |
| `applied` | 连续前缀中最后一个**成功应用**的序号 | PushChannel | **不存在** |
| `resume_after` | 下次 `Hello` 上报的值 | PushChannel | 现等于 `received`，语义错误【代码】`pushChannel.ts:416-417` 先 `advanceTo` 后 `onEvent` |

### 7.2 哪个位置可以清零

| 位置 | 何时清零 | 依据 |
| --- | --- | --- |
| `lastSequence`（未来的 `applied`） | **仅在**握手被拒（`resync_required`）或 epoch 变化时 | 【代码】`:362-363` 已有 epoch 分支；拒绝分支【建议】新增 |
| `epoch` | 不得清零，只在 `Welcome` 里更新为服务端值 | 【代码】`:371` |
| `grantedChannels` | 不得清零；它是下一次 `resumeScope` 的依据 | 【代码】`:372` |

**关键**：拒绝后必须把 `lastSequence` 归零，否则下一轮还是同一个失效位置——这正是无限循环的根因。归零后下一轮是 Fresh（`resume_after = 0`），Fresh 豁免覆盖判定，服务端必然接受【代码】`session.rs` 的 `resume_after == 0` 短路。

### 7.3 哪些业务状态必须由上层重新加载

| 状态 | 现持有者 | 重同步时必须做什么 |
| --- | --- | --- |
| `pushEvents`（最多 50 条事件流） | `usePlatformConnection.ts:101-105`，**从不清空** | 清空 |
| `frames`（健康帧时间线） | 同上；只有手动 `startStream()` 会清（`:157`），与重同步无关 | 清空 |
| `health` / `server` / `handshake` | `refresh()` 的 unary 结果 | 重新执行 `refresh()` |
| 设备/组件列表 | 由健康帧派生 | 随 `frames` 一起重建 |

【代码】当前 `usePlatformConnection` **既没有清空逻辑，也没有接 `onResync`**，所以服务端换进程后页面会继续显示上一个进程的健康数据。

### 7.4 重同步完成的确认由谁发出

**由上层发出，不由客户端自行判定。** 理由：只有上层知道"我需要的完整状态是否都拉回来了"（健康快照、组件清单、后续可能的持仓/策略状态）。客户端只能证明"传输层重新连上了"。

因此：

- Fresh `Welcome` 到达 → 仍留在 `resyncing`，**不消费、不推进**。
- 上层 `refresh()`（或等价加载）完成 → 调 `resumeConsumption()` → `open`。
- 为避免"确认后才发现数据是旧的"，`resumeConsumption()` 应要求上层传入它刚刚建立的水位：

```ts
public resumeConsumption(options?: { appliedThrough?: number }): void;
```

`appliedThrough` 缺省为 0（Fresh 起点）。这才是 D-30-B"三维状态机"的真正接口面。

### 7.5 Fresh Welcome 之后如何防止旧状态被误认为已恢复

三条一起才成立：

1. `Welcome` 后**不**进入 `open`（状态机第 3 条规则）。
2. 期间 `onEvent` 不回调（所以旧 UI 不会被新数据"续上"而看不出断层）。
3. 上层清空 + 重新加载完成后写一条可见的"已重同步"记录（`onLog`），让运维能区分"从没断过"和"重同步过一次"。

**仅做第 1 条不够**：如果上层没清旧状态，恢复消费后新事件会叠加在旧数据上，看起来"连续"。所以第 3 条的可见记录不是装饰，是验收证据。

---

## 8. 与 D-30 三水位的边界

| 项 | 本轮 | D-30-A（独立） |
| --- | --- | --- |
| `received` / `applied` 分离 | **不实现**，只定义接口 | 实现 |
| 连续前缀推进（乱序完成不越过中洞） | 不实现 | 实现（`JOURNAL_GAP_PROTOCOL.md` §6.7.3） |
| 背压策略 | 不实现 | 实现（§6.7.4） |
| 断线重连上报 `applied` | 不实现 | 实现 |
| **连接状态机与重同步闸门** | **本设计**（D-30-D） | 依赖它 |

两者可以并行实施，但**必须先合 D-30-D**：因为 D-30-A 的验收第 5 条（"重连不越过未应用事件"）需要"拒绝后不得重试原位置"这个前提；若先做 A，重连仍会把同一个 `applied` 反复提交给服务端，A 的验收在拒绝场景下无法通过。

---

## 9. 测试矩阵（C-11…C-28 已执行；C-27…C-28 由专用 live 阶段验证）

新建编号族从 **C-11** 起（C-01…C-09 已占用，C-10 已并入 S-03 且不复用）。层级：`unit` = Vitest + `FakeSocket`/`FakeClock`（`testing.ts:21/73`）；`web-int` = Vitest + 真实调度器与本地 ws 桩；`live` = `live.test.ts` 连真实引擎。

| # | 名称 | 层级 | 前置 | 步骤 | 预期 | 对应验收 |
| --- | --- | --- | --- | --- | --- | --- |
| C-11 | `Welcome.resyncRequired=true` 不进入 open | unit | FakeSocket | 推 `welcomeFrame({resyncRequired:true})` | `currentState === "resync_required"`，且 `onStateChange` 从未出现 `"open"` | 任务 §三-A；规则 1 |
| C-12 | 该状态下不启动心跳、不推进位置 | unit | FakeClock | 同上，快进 `pingIntervalMs` | 无 `Ping` 出站；`sequence` 不变 | 任务 §三-A；§5.2 |
| C-13 | 确认前不消费事件 | unit | — | 拒绝后再推若干 `logFrame` | `onEvent` 零调用 | 任务 §三-E |
| C-14 | `GoingAway(RESYNC_REQUIRED)` 不走普通重试 | unit | — | 直接推 `goingAwayFrame(0, 1000, RESYNC_REQUIRED)` | 状态为 `resync_required`；`FakeClock` 快进 10s **无**新 socket | 任务 §三-A；规则 2 |
| C-15 | 两者连续出现只触发一次重同步 | unit | — | 先 Welcome 拒绝再 GoingAway | `onResynchronisationRequired` 恰好 1 次 | 任务 §六-「两者连续出现」 |
| C-16 | 拒绝后下一次 Hello 是 Fresh | unit | — | 拒绝后 `startResync()` | 出站 `Hello.resumeAfter === 0n`；`epoch` 保留原值 | 任务 §六-「不再使用原位置」 |
| C-17 | 不重复提交失效位置（**回归主用例**） | unit | FakeClock | 拒绝 → 快进 60s | 统计 socket 创建次数 **== 1**（修复前为 61） | 任务 §六-「不可恢复位置不会无限重试」 |
| C-18 | Fresh 成功不等于业务已重同步 | unit | — | Fresh `Welcome` 后推事件 | 状态仍 `resyncing`；`onEvent` 零调用 | 任务 §三-E；规则 3 |
| C-19 | 上层确认后恢复消费 | unit | — | `resumeConsumption()` 后推 `logFrame(seq=1)` | 状态 `open`；`onEvent` 1 次；`sequence === 1` | 任务 §三-E；§7.4 |
| C-20 | 普通断线仍可自动恢复并重放 | unit | — | 推事件→断线→快进→新 socket | 新 `Hello.resumeAfter === 上次已应用值`（现有 `:207` 用例不退化） | 任务 §三-D；§六-「普通网络断开」 |
| C-21 | epoch 变化走重同步而非死循环 | unit | — | 带旧 epoch 连接，Welcome 给新 epoch | 触发一次 `onResynchronisationRequired({reason:"epoch_changed"})`，`lastSequence === 0n`，下一轮 Fresh 成功 | 任务 §三-C；§六-「普通服务端重启」 |
| C-22 | 重同步有界：Fresh 连续被拒到达上限 | unit | — | 每次 Fresh 都回拒绝 Welcome，重复 `maxResyncAttempts` 次 | 进入 `failed`；之后快进 10 分钟无新 socket；`onFatal` 1 次 | 任务 §六-「重同步失败后的退避与人工恢复」 |
| C-23 | 重同步期间用户主动 close 不触发通知 | unit | — | 拒绝后立即 `close()` | 无 `onResynchronisationRequired` 后续调用；状态 `closed` | 任务 §六-「用户主动关闭期间不触发重同步」 |
| C-24 | 能区分 `RESYNC_REQUIRED` 与普通关闭 | unit | — | 分别推 `RESYNC_REQUIRED` 与 `SHUTDOWN` | 前者 `resync_required`，后者 `reconnecting` | 任务 §六-「普通服务端重启与 RESYNC_REQUIRED 的区别」 |
| C-25 | `history_complete=false` 无拒绝时也通知 | unit | — | `welcomeFrame({historyComplete:false, resyncRequired:false})` | 状态 `open` 但触发「历史残缺」回调（新增，见 §6.3） | 任务 §三-B；§6.3 末行 |
| C-26 | 上层未清旧状态时不得假装连续 | web-int | 真实 hook | 拒绝→Fresh→`resumeConsumption()` 前推事件 | `frames`/`pushEvents` 未被新事件续写 | 任务 §五；§7.5 |
| C-27 | 真实引擎：淘汰后 Web 客户端不再空转 | live | `journal_capacity` 小、连接两次 | 首次连接取位→关闭→等淘汰→重连 | 观察到一次 `resync_required` 后 socket 不再重建（与 C-17 同一断言，层级不同） | 任务 §三-A；端到端 |
| C-28 | 真实引擎：范围扩张触发重同步而非循环 | live | 同上 | 首次只订 `LOG`，重连时带 `LOG+HEALTH` | 一次 `resync_required`，不再重复握手 | 任务 §三-B；端到端 |

覆盖任务要求逐条对照：A 场景 → C-11/14/16/17/27；B 场景 → C-25/28；C 场景 → C-21；D 场景 → C-20；E 场景 → C-13/18/19/26。任务 §六 的九条要求逐条落在"对应验收"列，无遗漏项。

**可证伪性要求（已满足）**：C-17 先在未修改的 `pushChannel.ts` 上执行，结果为 `expected 61 to be 1`——60 秒内创建了 61 个 socket，与设计预测的「恒定 1 次/秒」一致。修改后同一用例通过，socket 次数为 1。这条红→绿证据是 D-30-D 有效性的主要依据。

### 9.2 实施记录（2026-12-10）

| 编号 | 结果 | 说明 |
| --- | --- | --- |
| C-11…C-19、C-21…C-25 | ✅ 通过 | `web/src/api/pushChannel.test.ts`，unittest 级，`FakeSocket`/`FakeClock` |
| C-17 | ✅ 通过（先红后绿） | 红：61 个 socket；绿：1 个 |
| C-20 | ✅ 通过 | 复用既有「断线后按已处理位置重连」用例，未退化 |
| C-26 | ✅ 通过（D33-F 补齐） | `web/src/App.c26.test.ts` 以文件级 `// @vitest-environment happy-dom` 在真实 DOM 中渲染 `App`，断言 rebuilding 下 stale/unknown 业务状态分别显示为不可用，且不出现 `Valid for epoch` / `continuous`。`happy-dom` 仅为 devDependency，未进入生产依赖或 bundle |
| C-27 / C-28 | ✅ 通过（2026-12-10） | `web/src/api/liveJournal.test.ts` 在专用 `config/journal-small.toml`（`journal_capacity = 4`）下以真实引擎、真实 WebSocket 与真实 gRPC 请求执行两条独立用例。C-27 先消费一条 LOG 记录位置，关闭连接后用真实 `GetHealth` 审计事件填满 journal，再以新鲜 `PushProbe` 读到 `first_available_sequence > lastSequence + 1` 后重连，观察到一次 `resync_required` 且不再创建 socket。C-28 第一次只订 `LOG`，重连时请求 `LOG+HEALTH` 而恢复范围仍为 `LOG`，服务端拒绝后同样只通知一次并停止握手。`scripts/integration.ps1` / `integration.sh` 增加独立阶段并在结束后恢复调用方原配置。 |

### 9.3 D33-F 定点收尾（2026-12-10）

| 项 | 结果 |
| --- | --- |
| 测试矩阵 70 条（E/H/C/D/B/S/G） | ✅ 全部有可追溯的 `it` 标题与断言，分布在 `web/src/state/recoveryController.test.ts`、`web/src/state/recoveryMatrix.test.ts`、`web/src/api/pushChannel.test.ts` |
| C-26 | ✅ 真实 DOM（`happy-dom`，devDependency），见 §9.2 |
| C-10 / D-09 / D-02 行为偏差 | ✅ 按冻结设计 v8 §17 修正，并补充状态迁移、integrity 与消费门断言 |
| C-27 / C-28 | ✅ 已由专用 live 阶段执行，见 §9.2 |

**D-30-D 已正式关闭（PASS / Closed，2026-12-11）。** D33-F 补齐客户端测试矩阵与 C-26；C-27/C-28 已于 2026-12-10 由真实引擎 live 测试通过（见 §9.2）。正式验收记录见 §9.4。

**C-21 与规则的冲突及取舍**：本表原写「epoch 变化 → 触发 `onResynchronisationRequired({reason:"epoch_changed"})`」，但任务书规则 D 要求「保留原有 epoch 变化处理兼容性」。实现按任务书执行：epoch 变化仍走既有路径（丢弃旧位置、把新 epoch 交给上层、连接保持 `open`），**不进入 `resync_required`**，也不覆盖 `sequence = 0`。因此 C-21 的断言改为「`onEpochChange` 恰好 1 次、`sequence === 0n`、状态为 `open`、`onResynchronisationRequired` 零调用」。协议没有细分拒绝原因，客户端也不猜。

### 9.1 现有测试设施的缺口

【代码】`testing.ts:224` 的 `goingAwayFrame(sequence, retryAfterMs)` **不接受 `reason`**。要写 C-14/C-24 必须扩展这个工厂（增加第三个参数）。这属于测试设施，不属生产协议。

**实施时已解决**：`goingAwayFrame(sequence, retryAfterMs, reason = CloseReason.SHUTDOWN, message = "server is shutting down")`，默认值保持旧行为，现有调用点未改。

### 9.4 D-30-D 正式验收（2026-12-11）

| 项 | 值 |
| --- | --- |
| 阶段 | D-30-D |
| 最终结论 | **PASS / Closed** |
| 验收基线 | `b251d780a66f47e35e830a1aff2788f1a7ed655a` |
| 验收日期 | 2026-12-11 |
| 验收范围 | C-11…C-28（含 C-27/C-28 真实引擎 live） |

**完成条件**

- C-11…C-28 全部通过；Web Job 与 End-to-end Job 均已覆盖。
- C-17 修复前记录为 **61 sockets**，修复后为 **1 socket**。
- C-27 真实引擎 live 验证通过：淘汰后一次 `resync_required`，不再重建 socket。
- C-28 真实引擎 live 验证通过：范围扩张后一次 `resync_required`，无第三次握手。
- CI 四个 Job 全部 success。
- 无剩余真实阻断问题。

**关键 CI 证据**

| 用途 | Commit | CI Run |
| --- | --- | --- |
| D-30-D 实现 | `d1be007` | `48353700560` |
| D33-F 最终修正 | `331c4c8` | `48570403647` |
| C-27/C-28 真实引擎验证 | `b251d78` | `48582401800` |

`48582401800` 的 Rust、Web、Python、End-to-end 四个 Job 均成功；End-to-end 日志确认 C-27、C-28 两条 live 测试通过。

**C-17 证据限制（保留）**

C-17 修复前 61 sockets、修复后 1 socket 的证据来自提交信息、设计记录和修复前代码路径核对。**未保留独立失败 CI Run 或原始失败日志。** 该限制属于历史证据归档强度问题，不影响本次 PASS 结论，但不得表述为存在独立 CI 失败记录。

**保留技术债（非阻断）**

1. C-27 与恢复桥接中途淘汰不是同一路径。
2. `journal_capacity < event_buffer` 仅在专用测试配置中产生 warning。
3. C-27 使用 `GetHealth` 审计 LOG 生成测试事件。
4. C-28 复用小 journal 测试阶段，但自身不依赖 journal 淘汰。
5. M3_4 与 D30 文档的部分归属表述及状态摘要滞后。

上述事项不构成 D-30-D 正式关闭的阻断条件。

**状态引用说明**：`docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md` v8 是 2026-12-10 的冻结设计快照，其中“D-30-D Conditional Pass”等表述为设计当时的历史记录，不作为当前状态来源；D-30-D 的当前状态以本 §9.4 为准。

---

## 10. 兼容性影响

| 面 | 影响 | 处理 |
| --- | --- | --- |
| Proto | **无**（纯客户端语义） | — |
| 服务端 | **无** | — |
| `PushState` 联合类型 | 新增 `resync_required`、`resyncing`、`failed` | `models.ts:59-64` + `App.tsx:118` 的 `PushBadge` 需补分支；否则新状态渲染为空白 |
| `onResync` | 语义被 `onResynchronisationRequired` 取代，保留一版 | 双触发，标注 deprecated |
| 旧客户端 + 新服务端 | **已在线缺陷**（D-13-B 之后） | 本设计修完前，UI 在"离线期间改订阅"时会进入 1Hz 空转 |
| 新客户端 + 旧服务端 | 旧服务端从不置 `resync_required`，只可能走 epoch 分支 | 行为不退化；`history_complete` 旧服务端也有，C-25 可生效 |
| 第三方客户端 | 契约建议写进 `JOURNAL_GAP_PROTOCOL.md` §7 | 仅文档 |

---

## 11. 风险与未决问题

| # | 项 | 状态 |
| --- | --- | --- |
| R-1 | `GoingAway.retry_after_ms` 是 `uint32`，无法表达"不要重连"（D-31）。本设计用**客户端终态**绕开，不改 Proto | 【建议】 |
| R-2 | `resync_required` 的 `reason` 目前只能从 `GoingAway.message` 文本里猜；`Welcome` 没有原因字段 | 【未验证】是否需要新增 Proto 字段（属 D-31，不在本轮） |
| R-3 | "重同步完成"由上层确认，若上层忘记调用 `resumeConsumption()`，通道会永久停在 `resyncing` | 【建议】加超时日志与 `onStateChange` 可见性；不做自动放行 |
| R-4 | `maxResyncAttempts` 的取值没有实测依据 | 【未验证】建议 2（一次 Fresh + 一次重试） |
| R-5 | 上层清空状态会丢失"断线前最后可见的数据"，产品或可接受短暂空白 | 需产品确认 |
| R-6 | `resumeScope` 随订阅数线性增长（既有 R-6） | 未变 |
| R-7 | 现有 live 用例只验证服务端拒绝，客户端行为零覆盖 | 【代码】`live.test.ts:548-573` |
| R-8 | `PushBadge` 若未更新，新状态会显示为空 | 实施时必须同步 |

---

## 12. D-30 后续实施拆分

| 子项 | 内容 | 依赖 | 建议顺序 |
| --- | --- | --- | --- |
| **D-30-D** | 本设计：连接状态机、拒绝不重试、重同步闸门、上层接口、`PushState` 扩展 | 无 | **1（阻断线上缺陷，建议立即）** |
| D-30-A | 三水位 `received`/`applied` 分离 + 连续前缀推进 + 背压 | D-30-D（验收第 5 条需要闸门） | 2 |
| D-30-B | 三维状态机（`Stream`/`Application`/…）+ `mustResync` 统一契约 | D-30-D、D-30-A | 3 |
| D-30-C | Gap / ReplayComplete / `resync_required` 三条路径统一 | D-30-B、D-13-C | 4 |
| D-13-C | `Gap` 帧与 `contains_gap` | — | 可与 D-30-D 并行 |

D-30-D 的完成条件（已于 2026-12-11 满足）：C-11…C-28 全绿，且 C-17 在修复前被证明为红。C-27/C-28 已由专用 live 阶段执行；D-30-D 状态为 **PASS / Closed**，正式验收记录见 §9.4。

---

## 13. 本轮未做

- 未修改任何生产代码（Rust / Python / TypeScript）。
- 未修改 `proto/` 与生成代码。
- 未修改 `testing.ts` 的 `goingAwayFrame`（C-14/C-24 的实施前置，已登记）。
- 未实施 D-30-A/B/C、D-13-C、M3.4。
- 未关闭 D-13 / D-30（两者均 open）。
- 未执行任何新增测试（矩阵全部为设计条目）。
