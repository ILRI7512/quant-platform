# D-33 客户端恢复边界修复——正式方案设计（v2）

- 文档：docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md
- 版本：**v2（第二轮修订，替代 v1，全文单一规范）**
- 状态：**设计定稿，待人工审查**（未实施）
- 基线：main @ c0ee9785527d0e5303014c6b72bcc9c425353b1e（v1 提交），父提交 d1be007
- 前置：D-30-D（Conditional Pass，未关闭）、D-13-B（服务端基线）
- 上游设计：docs/D30_CLIENT_RESYNC_DESIGN.md
- 本轮授权：只改本文档 + 提交推送；不改生产代码、测试代码、依赖、锁文件、CI、proto

> v2 修订目标：消除架构审查发现的四项状态契约矛盾（R1 epoch 期间继续消费、R2 逻辑隔离与物理取消混同、R3 historyIncomplete 语义、R4 Fresh Welcome 原子时序），并把第一轮遗留的「文字描述与 reducer 不变量不一致」全部收敛为一套可实施规范。v1 的所有章节已被本版覆盖替换，不存在两套定义。

---

## 0. 修订摘要

### 0.1 产品决策（已定，不再作为开放问题）

| 项 | 决策 |
| --- | --- |
| Hook 测试环境 | 接受 happy-dom，最多新增 1 个 devDependency |
| 确认按钮二次确认 | 不需要 |
| epoch 变化提示 | **必须向用户明确提示**，不得静默软刷新 |
| channels 协商 | 纳入完整性检查，但不得虚构服务端接口 |
| probeTimeoutMs | 默认 10000ms，**必须可配置** |
| historyIncomplete | 依据服务端最新、明确的完整性声明复位 |
| 取消重建按钮 | 暂不提供（可断开连接，断开后状态见 §5.6） |
| D-30-A / D-34 | 本轮不启动 |
| D-35 / D-36 | 独立排期，不进入 D-33 实施范围 |

### 0.2 四项矛盾的修订结论（R1–R4）

| 编号 | 矛盾 | 修订结论 | 落点 |
| --- | --- | --- | --- |
| R1 | T3/F10 允许 epoch 变化后仍处 steady，而 I2/I3 把 steady 定义为「可信且可消费」 | **新增第九态 revalidating**。epoch 变化是同步事件：立即作废旧 epoch 业务状态、记录本地缺口、停止消费并进入 revalidating；重验证（协商 + 身份 + 健康 + epoch 记录）成功后回 steady，失败保持 revalidating 并显示错误。稳态的定义改为「phase 与传输层同时满足消费谓词」，不再由单一 boolean 决定 | §5、§6、§8 |
| R2 | 文档要求「停止旧健康流」，但物理取消属于 D-36 | 明确三层：**物理取消**（D-36 范围）、**逻辑隔离**（generation fencing + detach，D-33 范围）、**事件隔离**（transport 旧 socket 身份校验 + controller phase 门）。D-33 只承诺逻辑与事件隔离，并在文档与 UI 中如实说明「底层请求可能仍未结束」 | §9 |
| R3 | historyIncomplete 是单个 boolean，进入 steady 即被当作「已完整」 | 改为**按 epoch 保存的完整性证据模型**：只有服务端显式 history_complete=true（同一 epoch）才能清除对应服务端缺口；缺失/未知字段一律视为「未验证」，进入 steady 与普通 refresh 都不清除；本地缺口（重验证期间丢弃的事件）不可被服务端声明清除 | §10、§11 |
| R4 | 依赖 React dispatch + 渲染来保证「先迁移再消费」 | Controller 持有**同步、可验证**的权威状态，React 只订阅快照（useSyncExternalStore）；Welcome 在 socket 回调内同步完成校验与迁移后才返回，后续帧才可能进入消费门。事件门是 controller 内的同步谓词，与渲染无关 | §12 |

### 0.3 与 v1 的差异一览

- 新增状态 revalidating；steady 的判定从 boolean 改为谓词；新增 I8–I12 不变量。
- 新增「四个事实」正交表（§4），四条路径不再共用一条恢复链。
- 新增 generation 作用域表（4 个计数器，§8），明确禁止共用一个计数器。
- 新增完整性证据模型与协议限制登记（§10），明确「重建前可证明什么、只能 Fresh Welcome 后证明什么」。
- 新增 historyIncomplete 数据模型与生命周期（§11），含「history_complete=false 且 resync_required=false」合法场景。
- 新增 Fresh Welcome 原子时序设计（§12）与对应测试组 A-01..A-06。
- 测试矩阵新增 R1/R2/R3/R4 四组共 27 条用例；原有 C-18/C-20/C-26 设计保留并修正。
- 实施拆分 D33-A..F 保留，逐项补齐白名单、依赖、目标、测试、验收门槛与回滚方式（§20）。

---

## 1. 基线与可核验事实

### 1.1 仓库基线

| 项 | 值 | 核验方式 |
| --- | --- | --- |
| 分支 | main | git branch |
| v1 提交 HEAD | c0ee9785527d0e5303014c6b72bcc9c425353b1e | git rev-parse |
| 父提交 | d1be007a814204e016a24948dd8fdc63893399ab | git rev-parse c0ee978^ |
| 工作树 | 干净 | git status --porcelain |
| CI（v1） | Run 48361166842，success，四 job 全绿 | GitHub REST |
| 单测 | 65 passed / 26 skipped（91），其中 pushChannel.test.ts 41 | npm test 实跑 |
| Node / npm | v24.15.0 / 11.12.1 | node -v |
| vitest | ^3.2.0，environment node，include src/**/*.test.ts | web/vitest.config.ts:18-22 |
| React | ^19.1.0 | web/package.json:28-29 |
| DOM 测试依赖 | 无 | web/package.json:31-42 |

### 1.2 协议事实（本轮实读 proto，非推测）

来源：proto/quant/v1/events.proto、proto/quant/v1/system.proto。

| 事实 | 字段/位置 | 对设计的意义 |
| --- | --- | --- |
| Hello 携带位置 | resume_after(4)、epoch(5)、resume_scope(6)、subscribe(3) | 重连时客户端必须回显 epoch 与上次授予的通道集合 |
| Welcome 携带代次 | epoch(7)、channels(3)、connection_id(4)、first_available_sequence(10)、history_complete(11)、replayed_from(6)、resync_required(5) | **epoch 与 channels 只在 Welcome 出现**；重建前的 unary 探测拿不到 |
| 两个标志正交 | resume_required 表示「重放完全没发生」；history_complete=false 表示「重放发生了但前面有洞」 | 必须区分，不得合并为同一条恢复路径 |
| 空洞语义 | history_complete 描述「resume_after 之前的历史是否完整保留」 | 与本地丢弃事件无关，服务端无法替客户端声明 |
| 拒绝原因 | GoingAway.reason=RESYNC_REQUIRED(5) | 传输层唯一机器可读拒绝信号 |
| 恢复完成帧 | ReplayComplete.through / contains_gap(3) | D-13-B 中 contains_gap 恒 false |
| 通道集合 | Channel: HEALTH/LOG/MARKET/ORDERS/SYSTEM | 完整性检查需要「授予集合 ⊇ 必需集合」 |
| 服务器身份 | ServerInfo(version, protocol, started_at, platform, edition) **不含 epoch** | 协议限制 L1：unary 探测无法证明与传输层同一代次 |
| 健康流 | StreamHealth 是 gRPC-Web 服务端流，无取消字段 | 物理取消能力缺失（D-36），D-33 只能逻辑隔离 |
| 帧序号 | ServerMessage.sequence 每连接流 1-based 严格递增 | 首条事件与 Welcome 的顺序由传输层保证 |

### 1.3 客户端现状事实

| 位置 | 事实 |
| --- | --- |
| pushChannel.ts:486-497 | Welcome 的 epoch 与缓存不同 → 丢 lastSequence、清 grantedChannels、调 onResync(epoch)，**随后仍在 :516-519 设置 setState("open")** |
| pushChannel.ts:516-527 | 授予通道写入 grantedChannels、进入 open；history_complete=false 才回调 onHistoryIncomplete |
| pushChannel.ts:678-704 | enterResyncRequired：同一拒绝去重、计数、超限 fatal、discardSocket、进入 resync_required 并通知上层 |
| pushChannel.ts:323-356 | resumeConsumption 与 reset 都走 rebuildFresh（resume_after=0、清位置与通道、setState resyncing）；failed/closed/stopped 时拒绝 |
| usePlatformConnection.ts:116-150 | 通道构造只接 onStateChange / onEvent / onHistoryIncomplete / onResynchronisationRequired，**未接 onResync** |
| usePlatformConnection.ts:126-137 | onHistoryIncomplete 只把 boolean 置 true 并 warn，无 scope、无 epoch、无清除路径 |
| usePlatformConnection.ts:138-152 | 拒绝后立即 refreshRef.current() |
| usePlatformConnection.ts:181-193 | refresh 成功后自动 channel.resumeConsumption()（自动确认） |
| usePlatformConnection.ts:215-247 | startStream 用 async generator；stopStream 只置 cancelled 标志，**不取消底层请求** |
| usePlatformConnection.ts:278-291 | 非 resync_required 时置 resyncPending 再 refresh（多余重连） |
| App.tsx:120、126-137、138 | 只有 Reconnect 按钮、resyncRequired 横幅 + Confirm、historyIncomplete 横幅；**无 epoch 展示** |
| models.ts:59-67、79-97、102-108 | PushState 九态；ResyncRequest；HistoryIncomplete（resumeAfter/firstAvailableSequence/historyComplete:false） |
| grpcWeb.ts:287 | streamHealth 返回 AsyncGenerator，不透传 AbortSignal |

