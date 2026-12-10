# D-33 客户端恢复边界修复——正式方案设计（v3）

- 文档：docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md
- 版本：**v3（第三轮最终设计修订；替代 v1、v2，全文单一规范）**
- 状态：**设计定稿，待人工审查**（未实施）
- 基线：main @ cf7cce900d531b2d29f2feeda6250ce343ab5f64（v2 第三提交），父提交 d82ed98567b71f2874c40a4cd5afa21c1cd18757
- 证据 HEAD：cf7cce9（本文所有 文件:行 均按该提交核对）
- 修订日期：2026-12-10
- 前置：D-30-D（Conditional Pass，未关闭）、D-13-B（服务端基线）、D-30-A（Blocked，本轮不启动）
- 上游：docs/D30_CLIENT_RESYNC_DESIGN.md
- 本轮授权：只改本文档 + 提交推送；不改生产代码、测试代码、proto、生成物、依赖、锁文件、CI

> v3 修订目标：以第三轮任务书六项 P1 为准，用当前 HEAD 的服务端、客户端、协议与部署证据重写规范，消除 v2 中依赖未验证假设的定义（尤其中间态 revalidating），统一 batch 规则、history_complete 语义、通道契约、缺口边界与多实例前提。v1 与 v2 的全部定义已被本版覆盖替换，不存在两套状态、两套代次或两套完整性模型。

- 本文事实标签：【代码】【协议】【配置】【文档】【假设】【决策】。标签缺失的陈述不构成设计依据。
- 本文所有「行号」均指 cf7cce9 下的工作树内容；引用格式为 `路径:行` 或 `路径:起-止`。

---

## 0. 修订摘要

### 0.1 产品决策（已定，本轮不作为开放问题）

| 项 | 决策 |
| --- | --- |
| Hook 测试环境 | 接受 happy-dom，最多新增 1 个 devDependency；不引入 @testing-library |
| 确认按钮二次确认 | 不需要 |
| epoch 变化提示 | **必须向用户明确提示**，不得静默软刷新 |
| channels 协商 | 纳入完整性检查，但不得虚构服务端接口 |
| probeTimeoutMs | 默认 10000ms，**必须可配置** |
| historyIncomplete | 按本版 §10/§11 的四态完整性模型处理，不再用单一 boolean 复位 |
| 取消重建按钮 | 暂不提供（可断开连接，断开后的状态见 §5.6） |
| 人工确认 | **唯一恢复授权**；重建完成后必须由用户确认，禁止自动确认（现有实现违反，见 §2 P-02） |
| D-30-A / D-34 | 本轮不启动 |
| D-35 / D-36 | 独立排期，不进入 D-33 实施范围 |

### 0.2 六项 P1 的结论（本轮核心）

| 编号 | 问题 | 本轮结论 | 关键证据 | 落点 |
| --- | --- | --- | --- | --- |
| P1-1 | epoch 变化与 RESYNC_REQUIRED 的组合语义 | 客户端只要持有位置（`resume_after > 0`），epoch 不匹配时服务端**必然**返回 `resync_required = true`，不存在「epoch 变化但被接受、只需软验证」的路径。因此**删除 v2 的 revalidating 态**：epoch 变化 + 有位置 → 唯一进入 rebuilding（人工确认）；epoch 变化 + 无位置（`resume_after = 0`）→ 被接受且 `resync_required` 恒为假 → 直接 steady（无历史可证），不得产生恢复事务。同一拒绝只产生一个恢复事务。 | `crates/engine-server/src/ws/hub.rs:342-351`；`crates/engine-server/src/ws/session.rs:552`、`:603-612`；`web/src/api/pushChannel.ts:481-505` | §4.2、§5、§10 |
| P1-2 | `history_complete` 字段存在性 | proto3 bool 无法区分「显式 false」与「未设置」。本版只允许一种读法：**false = 服务端未证明历史完整**；不得由 false 推出精确缺口区间；Fresh Welcome（`resume_after = 0`）上的 false 不表示客户端丢失（只是服务端在本次进程内曾驱逐过帧）；`contains_gap` 服务端恒为 false，不能作为完整性证据。 | `proto/quant/v1/events.proto:232-236`；`crates/engine-server/src/ws/session.rs:233`、`:537-552`；`crates/engine-server/src/ws/hub.rs:118-123` | §10、§11、§22 L2/L3 |
| P1-3 | 必需 channels 与真实订阅 | 当前生产必需 = `{CHANNEL_SYSTEM, CHANNEL_HEALTH}`；可选 = `{CHANNEL_LOG}`；协议已定义未启用 = `{CHANNEL_MARKET, CHANNEL_ORDERS}`（proto 明示 M0 不发）。服务端把未识别的引擎事件一律投递到 SYSTEM（catch-all），因此 SYSTEM 缺失即无法保证事件完整，判会话不可用；LOG 缺失只降级日志能力。不得把 MARKET/ORDERS 写成当前必需，不得虚构通道协商 API。 | `web/src/hooks/usePlatformConnection.ts:118`；`proto/quant/v1/events.proto:29-47`；`crates/engine-server/src/ws/channels.rs:17-70` | §1.5、§10.5 |
| P1-4 | batch 代次规则 | 统一为：**新建一个 RecoveryBatch 时 batch 单调 +1；同一恢复事务内的重复拒绝、epoch 再变、人工重试一律不递增**。`gen` 只在业务重建被提交（Fresh Welcome 被接受）时 +1；`streamGen` 每次新建 socket +1。不得靠重置计数器复活旧事务。 | 本版推导，依据 §4.2 路径表；旧矛盾见 §8.2 与 §16 | §4.3、§8 |
| P1-5 | 多实例部署与证据一致性 | 仓库内只有单进程双监听（gRPC-Web 50051 + WS 50052）、回环地址默认、无 Docker/nginx/k8s/负载均衡配置；unary 响应不含 epoch/实例标识。**单实例只能作为部署前提（V-1），不能作为事实**；跨实例一致性登记为独立架构决策。V-1 未核验前 D33-A 不具备启动条件。 | `config/dev.toml`；`crates/engine-server/src/main.rs:49-60`；`docs/ARCHITECTURE.md:54`；`proto/quant/v1/system.proto:101-111` | §1.7、§22 V-1 |
| P1-6 | history 缺口区间边界 | `first_available_sequence` 是**仍可重放的最低 sequence（含该值）**，代码为 `evicted_before + 1`。缺口统一用半开区间 **`[resume_after + 1, first_available_sequence)`**；`first_available_sequence` 本身永远不计入缺口。epoch 冲突或位置非法导致的拒绝不携带缺口区间。 | `crates/engine-server/src/ws/session.rs:562`；`crates/engine-server/src/ws/hub.rs:246-248`、`:342-355` | §11 |

### 0.3 与 v2 的差异（只列会改变实施的）

| 项 | v2 | v3 | 原因 |
| --- | --- | --- | --- |
| 状态数 | 九态（含 revalidating） | **八态**（idle/steady/rebuilding/rebuildFailed/awaitingConfirmation/freshConnecting/fatal/stopped） | 服务端不允许「epoch 变化且位置被接受」，revalidating 不可达；保留它只会制造第二套恢复事务 |
| epoch 变化处理 | 先作废旧状态 → revalidating → 视情况再 rebuild | 单一判定：有位置则服务端必拒（进入 rebuilding 并需人工确认）；无位置则直接 steady | 见 §4.2 场景表 |
| batch 递增 | §8 与矩阵对 epoch 变化是否 `batch++` 表述冲突 | 只在「新建恢复事务」时 +1；事务内不递增 | 见 §8.2 |
| 完整性 | 按 epoch 保存证据 | 四态 + 半开区间 + 明确不适用（Fresh）与不可清除 | 见 §10/§11 |
| 通道 | 仅提示「纳入完整性检查」 | 四类清单 + 必需/可选 + 缺失行为 + 授予校验 | 见 §10.5 |
| 部署前提 | 未讨论 | 显式 V-1 前提与阻断条件 | 见 §1.7、§22 |
| 测试 | 27 条 | 30 条，按 17 类场景重编，每条 10 字段 | 见 §16 |

### 0.4 结论速览

- 设计层面六项 P1 均已定性；其中 P1-2、P1-5 的「彻底解决」需要协议演进与部署核验，本轮只登记为限制与前提。
- **D33-A 当前不具备启动条件**：唯一阻断项是 V-1（单实例部署前提未核验）。V-1 完成后即具备；其余限制不阻断编码，只约束范围（见 §22.3）。

---

## 1. 基线与可核验事实

### 1.1 证据标签与基线

| 标签 | 含义 | 本轮使用方式 |
| --- | --- | --- |
| 【代码】 | 直接读到的实现或测试代码 | 逐条给 `路径:行`，作为不变量的唯一依据 |
| 【协议】 | proto 定义或注释 | 与代码冲突时以代码为准，并登记协议缺陷 |
| 【配置】 | 仓库内配置文件 | 只描述仓库可见配置，不代表生产部署 |
| 【文档】 | 仓库内设计/架构文档 | 只作上下文，不作事实 |
| 【假设】 | 未经证据支持的推断 | 必须显式标为假设，并给出验证方式 |
| 【决策】 | 本轮确定的设计选择 | 必须给出理由与替代方案 |

基线：文档基线为 v2 提交 cf7cce9；证据基线为其工作树（`git log --oneline -1` = `cf7cce9 docs(d33): 补齐 revalidating 失败与重试迁移`）。

### 1.2 服务端握手决策（【代码】）

`crates/engine-server/src/ws/session.rs:481-575` 是唯一产生 Welcome 的位置：

1. `epoch = journal.epoch()`（:503）。
2. `snapshot = journal.replay_snapshot(hello.resume_after, &hello.epoch, keep)`（:511）。
3. `unavailable = (snapshot.outcome == Unavailable)`；`first_available_sequence = snapshot.evicted_before + 1`（:562）。
4. `scope_covers = (resume_after == 0) || scope_proves_coverage(granted, hello.resume_scope)`（:535-536）。
5. `history_complete = snapshot.history_complete(resume_after) && scope_covers`（:537）。
6. `resync_required = unavailable || (resume_after != 0 && !history_complete)`（:552）。
7. `resync_required` 为真时：发出 Welcome 后立即 `GoingAway` 并结束会话，**不再发送任何回放帧**（:603-612；注释 :134-136）。

`ReplaySnapshot::history_complete` 的定义（`hub.rs:118-123`）：`Unavailable` 一律 false；否则 `resume_after >= evicted_before`。

`EventJournal::decide` 的分支（`hub.rs:335-380`）：

| 条件 | 结果 | 对 Welcome 的影响 |
| --- | --- | --- |
| `resume_after > 0 && epoch != self.epoch` | `Unavailable { oldest: 0 }` | `resync_required = true`，`history_complete = false`，`first_available` 仍为 `evicted_before + 1`（**与缺口无关**） |
| `resume_after > self.last_sequence` | `Unavailable { oldest: 0 }` | 同上（位置非法，非重放窗口问题） |
| `resume_after == self.last_sequence` | `UpToDate` | 无回放；`history_complete = (resume_after >= evicted_before)` |
| `resume_after == 0`（fresh，`SEQUENCE_CONTROL`） | 从最旧保留帧开始回放 | `resync_required` 恒假；`history_complete = (0 >= evicted_before)`，即只要本进程驱逐过任何帧就是 false |
| `resume_after > 0 && resume_after >= evicted_before`（且 ≤ last） | `Messages` | 回放，`history_complete = true` |
| `resume_after > 0 && resume_after < evicted_before` | `Unavailable { oldest: evicted_before + 1 }` | `resync_required = true`（保留窗口不足） |
| 通道范围不覆盖（`resume_scope` 为空、含未知值、或 `granted ⊄ claimed`） | 回放结果不变 | `scope_covers = false` → `history_complete = false` → `resume_after != 0` 时 `resync_required = true`（即使回放本可成功） |

