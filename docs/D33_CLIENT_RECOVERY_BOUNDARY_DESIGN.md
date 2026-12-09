# D-33 客户端恢复边界修复——正式方案设计

- 文档：docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md
- 状态：**设计定稿，待人工审查**（未实施）
- 基线：main @ d1be007a814204e016a24948dd8fdc63893399ab
- 前置：D-30-D（有条件通过，未关闭）、D-13-B（服务端基线 65bfe63）
- 上游设计：docs/D30_CLIENT_RESYNC_DESIGN.md
- 本轮授权：只写本文档 + 提交推送；不改生产代码、不改测试代码、不改依赖与锁文件、不改 CI

---

## 0. 摘要

D-30-D 已把「服务器拒绝恢复」这一**传输层事实**正确表达出来（状态机停在 resync_required，不再无限重试）；但**业务层如何重建、由谁确认、确认与哪一次重建结果绑定**仍然没有契约。

现状用一个 ref（resyncPending）加两个 boolean（resyncRequired / historyIncomplete）表达恢复过程，导致：

1. 业务状态**没有真正重建完**就自动恢复消费（三个 unary 探测成功即视为「已重建」）；
2. 顶部 Refresh 与自动重建并发时，**旧结果可以提前确认**；
3. 重建失败后 UI 上的 Confirm **可以绕过失败状态**；
4. 不存在「当前重建事务」的概念，因此也没有办法拒绝**陈旧确认**。

本方案的核心是把恢复过程提升为**显式的恢复事务（recovery transaction）**：

- 传输层（PushChannel）状态机**不改**；
- 上层新增 RecoveryPhase 八态状态机，由**纯 reducer** 保证迁移合法性；
- 每次重建分配**单调递增的 batch id**，重建结果、确认动作、并发刷新都以 batch id 精确匹配，不匹配即丢弃（generation fencing）；
- refresh 采用 **single-flight + fencing 组合**：同一事务内在途请求复用，跨事务旧结果整体作废；
- **人工确认**：只有「完整业务状态重建成功」才进入 awaitingConfirmation，用户确认后才允许 Fresh 连接与恢复消费；
- C-18 矩阵行按实现真实时序**修正**，并补两条真正可构造的用例；
- C-26 用 **happy-dom 文件级环境 + 纯 reducer 的 node 单测** 落地，最小依赖、不污染现有 node 测试。

---

## 1. 基线与可核验事实

| 项 | 值 | 核验方式 |
| --- | --- | --- |
| 分支 | main | 本地 + origin |
| HEAD | d1be007a814204e016a24948dd8fdc63893399ab | git rev-parse / GitHub API |
| 父提交 | 5be9a89e6774007216d374ca7c953c3144571c61 | git rev-parse d1be007^ |
| 工作树 | 干净 | git status --porcelain |
| D-30-D 改动 | 12 文件 +843/−59，仅 web/ 与 docs/ | git diff --stat 5be9a89..d1be007 |
| CI | Run 48353700560，head=d1be007，success，四 job 全绿 | GitHub REST |
| 单测 | 65 passed / 26 skipped (91)，pushChannel.test.ts 41 | npm test 实跑 |
| Node / npm | v24.15.0 / 11.12.1 | node -v |
| vitest | ^3.2.0，environment: node，include src/**/*.test.ts | web/vitest.config.ts:18-22 |
| React | ^19.1.0（react 与 react-dom） | web/package.json:28-29 |
| DOM 测试依赖 | 无 jsdom、无 happy-dom、无 @testing-library/react | web/package.json:31-42 |

关键文件规模（本文引用的行号以此基线为准）：

| 文件 | 行数 | 角色 |
| --- | --- | --- |
| web/src/api/pushChannel.ts | 783 | 传输层状态机 |
| web/src/hooks/usePlatformConnection.ts | 331 | 上层生命周期（本轮主要改动点） |
| web/src/App.tsx | 293 | 视图 |
| web/src/models.ts | 约 130 | 视图类型 |
| web/src/api/pushChannel.test.ts | 827 | 传输层用例 |
| web/src/api/testing.ts | 约 200 | FakeSocket / FakeClock / SocketFactory |

---

## 2. 当前实现问题清单（逐项证据）

严重度：**P0** = 会让用户看到「已恢复」的假象；**P1** = 恢复语义不成立或有并发漏洞；**P2** = 语义不精确、可维护性问题。

| # | 问题 | 证据（file:line） | 后果 |
| --- | --- | --- | --- |
| D33-P1 | **自动确认**：拒绝后立即跑 unary 探测，成功即调用 resumeConsumption | usePlatformConnection.ts:138-152（置 resyncPending 并 refresh）、:181-193（成功后自动 resumeConsumption） | 「基础 API 探测成功」被当作「业务状态重建成功」，与 D-30-D 7.4 节的设计意图不一致 |
| D33-P2 | **UI 文案与行为矛盾**：文案说「确认前保持暂停」，但按钮通常不会出现 | App.tsx:126-137 与 :181-193 | 用户无法执行「明确确认」；出现的唯一窗口是 refresh 慢的竞态 |
| D33-P3 | **refresh 无 single-flight**：顶部 Refresh 按钮与自动重建共用 refresh，无在途复用、无序号校验 | usePlatformConnection.ts:166-198；App.tsx 顶部按钮绑定 actions.refresh | 先发后到的旧请求可用旧数据触发确认 |
| D33-P4 | **失败绕过**：refresh 失败只 setError，resyncPending 保持 true；Confirm 走 :283-291 分支直接 resumeConsumption | usePlatformConnection.ts:194-196、:278-291 | 未完成重建即可建立 Fresh 连接并恢复消费 |
| D33-P5 | **拒绝时不标记 unary 数据为陈旧**：只清 pushEvents / frames，health / server / handshake 原样显示 | usePlatformConnection.ts:138-152 | 重建期间旧健康快照仍被当作当前状态展示 |
| D33-P6 | **拒绝时不停止健康流**：startStream 的异步循环与恢复过程无关联 | usePlatformConnection.ts:215-247 | 拒绝后旧的 gRPC-Web 流仍在写入 frames，与新状态语义冲突 |
| D33-P7 | **onResync 生产零消费者**：epoch 变化只清空通道位置 | pushChannel.ts:105、:491-497；hook 构造参数 :120-160 未传 onResync | 服务端换进程后 UI 继续显示上一进程的健康数据（D-30-D 7.3 节自述） |
| D33-P8 | **historyIncomplete 永不复位**：只置 true | usePlatformConnection.ts:89、:126-137 | 一次残缺恢复后横幅永久显示 |
| D33-P9 | **resumeConsumption 会拆掉健康 socket**：非 resync_required 时置 pending 再 refresh，随后 refresh 调 channel.resumeConsumption → rebuildFresh | usePlatformConnection.ts:278-291；pushChannel.ts:323、:338-356 | 多余重连；在 epoch 路径上尤其无意义 |
| D33-P10 | **C-18 伪覆盖**：对已 detach 的 socket 推 Welcome | pushChannel.test.ts:671-684；pushChannel.ts 的 discardSocket 会使 onmessage=null | 用例实际只证明「摘除的 socket 不回调」，没有证明矩阵语义 |
| D33-P11 | **C-20 无矩阵映射**：等价用例存在但文档只写「复用既有用例」 | pushChannel.test.ts:260-283；D30 文档 :404 | 审阅者无法从矩阵追到用例 |
| D33-P12 | **C-26 未编写**：无 DOM 环境 | vitest.config.ts:18-22；web/package.json:31-42；D30 文档 :390、:405 | 「上层不得假装连续」这一条零覆盖 |
| D33-P13 | **maxResyncAttempts 口径**：仓库内文档一致（CHANGELOG 默认 5；D30 :439 是「建议值 2」），错误在上一轮交付报告 | CHANGELOG.md:83；pushChannel.ts:245；D30 文档 :439 | 读者可能把 R-4 的建议误读为现状默认值；需在文档中显式措辞 |
| D33-P14 | **状态由散装 boolean 表达**，无法枚举合法/非法组合 | usePlatformConnection.ts:87-96 | 迁移合法性不可验证、不可测试，正是 P1–P4 的结构性成因 |