---

## 2. 当前实现问题清单（逐项证据）

严重度：P0 = 会让用户看到「已恢复」的假象；P1 = 恢复语义不成立或存在并发漏洞；P2 = 语义不精确、可维护性问题。v2 新增 P15–P18 对应本轮四项矛盾。

| # | 问题 | 证据 | 后果 |
| --- | --- | --- | --- |
| P1 | 自动确认：拒绝后跑 unary 探测，成功即 resumeConsumption | usePlatformConnection.ts:138-152、:181-193 | 基础 API 探测成功被当作业务状态重建成功 |
| P2 | UI 文案与行为矛盾：说暂停，按钮通常不出现 | App.tsx:126-137 与 :181-193 | 用户无法执行「明确确认」 |
| P3 | refresh 无 single-flight，无序号校验 | usePlatformConnection.ts:166-198；App.tsx 顶部按钮 | 旧结果可提前触发确认 |
| P4 | 失败绕过：refresh 失败仍可 Confirm | usePlatformConnection.ts:194-196、:278-291 | 未完成重建即可建 Fresh 连接 |
| P5 | 拒绝时未标记 unary 数据为陈旧 | usePlatformConnection.ts:138-152 | 旧健康快照继续显示 |
| P6 | 拒绝时不停止健康流 | usePlatformConnection.ts:215-247 | 旧 gRPC-Web 流继续写 frames |
| P7 | onResync 生产零消费者 | pushChannel.ts:105、:491-497；hook 构造 :116-150 未传 | epoch 变化后 UI 仍显示上一进程数据 |
| P8 | historyIncomplete 永不复位 | usePlatformConnection.ts:89、:126-137 | 一次残缺后横幅永久显示 |
| P9 | resumeConsumption 拆掉健康 socket | usePlatformConnection.ts:278-291；pushChannel.ts:323-356 | 多余重连，epoch 路径上尤其无意义 |
| P10 | C-18 伪覆盖 | pushChannel.test.ts:671-684；discardSocket 使 onmessage=null | 只证明「摘除的 socket 不回调」 |
| P11 | C-20 无矩阵映射 | pushChannel.test.ts:260-283；D30 文档 :404 | 审阅者无法从矩阵追到用例 |
| P12 | C-26 未编写：无 DOM 环境 | vitest.config.ts:18-22；package.json:31-42 | 上层「不得假装连续」零覆盖 |
| P13 | maxResyncAttempts 口径 | pushChannel.ts:245 默认 5；CHANGELOG.md:83；D30:439 的 2 是建议值 | 报告口径错误，已在 §18 更正 |
| P14 | 状态由散装 boolean 表达 | usePlatformConnection.ts:87-96 | 迁移合法性不可验证 |
| **P15** | **epoch 变化后传输层仍进 open 并继续投递事件**：Welcome.epoch 与缓存不同时只清位置并回调 onResync，随后 :516-519 无条件 setState("open")；hook 又没接 onResync | pushChannel.ts:486-497、:516-519；usePlatformConnection.ts:116-150 | 旧 epoch 业务状态未刷新就继续消费新进程事件，违反「steady 才可信」 |
| **P16** | **完整性只有单向 boolean**：onHistoryIncomplete 仅在 false 时回调；true 从不通知；无 epoch/scope；steady 后不处理 | pushChannel.ts:523-535；usePlatformConnection.ts:126-137 | 「未知」被当作「完整」；无法按服务端最新声明复位 |
| **P17** | **恢复状态挂在 React 渲染链路上**：事件是否计入由组件 state 决定，不存在独立于渲染的权威判定 | usePlatformConnection.ts:87-96 + 事件回调 :121-126 | Welcome 与首条事件同批到达时无法保证「先迁移后消费」 |
| **P18** | **重建完整性无模型**：三个 unary 探测能否代表「业务状态完整」没有证据来源、有效时间与协议边界 | usePlatformConnection.ts:166-198 | 无法区分「探测通过」「会话建立」「业务连续」三种事实 |

结论：P1–P4、P14–P18 是同一结构缺陷的多个症状——缺少「恢复事务 + 独立权威状态 + 完整性证据」三件套。v2 不再逐条打补丁。

---

## 3. 当前状态机（现状，仅用于说明改动对象）

### 3.1 传输层（PushChannel 九态，D-33 不修改）

    idle ──connect──▶ connecting ──Welcome ok──▶ open
                        │  ▲                        │
               失败/超时  │  └──── 退避重试 ◀── 断开 ─┘
                        ▼
                recovering / reconnecting
                        │
        Welcome.resyncRequired / GoingAway(RESYNC_REQUIRED)
                        ▼
                resync_required ──resumeConsumption()──▶ resyncing ──Welcome ok──▶ open
                        │                                   │
                  超限/致命                             Fresh 被拒
                        ▼                                   ▼
                     failed                          resync_required（去重后再次通知上层）

传输层不变量（现状已成立，保持不变）：非 open 不回调 onEvent；同一拒绝只通知一次（resyncNotified，:231、:700-703）；Welcome 与 GoingAway 同因去重（:678-680）；连续拒绝超限进 failed（:683-693）。

**现状缺陷不在传输层状态机，而在两处事实的分发**：

1. epoch 变化（:486-497）与拒绝（:504-514）是两种不同事实，但前者处理完后仍然进入 open；
2. history_complete 只在 false 时上报（:523-535），true 不产生事件。

### 3.2 上层（现状：隐式状态）

| 变量 | 位置 | 现状含义 |
| --- | --- | --- |
| resyncRequired (boolean) | :86 | 「显示横幅」被当作「是否暂停」 |
| resyncPending (ref) | :96 | 「重建未完成」，被当作事务标识但无代次 |
| busy / error | :85、:88 | 探测在途 / 失败文本 |
| historyIncomplete (boolean) | :89 | 历史残缺，只用不清 |
| pushState | :84 | 传输层状态镜像 |

由此可达的现状路径（全部会被 v2 拒绝）：

- A 自动确认：拒绝 → 探测成功 → resumeConsumption；
- B 旧结果提前确认：两次 refresh 并发，先返回者确认；
- C 失败绕过：refresh 失败后点 Confirm，:283 分支直接 resume；
- D 拆健康 socket：open 状态下 Confirm 触发 refresh → rebuildFresh；
- **E epoch 静默消费**：epoch 变化 → 传输层 open → hook 无 onResync → 事件照常计入 frames，UI 显示「已恢复」；
- **F 完整性误判**：新 Welcome 的 history_complete=true 不产生事件，旧 boolean 永远为 true。

---

## 4. 四个事实必须分开（本轮 R1/R3 的结构前提）

| 事实 | 信号来源 | 是否改变 RecoveryPhase | 是否阻断消费 | 是否需要人工确认 | 对数据的影响 |
| --- | --- | --- | --- | --- | --- |
| ① 服务端运行代次变化 | Welcome.epoch 与已记录 epoch 不同（pushChannel.ts:486） | **是**：steady → revalidating | 是，立即 | **否**（自动重验证，但必须显式提示用户） | 作废旧 epoch 业务状态；记录本地缺口；完整性声明失效 |
| ② 普通网络断线 | socket onclose → recovering/reconnecting | **否**：phase 保持 steady | 事实阻断（非 open 无事件） | 否 | 业务状态保留；恢复后可能出现服务端 history 空洞 |
| ③ RESYNC_REQUIRED | Welcome.resync_required / GoingAway(reason=5) | **是**：→ rebuilding | 是 | **是**（confirm 后 Fresh） | 丢弃本地增量与位置，重建业务状态 |
| ④ 历史不完整 | Welcome.history_complete=false | **否**（正交状态，见 §11） | **否**（只做标记） | 否 | 记录缺口范围；不改变消费许可 |

关键判定：

- ② 不需要新状态：传输层自身有 recovering/reconnecting，业务状态未失效，不应制造 phase 抖动；消费谓词（§6 I3）已包含传输层 open，断线期间自然不消费。
- ① 必须新状态：epoch 变化时 socket 仍 open，若沿用 steady 就会消费旧状态；仅靠 boolean 无法被 reducer 强制（本轮明确禁止）。
- ③ 与 ① 的差别：① 位置仍可信（服务端同一日志继续），只是代次变了需要重新取证据；③ 位置已被拒绝，必须从 0 重建并人工确认。
- ④ 与 ③ 的差别：④ 可能伴随 ③（拒绝时的 history_complete 也是 false），但 ④ 单独出现（resync_required=false 且 history_complete=false）是合法协议场景，此时通道正常 open、正常消费，只显示缺口提示。

---

## 5. 目标状态机（RecoveryPhase，九态）

### 5.1 状态定义

RecoveryPhase 是**恢复协调器（RecoveryController）**的权威状态，不是传输层状态，也不是 React state。定义于 models.ts 的纯类型 + reducer，不依赖 React。