推论（本版全部设计的前提）：

- 【代码】**`resume_after > 0` 时，服务端接受恢复当且仅当 epoch 相同、位置合法、保留窗口足够、通道范围不扩大**。四项任一不满足都变成 `resync_required = true`，没有「带保留意见地接受」这种结果。
- 【代码】`resume_after == 0` 时 `resync_required` 不可能为真（`unavailable` 假，第二项因 `!= 0` 为假）；Fresh 连接永远被接受，且 `scope_covers` 恒真。
- 【代码】`resume_after == 0` 时 `history_complete` 可能为 false，但那是「本进程曾驱逐帧」的事实，不是客户端缺口。

### 1.3 Welcome 字段：客户端能推出什么、不能推出什么

| 字段 | 来源 | 客户端可推出 | 客户端**不可**推出 |
| --- | --- | --- | --- |
| `epoch` | 进程级序列空间标识（`hub.rs:203`） | 该流来自哪个进程；与上次记录不同即进程已更换 | 不能推出服务端为什么更换（重启/崩溃/部署），也不能推出其他实例的 epoch |
| `resync_required` | :552 | 本次恢复被拒绝，位置与业务状态一律作废 | 不能推出拒绝原因（无字段，见 §22 L1） |
| `history_complete` | :537 | true = 服务端证明本次恢复历史完整；false = **未证明**（可能是驱逐、可能是通道范围、也可能是 Fresh 无意义） | 不能推出缺口的具体区间、不能推出哪个通道缺、不能区分「显式 false」与「未设置」（proto3） |
| `first_available_sequence` | :562 | `resume_after < first_available_sequence - 1` 时存在序列缺口；该值本身可重放 | 不能用于 epoch 冲突/位置非法导致的拒绝（此时 `oldest = 0`，字段无语义） |
| `replayed_from` | 首条回放帧的 sequence，0 表示无回放 | 是否有回放 | 不能推出回放完整性 |
| `channels` | 授予集合（`channels::normalize`） | 本连接实际可收到的通道；与请求集合比较可发现降级 | 不能推出这些通道在服务端是否真有事件（MARKET/ORDERS 为空） |
| `connection_id` | 每次连接生成 | 关联日志 | 不能推出实例身份、不能跨连接去重 |

### 1.4 `ReplayComplete.contains_gap` 恒为 false（【代码】）

`crates/engine-server/src/ws/session.rs:229-240` 构造 `ReplayComplete { through, replayed, contains_gap: false }`，该字段在服务端没有任何置 true 的路径（全仓 grep 仅此一处赋值）。因此：

- 客户端**不得**用 `contains_gap == false` 证明历史完整；
- 也不得用 `contains_gap == true` 作为缺口信号（永假）；
- 唯一可用的完整性信号是 Welcome 的 `history_complete` 与 `first_available_sequence`，且仍受 §1.3 的推导限制。

### 1.5 channels 事实（【代码】+【协议】）

| 通道 | 协议注释 | 服务端授予 | 是否真有事件 | 客户端当前是否订阅 |
| --- | --- | --- | --- | --- |
| SYSTEM | 平台生命周期（start/shutdown/plugin state） | `all_channels()` 包含 | 是：`Lifecycle` 映射到 SYSTEM；且 `channel_of` 的 `_` 分支把所有未枚举事件也投到 SYSTEM（`channels.rs:66-70`） | 是 |
| HEALTH | 平台健康帧 | 包含；空 `subscribe` 时的默认集合 = {HEALTH, SYSTEM} | 是：`Health` 映射（`channels.rs:65`） | 是 |
| LOG | 运行日志 | 包含 | 是：`Log` 映射（`channels.rs:64`） | 是 |
| MARKET | 「M0 defines the shape but emits nothing on it」（`events.proto:37-38`） | 包含（可被授予） | **否**：无发射点；`channel_of` 不会产生 MARKET | 否 |
| ORDERS | 同上（`events.proto:39-40`） | 包含 | **否**：无发射点 | 否 |

补充事实：

- 【代码】`channels::normalize` 丢弃未知值；若结果为空则回落到 `{HEALTH, SYSTEM}`（`channels.rs:44-58`）。所以「请求集合」与「授予集合」可能不同，客户端必须比较而不是假定。
- 【代码】服务端允许在 Welcome 之后用 `Subscribe` 帧增加通道（`session.rs:663-676`），并立即补一帧 Health。
- 【代码】`web/src/hooks/usePlatformConnection.ts:118` 固定订阅 `[Channel.HEALTH, Channel.LOG, Channel.SYSTEM]`；仓库内没有其它订阅点。
- 【代码】`web/src/api/pushChannel.ts:199-200` 的 `grantedChannels` 只在 Welcome 时赋值；`subscribe()`/`unsubscribe()`（:364-385）**不更新它**，下一轮 `Hello.resume_scope` 会少报通道，服务端据此判 `scope_covers = false` 并强制 resync（§2 P-05）。

### 1.6 客户端现状（【代码】）

`web/src/api/pushChannel.ts` 的 Welcome 处理顺序（:481-540）：

1. `restarted = this.epoch !== "" && decoded.epoch !== this.epoch`。
2. 若 `restarted`：清空 `lastSequence`、清空 `grantedChannels`、记录日志、调用 `onResync?.(decoded.epoch)`（:485-495）。
3. 记录 `this.epoch = decoded.epoch`。
4. 若 `decoded.resyncRequired`：`enterResyncRequired(...)` 并 return（:496-505）。
5. 否则 `advanceTo(decoded.sequence)`、`setState("open")`；若 `!historyComplete` 调 `onHistoryIncomplete(...)`（:519-531）。

由此产生的现状问题（全部属于 D-33 的修复对象，不在本轮修改）：

- 【代码】**双事务风险**：epoch 变化时先执行第 2 步（作废位置 + 通知 `onResync`），再执行第 4 步（进入 resync_required 并通知上层重建）。同一个拒绝事件走了两条通知路径。当前 `usePlatformConnection` 没有接 `onResync`（全仓 grep 只有 pushChannel 内部调用与测试），所以该路径暂未接线；但这属于「碰巧不炸」，不是契约。
- 【代码】**自动确认**：`usePlatformConnection.ts:183-200` 在 `resyncPending` 为真时，只要 unary 探测（`getVersion/negotiate/getHealth`）成功就自动 `setResyncRequired(false)` + `resumeConsumption()`，没有人工确认步骤；与 §0.1「人工确认是唯一恢复授权」冲突（§2 P-02）。
- 【代码】**完整性只有布尔**：`onHistoryIncomplete` 只把 `historyIncomplete` 置 true，无清除规则、无区间、无 epoch 归属（:127-136；`App.tsx:138-145`）。
- 【代码】**类型注释与实现不符**：`web/src/models.ts:100-103` 的 `HistoryIncomplete` 注释称 false 意味着「回放被兑现但前面有洞」；实际 Fresh Welcome（`resume_after = 0`）与通道范围不足都会产生 false，前者根本不是客户端缺口。
- 【代码】传输层 9 个 `PushState`（`web/src/models.ts:59-68`）：idle/connecting/recovering/open/reconnecting/resync_required/resyncing/closed/failed。`resync_required` 是唯一出口为 `resumeConsumption()` 的停等态；`maxResyncAttempts` 默认 5，超过进入 `failed`（`pushChannel.ts:678-697`）。
- 【代码】`resumeConsumption()`/`reset()` 都调用 `rebuildFresh()`：清位置、清 `grantedChannels`、新 socket（`pushChannel.ts:323-357`）。这满足「Fresh 连接不得复用被拒位置」的要求。

### 1.7 部署与单实例前提（【配置】+【代码】+【文档】+【假设】）

| 事实 | 证据 | 等级 |
| --- | --- | --- |
| 单个进程绑定两个监听：gRPC-Web `50051`、WebSocket `50052`（path `/ws`） | `crates/engine-server/src/main.rs:49-60`；`config/dev.toml` `[server] port` / `[websocket] port` | 【代码】【配置】 |
| 默认回环地址；TLS 关闭时非回环绑定被 `Config::validate` 拒绝启动 | `config/dev.toml` 的 `[server] host`、`[tls]` 注释 | 【配置】 |
| 仓库内无 Docker/Compose/nginx/k8s/systemd/负载均衡配置 | 根目录清单与 `find`（无匹配文件） | 【代码】 |
| 架构图标注 `quant-engine (Rust, single process)` | `docs/ARCHITECTURE.md:54` | 【文档】 |
| unary 接口只有 GetVersion/Negotiate/GetHealth/Ping/Echo/StreamHealth，响应无 epoch、无实例 ID | `proto/quant/v1/system.proto:101-111` | 【协议】 |
| 生产是否单副本、是否存在反向代理/负载均衡/多实例 | 仓库内无证据 | 【假设】（V-1） |

结论：

- 【决策】把「单实例（同一时刻只有一个进程对同一客户端序列空间负责）」作为 **D-33 的部署前提 V-1**，不是事实。
- 【决策】unary 证据等级 = 弱：`GetVersion/GetHealth/Negotiate` 证明「某个实例在服务、协议兼容、其健康快照可用」，但响应不含 epoch/实例标识，**不能**证明与随后 WS Welcome 属于同一进程，也不能证明 journal 连续。
- 【决策】WS Welcome.epoch 证据等级 = 强（对该流）：它绑定这一条 socket 的序列空间；跨连接的 epoch 比较只能证明「进程是否更换」，不能证明 unary 命中了同一进程。
- 【决策】若 V-1 不成立（多实例/多副本/负载均衡把 unary 与 WS 分派到不同进程），本设计的全部「同一 epoch」推理失效；此时必须阻断实施（§22.3）。

### 1.8 proto 文档与代码不一致（【协议】vs【代码】，登记为 L7）

| 位置 | 协议注释 | 代码事实 | 影响 |
| --- | --- | --- | --- |
| `events.proto:226-231` `first_available_sequence` | 「one past the last evicted frame, or the newest sequence + 1 when nothing has been evicted」 | `evicted_before + 1`；无驱逐时 = **1**，不是 `last + 1`（`hub.rs:246-248`、`session.rs:562`） | 若按注释推导「无驱逐时 = last+1」，会把仍可重放的 1..last 误判为缺口。**以代码为准** |
| `events.proto:232-236` `history_complete` | 「replay honoured resume_after but history before it is no longer fully retained；与 resync 正交」 | 还会因通道范围不足而为 false；Fresh（resume_after=0）也会为 false；且 false 时可能直接伴生 resync_required（此时回放并未被兑现） | 注释会诱导客户端把 false 一律当「已兑现但有洞」，从而误报缺口（§1.6 类型注释即受此影响） |
| `events.proto:173` `contains_gap`（ReplayComplete） | 无注释说明语义 | 服务端恒 false（`session.rs:233`） | 客户端不得依赖（§1.4） |

### 1.9 证据等级总表（本版的不变量只建立在前两行）

| 等级 | 内容 | 可用于 |
| --- | --- | --- |
| 强（协议 + 代码一致） | `resync_required` 的判定式、epoch 冲突必拒、Fresh 必被接受、缺口公式 | 状态机不变量、测试预期 |
| 中（代码单独可证） | `first_available_sequence` 语义、`contains_gap` 恒假、通道授予与映射 | 数据模型、UI 端点 |
| 弱（协议注释或文档） | 「无驱逐时 newest+1」、「history_complete 与 resync 正交」 | 仅作背景，不得写入断言 |
| 无（假设） | 生产单实例、生产单副本、unary 与 WS 同进程 | 只能作为前提 + 阻断条件 |

---

## 2. 当前实现问题清单（逐项证据，均为 D-33 的修复对象）