结论：P1–P4、P14 不是四个独立 bug，而是**缺少「恢复事务」这一概念**的四个症状。D-33 的价值在于一次性消除成因，而不是逐条打补丁。

## 3. 当前状态机（现状，非目标）

### 3.1 传输层（PushChannel，9 态，保持不变）

    idle ──connect──▶ connecting ──Welcome ok──▶ open
                        │  ▲                        │
                 失败/超时│  └──── 退避重试 ◀── 断开 ─┘
                        ▼
                   recovering / reconnecting
                        │
           Welcome.resyncRequired / GoingAway(RESYNC_REQUIRED)
                        ▼
                  resync_required ──resumeConsumption()──▶ resyncing ──Welcome ok──▶ open
                        │                                   │
                  超限/致命                            Fresh 被拒
                        ▼                                   ▼
                     failed                          resync_required（去重后再次通知上层）

不变量（现状已成立，D-33 不改）：

- 非 open 状态下 onEvent 不回调（pushChannel.ts:595-600 丢弃并告警）；
- 同一拒绝只通知一次上层（resyncNotified，:231、:700-703）；
- Welcome 与 GoingAway 描述同一次拒绝时去重（:678-680）；
- 连续拒绝计数由通道自己限制（:683-693），超限进 failed。

### 3.2 上层（现状：隐式状态）

上层没有状态机，只有以下散装状态：

| 变量 | 位置 | 含义 |
| --- | --- | --- |
| resyncRequired (boolean) | :86 | 是否显示重建横幅（被当作「是否暂停」） |
| resyncPending (ref) | :96 | 「重建尚未完成」（被当作事务标识，但没有代次） |
| busy / error | :85、:88 | unary 探测是否在途 / 失败文本 |
| historyIncomplete (boolean) | :89 | 历史残缺 |
| pushState | :84 | 传输层状态镜像 |

合法组合只能是其中之一，但代码没有任何地方强制，因此下面这些路径都能走到：

- **路径 A（自动确认）**：拒绝 → refresh 成功 → resumeConsumption（无用户参与）；
- **路径 B（旧结果提前确认）**：拒绝 → 自动 refresh 开始 → 用户点顶部 Refresh → 第二次 refresh 先返回 → 第二次触发 resumeConsumption → 第一次返回时 resyncPending 已为 false，其数据直接覆盖 view（无代次校验）；
- **路径 C（失败绕过）**：拒绝 → refresh 失败（resyncRequired 仍 true）→ 用户点 Confirm → :283 判断 channel 处于 resync_required → 直接 resumeConsumption；
- **路径 D（健康 socket 被拆）**：通道已 open（例如 :283 判断不成立的分支）→ :288-290 置 pending 并 refresh → refresh 成功后 channel.resumeConsumption() → rebuildFresh 拆掉健康连接。

这四条路径就是 D33-01 要求「特别检查的非法路径」的现状版本：它们全部可达，且没有一条会被拒绝或记录。

---

## 4. 目标状态机

### 4.1 分层原则

- **传输层不平移**：PushChannel 保持 9 态与全部现有不变量，D-33 **不修改**其状态机、不新增传输层状态。理由：D-30-D 已验证该层，D-33 的问题全在上层；改传输层等于重开 D-30-D 验收。
- **上层新增恢复状态机**：RecoveryPhase 只描述「业务状态是否可信、是否已获授权恢复消费」，与 PushState 正交。
- **两层通过两条事实连接**：通道进入 resync_required（拒绝），通道进入 open 且当前处于 freshConnecting（Fresh 成功）。

### 4.2 状态定义

| 状态 | 含义 | 是否允许消费 | 是否可确认 | 传输层应处状态 |
| --- | --- | --- | --- | --- |
| idle | 未连接 / 用户主动断开 / 页面初始 | 否 | 否 | idle / closed |
| steady | 正常：通道 open 且业务状态可信 | **是** | 否 | open |
| rebuilding | 已开始重建事务，探测在途 | 否 | 否 | resync_required |
| rebuildFailed | 重建事务失败，业务状态不完整 | 否 | **否** | resync_required |
| awaitingConfirmation | 重建成功，等待用户明确确认 | 否 | **是**（仅当前 batch） | resync_required |
| freshConnecting | 用户已确认，Fresh 连接已发起，等待 Welcome | 否 | 否 | resyncing / connecting |
| fatal | 不可恢复（通道 failed / 协议错误 / 确认后再次被拒超限） | 否 | 否 | failed |
| stopped | 恢复过程中用户主动关闭 | 否 | 否 | closed |

说明：

- **suspended 不作为独立状态**：拒绝 → 同步清理 → 立即进入 rebuilding，中间不存在可观察的「等待区」（见 4.6 的原子性要求）。这样可避免出现「已暂停但既没在重建、也没在等待确认」的悬挂态。
- **freshConnecting 与 awaitingConfirmation 之间存在真实窗口**：用户确认后、Fresh Welcome 到达前，通道处于 resyncing；此期间不允许消费（传输层本就丢弃），且不允许再次确认。

### 4.3 不变量（实施时以断言/单测固定）

| # | 不变量 |
| --- | --- |
| I1 | phase 属于 {rebuilding, rebuildFailed, awaitingConfirmation} ⇒ channel.currentState === "resync_required" |
| I2 | phase === steady ⇒ channel.currentState === "open" 且没有生效中的重建事务 |
| I3 | 允许消费 ⟺ phase === steady（UI 只在该状态追加 pushEvents / frames） |
| I4 | awaitingConfirmation ⇒ summary.complete === true 且 summary.batch === state.batch |
| I5 | confirm 只在 awaitingConfirmation 且 batch 匹配且 summary.complete 时被接受 |
| I6 | 任何异步结果只在 batch === state.latestBatch 时被应用；否则丢弃并记日志 |
| I7 | 拒绝发生时，上一 epoch 的 pushEvents / frames 立即清空，且清空发生在任何异步操作之前 |