| 状态 | 定义 | 进入条件 | 退出 |
| --- | --- | --- | --- |
| idle | 无连接、无恢复上下文 | 初值；用户主动断开后回到此态 | 连接成功且 Welcome 合法 → steady |
| steady | **唯一允许消费事件的稳态**：epoch 已记录且与传输层一致，无待验证本地缺口，传输层 open | Welcome 合法（首连）或重验证成功 | epoch 变化 → revalidating；RESYNC_REQUIRED → rebuilding；致命 → fatal；用户停止 → stopped |
| revalidating | epoch 已变化，旧业务状态已作废，正在重新取证（协商/身份/健康/协议/epoch 记录） | steady 收到 epoch 变化 | 取证成功 → steady；再次 epoch 变化 → revalidating（batch++）；RESYNC_REQUIRED → rebuilding；失败 → 保持 revalidating（记录失败）；致命 → fatal |
| rebuilding | 已接受重建决定，正在执行事务（探测 → 汇聚证据） | RESYNC_REQUIRED；用户重试；确认后 Fresh 被拒 | 证据齐备且完整 → awaitingConfirmation；任一失败/超时 → rebuildFailed；epoch 变化 → rebuilding（batch++，作废证据） |
| rebuildFailed | 事务失败，保留失败原因，等待用户重试 | 事务失败 | 用户重试 → rebuilding（batch++）；用户停止 → stopped；RESYNC_REQUIRED 再次到来 → rebuilding（batch++） |
| awaitingConfirmation | 证据齐备且完整，等待用户显式确认；**不可消费** | rebuilding 成功完成 | confirm → freshConnecting；epoch 变化 → rebuilding（batch++）；重试 → rebuilding（batch++） |
| freshConnecting | 用户已确认，正在用 resume_after=0 建立 Fresh 连接 | confirm 成功 | Fresh Welcome 合法且完整 → steady；Fresh 被拒 → rebuilding（batch++）；致命 → fatal |
| fatal | 不可自动恢复 | 协议版本不兼容、连续拒绝超限、明确致命 | 仅用户手动「重新连接」→ idle/连接 |
| stopped | 用户或系统主动停止 | 用户停止、页面卸载 | 仅用户手动重连 |

设计说明（对应 R1）：

- 新增 revalidating 是**必需**的，原因不是「更好表达」，而是 steady 的语义在 epoch 变化瞬间已经不成立：旧 epoch 的业务状态（frames、health、日志、行情）描述的是上一个服务端进程。保留 steady 只能靠增加一个「暂停」boolean 来掩盖矛盾，而本轮明确禁止依赖 boolean 表达安全状态。
- revalidating 与 rebuilding 的区别：前者位置（sequence）仍可信，只需重新取证；后者位置已被服务端拒绝，必须从 0 重建并要求人工确认。二者都不允许消费，但迁移原因、证据集合、是否需要确认不同，不能合并。
- revalidating 与「普通断线」的区别：断线不改变 phase（业务状态仍属于当前 epoch），只是传输层不可用；消费谓词因此天然为假。

### 5.2 状态权限矩阵（完整，reducer 必须逐格实现）

列含义：
A 消费事件并计入业务状态；B 普通 Refresh（unary 只读查询）；C Fresh 重连（resume_after=0 重建连接）；D 用户确认；E 更新业务状态（写 frames/health/日志/行情展示）；F 接受健康流结果；G 重试重建事务。

| 状态 | A 消费 | B 普通Refresh | C Fresh重连 | D 用户确认 | E 更新业务状态 | F 接受健康流 | G 重试重建 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| idle | 否 | 是 | 否 | 否 | 否 | 否 | 否 |
| steady | **是** | 是 | 否 | 否 | **是** | **是** | 否 |
| revalidating | 否 | 否 | 否 | 否 | 否 | 否 | 否（自动重验证） |
| rebuilding | 否 | 否 | 否 | 否 | 否 | 否 | 否（进行中） |
| rebuildFailed | 否 | 是 | 否 | **否** | 否 | 否 | **是** |
| awaitingConfirmation | 否 | 否 | 否（仅 confirm 后可） | **是** | 否 | 否 | 是 |
| freshConnecting | 否 | 否 | 否（进行中） | 否 | 否 | 否 | 否 |
| fatal | 否 | 是 | 否 | 否 | 否 | 否 | 否（仅手动重连） |
| stopped | 否 | 否 | 否 | 否 | 否 | 否 | 否 |

实现要求：

- 矩阵必须由 reducer 的**单点判定函数**实现，例如 canConsume(phase)、canRefresh(phase)、canConfirm(phase, batch, complete, epoch)、canApplyHealth(phase)，禁止在组件或回调里散落条件。
- 「普通 Refresh」在 rebuilding/awaitingConfirmation 被禁止，原因不是性能，而是避免探测结果与确认摘要不一致（用户确认的必须是当前批次的证据）。
- 「接受健康流结果」在 steady 之外一律为假；旧流的迟到结果由 generation 校验丢弃（§9），不靠 phase 兜底。
- steady 的 A/E/F 还需要传输层 open 与 streamGeneration 匹配，见 §6 I3 的消费谓词。

### 5.3 状态图

    idle ──Welcome ok──▶ steady ◀─────────────── Fresh Welcome ok ── freshConnecting
                            │                        ▲                     ▲
                epoch 变化   │                        │ 取证成功             │ confirm
                            ▼                        │                     │
                       revalidating ────────────────┘             awaitingConfirmation
                            │                                            ▲
                            │ RESYNC_REQUIRED                            │ 证据完整
                            ▼                                            │
                        rebuilding ──────────────────────────────────────┘
                            │  ▲
                     失败    │  │ 重试（batch++）/ epoch 变化（batch++）
                            ▼  │
                       rebuildFailed ──重试──▶ rebuilding
                            │
                    Fresh 被拒 │（freshConnecting → rebuilding，batch++）

    revalidating ──取证失败──▶ revalidating（记录原因，可重新验证，batch++）

    任意状态 ──致命──▶ fatal；任意状态 ──用户停止──▶ stopped

### 5.4 迁移表（合法迁移，T 系列）

批次 batch 是恢复事务计数器；gen 是普通刷新计数器；streamGen 是健康流计数器；epoch 是服务端代次。四者独立（§8）。

| # | 从 | 事件 | 守卫条件 | 到 | 副作用 |
| --- | --- | --- | --- | --- | --- |
| T1 | idle | WELCOME（首连合法） | protocol 兼容、epoch 记录、无 resync 标志 | steady | 记录 epoch、channelSet、完整性声明 |
| T2 | steady | EPOCH_CHANGED(newEpoch) | newEpoch ≠ state.epoch | revalidating | **作废旧 epoch 业务状态**（P15 修复点）；记录 localGap 起点 = 当前 lastSequence；integrity 标记该 epoch 声明失效；移除旧健康结果；UI 提示 epoch 变化 |
| T3 | revalidating | REVALIDATED(batch) | batch === state.batch、协议兼容、身份+健康成功、epoch 一致 | steady | 记录新 epoch、清 localGap 关闭点（缺口保留为未验证）、更新完整性证据（本次 Welcome 声明） |
| T3b | revalidating | REVALIDATION_FAILED(batch) | batch === state.batch | revalidating | 记录失败原因与失败证据项；显示「重新验证」；不进入 steady、不放行消费 |
| T3c | revalidating | RETRY_REVALIDATE | 任意 | revalidating | batch++（作废在途取证）；重新取证 |
| T4 | revalidating | EPOCH_CHANGED(newer) | newer ≠ state.epoch | revalidating | batch++（作废在途取证）；旧 epoch 声明失效；再次记录 localGap |
| T5 | revalidating | RESYNC_REQUIRED | 任意 | rebuilding | batch++；丢弃增量与位置；标记 unary 证据陈旧；不进 awaitingConfirmation 前的确认 |
| T6 | steady | RESYNC_REQUIRED | 任意 | rebuilding | 同上 |
| T7 | rebuilding | RECONCILE_DONE(batch) | batch 匹配、全部证据项 complete | awaitingConfirmation | 生成确认摘要（epoch、batch、证据清单、缺口） |
| T8 | rebuilding | RECONCILE_FAILED(batch, reason) | batch 匹配 | rebuildFailed | 记录失败原因；不产生摘要 |
| T9 | rebuilding | EPOCH_CHANGED | 任意 | rebuilding | batch++；作废在途证据与摘要；记录缺口 |
| T10 | rebuilding | RETRY | 任意 | rebuilding | batch++ |
| T11 | rebuildFailed | RETRY | 任意 | rebuilding | batch++ |
| T12 | rebuildFailed | RESYNC_REQUIRED | 任意 | rebuilding | batch++ |
| T13 | awaitingConfirmation | CONFIRM(batch) | batch 匹配、complete、epoch 匹配 | freshConnecting | 记录 confirmAt；调用 resumeConsumption（唯一入口） |
| T14 | awaitingConfirmation | EPOCH_CHANGED | 任意 | rebuilding | batch++；摘要作废（因为其证据属于旧 epoch） |
| T15 | awaitingConfirmation | RETRY | 任意 | rebuilding | batch++；摘要作废 |
| T16 | freshConnecting | FRESH_WELCOME(ok) | 原子提交成功（§12）、无 resync、epoch 记录、channels 覆盖必需集 | steady | 记录 epoch/scope/完整性；打开消费门；提示「已恢复」 |
| T17 | freshConnecting | FRESH_WELCOME(resyncRequired) / EPOCH_CHANGED | 任意 | rebuilding | batch++；不恢复旧流；UI 显示重建再次被拒 |
| T18 | freshConnecting | FRESH_FAILED(reason) | 任意 | rebuilding | batch++；旧交易隔离（§9）；不得回 steady 使用旧流 |
| T19 | 任意 | FATAL(reason) | 协议不兼容 / 连续拒绝超限 | fatal | 停止自动恢复；保留原因 |
| T20 | 任意 | STOP | 任意 | stopped | 逻辑停止传输与健康流；记录原因 |