| 编号 | 问题 | 证据 | 后果 | 修复阶段 |
| --- | --- | --- | --- | --- |
| P-01 | epoch 变化与拒绝走两条通知路径（`onResync` 先清位置，再 `resync_required` 通知重建） | `web/src/api/pushChannel.ts:481-505` | 同一事件可能触发两次恢复动作；当前因 `onResync` 未接线而未暴露，属偶然 | D33-A |
| P-02 | 重建完成由 unary 探测自动确认，无人工确认 | `web/src/hooks/usePlatformConnection.ts:183-200` | 违反「人工确认是唯一恢复授权」；用户未看到提示即恢复消费 | D33-A |
| P-03 | 完整性只有布尔 `historyIncomplete`，无区间、无 epoch、无清除规则 | `usePlatformConnection.ts:127-136`；`App.tsx:138-145` | 缺口永久显示或永不显示，无法表达「已验证」 | D33-B |
| P-04 | `history_complete=false` 被注释与日志解释为「回放已兑现但前面有洞」 | `web/src/models.ts:100-103`；`pushChannel.ts:519-531` | Fresh 与通道范围两种情形被误报为客户端缺口 | D33-B |
| P-05 | `grantedChannels` 不随 `subscribe()/unsubscribe()` 更新 | `pushChannel.ts:199-200`、`:364-385`、`:410` | 会话内加通道后，下次 `resume_scope` 少报 → 服务端判范围扩大 → 强制 resync | D33-C |
| P-06 | 协议不携带拒绝原因，`ResyncRequest.cause` 恒 `unknown` | `web/src/models.ts:80-90`；协议限制 L1 | 无法区分 epoch/驱逐/位置非法/通道范围，UI 只能提示「需重建」 | 保持（§22 L1） |
| P-07 | 客户端引用 `contains_gap` 做日志 | `pushChannel.ts:583-593`；服务端恒 false（`session.rs:233`） | 永远打印「无缺口」，可能误导排障 | D33-B |
| P-08 | 消费门只依赖传输层 `state === "open"`，业务可信状态在 React state 中 | `pushChannel.ts:595-599`；`usePlatformConnection.ts` 用 `setResyncRequired` | 「先迁移再消费」依赖渲染时序，无法同步证明 | D33-A |
| P-09 | unary 证据被当作「重建完成」的充分条件 | `usePlatformConnection.ts:183-200` | unary 不含 epoch/实例标识（§1.7），不能证明进程与 journal 连续 | D33-A |
| P-10 | 无多实例前提校验 | 无代码/配置证据 | 多实例下「同一 epoch」推理失效且不可检测 | V-1（§22） |
| P-11 | proto 文档与代码不一致（`first_available_sequence`、`history_complete`） | §1.8 | 按文档实现会误判缺口 | 登记（L7），不改 proto |
| P-12 | v2 引入的 revalidating 态在服务端语义下不可达 | §1.2 决策表；`hub.rs:342-351` | 制造第二套恢复事务；本版删除 | 已在 v3 修正 |
| P-13 | 授予集合不校验必需通道，缺通道仍按正常消费 | `usePlatformConnection.ts:118` 请求固定集合；无校验代码 | 服务端降级授予时客户端无所察觉 | D33-C |
| P-14 | epoch 变化无用户可见提示（`onResync` 未接线） | 全仓 grep：`onResync` 仅 pushChannel 内部与测试 | 违反「epoch 变化必须显式提示」 | D33-D |

优先级：P-01/P-02/P-08（事务与消费门）> P-03/P-04（完整性语义）> P-05/P-13（通道）> P-14/P-07（提示与诊断）。P-06/P-10/P-11 不在 D-33 实施范围内。

---

## 3. 当前状态机（现状，仅用于说明改动对象）

现状是**两层状态 + 一个布尔**，没有单一权威：

| 层 | 载体 | 取值 | 消费门 |
| --- | --- | --- | --- |
| 传输层 | `PushChannel.state`（`models.ts:59-68`） | idle/connecting/recovering/open/reconnecting/resync_required/resyncing/closed/failed | `state === "open"`（`pushChannel.ts:595-599`） |
| 应用层 | `usePlatformConnection` 的 `resyncRequired` 布尔 | true/false | 仅用于渲染提示，不参与事件门 |
| 完整性 | `historyIncomplete` 布尔 | true/false | 不参与事件门 |

现状流程（epoch 变化 + 有位置）：

    Welcome(epoch 变, resync_required=true)
      → restarted: lastSequence=0, grantedChannels=[], onResync(epoch)   // 未接线
      → enterResyncRequired: state=resync_required, onResynchronisationRequired
      → hook: setResyncRequired(true), 清空 events/frames, refresh()
      → refresh 成功: setResyncRequired(false), resumeConsumption()      // 自动确认
      → rebuildFresh: resume_after=0, scope=[], state=resyncing
      → Fresh Welcome: state=open

问题：`onResync` 与 `resync_required` 是同一事实的两条路径；`resyncRequired` 布尔与 `state` 可能不一致；`refresh()` 成功被当作业务重建完成。

---

## 4. 四个事实必须分开（R1/R3 的结构前提）

| 事实 | 载体 | 谁产生 | 何时失效 | 不得混用的例子 |
| --- | --- | --- | --- | --- |
| 事务事实 | `batch`（RecoveryBatch 序号） | 客户端控制器 | 恢复事务提交或被新事务取代 | 「batch 没变」不等于「位置还有效」 |
| 会话事实 | `streamGen` + 传输层 state + `connectionId` | 客户端传输层 / 服务端 | 每次新 socket | 「state=open」不等于「业务状态可信」 |
| 业务事实 | `gen`（业务重建代次） | 客户端控制器 | 每次确认重建并接受 Fresh Welcome | 「unary 探测成功」不等于「业务重建完成」 |
| 权威事实 | `epoch` + 完整性记录（§10） | 服务端（epoch）/ 客户端（记录） | epoch 变化使旧 epoch 的完整性记录成为历史 | 「服务端 history_complete=true」不覆盖客户端本地已知丢失 |

### 4.1 四个正交问题的回答（任何实现都必须能分别回答）

1. **位置是否仍可用？** 只由服务端 `resync_required` 与 epoch 决定；客户端不得自证。
2. **这条连接是否还是当前连接？** 只由 `streamGen` 与 socket 身份决定。
3. **业务状态是否已按当前 epoch 重建并获授权？** 只由 `gen` + 人工确认决定。
4. **历史是否被证明完整？** 只由完整性记录的四态决定，且服务端声明只能影响「服务端维度」。

### 4.2 epoch 变化与 RESYNC_REQUIRED 的组合语义（P1-1，六场景）

先给结论：**服务端对「有位置且 epoch 不匹配」没有接受分支**（`hub.rs:342-351`），所以客户端不存在「epoch 变了但还能软验证后继续用」的路径；v2 的 revalidating 因此删除。

| 场景 | 客户端输入 | 服务端结果（依据） | 客户端 phase | batch/gen/streamGen | 允许消费 | UI | 证明的不变量 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| S1 epoch 不变，位置可恢复 | `resume_after = last` 或位于保留窗口内，epoch 相同，`resume_scope` 覆盖 | `UpToDate` 或 `Messages`，`resync=false`，`history_complete=true`（`hub.rs:355-380`） | steady | batch 不变 / gen 不变 / streamGen 已 +1（新 socket） | 是 | 正常连接；若 `replayed>0` 提示「已恢复 N 条」 | I-1、I-2 |
| S2 epoch 不变，位置被拒 | 位置 < `evicted_before`，或 `resume_after > last`，或通道范围扩大 | `Unavailable` → `resync=true`（`session.rs:552`） | rebuilding → awaitingConfirmation | **新建 batch：+1** / gen 不变 / streamGen +1 | 否 | 「需重建业务状态」 | I-3、I-5 |
| S3 epoch 变化 + 旧位置（主路径） | `resume_after > 0`，`epoch != server.epoch` | 强制 `Unavailable{oldest:0}` → `resync=true`，`history_complete=false`，`first_available` **无语义**（`hub.rs:342-351`） | rebuilding → awaitingConfirmation（**必须人工确认**） | **新建 batch：+1** / gen 不变 / streamGen +1 | 否 | 「服务端已更换进程，需重建业务状态」+ epoch 提示 | I-3、I-4、I-7 |
| S4 epoch 变化 + Fresh 成功 | 用户在 S3 确认后，`resume_after=0`、`resume_scope=[]`、`epoch` 可空 | 必被接受；`resync=false`；`history_complete` 可能 false（Fresh 驱逐，与本客户端无关）（`hub.rs:363-375`） | freshConnecting → steady | batch 不变（事务提交）/ **gen+1** / streamGen +1 | 确认前否；接受后是 | 「Fresh 连接中」→ 正常 | I-6、I-8、I-9 |
| S4b epoch 变化 + 无位置 | `resume_after = 0`（客户端从未应用过事件，如首连后立即重连且 `lastSequence=0`） | 必被接受；`resync=false`；`history_complete` 可能 false | steady（直接） | batch 不变 / gen 不变 / streamGen +1 | 是 | 「连接已更新（服务端新进程）」提示，不要求确认 | I-4b、I-9 |
| S5 epoch 连续变化 | 同一恢复事务内再次收到 epoch 不同的拒绝（例如用户在 awaiting 重试，或自动重连再次被拒） | 每次都是 `resync=true` | 保持 rebuilding（或 rebuildFailed） | **batch 不变**（同一事务）/ gen 不变 / streamGen 每次 +1 | 否 | 「仍在重建；服务端进程再次变化」 | I-5、I-10 |
| S6 旧 socket 迟到帧 | 旧 socket 在 `streamGen` 失效后仍投递 Welcome/Event | 服务端行为无关；客户端必须丢弃 | 不迁移 | batch/gen 不变 / streamGen 不因旧帧变化 | 否（丢弃） | 不变 | I-2、I-11 |

场景规则（实现必须逐条满足）：

- **R-4.2.1** 禁止假设「epoch 变化 → revalidating」。有位置时服务端必拒（S3），无位置时必接受（S4b）；不存在第三种。
- **R-4.2.2** Fresh Welcome 成功 **只** 证明「新连接建立、协议兼容、通道授予」；它不证明服务端 journal 与旧 epoch 连续，也不证明业务数据完整（`history_complete` 在 Fresh 上不适用）。
- **R-4.2.3** epoch 变化不得绕过人工确认：S3 必然进入 awaitingConfirmation；S4b 不需要确认的唯一理由是「没有任何旧位置或旧业务状态需要授权」。
- **R-4.2.4** 同一拒绝只允许一个恢复事务：Welcome 与随后的 GoingAway 描述同一事实，`batch` 只在事务创建时递增一次（§8）。
- **R-4.2.5** 客户端不得伪造拒绝原因：`cause` 只能 `unknown`；UI 可基于「是否 epoch 变化、`first_available_sequence` 与 `resume_after` 的关系」给**提示性**推断，且必须标注为客户端推断（§14）。

### 4.3 失效顺序（epoch / batch / gen / streamGen）

**唯一合法顺序**：

1. 新 socket 建立 → `streamGen + 1`（旧流立即作废）。
2. Welcome 到达：若 `restarted`（epoch 与已记录不同）→ 旧 epoch 的业务状态与完整性记录转为历史；**此时不改 batch**。
3. 若 `resync_required = true`：若当前 phase 不在恢复事务内（即 steady/rebuilding 之外）→ 创建 RecoveryBatch，`batch + 1`；否则复用当前 batch（`attempt + 1`）。
4. 业务重建提交（Fresh Welcome 被接受且人工确认已发生）→ `gen + 1`。
5. 任何旧 `(batch, gen, streamGen)` 三元组的异步结果，若与当前三元组不完全一致 → 丢弃，不得改写状态。