### 4.4 迁移图

    idle ──open──▶ steady ──拒绝──▶ (清旧态) ──▶ rebuilding
      ▲              │                                │
      │         epoch 变化（软刷新，不改 phase）        ├──成功──▶ awaitingConfirmation ──确认(batch 匹配)──▶ freshConnecting ──open──▶ steady
      │              │                                │                                                          │
      │              └──onFatal──▶ fatal ◀────────────┴──失败──▶ rebuildFailed ──重试──▶ rebuilding              └──再次拒绝──▶ rebuilding
      │
      └──用户断开（任意恢复态）──▶ stopped ──connect──▶ idle

### 4.5 合法迁移表

batch = 单调递增的探测批次号（见 6 节）。下表「守卫」不成立时的行为见 4.6。

| # | from | 事件 | 守卫 | 动作 | to |
| --- | --- | --- | --- | --- | --- |
| T1 | idle | 通道 onStateChange(open) | 无恢复事务 | 记录 open | steady |
| T2 | steady | onResynchronisationRequired(request) | 无 | batch 自增；清 pushEvents/frames；停止健康流；标记 unary 数据 stale；记 warn 日志；启动重建（reason=refused） | rebuilding |
| T3 | steady | onResync(epoch) | 无 | 清 pushEvents/frames；记 epoch 变化日志；启动**软刷新**（不改 phase，不调 resumeConsumption） | steady |
| T4 | rebuilding | 探测批次成功（batch 匹配） | 全部步骤成功且摘要 complete | 写 summary；phase 置 awaitingConfirmation | awaitingConfirmation |
| T5 | rebuilding | 探测批次失败（batch 匹配） | 任一步骤失败或超时 | 写 summary.complete=false 与 failures；phase 置 rebuildFailed | rebuildFailed |
| T6 | rebuilding | 用户点「重试重建」 | 无 | batch 自增；重新启动探测 | rebuilding |
| T7 | rebuilding | 再次收到 refusal | 无 | batch 自增（旧批次因 I6 作废）；重新启动探测 | rebuilding |
| T8 | rebuildFailed | 用户点「重试重建」 | 无 | batch 自增；启动探测 | rebuilding |
| T9 | awaitingConfirmation | confirmRebuild(batch) | batch === state.batch 且 summary.complete 且通道为 resync_required | 记 approve 日志；channel.resumeConsumption() | freshConnecting |
| T10 | freshConnecting | 通道 onStateChange(open) | 无 | 记 resumed 日志；清 stale 标记 | steady |
| T11 | freshConnecting | onResynchronisationRequired | 无 | 同 T2（新事务） | rebuilding |
| T12 | 任意 | onFatal(detail) | 无 | 记 error；batch 自增（作废在途） | fatal |
| T13 | 任意恢复态（rebuilding/rebuildFailed/awaitingConfirmation/freshConnecting） | 用户 disconnectPush | 无 | batch 自增；channel.close()；清 summary | stopped |
| T14 | stopped | 用户 connect | 无 | channel.connect() | idle（收到 open 后 T1 进 steady） |
| T15 | rebuilding | 用户取消重建（若实现取消按钮） | 无 | batch 自增；停留 rebuildFailed(cancelled) | rebuildFailed |
| T16 | steady | 用户点顶部 Refresh | 无 | 启动**普通刷新**（不改变 phase，不改事务） | steady |

### 4.6 非法迁移与拒绝行为

| # | 非法迁移 | 拒绝方式 |
| --- | --- | --- |
| X1 | rebuilding → confirmRebuild | 不改变状态；记 warn 「confirm ignored: rebuild in flight」；fail 计数 +1 |
| X2 | rebuildFailed → confirmRebuild | 不改变状态；记 warn 「confirm ignored: rebuild failed」；按钮必须为 disabled |
| X3 | awaitingConfirmation → confirmRebuild(旧 batch) | 不改变状态；记 warn 「confirm ignored: stale transaction」 |
| X4 | awaitingConfirmation → confirmRebuild(batch) 但通道已不在 resync_required | 不改变状态；记 warn 并触发一次重建（通道状态与 phase 不一致，说明有外部干预） |
| X5 | freshConnecting → confirmRebuild | 不改变状态；记 warn 「confirm ignored: already confirmed」 |
| X6 | steady → freshConnecting（无 confirm 的 resumeConsumption） | 不改变状态；记 warn；这是 P9 的防线 |
| X7 | fatal → 任意恢复迁移（除 stopped） | 不改变状态；只能 disconnectPush 后 connect |
| X8 | 旧批次结果 → 应用 | 丢弃（I6），记 debug 日志，不改变状态 |
| X9 | rebuildFailed → awaitingConfirmation（部分成功被当作成功） | 不允许：summary.complete=false 永远不能进 awaitingConfirmation |

**原子性要求**：所有迁移在 reducer 内同步完成；守卫与提交之间不得有 await；异步结果必须携带 batch 并作为迁移事件的一部分进入 reducer。React 侧用一个 useReducer + 一个 useEffect 完成「事件 → 状态」，禁止在多个 useState 之间手工维护一致性（这正是 P14 的修复）。

### 4.7 重复事件与重复操作

| # | 场景 | 处理 |
| --- | --- | --- |
| D1 | 同一次拒绝由 Welcome 与 GoingAway 各报一次 | 传输层已去重（:700-703）；上层额外要求「同一 batch 内的 refusal 只启动一次重建」 |
| D2 | 用户在 rebuilding 期间连点三次 Confirm | 按钮 disabled + X1 防线 |
| D3 | 用户在 awaitingConfirmation 连点两次 Confirm | 第一次进 freshConnecting，第二次命中 X5 |
| D4 | confirm 后 Fresh 被拒、再次进入 rebuilding 后又收到同一 refusal | 新 batch，正常处理（这是真实的新拒绝） |
| D5 | 页面重复 mount（React StrictMode 双调用 effect） | 通道本身幂等（connect 二次 no-op）；hook 的 cleanup 关闭通道，重建时 batch 自增使旧事务作废 |

### 4.8 超时

| 对象 | 超时 | 超时后 |
| --- | --- | --- |
| 重建探测批次 | probeTimeoutMs，默认 10000（常量，可注入测试） | 该批次以 failures 形式失败 → rebuildFailed |
| Fresh 连接 Welcome | 传输层既有 handshakeTimeoutMs，默认 5000 | 通道 failCurrent → 退避重试；上层仍处 freshConnecting，不显示 steady |
| 用户确认 | 无超时（事务保持 awaitingConfirmation，直到用户操作或断开） | — |

---

## 5. 人工确认接口契约