迁移表之外的组合一律非法（§5.5）。

### 5.5 非法迁移（X 系列，reducer 必须拒绝并计数）

| # | 非法行为 | 拒绝理由 | 拒绝后的处理 |
| --- | --- | --- | --- |
| X1 | 在 phase ≠ steady 时消费事件 | I3 | 丢弃 + 计数 + 记录缺口（若事件属于当前 epoch） |
| X2 | 在 rebuilding/rebuildFailed/freshConnecting 确认 | 无摘要 | 忽略；日志 warn |
| X3 | 用非当前 batch 确认或应用结果 | generation 不匹配 | 丢弃；不改状态 |
| X4 | epoch 与摘要不一致时确认 | I4 | 拒绝；转 rebuilding（batch++） |
| X5 | 证据不完整时进入 awaitingConfirmation | I4 | 保持 rebuilding；有缺证据项则失败 |
| X6 | 未经 CONFIRM 进入 freshConnecting | I5 | 拒绝；stealth 自动重连不得调用 resumeConsumption |
| X7 | Fresh 失败后回到 steady 并使用旧流 | I7 | 拒绝；必须 rebuilding |
| X8 | revalidating 期间把 unary 结果写入业务展示区 | 旧 epoch 数据 | 拒绝；仅允许写入「待验证」占位 |
| X9 | epoch 变化后继续使用旧完整性声明 | I9 | 旧声明标记 stale；不得据此判定 complete |
| X10 | stopped 后自动恢复 | 用户意图 | 忽略；必须用户操作 |
| X11 | fatal 后自动重连 | 安全 | 忽略；必须用户操作 |
| X12 | 用 transport state === open 作为消费许可 | R1 修复点 | 以 phase 谓词为准；open 只是必要条件 |

### 5.6 用户动作语义

| 动作 | 允许状态 | 行为 |
| --- | --- | --- |
| 重新连接 | fatal、stopped、idle | 传输层 connect；成功后按 T1 |
| 重试重建 | rebuildFailed、awaitingConfirmation | batch++，重新执行事务 |
| 确认重建 | awaitingConfirmation 且 canConfirm 为真 | T13，唯一 resumeConsumption 入口 |
| 刷新服务器信息（普通 Refresh） | 矩阵 B 列为是的状态 | gen++，结果仅更新非业务展示；永不触发 resumeConsumption |
| 停止 | 任意 | T20；传输层 close、健康流逻辑停止 |

「取消重建按钮」本轮不提供。用户断开连接即 stopped，可手动重连回到 idle 流程。

### 5.7 超时与失败判定（全部可配置）

| 项 | 默认 | 配置入口 | 超时后 |
| --- | --- | --- | --- |
| probeTimeoutMs | 10000 | Hook/Controller 选项（默认值来自构建期常量，可被显式覆盖） | 该证据项 failed → rebuildFailed |
| 传输层重连退避 | 现有实现 | 不改 | 由传输层处理 |
| Fresh 建连超时 | 现有 transport 超时 | 不改 | FRESH_FAILED → rebuilding |
| 确认等待 | 无超时（用户决定） | — | 不自动放行 |
| 重验证等待 | 无自动重试；失败后用户可「重新验证」 | — | 保持 revalidating + 错误展示 |

---

## 6. 不变量（reducer 必须逐条可测）

I1 recovery 语义：phase ∈ {rebuilding, rebuildFailed, awaitingConfirmation, freshConnecting} ⇒ 传输层 resync_required；phase===revalidating ⇒ 传输层可 open（epoch 变化不改传输层状态机），但消费门关闭。

I2 稳态可信：phase===steady ⇒ 已记录 epoch === 传输层当前 epoch，且不存在未关闭的「待验证」标记（完成重验证或 Fresh Welcome 原子提交）。steady 不再等同「无缺口」（缺口是 §11 的独立维度）。

I3 消费谓词（R1 核心）：事件计入业务状态当且仅当 phase===steady && transport.currentState==="open" && 该事件来自当前连接。两个条件缺一不可；不得以其中任一单独作为许可。

I4 确认完整性：canConfirm 为真 ⇔ phase===awaitingConfirmation && summary.batch===state.batch && summary.complete===true && summary.epoch===state.epoch && 当前批次无 in-flight 证据请求。

I5 唯一入口：resumeConsumption 只能由 confirmRebuild(batch) 在校验通过后调用一次；其他任何代码路径调用视为违约（CI 静态检查 + 单测断言）。

I6 generation 隔离：任何异步结果只有在携带标识与当前状态一致时才可应用——重建结果比 batch，普通刷新比 gen，健康结果比 streamGen，欢迎帧比连接身份。不匹配一律丢弃，且不得改变 phase。

I7 拒绝优先于恢复：收到 RESYNC_REQUIRED 时，在任何异步回调执行前完成：丢弃增量/位置、清 grantedChannels、标记已获取的 unary 证据为陈旧、逻辑停止健康流（§9）。恢复路径不得复用被拒绝会话的任何业务数据。

I8 暂停与传输解耦：消费许可由 phase 决定，不由 transport state 决定；revalidating 期间 transport 可能 open，仍不得消费。

I9 epoch 失效传播：epoch 变化时，旧 epoch 的业务状态、确认摘要、完整性声明、健康结果**同时**失效；任一对象缺少失效处理即违约。

I10 完整性只升不降（除显式声明）：historyIncomplete 的清除必须有服务端在同一 epoch 下显式 history_complete=true 的证据；字段缺失、解析失败、超时、普通 refresh、进入 steady 均不得清除。

I11 原子时序：Welcome 帧的内部迁移必须在同一调用栈内、返回前完成；其后到达的事件才能进入消费门（§12）。

I12 陈旧结果无副作用：任何被拒绝的结果不得修改 state、不得触发 UI 通知、不得改变 batch/gen/epoch 计数（允许仅日志）。

---

## 7. 确认契约（人工确认仍是最终恢复授权）

### 7.1 契约定义

    type RebuildSummary = {
      batch: number;              // 恢复事务代次
      epoch: string;              // 证据所基于的服务端代次
      complete: boolean;         // 是否所有证据项通过（§10）
      items: EvidenceItem[];      // 逐项：id/ok/source/observedAt/detail
      gaps: GapRange[];           // 已知缺口（服务端声明 + 本地丢弃）
      reason: string;             // 触发原因（RESYNC_REQUIRED 等）
      createdAt: number;
    }

    canConfirm(summary, state) =
      state.phase === "awaitingConfirmation" &&
      summary.batch === state.batch &&
      summary.complete === true &&
      summary.epoch === state.epoch;

规则：

1. 只有 rebuild 事务完成且 complete 为真才产生摘要并进入 awaitingConfirmation。任何证据项失败或超时 → rebuildFailed，无摘要。
2. 确认按钮的可见性与可用性都来自 canConfirm；不可用时按钮必须实际不可点击（P2 修复），并显示原因（失败/超时/证据缺失/epoch 已变）。
3. 确认不二次弹窗（产品决策）。
4. 确认成功后一次性调用 resumeConsumption(batch)；若 Fresh 建立失败，回到 rebuilding，**不得**回退使用旧流。
5. 确认期间若有旧请求在途，其结果因 batch/gen/streamGen 不匹配被丢弃（§9）。
6. 陈旧 batch 的确认请求必须被拒绝，且不改变任何状态；UI 需提示「重建结果已过期，请重新重建」。
7. 普通 Refresh 永不自动确认：refresh 成功只更新展示，不调用 resumeConsumption（P1 修复）。
8. 自动恢复（revalidating）**不需要**确认：它是同一服务端代次的重新取证，不涉及「放弃本地增量」，只重新获取证据；但必须显式提示用户「服务端已重启/代次变化」。

### 7.2 与现状的差异

| 现状 | v2 |
| --- | --- |
| 拒绝 → 自动探测 → 自动 resume（P1） | 拒绝 → rebuilding → 证据齐备 → awaitingConfirmation → 用户确认 → freshConnecting → steady |
| 按钮通常不出现（P2） | canConfirm 为真即出现且可点击；否则显示不可用原因 |
| refresh 成功自动 resume（P1） | refresh 只更新展示 |
| 失败仍可确认（P4） | 失败无摘要，不能确认 |
| epoch 变化静默继续（P15） | revalidating + 显式提示 |

---

## 8. 四个代次（作用域与生命周期，禁止共用一个计数器）