禁止的顺序（测试必须覆盖）：先 `gen+1` 再确认、`batch` 随每次 Welcome 递增、用 `batch` 代替 `streamGen` 做帧过滤、epoch 变化时重置 `batch` 为 1 以「重新开始」。

---

### 4.4 connectionId 的来源与校验边界（P2）

| 项 | 结论 | 依据 |
| --- | --- | --- |
| 来源 | 服务端在 Welcome 中下发，标识本次会话；客户端只读 | `session.rs` handshake 构造 `Welcome{connection_id}`；`events.proto` Welcome 字段 |
| 用途 | 日志关联、诊断、UI 排障；**不参与**位置可用性、业务完整性、恢复授权的判定 | 本设计不引入基于 connectionId 的状态 |
| 传递 | 记录在传输层连接上下文；不写入 Hello，不作为 `resume_scope`/`epoch` 的替代 | 协议 Hello 无对应字段 |
| 校验 | 客户端不得用 connectionId 判断「是否同一实例」或「epoch 是否连续」；它不是实例标识，协议未定义其跨连接语义 | L3；V-1 |
| 变化 | 每次 Welcome 都可能不同；变化本身不触发迁移，也不清除完整性记录 | I-2、G-3 |


## 5. 目标状态机（RecoveryPhase，八态）

### 5.1 状态定义

RecoveryPhase 是恢复协调器（RecoveryController）的权威状态，不是传输层状态，也不是 React state。它是 `models.ts` 里的纯类型 + reducer，不依赖 React。

| 状态 | 定义 | 进入条件 | 退出 |
| --- | --- | --- | --- |
| idle | 无连接、无恢复上下文 | 初值；用户断开后 | 开始连接且 Welcome 合法 → steady |
| steady | **唯一允许消费的稳态**：当前 epoch 已记录，完整性记录已就绪，传输层 open，`streamGen` 与当前流一致 | 首连 Welcome 合法；恢复被接受（S1）；Fresh Welcome 合法（S4/S4b） | 收到 `resync_required` → rebuilding；用户停止 → stopped；致命 → fatal |
| rebuilding | 已接受重建决定，正在执行事务（清空业务状态 → 收集证据：unary 探测 + 通道校验 + epoch 记录） | `resync_required = true`（Welcome 或 GoingAway） | 证据齐备 → awaitingConfirmation；失败/超时 → rebuildFailed；用户停止 → stopped |
| rebuildFailed | 事务失败，保留失败原因，等待用户重试；**不可消费、不可确认** | 探测失败/超时、通道校验失败 | 用户重试 → rebuilding（同一 batch，attempt+1）；用户停止 → stopped；再次收到拒绝 → rebuilding（同一 batch） |
| awaitingConfirmation | 证据齐备且完整，等待用户显式确认；**不可消费** | rebuilding 成功 | 用户确认 → freshConnecting；用户重试 → rebuilding（同 batch）；epoch 再变 → rebuilding（同 batch，证据作废） |
| freshConnecting | 用户已确认，正以 `resume_after=0`、`resume_scope=[]` 建立 Fresh 连接 | 用户确认 | Fresh Welcome 合法 → steady（gen+1）；致命 → fatal；用户停止 → stopped |
| fatal | 不可自动恢复（协议不兼容、连续拒绝超限、必需通道不可满足） | 上述条件 | 仅用户手动「重新连接」→ idle |
| stopped | 用户主动停止/页面卸载 | 用户停止 | 仅用户手动重连 → idle |

设计说明：

- **为什么没有 revalidating**：服务端对「有位置 + epoch 不匹配」没有接受分支（§1.2），所以「epoch 变化但仍处 steady」在协议上不可达；强行保留一个中间态只会在同一个拒绝上叠加第二套事务。
- **rebuilding 与 rebuildFailed 的区别**：前者事务进行中（不可重试），后者事务已失败（可重试、可看原因）；两者都不可消费。
- **rebuildFailed 与 awaitingConfirmation 的区别**：证据是否齐备。前者缺证据，后者证据齐备只差授权。
- **steady 的消费谓词**不是单一 boolean：`phase === steady && transport === open && streamGen === currentStreamGen && !integrityBlocksConsumption`（见 §6 I-1）。

### 5.2 状态权限矩阵（reducer 逐格实现）

列含义：A 消费事件并计入业务状态；B 普通 Refresh（unary 只读查询）；C Fresh 重连；D 用户确认；E 更新业务状态；F 接受健康流结果；G 重试重建事务。

| 状态 | A 消费 | B 普通Refresh | C Fresh重连 | D 用户确认 | E 更新业务状态 | F 接受健康流 | G 重试重建 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| idle | 否 | 是 | 否 | 否 | 否 | 否 | 否 |
| steady | **是** | 是 | 否 | 否 | **是** | **是** | 否 |
| rebuilding | 否 | 否 | 否 | 否 | 否 | 否 | 否（进行中） |
| rebuildFailed | 否 | 是 | 否 | 否 | 否 | 否 | **是** |
| awaitingConfirmation | 否 | 否 | 否（仅 confirm 后） | **是** | 否 | 否 | 是（同 batch） |
| freshConnecting | 否 | 否 | 否（进行中） | 否 | 否 | 否 | 否 |
| fatal | 否 | 是 | 否 | 否 | 否 | 否 | 否（仅手动重连） |
| stopped | 否 | 否 | 否 | 否 | 否 | 否 | 否 |

实现要求：

- 矩阵由单点判定函数实现（`canConsume(phase)`、`canRefresh(phase)`、`canConfirm(phase, batch, evidenceComplete)`、`canApplyHealth(phase, streamGen)`），禁止在组件或回调里散落条件。
- `rebuilding/awaitingConfirmation` 禁止普通 Refresh：用户确认的必须是当前批次的证据，探测结果不得在两批之间串用。
- `steady` 的 A/E/F 仍要满足传输层 open 与 `streamGen` 一致（§6 I-1）。

### 5.3 状态图

    idle ──Welcome ok──▶ steady
    steady ──resync_required──▶ rebuilding ──evidence ok──▶ awaitingConfirmation
                                  │                              │
                                  └──fail/timeout──▶ rebuildFailed └──confirm──▶ freshConnecting
                                                          │                         │
                                                          └──retry（同 batch）──────┘  Fresh Welcome ok
                                                                                    ▼
                                                                                  steady（gen+1）
    任意态 ──用户停止──▶ stopped      任意态 ──致命──▶ fatal      任意态 ──用户重连──▶ idle

### 5.4 迁移表（事件 → 迁移，完整）

| # | 当前 phase | 事件 | 新 phase | 动作 | 不变量 |
| --- | --- | --- | --- | --- | --- |
| T1 | idle/任何连接态 | Welcome 合法，`resync=false`，epoch 与记录相同 | steady | 记录 epoch、完整性（§10）；`streamGen` 已在 socket 建立时 +1 | I-1 |
| T2 | idle/任何连接态 | Welcome 合法，`resync=false`，epoch 与记录不同，且客户端本次 `resume_after=0` | steady | 记录新 epoch；旧 epoch 完整性转历史；提示「连接已更新」；**不建 batch** | I-4b |
| T3 | steady（或首次连接即被拒） | Welcome/GoingAway 带 `resync_required=true` | rebuilding | **新建 batch +1**；清空业务状态（gen 不变）；开始证据收集 | I-3、I-5 |
| T4 | rebuilding | 再次收到 `resync_required`（同 epoch 或 epoch 再变） | rebuilding | **batch 不变**，`attempt+1`；作废上一轮探测结论；更新 observed epoch | I-5、I-10 |
| T5 | rebuilding | 证据齐备（探测成功、必需通道满足、epoch 已记录） | awaitingConfirmation | 生成确认摘要（batch、epoch、通道、时间） | I-6 |
| T6 | rebuilding | 探测失败/超时/必需通道不可满足 | rebuildFailed | 记录失败原因（可显示），保留 batch | I-6 |
| T7 | rebuildFailed | 用户重试 | rebuilding | 同一 batch，`attempt+1` | I-5 |
| T8 | rebuildFailed | 再次收到 `resync_required` | rebuilding | 同一 batch | I-5 |
| T9 | awaitingConfirmation | 用户确认 | freshConnecting | 记录 `gen` 待提交；发起 Fresh 连接（`resume_after=0`、`resume_scope=[]`） | I-7 |
| T10 | awaitingConfirmation | 用户重试 | rebuilding | 同一 batch | I-5 |
| T11 | freshConnecting | Fresh Welcome 合法 | steady | **`gen+1`**（业务重建提交）；完整性记为「无先前历史」（§10.3） | I-8 |
| T12 | freshConnecting | 致命错误 | fatal | 记录原因 | I-12 |
| T13 | 任意 | 用户停止/页面卸载 | stopped | 断开 socket；不提交任何待定结果 | I-12 |
| T14 | steady | 连续拒绝超过上限（`maxResyncAttempts`） | fatal | 进入 fatal；等待人工重连 | I-12 |
| T15 | 任意 | 旧 `streamGen` 的帧/回调 | 不迁移 | 丢弃并记日志 | I-2、I-11 |

### 5.5 消费谓词（唯一实现）

    canConsume = phase === "steady"
              && transportState === "open"
              && event.streamGen === controller.currentStreamGen
              && integrityBlocksConsumption === false

其中 `integrityBlocksConsumption` 只在「服务端未证明完整且本次恢复基于非零位置」时为真；本版在 steady 中可出现的非完整情形只有 Fresh 驱逐（不适用于客户端，§10.3），因此稳态下该值为假。若未来出现新的非完整来源，必须先在 §10 登记再实现。

### 5.6 用户停止、断开与取消重建

- 不提供「取消重建」按钮（产品决策）。用户在 rebuilding/awaitingConfirmation 期间只能「断开连接」（→ stopped）或「重试」（rebuildFailed/awaitingConfirmation 可用）。
- 断开后：不保留待确认证据；恢复连接即从 idle 重新开始（新一轮 Welcome 判定）。
- 页面卸载等同停止：所有未提交的 batch/gen 结果作废。

---

## 6. 不变量（实现与测试的唯一判据）

| 编号 | 不变量 | 违反时的可见症状 |
| --- | --- | --- |
| I-1 | 消费谓词唯一：`phase===steady && transport===open && streamGen===current && !integrityBlocks` | 渲染时序窗口内应用旧事件 |
| I-2 | 所有帧与异步结果按 `streamGen` 过滤；旧流帧直接丢弃 | 旧 socket 迟到帧改写新状态 |
| I-3 | 「位置不可用」只能由服务端 `resync_required` 断言，客户端不得自行判定 | 客户端误判导致漏恢复或幻觉恢复 |
| I-4 | epoch 变化 + 有位置 ⇒ 必被拒；epoch 变化 + 无位置（`resume_after=0`）⇒ 必接受且不要求确认 | 把 S3 当 S4b 绕过授权 |
| I-5 | `batch` 只在**创建恢复事务**时 +1；事务内重复拒绝、重试、epoch 再变都不递增；旧 batch 结果永不提交 | 计数器重置复活旧事务 |
| I-6 | 确认前证据必须齐备且属于当前 batch（epoch、通道、探测结果三者绑定 batch） | 旧证据用于新批次 |
| I-7 | 人工确认是唯一恢复授权；unary 成功、健康流、超时、重连都不得代替 | 用户未看到提示即恢复 |
| I-8 | `gen` 只在「人工确认后的 Fresh Welcome 被接受」这一临界区内 +1 | 重建未完成即标记完成 |
| I-9 | Fresh 成功不证明历史连续；Fresh Welcome 的 `history_complete` 不得清除客户端 `local_gap` | 缺口被服务端一句话洗掉 |
| I-10 | epoch 连续变化不得复活旧事务、不得重置任何代次计数器 | 每次变化都「重新开始」 |
| I-11 | 迟到帧/迟到回调不得改写 `phase`、`batch`、`gen`、完整性记录 | 状态被历史事件污染 |
| I-12 | 停止（stopped）或致命（fatal）后，不提交任何待定结果；fatal 只能人工重连 | 断线后仍自动恢复 |