### 5.1 类型

    // web/src/hooks/usePlatformConnection.ts（或拆到 web/src/recovery/，见 §13）

    type RecoveryPhase =
      | "idle"
      | "steady"
      | "rebuilding"
      | "rebuildFailed"
      | "awaitingConfirmation"
      | "freshConnecting"
      | "fatal"
      | "stopped";

    type RebuildBatch = number; // 单调递增，从 1 开始

    interface RebuildStepResult {
      name: "version" | "negotiate" | "health" | "channels";
      ok: boolean;
      startedAt: number;
      durationMs: number;
      error?: string;
    }

    interface RebuildSummary {
      batch: RebuildBatch;
      requestedAt: number;
      completedAt: number | null;
      reason: "refused" | "retry" | "epoch";
      complete: boolean;
      steps: RebuildStepResult[];
      // 以下是「重建结果摘要」用于 UI 展示（D33-08 要求）
      pushStateAtStart: PushState;
      eventsDiscarded: number;   // 拒绝时清理掉的本地产物数量
      health: { ok: boolean; status?: string; uptimeMs?: number } | null;
      negotiate: { ok: boolean; epoch?: string; protocol?: string; resumed?: boolean } | null;
      version: { ok: boolean; version?: string } | null;
      channels: { ok: boolean; granted: string[] } | null;
      error?: string;
    }

    // reducer 事件
    type RecoveryEvent =
      | { type: "refusal"; request: ResyncRequest }
      | { type: "epochChanged"; epoch: string | null }
      | { type: "rebuildStarted"; batch: RebuildBatch; reason: RebuildSummary["reason"] }
      | { type: "rebuildSucceeded"; batch: RebuildBatch; summary: RebuildSummary }
      | { type: "rebuildFailed"; batch: RebuildBatch; summary: RebuildSummary }
      | { type: "retryRequested"; batch: RebuildBatch }
      | { type: "confirmRequested"; batch: RebuildBatch }
      | { type: "channelOpened" }
      | { type: "fatal"; detail: string }
      | { type: "disconnectRequested" }
      | { type: "connectRequested" }
      | { type: "refreshRequested" };

### 5.2 对外接口（hook 返回）

| 名称 | 签名 | 语义 | 不满足前置条件时 |
| --- | --- | --- | --- |
| phase | RecoveryPhase | 当前恢复阶段 | — |
| canConfirm | boolean | 派生值：phase === awaitingConfirmation && summary.complete && summary.batch === batch | 恒 false |
| confirmRebuild | (batch: RebuildBatch) => void | 唯一允许建立 Fresh 连接并恢复消费的入口 | 被 reducer 拒绝（X1–X5），不改状态，warn 日志 |
| retryRebuild | () => void | 仅 rebuilding/rebuildFailed 有效 | 被拒绝，不改状态 |
| disconnectPush | () => void | 任意状态 → stopped | — |
| rebuildSummary | RebuildSummary | null | 供 UI 展示重建摘要 | — |
| refresh | () => Promise<void> | 普通刷新（T16），**不触发恢复、不调 resumeConsumption** | — |

### 5.3 关键约束（逐条对应任务书）

| 约束 | 实现方式 | 违反时的用例 |
| --- | --- | --- |
| refresh 成功不得自动 resumeConsumption | 结论：refresh 只写数据；唯一调用 channel.resumeConsumption 的位置是 confirmRebuild 的确认分支 | C-30 |
| 只有完整重建成功才进 awaitingConfirmation | reducer 在 rebuildSucceeded 内断言 summary.complete，否则落到 rebuildFailed | C-31 |
| 确认不能绕过 rebuildFailed | X2 守卫；同时 App.tsx 按钮 disabled | C-32 |
| 确认只针对当前有效重建结果 | batch 精确匹配（I5） | C-33 |
| 旧确认不能确认新事务 | batch 单调递增，陈旧 batch 被 X3/X8 丢弃 | C-33 |
| 确认后 Fresh 失败不得恢复旧流 | freshConnecting 只接受 channelOpened；fatal/再次 refusal 走 T11/T12，不回到 steady | C-34 |
| 未收 Fresh Welcome 不得消费 | 传输层非 open 丢弃事件；上层只在 steady 追加；freshConnecting 期间 UI 不展示「已恢复」 | C-34 |

### 5.4 UI 契约（App.tsx）