| 名称 | 作用域 | 产生 | 递增/失效 | 校验点 | 禁止用途 |
| --- | --- | --- | --- | --- | --- |
| epoch | **服务端**进程代次（外部事实） | Welcome.epoch；revalidating 时记录并比对 | 由服务端决定；客户端只比对 | I2/I4/I9、完整性声明归属 | 不能当客户端请求计数器 |
| batch | 恢复事务（rebuild/revalidate） | 进入 rebuilding/revalidating 时 | 每次重试、每次 RESYNC_REQUIRED、每次 epoch 变化、每次确认前的失败 | 所有事务结果、canConfirm | 不能用于普通刷新或健康流 |
| gen | 普通 Refresh（unary 只读） | 用户点击刷新 | 每次点击、重置 | refresh 结果应用 | 不能触发恢复迁移 |
| streamGen | 健康流（gRPC-Web 服务端流） | 每次 startStream | 每次 startStream/stopStream/重置/拒绝 | 每帧结果应用 | 不能当连接身份 |

补充规则：

- epoch 是字符串（协议定义），不参与数值比较；batch/gen/streamGen 是单调递增 number，溢出不做特殊处理（Number.MAX_SAFE_INTEGER 内）。
- 「连接身份」不是计数器：传输层用 socket 引用比较（pushChannel.ts:490 现有做法）+ connectionId。D-33 只在 controller 侧增加 requirement：来自旧 socket 的回调必须携带其 connectionId，与当前不一致即丢弃。
- 四个值必须**分开存放**（state.batch / state.gen / state.streamGen / state.epoch），不得用同一个字段兼职。

### 8.1 并发场景矩阵（全部要求「陈旧结果不改变状态」）

| # | 场景 | 期望 |
| --- | --- | --- |
| S1 | 普通 Refresh 与重建并发 | refresh 结果只更新展示；重建结果只作用于 batch；互不改变对方代次 |
| S2 | 同一 batch 重复 Refresh | 后发 gen 覆盖先发；先发结果被丢弃 |
| S3 | 旧请求晚于新请求返回 | 旧 gen/batch/streamGen 结果丢弃，计数不变 |
| S4 | 重建失败后再重建 | batch++，旧失败结果不得参与新批次 |
| S5 | 重建中再收 RESYNC_REQUIRED | batch++，在途证据作废，仍处 rebuilding |
| S6 | epoch 连续变化 | batch++ 每次；只接受最新 epoch 的证据；每次都重新记录缺口 |
| S7 | 确认时仍有旧请求在途 | 旧结果因 batch/gen 不匹配被丢弃；确认不受影响 |

single-flight 的保留与修正：

- 保留：同一时刻只允许一个 rebuild 事务在途（新请求使旧 batch 作废，而不是并行两个事务）。
- 保留：普通 refresh 的 single-flight（重复点击合并）。
- 修正：现有实现「拒绝后立即 refresh」并不可靠（P9/P16），v2 中拒绝路径**只**进入 rebuilding，不再顺带触发传输层重建；refresh 只在用户或 UI 明确请求时执行。

---

## 9. 逻辑隔离 vs 物理取消（R2）

### 9.1 三层定义

| 层 | 含义 | 能力现状 | D-33 是否实施 |
| --- | --- | --- | --- |
| 物理取消 | 真正中止底层网络请求（close socket / abort fetch / cancel stream） | WebSocket 可 close（传输层已有 discardSocket）；gRPC-Web 服务端流**无** AbortSignal（grpcWeb.ts:287），无法中止 | **否**（D-36） |
| 逻辑隔离 | 客户端不再承认该请求的结果：detach 回调、generation 校验、cancelled 标志 | 可实现 | **是** |
| 事件隔离 | 即使传输层仍收到帧，也不进入业务状态：socket 身份校验 + phase 消费门 | 可实现 | **是** |

表述纪律：文档、注释、UI 文案均不得写「已取消请求」「已中止健康流」。允许的表述是「已逻辑隔离，底层请求可能仍在进行（D-36）」。

### 9.2 隔离机制（必须同时存在，缺一不可）

| 对象 | 机制 | 落点 |
| --- | --- | --- |
| 旧 WebSocket | onmessage/onclose/onerror 置空 + 引用比较丢弃（现有 :526-528、:490-510） | pushChannel.ts（保持） |
| 旧健康流 | streamGen 捕获 + 每帧比对；stopStream 置 cancelled 并 await generator 自然结束；**不伪装为已中止** | usePlatformConnection.ts:215-247 改造 |
| 重建事务 | batch 捕获 + 结果携带 batch；应用前比对 | 新增 controller |
| 普通刷新 | gen 捕获 + 结果携带 gen | 新增 controller |
| 事件 | controller 消费门（phase）+ 连接身份 | 新增 controller |

### 9.3 为什么物理请求未取消不阻止安全恢复

安全恢复的定义是「不再使用旧结果」，而不是「底层没在跑」。旧结果要产生影响必须经过三道门：传输层丢弃旧 socket 帧（引用比较）、controller 丢弃非当前 generation 结果、phase 消费门拒绝非 steady 事件。三道门都不依赖底层是否仍在收发字节。

风险登记：旧请求仍占用连接与带宽，可能延迟新连接建立；在 D-36 完成前，这是**已知可接受**的代价，不因此推迟恢复（否则恢复永远无法进行）。

### 9.4 与 D-36 的边界

D-36 完成后，只需把「逻辑隔离」升级为「逻辑隔离 + 物理取消」，不改变本设计的状态机、代次与确认契约：cancel 只影响资源占用，不影响安全性判定。

---

## 10. 完整性模型（R3 前置：区分「事务完成」「会话建立」「业务连续」）

### 10.1 三种事实不可混同

| 事实 | 含义 | 证据 | 能否在重建前获得 |
| --- | --- | --- | --- |
| 事务完成 | 恢复所需的只读证据都拿到了 | unary 探测结果 | **能** |
| 会话建立 | 新连接被服务端接受，代次/通道已确认 | Fresh Welcome | **不能**（必须发生 Fresh 连接） |
| 业务连续 | 业务状态与丢失区间被如实描述 | history_complete、缺口记录 | **部分不能** |

因此 RebuildSummary.complete 只表示「事务完成」，不得解释为「业务完整」；Fresh Welcome 成功也不得解释为「历史完整」。

### 10.2 证据项清单（每项标注来源与有效时间）

| ID | 证据 | 来源（现有代码/协议） | 阶段 | 有效期 | 失败含义 |
| --- | --- | --- | --- | --- | --- |
| E1 | 协议版本兼容 | 客户端协议常量 vs Negotiate 响应；Welcome.protocol | 重建前（unary） | 本次事务 | 不可恢复 → fatal |
| E2 | 服务端身份可取 | GetServerInfo → ServerInfo(version/platform/started_at/edition) | 重建前 | 本次事务 | 事务失败 |
| E3 | 健康服务可用 | GetHealth → status/components | 重建前 | 本次事务 | 事务失败 |
| E4 | 本地陈旧状态已清除 | controller 内部（frames/health/位置/通道集合） | 重建前 | 直至下次变更 | 事务失败（内部错误） |
| E5 | epoch 与传输层一致 | **Welcome.epoch**（ServerInfo 无 epoch → 不可用 unary 代替） | **仅 Fresh Welcome 后** | 该连接生命周期 | 会话失败 |
| E6 | 通道授予覆盖必需集 | **Welcome.channels**（现有 grantedChannels） | **仅 Fresh Welcome 后** | 该连接生命周期 | 降级（见 10.4） |
| E7 | 历史完整性声明 | **Welcome.history_complete** | **仅 Fresh Welcome 后** | 该 epoch 内直到新声明 | 记录缺口，不阻断 |
| E8 | 重放连续性 | ReplayComplete.contains_gap（D-13-B 恒 false） | Fresh 连接（resume_after=0，无重放） | 本次连接 | 当前无信息量 |
| E9 | 业务状态版本 | **协议无此字段** | 不可能 | — | 协议限制 L3 |
| E10 | 底层请求已物理取消 | **无 AbortSignal** | 不可能 | — | 协议限制 L4（D-36） |

判定式：

    transactionComplete = E1 && E2 && E3 && E4
    sessionEstablished   = E5 && E6
    historyVerified      = E7 === true
    steady 进入条件      = sessionEstablished（historyVerified 不参与，见 §11）

### 10.3 重建前能检查什么、只能 Fresh Welcome 后检查什么

- **重建前（unary）**：E1–E4。它们证明「服务端活着、协议兼容、健康接口可用、本地已清理」，**不能**证明与传输层同一代次（L1），也不能证明通道授予与历史完整性。
- **只能 Fresh Welcome 后**：E5–E8。因为 epoch、channels、history_complete、replayed_from 只出现在 Welcome 帧；任何「重建前置检查包含 channels/epoch」的设计都是虚构接口。
- 因此尚未发生的 Fresh Welcome **不得**作为重建事务的前置条件（否则循环依赖）；重建事务只产出摘要，Fresh 在用户确认后才发生。

### 10.4 通道完整性的处理（不虚构接口）

- 必需通道集合 = 生产订阅集合 {HEALTH, MARKET, ORDERS, LOG}（以现有 subscribe 逻辑为准，SYSTEM 可选）。
- Fresh Welcome 的 channels 是**授予集合**；授予 ⊉ 必需集合时：
  - 若授予集合为空 → 视为协议违例 → FRESH_FAILED → rebuilding；
  - 否则进入 steady，但记录 channelsDegraded = 缺失集合，UI 显示「部分通道未授予」，**不得**宣称数据完整。