不变量优先级：I-7 与 I-5 为硬约束（违反即视为设计失败，不是实现 bug）。

---

## 7. 确认契约（人工确认是唯一恢复授权）

### 7.1 唯一入口

    confirmRebuild(batch: number): boolean

前置谓词（全部满足才生效，否则返回 false 并记日志）：

1. `phase === "awaitingConfirmation"`；
2. `batch === controller.currentBatch`；
3. 证据齐备：epoch 已记录、必需通道已满足、探测结果属于该 batch；
4. 当前传输层没有未处理的重连定时器（避免确认与自动重连竞争）。

### 7.2 确认后的动作（同步顺序，不可插队）

1. 立即置 `phase = freshConnecting`（先于任何 I/O）；
2. 构造 Fresh 请求：`resume_after = 0`、`resume_scope = []`、`epoch = ""`；
3. 关闭旧 socket（若仍开）；
4. 新 socket → Hello → 等待 Welcome；
5. 接受时提交 `gen+1`（§12）。

`epoch` 必须留空：协议里它是「位置的一部分」（`events.proto` Hello 注释），Fresh 请求带 epoch 会让服务端把请求当成「有位置」，与「全新会话」语义冲突。

### 7.3 禁止的自动确认（逐项写明，防止实现回退）

| 信号 | 为什么不能当授权 |
| --- | --- |
| unary 探测成功（GetVersion/GetHealth） | 不含 epoch、不含实例标识、不证明 journal 连续（§1.7） |
| 健康流恢复正常 | 服务端自述，可能是另一实例 |
| 等待超时 | 时间不是证据 |
| 自动重连成功 | 只证明连接可用于新会话，不证明用户已知情 |
| `resume_after=0` 的 Welcome 被接受 | 那是确认**之后**的结果，不是授权 |

### 7.4 失败模式

| 情形 | 处理 |
| --- | --- |
| 确认后 Fresh 连接失败/超时 | → rebuildFailed，同一 batch，可重试 |
| 确认后 Fresh Welcome 仍带 `resync_required` | 不应发生（Fresh 必被接受，`hub.rs:363-375`）；若发生视为协议违例 → fatal |
| 确认前 epoch 再变 | 证据作废 → rebuilding（同 batch） |
| 重复调用 confirm | 幂等：第二次因 phase 已不是 awaitingConfirmation 返回 false |
| 确认后用户断开 | → stopped；不提交 gen |

---

## 8. 四个代次的定义与 batch 规则（P1-4，全文唯一版本）

### 8.1 定义

| 代次 | 含义 | 何时递增 | 何时失效 | 用途 |
| --- | --- | --- | --- | --- |
| `epoch` | 服务端 journal 世代（UUID） | 由服务端决定，客户端只记录 | 新的 epoch 被记录 | 判定位置可否恢复、绑定完整性记录 |
| `batch` | 恢复事务序号 | **仅在创建 RecoveryBatch 时** | 事务提交、或被新事务取代 | 绑定证据与确认；过滤旧事务的回调 |
| `gen` | 业务重建代次 | 人工确认后 Fresh Welcome 被接受时 | 下一次重建提交 | 标记业务状态版本；UI 与派生缓存据此失效 |
| `streamGen` | 连接流代次 | 每次新 socket 建立 | 下一条 socket | 过滤帧与异步回调 |

四者互不代用：`batch` 不随 Welcome 递增；`gen` 不随连接递增；`streamGen` 不随事务递增。

### 8.2 batch 规则（覆盖并修正 v2 的 §8/T2/E-01/E-05 矛盾）

- **B-1** 每次**创建** RecoveryBatch（从「事务外」进入 rebuilding）时 `batch += 1`，从 1 开始；不得重置为 0 再「复活」旧值。
- **B-2** 同一 batch 内重复收到 `resync_required`（同 epoch 或 epoch 再变）⇒ **batch 不变**，`attempt += 1`，证据作废重收（对应 v2 的 E-05「连续变化每次 batch++」：**修正为不递增**）。
- **B-3** 首次由 steady 进入 rebuilding（T3）⇒ 新建 batch（对应 v2 T2「首次 epoch 变化未明确」：**明确为新建**）。
- **B-4** rebuildFailed → 重试（T7）⇒ 同一 batch，`attempt += 1`（对应 v2 E-01「batch 不变」：**明确为同 batch 的重试，不是新事务**）。
- **B-5** awaitingConfirmation → 用户重试（T10）⇒ 同一 batch。
- **B-6** 新 epoch 使旧 batch **失效**：旧 batch 的待定证据与回调一律丢弃（`batch !== currentBatch` 即拒），但**不**递增 batch，也**不**新建 batch——是否新建由「是否从事务外进入」决定（B-1/B-3）。
- **B-7** 旧 batch 永不提交结果：任何携带 `batch < currentBatch` 的确认/提交/回调都被丢弃并记日志。
- **B-8** 事务提交（Fresh Welcome 接受完成 gen+1）后，`batch` 保持在当前值（不清零），供审计与 UI 显示；下一次事务继续 +1。

### 8.3 v2 重试语义的澄清（revalidating 已删除）

v2 的 revalidating 态附带「手动重试、复用原 batch、fencing 旧结果」三件事。v3 用 `rebuildFailed` 承载：

| v2 表述 | v3 归属 | 规则 |
| --- | --- | --- |
| revalidating 允许手动重试 | rebuildFailed / awaitingConfirmation 允许重试 | B-4/B-5，同 batch |
| 复用原 batch 还是新建 | 复用原 batch | B-4/B-5 |
| 旧结果如何 fencing | `(batch, streamGen)` 双键校验 | I-2/I-6/B-7 |
| T3c「revalidating 失败后重试」 | rebuildFailed 重试（T7） | 语义等价，编号保留在测试矩阵（§16） |

因此**不存在**「同一拒绝既触发 revalidating 又触发 rebuilding」的双事务路径（P1-1 的 R-4.2.4）。

---

## 9. 逻辑隔离与物理取消（R2 的概念澄清）

两个动作必须分开命名，不得互相替代：

| 动作 | 含义 | 影响消费 | 影响 socket | 旧流结果 |
| --- | --- | --- | --- | --- |
| 逻辑隔离（isolation） | 客户端停止应用：不消费、不推进 sequence、不更新业务状态、不接受健康流结果 | 立即停止 | 不改 | 丢弃（按 streamGen/batch） |
| 物理取消（cancellation） | socket 关闭：客户端主动断开、服务端 GoingAway、网络失败 | 由隔离保证 | 关闭 | 丢弃并记日志 |

规则：

- 客户端**不能**取消服务端的拒绝；它只能隔离本地应用并（在需要时）关闭自己的连接（`hub.rs` 的拒绝是服务端状态机决定，不是可撤销请求）。
- 进入 rebuilding 时**只做逻辑隔离**；物理断开由服务端 `GoingAway` 或客户端主动断开完成，二者都必须先满足逻辑隔离。
- 用户确认后的 Fresh 连接**必须**先物理取消旧 socket（或确认其已关闭），再建新 socket；否则旧 socket 的迟到 Welcome 可能被误认为新流（`streamGen` 只能过滤已知旧流）。
- 进入 stopped/fatal 时：逻辑隔离 + 物理取消，且不提交任何待定结果（I-12）。

---

## 10. 完整性记录（P1-2：`history_complete` 的 proto3 语义）

### 10.1 事实基础

- `Welcome.history_complete` 是 **proto3 `bool`**（`events.proto:236`），没有字段存在性信息：显式 `false` 与未设置解码后都是 `false`。
- 服务端算法（`session.rs:537`）：`history_complete = snapshot.history_complete(resume_after) && scope_covers`；`hub.rs:118-123`：`Unavailable` ⇒ false，否则 `resume_after >= evicted_before`。
- 结论：`false` 的**唯一可靠含义**是「服务端没有证明历史完整」；它**不能**推出「缺口存在」，更不能推出「缺口区间」。
- `events.proto:234-236` 的注释只描述了「回放被接受但窗口前有洞」一种成因；代码还在 `Unavailable` 与 `scope` 未覆盖时置 false（`session.rs:537`、`hub.rs:118-123`）。注释比代码窄，客户端必须以代码语义为准（L7）。

### 10.2 四态（替代单一布尔）

| 状态 | 含义 | 能否推出缺口区间 | 能否消费 |
| --- | --- | --- | --- |
| `unproven` | 服务端未证明完整（`history_complete=false` 或字段缺失语义） | 否 | 依赖路径：一旦进入恢复事务则不可消费；稳态下本版只可能由 Fresh 驱逐产生（见 10.3） |
| `local_gap` | 客户端**已知**丢失：`resume_after+1 < first_available_sequence` 且服务端拒绝（`Unavailable`） | 是，区间 `[resume_after+1, first_available_sequence)` | 否，直到重建完成 |
| `epoch_unverified` | 当前 epoch 尚未验证（epoch 刚变，新的完整性尚未建立） | 否 | 否（重建流程中） |
| `verified` | 已验证完整：同一 epoch 下 `history_complete=true` **且** `scope` 覆盖 **且** 客户端无 `local_gap` | 不适用（无缺口） | 是 |

### 10.3 规则（逐条对应 P1-2 的禁止项）

- **G-1** 禁止同时声称「`false` = 明确缺口」与「字段缺失 = 不改变记录」；本版唯一解释是「未证明」。
- **G-2** 禁止由 `false` 推出精确缺口区间；唯一允许的区间来源是「服务端拒绝 + 客户端知道自己请求的 `resume_after`」的组合（`local_gap`）。
- **G-3** 普通 Refresh（unary）、Fresh Welcome、稳态重连**都不得**清除 `local_gap`；清除只允许发生在「重建事务提交且新 epoch 的业务状态被授权」之后（此时旧缺口转入历史）。
- **G-4** `local_gap` 不得被服务端任何声明清除：服务端只能说「从现在起我能重放」，不能说「你之前丢的不算丢」。
- **G-5** epoch 变化时，旧 epoch 的记录转入历史（保留供审计与 UI 显示），新 epoch 记为 `epoch_unverified`，直到重建提交后才成为 `verified`（Fresh 后为 `非适用/verified`，视是否有先前历史）。
- **G-6** `verified` 必须绑定 `epoch`；跨 epoch 复用 `verified` 视为 bug。
- **G-7** Fresh Welcome 的 `history_complete` 只描述「Fresh 之后服务端还能重放什么」，与客户端此前是否缺失无关；UI 不得据此隐藏历史缺口提示。

### 10.4 数据形状（`models.ts` 纯类型）

    type IntegrityState = "unproven" | "local_gap" | "epoch_unverified" | "verified";

    interface IntegrityRecord {
      epoch: string;                 // 所属 epoch，跨 epoch 不得复用
      state: IntegrityState;
      serverComplete: boolean | null; // 只能来自 Welcome.history_complete；null = 无该信息
      firstAvailable: number | null;  // Welcome.first_available_sequence
      resumeAfterUsed: number | null; // 本次判定使用的请求位置
      localGap: { from: number; to: number } | null; // 半开区间（§11）
      recordedAt: number;             // 逻辑时钟/时间戳，仅诊断
    }

### 10.5 通道契约（P1-3：必需 / 可选 / 未启用 / 扩展）