| phase | Push 卡片主文案 | 主按钮 | 次按钮 |
| --- | --- | --- | --- |
| steady | 正常状态文案 | Reconnect（现有） | Refresh |
| rebuilding | 「Rebuilding business state… consumption stays paused.」 | 无（disabled 的 Confirm） | 取消 |
| rebuildFailed | 「Rebuild failed: <首个失败步骤>。Consumption stays paused.」+ 摘要 | Retry rebuild | 复制错误 |
| awaitingConfirmation | 「Rebuild complete (batch #N): version / negotiate / health / channels 全部成功。Review the summary, then confirm to reconnect.」+ 摘要表 | **Confirm state rebuilt**（仅此状态下 enabled） | Retry rebuild |
| freshConnecting | 「Reconnecting to the server…」 | disabled | 取消 |
| fatal | 错误详情 | Retry（disconnect+connect） | — |

一致性要求（D33-08）：不得出现「文案说暂停但按钮不存在」或「确认按钮在失败态可点」；按钮 enabled 状态必须由 canConfirm 派生，禁止在 App.tsx 内另算条件。

---

## 6. single-flight 与 generation fencing

### 6.1 三种机制的分工

| 机制 | 解决的问题 | 不解决的问题 |
| --- | --- | --- |
| single-flight（同 key 复用在途 Promise） | 同一时刻多个调用者发同一请求（顶部按钮 + 自动重建） | 先后到达的旧响应覆盖新结果 |
| generation fencing（结果携带代次，应用前校验） | 旧代次结果被丢弃 | 无法减少重复请求本身 |
| 串行队列（串行化探测） | 探测之间不交错 | 增加延迟，不必要 |

结论：**采用 single-flight + generation fencing 组合，不引入串行队列**。

- 普通刷新（T16）与恢复探测（T2/T6/T8）分成两条通道：普通刷新 single-flight（key = "plain"），恢复探测按 batch 独立（key = batch）。二者互不阻塞，因为语义不同：前者只更新展示数据，后者是恢复事务的一部分，必须完整成功才算数。
- 所有响应在应用前校验 generation：
  - 普通刷新：校验 state.plainRefreshGeneration（每次请求自增）；
  - 恢复探测：校验 batch === state.batch。

### 6.2 七个并发场景

设一次拒绝后 batch = N，探测 P(N) 在途。

| # | 场景 | 期望行为 | 依据 |
| --- | --- | --- | --- |
| S1 | 自动重建 P(N) 在途，用户点顶部 Refresh | 普通刷新与恢复探测并行，互不等待；普通刷新**不**改变 phase、**不**能触发确认；P(N) 结果只由 batch 校验决定 | T16 + I6 |
| S2 | 用户连点两次顶部 Refresh | 第二次复用第一次的 Promise（single-flight），只发一轮请求 | 6.1 |
| S3 | 第一次 Refresh 晚返回，第二次已返回 | 第一次结果被 generation 校验丢弃，不覆盖新数据 | I6 |
| S4 | 第二次 Refresh 先返回、第一次后返回 | 同上，先返回者已提交，后返回者丢弃 | I6 |
| S5 | 重建失败后用户点 Retry | batch = N+1，旧批次的迟到响应因 batch 不匹配被丢弃 | T8 + I6 |
| S6 | 重建期间再次收到 RESYNC_REQUIRED | 传输层已对同一拒绝去重；若是**新**拒绝（例如服务端再次重启），batch = N+1，旧探测作废（I6），重新开始 | T7 + D1 |
| S7 | 确认时仍有未完成的普通刷新在途 | 确认只依赖 summary 与 batch，不等待普通刷新；在途刷新返回后仍按 generation 校验，若已进入 freshConnecting 则只更新展示数据，不改变 phase | T9 + I6 |

### 6.3 旧数据不得覆盖新结果的形式化

    应用结果 R（batch = b，类型 = t）当且仅当：
      if t === "rebuild":  b === state.batch && phase ∈ {rebuilding}
      if t === "plain":    b === state.plainRefreshGeneration

任一条件不成立 → 丢弃 + debug 日志 + 计数（用于测试断言「丢弃次数」）。

### 6.4 为什么不是「只做 single-flight」

single-flight 只共享「同一时刻」的请求。恢复期间用户可能先点一次顶部 Refresh、等它返回、再点一次，两次不同时刻的请求无法共享；若第二次返回的旧响应携带旧 epoch 数据，会污染展示并可能让用户误以为已恢复。fencing 提供的是**与时间无关**的正确性，single-flight 只是减少请求数。两者叠加才是完整答案。

---

## 7. 失败与恢复边界（完整路径）

约定：「允许消费」列指 UI 是否追加事件到业务状态；传输层是否投递由 PushState 决定（非 open 一律丢弃）。

| # | 情形 | 触发 | 目标行为 | 目标 phase | 允许消费 | 测试 |
| --- | --- | --- | --- | --- | --- | --- |
| F1 | 网络超时（探测） | 批次内请求超过 probeTimeoutMs | 该批次失败，摘要记录 error=timeout | rebuildFailed | 否 | C-35 |
| F2 | API 失败（4xx/5xx） | 任一 probe 拒绝 | 批次失败，摘要记录 status 与 message | rebuildFailed | 否 | C-31 |
| F3 | 部分成功 | 3 个 probe 中 2 个成功 | **整体失败**：complete=false，已成功项的摘要保留 | rebuildFailed | 否 | C-31 |
| F4 | 部分失败（通道授权） | channels 协商失败/为空 | 整体失败；channels.ok=false | rebuildFailed | 否 | C-31 |
| F5 | 重复点击 Confirm | awaitingConfirmation 连点 | 第一次进 freshConnecting；后续被 X5 拒绝 | freshConnecting | 否 | C-33 |
| F6 | 重复点击 Retry | rebuilding 连点 | single-flight 复用同一批次 | rebuilding | 否 | C-36 |
| F7 | 用户主动关闭 | disconnectPush | 关闭通道、batch 自增作废在途、清摘要 | stopped | 否 | C-37 |
| F8 | Fresh 连接失败 | 确认后 Welcome 前 socket 关闭 | 通道退避重试；phase 保持 freshConnecting；UI 显示重连中；不得回到 steady | freshConnecting | 否 | C-34 |
| F9 | Fresh 被再次拒绝 | 服务器再次 resyncRequired | 新 batch，phase 回 rebuilding | rebuilding | 否 | C-34 |
| F10 | epoch 变化 | 通道 onResync(epoch) | 软刷新（清旧事件、重新协商、更新 epoch 展示）；**不改 phase、不调 resumeConsumption** | steady（或当前 phase 不变） | 是（仅 steady） | C-38 |
| F11 | 旧 socket 迟到事件 | 已 detach 的 socket 收到帧 | 不回调（onmessage 已置 null）；即使回调也被 PushState 丢弃 | 不变 | 否 | 既有用例 + C-39 |
| F12 | historyIncomplete | Welcome.resyncRequired.… historyIncomplete | 标记历史残缺；**在用户确认并进入 steady 时复位为 false**（新一轮流已从新位置开始，旧残缺不再描述当前状态）；若 Fresh Welcome 再次声明残缺，则保持 true | steady 时按服务端最新声明 | 是 | C-40 |
| F13 | 重建成功但通道已非 resync_required | 用户手动 reset 等外部干预 | X4：触发一次新重建，不直接确认 | rebuilding | 否 | C-41 |
| F14 | fatal（通道 failed） | 超限/协议错误 | phase=fatal；仅允许 disconnect+connect | fatal | 否 | C-42 |
| F15 | 页面卸载/StrictMode 双 mount | effect cleanup | 关闭通道；batch 自增；重建状态机重新初始化 | idle | 否 | C-43 |

补充说明：

- **F3/F4 是本轮最重要的边界**：只要有一个 probe 失败，业务状态就**不完整**，不得进入 awaitingConfirmation。摘要里保留成功项是为了可诊断，而不是让用户判断「够不够完整」。
- **F12 的复位时机**：复位必须发生在「新一轮事件流已成功建立」之后（T10），不能在确认瞬间复位，否则确认与 Fresh 成功之间若失败，横幅会错误消失。若 Fresh Welcome 再次声明 historyIncomplete，则立即重新置 true。
- **F10 的 epoch 语义**：epoch 变化**不是**「服务器拒绝恢复」，不需要人工确认；它是「服务端进程从此前状态继续」，本地只需作废旧事件与旧协商结果。区分这两者正是 D-33 要求「六个不同事实」中的一环。

---

## 8. C-18 修正方案

### 8.1 原用例为什么没有覆盖矩阵语义

矩阵原行（docs/D30_CLIENT_RESYNC_DESIGN.md:382）：

    C-18 | Fresh 成功不等于业务已重同步 | Fresh Welcome 后推事件 | 状态仍 resyncing；onEvent 零调用

对应用例 pushChannel.test.ts:671-684。把这条用例逐句拆开：

1. 拒绝发生 → enterResyncRequired(:678) 调用 discardSocket，把旧 socket 的 onmessage/onclose 置 null（传输层主动摘钩子）；
2. 用例向**被摘除的旧 socket** 推帧；
3. 断言 onEvent 零调用。

第 3 步必然成立，因为 onmessage 已经是 null —— 这不是「通道在 resyncing 下拒绝投递」的实现行为，而是「对象已 detach，回调根本不存在」。换言之，这条用例证明的是 JS 引用语义，不是恢复边界。

更关键的是：它推的是 Welcome 之后的**事件帧**，而矩阵描述的是「Fresh Welcome 成功之后」这一时刻。真正需要被证明的是「收到 Fresh Welcome 的那一刻，上层不能把业务状态判为已恢复」。旧用例既没有构造 Fresh Welcome，也没有跨到上层，因此即使不断言错误，也无法证明目标性质。

### 8.2 目标架构下的真实风险点重述

在目标状态机中：

- 未经用户确认时**不存在任何 Fresh socket**（resumeConsumption 只在 confirmRebuild 内被调用）→ 「未确认就收到 Fresh Welcome」在协议上不可能发生；
- 因此 C-18 真正的风险不是「时序上 Welcome 早到」，而是**「Fresh 连接成功被误当作业务已重同步」**，其可验证形式有两种：
  - (a) 传输层：resyncing / resync_required 期间**任何**帧都不得投递给上层；
  - (b) 上层：确认后 Fresh Welcome 到达时，phase 必须从 freshConnecting 迁移到 steady **且只在此刻**，期间不得消费事件、不得展示「已恢复」。

### 8.3 修正后的矩阵行

| 行 | 描述 | 构造 | 断言 | 用例 |
| --- | --- | --- | --- | --- |
| C-18a | 非 open 状态不投递（传输层） | resync_required 下向**当前** socket 推事件帧 | onEvent 调用 0 次；state 仍 resync_required | C-11 / C-17（等价覆盖，需在矩阵注明「由 C-11/C-17 覆盖」） |
| C-18b | Fresh 成功不等于业务已重同步（上层） | 重建成功 → awaitingConfirmation → 未确认前断言无 Fresh socket；确认后 Fresh Welcome 到达 → phase 迁移 steady | 未确认期间产出 socket 数 = 0、Fresh 连接数 = 0、onEvent 调用 0 次；确认后才 +1 | **C-30 + C-34**（新增） |

并在矩阵中补一行说明**时序约束已被架构消除**：

| 行 | 说明 |
| --- | --- |
| C-18c | 「Fresh Welcome 早于 awaitingConfirmation」在目标架构下不可构造（未确认不建连），因此不以时序用例证明，而以「未确认 → 连接数为 0」的授权边界用例证明（C-30） |

### 8.4 原用例的处置

- 将 pushChannel.test.ts:671-684 改名为 describe/it「frames pushed to a discarded socket are never delivered」（保留断言，**明确注释它覆盖的是 detach 语义，不再声称覆盖 C-18**）；
- 不删除、不放宽任何断言；不把它的通过当作 C-18 通过；
- C-18 由 C-18a（等价覆盖，指向 C-11/C-17 的真实用例名与行号）与 C-18b（新增 C-30、C-34）承担。

### 8.5 新增用例规格

**C-30（传输层，node 环境，pushChannel.test.ts）**
- 前置：harness() 建立连接并 open；触发服务端拒绝（serveRejections 返回 resyncRequired）。
- 步骤：不调用 confirm / 不调用 resumeConsumption；clock.advance(60000)；再推若干事件帧。
- 断言：state === resync_required 全程；factory.sockets.length 不增加；onEvent 调用 0 次；onResynchronisationRequired 调用恰 1 次。
- 连接数量：总 1（初始）+ 0（新增）。

**C-34（上层，happy-dom，useRecovery.test.ts）**
- 前置：注入 FakeChannel（记录 resumeConsumption / reset / close 调用次数与顺序）与 FakeProbe。
- 步骤：refusal → rebuild 成功 → confirm(batch) → 推 Fresh Welcome → 推事件 → 推 Fresh 关闭。
- 断言：confirm 前 resumeConsumption 调用 0 次；confirm 后恰 1 次；Fresh Welcome 后 phase === steady；事件仅在 steady 之后被计入；Fresh 关闭后 phase 离开 steady 且不再消费。

---

## 9. C-26 可执行测试设计

### 9.1 当前测试环境（事实）

| 项 | 现状 | 位置 |
| --- | --- | --- |
| runner | vitest ^3.2.0 | web/package.json:35 |
| 全局 environment | node | web/vitest.config.ts:19 |
| include | src/**/*.test.ts | web/vitest.config.ts:20 |
| setupFiles | 无 | web/vitest.config.ts 全文 |
| DOM 库 | 无（无 jsdom / happy-dom） | web/package.json:31-42 |
| React 测试库 | 无 RTL | 同上 |
| 现有测试 | 91 个（65 通过 / 26 跳过），全部 node 环境 | npm test 实跑 |
| 包管理 | npm（存在 package-lock.json） | web/package-lock.json |

### 9.2 方案对比

| 方案 | 依赖成本 | 覆盖能力 | 对现有 node 测试的影响 | 结论 |
| --- | --- | --- | --- | --- |
| jsdom | +1 组大型依赖（含大量传递依赖） | 完整 DOM | 需全局切换或 projects；影响面大 | 不选 |
| happy-dom + 文件级 environment | +1 个 devDependency | 足够渲染 hook | 零影响（仅带 docblock 的文件） | **选（hook 层）** |
| Vitest projects | 配置重构 | 分环境 | 需改全局配置，回归面大 | 不选 |
| RTL + user-event | +3 个依赖 | 交互模拟 | — | 不必要（本层不测交互细节） |
| 无 React 的 controller harness | 0 依赖 | 状态机全部不变量 | 零 | **选（主）** |

### 9.3 推荐结构：把恢复逻辑从 React 中抽出

    web/src/recovery/
      recoveryMachine.ts     // 纯 reducer：RecoveryEvent → RecoveryState（无 React、无 DOM）
      recoveryController.ts  // 纯 TS：持有 channel/probe 引用，串起 reducer 与副作用（无 React）
      recoveryMachine.test.ts // node，0 新依赖
      recoveryController.test.ts // node，0 新依赖，FakeChannel/FakeProbe
    web/src/hooks/usePlatformConnection.ts // 仅做 React 接线（useReducer + effect + 暴露接口）
    web/src/hooks/usePlatformConnection.recovery.test.tsx // happy-dom，2–3 条接线用例

这个结构的价值不只是「好测」：

- reducer 是**纯函数**，T1–T16、X1–X9、I1–I7 可以逐条断言，不需要 DOM、不需要 React、不需要计时器技巧；
- controller 承担副作用顺序（先清旧态、再发探测、再应用结果），可用 FakeChannel 精确断言「resumeConsumption 调用次数与时机」；
- React 层只剩接线，用 2–3 条用例证明「按钮 disabled 与 phase 一致」「confirm 透传到 controller」。

依赖最小化结论：**主覆盖 0 新依赖；仅 hook 接线测试需要 happy-dom**。若评审要求连这 1 个也不加，可用「controller + 一个纯函数 selectCanConfirm」覆盖全部 7 条 C-26 断言，代价是放弃对 App.tsx 按钮 enabled 的直接验证（改由 selectCanConfirm 的单测 + 代码审阅承担）。本文推荐前者。

### 9.4 依赖与配置变更（实施阶段，本轮不执行）

    # web/ 目录
    npm install -D happy-dom

- 版本：跟随 vitest 3 的 peer 范围，锁定到具体版本并提交 package-lock.json；
- 配置**零改动**：happy-dom 通过文件头注释启用

      // @vitest-environment happy-dom

- 若坚持沿用 .test.ts 后缀（默认 include 已匹配），测试内用 React.createElement 而非 JSX，从而**不需要**新增 jsx 配置或 plugin；
- 若希望使用 JSX（.test.tsx），需把 web/vitest.config.ts:20 的 include 改为 "src/**/*.test.{ts,tsx}" —— 这是**唯一**可能需要的配置改动，实施时单独一行提交并在报告中说明。

### 9.5 测试夹具

    // FakeChannel：实现 hook 依赖的最小通道接口
    class FakeChannel {
      state: PushState = "idle";
      resumeConsumptionCalls = 0;
      resetCalls = 0;
      closeCalls = 0;
      connectCalls = 0;
      // 触发上层回调
      emitRefusal(req: ResyncRequest) { this.onResynchronisationRequired?.(req); }
      emitOpen() { this.state = "open"; this.onStateChange?.("open"); }
      emitEpoch(e: string) { this.onResync?.(e); }
      emitHistoryIncomplete(h: HistoryIncomplete) { this.onHistoryIncomplete?.(h); }
      emitEvent(ev: StreamEvent) { this.onEvent?.(ev); }
    }

    // FakeProbe：可控的成功/失败/挂起（挂起用于超时与 single-flight 用例）
    class FakeProbe {
      pending: Array<{ resolve: () => void; reject: (e: Error) => void }> = [];
      getHealth() { return new Promise((res, rej) => this.pending.push({ resolve: res, reject: rej })); }
      // ...
    }

    // hook 渲染（happy-dom 文件内）
    import { createRoot } from "react-dom/client";
    import { act } from "react";

### 9.6 C-26 用例清单

统一说明：所有用例的「连接数」= 该用例内新建 socket / 发起的 Fresh 连接次数；「事件回调」= 上限被计入业务状态的 onEvent 次数。

| ID | 名称 | 前置 | 步骤 | 预期 phase | 连接数 | 事件回调 | 允许消费 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R-01 | refusal starts rebuilding and pauses consumption | 通道 open；已消费 3 个事件 | emitRefusal | rebuilding | 0（无 Fresh） | 之后推 5 帧 → 0 | 否 |
| R-02 | rebuild does not resume consumption on success | R-01 后 probe 全部成功 | resolve 全部 probe | awaitingConfirmation | 0 | 推 5 帧 → 0 | 否 |
| R-03 | no fresh connection before confirmation | R-02 | 等待 1s；clock.advance | awaitingConfirmation | resumeConsumption 调用 0 次，channel.connect 0 次 | 0 | 否 |
| R-04 | partial success is not presented as recovered | probe: health ok, negotiate fail | resolve | rebuildFailed | 0 | 0 | 否 |
| R-05 | confirm cannot bypass failed rebuild | R-04 | confirmRebuild(batch) | rebuildFailed（不变） | 0 | 0 | 否 |
| R-06 | confirm after success opens exactly one fresh connection | R-02 | confirmRebuild(batch) | freshConnecting | resumeConsumption 恰 1 次 | 0 | 否 |
| R-07 | consumption resumes only after fresh welcome | R-06 | channel 返回 open（Welcome ok） | steady | 1 | 推 1 帧 → 1 | 是 |
| R-08 | stale confirm from previous batch is rejected | R-02 后 retryRebuild 产生新 batch | confirmRebuild(旧 batch) | 当前 phase 不变 | 0 | 0 | 否 |
| R-09 | historyIncomplete cleared only on steady | refusal 带 historyIncomplete | 重建成功 → 确认 → open | steady 且 historyIncomplete=false | 1 | 0 | 是 |
| R-10 | disconnect during rebuild stops everything | R-01 | disconnectPush | stopped | 0 | 0 | 否 |

### 9.7 隔离策略（避免污染 API 层测试）

- **不做全局 environment 切换**：只有带 // @vitest-environment happy-dom 的文件使用 DOM，其余 91 个用例仍跑 node；
- **不引入 setupFiles**：不注册全局 DOM 补丁，避免 Node 全局被污染；
- **React 测试文件命名为 .test.tsx 或带扩展名后缀**，与 src/api/**/*.test.ts 天然分离；
- 实施后跑一次全量 npm test 与 npm run build，确认 65 passed/26 skipped 的基线不被打破（新增用例另计）。

---

## 10. C-20 测试映射

矩阵原行（D30_CLIENT_RESYNC_DESIGN.md:384）：

    C-20 | 恢复后从已消费位置继续 | 恢复成功 | 首个事件 sequence 等于上次消费的位置

| 实际用例 | 位置 | 断言摘要 | 覆盖判定 |
| --- | --- | --- | --- |
| resumes from the last frame it actually consumed | pushChannel.test.ts:260-283 | 消费到 3 后断线，重连 Welcome 的 resumeAfter === 3n | **独立覆盖**（完整证明「位置不回退」） |
| never moves the resume point backwards | pushChannel.test.ts:284 | 乱序/重复帧不推进 resumeAfter | **补强**（等价于 C-20 的负向部分） |

结论：C-20 在传输层已被**等价覆盖**，但矩阵未登记映射，导致审阅者无法追踪。修正方式（仅改文档，不改测试）：在矩阵第 384 行补一列「测试映射」，填上述两个用例名与行号，并注明「上层不重复断言」；不需要新增测试。

---

## 11. 其他历史债务的处理归属

| # | 债务 | 事实核验 | 本轮处置 | 归属 |
| --- | --- | --- | --- | --- |
| H1 | maxResyncAttempts 默认值口径 | pushChannel.ts:245 默认 **5**；CHANGELOG.md:83 写 5；D30_CLIENT_RESYNC_DESIGN.md:439 的「建议 2」是 R-4 的**建议值**，不是默认值 | 本文与交付报告统一表述为「生产默认 5；R-4 建议 2 未采纳」；**不改代码** | 文档（本轮完成） |
| H2 | historyIncomplete 生命周期 | 只置 true（usePlatformConnection.ts:126-137），从不复位 | 设计复位点：进入 steady 时复位；Fresh Welcome 再次声明则保持 true | D-33 实施（任务 C） |
| H3 | onResync 生产零消费者 | hook 未传 onResync（:120-160 参数表）；epoch 变化只剩传输层清位置 | 设计软刷新（T3/F10），不改 phase、不调 resumeConsumption | D-33 实施（任务 C） |
| H4 | resumeConsumption 拆健康 socket | :278-291 在非 resync_required 时置 pending 再 refresh，refresh 成功后 rebuildFresh | 目标状态机以 X6 消除：非 awaitingConfirmation 的 confirm 一律拒绝；普通 refresh 不再调用 resumeConsumption | D-33 实施（任务 A/C） |
| H5 | pushEvents 无上限增长 | D30 文档 :320-325 自述从不清空 | 拒绝时清空（T2）；steady 下的上限**不在本轮范围** | **独立债务 D-35** |
| H6 | gRPC-Web 不透传 AbortSignal | grpcWeb.ts:133 起，createTransport 无 signal 参数 | 不处理（与本轮恢复边界无关） | **独立债务 D-36** |
| H7 | 服务端 epoch 语义与历史一致性 | onResync(epoch) 只清位置；服务端换进程后历史是否仍可比不明 | 只做客户端软刷新；语义澄清需服务端参与 | **独立债务 D-34**（需先与 D-13-B 对齐） |
| H8 | D-30-A 未启动 | — | 本轮不动 | 保持未启动 |

---

## 12. 修改文件白名单

### 12.1 本轮（已执行）

    docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md   （新增，唯一变更）

禁止且未触碰：web/src/**、web/package.json、web/package-lock.json、web/vitest.config.ts、CI workflow、proto/**、Rust/Python 任何文件。

### 12.2 实施阶段（D-33-A..F，需另行授权）

| 文件 | 改动类型 | 说明 |
| --- | --- | --- |
| web/src/recovery/recoveryMachine.ts | 新增 | 纯 reducer |
| web/src/recovery/recoveryController.ts | 新增 | 副作用编排 |
| web/src/recovery/recoveryMachine.test.ts | 新增 | node |
| web/src/recovery/recoveryController.test.ts | 新增 | node |
| web/src/hooks/usePlatformConnection.ts | 修改 | 改为接线 + 暴露 confirm/retry/summary |
| web/src/hooks/usePlatformConnection.recovery.test.tsx | 新增 | happy-dom（可选任务 E） |
| web/src/App.tsx | 修改 | §5.4 UI 契约 |
| web/src/models.ts | 修改 | 新增 RecoveryPhase/RebuildSummary 类型（或放 recovery/ 内） |
| web/src/api/pushChannel.test.ts | 修改 | 仅 8.4 的改名与 C-30 新增；不放宽既有断言 |
| web/vitest.config.ts | 修改（可能） | 仅当采用 .test.tsx 时改 include 一行 |
| web/package.json / package-lock.json | 修改 | 仅 devDependency happy-dom |
| docs/D30_CLIENT_RESYNC_DESIGN.md | 修改 | 矩阵 C-18/C-18c/C-20 行修正 |
| docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md | 修改 | 状态改为「已实施」并附实施 SHA |

硬性禁止：proto/**、crates/**、python 服务端、.github/workflows/**、D-13-B 协议字段。

---

## 13. 实施任务拆分（每项独立验收）

| 任务 | 内容 | 依赖 | 独立验收标准（全部满足才算通过） |
| --- | --- | --- | --- |
| D-33-A | recoveryMachine（纯 reducer）+ I1–I7、T1–T16、X1–X9 单测 | 本文档 | 1) §4.5 每条合法迁移有对应用例；2) §4.6 每条非法迁移有用例且断言「状态不变」；3) 不变量在用例中逐条断言；4) node 环境、0 新依赖；5) 覆盖率达到 recoveryMachine.ts 分支 100% |
| D-33-B | recoveryController（副作用编排）+ R-01..R-10 | A | 1) §9.6 十条用例全绿；2) 断言 resumeConsumption 调用次数与时机；3) 断言不回退消费（事件计数）；4) 探测超时用例用假时钟；5) 0 新依赖 |
| D-33-C | hook 接线 + App.tsx UI 契约 + H2/H3/H4 | B | 1) canConfirm 派生于 phase 与 batch，App.tsx 不再自算；2) 未确认时无 Fresh 连接（选择性 happy-dom 用例或 controller 断言）；3) historyIncomplete 仅在 steady 复位；4) onResync 软刷新不改 phase；5) 手工验证：拒绝后 UI 显示 rebuilding 而非已恢复 |
| D-33-D | C-18 修正（改名 + C-30）+ C-20 矩阵映射 | 无（可与 A 并行） | 1) 原用例改名并注明覆盖 detach 语义；2) C-30 断言 socket 数不增、onEvent 0 次；3) D30 矩阵 C-18/C-18c/C-20 三行更新；4) 无断言放宽（diff 可查） |
| D-33-E | happy-dom 接线测试（可选） | C | 1) 仅 .test.tsx 或带 docblock 的文件受影响；2) node 用例数不变；3) 全量 npm test 通过；4) package.json 仅新增 happy-dom |
| D-33-F | 文档同步与收尾 | A–E | 1) 本文档更新为已实施 + 实施 SHA；2) CHANGELOG 记录；3) 矩阵与用例可追踪；4) 交付报告含 9 项 |

预估：A 约 200–260 行测试；B 约 250–320 行测试；C 约 120 行改动 + 100 行测试；D 约 60 行测试；E 约 80 行测试；F 文档。整体仍属「单次可审查」规模。

---

## 14. 回滚策略

| 层 | 回滚方式 | 触发条件 |
| --- | --- | --- |
| A/B（新增文件） | 删除 web/src/recovery/** 与对应测试，hook 恢复旧实现 | 单测不稳、reviewer 不认可拆分 |
| C（hook + App.tsx） | git revert 该提交（不涉及数据结构迁移，无持久化状态） | 回归用例失败或人工验证发现「已恢复」误报 |
| D（测试与文档） | git revert；不影响运行时 | 矩阵修正引起争议 |
| E（happy-dom） | 删除 devDependency 与测试文件，npm install 恢复 lock | 依赖审查不通过 |
| 整体 | 三层互不依赖：可只回滚 C 而保留 A/B/D | 任一阶段失败 |

回滚判据（任一即回滚该提交）：CI 红；基线 65 passed/26 skipped 出现回归；人工审查不通过；出现「未确认即恢复消费」的可复现路径。

---

## 15. 未决问题（需人工决策）

1. **是否接受新增 1 个 devDependency（happy-dom）**？若不接受，任务 E 取消，改由 controller 层断言 + 代码审阅承担 hook 接线验证。
2. **确认按钮是否需要二次确认**（防误点）？本文按单次点击设计。
3. **epoch 变化是否需要向用户提示**（「服务端已重启，数据已重新协商」）？本文按静默软刷新设计，仅日志。
4. **重建是否需要包含 channels 协商**？本文假定需要（channels.ok 参与 complete）；若服务端拒绝恢复时无法协商通道，需调整 complete 判定。
5. **probeTimeoutMs 取值**：本文取 10000ms（常量可注入），需确认与部署环境一致。
6. **historyIncomplete 复位语义**：本文定为「进入 steady 时复位，Fresh Welcome 再次声明则保持 true」，需确认符合产品预期。
7. **是否提供「取消重建」按钮**（T15）？本文列为可选。
8. **D-30-A / D-34 / D-35 / D-36 的启动顺序**：本文不启动，需人工排期。

---

## 16. 停止声明

本轮严格限定为**设计轮**：

- 只新增本文档（docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md），未修改任何生产代码、测试代码、依赖、锁文件、CI 配置、proto、Rust/Python 文件；
- 未实施 D-33-A..F 的任何一行代码；
- 未启动 D-30-A、D-34、D-35、D-36；
- 未修改 D-13-B 服务端协议。

设计与真实源码逐条对齐（见 §2 证据表与 §1 基线），所有测试设计均给出前置条件、操作步骤、预期状态、连接数量与事件回调次数。**现在停止，等待人工审查。**