- 不在重建前探测 channels：协议没有 unary 通道查询接口。

### 10.5 协议限制登记（必须随文档保留）

| ID | 限制 | 影响 | 处置 |
| --- | --- | --- | --- |
| L1 | ServerInfo 无 epoch，unary 探测无法证明与传输层同一代次 | 重建证据 E1–E3 不等于「与当前 socket 同代」 | 由 Fresh Welcome 的 epoch 兜底；摘要中标注「代次以 Welcome 为准」 |
| L2 | 部署若为多实例/负载均衡，unary HTTP 与 WebSocket 可能落在不同实例 | 探测结果可能来自旧实例 | 当前部署为单实例（待运维确认）；登记为风险 R-3，不假设 |
| L3 | 协议无「业务状态版本/快照」 | 无法证明业务状态与服务端一致 | 明确不承诺；只承诺「不再使用已作废数据」 |
| L4 | gRPC-Web 流无取消能力（grpcWeb.ts:287） | 物理取消不可用 | 逻辑隔离（§9）+ D-36 |
| L5 | ServerMessage 无 gap 帧（13 预留） | 服务端无法结构化表达空洞 | 依赖 history_complete 布尔 + first_available_sequence |

---

## 11. historyIncomplete 数据模型与生命周期（R3）

### 11.1 与恢复状态机分离

- historyIncomplete **不是** RecoveryPhase，不参与迁移守卫，不阻断消费（合法场景：resync_required=false 且 history_complete=false 时通道正常、事件照常计入）。
- 它描述「我们已知哪些区间不可信」，属于**数据可信度**维度，按 epoch 归属。

### 11.2 数据模型

    type IntegrityRecord = {
      epoch: string;                  // 声明/缺口所属代次
      origin: "server" | "local";     // 服务端声明 / 客户端丢弃
      scope: { kind: "before"; through: number }      // 服务端：through 之前不可信
            | { kind: "local-gap"; from: number; to: number }; // 本地：丢弃区间
      reason?: string;                // history_complete=false / epoch-change / ...
      observedAt: number;
    };

    type IntegrityState = {
      current: IntegrityRecord[];     // 当前 epoch 的记录
      stale: IntegrityRecord[];       // 旧 epoch 记录（仅展示，不参与判定）
      lastServerDeclaration?: { epoch: string; complete: boolean; at: number };
      degradedChannels: Channel[];    // §10.4
    };

为什么按 epoch 归属：epoch 是唯一天然区分「哪一代服务端历史」的维度；resume_scope 只说明重放范围，无法区分代次，也不能用于清除判定。

### 11.3 生命周期（事件 → 动作）

| 事件 | 动作 |
| --- | --- |
| Welcome.history_complete === false | 追加 server 记录（through = first_available_sequence）；保留已有 local 记录 |
| Welcome.history_complete === true，且同 epoch | **仅清除**同 epoch 的 server 记录；local 记录**不清除**（服务端无法证明客户端丢弃的区间） |
| Welcome 缺少 history_complete 字段 | **不改变**任何记录（缺失 ≠ true） |
| 进入 steady（含 Fresh Welcome 成功） | 不清除任何记录；可能追加（若该 Welcome 声明 false） |
| 普通 refresh 成功 | 不清除任何记录（unary 不提供完整性） |
| epoch 变化 | 把所有 current 记录移入 stale；pending 标记 +1；新 epoch 首次声明前状态为「未验证」 |
| 新 epoch 首个 Welcome 声明 true | 清除该 epoch server 记录；local 记录仍保留（若该 epoch 有丢弃） |
| 重验证期间丢弃事件 | 追加 local 记录（from = 丢弃起点，to = 最后一个丢弃序号） |
| 通道降级（§10.4） | 写入 degradedChannels，不影响记录 |

### 11.4 UI 三态（诚实表达，不得二值化）

| 展示态 | 判定 | 文案方向 |
| --- | --- | --- |
| 已验证完整 | 当前 epoch 有 server 显式 true 且无 local 记录 | 「历史连续」 |
| 已知不完整 | 存在 current 记录 | 「历史存在缺口：<范围>」（可展开） |
| 未验证 | 当前 epoch 无任何声明（新 epoch 尚未 Welcome、或字段缺失） | 「历史完整性未验证」 |

三条都不得显示为「完整」。P8 的修复点即：旧实现的单向 boolean 只能表达「已知不完整」，无法表达「未验证」，也不能复位。

---

## 12. Fresh Welcome 与首条事件的原子时序（R4）

### 12.1 权威状态归属

    class RecoveryController {
      private state: InternalState;          // 同步、单写者、无 React
      private listeners: Set<() => void>;    // 仅通知快照

      // 由传输层在 socket 回调中同步调用
      onWelcome(welcome: Welcome, connectionId: string): void;   // 内部同步完成校验+迁移
      onServerEvent(ev: ServerEvent): void;                      // 同步消费门
      onHistoryIncomplete(h: HistoryIncomplete): void;
      getSnapshot(): Snapshot;               // 不可变对象，供 useSyncExternalStore
      subscribe(l: () => void): () => void;
    }

约束：

1. 所有迁移在方法内同步完成并原子替换 state 引用（不可变更新），不存在 await、queueMicrotask、setTimeout、dispatch。
2. React 只通过 useSyncExternalStore 读快照；组件渲染不参与任何判定，也不存在「等待 render 才能消费」的路径。
3. 传输层回调顺序即事件顺序：WebSocket 帧按序送达，onmessage 逐个执行；同一回调内多帧也按到达顺序逐个处理。
4. onWelcome 的处理顺序固定为：解析校验 → 判定 phase 与 epoch → 写 state（记录 epoch/scope/完整性/通道）→ 打开消费门（若合法）→ 通知监听者。通知在最后，且监听者异常不得回滚状态。

### 12.2 为什么「先迁移、后消费」在同步下必然成立

- 消费门是 controller 内的一次同步比较：consumeAllowed = state.phase === "steady" && transportOpen。
- Welcome 若合法，state 在 onWelcome 返回前已变为 steady（或 freshConnecting→steady）；首个事件只能在 onWelcome 返回后进入 onServerEvent（同一调用栈或后续任务），此时门已打开，事件被计入一次。
- Welcome 若不合法（resync_required、协议不符、通道空、epoch 冲突），state 在返回前已变为 rebuilding/fatal，其后事件被同步丢弃，不会「先消费后暂停」。
- 因此不存在「事件比迁移早」的窗口；不依赖 React 批处理、不依赖渲染时机、不依赖 useEffect。

### 12.3 重复与迟到

| 情况 | 处理 |
| --- | --- |
| 重复 Welcome（同 connectionId + 同 epoch + 同 attempt） | 幂等：仅更新快照时间，不重复打开连接、不重复记录完整性、不重复计数 |
| 重复 Welcome（不同 connectionId，同 epoch） | 视为新会话：旧连接身份作废；已打开的消费门保持，但 streamGen++ 使旧流结果失效 |
| 旧 socket 迟到事件 | transport 引用比较丢弃（现有）+ controller 校验 connectionId；丢弃计数 +1 |
| 重复事件（同 sequence） | controller 按 lastSequence 去重（现有传输层语义），重复者不计数 |
| 首条事件与 Welcome 同 tick | 顺序处理，首条被计入一次（A-01/A-02 断言） |

### 12.4 可观测性（测试与排障所需）

controller 必须暴露只读诊断：phase、batch、gen、streamGen、epoch、lastSequence、consumedCount、droppedCount（按原因分类）、connectionCount、welcomeCount。它们是断言「回调次数/连接数/是否消费」的依据，不允许只在日志里体现。

---

## 13. 失败路径（F 系列，逐条对应可测断言）

| # | 失败点 | 触发 | phase 结果 | 是否可确认 | 用户可见 | 恢复方式 |
| --- | --- | --- | --- | --- | --- | --- |
| F1 | 协议不兼容 | E1 失败 | fatal | 否 | 致命错误 | 手动重连 |
| F2 | 身份探测失败 | E2 失败/超时 | rebuildFailed | 否 | 原因 + 重试 | 重试 |
| F3 | 健康探测失败 | E3 失败/超时 | rebuildFailed | 否 | 同上 | 重试 |
| F4 | 本地清理失败 | E4 异常 | rebuildFailed | 否 | 内部错误 | 重试 |
| F5 | 重建中 epoch 再变 | EPOCH_CHANGED | rebuilding（batch++） | 否 | 提示再次变化 | 自动重新取证 |
| F6 | 重建中再被拒 | RESYNC_REQUIRED | rebuilding（batch++） | 否 | 提示再次被拒 | 自动 |
| F7 | 确认时 batch 已旧 | batch 不匹配 | 保持 awaitingConfirmation | 否 | 「结果已过期」 | 重新重建 |
| F8 | 确认时 epoch 已变 | epoch 不匹配 | rebuilding（batch++） | 否 | 「服务端已变化」 | 自动 |
| F9 | Fresh 建连失败 | socket 错误/超时 | rebuilding（batch++） | 否 | 失败原因 | 重新重建 |
| F10 | Fresh 被拒 | resync_required | rebuilding（batch++） | 否 | 「重建再次被拒」 | 手动重试 |
| F11 | Fresh 通道为空 | channels 空 | rebuilding | 否 | 协议违例 | 重试 |
| F12 | 通道降级 | 授予缺必需 | steady + degraded | 不适用 | 部分通道提示 | 观察/重连 |
| F13 | epoch 重验证失败 | 探测失败 | revalidating（保留失败标记） | 否 | 错误 + 重新验证 | 用户重试/下次事件 |
| F14 | 连续拒绝超限 | 现有 maxResyncAttempts | fatal | 否 | 致命 | 手动 |
| F15 | 健康流首帧前失败 | gRPC 错误 | steady（业务不受影响） | 不适用 | 健康卡片错误 | 自动/手动刷新 |
| F16 | 恢复期间用户停止 | STOP | stopped | 否 | 已停止 | 手动 |
| F17 | 页面卸载 | 生命周期 | stopped | 否 | — | — |
| F18 | 旧事务结果迟到 | generation 不匹配 | 不变 | 视 phase | 无 | 忽略 |