| 类别 | 通道 | 依据 | 缺失时行为 |
| --- | --- | --- | --- |
| 当前生产必需 | `SYSTEM`、`HEALTH` | 服务端 `default_channels()`（`channels.rs:17-23`）；客户端固定请求（`usePlatformConnection.ts:118`）；Lifecycle/Health 事件映射（`channels.rs:63-70`） | **会话不可用**：视为必需通道未满足 → fatal（不自动恢复） |
| 当前生产可选 | `LOG` | 客户端固定请求；服务端可授予；仅诊断用途 | **degraded**：允许消费，但标记「诊断数据不完整」；不得因缺 LOG 阻断交易类界面 |
| 协议已定义未启用 | `MARKET`、`ORDERS` | `events.proto:29-47` 枚举存在；服务端 `all_channels()` 可见但**无生产者**（`channels.rs` 仅映射 Log/Health/Lifecycle/其余→System） | 缺失**不算**降级；不得把未来目标写成当前必需 |
| 未来扩展 | 未知新通道 | 无 | 客户端忽略未知授予，不因未知通道失败 |

规则：

- **C-1** 判定依据只能是 `Welcome.channels`（授予集合）与客户端请求集合的比较；**不得**虚构通道协商 API（协议无此能力）。
- **C-2** 重建前预检**能证明**：进程可达、版本兼容（unary）；**不能证明**通道授予。通道结论必须等 Fresh Welcome。
- **C-3** 授予集合 ⊂ 请求集合：缺必需 ⇒ fatal；只缺可选 ⇒ steady + `degraded=true`。
- **C-4** `degraded` 允许消费，但必须在 UI 标记（§14 文案 6），并且不得把缺失通道的数据当作完整（例如无 LOG 不显示日志视图，而不是显示空日志）。
- **C-5** 授予集合 ⊃ 请求集合（服务端多给）：客户端只使用请求集合内的通道，多给的记日志，不改变请求集合。
- **C-6** 会话内 `subscribe()` 后，`grantedChannels` 必须同步更新（修复 P-05）；`resume_scope` 取「实际已授予」而非「初始请求」。

---

## 11. 历史缺口的数据模型与边界（P1-6）

### 11.1 三个数的含义

| 字段 | 含义 | 端点语义 |
| --- | --- | --- |
| `resume_after` | 客户端**已应用**的最后一个 sequence | 该值本身已应用，不属于缺口 |
| `first_available_sequence` | 服务端**仍可重放**的最低 sequence（`hub.rs:246-248`：`evicted_before+1`） | **包含**：100 表示 100 可用 |
| `through`（`ReplayComplete`） | 本次回放的最后一条 sequence | **包含** |

### 11.2 统一为半开区间

    缺口 = [resume_after + 1, first_available_sequence)      // 左闭右开
    空 ⇔ resume_after + 1 >= first_available_sequence

UI 展示时转换为闭区间 `[from, to-1]`，存储与比较一律用半开。

### 11.3 边界例（`first_available_sequence` = 服务端可重放的最低 sequence）

| `first_available_sequence` | `resume_after` | 服务端结果 | 是否有缺口 | 缺口区间（半开） |
| --- | --- | --- | --- | --- |
| 1 | 0 | 接受（`0 >= evicted_before=0`） | 否 | — |
| 1 | 5 | 接受（`5 >= 0`） | 否 | — |
| 100 | 99 | 接受（`99 >= 99`） | 否 | — |
| 100 | 100 | 接受（`100 >= 99`） | 否 | — |
| 100 | 101 | 接受（`101 >= 99`，且 `101 <= newest` 时有效） | 否（客户端声称已应用 101，100 的缺失不属于「服务端可重放范围」问题） | — |
| 100 | 98 | 拒绝（`98 < 99`） | 是 | `[99, 100)` = {99} |
| 100 | 0 | 接受（Fresh 语义，`resume_after=0` 走 fresh 回放） | 否（这是全新会话，不是缺口） | — |

### 11.4 规则

- **H-1** 不得把仍可重放的 sequence（`first_available_sequence` 本身）计入缺口。
- **H-2** `resume_after = 0` 不是缺口，是「全新会话」；UI 不得显示缺口提示。
- **H-3** `resume_after > newest` 是非法位置（`Unavailable{0}`），不是缺口；客户端必须视为「位置无效 → 重建」。
- **H-4** `local_gap` 只在「服务端拒绝 + 客户端知道自己请求的 `resume_after` 与 `first_available_sequence`」时建立；单凭 `history_complete=false` 不建立（G-2）。
- **H-5** 缺口区间一经记录，只能被「重建提交」转为历史，不能被后续 Welcome 覆盖或缩短（G-3/G-4）。
- **H-6** UI 显示端点时使用闭区间，并在文案中说明「含端点」。

---

## 12. Fresh 连接的原子时序（P1-1 的「不得同一事件两套事务」落地）

    T0  用户确认（同步）：phase=freshConnecting；记录 (batch, 目标 gen+1)；消费谓词立刻为假
    T1  物理取消旧 socket（若仍开）；此后旧 streamGen 的帧一律丢弃
    T2  新 socket；Hello{resume_after=0, resume_scope=[], epoch=""}
    T3  收到 Welcome：先校验 streamGen 与呈现的 phase 仍是 freshConnecting
    T4  校验通道：缺必需 ⇒ fatal；缺可选 ⇒ degraded 标记
    T5  单一临界区提交：gen+1、写完整性记录（Fresh 后无先前历史 ⇒ verified 或 unproven，见 G-7）、batch 归档、transport=open
    T6  之后才允许消费；首条 Event 必须 streamGen 匹配

禁止：

- 在 T5 之前把 transport 置 open。现状 `pushChannel.ts:503-504` 先 `advanceTo(sequence)` 再 `setState("open")`，两者都不是业务重建提交，且不在同一临界区；v3 要求 `gen+1` 与 open 在同一临界区完成，顺序为「先提交业务状态，再开消费门」。
- 在 T0~T3 之间接受任何 Event、健康流结果或 unary 结果作为「已恢复」证据。
- 在 T1 之前发起新 socket（旧流迟到帧无法与新流区分）。
- 把 Fresh Welcome 的 `history_complete` 写入新 epoch 的 `local_gap`（G-7）。

---

### 12.1 single-flight 与 generation fencing（并发刷新）

并发来源：自动重建（rebuilding 的探测）与用户点击「刷新/重试」可能同时发生；旧请求可能晚于新请求返回。

| 规则 | 内容 |
| --- | --- |
| SF-1 | 同一 `(batch)` 内最多一个进行中的探测 Promise；重复触发复用同一 Promise（single-flight） |
| SF-2 | 任何探测结果在落盘前必须校验 `(batch, streamGen)` 与当前值一致；不一致直接丢弃（generation fencing） |
| SF-3 | 用户重试（T7/T10）不改 batch，但**必须**递增 `attempt` 并作废上一轮 Promise 的结果（旧 attempt 结果不得写入） |
| SF-4 | 重建期间再次收到 `resync_required`（T4）→ 作废进行中 Promise（标记 stale），`attempt+1`，batch 不变 |
| SF-5 | 确认（T9）时若仍有未完成探测：允许确认（证据须已齐备），但确认后到达的探测结果一律丢弃 |
| SF-6 | 禁止用「最后写入者获胜」；只有与当前 `(batch, streamGen, attempt)` 全匹配的结果可写 |


## 13. 失败路径（F 系列，逐条给处理与安全边界）

| 编号 | 失败 | 检测点 | 处理 | 安全边界 |
| --- | --- | --- | --- | --- |
| F-01 | 重建探测超时（`probeTimeoutMs`，默认 10000） | rebuilding 计时器 | → rebuildFailed，原因 `probe_timeout` | 保持隔离；不自动确认 |
| F-02 | unary 探测返回错误 | `GetVersion`/`GetHealth` 失败 | → rebuildFailed，原因 `probe_failed` | 不因 HTTP 200 之外的任何结果推进 |
| F-03 | 部分证据成功、部分失败 | 逐项记录（版本/健康/通道/epoch） | → rebuildFailed，保留已完成项摘要 | 证据不完整不得进 awaitingConfirmation |
| F-04 | Fresh 连接失败 | freshConnecting | → rebuildFailed，同 batch，可重试 | 不恢复旧事件流 |
| F-05 | Fresh Welcome 仍带 `resync_required` | freshConnecting | → fatal（协议违例，`hub.rs:363-375` 表明不应发生） | 不循环重试 |
| F-06 | 连续拒绝超过 `maxResyncAttempts`（生产默认 5） | rebuilding 次数 | → fatal | 只能人工重连 |
| F-07 | 必需通道缺失 | Welcome 校验 | → fatal | 会话不可用，不降级交易 |
| F-08 | 可选通道缺失 | Welcome 校验 | steady + `degraded=true` | 允许消费；UI 标记 |
| F-09 | epoch 在 awaitingConfirmation 再变 | Welcome/GoingAway | → rebuilding（同 batch），证据作废 | 旧证据不得用于新批次 |
| F-10 | 用户确认时 Fresh 请求构造失败 | confirm 预处理 | 保持 awaitingConfirmation，提示重试 | 不消耗 batch |
| F-11 | 页面卸载/用户停止 | 生命周期 | → stopped；断开 socket；丢弃待定结果 | 不提交 gen/batch |
| F-12 | 旧 socket 迟到帧/迟到探测结果 | 回调入口 | 丢弃并记日志（`streamGen`/`batch` 不匹配） | 不改写任何状态 |

---

## 14. UI 文案与状态映射（六种必选 + 一个扩展徽标）

| # | 文案 | 对应 phase/条件 | 必须显示的信息 | 禁止的表述 |
| --- | --- | --- | --- | --- |
| 1 | 「正在重新验证连接」 | rebuilding（证据收集阶段） | 进度与当前步骤（版本/健康/通道） | 「已恢复」「可继续」 |
| 2 | 「服务端已更换进程，需重建业务状态」 | 进入 rebuilding 且 `epochChanged` | 旧 epoch→新 epoch（可截断显示）；影响范围 | 「数据丢失」「已丢失 N 条」 |
| 3 | 「重建完成，等待你的确认」 | awaitingConfirmation | 重建摘要（§7.1 证据）、batch 编号 | 「自动恢复中」 |
| 4 | 「正在建立新连接（Fresh）」 | freshConnecting | 说明不可消费 | 「连接已恢复」 |
| 5 | 「历史完整性未获证明」 | IntegrityRecord.state===`unproven`（同一 epoch） | 服务端未给出完整证明；不猜测条数 | 「缺失 N 条」「数据损坏」 |
| 6 | 「本地已知缺口：第 X–Y 条」 | `local_gap`（闭区间展示，半开存储） | 端点、来源（服务端拒绝）、重建后可恢复的说明 | 「服务端已确认丢失」 |
| 扩展 | 「诊断数据不完整」徽标 | `degraded===true`（缺 LOG 等可选通道） | 缺哪个通道 | 把缺失通道显示为空列表 |

文案规则：

- 六种文案**不得合并**：`unproven` 与 `local_gap` 语义不同（§10），`rebuilding` 与 `awaitingConfirmation` 权限不同。
- 文案 2 只有在 `epochChanged===true` 时出现；S2（同 epoch 被拒）显示文案 1/3，不显示「更换进程」。
- 所有涉及条数的文案必须来自 `IntegrityRecord.localGap`，禁止由 `history_complete=false` 计算。
- 文案 5/6 在 steady 下也可能长期存在（G-3/G-4：不得被 Fresh 或 Refresh 清除）。

---

## 15. C-18 修正方案（当前测试为伪覆盖）

### 15.1 伪覆盖的证据与原因

`web/src/api/pushChannel.test.ts:671-684` 在 `refuse()`（进入 resync_required）之后，向**已 detach 的同一个 socket** 推送 Welcome 帧。`frames` 分发在 socket 已 detach 后不会把帧交给通道，因此该测试实际只验证了「detach 后没有回调」这一平凡事实，**没有**验证「拒绝后不得消费、不得推进 sequence、不得进入 open」的目标语义。