失败路径的共同要求：任何失败都不得让 phase 进入 steady（F12 除外，它是降级不是失败），也不得让 canConfirm 为真。

---

## 14. UI 契约（状态 → 呈现，App.tsx 改造依据）

| phase | 主提示 | 横幅/详情 | 主按钮 | 次按钮 | 数据区 |
| --- | --- | --- | --- | --- | --- |
| idle | 未连接 | — | 连接 | — | 空占位 |
| steady | 已连接 | 完整性三态（§11.4）+ 通道降级（若有） | 断开 | 刷新信息 | 正常展示（可信任） |
| revalidating | **服务端代次已变化，正在重新验证** | 新 epoch、旧 epoch、丢弃区间、失败原因（若有） | 重新验证 | 断开 | 标记「待验证」，**不展示旧数据为当前值** |
| rebuilding | 正在重建会话 | 原因（被拒/重试）、进度步骤 | — | 断开 | 清空/占位 |
| rebuildFailed | 重建失败 | 失败项与原因、批次号 | 重试重建 | 断开 | 占位 |
| awaitingConfirmation | 重建证据已齐备 | 摘要：epoch、批次、证据清单、已知缺口、**「确认后旧增量将被丢弃」** | 确认重建（canConfirm 才可点） | 重试/断开 | 占位 |
| freshConnecting | 正在建立新会话 | — | — | 断开 | 占位 |
| fatal | 无法自动恢复 | 原因与建议 | 重新连接 | — | 占位 |
| stopped | 已停止 | 原因 | 重新连接 | — | 占位 |

硬性要求：

1. 不可确认时必须显示不可用原因（失败/超时/证据缺失/epoch 已变），按钮 disabled 且带 aria-disabled。
2. epoch 变化必须有独立、显著的提示（不得只写「重连中」）；提示包含「服务端进程代次变化」，并说明当前数据已作废。
3. historyIncomplete 使用三态文案，禁止二值化为「有/无」。
4. 所有「已恢复」文案只能在 Fresh Welcome 原子提交成功（steady）后出现。
5. 逻辑隔离的说明只在开发者文档与 tooltip 出现，不向用户宣称「已取消请求」。

---

## 15. C-18 设计（旧流隔离的可测证明，替代伪覆盖）

现状问题（P10）：pushChannel.test.ts:671-684 通过 discardSocket 把 onmessage 置空来证明「旧 socket 不回调」，这只证明「摘除的回调不执行」，不能证明「旧流即便仍收到帧也不会污染业务状态」。

v2 的 C-18 改为两层证明：

1. **传输层身份层**：构造可注入的 FakeWebSocket（可手动触发 message/close），在收到 cancel 后仍向旧 socket 注入 Welcome/Event 帧，断言：onEvent 不被调用（transport 丢弃），且新 socket 的计数器不受影响。
2. **controller generation 层**：直接把携带旧 connectionId / 旧 streamGen 的事件与健康结果喂给 controller，断言 consumedCount 不变、droppedCount 增加、phase 不变。
3. **恢复不依赖物理取消**：让旧健康流仍在产出（generator 继续 next），断言新事务成功进入 awaitingConfirmation，且旧结果不覆盖摘要。

---

## 16. 测试矩阵（C-26 + 新增 R1–R4 四组）

### 16.1 C-26 基础矩阵（上层不得假装连续；沿用编号，改为 controller 绑定）

| 编号 | 场景 | 断言 |
| --- | --- | --- |
| R-01 | Welcome 合法 → 事件计入 | consumed 递增；phase steady |
| R-02 | 被拒 → 重建 → 证据齐备 → 待确认 | 不自动 consume；phase awaitingConfirmation |
| R-03 | 未确认时事件到达 | dropped 递增；业务状态不变 |
| R-04 | 确认后 Fresh Welcome → 事件计入 | consumed 递增；phase steady |
| R-05 | 陈旧 batch 确认 | 拒绝；phase 不变 |
| R-06 | 重建失败后确认 | 拒绝（无摘要） |
| R-07 | 普通 refresh 成功 | 不触发 resumeConsumption；batch 不变 |
| R-08 | 两次 refresh 并发 | 旧结果丢弃；展示为最新 |
| R-09 | 确认时仍有旧请求 | 旧结果丢弃；Fresh 正常建立 |
| R-10 | 断开再连（非拒绝） | phase 保持 steady；业务状态保留 |

### 16.2 R1：epoch 变化安全（新增）

| 编号 | 前置 | 步骤 | 预期 phase | 预期 batch | 预期连接数 | 回调次数 | 允许消费 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E-01 | steady，epoch=e1，已消费 N 条 | 收到 epoch=e2 的 Welcome（onResync） | revalidating | 不变 | 1（不新开） | onEvent 不再触发 | 否，立即 |
| E-02 | revalidating | 旧 epoch 迟到事件到达 | revalidating | 不变 | 1 | consumed 不变，dropped+1 | 否 |
| E-03 | revalidating | 重验证成功（协商/身份/健康/协议/epoch 记录） | steady | 不变 | 1 | 恢复消费 | 是（此后） |
| E-04 | revalidating | 重验证失败 | revalidating（保留失败原因） | 不变 | 1 | 不消费 | 否 |
| E-05 | steady | 连续两次 epoch 变化（e1→e2→e3） | revalidating | 每次+1（仅事务代次） | 1 | 只接受 e3 的取证结果 | 否 |
| E-06 | steady，已显示数据 | epoch 变化 | revalidating | 不变 | 1 | 旧数据被标记作废，UI 提示出现 | 否 |

### 16.3 R2：旧流隔离（新增）

| 编号 | 前置 | 步骤 | 预期 phase | 预期 batch/gen | 预期连接数 | 回调次数 | 允许消费 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| L-01 | steady，旧健康流在途 | 旧流迟到成功帧 | steady | 不变 | 1 | 不更新健康展示，dropped+1 | 是（新数据） |
| L-02 | 同上 | 旧流迟到失败帧 | steady | 不变 | 1 | 不展示错误 | 是 |
| L-03 | awaitingConfirmation，两个事务结果 | 旧 batch 结果后到 | awaitingConfirmation | batch 不变 | 1 | 摘要不被覆盖 | 否 |
| L-04 | rebuilding，旧请求未物理取消 | 旧请求继续产出 | rebuilding | batch 不变 | 1 | 全部丢弃 | 否 |
| L-05 | revalidating | 旧 socket 注入帧 | revalidating | 不变 | 1 | 丢弃，不重开连接 | 否 |

### 16.4 R3：完整性（新增）

| 编号 | 前置 | 步骤 | 预期 phase | 完整性状态 | 消费 |
| --- | --- | --- | --- | --- | --- |
| H-01 | 无记录 | Welcome.history_complete=false | steady | 已知不完整（through 记录） | 是 |
| H-02 | 已知不完整 | 同 epoch Welcome true | steady | 清除 server 记录 | 是 |
| H-03 | 已知不完整 | Welcome 缺字段 | steady | 不变（不当作 true） | 是 |
| H-04 | Fresh 报 false | Fresh Welcome 成功 | steady | 保留记录 | 是 |
| H-05 | 已知不完整 | 进入 steady | steady | 不清除 | 是 |
| H-06 | 普通 refresh 成功 | — | steady | 不清除 | 是 |
| H-07 | 有记录 | epoch 变化 | revalidating | 记录移入 stale；新 epoch 未验证 | 否 |
| H-08 | 有本地丢弃 | epoch 变化后服务端声明 true | steady | server 记录清除；local 记录保留 | 是 |

### 16.5 R4：Fresh Welcome 原子时序（新增）