### 15.2 修正后的测试（D33-D 实施）

| 项 | 要求 |
| --- | --- |
| 前置 | 通道处于 open 且已消费若干事件（`lastSequence = N`）；使用 `testing.ts` 的假传输，**保持 socket attached** |
| 操作 | 投递 `Welcome{resync_required=true}`；**不 detach**；随后继续投递一条 `Event` 与一条 `Welcome{resync_required=false}` |
| 观察 | `phase` 仍为 rebuilding；`onEvent` 调用次数 = 0；`lastSequence` 仍为 N；transport 不得变 open；`onResynchronisationRequired` 恰好 1 次 |
| 断言 | 上述四项全部满足才算通过；只断言「无异常」不算 |
| 反证 | 把消费门临时改成 `state==="open"` 时应失败（证明测试真的在验证门） |

### 15.3 与 C-26 的关系

C-26（上层未清旧状态时不得假装连续）需要真实 hook + DOM 环境，D-33 之前无法执行。v3 将其拆为两条可执行测试：E-07（Welcome 与首条 Event 的提交时序）与 H-03（服务端声明不能清 `local_gap`），在 D33-A 引入 `happy-dom` 后于 hook 层执行；在此之前**不得声称已验证**。

---

## 16. 测试矩阵（30 条，覆盖任务 §7 的 17 类场景）

字段缩写：「代次」= epoch/batch/gen/streamGen 的预期变化；「消费」= 是否允许事件进入业务状态；「seq」= 是否允许推进 sequence；「通知」= 是否通知上层（hook 回调）。

| ID | 前置状态 | 输入事件 | phase 预期 | 代次预期 | 消费 | seq | 通知 | UI | 不变量 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E-01 | steady（epoch=E1, batch=0） | Welcome{resync=true, 同 epoch} | rebuilding→awaiting | batch=1, gen=0, streamGen+1 | 否 | 否 | 否→是（重建提示） | 文案 1 | I-3、I-5 |
| E-02 | steady（epoch=E1, last=N） | Welcome{resync=true, epoch=E2}（S3） | rebuilding | batch=1, gen=0, streamGen+1 | 否 | 否 | 是（需重建） | 文案 2 | I-4、I-7 |
| E-03 | awaiting（batch=1） | 用户 confirm → Fresh Welcome ok | fresh→steady | batch=1, **gen=1**, streamGen+1 | 确认后是 | 是（从 0 起） | 是 | 文案 4→正常 | I-7、I-8 |
| E-04 | steady（epoch=E1, last=0） | Welcome{resync=false, epoch=E2}（S4b） | steady（不变） | batch=0, gen=0, streamGen+1 | 是 | 是 | 是（连接已更新） | 提示（非文案 2 的阻断式） | I-4b |
| E-05 | rebuilding（batch=1, epoch=E2） | 再次 Welcome{resync=true, epoch=E3} | rebuilding | **batch=1**, attempt+1 | 否 | 否 | 是 | 文案 2 | I-5、I-10 |
| E-06 | steady（streamGen=5） | 旧 socket(streamGen=4) 迟到 Welcome | 不迁移 | batch/gen 不变, streamGen=5 | 否 | 否 | 否（丢弃） | 不变 | I-2、I-11 |
| E-07 | freshConnecting（batch=1, gen=0） | Fresh Welcome 与首条 Event 同批到达 | 提交前不得 open | gen+1 与 open 同临界区 | 提交前否、提交后是 | 提交后是 | 是 | 文案 4→正常 | I-8、I-1 |
| H-01 | steady，曾请求 last=N，被拒，`history_complete=false` | 拒绝后的 Welcome | rebuilding | batch=1 | 否 | 否 | 是 | 文案 1/2 | G-2 |
| H-02 | freshConnecting，`history_complete=false` | Fresh Welcome ok | steady | gen+1 | 是 | 是 | 是 | **不显示**文案 5/6（Fresh 驱逐与客户端无关） | G-7 |
| H-03 | `local_gap=[99,100)` 已记录 | 后续 Welcome `history_complete=true` | 不迁移 | 记录不变 | 否（事务内） | 否 | 是（仍提示） | 文案 6 仍显示 | G-3、G-4 |
| C-01 | 请求 {S,H,L}，授予 {S,H,L} | Welcome ok | steady | — | 是 | 是 | 是（degraded=false） | 无徽标 | C-1 |
| C-02 | 请求 {S,H,L}，授予 {S,H} | Welcome ok | steady | — | 是 | 是 | 是（degraded=true） | 扩展徽标 | C-3、C-4 |
| C-03 | 请求 {S,H}，授予 {L} | Welcome ok | fatal | — | 否 | 否 | 是 | 会话不可用 | C-3 |
| C-04 | 会话内 `subscribe(LOG)` | Subscribe ok | steady | — | 是 | 是 | 是 | — | C-6（P-05） |
| C-05 | 授予 {S,H,L,M}（多给 M） | Welcome ok | steady | — | 是 | 是 | 是 | 无变化（记日志） | C-5 |
| D-01 | 部署前提未验证（多实例） | 两次 Welcome epoch 不同 | 按 E-05 处理 | batch 不变 | 否 | 否 | 是 | 阻断提示（V-1） | I-10、V-1 |
| B-01 | steady（batch=0） | 首次 resync | rebuilding | **batch=1** | 否 | 否 | 是 | 文案 1 | B-1、B-3 |
| B-02 | rebuilding（batch=1） | 同事务重复 resync | rebuilding | batch=1, attempt=2 | 否 | 否 | 是 | 文案 1 | B-2 |
| B-03 | 事务提交完成（batch=1） | 新的 resync | rebuilding | **batch=2** | 否 | 否 | 是 | 文案 1 | B-1 |
| B-04 | rebuildFailed（batch=1） | 用户重试 | rebuilding | batch=1, attempt+1 | 否 | 否 | 是 | 文案 1 | B-4 |
| B-05 | awaiting（batch=1, gen=0） | 用户 confirm（Fresh 未到） | freshConnecting | batch=1, **gen 仍 0** | 否 | 否 | 是 | 文案 4 | I-8 |
| B-06 | rebuildFailed（由 T3c 重试路径进入） | 再次 retry 且成功 | awaiting | batch 不变 | 否 | 否 | 是 | 文案 3 | B-4、B-6 |
| S-01 | steady（streamGen=7） | streamGen=6 的迟到 Event | 不迁移 | — | 否（丢弃） | 否 | 否 | 不变 | I-2 |
| S-02 | rebuilding（batch=2） | batch=1 的迟到探测结果 | 不迁移 | batch 仍 2 | 否 | 否 | 否（丢弃） | 不变 | I-6、B-7 |
| G-01 | first_available=1 | resume_after=0 | steady | — | 是 | 是 | 是 | 无缺口提示 | H-1、H-2 |
| G-02 | first_available=100 | resume_after=99 | steady | — | 是 | 是 | 是 | 无缺口提示 | H-1 |
| G-03 | first_available=100 | resume_after=98 → 被拒 | rebuilding | batch=1 | 否 | 否 | 是 | 文案 6「99–99」 | G-2、H-4、H-6 |
| G-04 | first_available=100, newest=150 | resume_after=100 / 101 | steady | — | 是 | 是 | 是 | 无缺口 | H-1、H-3 |
| G-05 | `resume_after=0`（首连） | Welcome 带 `history_complete=false` | steady | — | 是 | 是 | 是 | **不显示**缺口 | H-2、G-7 |
| G-06 | `local_gap=[99,100)` 已记录 | 重建提交后 | steady | gen+1 | 是 | 是 | 是 | 文案 6 转为历史记录 | H-5 |

覆盖对照：任务 §7 的 17 类场景分别由 E-01/E-02、E-03、E-05、E-06、E-07、H-01/H-02、H-03、C-01/C-04/C-05、C-02、C-03、D-01、B-01..B-03、B-04/B-06、B-05、S-01/S-02、G-01..G-04、G-05/G-06 覆盖，无遗漏。

---

## 17. C-20 测试映射（普通断线重连）

| 项 | 内容 |
| --- | --- |
| C-20 预期 | 普通断线后自动恢复，`Hello.resume_after` 等于上次已应用值，事件续写不重复不丢失 |
| 现有覆盖 | `web/src/api/pushChannel.test.ts` 中「断线后按已处理位置重连」用例（D-30-D 文档记录为 `:207` 用例，断言 `resumeAfter === 上次已应用值`） |
| 关系 | **等价覆盖**（同一不变量：`resume_after` 携带已应用位置，服务端 `UpToDate`/`Messages` 续写） |
| D-33 义务 | 本设计**不得**改变该路径语义：`streamGen+1` 只影响帧过滤，不影响 `resume_after` 携带的值；`steady` 的消费谓词不改变续写规则 |
| 回归 | D33-A/D33-D 每次提交必须保留该用例并通过；`E-04` 与 `G-02` 是新语义的补充，不替代 C-20 |

结论：C-20 为**等价覆盖**，文档映射成立；若实现改动导致 `resume_after` 语义变化，必须先修改本表并说明理由（视为协议风险）。

---

## 18. 其他债务与归属（不在 D-33 内实施）

| 编号 | 债务 | 归属 |
| --- | --- | --- |
| D-1 | `history_complete` 缺字段存在性（proto3 bool） | 协议演进（独立决策）；D-33 内用四态规避 |
| D-2 | Welcome 不携带拒绝原因（`cause` 恒 `unknown`） | 协议演进（L1） |
| D-3 | `contains_gap` 恒 false 且无 proto 注释 | 协议/实现一致性（L7） |
| D-4 | 多实例部署一致性（epoch 跨实例不成立） | 架构决策（V-1）；D33-A 前须核验 |
| D-5 | unary 接口无 epoch/实例标识 | 协议演进（system.proto） |
| D-6 | 无通道协商 API（只能靠 Welcome.channels） | 协议演进（C-1） |
| D-7 | `MARKET`/`ORDERS` 已定义无生产者 | 后续里程碑（M3.4 之后） |
| D-8 | `maxResyncAttempts` 文档曾写 2，代码为 5 | 文档修正（本版沿用 5） |
| D-9 | 旧 `historyIncomplete` 布尔移除后的 UI/存储兼容 | D33-B 内一次性迁移，不保留双写 |

---

## 19. 修改文件白名单（严格）

| 文件 | 允许阶段 | 变更性质 |
| --- | --- | --- |
| `web/src/api/pushChannel.ts` | D33-A | 消费门改由 RecoveryController 判定；删除 `onResync` 旁路 |
| `web/src/api/frames.ts` | D33-A | 帧按 `streamGen` 过滤（如需要） |
| `web/src/api/testing.ts` | D33-A | 假传输支持 attached 状态下投递帧（C-18 修正） |
| `web/src/api/pushChannel.test.ts` | D33-A/D33-D | 修正 C-18 伪覆盖；新增 E/S/B 组用例 |
| `web/src/api/live.test.ts` | 不改 | — |
| `web/src/models.ts` | D33-A/B | `RecoveryPhase`、`IntegrityRecord`、`ResyncRequest` 类型 |
| `web/src/hooks/usePlatformConnection.ts` | D33-A/B/D | 移除自动确认；暴露确认接口与文案状态 |
| `web/src/hooks/usePlatformConnection.test.tsx`（新建） | D33-A | hook 层测试（happy-dom） |
| `web/src/App.tsx` | D33-D | 六种文案与确认按钮 |
| `web/src/styles.css` | D33-D | 提示样式 |
| `web/package.json`、`web/package-lock.json` | 仅 D33-A | **只允许新增** `happy-dom` 一个 devDependency |