| 编号 | 前置 | 步骤 | 预期 phase | 预期 batch/gen | 预期连接数 | 回调次数 | 允许消费 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A-01 | freshConnecting | Welcome 合法后立即同一 tick 投递 Event | steady（迁移先完成） | 不变 | 1 | consumed=1 | 是，且仅一次 |
| A-02 | 同 A-01 | 断言迁移发生在 Event 之前 | steady | 不变 | 1 | 顺序断言：commit 早于 consume | 是 |
| A-03 | freshConnecting | Welcome 后连续 3 条 Event | steady | 不变 | 1 | consumed=3，无丢失 | 是 |
| A-04 | steady | 同一 Event 重复投递 | steady | 不变 | 1 | consumed 只+1 | 是 |
| A-05 | freshConnecting | 旧 socket 迟到 Event | steady/rebuilding | 不变 | 1 | 不消费，dropped+1 | 视 phase |
| A-06 | freshConnecting | 同一 Welcome 重复投递 | steady | 不变 | 1（不重开） | welcomeCount=1 累计 | 是 |

共同断言：以上每组还必须断言「不得因渲染时机不同而改变结果」——测试直接驱动 controller 或在同一 tick 内同步驱动，不依赖 await 渲染。

---

## 17. C-20 设计（矩阵 → 用例映射，完整）

每一行状态权限矩阵都必须能追到具体用例；下表为映射关系（不新增实现范围）。

| 矩阵项 | 关键用例 |
| --- | --- |
| steady 允许消费 | R-01、A-03 |
| 非 steady 禁止消费 | R-03、E-01、E-02 |
| rebuildFailed 禁止确认 | R-06 |
| awaitingConfirmation 才可确认 | R-02 |
| 陈旧 batch 拒绝 | R-05、L-03 |
| 普通 refresh 不恢复消费 | R-07、R-08、H-06 |
| Fresh 失败不回旧流 | F-09、F-10、L-04 |
| 通道降级 | F-11、F-12 |
| epoch 提示 | E-06 |
| 完整性三态 | H-01..H-08 |

---

## 18. 债务与既有偏差

| ID | 内容 | 处置 |
| --- | --- | --- |
| D-35 | pushEvents 无上限 | 独立排期，不在 D-33 范围 |
| D-36 | gRPC-Web 物理取消缺失 | 独立排期；D-33 用逻辑隔离（§9） |
| D-30-A | 服务端补齐能力（epoch 之外的完整性字段等） | 本轮不启动 |
| D-34 | 后续项 | 本轮不启动 |
| G-1 | CHANGELOG.md:83 与 D30_CLIENT_RESYNC_DESIGN.md:439 对 maxResyncAttempts 口径不一致（5 vs 2） | 代码默认 5 为准；文档建议值需在 D-33 实施 PR 中一并修正或标注 |
| G-2 | pushChannel.test.ts:671-684 的 C-18 伪覆盖 | §15 方案替换 |
| G-3 | L2 多实例部署风险 | 待运维确认；若成立需重新评估 E1–E3 |

---

## 19. 实施白名单（严格）

允许修改：

- web/src/api/pushChannel.ts（传输层事件分发，仅增加 epoch/完整性回调）
- web/src/models.ts（RecoveryPhase、IntegrityState、RebuildSummary 类型）
- web/src/hooks/usePlatformConnection.ts（接线、事务、generation）
- web/src/hooks/recoveryController.ts（新增，九态 reducer 与消费门）
- web/src/hooks/reconcile.ts（新增，事务执行与证据汇聚）
- web/src/api/pushChannel.test.ts（修改）
- web/src/hooks/*.test.ts、web/src/api/*.test.ts（新增/修改）
- web/src/App.tsx（仅状态呈现与按钮门控）
- web/src/components/*（仅恢复相关展示）
- web/package.json（仅允许新增 1 个 happy-dom devDependency）
- web/vitest.config.ts（仅允许为特定测试文件设置 environment: happy-dom，其余保持 node）

禁止修改：

- 任何生产依赖与 lockfile 之外的第三方包
- proto/**、generated/**、rust/**、python/**
- .github/workflows/**
- D-30-A / D-34 / D-35 / D-36 相关文件
- 服务端任何代码与配置

---

## 20. 实施拆分（D33-A..F）

每项都是独立 PR/提交，按序落地；未完成前一项不得开始后一项。

| 编号 | 目标 | 白名单 | 依赖 | 测试 | 验收门槛 | 回滚 |
| --- | --- | --- | --- | --- | --- | --- |
| A | 抽出 RecoveryController：九态、权限矩阵、不变量、诊断计数；纯逻辑无 React | recoveryController.ts、models.ts、其单测 | 无 | 状态迁移单测（T/X 全表）、矩阵逐格、I1–I12 | typecheck 通过；单测覆盖全部合法/非法迁移；无 UI 行为变化（controller 暂未接线） | 删除新文件即可，零生产影响 |
| B | 传输层事件接入：onResync → controller；onHistoryIncomplete 全量（false/true/缺失）；消费门由 controller 决定 | pushChannel.ts、usePlatformConnection.ts | A | C-18、A-01..A-06、E-01..E-06 | 事件只在 steady 计入；epoch 变化立即暂停并提示 | 保持旧回调旁路开关（feature flag 默认关） |
| C | 重建事务与确认契约：证据项 E1–E4、超时、摘要、canConfirm、唯一 resumeConsumption 入口 | reconcile.ts、usePlatformConnection.ts、App.tsx（按钮） | B | R-01..R-10、L-01..L-05、F1–F11 | 无自动确认；失败不可确认；陈旧 batch 拒绝 | flag 关闭回旧路径（需保留一个发布周期） |
| D | 完整性模型与 UI：IntegrityState、三态文案、epoch 提示、通道降级 | usePlatformConnection.ts、App.tsx、components | C | H-01..H-08 | 三态可区分；缺失字段不清除；epoch 变化旧声明失效 | flag 关闭 |
| E | generation fencing 与健康流 streamGen：结果携带代次、丢弃陈旧、逻辑停止（不宣称物理取消） | usePlatformConnection.ts | C | L-01..L-05、S1–S7 并发矩阵 | 陈旧结果零副作用（state 不变） | flag 关闭 |
| F | 测试补齐与工程收口：happy-dom 单依赖、C-26 完整矩阵、CI 门禁 | 测试文件、package.json、vitest.config.ts | A–E | 全部矩阵 | 全绿；skip 为 0（新增用例不得 skip） | 移除依赖与配置，保留测试代码由后续恢复 |

实施顺序理由：A 建立可测的权威逻辑（无 UI 风险），B 把「暂停」真正接到事件上（R1/R4），C 建立人工确认（R2 的产品面），D/E 补齐可信度与隔离，F 收口。

---

## 21. 回滚策略

| 层 | 回滚方式 | 影响 |
| --- | --- | --- |
| 功能开关 | 每个 PR 保留 recoveryV2（默认 false → 逐项开启） | 关闭后回到 v1 行为，无数据迁移 |
| 单 PR | revert 提交 | 白名单内文件，无 schema/协议变更 |
| 数据 | 无持久化状态，无迁移 | 无 |
| 服务端 | 零改动 | 无 |

开关关闭时不得出现「半开」状态：controller 若启用，其迁移必须完整生效；不得只启用消费门而禁用重建路径。

---

## 22. 剩余风险与未决问题

### 22.1 风险

| ID | 风险 | 等级 | 缓解 |
| --- | --- | --- | --- |
| R-1 | 服务端在 epoch 变化后立刻再次重启，用户看到连续 revalidating | 中 | 每次 epoch 变化重新取证；UI 明确「再次变化」；不自动重连 |
| R-2 | 用户长时间停留在 revalidating 而不点重新验证 | 中 | 显示失败原因与按钮；不用超时自动放行 |
| R-3 | L2 多实例导致 unary 探测落到旧实例 | 高（若成立） | 运维确认；若成立需服务端提供实例/epoch 关联能力（D-30-A 议题） |
| R-4 | 通道降级被误读为「已完整」 | 中 | 三态文案 + 显式 degraded 提示 |
| R-5 | 旧 gRPC-Web 流未物理取消导致连接数增长 | 中 | D-36；D-33 只做逻辑隔离并登记 |
| R-6 | 测试环境引入 happy-dom 后用例串环境 | 低 | 仅该类文件指定 environment；其余保持 node |

### 22.2 未决问题（需人工/产品/运维确认，不阻塞文档定稿）

1. 重验证失败后是否需要自动重试（当前设计：不自动，用户点「重新验证」或等待下一次 epoch 事件）。
2. revalidating 的 UI 文案与 epoch 展示格式（是否展示完整 epoch 字符串）。
3. 部署是否为单实例（决定 R-3 等级与是否需要 D-30-A 提前）。
4. probeTimeoutMs 的最终配置入口（Hook 选项 / 构建期常量 / 设置页），当前设计为 Hook 选项 + 默认 10000。
5. 必需通道集合是否包含 SYSTEM。
6. historyIncomplete 的缺口范围是否需要精确到 sequence 区间展示（当前设计：可展开，默认只显示「有缺口」）。
7. D-30-A 与 D-35/D-36 的排期顺序。

---

## 23. 停止声明

本轮只完成设计修订：未修改任何生产代码、测试代码、依赖、锁文件、CI 配置、proto 或生成物；未实施 D-33-A..F；未启动 D-30-A / D-34 / D-35 / D-36。

文档至此为 v2 单一规范：v1 中「epoch 变化仍 steady」「逻辑隔离等同取消」「historyIncomplete 单 boolean」「依赖渲染保证时序」四类定义已被本版替换，全文不存在与之并存的旧定义。

等待人工审查。审查通过后才进入实施阶段（从 D33-A 开始）。