禁止：`proto/**`、`crates/**`、`python/**`、生成的 proto 代码、`.github/workflows/**`、`web/vitest.config.ts`（不新建、不修改；使用文件级 `// @vitest-environment happy-dom`）、任何其他文档。

---

## 20. 实施拆分（D33-A…F，六阶段）

### D33-A 控制器与消费门（阻断项最多）

- 目标：引入 RecoveryController（纯逻辑，无 React），八态 reducer，消费谓词单点化；移除自动确认。
- 白名单：`pushChannel.ts`、`frames.ts`、`models.ts`、`usePlatformConnection.ts`、`testing.ts`、`pushChannel.test.ts`、新建 `usePlatformConnection.test.tsx`、`package.json`+`package-lock.json`（仅 happy-dom）。
- 前置：V-1（单实例前提）核验通过；L1（无拒绝原因）已接受为限制；C-1（无协商 API）已接受。
- 允许：上表文件内改动；新增 hook 测试。
- 禁止：改 proto/Rust/Python/CI；改 `vitest.config.ts`；改 UI 文案（属 D33-D）；引入状态管理库。
- 单测：E-01/E-02/E-04/E-05/E-06/E-07、B-01..B-05、S-01/S-02、修正后的 C-18。
- 集成：hook 层 E-07 与 H-03（happy-dom）。
- 验收门槛：上述用例全绿；`npm test` 全量通过；`typecheck` 通过；无自动确认调用（grep `resumeConsumption` 只允许出现在确认路径）。
- 回滚：`git revert` 单提交；无数据迁移。
- 停止条件：任一用例需改协议才能通过 → 停止并登记。

### D33-B 完整性与历史缺口

- 目标：`IntegrityRecord` 四态、半开区间、清除规则（G-1..G-7）。
- 白名单：`models.ts`、`usePlatformConnection.ts`、`pushChannel.ts`（仅记录写入）、`pushChannel.test.ts`。
- 前置：D33-A 已合入。
- 允许：类型与记录逻辑；测试。
- 禁止：UI 文案（D33-D）；协议字段。
- 单测：H-01/H-02/H-03、G-01..G-06、C-18 回归。
- 集成：hook 层 H-03。
- 验收门槛：`false` 不产生区间；`local_gap` 不被 Welcome 清除；Fresh 不清除。
- 回滚：revert；旧布尔字段一次性删除（不双写）。
- 停止条件：发现需要 proto `optional` 才能表达 → 停止，登记 D-1。

### D33-C 通道契约

- 目标：必需/可选/未启用分类、`degraded`、`grantedChannels` 同步（P-05/P-13）。
- 白名单：`pushChannel.ts`、`usePlatformConnection.ts`、`models.ts`、`pushChannel.test.ts`。
- 前置：D33-A。
- 单测：C-01..C-05。
- 验收门槛：缺必需 → fatal；缺可选 → degraded 且可消费；`subscribe` 后 `resume_scope` 用实际授予集合。
- 回滚：revert。
- 停止条件：需要新协议字段 → 停止。

### D33-D UI 文案与确认入口

- 目标：六种文案 + degraded 徽标 + 确认按钮接线；移除旧 notice。
- 白名单：`App.tsx`、`styles.css`、`usePlatformConnection.ts`（暴露状态）、`pushChannel.test.ts`（文案相关断言如有）。
- 前置：D33-A/B/C。
- 单测：文案映射（每 phase 一条快照式断言）。
- 验收门槛：六种文案互不替代；`unproven` 与 `local_gap` 不混用；确认按钮只在 awaitingConfirmation 可用。
- 回滚：revert；旧 notice 代码可保留一天但不渲染。
- 停止条件：需要改协议表达原因 → 停止。

### D33-E 端到端与回归

- 目标：`live.test.ts` 不退化；C-20 等价覆盖仍通过；完整 `npm test` + `typecheck` + CI 四 job 绿。
- 白名单：仅测试文件（如需补充）。
- 验收门槛：CI 全绿；C-18 反证测试（临时改门应变红）已人工验证并记录。
- 回滚：revert。

### D33-F 文档收尾与验收

- 目标：更新本文档为最终版（实施记录、偏差说明）；关闭 D-30-D 的 C-26 债务（若 D33-A..E 已覆盖）。
- 白名单：仅本文档。
- 验收门槛：实施结果与 §16 矩阵逐条对应；偏差有登记。

---

## 21. 回滚策略

| 阶段 | 回滚方式 | 数据影响 | 验证 |
| --- | --- | --- | --- |
| D33-A | revert 单提交 | 无（无持久化迁移） | 旧测试全绿 |
| D33-B | revert 单提交 | `localStorage` 中完整性记录键删除即可（无 schema 版本） | 旧布尔恢复 |
| D33-C | revert | 无 | — |
| D33-D | revert（含样式） | 无 | 旧 notice 恢复 |
| 全部 | 回到 v3 文档提交点 | 无 | C-20 与 D-30-D 用例通过 |

回滚触发条件：任一阶段合入后出现「未确认即消费」或「旧流帧污染新状态」→ 立即回滚，不等待修复。

---

## 22. 协议限制与未决事项

### 22.1 协议限制（L 系列：协议做不到的能力，不得伪造）

| 编号 | 限制 | 证据 | 客户端应对 |
| --- | --- | --- | --- |
| L1 | 拒绝不带原因 | `Welcome` 无 reason/cause 字段（`events.proto:209-237`）；`models.ts:80-90` 恒 `unknown` | 不伪造 cause；UI 只做提示性推断并标注 |
| L2 | `history_complete` 无存在性 | proto3 bool（`events.proto:236`） | 四态设计（§10），登记 D-1 |
| L3 | 无实例标识、无跨实例一致性 | `system.proto:101-111` 无实例字段；`main.rs` 单进程绑定 | 单实例为部署前提（V-1） |
| L4 | unary 证据无 epoch | 同上 | unary 不得作为重建完成证据（I-7） |
| L5 | 无通道协商 API | 协议无此 RPC | 只能比较 `Welcome.channels`（C-1） |
| L6 | 无「已应用到 N」的服务端确认 | `ReplayComplete.through` 只表示回放范围 | 客户端以自身 `lastSequence` 为准 |
| L7 | `contains_gap` 恒 false 且无注释；`first_available_sequence` 注释与代码冲突 | `session.rs:233`；`hub.rs:246-248`；`events.proto:228-231` | 不依赖 `contains_gap`（P-07）；以代码语义为准并登记 D-3 |
| L8 | 「Welcome 后不得再有帧」只是代码注释约束 | `session.rs:134-136` | 客户端不假设帧序列，仍按 `streamGen` 过滤 |

### 22.2 未决事项（V 系列，标注责任阶段与阻断等级）

| 编号 | 未决 | 责任阶段 | 阻断等级 | 说明 |
| --- | --- | --- | --- | --- |
| V-1 | 部署是否为单实例（含 WS 与 gRPC-Web 同实例） | 部署方 / D33-A 前置 | **阻断 D33-A** | 证据不足：无 Dockerfile/LB 配置/实例标识；`config/dev.toml` 仅本机。若为多实例，epoch 推理失效，须先做架构决策（D-4） |
| V-2 | 重建摘要需包含哪些业务状态 | 产品 / D33-D | 中 | 本文只要求「证据齐备」，不定义业务清单 |
| V-3 | `degraded`（缺 LOG）时是否允许交易类操作 | 产品 / D33-C | 中 | 本文默认允许并标记；如需禁止，改为 fatal 一行判定 |
| V-4 | `probeTimeoutMs` 默认 10000 是否符合运维预期 | 运维 / D33-A | 低 | 可配置，不改协议 |
| V-5 | 是否保留 C-18 旧测试名以兼容报告 | 工程 / D33-D | 低 | 建议改为语义化名称并保留注释指向 |
| V-6 | D-30-D 的 C-26 关闭标准 | 验收方 / D33-F | 中 | 建议以 E-07 + H-03 全绿为关闭条件 |

### 22.3 D33-A 是否具备启动条件

**结论：暂不具备。**

| 检查项 | 状态 |
| --- | --- |
| 六项 P1 是否已得出可实施结论 | 是（§4.2、§10、§10.5、§8、§11、§22.2） |
| 是否存在必须改协议才能实施的项 | 否（L1/L2 已用设计规避） |
| 是否存在必须改服务端才能实施的项 | 否（本设计不触 Rust/Python） |
| 是否存在部署前提未证明 | **是（V-1）** → 阻断 |

启动条件：部署方书面确认「WS 与 gRPC-Web 由同一进程实例提供，且不存在多副本/多实例共享 journal 的部署」，并记录在 D33-A 的 PR 描述中。确认后 D33-A 可启动；否则必须先完成 D-4 架构决策。

---

## 23. 修订记录（v1 → v2 → v3）

基线：`main @ cf7cce900d531b2d29f2feeda6250ce343ab5f64`（v2 最后提交）。本版只改本文档。

| P1 | v2 的问题 | v3 的解决方式 | 章节 |
| --- | --- | --- | --- |
| P1-1 epoch 与 RESYNC 组合 | 存在 revalidating 态，暗示「epoch 变但可软验证」；Welcome 先清位置再判 resync | 删除 revalidating；六场景 S1..S6 按服务端 `hub.rs:342` 给出唯一结果；明确 epoch 变化有位置必拒、无位置必接受；Fresh 成功不等于业务重建 | §4.2、§5.1、§8.3 |
| P1-2 `history_complete` 存在性 | 同时声称 false=缺口 与 缺失=不改变 | 统一为「服务端未证明」；四态 unproven/local_gap/epoch_unverified/verified；禁止由 false 推区间；Fresh 不得清 local_gap | §10、§12、§16 H 组 |
| P1-3 必需 channels | 未区分当前必需与协议预留 | 四类通道；必需 {SYSTEM,HEALTH}、可选 {LOG}、未启用 {MARKET,ORDERS}；缺必需 fatal、缺可选 degraded；预检不能证明授予 | §10.5、§16 C 组 |
| P1-4 batch 代次 | §8/T2/E-01/E-05 互相矛盾 | 唯一规则 B-1..B-8：新建事务 +1，事务内不递增，事务提交后保持；T3 新建、E-05 改不递增、E-01 明确同 batch 重试 | §8、§16 B 组 |
| P1-5 多实例 | 把本机部署当单实例 | 单实例列为部署前提；unary 与 Welcome 证据等级不同；前提不成立时阻断（V-1） | §1.7、§10.5、§22.2 |
| P1-6 缺口区间 | 端点含糊（99/100） | 统一半开 `[resume_after+1, first_available_sequence)`；7 组边界例；UI 闭区间展示 | §11、§16 G 组 |
| P2 | revalidating 重试/connectionId/steady+degraded/必需可选缺失/epoch+RESYNC 独立测试/Welcome≠完整/隔离≠取消/六文案 | 逐条落表 | §7.3、§8.3、§10.5、§9、§14 |

一致性修正（相对 v2）：

1. §5.2 权限矩阵与 §5.4 迁移表逐行对齐（T1..T15 每行都能在矩阵中找到允许/禁止）。
2. 全文只保留八态；`revalidating` 仅作为「v2 已删除」的历史说明出现（§5.1、§8.3）。
3. 所有「消费」表述指向 §5.5 单一谓词；不再出现「state=open 即可消费」。
4. 测试编号 E/H/C/D/B/S/G 与 §16 表一一对应；每条含 10 个字段。

---

## 24. 停止声明

本轮（D-33 v3）只完成设计修订：

- 未修改任何生产代码、测试代码、proto、生成物、依赖、CI。
- 未实施 D33-A..F 的任何一步。
- 未启动 D-30-A、D-34、D-35、D-36。
- 唯一改动文件：`docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md`。

D-30-D 状态不变（仍为 Conditional Pass，未关闭）；D-30-A 状态不变（Blocked）。

等待人工审查后再决定是否进入 D33-A。

