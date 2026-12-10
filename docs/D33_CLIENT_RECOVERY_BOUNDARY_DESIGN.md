# D-33 客户端恢复边界修复——正式方案设计（v8）

- 文档：docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md
- 版本：**v8（第八轮定点修订；替代 v1–v7，全文单一规范）**
- 状态：**v8 定点修订完成，等待人工独立审查**（未实施）
- 基线：main @ 8e49bf88be1b5072587afe4b171ff3835a9154b9（v7 提交），父提交 93a236c9fb25072d1d5751a4603973aa6cae8e73
- 证据 HEAD：8e49bf8（v7 只改本文档，代码与 v2 提交 cf7cce9 相同；所有 文件:行 已在 v8 逐项复核）
- 修订日期：2026-12-10
- 前置：D-30-D（Conditional Pass，未关闭）、D-13-B（服务端基线）、D-30-A（Blocked，本轮不启动）
- 上游：docs/D30_CLIENT_RESYNC_DESIGN.md
- 本轮授权：只改本文档 + 提交推送 + 只读核验 CI；不改生产代码、测试代码、proto、生成物、依赖、锁文件、CI

> v8 修订目标：三项定点修正——（1）H-14 混用了「合法重复归档」与「旧 epoch 迟到回调」，且与 A-7 的 fencing 场景冲突；（2）§20.1 的 D33-A 测试任务仍是 v6 旧清单，与 §17.10 新增测试归属不一致；（3）GapInterval 的上下界术语写反，且未声明 to ≤ 2^64−1 导致最大序列值不可表达的模型限制。v8 不重新设计已审查的判别联合、多缺口集合、唯一消费谓词或 Fresh 原子提交。

> v7 修订目标：只修复最终人工审查发现的两个数据模型问题——（1）`IntegrityRecord.epoch` 的 `string` 必填定义与 `epoch_unverified` 迁移的「epoch 置 null」直接矛盾；（2）`gap` 只能表达单个区间，无法表示多缺口并集、无法完整归档历史缺口。v7 将完整性记录改为**按 kind 判别的联合类型**（每个 kind 有唯一合法字段组合），把单缺口改为**规范化缺口集合**（`gaps: GapInterval[]`，半开区间、排序、去重、重叠/相邻合并、幂等），并补齐归档规则、消费谓词审计与 13 条数据模型测试。v1–v6 的全部模型定义由本版覆盖替换，不存在两套完整性模型或两种缺口表示。

> v6 修订目标：修复 v5 最终审查的三项 P1，定位 CI 失败——（1）T1 没有初始化消费谓词的全部必要条件，且首次 Fresh / 恢复 Fresh / 普通续传三条路径没有各自的完整迁移定义；（2）epoch 相等被当成序列空间与安全证明，未逐项审计依赖它的推导；（3）完整性记录未在消费谓词里绑定当前 observedEpoch，旧 epoch 异步结果可能污染新状态；（4）CI run 48463673769 的 Python job 失败需定位。v1–v5 的定义全部由本版覆盖替换，不存在两套状态、两套代次、两套完整性模型、两套通道模型或两套测试预期。

> v5 修订目标（保留，v6 已承接与细化）：修复 v4 复核发现的三个 P1 与一个 P2 一致性缺陷——（1）epoch 数据类型与比较契约全篇不统一，且把源码无法保证的「持久化/严格单调/全局唯一」写成当前能力；（2）Fresh 通道状态在 unverified/verified/degraded/missingRequired 之间混用，消费权限不一致；（3）epoch 相同/不同被当成业务状态安全结论，V-2 使用了当前实现无法满足的验收标准；（4）B-01/B-04 把页面内存残留误标为持久化场景。v1–v4 的全部定义已被本版覆盖替换，不存在两套状态、两套代次、两套完整性模型、两套通道模型或两套测试预期。

- 本文事实标签：【代码】【协议】【配置】【文档】【假设】【决策】。标签缺失的陈述不构成设计依据。
- 本文所有「行号」均指 5b64b5d（代码同 cf7cce9）下的工作树内容；引用格式为 `路径:行` 或 `路径:起-止`。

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
| historyIncomplete | 按 §10/§12 的四态完整性模型处理，不再用单一 boolean 复位 |
| 取消重建按钮 | 暂不提供（可断开连接，见 §5.6） |
| 人工确认 | **唯一恢复授权**；确认授权的是「发起 Fresh 连接」，**不是**「通道已验证」；禁止自动确认（现有实现违反，见 §2 P-02） |
| 确认文案 | 必须写明「通道有效性仍待 Fresh 握手验证」，不得暗示已恢复 |
| D-30-A / D-34 | 本轮不启动 |
| D-35 / D-36 | 独立排期，不进入 D-33 实施范围 |
| epoch 语义 | opaque 字符串，**只做逐字节相等比较**；只用于排除旧进程的位置/授权/证据，**不证明**业务状态有效（§11.0） |
| Fresh 通道缺失 | 必需通道缺失 → fatal（不提交、不消费）；可选通道缺失 → degraded（可消费、显式提示）；不得把 degraded 当作历史不完整（§5.1.1） |

### 0.2 六项修订结论（v4 遗留，v5 复核后仍然有效）

| 编号 | 问题 | 本轮结论 | 关键证据 | 落点 |
| --- | --- | --- | --- | --- |
| P1-1 | 人工确认与通道验证的循环依赖 | 拆成**重建前证据**与**Fresh 握手后证据**：确认前只验证 unary 可达性/版本/健康快照与本地重建完成，**不验证、也不声称验证**通道授予；awaitingConfirmation 明确允许「Fresh 通道未验证」；确认后由 Fresh Welcome 的 `channels` 校验必需/可选通道；必需缺失 → fatal，且任何时刻都不得开消费门 | `proto/quant/v1/events.proto:213-214`（Welcome.channels 是唯一授予来源）；`crates/engine-server/src/ws/channels.rs:41-53`；`web/src/hooks/usePlatformConnection.ts:116-120`；`web/src/api/pushChannel.ts:516` | §7、§5.4、§13、§17 |
| P1-2 | 普通 Welcome 不得绕过恢复状态机 | Welcome 分六类；只有「绑定当前 `(batch, attempt, streamGen)` 的 Fresh Welcome」可以完成恢复提交；`rebuilding/rebuildFailed/awaitingConfirmation/freshConnecting` 期间的普通 Welcome（含普通重连、旧 socket、重复 Welcome）一律丢弃、不迁移、不推进 sequence；`resync_required=false` 单独不构成完成证明 | `web/src/api/pushChannel.ts:478-542`（现状任何非拒绝 Welcome 都进 open）；`web/src/api/pushChannel.test.ts:686-701`（C-19 即此缺口）；`crates/engine-server/src/ws/session.rs:552` | §6、§7、§8.6 |
| P1-3 | `resume_after=0` 不能证明没有旧业务状态 | 传输层游标与业务状态**分开建模**：`resume_after=0` 只说明服务端会按全新会话接受，不说明客户端没有旧状态。新增 `BusinessStateRecord`（none/valid/stale/unknown）与判据：**只有 `none` 才允许 Fresh 初始化直接 steady**；`stale/unknown/valid` 且位置为 0 → 必须人工确认的恢复事务；状态来源不明按保守处理；当前代码无业务状态持久化，故「持久化状态」情形按未来扩展的前置条件登记，不虚构能力 | `web/src/hooks/usePlatformConnection.ts:78-89`（业务状态全在 React 内存）；`web/src/api/auth.ts:9,25-41`（唯一持久化是 sessionStorage 里的凭据）；全仓无 localStorage/IndexedDB 业务状态 | §4.2、§5.4、§11、§17 |
| P1-4 | `local_gap` 必须绑定同 epoch 的有效证据 | 缺口只在「同一 epoch + 合法位置 + 服务端拒绝且拒绝可由保留窗口解释」时计算；epoch 冲突、非法位置（`resume_after > last`）、Fresh（`resume_after=0`）、通道范围不足均**不生成** `local_gap`；`first_available_sequence` 只在同 epoch 的保留窗口语境有意义；缺口一经记录，任何 Welcome/Refresh/Fresh/服务端完整性声明都不得清除 | `crates/engine-server/src/ws/hub.rs:335-388`；`crates/engine-server/src/ws/session.rs:552`、`:562`；`web/src/api/pushChannel.ts:501-509`（现状 `restarted` 时把位置清零再报拒绝，`first_available` 无语义） | §12、§13、§17 |
| P1-5 | fencing 代次不统一（两键/三键混用） | 统一为**一个 fencing key**：`(epoch, batch, attempt, gen, streamGen)`；异步回调必须携带 `(streamGen, batch, attempt)`，业务结果必须携带 `(streamGen, gen)`，完整性记录按 `epoch` 归属（§8.2 的用途子集，五元组是同一 key 空间）；**不得只用 batch** 区分同一事务的不同 attempt | 本版推导；旧矛盾见 v3 §8.3「`(batch, streamGen)` 双键」与 §12.1 SF-6「`(batch, streamGen, attempt)` 三键」 | §8 |
| P1-6 | C-18/C-20/C-26 与 D33-A…F 归属不清 | 每个测试只有一个**主要**责任阶段：C-18 → **D33-B**，C-20 → **D33-C**，C-26 → **D33-F**；其余按 §16.2 的组归属（E/D → B，H → E，C 确认 → C、C 通道 → D，B/S/G → C，测试基础设施 → F）；每个阶段补齐输入/白名单/实施/测试/验收/前置/阻断/回滚八项 | `web/src/api/pushChannel.test.ts:671-684`（C-18 伪覆盖）；`docs/D30_CLIENT_RESYNC_DESIGN.md:369-405`（C-19…C-28） | §16、§20 |

### 0.3 v5 修订结论（三项 P1 + 一项 P2，本轮核心）

| 编号 | 问题 | 本轮结论 | 关键证据 | 落点 |
| --- | --- | --- | --- | --- |
| P1-1 | epoch 数据类型与比较契约未定义（文档写 `number \| null`，proto 与客户端均为 `string`） | 全文统一为 `string \| null`（与 `Welcome.epoch` 一致）；**只允许逐字节相等比较**，不得解析、排序或假设单调；空串视为缺失；新增 §11.0「epoch 的真实契约」，逐条区分可保证/不可保证的性质；epoch 变化使旧位置、旧通道授权、旧完整性记录、旧恢复证据失效，但**不**据此推断数据丢失 | `proto/quant/v1/events.proto:225`；`crates/engine-server/src/ws/hub.rs:36-53`、`:196`、`:342-355`；`web/src/api/frames.ts:33`、`web/src/api/pushChannel.ts:218`、`:486-497` | §11.0、§11.1、§1.3、§8.4 |
| P1-2 | Fresh 通道状态四词混用，消费权限不一致 | 唯一四态模型 `unverified / verified / degraded / missingRequired`（§5.1.1）；**只有 `verified` 与 `degraded` 允许消费**；`unverified` 只允许出现在 awaitingConfirmation 与 freshConnecting；`missingRequired` 永不提交、永不开门；`degraded` 只表示可选通道缺失，不得解释为历史不完整 | `crates/engine-server/src/ws/channels.rs:17-33`、`:41-53`；`proto/quant/v1/events.proto:213-214`；`web/src/api/pushChannel.ts:199-200` | §5.1.1、§5.5、§7.3、§10.5、§13、§14、§17 |
| P1-3 | epoch 相同/不同被当成业务状态安全结论；V-2 用了不可满足的验收标准 | 新增 §11.0.4：**相同 ≠ 业务状态有效；不同 ≠ 已证明丢失**。epoch 只用于排除「旧进程的位置/授权/证据」，业务状态是否有效只由 `BusinessStateRecord`（§11）判定；epoch 缺失或不可验证 → `epoch_unverified` → fatal（F-17）。V-2 拆成 **V-2a（可核验：同进程互异、同机重启高概率互异）** 与 **V-2b（不可证明：PID 复用 + 时钟回退 + 跨主机碰撞，客户端不可检测）**；不虚构解决能力 | `hub.rs:36-53`（PID + 纳秒 + 计数器，无主机标识、不持久化）；`hub.rs:39-45` 注释自述「uniqueness only has to hold across restarts on one machine」；`hub.rs:968-974`（两个 journal 的 epoch 必不同） | §11.0、§22.2、§22.3、§17 E 组 |
| P2 | B-01/B-04 被标注为「持久化业务状态」场景，但当前禁止持久化（§11.6） | 复核后二者均为**页面内存残留**（断开重连后 React state 仍在），不依赖持久化，保留在当前矩阵；真正的持久化场景拆为未来扩展 `P-01/P-02`（D-10 前置，**不计入当前矩阵（70 条）**）；覆盖对照第 9 类改称「页面内存仍持有业务状态且 `resume_after=0`」；新增 E-09–E-11 三条 epoch 契约测试 | `web/src/hooks/usePlatformConnection.ts:78-89`（全内存）；全仓无业务状态 localStorage/IndexedDB | §17.5、§17.8、§17.9、§18 D-11 |

### 0.4 v6 修订结论（保留，已被 v7 结果接续）

| 编号 | 问题 | 本轮结论 | 依据 | 落点 |
| --- | --- | --- | --- | --- |
| P1-1 | T1 未初始化消费谓词，三条连接路径无独立迁移定义 | 新增 §1.2.1（Welcome W1–W6 唯一分类）与 §5.4.1（P-1 首次 Fresh / P-2 恢复 Fresh / P-3 普通续传，逐字段初始化表）；T1 改为「同一临界区原子提交全部谓词字段」；明文规定 phase=steady **不等于**可消费 | §5.4、§5.4.1、§5.5、§13 | 【决策】+【代码】 |
| P1-2 | epoch 相等被当作序列空间/安全证明 | 新增 §11.0.4.1：依赖 epoch 相等的六类推导逐项审计（普通续传、local_gap、完整性、BusinessStateRecord、旧 Welcome/回调、历史归属），每项列出「代码能证明什么 / 依赖什么部署前提 / 无法检测什么 / 是否受 V-2b 影响」；epoch 相等严格限定为**协议标签匹配** | §11.0.3、§11.0.4、§11.0.4.1 | 【代码】+【假设】 |
| P1-3 | 完整性记录未绑定当前 epoch | 新增 §10.1.1 IntegrityRecord（含 epoch 字段，属 D33-A 新增类型，当前代码无此类型）；消费谓词增加 integrity.epoch === observedEpoch；§10.2 增加 epoch 变化/缺失/解码失败/旧回调四类迁移与归档原子性 I-27；§8.2/§8.3 增加完整性回调 fencing | §5.5、§8.2、§8.3、§10.1.1、§10.2、I-26–I-28 | 【决策】 |
| P2-1 | 测试矩阵未覆盖首次连接字段初始化、完整性 epoch 绑定、旧完整性回调 | 46 → **57 条**：新增 E-12（首次 Fresh 完整初始化）、E-13（首次缺 epoch）、E-14（首次必需通道缺失）、E-15（epoch 相同但 V-2b 仍在）、E-16（首次可选通道缺失）、C-10（确认前不得开消费门）、C-11（条件未满足时 Event 不得进入业务状态）、D-08（旧 epoch 完整性回调迟到）、D-09（完整性记录 epoch 与 observedEpoch 不一致）、H-05（`history_complete=false` 不伪造缺口）、S-08（乱序普通 Welcome） | §17 | 【决策】 |
| CI-1 | Python job 失败 | 定位为 **CI 环境**：bind 127.0.0.1:50051 返回 os error 10013（WSAEACCES），harness 抛 engine exited before accepting connections；同代码上一轮 Python job 成功；登记债务 D-12 | §18 D-12、§22.2 V-5 | 【配置】+【测试】 |
| 保持 | V-1、V-2b 阻断 | V-1 无运维证据；V-2b 未书面接受；D33-A 启动条件不变 | §22.2、§22.3 | 【决策】 |

### 0.5 与 v3/v4 的差异（只列会改变实施的）

| 项 | v3 | v4 | 原因 |
| --- | --- | --- | --- |
| 确认前置条件 | 要求「必需通道已满足」后才可确认 | 确认前**不**要求通道结论；改为要求「unary 预检 + 本地重建完成 + epoch/attempt 归属」，通道结论只在 Fresh Welcome 后 | v3 §7.1 与 §10.5 C-2/§12 构成循环 |
| awaitingConfirmation 语义 | 隐含「证据齐备 = 包括通道」 | 明确「Fresh 通道未验证」是一等状态；确认摘要必须显示这一点 | 同上 |
| Welcome 处理 | 只有「拒绝/非拒绝」两分支 | 六类 Welcome + phase×类型矩阵 + 迟到/重复/重连规则 | 普通 Welcome 可把事务推回 steady |
| `resume_after=0` | S4b 直接 steady | 需 `businessState=none` 才直接 steady；否则进入需确认的重建 | 游标不能证明业务状态不存在 |
| 缺口计算 | 公式 + 边界例，未强制 epoch 前提 | 增加前置条件 G-1…G-6 与合法性决策表 | 跨 epoch 的 `first_available` 无语义 |
| fencing | `(batch, streamGen)` 与「三键」并存 | 单一 key `(epoch,batch,attempt,gen,streamGen)` + 分用途子集 | 同一事务多 attempt 无法用 batch 区分 |
| 测试矩阵 | 30 条、10 字段 | 43 条、15 字段（含 attempt、业务状态、迁移号） | 覆盖 24 类要求并逐条挂迁移 |
| 阶段归属 | 测试在多阶段重复列出 | 每个测试单一主要阶段 | 交付责任唯一 |

### 0.6 结论速览

- v4 的四项 P1（确认/通道循环、普通 Welcome 绕过、`resume_after=0` 证据、`local_gap` 绑 epoch）在**现有协议能力内**均已闭合，v5 未推翻。
- v5 的三项 P1 均为「同一事实只允许一种类型/一套状态/一条推理」的收敛：epoch 统一为 opaque 字符串、Fresh 通道统一为四态、epoch 语义统一为「只排除旧证据，不证明状态」。
- **epoch 的真实契约弱于 v4 的描述**：它能区分同一机器上的进程重启（高概率），但不保证全局唯一、不持久化、不可比较、无跨主机保证；碰撞风险登记为 V-2b。
- **D33-A 仍不具备启动条件**：阻断项为 V-1（单实例部署前提未核验）与 V-2b（epoch 碰撞在客户端不可检测）；V-2a 已由源码与现有测试核验（§22.2、§22.3）。
- 「业务状态持久化」当前不存在；本版只把它作为**未来扩展的前置条件**写进判据，不声称已具备检测能力（§11.6、§17.9）。
- v6 的三项 P1 已闭合：三条连接路径各自初始化全部谓词字段（§5.4.1）；epoch 相等只在协议标签层面成立（§11.0.4.1 逐项审计）；完整性记录必须绑定当前 epoch 且旧结果无法写入（§10.1.1、I-27）。
- v6 CI 调查有明确结论：Python job 失败于 runner 上 `127.0.0.1:50051` bind（os error 10013），非代码回归（§0.4 CI-1、D-12）。
- v7 的两个数据模型缺陷已闭合：`IntegrityRecord` 改为按 `kind` 判别的联合类型（`epoch` 仅在 `epoch_unverified` 为 `null` 且 `reason` 必填）；`local_gap` 携带规范化缺口集合 `gaps: GapInterval[]`（半开区间、排序去重、重叠/相邻合并、幂等），归档保存该 epoch 的全部区间（§10.1.1–§10.1.3）。
- v7 **不改变**任何消费权限语义：唯一消费谓词仍是 §5.5，`local_gap` 仍允许消费，`epoch_unverified` 仍唯一阻断；V-7 仍为未决（数据模型存在 ≠ 已实现）。

### 0.7 v7 修订结论（历史；v8 在此基础上定点修订）

| 编号 | 问题 | 本轮结论 | 依据 | 落点 |
| --- | --- | --- | --- | --- |
| P1-1 | `IntegrityRecord.epoch` 类型与 `epoch_unverified` 迁移矛盾 | 改为**判别联合**：`unproven/verified/local_gap` 的 `epoch` 必须是**非空** `EpochTag`（空串永不合法）；`epoch_unverified` 的 `epoch` 必须是 `null` 且 `reason` 必填（missing/empty/decode_error/mismatch/archive_failed）；`gaps` 在三种合法 kind 为空、在 `local_gap` 非空；禁止空串、默认值、历史 epoch 冒充（R-1..R-9、I-29） | §10.1.1、§10.2、§11.0.1 | 【决策】 |
| P1-2 | `gap` 只能表达单个区间 | 改为 `gaps: GapInterval[]`；区间半开 `[from,to)`、`Sequence = bigint`、`0n ≤ from < to ≤ 2^64−1`；规范化算法 N-1..N-7（校验、排序、去重、合并重叠、合并相邻、禁止跨空洞合并、输出有序不重叠、幂等）；`integrityHistory` 按 epoch 唯一归档全部区间（A-1..A-7） | §10.1.1–§10.1.3、§12.5 H-4、I-30 | 【决策】 |
| P1-3 | 消费谓词与新模型的一致性 | §5.5 保持**唯一**且语义不变：`epoch_unverified` 因 `epoch=null` 同时被 epoch 与 kind 两项阻断；`gaps` 数量/是否为空**不参与**谓词，`local_gap` 仍允许消费但不得声称完整；不允许出现第二套消费判断 | §5.5、§10.1.1 R-8、I-29 | 【决策】 |
| P2-1 | 测试矩阵未覆盖类型合法性与多缺口 | 57 → **70 条**：新增 E-17（非法 `unproven` 记录被拒绝）、E-18（`epoch_unverified` 不得转 unproven/verified）、H-06..H-10（多缺口规范化）、H-11..H-14（归档完整/不继承/不清除/幂等）、H-15（旧回调不得改归档）、H-16（归档失败 F-19）；均映射到既有 D33-A/B 阶段 | §17.10、§17.8 | 【决策】 |
| 保持 | V-1、V-2b、V-7、D-30-D | V-1/V-2b 仍阻断 D33-A；V-7（完整性类型尚未实现）仍未决；D-30-D 仍 Conditional Pass；未实施任何 D33-A..F | §22.2、§22.3、§24 | 【决策】 |

### 0.8 v8 修订结论（本轮核心）

| 编号 | 问题 | 本轮结论 | 依据 | 落点 |
| --- | --- | --- | --- | --- |
| P1-1 | H-14 把「合法重复归档」与「旧 epoch 迟到回调」混在同一场景，且未说明为何不违反 A-7 | 重写 H-14：主体是**当前协调器发起、fencing 有效**的归档幂等重试（epoch 已切到 E2，streamGen/batch/attempt 均为当前值），明确第一次/第二次归档输入与结果；旧 streamGen/旧 attempt 回调仍由 H-15 独立覆盖，不合并 | §17.10、§10.1.3 A-7/A-8 | 【决策】 |
| P1-2 | §20.1 D33-A 测试任务停留在 v6 旧清单，与 §17.10 归属不一致 | 重写 §20.1「测试任务」：纳入 E-17/E-18、H-06～H-14、H-16（H-15 除外），保留 E-01/E-03/B-02/C-01/T1/T3/T7；明确 D33-A 只做纯函数测试（无 DOM、无传输层接线），H-15 归 D33-B，跨阶段集成归 D33-F | §20.1、§20.2、§20.6、§17.10 | 【决策】 |
| P2-1 | GapInterval 上下界术语写反；未声明 uint64 最大值的表达限制 | fromSequence = 半开区间下界（包含），toSequence = 上界（不包含）；明确 0 ≤ from < to ≤ 2^64−1，因此区间内可包含的最大序列值是 2^64−2，序列值 2^64−1 **无法**被当前模型任何半开区间包含；禁止溢出/浮点/饱和/截断绕过；如需表达须另立扩展设计 | §10.1.1、§10.1.2 N-1/N-2/N-2a、§12.5 H-1、§17.10 H-10 | 【决策】 |
| 保持 | 判别联合、多缺口规范化、§5.5 唯一谓词、Fresh 原子提交、V-1/V-2b/V-7/C-26/D-30-D | 均不改变；V-1/V-2b 仍阻断 D33-A，V-7 仍未决，D-30-D 仍 Conditional Pass | §5.5、§10、§13、§22 | 【决策】 |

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

基线：文档基线为 v3 提交 99bf387；证据基线为其工作树（`git log --oneline -1` = `99bf387 docs(d33): v3 重写客户端恢复边界设计（六项 P1 修订）`）。

### 1.2 服务端握手决策（【代码】）

`crates/engine-server/src/ws/session.rs:481-620` 是唯一产生 Welcome 的位置：

1. `epoch = journal.epoch()`（:503）。
2. `snapshot = journal.replay_snapshot(hello.resume_after, &hello.epoch, keep)`（:511）。
3. `unavailable = (snapshot.outcome == Unavailable)`；`first_available_sequence = snapshot.evicted_before + 1`（:562）。
4. `scope_covers = (resume_after == 0) || scope_proves_coverage(granted, hello.resume_scope)`（:535-536）。
5. `history_complete = snapshot.history_complete(resume_after) && scope_covers`（:537）。
6. `resync_required = unavailable || (resume_after != 0 && !history_complete)`（:552）。
7. `resync_required` 为真时：发出 Welcome 后立即 `GoingAway(CloseReason::RESYNC_REQUIRED)` 并结束会话，**不再发送任何回放帧**（:603-612、:138-146）。

`ReplaySnapshot::history_complete`（`hub.rs:118-123`）：`Unavailable` 一律 false；否则 `resume_after >= evicted_before`。

`EventJournal::decide` 的分支（`hub.rs:335-388`）：

| 条件 | 结果 | 对 Welcome 的影响 |
| --- | --- | --- |
| `resume_after > 0 && epoch != self.epoch` | `Unavailable { oldest: 0 }` | `resync_required=true`、`history_complete=false`、`first_available` 仍为 `evicted_before+1`（**与缺口无逻辑关系**） |
| `resume_after > self.last_sequence` | `Unavailable { oldest: 0 }` | 同上（位置非法，不是保留窗口问题） |
| `resume_after == self.last_sequence` | `UpToDate` | 无回放；`history_complete=(resume_after >= evicted_before)` |
| `resume_after == 0`（Fresh） | 从最旧保留帧回放 | `resync_required` 恒假；`history_complete=(0 >= evicted_before)`，本进程只要驱逐过任何帧就是 false |
| `resume_after > 0 && resume_after >= evicted_before`（且 ≤ last） | `Messages` | 回放；`history_complete=true` |
| `resume_after > 0 && resume_after < evicted_before` | `Unavailable { oldest: evicted_before+1 }` | `resync_required=true`（保留窗口不足） |
| 通道范围不覆盖（`resume_scope` 为空、含未知值，或 `granted ⊄ claimed`） | 回放结果不变 | `scope_covers=false → history_complete=false → resume_after != 0` 时 `resync_required=true` |

推论（本版全部设计的前提）：

- 【代码】**`resume_after > 0` 时，服务端接受恢复当且仅当 epoch 相同、位置合法、保留窗口足够、通道范围不扩大**；四项任一不满足都变成 `resync_required=true`，没有「带保留意见地接受」。
- 【代码】`resume_after == 0` 时 `resync_required` 不可能为真；Fresh 连接永远被接受，且 `scope_covers` 恒真。
- 【代码】Fresh 的 `history_complete` 可能为 false，但那是「本进程曾驱逐帧」的事实，不是客户端缺口。
- 【代码】**服务端只按 `resume_after` 判断是否 Fresh**；它不关心客户端手里是否还有旧业务状态。故「有没有旧业务状态」只能由客户端自己证明（§11）。

#### 1.2.1 Welcome 的六类划分（唯一分类；全文只允许引用 W1–W6）

收到一条 `Welcome` 时，客户端只依据「是否有进行中的恢复事务」「是否携带与当前票据匹配的绑定字段」「`resync_required`」三项就能唯一归类。分类是**客户端**划分，服务端并不知道自己在发哪一类；不得把分类写回协议。

| 类 | 判定条件（客户端） | 服务端依据 | 客户端允许动作 | 唯一落点 |
| --- | --- | --- | --- | --- |
| `W1` 普通续传欢迎 | 无待验证票据；`resync_required=false`；`resume_after>0`；epoch 与记录逐字节相同 | `hub.rs:335-388` 的 `UpToDate`/`Messages` | 续传、按 `history_complete` 推进同 epoch 完整性、不重建 | T3（S1） |
| `W2` 首次欢迎 | 无待验证票据；`resync_required=false`；`resume_after=0`；`businessState=none`（§11.2 已证明） | `hub.rs:335-388` 的 `fresh` 分支；`session.rs:552`（`resume_after=0` 时 `resync_required` 只能由 `unavailable` 置真） | 直接进入 steady，但必须先在**同一临界区**完成 §5.4.1 P-1 的全部字段初始化 | T1（S4b） |
| `W3` 拒绝欢迎 | `resync_required=true`（服务端拒绝恢复或要求重建） | `session.rs:552`、`:603-612` | 只允许创建/推进恢复事务（S1b/S2/S3/S4a）；不得消费 | T5/T17/T4 |
| `W4` 绑定欢迎（Fresh） | 存在待验证票据 `txnTicket`，且该 Welcome **所在的 socket** 就是票据绑定的 Fresh socket（`streamGen`、`batch`、`attempt` 全部一致；三者均为**客户端字段**，`Welcome` 不回显，`events.proto:209-237`） | 客户端主动发起的 Fresh 连接（`resume_after=0`、`resume_scope=[]`） | 按 §7.3 V1–V5 校验后原子提交（T12）或 fatal（T13） | T12/T13 |
| `W5` 迟到绑定欢迎 | 有票据或曾有过票据，但 `(batch, attempt, streamGen)` 至少一项不匹配 | 旧事务/旧 socket 的 Fresh 连接 | 丢弃并记日志；等待正确 `W4` 或超时 → rebuildFailed | T16 |
| `W6` 事务期普通欢迎 | 有进行中的恢复事务（`pendingRecoveryTxn=true`），但该 Welcome 不满足 `W4` | 传输层自动重连或并发普通连接 | 丢弃并记日志；不迁移、不推进 sequence、不改通道与完整性 | T14（S7） |

- **W-1** 六类互斥且穷尽：任何 Welcome 必须且只能落入一类；分类必须先于一切副作用完成。
- **W-2** 只有 `W2`、`W3`、`W4` 允许产生状态迁移；`W1` 只在 `steady` 允许续传；`W5`、`W6` 一律丢弃。
- **W-3** 分类不改变「人工确认是唯一恢复授权」：`W3` 只能开启事务，不能提交业务状态。
- **W-4** `W4` 的判定必须使用统一 fencing key（§8.2），禁止只用 `batch` 或只用 `streamGen`。
### 1.3 Welcome 字段：客户端能推出什么、不能推出什么

| 字段 | 来源 | 客户端可推出 | 客户端**不可**推出 |
| --- | --- | --- | --- |
| `epoch` | **opaque 字符串**（`{pid}-{nanos}-{seq}`，`hub.rs:36-53`、`:203`） | 仅「协议标签匹配」：与记录**相等**时表示这条流自称属于同一标签，**不相等**时表示标签已更换；两者都只是匹配结果（§11.0.4） | 不能推出更换原因、不能推出其他实例、不能推出「数据已丢失」；相等**也不**证明同一实例、业务状态有效或历史完整（§11.0.4.1） |
| `resync_required` | `session.rs:552` | 本次恢复被拒绝，位置与业务状态一律作废 | 不能推出拒绝原因（无字段，L1） |
| `history_complete` | `session.rs:537` | true = 服务端证明本次恢复历史完整；false = **未证明** | 不能推出缺口区间、缺哪个通道、显式 false 与未设置（proto3） |
| `first_available_sequence` | `session.rs:562` | 同 epoch 且位置合法时，它是仍可重放的最低 sequence（含） | 在 epoch 冲突/非法位置/Fresh 上不具缺口语义（§12.3） |
| `replayed_from` | 首条回放帧 sequence，0 表示无回放 | 是否有回放 | 不能推出回放完整性 |
| `channels` | 授予集合（`channels::normalize`） | 本连接实际可收到的通道 | 不能推出通道是否真有事件（MARKET/ORDERS 为空） |
| `connection_id` | 每次连接生成 | 关联日志 | 不能推出实例身份、不能跨连接去重 |

### 1.4 `ReplayComplete.contains_gap` 恒为 false（【代码】）

`session.rs:229-240` 构造 `ReplayComplete{through, replayed, contains_gap:false}`，全仓无置 true 的路径。因此：

- 不得用 `contains_gap == false` 证明历史完整；
- 也不得用 `contains_gap == true` 作为缺口信号（永假）；
- 唯一可用的完整性信号是 `history_complete` 与 `first_available_sequence`，且仍受 §1.3 与 §12 的限制。

### 1.5 channels 事实（【代码】+【协议】）

| 通道 | 协议注释 | 服务端授予 | 是否真有事件 | 客户端当前是否订阅 |
| --- | --- | --- | --- | --- |
| SYSTEM | 平台生命周期 | `all_channels()` 包含 | 是：`Lifecycle` 映射；`channel_of` 的 `_` 分支把所有未枚举事件也投到 SYSTEM（`channels.rs:63-70`） | 是 |
| HEALTH | 平台健康 | 包含；空 `subscribe` 默认 {HEALTH,SYSTEM} | 是（`channels.rs:65`） | 是 |
| LOG | 运行日志 | 包含 | 是（`channels.rs:64`） | 是 |
| MARKET | 「M0 defines the shape but emits nothing」（`events.proto:36-37`） | 包含（可被授予） | **否**：无发射点 | 否 |
| ORDERS | 同上（`events.proto:39-40`） | 包含（可被授予） | **否**：无发射点 | 否 |

补充事实：

- 【代码】`channels::normalize` 丢弃未知值；结果为空则回落 `{HEALTH,SYSTEM}`（`channels.rs:41-53`）。请求集合与授予集合可能不同，客户端必须比较。
- 【代码】服务端允许 Welcome 后用 `Subscribe` 增加通道（`session.rs:662-699`），并立即补一帧 Health。
- 【代码】`web/src/hooks/usePlatformConnection.ts:118` 固定订阅 `[HEALTH, LOG, SYSTEM]`；仓库内无其它订阅点。
- 【代码】`pushChannel.ts:199-200` 的 `grantedChannels` 只在 Welcome 赋值；`subscribe()/unsubscribe()`（:362-383）**不更新它**，下一轮 `Hello.resume_scope` 会少报 → 服务端判 `scope_covers=false` → 强制 resync（§2 P-05）。
- 【代码】`Welcome.channels` 是客户端唯一能观察到的授予来源；**没有任何 unary 接口返回通道授予**（`system.proto:99-111`）。这就是 P1-1 循环依赖的技术根因。

### 1.6 客户端现状（【代码】）

`web/src/api/pushChannel.ts` 的 Welcome 处理顺序（:478-542）：

1. `restarted = this.epoch !== "" && decoded.epoch !== this.epoch`（:486）。
2. 若 `restarted`：清空 `lastSequence`、清空 `grantedChannels`、调用 `onResync?.(decoded.epoch)`（:487-496）。
3. `this.epoch = decoded.epoch`（:497）。
4. 若 `decoded.resyncRequired`：`enterResyncRequired(...)` 并 return（:499-511）。
5. 否则 `advanceTo(decoded.sequence)`、`setState("open")`；若 `!historyComplete` 调 `onHistoryIncomplete(...)`（:516-533）。

业务状态载体（`web/src/hooks/usePlatformConnection.ts:78-89`）：`server`、`handshake`、`health`、`echo`、`frames`、`pushEvents` 全部是 React 内存 state；`onEvent` 直接 `setPushEvents`/`setFrames`（:121-126）。

由此产生的现状问题（全部属于 D-33 修复对象，本轮不修改）：

- 【代码】**自动确认**：`usePlatformConnection.ts:181-190` 在 `resyncPending` 为真时，只要 unary 探测（`getVersion/negotiate/getHealth`）成功就 `setResyncRequired(false)` + `resumeConsumption()`，没有人工确认；与 §0.1 冲突（P-02）。
- 【代码】**普通 Welcome 即可开消费**：`pushChannel.ts:516-518` 对任何非拒绝 Welcome 都 `setState("open")`，不区分「恢复事务的 Fresh Welcome」与「普通重连 Welcome」；`open` 即 `onEvent`（:595-611）（P-15）。
- 【代码】**业务状态与游标混同**：拒绝时 hook 只清 `pushEvents/frames`（:141-143），`server/handshake/health` 保留；而 `rebuildFresh` 把 `lastSequence` 清零（:345）。于是「`resume_after=0`」与「仍持有旧业务状态」可以同时成立（P-16）。
- 【代码】**完整性只有布尔**：`onHistoryIncomplete` 只把 `historyIncomplete` 置 true，无清除规则、无区间、无 epoch 归属（:127-136；`App.tsx:138-145`）。
- 【代码】**类型注释与实现不符**：`models.ts:100-109` 声称 false 意味着「回放被兑现但前面有洞」；实际 Fresh 与通道范围都会产生 false。
- 【代码】传输层 9 个 `PushState`（`models.ts:59-68`）。`resync_required` 是唯一出口为 `resumeConsumption()` 的停等态；`maxResyncAttempts` 默认 5，超过进入 `failed`（`pushChannel.ts:678-697`）。
- 【代码】`resumeConsumption()`/`reset()` 都走 `rebuildFresh()`：清位置、清 `grantedChannels`、新 socket（:323-354），满足「Fresh 不得复用被拒位置」。
- 【代码】**无业务状态持久化**：`web/src` 内无 `localStorage`/IndexedDB 业务状态写入；唯一持久化是 `auth.ts:9,25-41` 的 sessionStorage 凭据。刷新页面 = 业务状态必然为空；不刷新 = 业务状态可能仍在。

### 1.7 部署与单实例前提（【配置】+【代码】+【文档】+【假设】）

| 事实 | 证据 | 等级 |
| --- | --- | --- |
| 单进程绑定两个监听：gRPC-Web 50051、WebSocket 50052（path `/ws`） | `crates/engine-server/src/main.rs:49-60`；`config/dev.toml` `[server] port` / `[websocket] port` | 【代码】【配置】 |
| 默认回环地址；TLS 关闭时非回环绑定被 `Config::validate` 拒绝启动 | `config/dev.toml` `[server] host`、`[tls]` | 【配置】 |
| 仓库内无 Docker/Compose/nginx/k8s/systemd/负载均衡配置 | 根目录清单与 `find`（无匹配） | 【代码】 |
| 架构图标注 `quant-engine (Rust, single process)` | `docs/ARCHITECTURE.md:54` | 【文档】 |
| unary 只有 GetVersion/Negotiate/GetHealth/Ping/Echo/StreamHealth，响应无 epoch、无实例 ID、无通道授予 | `proto/quant/v1/system.proto:99-111` | 【协议】 |
| 生产是否单副本、是否有反向代理/负载均衡/多实例 | 仓库内无证据 | 【假设】（V-1） |

结论：

- 【决策】「单实例（同一时刻只有一个进程对同一客户端序列空间负责）」是 **D-33 的部署前提 V-1**，不是事实。
- 【决策】unary 证据等级 = 弱：能证明「某个实例在服务、协议兼容、健康快照可用」，**不能**证明与随后 WS Welcome 同进程，也不能证明通道授予或 journal 连续。
- 【决策】`Welcome.epoch` 证据等级 = 强（仅对该流）：它绑定这一条 socket 的序列空间。
- 【决策】V-1 不成立则本设计全部「同一 epoch」推理失效，必须阻断实施（§22.3）。

### 1.8 proto 文档与代码不一致（【协议】vs【代码】，登记 L7）

| 位置 | 协议注释 | 代码事实 | 影响 |
| --- | --- | --- | --- |
| `events.proto:226-231` `first_available_sequence` | 「one past the last evicted frame, or the newest sequence + 1 when nothing has been evicted」 | `evicted_before+1`；无驱逐时 = **1**，不是 `last+1`（`hub.rs:246-248`、`session.rs:562`） | 按注释推导会把仍可重放的 1..last 误判为缺口。**以代码为准** |
| `events.proto:232-236` `history_complete` | 「replay honoured resume_after but history before it is no longer fully retained；与 resync 正交」 | 还会因通道范围不足而为 false；Fresh 也可为 false；false 时可能直接伴生 resync_required | 会诱导客户端把 false 当「已兑现但有洞」 |
| `events.proto:169-173` `contains_gap` | 注释称「Always false in D-13-B」 | 恒 false，无置 true 路径 | 不得当完整性证据 |
| `events.proto:222-225` `Welcome.epoch` | 「a different value means the server restarted and any cached position is meaningless」 | 生成方式只保证同机重启的可区分性（高概率），不保证全局唯一/持久化/单调（`hub.rs:36-53`、`:39-45`） | 不得把注释读成「epoch 是可靠的全局权威」；碰撞风险见 V-2b |

### 1.9 证据等级总表（本版不变量只建立在前两行）

| 等级 | 内容 | 可用于 |
| --- | --- | --- |
| 强（协议 + 代码一致） | `resync_required` 判定式、epoch 冲突必拒、Fresh 必被接受、`first_available=evicted_before+1` | 状态机不变量、测试预期 |
| 强（代码 + 现有测试） | epoch = `{pid}-{nanos}-{seq}` 字符串、每 journal 一次、永不持久化；两个 journal 的 epoch 必不同（`hub.rs:968-974`） | §11.0 的「可保证」部分、E 组测试 |
| 中（代码单独可证） | 通道授予与映射、`contains_gap` 恒假、客户端无业务状态持久化 | 数据模型、UI 端点 |
| 弱（协议注释或文档） | 「无驱逐时 newest+1」、「history_complete 与 resync 正交」 | 仅作背景，不得写入断言 |
| 无（假设） | 生产单实例、单副本、unary 与 WS 同进程 | 只能作为前提 + 阻断条件 |

---

## 2. 当前实现问题清单（逐项证据，均为 D-33 的修复对象）

| 编号 | 问题 | 证据 | 后果 | 修复阶段 |
| --- | --- | --- | --- | --- |
| P-01 | epoch 变化与拒绝走两条通知路径（`onResync` 先清位置，再 `resync_required` 通知重建） | `pushChannel.ts:486-511` | 同一拒绝可能触发两次恢复动作；当前因 `onResync` 未接线而未暴露 | D33-B |
| P-02 | 重建完成由 unary 探测自动确认，无人工确认 | `usePlatformConnection.ts:181-190` | 违反「人工确认是唯一恢复授权」 | D33-B |
| P-03 | 完整性只有布尔 `historyIncomplete`，无区间、无 epoch、无清除规则 | `usePlatformConnection.ts:127-136`；`App.tsx:138-145` | 缺口永久显示或永不显示，无法表达「已验证」 | D33-E |
| P-04 | `history_complete=false` 被注释与日志解释为「回放已兑现但前面有洞」 | `models.ts:100-109`；`pushChannel.ts:519-533` | Fresh 与通道范围两种情形被误报为客户端缺口 | D33-E |
| P-05 | `grantedChannels` 不随 `subscribe()/unsubscribe()` 更新 | `pushChannel.ts:199-200`、`:362-383`、`:410` | 会话内加通道后，下次 `resume_scope` 少报 → 服务端判范围扩大 → 强制 resync | D33-D |
| P-06 | 协议不携带拒绝原因，`ResyncRequest.cause` 恒 `unknown` | `models.ts:79-92`；L1 | 无法区分 epoch/驱逐/位置非法/通道范围 | 保持（L1） |
| P-07 | 客户端引用 `contains_gap` 做日志 | `pushChannel.ts:583-593`；服务端恒 false | 永远打印「无缺口」，可能误导排障 | D33-B |
| P-08 | 消费门只依赖传输层 `state === "open"` | `pushChannel.ts:595-611` | 「先提交再消费」依赖渲染时序，无法同步证明 | D33-A |
| P-09 | unary 证据被当作「重建完成」的充分条件 | `usePlatformConnection.ts:181-190` | unary 不含 epoch/实例标识 | D33-B |
| P-10 | 无多实例前提校验 | 无代码/配置证据 | 多实例下「同一 epoch」推理失效且不可检测 | V-1（§22） |
| P-11 | proto 文档与代码不一致 | §1.8 | 按文档实现会误判缺口 | 登记（L7） |
| P-12 | v2 的 revalidating 在服务端语义下不可达 | §1.2 决策表 | 制造第二套恢复事务 | 已在 v3 删除 |
| P-13 | 授予集合不校验必需通道，缺通道仍按正常消费 | `usePlatformConnection.ts:118`；无校验代码 | 服务端降级授予时客户端无所察觉 | D33-D |
| P-14 | epoch 变化无用户可见提示（`onResync` 未接线） | 全仓 grep：`onResync` 仅内部与测试 | 违反「epoch 变化必须显式提示」 | D33-C |
| **P-15** | **任何非拒绝 Welcome 都直接 `open` 并开消费，不区分恢复事务 Fresh Welcome 与普通重连 Welcome** | `pushChannel.ts:516-518`、`:595-611`；C-19 测试即断言此行为 | 恢复事务未完成时被普通 Welcome 推回可消费 | **D33-C** |
| **P-16** | **`resume_after=0` 与「无旧业务状态」被当成同一件事** | `pushChannel.ts:344-354`（清游标）；`usePlatformConnection.ts:141-143`（只清事件/帧） | 旧业务状态在新 epoch 下被当成新状态继续展示 | **D33-C** |
| **P-17** | **确认前置条件声称通道已验证，但通道只能由 Fresh Welcome 证明** | v3 §7.1 与 §10.5 C-2/§12 互相矛盾；`system.proto` 无通道查询 | 实现者只能二选一：伪造通道结论或死锁 | **D33-C** |
| **P-18** | **缺口公式未绑定 epoch；`first_available` 在拒绝路径上被当作缺口证据** | `hub.rs:342-355`（`oldest:0`）；`pushChannel.ts:501-509` | 跨 epoch 或非法位置被误报为「丢失 N 条」 | **D33-E** |
| **P-19** | **fencing 键在文档内两套：`(batch, streamGen)` 与 `(batch, streamGen, attempt)`** | v3 §8.3 与 §12.1 | 同一事务内旧 attempt 结果可覆盖新证据 | **D33-B** |
| **P-20** | **`BusinessStateRecord.epoch` 写成 `number \| null`，与 proto/客户端的 `string` 不一致；全篇无 epoch 比较契约** | `proto/quant/v1/events.proto:225`；`web/src/api/frames.ts:33`；`web/src/api/pushChannel.ts:218`；v4 §11.1 | 实现者可能按数字比较/排序，或在空值时伪造 epoch | **D33-A**（类型）、D33-C（判定） |
| **P-21** | **`freshChannels` 在 unverified/verified/degraded/missingRequired 间混用；`degraded` 曾被写入 `freshChannels` 而状态定义只承认三值** | v4 §5.1、§5.5、§7.3、§10.5、§13 | 实现者会得到两套消费门，可选通道缺失可能被当成阻断或反之 | **D33-A**（类型）、D33-D（校验） |
| **P-22** | **V-2 把「重启后严格单调递增」当作验收标准，但 `new_epoch()` 不持久化、不单调、无主机标识** | `hub.rs:36-53`、`:39-45` | 该验收标准永远无法通过；或诱导实现伪造 epoch 序列 | **运维/服务端**（V-2b） |
| **P-23** | **`IntegrityRecord.epoch` 定义为必填 `string`，但迁移表要求 epoch 缺失/解码失败时置 `null`** | v6 §10.1.1 R-1 与 §10.2 第 7 行直接矛盾；当前代码无该类型 | 实现者二选一：空串冒充 epoch，或 `epoch_unverified` 无法表示；两者都会破坏 §11.0.2 | **D33-A**（类型） |
| **P-24** | **完整性缺口只能表示单个区间** | v6 §10.1.1 `gap?: {fromSequence,toSequence}`；§12.5 H-4 要求多缺口取并集 | 多条缺口只能保留首条或错误合并成虚假大区间；历史归档丢失区间 | **D33-A**（类型与规范化）、D33-E（判定） |

| **P-25** | **H-14 把「合法重复归档」与「旧 epoch 迟到回调」混在同一场景，未说明与 A-7 的边界** | v7 §17.10 H-14 行把第二次归档写成「epoch 切换临界区内」且允许 `changed`/`sg→sg+1`；同一矩阵 H-15 又负责旧回调 | 实现者可能用旧回调触发归档合并，直接违反 A-7；或误删幂等性验证 | **D33-A**（归档 reducer）、D33-B（fencing） |
| **P-26** | **§20.1 D33-A 测试任务停留在 v6 旧清单，与 §17.10 归属漂移** | v7 §17.10 新增 13 条归 D33-A；§20.1 仍只写 E-01/E-03/B-02/C-01/T1/T3/T7 | 新增测试无人认领，或因「不在任务清单」被漏做 | **D33-A**（类型/归档）、D33-F（集成验收） |
| **P-27** | **`GapInterval` 上下界术语写反，且 N-1/N-2 未声明 uint64 上限的表达限制** | v7 §10.1.1 注释把 `fromSequence` 写成「上界：包含」、`toSequence` 写成「下界：不包含」；N-2 允许 `to=2^64−1` 却未说明序列值 `2^64−1` 无法被包含 | 实现者可能写出反向区间，或用 `to=2^64`/溢出「补齐」最大序列值，导致越界或丢缺口 | **D33-A**（类型与规范化） |

优先级：P-15/P-16/P-17/P-19（事务与门）> P-18/P-03/P-04（完整性）> P-05/P-13（通道）> P-14/P-07（提示与诊断）。P-06/P-10/P-11 不在 D-33 实施范围内；P-20/P-21 属于本版类型与状态收敛，P-22 转入 V-2b，P-23/P-24 由 v7 收敛为判别联合 + 规范化缺口集合，P-25/P-26/P-27 由 v8 收敛为 A-8 边界、§20.1 验收对齐与半开区间边界声明。

---

## 3. 当前状态机（现状，仅用于说明改动对象）

现状是**两层状态 + 两个布尔**，没有单一权威：

| 层 | 载体 | 取值 | 消费门 |
| --- | --- | --- | --- |
| 传输层 | `PushChannel.state`（`models.ts:59-68`） | idle/connecting/recovering/open/reconnecting/resync_required/resyncing/closed/failed | `state === "open"`（`pushChannel.ts:595-611`） |
| 应用层 | `usePlatformConnection.resyncRequired` | true/false | 仅渲染提示，不参与事件门 |
| 完整性 | `usePlatformConnection.historyIncomplete` | true/false | 不参与事件门 |

现状流程（epoch 变化 + 有位置）：

~~~text
Welcome(epoch 变, resync_required=true)
  → restarted: lastSequence=0, grantedChannels=[], onResync(epoch)   // 未接线
  → enterResyncRequired: state=resync_required, onResynchronisationRequired
  → hook: setResyncRequired(true), 清空 events/frames, refresh()
  → refresh 成功: setResyncRequired(false), resumeConsumption()      // 自动确认
  → rebuildFresh: resume_after=0, scope=[], state=resyncing
  → Fresh Welcome: state=open                                        // 直接可消费
~~~

问题：`onResync` 与 `resync_required` 是同一事实的两条路径；`resyncRequired` 与 `state` 可能不一致；`refresh()` 成功被当作业务重建完成；Fresh Welcome 一到就开消费，没有「事务票据 + 通道校验」这一步。


---

## 4. 必须分开的事实与正交问题（P1-2/P1-3 的结构前提）

| 事实 | 载体 | 谁产生 | 何时失效 | 不得混用的例子 |
| --- | --- | --- | --- | --- |
| 位置事实 | `resume_after` + 服务端 `resync_required` | 客户端记录 / 服务端判定 | 恢复被拒、epoch 更换 | 「位置被接受」不等于「业务状态可信」 |
| 会话事实 | `streamGen` + 传输层 state + `connectionId` | 客户端传输层 / 服务端 | 每次新 socket | 「state=open」不等于「事务完成」 |
| 业务事实 | `BusinessStateRecord`（§11） | 客户端控制器 | epoch 更换、重建提交、显式清空 | 「没有位置」不等于「没有业务状态」 |
| 事务事实 | `batch` + `attempt` | 客户端控制器 | 事务提交或被新事务取代 | 「batch 相同」不等于「attempt 相同」 |
| 权威事实 | `epoch` + 完整性记录（§10） | 服务端（epoch）/ 客户端（记录） | epoch 变化使旧 epoch 记录成为历史 | 「服务端 history_complete=true」不覆盖客户端已知丢失 |

### 4.1 六个正交问题的回答（任何实现都必须能分别回答）

1. **位置是否仍可用？** 只由服务端 `resync_required` 与 epoch 决定；客户端不得自证。
2. **这条连接是否还是当前事务的连接？** 由 `streamGen` 与事务票据 `(batch, attempt)` 共同决定。
3. **业务状态是否仍属于当前 epoch 且可继续使用？** 只由 `BusinessStateRecord` 决定（§11）。
4. **本次恢复是否已被授权并提交？** 只由「人工确认 + 当前事务的 Fresh Welcome」决定。
5. **历史是否被证明完整？** 只由完整性记录四态决定；服务端声明只影响服务端维度。
6. **epoch 相同是否意味着业务状态仍有效？** **否**。`epoch` 只标识序列空间，用于排除旧进程的位置/授权/证据；业务状态是否有效只由 `BusinessStateRecord`（§11）判定（§11.0.4）。

### 4.2 组合语义（P1-2/P1-3 的七场景）

先给结论一：**服务端对「有位置且 epoch 不匹配」没有接受分支**（`hub.rs:342-349`），所以不存在「epoch 变了但还能软验证后继续用」的路径；v2 的 revalidating 因此删除。

先给结论二：**`resume_after=0` 只表示「服务端按全新会话接受」，不表示「客户端没有旧业务状态」**；是否直接 steady 由 `BusinessStateRecord` 决定。

| 场景 | 客户端输入 | 服务端结果（依据） | 业务状态判据 | phase | batch/attempt/gen/streamGen | 消费 | UI |
| --- | --- | --- | --- | --- | --- | --- | --- |
| S1 epoch 不变、位置可恢复、业务状态有效 | `resume_after>0`、epoch 相同、`scope` 覆盖；`businessState=valid(cur)` | `UpToDate` 或 `Messages`；`resync=false`；`history_complete=true` | 有效且属于当前 epoch | steady | batch 不变 / attempt 不变 / gen 不变 / streamGen+1 | 是 | 正常；若 `replayed>0` 提示「已恢复 N 条」 |
| S1b 位置被接受、但业务状态不可信 | `resume_after>0`、epoch 相同、服务端接受；`businessState∈{stale,unknown}` | 接受（回放） | 不可信 | rebuilding → awaitingConfirmation | **batch+1** / attempt=1 / gen 不变 / streamGen+1 | 否 | 「需重建业务状态」（文案 1/3） |
| S2 epoch 不变、位置被拒 | 位置 < 保留窗口、`resume_after > last`、或通道范围扩大 | `Unavailable` → `resync=true`（`session.rs:552`） | 不可信（位置已废） | rebuilding → awaitingConfirmation | **batch+1** / attempt=1 / gen 不变 / streamGen+1 | 否 | 文案 1/3；同 epoch **不显示**「更换进程」 |
| S3 epoch 变化 + 旧位置（主路径） | `resume_after>0`、`epoch != server.epoch` | 强制 `Unavailable{oldest:0}` → `resync=true`；`first_available` **无语义** | 旧状态属于旧 epoch ⇒ stale | rebuilding → awaitingConfirmation | **batch+1** / attempt=1 / gen 不变 / streamGen+1 | 否 | 文案 2 + 3 |
| S4a epoch 变化/位置已清 + 无位置 + 旧业务状态 | `resume_after=0`（客户端已清游标或从未有游标），`businessState∈{stale,unknown,valid}` | 必被接受；`resync=false`；`history_complete` 可能 false | **不可证明为空** ⇒ 保守 | **rebuilding → awaitingConfirmation** | **batch+1** / attempt=1 / gen 不变 / streamGen+1 | 否 | 文案 2 + 3；**不得**直接 steady |
| S4b 无位置 + 已证明无业务状态 | `resume_after=0`，`businessState=none`（§11.2 的证明条件） | 必被接受；`resync=false` | 证明为空 | steady（不建事务） | batch 不变 / attempt 不变 / gen 不变 / streamGen+1 | 是 | 「连接已更新」提示，不要求确认 |
| S5 同一事务内再次被拒/epoch 再变 | 同一事务内再收到 `resync=true` | 每次都是 `resync=true` | 保持不可信 | 保持 rebuilding（或 rebuildFailed） | **batch 不变 / attempt+1** / gen 不变 / streamGen+1 | 否 | 文案 1/2 + 「仍在重建」 |
| S6 旧 socket/旧事务迟到帧 | 旧 `streamGen` 或旧 `(batch,attempt)` | 服务端行为无关；客户端必须丢弃 | 不变 | 不迁移 | 全部不变 | 否（丢弃） | 不变 |
| S7 事务期间普通 Welcome | `rebuilding/rebuildFailed/awaitingConfirmation/freshConnecting` 期间收到 W1/W2/W3/W6 | 服务端可能接受普通重连 | 不变 | **不迁移** | 全部不变 | 否 | 不变（可记日志） |

场景规则（实现必须逐条满足）：

- **R-4.2.1** 禁止假设「epoch 变化 → revalidating」。有位置时必拒（S3），无位置时还要看业务状态（S4a/S4b）；不存在第三种。
- **R-4.2.2** 位置被接受**只**证明服务端愿意续传；它不证明业务状态有效（S1b 就是反例），也不证明通道授予。
- **R-4.2.3** S4b 是唯一不需要人工确认的「无位置」路径，且必须同时满足：`businessState=none`、无未提交事务、`resume_after=0`、Welcome 绑定当前 `streamGen`。
- **R-4.2.4** 同一拒绝只允许一个恢复事务：Welcome 与随后的 GoingAway 描述同一事实，`batch` 只在事务创建时递增一次（§8）。
- **R-4.2.5** 客户端不得伪造拒绝原因：`cause` 只能 `unknown`；UI 可基于「是否 epoch 变化、是否位置非法、`first_available` 与 `resume_after` 的关系」给**提示性**推断，并必须标注为客户端推断（§15）。
- **R-4.2.6** 事务期间传输层自动重连不属于事务；它产生的 Welcome 一律按 S7 丢弃，不得推进 phase，也不得推进 sequence。

### 4.3 失效顺序（epoch / batch / attempt / gen / streamGen）

**唯一合法顺序**：

1. 新 socket 建立 → `streamGen + 1`（旧流立即作废）。
2. Welcome 到达：若 epoch 与已记录不同 → 旧 epoch 的完整性记录归档；若存在业务状态则标记 `stale`；**此时不改 batch、不改 gen**。
3. 若本次 Welcome 构成恢复入口（S1b/S2/S3/S4a）→ 创建 RecoveryBatch，`batch + 1`、`attempt = 1`；若已在事务内（S5）→ `batch 不变`、`attempt + 1`。
4. 事务内任何证据失效（再次被拒、epoch 再变、用户重试）→ `attempt + 1`，证据清空。
5. 业务重建提交（人工确认后的 Fresh Welcome 通过校验）→ `gen + 1`、`businessState = valid(newEpoch)`、开消费门。
6. 任何旧 `(batch, attempt, streamGen)` 的异步结果与旧 `(gen, streamGen)` 的业务结果 → 丢弃。

禁止的顺序（测试必须覆盖）：先 `gen+1` 再确认；`batch` 随每次 Welcome 递增；`attempt` 在事务提交后归零（提交后事务结束，新事务重新 batch+1、attempt=1）；用 `batch` 代替 `streamGen` 做帧过滤；epoch 变化时把 `batch` 重置为 0 以「重新开始」。

### 4.4 connectionId 的来源与校验边界（P2）

| 项 | 结论 | 依据 |
| --- | --- | --- |
| 来源 | 服务端在 Welcome 中下发，标识本次会话；客户端只读 | `session.rs:554-564`；`events.proto:216` |
| 用途 | 日志关联、诊断、UI 排障；**不参与**位置可用性、业务完整性、恢复授权 | 本设计不引入基于 connectionId 的状态 |
| 传递 | 记录在传输层连接上下文；不写入 Hello，不作为 `resume_scope`/`epoch` 的替代 | Hello 无对应字段 |
| 校验 | 不得用 connectionId 判断「是否同一实例」或「epoch 是否连续」 | L3；V-1 |
| 变化 | 每次 Welcome 都可能不同；变化本身不触发迁移，也不清除完整性记录 | I-2、§10 |

---

## 5. 目标状态机（RecoveryPhase，八态）

### 5.1 状态定义

RecoveryPhase 是恢复协调器（RecoveryController）的权威状态，不是传输层状态，也不是 React state。它是 `models.ts` 的纯类型 + reducer，不依赖 React。

除 phase 外，控制器还维护：`businessState`（§11）、`integrity`（§10.1.1 的 `IntegrityRecord`）、`batch`、`attempt`、`gen`、`streamGen`、`observedEpoch`（opaque 字符串，类型见 §11.0）、`epochVerified`、`finalTicketVerified`、`pendingRecoveryTxn`、`freshChannels`（四态，唯一定义见 §5.1.1）、`txnTicket`（当前 Fresh 连接等待的 `(batch, attempt)`）。字段语义（实现必须逐条一致，不得另造含义）：

| 字段 | 唯一含义 | 置真条件 | 置假/失效条件 |
| --- | --- | --- | --- |
| `observedEpoch` | 当前记录的服务端 epoch 标签（不透明字符串） | 收到合法 Welcome 且通过 §11.0.2 校验 | epoch 缺失/解码失败 → 置 null 且 `epochVerified=false` |
| `epochVerified` | 「当前 `observedEpoch` 是通过校验的标签」，**不是**「epoch 相同」的证明 | Welcome 的 epoch 非空、类型正确、可逐字节比较 | 新 Welcome 的 epoch 校验失败；或 epoch 变化后重校验未完成 |
| `finalTicketVerified` | 「本次提交所依赖的票据已绑定并验证通过；若该路径无票据需求，则等价为已满足」 | `W4` 匹配 `txnTicket`（§7.3 V1/V4）；或 §5.4.1 P-1/P-3 的「无票据」路径原子置真 | 票据不匹配、epoch 变化（V2 失败）、事务被取代 |
| `pendingRecoveryTxn` | 「存在尚未提交或放弃的恢复事务」 | 进入 rebuilding/freshConnecting | 事务提交（T12）或转 fatal/stopped |
| `freshChannels` | 本次 Fresh Welcome 的通道结论（四态） | 见 §5.1.1 F-5 | epoch 变化即作废（§10.5 C-9） |
| `integrity` | 完整性记录，**必须携带 epoch**（§10.1.1） | Welcome/ReplayComplete 判定后写入 | 见 §10.2（epoch 变化归档、旧回调丢弃） |

**`finalTicketVerified` 不是「通道已验证」，也不表示票据曾经存在**：首次连接没有票据，仍必须显式置真，否则消费门永远不会打开；这是状态字段，不是协议字段。

| 状态 | 定义 | 进入条件 | 退出 |
| --- | --- | --- | --- |
| idle | 无连接、无恢复上下文 | 初值；用户断开后 | Welcome 合法（S4b）→ steady；Welcome + 旧业务状态（S4a）→ rebuilding |
| steady | **唯一允许消费的稳态**：当前 epoch 已记录且已验证、业务状态 `valid`、传输层 open、`streamGen` 与当前流一致、`freshChannels ∈ {verified, degraded}`、无完整性阻断、无未完成恢复事务（§5.5） | 首连 S4b；S1（位置被接受且业务状态有效）；事务提交（T12） | 收到恢复入口（S1b/S2/S3）→ rebuilding；用户停止 → stopped；致命 → fatal |
| rebuilding | 已接受重建决定，正在收集**重建前证据**（unary 预检 + 本地重建完成 + epoch/attempt 归属）；通道结论尚未可知 | S Cron入口（T4/T5/T17） | 证据齐备 → awaitingConfirmation；失败/超时 → rebuildFailed；用户停止 → stopped |
| rebuildFailed | 事务失败，保留失败原因，等待用户重试；**不可消费、不可确认** | 预检失败/超时 | 用户重试 → rebuilding（同 batch，attempt+1）；用户停止 → stopped；再次被拒 → rebuilding（同 batch） |
| awaitingConfirmation | 重建前证据齐备，等待用户确认；**`freshChannels = unverified` 是本状态的正常取值（§5.1.1）**；**不可消费** | rebuilding 成功 | 用户确认 → freshConnecting；用户重试 → rebuilding（同 batch）；epoch 再变 → rebuilding（同 batch） |
| freshConnecting | 用户已确认，正以 `resume_after=0`、`resume_scope=[]` 建立 Fresh 连接，并在等绑定票据的 Fresh Welcome | 用户确认（T11） | Fresh Welcome 通过校验 → steady（gen+1）；必需通道缺失 → fatal；用户停止 → stopped |
| fatal | 不可自动恢复（协议不兼容、必需通道缺失即 `freshChannels=missingRequired`、连续拒绝超限、Fresh Welcome 绑定/协议违例） | 上述条件 | 仅用户手动「重新连接」→ idle |
| stopped | 用户主动停止/页面卸载 | 用户停止 | 仅用户手动重连 → idle |

设计说明：

- **为什么没有 revalidating**：服务端对「有位置 + epoch 不匹配」没有接受分支（§1.2），「epoch 变化但仍 steady」在协议上不可达。
- **rebuilding 与 rebuildFailed 的区别**：前者事务进行中（不可重试），后者事务已失败（可重试、可看原因）；两者都不可消费。
- **awaitingConfirmation 与 v3 的区别**：本状态只保证「重建前证据齐备」，**不保证通道授予**；通道结论属于 freshConnecting 阶段。
- **steady 的消费谓词**不是单一 boolean（§5.5）。

### 5.1.1 `freshChannels` 的唯一状态模型

`freshChannels` 只描述「本次 Fresh Welcome 的通道授权结论」，与历史完整性（§10）无关。全文只允许以下四值（旧稿的第五种表述一律删除）：

| 状态 | 含义 | 允许消费 | 可达 phase |
| --- | --- | --- | --- |
| `unverified` | 尚未收到并验证本次 Fresh Welcome 的通道授权 | 否 | awaitingConfirmation、freshConnecting |
| `verified` | 必需通道 `{SYSTEM, HEALTH}` 满足，且可选通道 `{LOG}` 也满足 | 是 | steady |
| `degraded` | 必需通道满足，可选通道 `{LOG}` 缺失 | 是（只提示，不影响完整性、不记缺口） | steady |
| `missingRequired` | 必需通道缺失 | **否**，进入 fatal，永不提交业务快照 | fatal |

规则：

- **F-1 四值互斥且穷尽**。不得出现「部分验证」「通道缺失但不 fatal」「degraded 记作 gap」等第五种含义。
- **F-2 `unverified` 不得被读成「可选通道缺失」**；`degraded` 也不得被读成「未验证」。
- **F-3 判定只用 Fresh Welcome 的 `channels` 字段**（C-1）。unary、`history_complete`、`replayed_from`、旧 `grantedChannels` 都不参与（C-2）。
- **F-4 `verified` 与 `degraded` 的消费权限完全相同**；二者都不证明服务端历史完整（§10 独立判定）。
- **F-5 迁移唯一路径**：确认时置 `unverified` → Fresh Welcome 通过必需通道校验后置 `verified`（LOG 也在）或 `degraded`（LOG 缺）→ 必需缺失置 `missingRequired` 并转 fatal。epoch 变化时旧通道结论作废（§8.4）。

### 5.2 状态权限矩阵（reducer 逐格实现）

列含义：A 消费事件并计入业务状态；B 事务外普通 Refresh（unary 只读查询）；C 事务内预检；D 用户确认；E 更新业务状态；F 接受健康流结果；G 重试重建事务；H 发起 Fresh 连接。

| 状态 | A 消费 | B 普通Refresh | C 事务内预检 | D 用户确认 | E 更新业务状态 | F 接受健康流 | G 重试 | H Fresh |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| idle | 否 | 是 | 否 | 否 | 否 | 否 | 否 | 否 |
| steady | **是** | 是 | 否 | 否 | **是** | **是** | 否 | 否 |
| rebuilding | 否 | 否 | **是** | 否 | 否 | 否 | 否（进行中） | 否 |
| rebuildFailed | 否 | 是 | **是** | 否 | 否 | 否 | **是** | 否 |
| awaitingConfirmation | 否 | 否 | 否（证据冻结） | **是** | 否 | 否 | 是（同 batch） | 否 |
| freshConnecting | 否 | 否 | 否 | 否 | 否 | 否 | 否 | **是**（仅本次票据） |
| fatal | 否 | 是 | 否 | 否 | 否 | 否 | 否 | 否（仅手动重连） |
| stopped | 否 | 否 | 否 | 否 | 否 | 否 | 否 | 否 |

实现要求：

- 矩阵由单点判定函数实现（`canConsume(phase)`、`canProbe(phase)`、`canConfirm(phase, batch, attempt)`、`canApplyHealth(phase, streamGen)`、`canOpenFresh(phase, ticket)`），禁止在组件或回调里散落条件。
- `awaitingConfirmation` 禁止事务内预检：用户确认的必须是冻结的证据集，探测结果不得在两批之间串用。
- `steady` 的 A/E/F 仍要满足传输层 open、`streamGen` 一致、`businessState=valid(currentEpoch)`、`freshChannels ∈ {verified, degraded}`；全部条件以 §5.5 为唯一来源。
- `freshConnecting` 的 H 只允许一次，票据为 `(batch, attempt)`；第二次确认或第二次 Fresh 必须因 phase/票据不匹配被拒。

### 5.3 状态图

~~~text
idle ──Welcome ok + bs=none──▶ steady
idle ──Welcome ok + bs≠none──▶ rebuilding ──evidence ok──▶ awaitingConfirmation
steady ──恢复入口(S1b/S2/S3)──▶ rebuilding            │                    │
rebuilding ──fail/timeout──▶ rebuildFailed            │                    │
rebuildFailed/awaiting ──retry（同 batch）──▶ rebuilding                    │
awaiting ──用户确认──▶ freshConnecting ──Fresh Welcome 通过──▶ steady（gen+1）
freshConnecting ──必需通道缺失/绑定失败──▶ fatal
任意态 ──用户停止──▶ stopped      任意态 ──致命──▶ fatal      任意态 ──用户重连──▶ idle
~~~

### 5.4 迁移表（事件 → 迁移，完整）

| # | 当前 phase | 事件 | 新 phase | 动作 | 不变量 |
| --- | --- | --- | --- | --- | --- |
| T1 | idle | Welcome 合法（分类必须为 `W2`）、`resume_after=0`、`bs=none` | steady | **同一临界区原子提交**（§5.4.1 P-1）：`epochVerified=true`、`finalTicketVerified=true`（无票据路径）、`freshChannels=verified`（LOG 在）或 `degraded`（LOG 缺）、`observedEpoch=首个记录值`、`integrity=IntegrityRecord{epoch=observedEpoch}`（`verified` 或 `unproven`）、`batch=0`、`attempt=0`、`gen=0`、`streamGen` 已在 socket 建立时 +1、`pendingRecoveryTxn=false`；全部完成后才开消费门 | I-1、I-17、I-26、I-27 |
| T2 | idle | Welcome 合法、`resume_after=0`、`bs∈{stale,unknown,valid}` | rebuilding | **batch=1、attempt=1**；开始重建前证据收集 | I-17、I-19 |
| T3 | steady | Welcome 合法、`resume_after>0`、`bs=valid(cur)`、`resync=false` | steady | 记录 epoch/完整性；续传；gen 不变 | I-1、I-16 |
| T4 | steady | Welcome 合法、`resume_after>0`、`bs≠valid(cur)`、`resync=false` | rebuilding | **batch+1、attempt=1**；业务状态不可信 | I-16、I-19 |
| T5 | steady/首次连接即被拒 | Welcome 或 GoingAway 带 `resync=true` | rebuilding | **batch+1、attempt=1**；清业务状态标记 stale | I-3、I-5 |
| T6 | rebuilding | 再次收到 `resync=true`（同 epoch 或 epoch 再变） | rebuilding | **batch 不变、attempt+1**；证据作废；观察新 epoch | I-5、I-10 |
| T7 | rebuilding | 证据齐备（预检成功、本地重建完成、epoch 已记录、attempt 匹配） | awaitingConfirmation | 冻结证据；`freshChannels=unverified`；生成确认摘要 | I-6、I-13 |
| T8 | rebuilding | 预检失败/超时/本地重建失败 | rebuildFailed | 记录原因；保留 batch/attempt | I-6 |
| T9 | rebuildFailed | 用户重试 | rebuilding | 同 batch、**attempt+1**；证据重收 | I-5 |
| T10 | awaitingConfirmation | 用户重试 | rebuilding | 同 batch、**attempt+1**；证据作废 | I-5 |
| T11 | awaitingConfirmation | 用户确认 | freshConnecting | 记录 `txnTicket=(batch, attempt)`；置 `freshChannels=unverified`；关闭旧 socket | I-7、I-13 |
| T12 | freshConnecting | Fresh Welcome 绑定票据、必需通道满足 | steady | **同一临界区**：`epochVerified=true`、`finalTicketVerified=true`、**gen+1**、`bs=valid(newEpoch)`、`freshChannels=verified`（LOG 在）或 `degraded`（LOG 缺）、完整性初始化为 `verified`/`unproven`（§10.3）、开消费门 | I-8、I-9、I-14、I-20、I-23 |
| T13 | freshConnecting | Fresh Welcome 绑定票据、必需通道缺失 | fatal | `freshChannels=missingRequired`；不提交 gen；不消费 | I-14、I-15 |
| T14 | 任一事务态 | 普通 Welcome（W1/W2/W3/W6） | 不迁移 | 丢弃并记日志；不推进 sequence | I-14、I-18 |
| T15 | 任意 | 旧 `streamGen` 的 Welcome/Event | 不迁移 | 丢弃并记日志 | I-2、I-11 |
| T16 | freshConnecting | Fresh Welcome 绑定不匹配（`batch/attempt/streamGen` 任一不符） | 不迁移 | 丢弃；等待正确的绑定 Welcome 或超时 → rebuildFailed | I-14 |
| T17 | steady/connecting | Welcome 合法、`resume_after=0`、`bs≠none`（S4a） | rebuilding | **batch+1、attempt=1** | I-17 |
| T18 | freshConnecting | Fresh Welcome 与首条 Event 连续到达 | steady（随后消费） | 提交必须在处理首条 Event 之前完成（同一临界区） | I-14、I-20 |
| T19 | stopped/fatal | 任何迟到帧/迟到回调 | 不迁移 | 丢弃；不提交任何待定结果 | I-12 |
| T20 | rebuilding/rebuildFailed | 连续拒绝超过 `maxResyncAttempts` | fatal | 记录原因 | I-12 |
| T21 | steady/freshConnecting | 同一 `streamGen` 的重复 Welcome | 不迁移 | 忽略重复（幂等），不重复提交 | I-14 |

#### 5.4.1 三条连接路径的完整初始化契约（P1-1）

三条路径是**全部**能进入 `steady` 的路径；任何第四条路径都必须先改本节。三者共用同一个消费谓词（§5.5），本节只规定**字段如何被合法赋值**，不新增消费判断。

| 字段/结论 | P-1 首次 Fresh 欢迎（`W2`，T1，S4b） | P-2 恢复 Fresh 欢迎（`W4`，T12，人工确认后） | P-3 普通续传欢迎（`W1`，T3，S1） |
| --- | --- | --- | --- |
| 初始 phase | `idle` | `freshConnecting` | `steady`（或首连后已 steady） |
| 输入事件 | 页面装载后首个 socket 的 Welcome | 用户确认 → 新建 Fresh socket → 绑定 Welcome | 传输层重连（含自动重连）后的 Welcome |
| Welcome 分类（§1.2.1） | `W2` | `W4`（不匹配则 `W5`→T16；事务态普通欢迎为 `W6`→T14） | `W1`（`W3` 走 T5、`W6` 丢弃） |
| epoch 校验 | 必须非空、类型合法、可逐字节比较；**无既有标签可比较**，只允许登记为 `observedEpoch`；失败 → `epoch_unverified` → fatal F-17 | 必须非空且与服务端一致（§7.3 V2：与 `observedEpoch` 逐字节相等）；失败 → 票据提交失败，回 `rebuilding` | 必须非空；与记录**相等**则继续，**不等**则按 S3 转 `rebuilding`（本路径不提交、不消费） |
| `epochVerified` | `true`（原子提交时置） | `true`（V2 通过后置） | 保持 `true`；新 Welcome 校验失败则置 `false` 并阻断消费 |
| final ticket 校验 | 无票据需求 → `finalTicketVerified=true`（§5.1 语义） | Welcome 所在 socket 必须就是票据绑定的 Fresh socket：`streamGen`、`batch`、`attempt` 与 `txnTicket` 全部一致（三者均为客户端字段，Welcome 不回显；§7.3 V1/V4）；否则 → `rebuilding` | 无票据需求 → 保持既有 `true`；不得因重连把它置假 |
| 通道校验 | 用**本 Welcome** 的 `channels`；必需 `{SYSTEM, HEALTH}` 缺失 → `missingRequired` → fatal（不提交、不消费）；`LOG` 缺失 → `degraded` | 同 P-1（仅此一次，C-4） | 不重新强校验（C-4）；只记录 diff，沿用同 epoch 既有 `freshChannels` |
| `businessState` | `none`（§11.2 已证明）→ 提交 `valid(newEpoch)` | 确认前为 `stale` → 提交 `valid(newEpoch)` | 保持 `valid(cur)`；不重建、不重放业务快照 |
| `integrity` | 构造 `IntegrityRecord{kind: unproven\|verified, epoch: observedEpoch 非空, gaps: []}`（§10.1.1）：`history_complete=true` → `verified`，`false` → `unproven`；不得带旧缺口 | 同 P-1，但必须**先归档旧 epoch 记录（含全部缺口区间）再写新记录**（I-27 原子） | 仅同 epoch：`history_complete=true` 可把 `unproven→verified`（`gaps` 必须为空）；不得清除 `local_gap` 或其中任一区间 |
| `batch` / `attempt` | `0 / 0`（无事务） | 沿用事务内值；提交后**不归零**（B-4） | 全部不变 |
| `gen` | `0` | **`g→g+1`**（提交时） | 不变 |
| `streamGen` | socket 建立时已 `+1` | Fresh socket 建立时已 `+1` | 重连 socket 建立时已 `+1` |
| `pendingRecoveryTxn` | `false` | 提交后置 `false` | 保持 `false` |
| 允许进入 steady | 是，但仅当上表全部字段已原子提交 | 是（V1–V5 全通过） | 仅当 §5.5 谓词全满足；否则保持/进入 `rebuilding` |
| 允许消费 | 提交前**否**，提交后按谓词 | 提交前**否**，提交后按谓词 | 按谓词（谓词不满足即不得消费） |
| UI 提示 / 回调 | 「连接已更新」；不显示纪元变化；完整性未证明时显示 degraded | 文案 3 → 正常；显示已恢复 | 正常；同一 epoch 不显示「纪元变化」（E-11） |

规则：

- **P-1**：首次连接**不得**为满足谓词而虚构服务端字段；`epochVerified`/`finalTicketVerified` 是本设计新增的控制器字段，不是 Welcome 字段。
- **P-2**：恢复 Fresh 必须存在人工确认记录（I-4）；没有确认记录就出现的 `W4` 视为协议违例 → fatal。
- **P-3**：普通 Welcome 在恢复事务期间一律丢弃（R-4.2.6、T14）；事务结束后才允许作为 P-3 处理。
- **P-4**：三条路径都**不允许**以「phase 已等于 steady」为由跳过谓词；`phase=steady ∧ ¬canConsume` 是合法的（例如完整性阻断、旧 `streamGen`、通道 `unverified`）。
- **P-5**：`freshConnecting` 期间收到任何非 `W4` 的 Welcome（含 `W1/W2/W3/W6`）一律丢弃，**不得提前开消费门**，也不得提前提交 epoch/通道/完整性。

### 5.5 消费谓词（唯一实现）

~~~text
canConsume(event, controller) =
     phase === "steady"
  && transportState === "open"
  && event.streamGen === controller.streamGen
  && controller.epochVerified === true                 // §13 第 7 步
  && controller.finalTicketVerified === true           // §13 第 6、9 步，绑定当前 (batch, attempt)
  && controller.businessState.kind === "valid"
  && controller.businessState.epoch === controller.observedEpoch
  && controller.integrity.epoch === controller.observedEpoch   // P1-3：记录必须属于当前 epoch
  && controller.integrity.kind !== "epoch_unverified"
  && controller.freshChannels ∈ {"verified", "degraded"}
  && controller.pendingRecoveryTxn === false
~~~

其中：

- **这是全文唯一来源**。§5.2 的 A/E/F 三列、§7.3、§10.5、§13、§14、§17 只能引用它，不得复制变体、不得增删条件。
- `epochVerified`、`finalTicketVerified`、`pendingRecoveryTxn` 是控制器字段（§5.1）；它们分别对应「epoch 已验证」「当前票据已绑定并验证（或该路径无票据需求）」「无未完成恢复事务」。
- `integrity.epoch === observedEpoch` 是**逐字节相等**（§11.0.2）：epoch 相等只表示标签匹配（§11.0.4.1），但完整性记录**必须**与该标签绑定，否则视为 `epoch_unverified`（§10.2、F-17）。
- 三条进入 steady 的路径（§5.4.1）都不允许跳过上述任一条件；`phase=steady` 是必要的，但不是充分的，也不等于可消费。
- `integrity.kind === "epoch_unverified"` 阻断消费（§10.1）；`unproven` / `local_gap` 只影响提示（§10.4）。
- `unverified` **永远不满足**：它只出现在 awaitingConfirmation 与 freshConnecting，而这两态 phase 不是 steady，故门本身也不开。
- `missingRequired` 也不满足，但它本应已迁移到 fatal（§5.1.1 F-5）；若在 steady 观察到它，视为实现缺陷（I-10、I-25）。
- 任何新增的非完整来源，必须先在 §10 登记再实现；通道状态与完整性状态互不推导（§10.5）。
- `integrity.epoch === observedEpoch` 在 `epoch_unverified` 上恒为 `false`（`epoch=null`，§10.1.1），因此该 kind 同时被 epoch 条件与 kind 条件双重阻断；实现不得把其中任一条件删成「靠另一个分支兜底」。
- **缺口集合不参与谓词**：`local_gap` 无论 `gaps` 含 1 个还是 N 个区间，消费权限都与 `unproven` 相同；禁止以「gaps 为空/非空/区间数」作为第二套消费判断（§10.1.1 R-8、I-29）。
- `epoch_unverified` **不得被任何 Welcome/ReplayComplete/history_complete 就地修复**；唯一恢复路径是用户手动重连产生新 Welcome（F-17），且恢复后必须新建合法记录（§10.1.1 R-3）。
- **记录不存在时不消费**：`controller.integrity` 为 `undefined`/`null` 时谓词为 `false`（`integrity.epoch` 与 `kind` 条件都不成立）。Fresh 初始化必须在同一临界区写入业务状态、完整性记录、票据与通道字段（§13），不允许「先 steady 再补记录」。

### 5.6 用户停止、断开与取消重建

- 不提供「取消重建」按钮（产品决策）。用户在 rebuilding/awaitingConfirmation 期间只能「断开连接」（→ stopped）或「重试」（rebuildFailed/awaitingConfirmation 可用）。
- 断开后：不保留待确认证据与票据；恢复连接即从 idle 重新开始（新一轮 Welcome 判定）。
- 页面卸载等同停止：所有未提交的 batch/attempt/gen 结果作废。
- **业务状态不因停止而自动变为 `none`**：页面仍在内存中时，停止只是隔离；只有「新页面装载且无持久化」才可证明 `none`（§11.2）。


---

## 6. 不变量（I-1 – I-30）

以下不变量是设计契约，任何实现与测试必须可追溯到至少一条。

| # | 不变量 | 违反后果 |
| --- | --- | --- |
| I-1 | 恢复 phase 只由 RecoveryController 的 reducer 迁移；传输层与 UI 不得直接改写 phase | 状态机失去权威，出现「open 即可用」 |
| I-2 | `streamGen` 单调递增，每次新 socket 恰 +1；旧 `streamGen` 的一切帧与回调作废 | 旧 socket 迟到帧覆盖新状态（C-18） |
| I-3 | `epoch` 只能由服务端 Welcome 提供；客户端不得由 `resume_after`、`connectionId` 或时间推断 | 伪造权威，掩盖进程更换 |
| I-4 | 恢复授权唯一来源是**人工确认**；禁止自动确认、定时确认、由 unary 成功触发的确认 | 现有 `usePlatformConnection.ts:181-190` 的自动确认必须修复 |
| I-5 | `batch` 只在事务创建时 +1；`attempt` 只在「同一 batch 内证据失效/重试」时 +1；**禁止用 `batch` 过滤同一事务内不同 attempt 的异步结果** | 旧 attempt 回调覆盖新 attempt |
| I-6 | 重建前证据只允许：unary 预检结果、本地业务状态重建完成、本地条件（epoch 已记录、无未提交事务）；**不得声称任何通道授予结论** | P1-1 循环依赖 |
| I-7 | 「用户确认」= 授权发起 Fresh 连接，**不等于**通道已验证；确认时 `freshChannels=unverified` 是合法状态 | UI 与测试误判 |
| I-8 | Fresh 连接必须同时满足：`resume_after=0`、`resume_scope=[]`、新建 socket、`streamGen` 已 +1 | 复用了旧连接，Fresh 语义被破坏 |
| I-9 | Fresh Welcome 必须绑定 `txnTicket=(batch, attempt)` 与当前 `streamGen`；任一不符即丢弃 | P1-2 迟到 Welcome |
| I-10 | 必需通道（`SYSTEM`、`HEALTH`）缺失时**必须**进入 fatal；任何路径不得短暂开放消费 | 以不完整能力消费 |
| I-11 | 旧 `(streamGen)` 或旧 `(batch, attempt)` 或旧 `gen` 的异步结果不得写入当前状态（比较后应用，不匹配即丢弃） | 状态回退 |
| I-12 | `stopped`/`fatal` 之后不得提交任何待定结果；待确认票据与证据一律作废 | 已停止后仍提交 |
| I-13 | `awaitingConfirmation` 携带 `freshChannels=unverified` 是**正常且唯一**的取值；该状态不对通道作任何断言 | 循环依赖或假装已验证 |
| I-14 | 只有「人工确认后的、绑定当前事务票据、通过 §7.3 全部校验」的 Fresh Welcome 才可提交 `gen+1` 与开消费门 | 绕过恢复提交 |
| I-15 | 可选通道（`LOG`）缺失按 degraded 处理：可消费但必须显式标记，且不得写入「数据完整」；`MARKET/ORDERS` 未启用，不参与判定 | 伪装完整 |
| I-16 | `businessState=valid` 必须同时满足「来源可证明」且「`epoch === observedEpoch`」；缺一即非 valid | 用旧 epoch 状态消费 |
| I-17 | `resume_after=0` **不**证明「无旧业务状态」；只有 §11.2 的 `none` 证明成立时才可直接 steady | P1-3 证据不足 |
| I-18 | 事务态（`rebuilding/rebuildFailed/awaitingConfirmation/freshConnecting`）期间，普通 Welcome（W1/W2/W3/W6）一律不迁移、不推进 sequence | P1-2 绕过 |
| I-19 | 即使位置被接受（`resync=false`），只要业务状态不可信，仍必须重建并人工确认 | S1b 漏洞 |
| I-20 | 提交必须先于消费：Fresh Welcome 与首条 Event 连续到达时，提交在**同一临界区**内先完成，之后才允许处理首条 Event | 首条事件被丢弃或半提交 |
| I-21 | 完整性记录按 epoch 归属；epoch 变化只能把旧记录归档为「历史」，不得把旧 `verified` 直接搬给新 epoch | 跨 epoch 继承完整性 |
| I-22 | `local_gap` 一旦记录即不可被 Fresh Welcome、普通重连、unary 预检或服务端 `history_complete=true` 清除；只能随 epoch 归档 | 丢失已知缺口 |
| I-23 | `epoch` 是 opaque `string \| null`；只允许逐字节相等比较；禁止解析、排序、`<`/`>`、`parseInt`、伪造默认值（§11.0.2） | 按数字比较/排序导致误判，或空值被补成假 epoch |
| I-24 | epoch 缺失、空串或解码失败 ⇒ `epoch_unverified` ⇒ fatal（F-17）；消费谓词必须要求 `epochVerified === true` | 「无法证明」被当作「可以继续」 |
| I-25 | `freshChannels` 只有 §5.1.1 四态；`unverified`/`missingRequired` 永不开放消费；`degraded` 不得解释为历史不完整 | 第五种状态或伪造消费门 |
| I-26 | `epoch` 相等只表示**协议标签匹配**：不得据此推出实例身份、序列空间唯一、业务状态有效或历史完整（§11.0.4、§11.0.4.1）；任何一处推导越界都是缺陷 | 伪造安全证明 |
| I-27 | `integrity` 必须是 `IntegrityRecord` 且携带 `epoch`；记录只能绑定当前 `observedEpoch`，epoch 变化时必须**先归档旧记录、再写新记录**（同一临界区），旧记录的异步结果（ReplayComplete/完整性回调）不得写入当前状态 | 实例/代次污染 |
| I-28 | 消费谓词必须同时检查 `integrity.epoch === observedEpoch` 与 `epochVerified`、`finalTicketVerified`、`pendingRecoveryTxn`；`phase=steady` 不得单独作为消费依据（§5.5、§5.4.1 P-4） | 提前消费 |
| I-29 | `IntegrityRecord` 的 `kind` 与 `epoch` 是判别联合：`unproven/verified/local_gap` 的 `epoch` 必须是**非空** `EpochTag`（空串永不合法）；`epoch_unverified` 的 `epoch` 必须是 `null` 且 `reason` 必填；`epoch_unverified` 不得被转换为 `unproven/verified`，缺口集合不参与消费判定 | 空串冒充 epoch、静默恢复、第二套消费门 |
| I-30 | `local_gap.gaps` 与 `integrityHistory[].gaps` 必须是 §10.1.2 的规范形：有序、互不重叠、互不相邻；规范化幂等；只允许合并重叠/相邻区间，禁止把不连续区间扩大合并；归档必须保留该 epoch 的全部区间 | 丢失缺口、伪造缺口、历史不一致 |

---

## 7. 人工确认契约（P1-1）

### 7.1 重建前证据（确认的前置条件，只允许这五类）

| 编号 | 证据 | 允许来源 | 能证明 | **不能**证明 |
| --- | --- | --- | --- | --- |
| E1 | 当前 epoch 已由本次 Welcome 记录，且绑定当前 `streamGen` | 传输层 Welcome | 服务端身份已确定 | 通道授予、业务状态 |
| E2 | unary 预检成功：`getVersion`/`negotiate`/`getHealth` 均成功（`usePlatformConnection.ts:166-198`） | unary（`system.proto:98-111`） | 服务可达、协议版本可协商、后端健康 | **通道授予**（`NegotiateResponse` 无 channels 字段） |
| E3 | 本地业务状态已按目标 epoch 重建完成，旧状态已标记 `stale` 并隔离 | 客户端控制器 | 本地状态不再引用旧 epoch | 服务端历史完整性 |
| E4 | 无未提交事务：当前只有本事务 `(batch, attempt)`，无并行 attempt 存活 | 客户端控制器 | 提交时无竞争 | 服务端是否还会拒绝 |
| E5 | 传输层已建立新 socket 且 `streamGen` 已递增，旧 socket 已关闭 | 客户端传输层 | 下一次 Welcome 可绑定 | 通道授予 |

**禁止**：把 `resync_required=false`、`history_complete=true`、`replayed_from`、`connectionId`、unary 成功、旧 `grantedChannels` 中的任何一项当作「通道已验证」。旧 `grantedChannels` 属于旧 epoch，只能用于展示历史，不参与 E1–E5 的判定。

### 7.2 「确认」授权什么、不授权什么

| 用户点击「重建并继续」表示 | 不表示 |
| --- | --- |
| 授权客户端发起一次 Fresh 连接（`resume_after=0`、`resume_scope=[]`、新 socket） | 通道已被验证 |
| 接受旧业务状态作废、接受可能的历史缺口 | 服务端一定允许 Fresh |
| 授权提交后以新 epoch 重开消费门 | 新 epoch 一定与旧 epoch 不同 |
| 接受 Fresh 失败时进入 fatal 或 rebuildFailed | 一定会恢复成功 |

### 7.3 Fresh Welcome 后的校验（V1–V5）

| 编号 | 校验 | 依据 | 失败动作 |
| --- | --- | --- | --- |
| V1 | 票据绑定：Welcome 所属连接必须是本次 Fresh 新建的 socket，`streamGen` 与票据一致，`batch/attempt` 与 `txnTicket` 一致 | I-9 | 丢弃该 Welcome（T16）；超时 → rebuildFailed |
| V2 | epoch 一致：Welcome.epoch 与 E1 记录一致；若不同则视为**新事务**（不得提交本次票据） | R-4.2.1 | 回到 rebuilding（同 batch、attempt+1） |
| V3 | 必需通道：`channels ⊇ {SYSTEM, HEALTH}`（`channels.rs:17-22` 默认集） | I-10 | `freshChannels=missingRequired` → fatal（T13） |
| V4 | `resync_required=false`：Fresh 请求被接受 | I-8 | 非 false 视为绑定失败，丢弃 |
| V5 | 首条 Event 的 `streamGen` 与提交一致，且提交先于消费 | I-20 | 丢弃并记录协议违例 |

通过 V1–V5 后按 §5.4 T12 提交：`gen+1`、`businessState=valid(newEpoch)`、`freshChannels=verified`（或 degraded，见 §10.5）、开消费门。

### 7.4 确认阶段失败迁移

| 失败点 | 目标 phase | 是否可重试 | 说明 |
| --- | --- | --- | --- |
| Fresh socket 建立失败 | rebuildFailed | 是（新 attempt） | 网络层问题，不代表通道缺失 |
| Fresh Welcome 超时 | rebuildFailed | 是 | 记录超时；不得自动重发 Fresh |
| 票据/streamGen 不匹配 | 保持 freshConnecting（丢弃） | 超时后 rebuildFailed | 迟到 Welcome |
| epoch 与 E1 不一致 | rebuilding（同 batch，attempt+1） | 是 | 视为新事务事实 |
| 必需通道缺失 | **fatal** | 否（只能手动重连） | 绝不短暂开消费 |
| 可选通道缺失 | steady（degraded） | — | 显式标记，不伪装完整 |
| `resync_required=true` | rebuildFailed | 是 | 视为绑定/协议异常 |

### 7.5 禁止自动确认

现状：`usePlatformConnection.ts:181-190` 在 unary 刷新成功且 `resyncPending` 时自动 `setResyncRequired(false)+resumeConsumption()`。这使「用户尚未决定」被当作「已确认」。

v4 规则：

- 任何自动触发的 `resumeConsumption()` 都违反 I-4。
- D33-B 必须删除该自动路径，改为「仅展示重建前证据 + 等待用户确认」。
- 测试 C-18 的期望必须从「自动恢复并继续」改为「停在 awaitingConfirmation，未消费，未 `gen+1`」（§16）。

---

## 8. 统一 fencing（P1-5）

### 8.1 四个代次字段的唯一含义

| 字段 | 含义 | 作用域 | 递增时机 | 失效/作废时机 | 谁可写 |
| --- | --- | --- | --- | --- | --- |
| `streamGen` | 传输层「流代次」：一次 socket 生命周期 | 连接层 | 每次新建 socket（含普通重连、Fresh） | 该 socket 关闭即作废 | 传输层 |
| `batch` | 恢复事务代次：一次「重建决定」 | 恢复事务 | **仅在创建新事务时 +1**（S1b/S2/S3/S4a/T5/T17） | 事务提交或被新事务取代 | 控制器 |
| `attempt` | 同一 `batch` 内的证据/尝试代次 | 恢复事务内 | 同一 batch 内证据失效、用户重试、再次被拒 | 事务提交或新 batch | 控制器 |
| `gen` | 业务状态代次：已提交的业务快照 | 业务状态 | **仅在提交时 +1**（T12） | 永不回退；旧 `gen` 结果一律丢弃 | 控制器 |

### 8.2 唯一 fencing key（全文必须使用同一组）

~~~text
frame/event   → { streamGen }
welcome       → { streamGen, batch, attempt }      // 事务期必须全部匹配；非事务期只校验 streamGen
async callback(unary/poll/health) → { streamGen, batch, attempt }
business result(applyState)       → { streamGen, gen }
~~~

判定函数（单点实现）：

~~~text
isFresh(frame)       = frame.streamGen === currentStreamGen
isTxnFrame(w)        = isFresh(w) && w.batch === batch && w.attempt === attempt
isCurrentCallback(r) = isFresh(r) && r.batch === batch && r.attempt === attempt
isCurrentBusiness(r) = isFresh(r) && r.gen === gen
~~~

**epoch 不进任何 fencing key**（P1-3）：epoch 不是每帧都携带的字段，若把它塞进 key 就会出现「无法比较即丢弃」的死锁。旧 epoch 结果的隔离由**代次传递**保证——epoch 变化必然意味着新 socket，而新 socket 建立即 `streamGen+1`，所以旧 epoch 的所有帧与回调必然 `isFresh=false`。因此：**禁止用 epoch 相等替代 streamGen 比较**，也**禁止**在 streamGen 未变的情况下接受带不同 epoch 的回调。

### 8.3 回调必须携带的字段（矩阵）

| 异步来源 | 必须携带 | 允许写入的状态 | 丢弃条件 |
| --- | --- | --- | --- |
| Welcome | `streamGen, batch, attempt` | phase、`observedEpoch`、通道结论 | 任一不匹配 |
| GoingAway | `streamGen` | 触发事务/致命 | 不匹配 |
| Event | `streamGen` | 业务追加、sequence | 不匹配或 phase≠steady |
| ReplayComplete | `streamGen` | 完整性记录（仅当现有记录 `epoch === observedEpoch` 且结果为合法 kind） | 不匹配；写入前 epoch 已变；或构造出的记录 `epoch` 为空/非法（§10.1.1 R-1） |
| unary 预检 | `streamGen, batch, attempt` | 证据资格 | 任一不匹配 |
| 健康流结果 / 完整性回调 | `streamGen` | 完整性记录（仅当现有记录 `epoch === observedEpoch`）或健康视图；只允许 `gaps` 集合的并集追加 | 不匹配；或 phase 非 steady；或 epoch 已变；或会减少/覆盖既有区间 |
| 提交动作 | `streamGen, batch, attempt, gen` 全量比较 + `txnTicket.epoch` | phase、`gen`、`businessState`、`integrity` | 任一不匹配；epoch 与票据不一致（V2） |

### 8.4 新 epoch 如何使旧证据失效

1. Welcome 携带新 `epoch` → **同一临界区**把旧 epoch 完整性记录连同**全部缺口区间**归档到 `integrityHistory`（按 epoch 唯一、并集合并），再初始化新记录（`epoch=新值`、`gaps=[]`）；旧 `businessState` 立即 `stale`（不得继续 valid）；归档失败不得静默继续（F-19、§10.1.3 A-4）。
2. 事务内 `attempt+1`，E1–E5 全部重新采集；旧 attempt 的预检/回调一律丢弃（I-11）。
3. 旧 `grantedChannels` 只保留为历史展示，不得用于 V3 判定。
4. 已在 `freshConnecting` 等待的票据若遇到 epoch 再变：票据对应的提交必须失败（V2），回到 `rebuilding`。

### 8.5 同一 batch 重试如何区分旧 attempt

- 用户重试 / 再次被拒 → `attempt + 1`，**`batch` 不变**。
- 每个异步结果在产生时**捕获**当前 `(batch, attempt, streamGen)`，返回时比较；不匹配即丢弃（禁止只比较 `batch`）。
- 提交动作要求 `attempt` 恰好为当前值；旧 attempt 的提交请求必须被拒绝。

### 8.6 旧回调为什么不能覆盖新状态

- 所有写入走「比较后应用」：先比较捕获的 fencing key 与当前值，一致才 apply。
- UI 层只订阅 reducer 输出的不可变快照，不做二次合并。
- 禁止在组件 `useEffect`/回调中直接 `setState` 业务字段（D33-B 需要清理现有写法）。

### 8.7 fencing 禁止项（测试必须覆盖）

| # | 禁止 | 反例后果 |
| --- | --- | --- |
| B-1 | 只用 `batch` 过滤同一事务内的异步结果 | 旧 attempt 覆盖新 attempt |
| B-2 | 用 `streamGen` 代替 `batch/attempt` 做事务过滤 | 同一 socket 上两个事务串用证据 |
| B-3 | 用 `gen` 判断传输层帧 | 首条 Event 被误丢 |
| B-4 | `attempt` 在提交后归零 | 新事务与旧事务 attempt 混淆 |
| B-5 | 事务提交时只置 phase，不 `gen+1` | 旧业务结果仍可写入 |
| B-6 | 回调里读「当前 phase」代替比较捕获值 | 竞态下自我放行 |
| B-7 | 把 `connectionId` 当 fencing 字段 | 跨连接误判 |
| B-8 | Welcome 只校验 `streamGen` 就提交 | P1-2 迟到 Welcome 提交 |

---

## 9. 逻辑隔离与物理取消（保持 v3 结论）

| 维度 | 逻辑隔离 | 物理取消 |
| --- | --- | --- |
| 含义 | 消费门关闭、业务状态 `stale`、UI 显示重建中 | 关闭 socket、结束回放、丢弃缓冲 |
| 触发 | phase ≠ steady、必需通道缺失、完整性阻断 | Fresh 建立前关闭旧 socket；用户断开；fatal |
| 是否丢失可恢复数据 | 不丢（服务端 Journal 仍在） | 可能丢（仅未提交的本地追加） |
| 可否由客户端单独决定 | 是 | 是，但不可回滚 |
| 与确认的关系 | 重建前即生效 | Fresh 需要物理换 socket（I-8） |

规则：

- **L-9**（新增）逻辑隔离不得被表述为「服务端已取消我的会话」；只有收到 `GoingAway(RESYNC_REQUIRED)` 或被强制 `Unavailable` 才是服务端要求重建。
- 不提供「取消重建」按钮：用户只能断开（→ stopped）或重试。


---

## 10. 完整性四态（按 epoch 归属）

### 10.1 定义

| 记录态 | 含义 | 产生 | 消费影响 |
| --- | --- | --- | --- |
| `unproven` | 服务端未证明完整（`history_complete=false`），客户端也未发现可证明的丢失 | Fresh 或 `history_complete=false` 的恢复 | 允许消费；UI 显示「完整性未证明」（degraded） |
| `local_gap` | 客户端有**可证明**的丢失（§12 前置条件全部成立；可包含一个或多个不连续区间） | §12 判定成立 | 允许消费；UI 永久显示**全部**缺口区间；不得声称完整 |
| `epoch_unverified` | 记录无法归属到任何 epoch（`epoch=null`，`reason` 为 missing/empty/decode_error/mismatch/archive_failed） | epoch 缺失/空串/解码失败/不一致/归档失败 | **阻断消费**（唯一阻断态；`epoch` 为 `null` 是该 kind 的合法形态） |
| `verified` | 服务端 `history_complete=true`，且同 epoch 下无 `local_gap`（当前 `gaps` 必须为空） | 同 epoch 服务端证明 | 允许消费 |

四种记录态与 §10.1.1 的判别联合一一对应：`unproven`/`verified`/`local_gap` 必须携带非空 epoch（`local_gap` 另带非空规范形 `gaps`），`epoch_unverified` 必须携带 `epoch:null` 与 `reason`。不存在第五种记录态，也不存在「epoch=null 但 kind=unproven」的记录。

#### 10.1.1 `IntegrityRecord` 的数据模型（本设计要求，v7 判别联合）

当前实现只有连接层的布尔 `historyIncomplete`（`web/src/hooks/usePlatformConnection.ts:42`），**没有完整性记录类型，也没有缺口集合类型**；本节定义实施必须落地的模型（v7 起为按 `kind` 判别的联合类型，替代 v6 的「`epoch: string` 必填 + 单个 `gap?`」），**不得**把它描述成已存在的能力。

~~~text
type Sequence = bigint;                  // 协议为 uint64；客户端现状以 bigint 承载（lastSequence=0n，pushChannel.ts:488）
type EpochTag = string;                  // 非空、已解码、可逐字节比较的 Welcome.epoch（§11.0）

type GapInterval = {
  fromSequence: Sequence;                // 半开区间下界（lower bound）：包含；0n ≤ fromSequence < toSequence
  toSequence: Sequence;                  // 半开区间上界（upper bound）：不包含；fromSequence < toSequence ≤ 2^64-1
};

type IntegrityUnverifiedReason =
  | "missing"        // Welcome 未携带 epoch（None）
  | "empty"          // epoch 为空串
  | "decode_error"   // 非字符串/解码失败
  | "mismatch"       // 记录缺失/损坏，或标签与 observedEpoch 不一致（实现缺陷，出现即隔离）
  | "archive_failed";// F-19：旧 epoch 记录无法原子归档

type IntegritySource = "fresh" | "welcome" | "replay_complete";

type IntegrityRecord =
  | {
      kind: "unproven";
      epoch: EpochTag;                  // 必填且非空
      gaps: [];                         // 恒为空；有缺口即 kind=local_gap
      source: IntegritySource;
      recordedAtStreamGen: number;      // 写入时 streamGen，回调 fencing 证据
    }
  | {
      kind: "verified";
      epoch: EpochTag;                  // 必填且非空
      gaps: [];                         // 恒为空；§10.4
      source: IntegritySource;
      recordedAtStreamGen: number;
    }
  | {
      kind: "local_gap";
      epoch: EpochTag;                  // 必填且非空
      gaps: [GapInterval, ...GapInterval[]]; // 规范化后非空（§10.1.2）
      source: IntegritySource;
      recordedAtStreamGen: number;
    }
  | {
      kind: "epoch_unverified";
      epoch: null;                      // 唯一允许 null 的 kind
      reason: IntegrityUnverifiedReason;
      gaps: [];                         // 不携带缺口：缺口必须归属到某个 epoch
      source: IntegritySource;
      recordedAtStreamGen: number;
    };
~~~

每个 `kind` 的合法字段组合（**唯一**权威表）：

| kind | `epoch` | `gaps` | 额外字段 | 允许消费 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `unproven` | 非空 `EpochTag` | 空数组 | — | 由 §5.5 决定 | 服务端未证明完整，客户端也无可证明丢失 |
| `verified` | 非空 `EpochTag` | 空数组 | — | 由 §5.5 决定 | 同 epoch `history_complete=true` 且当前 epoch 无缺口 |
| `local_gap` | 非空 `EpochTag` | **非空**规范化数组 | — | 由 §5.5 决定 | 客户端有可证明丢失；UI 必须显示全部区间 |
| `epoch_unverified` | **`null`** | 空数组 | `reason` 必填 | **永不** | 唯一阻断态；不得携带缺口 |

规则：

- **R-1（构造即校验）** `kind ∈ {unproven, verified, local_gap}` 时 `epoch` 必须是**非空字符串**；空串 `""` 不是合法 `EpochTag`，不得用空串代替缺失。违反者是构造器/实现缺陷：不得构造该记录，按 `epoch_unverified{epoch:null, reason:"empty"}` 处理并走 F-17。
- **R-2（null 的唯一合法位置）** 只有 `kind=epoch_unverified` 允许 `epoch=null`，且 `reason` 必须取自上述五值；不得把「归档失败」「非法区间」等其它失败塞进该 kind 的其它语义，也不得省略 `reason`。
- **R-3（不可静默恢复）** `epoch_unverified` **不得**被转换为 `unproven`/`verified`：后续任何 Welcome、`ReplayComplete`、`history_complete=true`、健康回调都不得「修复」它；唯一恢复路径是用户手动重连并产生新的合法 Welcome（F-17）；恢复时必须新建合法记录，不得把旧记录就地改写。禁止 `epoch_unverified → unproven` 的静默迁移（I-29；测试 E-18）。
- **R-4（不可变）** 每次迁移产生新对象；`gaps` 数组及其中每个 `GapInterval` 都不得原地修改；写入前必须通过 §10.1.2 的规范化。
- **R-5（缺口只增不减）** `local_gap` 一旦写入，当前 epoch 内只能**并集追加**区间，不得被 `verified` 覆盖、清空或缩减；只能随 epoch 归档（I-22、I-27）。
- **R-6（重复报告幂等）** 同一 epoch 重复报告缺口时：`gaps ← normalize(gaps_current ∪ gaps_report)`；结果与报告顺序无关，重复报告不得产生重复/乱序/重叠区间，也不得增加「丢失条数」等未证明统计。
- **R-7（归档完整）** 当前记录与 `integrityHistory` 中的每条记录都必须携带该 epoch 的**全部**缺口区间；不得只归档首条/首尾两条，也不得把多个 epoch 的缺口合并到一条（§10.1.3）。
- **R-8（谓词不读缺口）** 消费谓词（§5.5）只读 `kind` 与 `epoch`，不以 `gaps` 是否为空、区间数量或区间大小做任何额外判断；`local_gap` 的消费权限与 `unproven` 相同。
- **R-9（不存在 ≠ 合法记录）** Fresh 初始化完成前 `controller.integrity` 可以不存在；`undefined`/`null` **不满足** §5.5，也不得被视作 `unproven`/`verified`。进入 `steady` 前必须已原子写入一条合法记录（§5.5、§13）；若在 `steady` 观察到不存在或字段损坏，视为实现缺陷 → F-17 `epoch_unverified{epoch:null, reason:"mismatch"}`，不得就地补一条默认记录。

#### 10.1.2 缺口集合的区间语义与规范化算法（新增，唯一权威）

**区间语义（N-1）**：

| # | 规则 |
| --- | --- |
| N-1 | 统一使用**半开区间** `[fromSequence, toSequence)`：`fromSequence` 是**下界**且**包含**；`toSequence` 是**上界**且**不包含**；必须 `fromSequence < toSequence`。集合语义为 `{ x \| fromSequence ≤ x < toSequence }` |
| N-2 | 序列号类型为协议 `uint64`（`events.proto:231`），合法序列值域 `0..2^64−1`；客户端以 `bigint` 承载，区间必须满足 `0n ≤ fromSequence < toSequence ≤ 18446744073709551615n`（2^64−1）。不得用 `number` 承载（超过 2^53−1 会丢精度），不得出现负数、`NaN`、非整数、溢出 |
| N-2a | **表达限制（必须显式声明）**：因为 `toSequence` 本身不得取 `2^64`（超出 uint64 且违反 `to ≤ 2^64−1`），所以当前模型**无法**表达任何包含序列值 `2^64−1` 的半开区间。当前可表达的最大序列值是 `2^64−2`（例如 `[2^64−2, 2^64−1)`）。**禁止**用整数溢出、浮点转换、饱和运算、截断或特殊值（如 `to=0`/`to=2^64`）绕过该限制；若未来必须表达 `2^64−1` 的缺口，必须另行设计扩展终点表示、计数器类型或协议变更（本轮不实施，也不宣称已覆盖） |
| N-3 | 区间只表达「这一段序列没有证据」；**不得**把不连续的两段合并成一段，否则会把有证据的序列误报为丢失 |

**规范化算法（N-4，纯函数，输入任意、输出规范形）**：

1. **校验**：逐条检查 N-2；任一非法 → **整次报告拒绝**，不得部分写入（§14 F-20）。空输入返回空数组。
2. **排序**：按 `fromSequence` 升序；相同 `fromSequence` 按 `toSequence` 升序。
3. **去重**：完全相同的区间只保留一个。
4. **合并重叠**：`next.fromSequence < cur.toSequence` → 合并为 `[cur.fromSequence, max(cur.toSequence, next.toSequence))`。
5. **合并相邻**：`next.fromSequence === cur.toSequence` → 合并为 `[cur.fromSequence, next.toSequence)`。这是**表示选择**：相邻区间的数学并集与合并前完全相同（`[10,20) ∪ [20,30) = [10,30)`），不改变缺口集合语义。
6. **禁止跨越空洞合并**：`next.fromSequence > cur.toSequence` 时必须保留为两个区间；示例 `[10,20) ∪ [30,40)` 的规范形是 `[[10,20), [30,40)]`，**不得**写成 `[10,40)`。

**输出不变式（N-5）**：有序、互不重叠、互不相邻；`normalize(normalize(S)) === normalize(S)`（幂等）；`normalize` 不引入/不丢失任何序列号；结果与输入顺序无关（测试 H-06..H-10）。`local_gap.gaps` 与 `integrityHistory[].gaps` 必须始终处于规范形。

**空集合（N-6）**：`gaps=[]` 只允许出现在 `unproven`、`verified`、`epoch_unverified`；一旦出现至少一个合法区间，`kind` 必须是 `local_gap`。

**示例（N-7）**：

~~~text
输入（乱序、含重叠与相邻）
  [30,40)  [10,20)  [15,25)  [10,20)  [20,30)
排序去重
  [10,20)  [10,20)→重复丢弃  [15,25)  [20,30)  [30,40)
合并
  [10,20) ∪ [15,25) = [10,25)
  [10,25) ∪ [20,30) = [10,30)      // 相邻/重叠
  [10,30) ∪ [30,40) = [10,40)      // 相邻
规范形
  [[10,40)]

反例（禁止）
  [10,20) 与 [30,40) ⇒ 不得输出 [[10,40)]（中间 [20,30) 没有被证明丢失）
~~~

#### 10.1.3 历史归档模型 `integrityHistory`（新增）

~~~text
type IntegrityArchive = {
  epoch: EpochTag;                 // 该归档归属的 epoch（非空，不复制当前记录）
  gaps: GapInterval[];             // 该 epoch 的完整缺口集合（规范形；无缺口时为空数组）
  archivedAtStreamGen: number;     // 归档时的 streamGen，仅供诊断
};

controller.integrityHistory: IntegrityArchive[];  // 按归档先后排列；epoch 唯一
~~~

| # | 规则 |
| --- | --- |
| A-1 | **每个 epoch 最多一条归档记录**（键为 `epoch`）。重复归档同一 epoch 时按 `gaps ← normalize(gaps ∪ 新报告)` 并集合并，不新增第二条、不覆盖成「最后一条」、不丢失旧区间 |
| A-2 | 归档必须保留该 epoch 的**全部**缺口区间；不得只保留首个、首尾或合并成首尾大区间 |
| A-3 | 新 epoch 创建**不得**删除/修改旧归档；旧缺口也不得被复制进当前 epoch 的 `gaps`（当前记录只表达当前 epoch 的缺口） |
| A-4 | 归档失败（写 `integrityHistory` 抛错、校验失败、或与 epoch 切换不在同一临界区）→ 整个切换不生效：**不写入** `integrityHistory`、**不切换** `observedEpoch`、**不产生**新 epoch 记录；当前记录置 `epoch_unverified{epoch:null, reason:"archive_failed"}` 并进入 **fatal**（F-19）。失败归档的旧记录（含**全部**缺口区间）作为诊断快照保留在 `controller.integrityDiagnosticSnapshot`，直到用户手动重连；禁止清空该快照、禁止把它当作可消费记录或历史归档 |
| A-5 | 新 epoch 的 `history_complete=true` 只能写新归档的 `verified`（`gaps=[]`），不得清除、缩减或改写旧 epoch 的归档；也不得据此声称「历史完整」 |
| A-6 | `integrityHistory` 只读、不参与 §5.5 消费判定；不得用历史缺口推断当前缺口，也不得用当前无缺口证明历史完整 |
| A-7 | 归档与 `observedEpoch` 切换必须在**同一 reducer 临界区**原子完成（I-27）：顺序固定为「先归档旧 epoch 全部区间 → 再写新记录 → 再切换 epoch」；旧 epoch 回调（§8.3）无论 `streamGen` 是否变化都不得改写当前记录或归档（H-15） |
| A-8 | **合法重复归档**（幂等重试）必须同时满足，缺一即拒绝并记协议违例：① 由**当前协调器**在 reducer 临界区内发起，不是任何异步回调；② 携带并已通过 §8.3 fencing 校验的**当前** `streamGen/batch/attempt`；③ 目标 `epoch` 已存在归档（或正在同一临界区首次归档）；④ 只执行 `gaps ← normalize(gaps ∪ 新报告)`，不得改写 `observedEpoch`、当前记录、`phase`，不得删区间、不得新增第二条记录。A-8 **不弱化 A-7**：旧回调在第一道 fencing 即被丢弃，根本不进入归档合并；「重复」不等于「迟到」 |

当前实现**没有** `integrityHistory`；A-1..A-8 是 D33-A 骨架的必交付项，不得因「当前无该字段」而降级为可选。

`controller.integrityDiagnosticSnapshot?: IntegrityRecord` 只用于 A-4 的失败取证：它不参与 §5.5、不进入 `integrityHistory`、不显示为常规完整性状态；F-19 的 UI 文案 8 必须提示「完整性记录无法归属」。诊断快照是 A-4「不得静默丢弃」的落点，但不构成恢复依据——恢复仍需 F-17 的手动重连。

### 10.2 迁移表（唯一权威；字段级）

下表同时取代 v6 的「`epoch` 置 null」表述：`epoch_unverified` 的 `epoch:null` 是类型定义的一部分（§10.1.1），不是对必填字段的临时置空。

| 从（当前记录） | 事件 | 到 | `IntegrityRecord` 字段变化 | 说明 |
| --- | --- | --- | --- | --- |
| 初始（无记录） | Welcome，epoch 合法 | `unproven` 或 `verified` | `{kind, epoch=observedEpoch, gaps:[], source}` | Fresh/`history_complete=false` → `unproven`；`true` 且无既有缺口 → `verified` |
| `unproven` | 客户端发现可证明丢失（§12 全部成立） | `local_gap` | `epoch` 不变；`gaps=normalize([[from,to)])` | 第一个区间也必须是规范形 |
| `verified` | 同 epoch 发现可证明丢失 | `local_gap` | 同上 | `verified` 不豁免客户端新证据 |
| `local_gap` | 同 epoch 又发现一个或多个缺口区间 | **保持 `local_gap`** | `gaps ← normalize(gaps ∪ 新区间)`；只增不减 | H-4、R-6；不得只保留首条 |
| `local_gap` | 任意同 epoch 事件（`history_complete=true`、`verified` 声明、Fresh/重连） | 保持 `local_gap` | `gaps` 不变 | I-22；不得清空任一区间 |
| `unproven` | 同 epoch `history_complete=true` 且 `gaps=[]` | `verified` | `kind` 改；`epoch`、`gaps=[]` 不变 | 仅同 epoch |
| 任意合法记录 | epoch 变化（新 Welcome） | 旧记录归档；新记录按 §10.3 | 旧记录连同**全部 `gaps`** 原子写入 `integrityHistory`；新记录 `epoch=新值`、`gaps=[]` | I-21、I-27、§10.1.3 A-1..A-8；旧缺口只在历史 |
| 任意 | epoch 缺失（`None`） | `epoch_unverified` | `{epoch:null, reason:"missing", gaps:[], source}` | 阻断消费；F-17 |
| 任意 | epoch 为空串 `""` | `epoch_unverified` | `{epoch:null, reason:"empty", gaps:[]}` | 空串**不是**合法 epoch；F-17 |
| 任意 | epoch 解码失败/非字符串 | `epoch_unverified` | `{epoch:null, reason:"decode_error", gaps:[]}` | F-17 |
| 任意 | 现有记录 `kind/epoch` 与 `observedEpoch` 不一致（实现缺陷） | `epoch_unverified` | `{epoch:null, reason:"mismatch", gaps:[]}`；旧记录作为诊断快照隔离 | 不得继续使用旧记录；若涉及归档写入则 F-19 |
| 任意 | 旧 epoch 归档失败（写 `integrityHistory` 失败/非原子） | `epoch_unverified` + fatal | `{epoch:null, reason:"archive_failed", gaps:[]}`；不切换 `observedEpoch`、不替换归档 | F-19、§10.1.3 A-4 |
| `integrityHistory` 存在旧 `local_gap` | 新 epoch `history_complete=true` | 新记录 `verified` | 新记录 `gaps=[]`；旧归档不变（全部区间仍在） | 不得把历史缺口写成本 epoch 缺口，也不得声称历史完整（H-05、A-5） |
| 任意 | 旧 epoch 完整性回调/迟到 ReplayComplete | 丢弃 | 不改当前记录、不改 `integrityHistory` | §8.3、§8.4、A-7（H-15） |

### 10.3 Fresh 驱逐不适用于客户端（修正 v3 的含糊）

服务端的 Fresh 路径从最旧保留记录回放且**不判保留**（`hub.rs:335-388` 的 `fresh` 分支），所以 Fresh 握手本身既不能产生也不能证明客户端 `local_gap`。客户端 Fresh 初始化必须把完整性记为 `unproven`（若 `history_complete=false`）或 `verified`（若 `true` 且当前 epoch 无既有缺口），并保留任何既有 `local_gap` 的**全部区间**及其历史归属；Fresh 不得把旧区间复制到新 epoch，也不得删除旧归档。

### 10.4 与 `history_complete` 的关系

- `history_complete=true` **只**能推进同 epoch 的 `unproven → verified`（要求当前 `gaps=[]`），不能清除 `local_gap`（也不能清除其中任一区间），不能跨 epoch 生效。
- `history_complete=false` 只能产生 `unproven`，不能证明有缺口，也不能证明无缺口。
- `ReplayComplete.contains_gap` 恒为 `false`（`events.proto:169-173`），必须忽略该字段，不得据此判断完整，也不得据此生成缺口。
- `verified` 的 `gaps` 必须为空：若当前 epoch 已记录任一缺口，kind 只能是 `local_gap`；`unproven`/`verified` 携带非空 `gaps` 是构造违例（R-1、N-6）。

### 10.5 通道契约（修正 C-2）

| # | 契约 | 依据 |
| --- | --- | --- |
| C-1 | `Welcome.channels` 是通道授予的**唯一**来源 | `events.proto:213-214`；无 unary 通道接口 |
| C-2 | unary 预检（`getVersion/negotiate/getHealth`）**不得**被表述为、也不得用于证明通道授予 | `system.proto:98-111`；P1-1 |
| C-3 | 必需通道 = `{SYSTEM, HEALTH}`（服务端默认集）；可选 = `{LOG}`；未启用 = `{MARKET, ORDERS}` | `channels.rs:17-22,25-33`；`events.proto:30-42` |
| C-4 | 通道校验只在 `freshConnecting → steady` 判定一次；steady 期间普通重连不重新强校验（可记录 diff） | 避免每次重连都重建 |
| C-5 | 必需通道缺失 → fatal，绝不短暂开消费 | I-10 |
| C-6 | 通道集合缩小不触发重建；扩大会导致位置/`resume_scope` 不被接受（服务端判定） | `session.rs:535-536` `scope_covers` |
| C-7 | `subscribe/unsubscribe` 的返回值不得用于更新通道授予 | `pushChannel.ts:362-383` 现状即不更新 |
| C-8 | 通道结论只有 §5.1.1 的四态；`freshChannels` 的消费权限只由 §5.5 判定 | §5.1.1、§5.5；P-21 |
| C-9 | 通道结论按 epoch 归属：epoch 变化即作废，不得由旧 Welcome 继承 | §8.4、I-21 |

---

## 11. 业务状态有效性（P1-3）

### 11.0 `epoch` 的真实契约（P1-1 / P1-3）

本小节是全文**唯一**的 epoch 类型与比较契约；§1.3、§4、§5、§8、§10、§12、§22 只能引用它。

#### 11.0.1 类型

| 位置 | 类型 | 说明 |
| --- | --- | --- |
| `proto/quant/v1/events.proto:225` `Welcome.epoch` | `string`（field 7） | 服务端生成的 opaque 标识；**不是数字、不是时间戳语义** |
| `web/src/api/frames.ts:33` | `epoch: string` | 客户端解码保持字符串 |
| `web/src/api/pushChannel.ts:218` | `private epoch = ""` | 空串 = 尚无已知 epoch（缺失） |
| `BusinessStateRecord.epoch`（§11.1） | `string \| null` | `kind=valid` 时必填；`stale` 时为旧 epoch；`none`/`unknown` 为 `null` |
| `observedEpoch`、`txnTicket` 中的 epoch | `string \| null` | 与上面同类型 |
| `IntegrityRecord.epoch`（§10.1.1，D33-A 新增） | `string \| null` | `kind=unproven/verified/local_gap` 时必须为**非空**字符串；仅 `kind=epoch_unverified` 允许 `null`；空串在任何位置都不合法 |
| `IntegrityArchive.epoch`（§10.1.3） | `string` | 非空；历史归档的归属标签 |

**禁止**把 epoch 写成 `number`、`bigint`、`Date` 或 `{pid,nanos,seq}` 结构；客户端不得解析其内部格式（v4 的 `number | null` 是缺陷，见 P-20）。

#### 11.0.2 比较契约

| 情形 | 判定 | 处理 |
| --- | --- | --- |
| `a === b`（逐字节相等，含大小写与分隔符） | 相同 epoch（**仅标签匹配**） | 只允许得出「标签未变」，从而沿用同标签既有记录；**不得**据此断言实例身份、序列空间唯一、业务状态有效或历史完整（§11.0.4.1） |
| `a !== b` 且二者均非空 | 不同 epoch | 视为进程已更换：旧位置、旧通道授权、旧完整性记录、旧恢复证据失效；`businessState` 立即 `stale` |
| 任一侧为 `null` 或空串 | **缺失** | 不得比较、不得推断「相同」或「不同」；置 `epoch_unverified`（§10.1）→ fatal（F-17）；对 `IntegrityRecord` 而言，`null` 只允许出现在 `epoch_unverified`，空串永不合法（§10.1.1 R-1） |
| 非字符串 / 解码失败 | **非法** | 与缺失同等处理（`epoch_unverified`）；不得用默认值补一个 epoch（测试替身 `testing.ts:179` 的 `"test-epoch"` 只能存在于测试） |
| 需要排序 / 新旧判断 | **不支持** | 契约中不存在「更大/更新」；禁止 `< >`、`localeCompare`、`parseInt` |

#### 11.0.3 当前实现能保证与不能保证的性质

依据 `crates/engine-server/src/ws/hub.rs:36-53`（`new_epoch() = format!("{:x}-{:x}-{:x}", pid, nanos, seq)`，其中 `seq` 为进程内 `AtomicU64`，`nanos` 为 `SystemTime` 自 UNIX_EPOCH 的纳秒）与 `:39-45` 的注释：

| 性质 | 能否保证 | 依据 / 风险 |
| --- | --- | --- |
| 同一进程内稳定（同一 `EventJournal` 只生成一次） | **能** | `hub.rs:167`、`:196`；`:203` `epoch() -> &str` |
| 同一进程内两个 journal 必不同 | **能** | `:968-974` `two_journals_have_different_epochs` |
| 同一机器上进程重启后可区分（高概率） | **能（概率性）** | PID 可能复用，但 `nanos` 为启动时刻；注释 :39-45 明确「uniqueness only has to hold across restarts on one machine」 |
| 全局唯一（跨主机） | **不能** | 无主机标识、无节点 ID、无持久化 |
| 跨重启严格单调递增 | **不能** | 不持久化；时钟回退时 `nanos` 可减小；新进程计数器从 0 开始；无比较契约 |
| 碰撞可被客户端检测 | **不能** | 碰撞表现为「epoch 相同」或「旧值复用」，与正常相同无法区分（V-2b） |
| 持久化 | **没有** | 注释 :39-45 明示永不进入持久化 |

**碰撞风险来源**（登记 V-2b）：① 同机重启后 PID 复用 + 启动时刻恰好相同（概率极低但非零）；② NTP/手动校时导致 `nanos` 回退；③ 多主机各进程的 `pid+nanos+seq` 空间重叠；④ 时钟精度不足时的同 tick 生成（本实现每次生成只调用一次，风险低）。

#### 11.0.4 epoch 相同/不同的语义边界

- **epoch 相同 ≠ 业务状态有效，也 ≠ 同一实例**。相同只说明「Welcome 与记录自称同一个标签」（§11.0.4.1）；业务状态是否有效只由 `BusinessStateRecord`（§11.2、§11.3）判定。
- **epoch 不同 ≠ 已证明数据丢失**。不同只说明「服务端进程/序列空间已更换，旧位置与旧证据不可再用」；是否存在缺口必须走 §12 前置条件。
- **epoch 缺失/不可验证 ≠ 可以保守继续**。必须 `epoch_unverified` → fatal（F-17）：**无法证明业务状态有效时，不得自动跳过人工确认，也不得静默继续消费**。
- **epoch 不是授权凭据**：它不能替代 Fresh 握手、不能替代通道校验、不能证明 `history_complete`。

#### 11.0.4.1 所有依赖「epoch 相等」的推导（逐项审计，P1-2）

下表是全文**唯一**允许出现的「epoch 相等」用途清单。任何新增用途必须先改本节；任何一项都不得升级为实例身份或安全证明。

| # | 推导 | 当前代码能证明什么（【代码】） | 依赖的部署前提 | 无法检测的风险 | V-2b 影响 |
| --- | --- | --- | --- | --- | --- |
| A-1 | 普通续传可用（`W1`，T3） | 同标签下的位置被服务端接受（`session.rs:481-620`）；标签匹配只说明「同一次 journal 生命周期内的自述」 | 单实例 + 同机重启（V-1） | 跨主机标签碰撞 → 位置语义错位 | **是**（碰撞无法区分） |
| A-2 | `local_gap` 生成（§12） | 位置合法性只依赖同标签的 `first_available_sequence`（`hub.rs:246`）与本次回放连续性 | 单实例 | 旧实例的 `first_available` 被误认为当前实例 | **是** |
| A-3 | `integrity` 迁移（§10） | 只有 `IntegrityRecord.epoch === observedEpoch` 才允许同 epoch 迁移；`epoch_unverified` 的 `null` 不参与比较且恒不匹配 | 单实例 | 记录归属错实例（已由 I-27 结构上排除跨 epoch 写入） | 否（结构性约束）；但标签碰撞仍可让两个实例的记录被当成同一归属 |
| A-4 | `BusinessStateRecord` 有效性（§11.2） | 「`resume_after>0`」只说明存在旧 journal 位置；`kind=none` 的证明（N-1..N-4）不依赖 epoch | 单实例 + 未发生碰撞 | 碰撞时「有位置」被当成当前实例的位置 | **是** |
| A-5 | 旧 Welcome/异步回调有效性（§8.3、§8.4） | 隔离由 `streamGen` 与 `batch/attempt/gen` 完成，**不**依赖 epoch 比较 | 无额外前提 | 无（epoch 不参与 fencing） | 否 |
| A-6 | 历史记录归属（§10.1.3、`integrityHistory`） | 归档时携带 epoch 字符串与**全部缺口区间**，可审计「这段历史自称属于哪个标签、丢了哪些段」 | 单实例 | 归档标签碰撞 → 历史归属错实例 | **是** |

审计结论：**A-1/A-2/A-4/A-6 的安全性完全由 V-2b 承担**——只要发生碰撞，客户端没有任何字段能识别。因此 V-2b 继续**阻断 D33-A**（§22.2），不得用本节措辞把它降级为「已接受风险」。
#### 11.0.5 epoch 变化时失效的对象（唯一清单）

| 对象 | 失效方式 | 不失效的 |
| --- | --- | --- |
| `lastSequence`（恢复位置） | 清空；必须走重建证据（§7.1） | — |
| `grantedChannels` / `freshChannels` | 旧值只作历史展示；`freshChannels` 回到 `unverified` | — |
| 完整性记录 | 旧记录连同**全部缺口区间**原子归档；新 epoch 初始 `unproven`/`verified`、`gaps=[]`（I-27） | `local_gap` 及其所有区间只随 epoch 归档，不被清除（I-22） |
| 恢复证据（E1–E5、V1–V5 结论） | 全部作废；票据 `(batch, attempt)` 不得跨 epoch 提交 | — |
| `businessState` | 置 `stale`（仍可在 UI 展示为旧纪元） | `kind=none` 的证明不受 epoch 影响（§11.2 N-1） |

#### 11.0.6 若当前契约不足以支撑安全恢复

**结论：当前契约对「单实例 + 同机重启」够用，对多实例/跨主机不够用。** 改进方向登记为技术债 D-11（不改变本轮设计）：

1. 服务端引入持久化的实例世代（如启动时写入单调递增的 generation 文件/DB 行），使 epoch 可比较且跨重启单调 —— 需 D-30 级别独立授权。
2. proto 增加 `instance_id`（UUID）与 `epoch_generation`（uint64）字段，客户端按 generation 比较 —— 需协议变更授权。
3. 部署侧证明单实例（V-1），使跨主机碰撞在架构上不成立。

在上述任一项落地前，**不得**把「epoch 相同」当作安全证明，也不得解除 V-2b。

### 11.1 数据模型

~~~text
BusinessStateRecord {
  kind: "none" | "valid" | "stale" | "unknown"
  epoch: string | null        // opaque，类型与比较契约见 §11.0；kind=valid 时必填；stale 时为旧 epoch
  source: "memory" | "persisted" | "none"
  since: number | null        // 客户端时间戳，仅诊断
  proof: string | null        // kind=none 时的证明依据（N-1..N-4）
}
~~~

- `valid`：存在业务状态、属于当前 `observedEpoch`、未被判定过期。
- `stale`：存在业务状态但属于旧 epoch 或已被隔离。
- `unknown`：无法确定是否存在（默认保守）。
- `none`：**已证明**不存在需要保护/重建的旧业务状态（证明条件见 11.2）。

### 11.2 只有这四条之一成立，「无旧业务状态」才成立

| # | 证明条件 | 当前代码是否可满足 | 依据 |
| --- | --- | --- | --- |
| N-1 | 本次页面装载后从未建立过连接，且本客户端无业务状态持久化 | **可满足** | `web/src` 无 localStorage/IndexedDB 业务状态；仅 `auth.ts:9,25-41` 用 sessionStorage 存凭据 |
| N-2 | 控制器显式清空业务状态并已确认（`kind=none` 由 reducer 写入） | 可满足 | 需实现 |
| N-3 | 文档生命周期内从未收到过任何 `Event` | 可满足（弱） | 需实现 |
| N-4 | 服务端证明从未有该客户端游标且本地无追加 | **不可满足** | 无此协议字段 |

**禁止**：把 `resume_after=0`、`replayed_from=0`、`history_complete=true`、`connectionId` 变化、`lastSequence` 被清空 中的任何一项当成 `none` 的证明。

### 11.3 决策表（唯一判定）

| `resume_after` | epoch 关系 | `businessState` | 判定 | 迁移 |
| --- | --- | --- | --- | --- |
| `0` | 无旧 epoch 可比 | `none`（有证明） | 无旧业务状态 | **steady**（T1，不建事务） |
| `0` | 无旧 epoch 可比 | `valid` | 存在有效状态，但可能属旧纪元 | **rebuilding**（T2/T17） |
| `0` | 存在旧 epoch 且不同 | `none` | 旧业务状态已随 epoch 归档且无本地新增 | **steady**（T1） |
| `0` | 存在旧 epoch 且不同 | `stale`/`valid`/`unknown` | 必须保护或重建 | **rebuilding**（T17） |
| `>0` | 相同 | `valid` | 可续传 | **steady**（T3） |
| `>0` | 相同 | `stale`/`unknown` | 位置可用但业务状态不可信 | **rebuilding**（T4） |
| `>0` | 不同 | 任意 | 服务端必拒 | **rebuilding**（T5） |
| 任意 | 任意 | `epoch_unverified` | 无法归属 | **blocked**：不得消费，须重建 |

### 11.4 与 epoch / resume_after / batch / gen 的关系

| 量 | 与业务状态的关系 |
| --- | --- |
| `epoch` | `valid` 的必要条件；epoch 变化 ⇒ 立即 `stale` |
| `resume_after` | **只**描述传输游标；与业务状态是否存在**无因果关系** |
| `batch` | 业务状态重建属于某个事务；提交时 `batch` 必须为当前值 |
| `gen` | 提交业务状态时 +1；只有 `gen` 匹配的结果可写入 |
| `streamGen` | 业务状态不随 socket 变化；重连不使 `valid` 失效 |

### 11.5 对 §4.2 场景的修订结果

S4b 是唯一「`resume_after=0` 且直接 steady」的路径，且必须满足 `businessState=none` 的证明；S4a 必须走人工确认。其余见 §4.2 表。

### 11.6 若未来引入持久化（前置条件）

当前**禁止**引入业务状态持久化（无授权、无测试环境）。若未来引入，必须同时提供：写入 `epoch`、装载时校验 `epoch`、装载校验失败 → `stale` 且必须人工确认、迁移/清除策略、对应测试（新增矩阵条目）。该前置条件登记为 D-10。

---

## 12. `local_gap` 的判定前置条件（P1-4）

### 12.1 前置条件（全部满足才允许生成缺口）

| # | 前置条件 | 不满足时 |
| --- | --- | --- |
| G-1 | 本次判定基于**已确认的请求位置** `resume_after > 0`，且该请求被服务端以「位置可用」接受或明确拒绝 | 不生成 |
| G-2 | Welcome 明确返回了 `epoch`，且与请求时记录的 `epoch` **逐字节相同**（只能证明「标签未变」，不证明同一实例，§11.0.4.1 A-2） | 不生成（epoch 不匹配必须走重建；缺失/解码失败走 F-17） |
| G-3 | Welcome 明确返回 `first_available_sequence > 0`（即服务端确实发生了淘汰） | 不生成 |
| G-4 | `resume_after < first_available_sequence - 1`，即请求位置早于「最旧保留」的前一条 | 不生成 |
| G-5 | 无未提交事务；缺口判定不依赖任何 `attempt` 中间结果 | 延后判定 |
| G-6 | `history_complete=false` 只能作为弱的旁证，**不得单独**作为依据 | 不生成 |

### 12.2 epoch 与位置合法性决策表

| 情形 | `resync_required` | `first_available` 语义 | 是否可判缺口 |
| --- | --- | --- | --- |
| 同 epoch、位置在保留窗口内 | `false` | 有效（可比较） | 可（需 G-4） |
| 同 epoch、位置早于保留窗口 | `true`（`Unavailable{evicted_before+1}`） | 有效 | 可（需 G-4） |
| 同 epoch、`resume_after > last` | `true`（`Unavailable{0}`） | **无语义**（位置非法，不是历史缺口） | **否** |
| 跨 epoch | `true`（强制 `Unavailable{oldest:0}`） | **无语义** | **否** |
| Fresh（`resume_after=0`） | `false` | **无语义**（不判保留） | **否** |
| 无 epoch 返回/解析失败 | 任意 | 无语义 | 否，且置 `epoch_unverified` |

### 12.3 `first_available_sequence` 的适用边界

- 只在 G-1、G-2 成立时参与缺口计算。
- 它是「最旧仍保留的 sequence」，因此缺口区间为 **[`resume_after + 1`, `first_available_sequence`)**（半开区间，左闭右开）。
- 当 `resume_after + 1 == first_available_sequence` 时缺口为空，**不得**记录为缺口。
- Fresh 请求下即使 `first_available_sequence > 0`，也不得据此声称客户端丢失（可能本来就是新会话）。

### 12.4 五类「客户端未拿到连续历史」的区别

| 类型 | 服务端依据 | 客户端应记录 | 是否 `local_gap` |
| --- | --- | --- | --- |
| 同 epoch Journal 淘汰 | `Unavailable{evicted_before+1}` 或 `first_available > resume_after+1` | 缺口区间 + `local_gap` | **是**（满足 G-1..G-4） |
| epoch 不匹配拒绝 | `Unavailable{oldest:0}` | `stale` 业务状态 + 事务 | 否 |
| 非法位置（`resume_after > last`） | `Unavailable{0}` | 位置作废，不推断历史 | 否 |
| Fresh 初始化 | 接受 | 无缺口断言 | 否 |
| `history_complete=false` | `true`/`false` 与缺口无关 | `unproven` | 否（仅弱旁证） |

### 12.5 缺口记录规则

| # | 规则 |
| --- | --- |
| H-1 | 区间统一使用半开区间 `[from, to)`：`from = resume_after + 1`（下界，包含），`to = first_available_sequence`（上界，不包含）；`0 ≤ from < to ≤ 2^64−1`。区间合法性、类型与规范化见 §10.1.2 N-1..N-2a、N-4–N-7；**模型无法表达包含序列值 `2^64−1` 的区间**（N-2a），不得用溢出、饱和或截断绕过 |
| H-2 | 缺口一旦记录，**永不清除**（I-22）；只能随 epoch 归档为历史；同一 epoch 的多条缺口以集合保存，不得只保留首条 |
| H-3 | Fresh Welcome、普通重连、unary 预检、`history_complete=true` 均不得清除缺口 |
| H-4 | 多条缺口按 epoch + 区间取并集（§10.1.2 N-4 规范化）：仅合并重叠/相邻区间，**不得**把不连续区间扩大合并；输出有序、互不重叠、互不相邻且幂等；历史归档保留全部区间（§10.1.3 A-1..A-2） |
| H-5 | UI 只显示区间与「部分历史不可恢复」，不得显示具体丢失条数（除非区间可计算且测试覆盖） |
| H-6 | 缺口集合（无论区间数量）不得阻止消费（除 `epoch_unverified` 外），但必须永久可见；`gaps` 不参与 §5.5 |
| H-7 | 缺口判定失败时按 `unproven` 处理，不得乐观地记为 `verified` |

---

## 13. Fresh 连接的原子时序（P1-1/P1-2）

~~~text
[用户确认]                         phase: awaitingConfirmation → freshConnecting
  1. 冻结 `txnTicket = (batch, attempt)`；`freshChannels = unverified`
  2. 关闭旧 socket（旧 `streamGen` 作废）；不清理业务状态（提交时再处理）
  3. 新建 socket → `streamGen + 1`
  4. 发送 Hello{resume_after: 0, resume_scope: []}
  5. 等待「绑定票据的 Fresh Welcome」
     5a. 到达：依次校验 V1（票据/socket）→ V2（epoch）→ V4（resync=false）→ V3（通道）
     5b. 全部通过 → **同一临界区**（顺序固定）：
         ① `epochVerified = true`（V2 通过）、`finalTicketVerified = true`（V1/V4 通过）
         ② 提交 `gen + 1`、`businessState = valid(newEpoch)`
         ③ `freshChannels = verified|degraded`、完整性初始化
         ④ phase = steady、开消费门
     5c. 必需通道缺失 → `freshChannels = missingRequired` → phase = fatal（不提交、不消费）
     5d. 票据/epoch 不符 → 丢弃；超时 → rebuildFailed
     5e. **严禁** 5b 之前出现任何非 freshConnecting 的 phase；严禁「先 steady 再补校验」
  6. 首条 Event 若与 Welcome 连续到达：必须在 5b 完成之后才可消费（I-20）
~~~

| # | 时序规则 |
| --- | --- |
| SF-1 | 确认到 Fresh 之间不得插入任何 unary 结果或旧 Welcome 作为提交依据 |
| SF-2 | Fresh 必须 `resume_after=0` + `resume_scope=[]`；不得携带旧位置 |
| SF-3 | 票据在确认瞬间冻结；之后 `attempt` 变化即视为票据失效 |
| SF-4 | 提交是一个原子动作：phase、`gen`、`businessState`、`freshChannels`、完整性同时生效 |
| SF-5 | 通道校验失败与票据失败必须是不同状态（fatal vs 丢弃/重试） |
| SF-6 | 提交后立即允许消费；不得存在「已提交但消费门仍关」的中间态 |
| SF-7 | Fresh 期间收到的普通 Welcome（非本次 socket 的绑定 Welcome）一律丢弃（I-18） |
| SF-8 | 首条 Event 必须 `streamGen` 匹配；不匹配则丢弃该 Event 但保持已提交的 steady |


---

## 14. 失败路径（F-01 – F-20）

| # | 触发 | 目标 phase | 可否重试 | 是否消费 | UI |
| --- | --- | --- | --- | --- | --- |
| F-01 | 位置被拒（`resync=true`） | rebuilding | 自动进入证据收集 | 否 | 文案 1 |
| F-02 | epoch 变化 | rebuilding | 同上 | 否 | 文案 2 + 3 |
| F-03 | unary 预检失败/超时 | rebuildFailed | 是 | 否 | 文案 4 |
| F-04 | 本地业务状态重建失败 | rebuildFailed | 是 | 否 | 文案 4 |
| F-05 | 用户在 awaiting 阶段断开 | stopped | 手动重连 | 否 | 文案 5 |
| F-06 | Fresh socket 建立失败 | rebuildFailed | 是 | 否 | 文案 4 |
| F-07 | Fresh Welcome 超时 | rebuildFailed | 是 | 否 | 文案 4 |
| F-08 | Fresh Welcome 票据不匹配 | 保持 freshConnecting（丢弃）→ 超时 F-07 | 是 | 否 | 不变 |
| F-09 | Fresh Welcome epoch 与 E1 不一致 | rebuilding（同 batch，attempt+1） | 是 | 否 | 文案 2 + 3 |
| F-10 | 必需通道缺失 | **fatal** | 否（仅手动重连） | 否 | 文案 6 |
| F-11 | 可选通道缺失 | steady（degraded） | — | 是 | 文案 7 |
| F-12 | `resync_required=true` 出现在 Fresh 响应 | rebuildFailed | 是 | 否 | 文案 4 |
| F-13 | 连续拒绝超过 `maxResyncAttempts`（默认 5） | fatal | 否 | 否 | 文案 8 |
| F-14 | 协议/版本不兼容（`UNAUTHORIZED/PROTOCOL_ERROR`） | fatal | 否 | 否 | 文案 8 |
| F-15 | 用户主动停止/页面卸载 | stopped | 手动重连 | 否 | 文案 5 |
| F-16 | `stopped/fatal` 后迟到帧或回调 | 不迁移 | — | 否 | 不变 |
| F-17 | epoch 缺失、空串、解码失败，或完整性记录缺失/标签与 `observedEpoch` 不一致（无法归属业务状态/完整性记录）→ `epoch_unverified{epoch:null, reason:missing\|empty\|decode_error\|mismatch}` | **fatal** | 否（仅手动重连） | 否 | 文案 8 +「纪元无法验证」 |
| F-18 | steady 下 `freshChannels` 出现 `unverified`/`missingRequired`（实现缺陷/协议违例） | fatal | 否 | 否 | 文案 8 |
| F-19 | 旧 epoch 完整性记录（含全部缺口区间）无法原子归档，或新记录写入不在同一临界区：当前记录置 `epoch_unverified{epoch:null, reason:"archive_failed"}`，`observedEpoch` 不切换、归档不替换 | **fatal** | 否 | 否 | 文案 8 +「完整性记录无法归属」 |
| F-20 | 缺口区间非法（`from ≥ to`、负数、非整数、`to > 2^64−1`）导致整次报告被拒绝 | steady 保持原状态并记录协议违例；若发生在 epoch 切换/归档临界区 → 同 F-19 **fatal** | 报告可修正后重试；临界区失败否 | 依原记录状态（不得因拒绝而清缺口） | 文案 8（临界区）或仅日志 |

失败通用规则：任何失败都不得把 `businessState` 从 `none` 改为非 `none`，也不得 `gen+1`；失败原因必须保留可展示字段（`reason`、`evidence`、`attempts`）。

---

## 15. UI 文案（9 条，唯一来源）

| # | 场景 | 文案（中文为默认） | 必须包含 |
| --- | --- | --- | --- |
| 1 | 连接需要重建（位置被拒） | 服务端无法从上次位置继续。客户端将重建业务状态，历史可能不连续。 | 「无法继续」+「重建」 |
| 2 | epoch 变化（可能是服务端进程更换） | 服务端会话纪元已变化（可能是服务重启）。旧会话数据不再有效。 | 「纪元变化」+「旧数据无效」 |
| 3 | 等待人工确认 | 已准备好重建。点击「重建并继续」= 授权发起一次全新的连接握手；**通道权限仍待握手验证**，若必需通道不可用将停止恢复。 | 授权含义 + 通道待验证 |
| 4 | 重建失败 | 重建未完成：{reason}。可重试。 | 原因 + 可重试 |
| 5 | 已停止 | 连接已停止，未重建。重新连接将重新判定。 | 停止 + 重新判定 |
| 6 | 必需通道缺失 | 服务端未授予必需通道（{missing}）。无法安全继续。 | 缺失项 + 不可继续 |
| 7 | 可选通道缺失（degraded） | 已恢复，但未授予可选通道（{missing}）：部分日志/辅助功能不可用。数据完整性未受影响。 | degraded + 不影响完整性 |
| 8 | 致命错误 | 无法恢复：{reason}。请手动重新连接。 | 不可自动恢复 |
| 9 | 完整性未证明/有缺口 | 历史完整性：{未证明 \| 有缺口 [a, b)}。 | 不得写「完整」 |

文案规则：不得出现「已恢复全部数据」「数据完整」；不得把客户端推断写成服务端结论（须标注「客户端推断」）；确认文案必须同时出现「授权」与「通道待验证」。

补充：F-17（epoch 无法验证）复用文案 8，并在原因中写明「纪元无法验证」；F-18 复用文案 8 并展示违约的 `freshChannels` 值。`degraded`（文案 7）**只**对应 §5.1.1 的 `degraded`，不得用于 `unverified` 或「历史不完整」。

---

## 16. C-18 / C-20 / C-26 与 D33-A～F 的唯一归属（P1-6）

### 16.1 三项遗留测试的归属

| 测试 | 当前状态 | 真实语义 | **唯一主要归属** | 可被引用 |
| --- | --- | --- | --- | --- |
| C-18 | 已存在但**期望错误**（`pushChannel.test.ts:671-684` 向已 detach socket 投 Welcome，被视为「恢复成功」） | 迟到/旧 socket Welcome 必须被丢弃；自动确认必须删除 | **D33-B**（传输层 fencing + 移除自动确认） | D33-C（确认 UI）、D33-F |
| C-20 | 仅有「普通断线重连等价覆盖」的旧描述（`D30_CLIENT_RESYNC_DESIGN.md:369-405`） | 普通重连等价覆盖**不得**在恢复事务态成立；事务态一律丢弃 | **D33-C**（状态机 + 确认 UI） | D33-B、D33-F |
| C-26 | **未编写**（缺 DOM 环境；「上层未清旧状态时不得假装连续」） | 上层（hooks/组件）未清旧业务状态时，UI 不得展示为连续 | **D33-F**（测试补齐，需 DOM/testing 环境） | D33-C、D33-E |

原则：每项测试只有**一个**阶段作为交付责任；其余阶段只能引用，不得在验收清单中重复列为自己的交付。

### 16.2 测试组 → 阶段归属

| 组 | 覆盖 | 主要归属 |
| --- | --- | --- |
| E | epoch、位置合法性、`resume_after` 非法 | D33-B |
| H | 缺口前置条件与不清除 | D33-E |
| C | 通道契约、确认前后、必需/可选缺失 | D33-C（确认）、D33-D（通道校验） |
| D | 四代次 fencing、旧 attempt/旧 gen 回调 | D33-B |
| B | 业务状态四态、`resume_after=0` 场景 | D33-C |
| S | 状态机迁移、迟到 Welcome、重复 Welcome、stopped/fatal | D33-C |
| G | 失败重试、连续拒绝、协议不兼容 | D33-C |
| T | 测试基础设施（§17 全部条目落地） | D33-F |

**v5 补充**：E-09/E-10/E-11 属 epoch 类型与比较契约（§11.0），其主要归属为 **D33-A**（类型与 reducer 骨架），其余 E 组仍属 D33-B。C-09/D-06 的消费断言以 §5.5 为唯一来源。

**v6 补充**：E-12/E-13/E-14/E-16 属 Fresh 握手字段初始化与通道校验 → **D33-D**；E-15 属 epoch 语义 → **D33-A**；C-10 属确认授权 → **D33-C**；C-11/D-08/D-09 属状态机与回调 fencing → **D33-B**；H-05 属缺口不清除 → **D33-E**；S-08 属状态机丢弃 → **D33-B**。以上 11 条不重复计入其他阶段。

**v7 补充**：E-17/E-18 属记录类型合法性与 `epoch_unverified` 不可恢复 → **D33-A**；H-06..H-14 属缺口集合规范化与 `integrityHistory` 归档（纯 reducer，不接线运行时）→ **D33-A**；H-15 属旧回调/旧 `streamGen` fencing → **D33-B**；H-16 属归档原子性与 F-19 → **D33-A**。共 13 条，不改变 §16.2 的组默认归属，只按 §16.3 裁决到「失败时最先需要修改的模块」。

### 16.3 归属冲突的裁决

若某测试同时涉及两个阶段：**以「该测试失败时最先需要修改的模块」为归属**，并在 §17 的「迁移号」列标注对应迁移；冲突时由 §20 的阶段验收条件裁决，不得两处都写「交付」。


---

## 17. 测试矩阵（70 条 + 2 条未来扩展，15 字段）

记法：`epoch: same/changed/n-a`；`batch: n→n+1` 等；`streamGen: sg→sg+1`；业务状态列取 `none/valid/stale/unknown/epoch_unverified`；「消费」= 是否允许业务消费；「迁移号」对应 §5.4。每条必须能在 §5.4 找到对应迁移，或在 §10/§12/§14 找到规则编号。

v7 说明：`17.1–17.7` 的 57 条沿用原有 15 字段；v7 新增的 13 条集中在 **§17.10**，使用任务书要求的扩展字段（`observedEpoch`、`IntegrityRecord`、`gaps`、`integrityHistory`、唯一阶段）。两组同属一个矩阵，编号唯一、不重复计入。

### 17.1 E 组：epoch 与位置合法性

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E-01 | idle | Hello{0} + Welcome（`history_complete=true`） | 首次记录 | 不变 | 不变 | 不变 | sg→sg+1 | none | steady | 是 | 从 welcome 起点 | 正常 | I-1、I-17 | T1 |
| E-02 | idle | Hello{0} + Welcome（`history_complete=false`） | 首次记录 | 不变 | 不变 | 不变 | sg→sg+1 | none | steady | 是 | 同上 | 显示完整性未证明 | I-15、I-21 | T1 |
| E-03 | steady | Hello{>0} + Welcome（`resync=false`） | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是 | 续传（可能回放 N 条） | 正常 | I-16 | T3 |
| E-04 | steady | Hello{>0} + Welcome（`resync=true`，窗口淘汰） | same | n→n+1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 清空本地未提交 | 文案 1 | I-5、I-19 | T5 |
| E-05 | steady | Hello{>0} + Welcome（epoch 变化，强制 `Unavailable{0}`） | changed | n→n+1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 清空 | 文案 2 + 3 | I-3、I-21 | T5 |
| E-06 | steady | Hello{>0}，服务端 `resume_after>last` → `Unavailable{0}` | same | n→n+1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 清空；**不产生缺口** | 文案 1（无「纪元变化」） | I-22、G-4 | T5 |
| E-07 | steady | Hello{>0}，`first_available > resume_after+1`（同 epoch 淘汰） | same | n→n+1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 记录 `local_gap [ra+1, fa)` | 文案 9（有缺口） | I-22、H-1 | T5 |
| E-08 | steady | Hello{>0}，epoch 不匹配且 `first_available>0` | changed | n→n+1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | **不得生成缺口** | 文案 2 + 3 | G-2、I-21 | T5 |
| E-09 | steady | 收到 Welcome，`epoch=""`（空串/缺失） | **missing** | 不变 | 不变 | 不变 | sg→sg+1 | `epoch_unverified` | fatal | 否 | 不推进 | 文案 8 +「纪元无法验证」 | I-3、§11.0.2 | F-17 |
| E-10 | idle | 首连 Welcome，`epoch` 解码失败/非字符串 | **invalid** | 不变 | 不变 | 不变 | sg→sg+1 | `epoch_unverified` | fatal | 否 | 不推进 | 文案 8 +「纪元无法验证」 | I-3、§11.0.2 | F-17 |
| E-11 | steady | 普通重连 Welcome，epoch 与记录逐字节相同 | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是（谓词全满足时） | 续传 | **不显示**「纪元变化」 | §11.0.2、I-3 | T3 |
| E-12 | idle | 首连 Fresh Welcome（`W2`，`resume_after=0`，`bs=none`），必需通道齐备且含 `LOG` | first | 0 | 0 | 0 | sg→sg+1 | none | steady | 是（§5.5 十项全满足） | 从 Welcome 起点 | 正常；「连接已更新」 | I-28、§5.4.1 P-1 | T1 |
| E-13 | idle | 首连 Fresh Welcome **缺 `epoch` 字段**（`None`） | missing | 0 | 0 | 0 | sg→sg+1 | epoch_unverified | fatal | 否 | 不推进 | 文案 8 +「纪元无法验证」 | I-3、§11.0.2 | F-17 |
| E-14 | idle | 首连 Fresh Welcome 必需通道缺 `HEALTH` | first | 0 | 0 | 0 | sg→sg+1 | none | fatal（**不得先短暂 steady**） | 否 | 不推进 | 文案 6 | I-10、C-5 | T13 |
| E-15 | steady | 另一实例返回**逐字节相同**的 epoch（V-2b 碰撞场景，客户端不可区分） | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是 | 按同标签续传（行为同 A-1） | **不得**显示「已确认同一实例」；风险仍登记 V-2b | I-26、§11.0.4.1 | T3 |
| E-16 | idle | 首连 Fresh Welcome（`W2`），必需通道齐备但**缺可选 `LOG`** | first | 0 | 0 | 0 | sg→sg+1 | none | steady | 是（`freshChannels=degraded` 仍满足 §5.5） | 从 Welcome 起点 | 文案 7（degraded）；不得解释为历史不完整 | I-15、§5.1.1 F-5 | T1 |

### 17.2 H 组：缺口

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| H-01 | steady（已有 `local_gap`） | 普通重连 + `history_complete=true` | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是 | 续传 | 缺口仍在 | I-22 | T3 |
| H-02 | rebuilding（已有 `local_gap`） | 人工确认 + Fresh Welcome | changed | 不变 | 不变 | g→g+1 | sg→sg+1 | valid | steady | 是 | 重置 | 缺口归档为历史，不显示为已修复 | I-21、I-22 | T12 |
| H-03 | steady | `first_available == resume_after+1` | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是 | 续传 | **不记录缺口** | H-1、G-4 | T3 |
| H-04 | steady（`local_gap` 属 epoch1） | 收到 epoch2 Welcome | changed | n→n+1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 清空 | 缺口以「历史」呈现 | I-21 | T5 |
| H-05 | steady（`local_gap` 属 epoch1，无归档） | 普通重连 + `history_complete=false` | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是 | 续传 | **不得**据此生成新缺口，也不得清除既有 `local_gap` | I-22、G-6、§10.4 | T3 |

### 17.3 C 组：确认与通道

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| C-01 | rebuilding | 预检成功 + 本地重建完成 + 无未提交事务 | same | 不变 | 不变 | 不变 | 不变 | stale | awaitingConfirmation | 否 | 不变 | 文案 3（含「通道待验证」） | I-6、I-13 | T7 |
| C-02 | awaitingConfirmation | 用户点击确认 | same | 不变 | 不变 | 不变 | sg→sg+1 | stale | freshConnecting | 否 | 清空 | 文案 3 → 连接中 | I-4、I-7 | T11 |
| C-03 | freshConnecting | Fresh Welcome（票据匹配、channels ⊇ {S,H}、resync=false） | same | 不变 | 不变 | g→g+1 | sg 已+1 | valid | steady | **是** | 从 0 开始 | 正常 | I-14、I-20 | T12 |
| C-04 | freshConnecting | Fresh Welcome（必需通道缺 HEALTH） | same | 不变 | 不变 | **不变** | 不变 | stale | fatal | **否** | 不推进 | 文案 6 | I-10、I-15 | T13 |
| C-05 | freshConnecting | Fresh Welcome（channels={S,H}，无 LOG） | same | 不变 | 不变 | g→g+1 | 不变 | valid | steady | 是 | 从 0 开始 | 文案 7（degraded） | I-15 | T12 |
| C-06 | awaitingConfirmation | 试图消费一条 Event | same | 不变 | 不变 | 不变 | 不变 | stale | awaitingConfirmation | 否 | 不推进 | 无变化 | I-1、I-6 | T14 |
| C-07 | freshConnecting | 第二次点击确认 | same | 不变 | 不变 | 不变 | 不变 | stale | freshConnecting | 否 | 不变 | 忽略/禁用按钮 | I-7、SF-3 | T11 拒绝 |
| C-08 | rebuilding | 预检失败（`getHealth` 超时） | same | 不变 | 不变 | 不变 | 不变 | stale | rebuildFailed | 否 | 不变 | 文案 4 | I-6 | T8 |
| C-09 | idle（`resyncPending`） | 旧 unary `refresh` 成功（现状会自动确认） | n-a | 不变 | 不变 | 不变 | 不变 | unknown | awaitingConfirmation（或 rebuilding） | **否** | 不变 | 停留等待确认，**不自动恢复** | I-4 | T7（禁止路径） |
| C-10 | freshConnecting | 无人工确认记录却收到 `W4` 等价 Welcome（P-2 协议违例） | same | 不变 | 不变 | 不变 | sg→sg+1 | stale | fatal | 否 | 不推进 | 文案 8 | I-4、§5.4.1 P-2 | T13 |
| C-11 | freshConnecting | 票据/通道尚未验证时到达业务 `Event`（§5.5 未满足） | same | 不变 | 不变 | 不变 | sg→sg+1 | stale | freshConnecting | **否** | 不推进、不进入业务状态 | 无 | I-28、§5.5 | T14 |

### 17.4 D 组：四代次与 fencing

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| D-01 | rebuilding | 旧 attempt 的 unary 结果迟到（attempt 已+1） | same | 不变 | 1→2 | 不变 | 不变 | stale | rebuilding | 否 | 不变 | 无 | I-5、I-11 | T6 |
| D-02 | rebuilding | epoch 再变 + 旧 attempt 预检返回 | changed | 不变 | 1→2 | 不变 | 不变 | stale | rebuilding | 否 | 不变 | 无 | I-5、I-11 | T6 |
| D-03 | steady | 旧 `gen` 的业务结果返回 | same | 不变 | 不变 | g→g+1 | 不变 | valid | steady | 是 | 不覆盖新状态 | 无 | I-11 | T12 后 |
| D-04 | steady | 旧 `streamGen` 的 Event | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是 | 不推进 | 无 | I-2 | T15 |
| D-05 | steady | 旧 socket 迟到 Welcome（`streamGen` 旧） | same | 不变 | 不变 | 不变 | sg→sg+1 | valid | steady | 是 | 不推进 | 无 | I-2、I-9 | T15 |
| D-06 | freshConnecting | Fresh Welcome 后立即首条 Event（同临界区） | same | 不变 | 不变 | g→g+1 | 不变 | valid | steady | 是（首条被消费） | 从 Event 起点 | 正常 | I-14、I-20 | T18 |
| D-07 | freshConnecting | 同一 `streamGen` 的重复 Fresh Welcome | same | 不变 | 不变 | g→g+1 | 不变 | valid | steady | 是 | 不重置 | 忽略重复 | I-14 | T21 |
| D-08 | steady | epoch 已变后，旧 `IntegrityRecord` 的完整性回调到达且实现缺陷使 `streamGen` 未变 | changed | 不变 | 不变 | 不变 | sg 不变 | stale | rebuilding（T5 已进入） | 否 | 不推进 | 旧结果**不得**写入 `integrity` | I-27、§8.3 | T5 |
| D-09 | steady（`integrity.epoch` 与 `observedEpoch` 不一致，实现缺陷） | 任意业务帧到达 | same | 不变 | 不变 | 不变 | 不变 | valid | fatal（视为 `epoch_unverified`） | **否** | 不推进 | 文案 8 +「完整性记录无法归属」 | I-27、I-28、F-17、F-19 | F-17 |

### 17.5 B 组：业务状态有效性

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B-01 | idle（旧 epoch 状态残留） | Hello{0} + Welcome 接受 | changed | 0→1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 清空 | 文案 2 + 3；**不自动 steady** | I-17、I-19 | T2 |
| B-02 | idle（无任何业务状态，N-1 成立） | Hello{0} + Welcome 接受 | 首次记录 | 不变 | 不变 | 不变 | sg→sg+1 | none | steady | 是 | 从 welcome 起点 | 正常（文案不要求确认） | I-17 | T1 |
| B-03 | steady | Welcome epoch 变化（业务状态属旧 epoch） | changed | n→n+1 | 1 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 清空 | 文案 2 + 3 | I-16、I-21 | T5 |
| B-04 | idle | Hello{0} + Welcome 接受，`businessState=unknown` | 首次记录 | 0→1 | 1 | 不变 | sg→sg+1 | unknown | rebuilding | 否 | 清空 | 文案 3 | I-17 | T2 |
| B-05 | steady | Hello{>0} 被拒 + `businessState=valid` | same | n→n+1 | 1 | 不变 | sg→sg+1 | valid→stale | rebuilding | 否 | 清空 | 文案 1 | I-19 | T5 |

### 17.6 S 组：状态机与迟到帧

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| S-01 | rebuilding | 普通 Welcome（新 socket、`resync=false`、无票据） | same | 不变 | 不变 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 不推进 | 无（可日志） | I-18 | T14 |
| S-02 | rebuildFailed | 用户重试 | same | 不变 | 1→2 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 不变 | 文案 3 前置 | I-5 | T9 |
| S-03 | awaitingConfirmation | 用户重试 | same | 不变 | 1→2 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 不变 | 回到重建中 | I-5 | T10 |
| S-04 | rebuilding | 连续 6 次被拒（`maxResyncAttempts=5`） | 任意 | 不变 | 6 | 不变 | sg→sg+1 | stale | fatal | 否 | 不推进 | 文案 8 | I-12 | T20 |
| S-05 | stopped | 迟到 Event / Welcome | 任意 | 不变 | 不变 | 不变 | +1 | 不变 | stopped | 否 | 不推进 | 无 | I-12 | T19 |
| S-06 | fatal | 迟到回调 | 任意 | 不变 | 不变 | 不变 | +1 | 不变 | fatal | 否 | 不推进 | 无 | I-12 | T19 |
| S-07 | rebuilding | 事务期间传输层自动普通重连成功（新 `streamGen`） | same | 不变 | 不变 | 不变 | sg→sg+1 | stale | rebuilding | 否 | 不推进 | 文案 1/2 + 仍在重建 | I-18、I-20 | T14 |
| S-08 | steady | 同一 `streamGen` 内乱序到达的 `W1`（`resume_after` 早于当前位置） | same | 不变 | 不变 | 不变 | sg 不变 | valid | steady | 是 | **不推进**（丢弃） | 不显示纪元变化 | I-18、§1.2.1 W-2 | T14 |

### 17.7 G 组：失败与重试

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| G-01 | freshConnecting | Fresh socket 建立失败 | same | 不变 | 不变 | 不变 | sg→sg+1 | stale | rebuildFailed | 否 | 不变 | 文案 4 | I-8 | F-06 |
| G-02 | freshConnecting | Fresh Welcome 超时 | same | 不变 | 不变 | 不变 | 不变 | stale | rebuildFailed | 否 | 不变 | 文案 4 | I-8 | F-07 |
| G-03 | freshConnecting | Fresh Welcome 票据不匹配（`attempt` 旧） | same | 不变 | 1→2 | 不变 | 不变 | stale | freshConnecting（丢弃）→ 超时 rebuildFailed | 否 | 不变 | 不变 | I-9、I-14 | T16 |

### 17.8 覆盖对照（任务书 §七 的 24 类 + v5 增补 2 条 + v6 增补 4 条 + v7 增补 2 条 = 32 类）

| 要求类别 | 覆盖测试 |
| --- | --- |
| 1 Fresh 初始化 | E-01、E-02、E-10、B-02 |
| 2 Fresh Welcome 接受与拒绝 | C-03、C-04、G-03 |
| 3 普通 Welcome 与恢复事务冲突 | S-01、S-07 |
| 4 人工确认前后的状态迁移 | C-01、C-02、C-06、C-09 |
| 5 旧 socket 迟到 Welcome | D-05 |
| 6 旧 streamGen 事件 | D-04 |
| 7 同一 batch 多次 attempt | D-01、D-02 |
| 8 新 epoch 使旧证据失效 | E-05、E-09、B-03、D-02 |
| 9 页面内存仍持有业务状态且 `resume_after=0`（**非持久化**） | B-01、B-04 |
| 10 本地业务状态不存在 | B-02 |
| 11 业务状态 epoch 不匹配 | B-03、B-05 |
| 12 业务状态来源不明 | B-04 |
| 13 同 epoch Journal 淘汰 | E-07、H-01 |
| 14 epoch 不匹配拒绝 | E-05、E-08、E-09 |
| 15 非法 `resume_after` | E-06 |
| 16 Fresh 请求不生成 `local_gap` | E-01、H-02、E-08 |
| 17 `history_complete=false` | E-02 |
| 18 必需通道缺失 | C-04 |
| 19 可选通道缺失 | C-05、E-16 |
| 20 Fresh Welcome 与首 Event 连续到达 | D-06 |
| 21 重建失败后重试 | S-02、G-01 |
| 22 用户重复确认 | C-07 |
| 23 旧 attempt 回调迟到 | D-01、D-02 |
| 24 stopped/fatal 状态下迟到事件 | S-05、S-06 |
| 25（v5 增补）epoch 缺失/非法/不可比较 | E-09、E-10 |
| 26（v5 增补）epoch 相同**不得**当作有效证明 | E-11、E-15、B-03 |
| 27（v6 增补）首次 Fresh Welcome 完整初始化 / 缺 epoch / 必需通道缺失 / 可选通道缺失 | E-12、E-13、E-14、E-16 |
| 28（v6 增补）人工确认前不得提前开消费门 | C-10（及 C-02→C-06 顺序） |
| 29（v6 增补）完整性记录 epoch 绑定、记录归属不一致、旧回调迟到、新 epoch 不清除旧缺口 | D-08、D-09、H-05、（E-15 的同标签风险） |
| 30（v6 增补）乱序/事务期普通 Welcome 与所有消费条件满足前不得进入业务状态 | S-08、S-01、S-07、C-06、C-11 |
| 31（v7 增补）记录类型合法性：正常记录 epoch 必须非空、缺失/空串/解码失败 → `epoch_unverified`、该态不可静默恢复 | E-17、E-18、E-09、E-10 |
| 32（v7 增补）多缺口集合与历史归档：不连续区间保留、重叠/相邻合并、非法区间拒绝、新 epoch 隔离归档、归档失败 F-19、旧回调丢弃 | H-06、H-07、H-08、H-09、H-10、H-11、H-12、H-13、H-14、H-15、H-16 |

### 17.9 未来扩展（依赖 D-10，不计入当前 70 条）

以下两条**只**在「业务状态持久化」被独立授权（D-10 前置条件满足）后才进入矩阵；当前实现无持久化，故不以它们作为本阶段的验收条件，也不删除该风险。

| ID | 初始phase | 输入事件 | epoch | batch | attempt | gen | streamGen | 业务状态 | 预期phase | 消费 | sequence | UI/回调 | 不变量 | 迁移号 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P-01 | idle（持久化状态存在） | 页面装载 + 装载校验 epoch 失败 | changed | 不变 | 不变 | 不变 | n-a | stale | rebuilding → awaitingConfirmation | 否 | 清空 | 文案 2 + 3 | I-21、§11.6 | T2 |
| P-02 | idle（持久化状态存在） | 页面装载 + 装载校验 epoch 一致 | same | 不变 | 不变 | 不变 | n-a | valid | steady（经 Welcome 判定） | 是 | 从持久化位置续传（需服务端接受） | 无 | I-16、§11.6 | T3 |


### 17.10 v7 新增、v8 修订：完整性记录与缺口集合（13 条，扩展 15 字段）

字段说明：`epoch` 列表示输入事件的 epoch；`observedEpoch` 是事件处理后的当前标签；`IntegrityRecord` 只写 `kind/epoch/reason`；`gaps` 一律为**规范化后**的区间（`n` = `bigint` 字面量）；`integrityHistory` 写该事件的归档变化；「阶段」是唯一主要实施阶段。

| ID | 初始phase | 输入事件 | epoch | observedEpoch | IntegrityRecord（kind/epoch/reason） | gaps | integrityHistory | streamGen | 预期phase | 消费 | 预期UI/回调 | 不变量 | 规则/迁移 | 阶段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E-17 | steady | 实现违例：构造 `kind=unproven` 但 `epoch=""` 的记录 | empty | E1 | 拒绝构造 → `epoch_unverified / null / "empty"` | `[]` | 不变 | sg | fatal | 否 | 文案 8 +「纪元无法验证」 | I-29、I-24 | R-1、F-17 | D33-A |
| E-18 | steady（已有 `epoch_unverified`） | 同 epoch 普通重连 + `history_complete=true` + `ReplayComplete` | same | E1 | 保持 `epoch_unverified / null / "empty"`；**不得**转 `unproven/verified` | `[]` | 不变 | sg→sg+1 | fatal（保持） | 否 | 文案 8；不得显示「完整性已恢复」 | I-29、I-24 | R-3、F-17 | D33-A |
| H-06 | steady（`local_gap`） | 同 epoch 报告第二段缺口 `[30n,40n)`，与既有 `[10n,20n)` 不连续 | same | E1 | `local_gap / E1 / —` | `[[10n,20n),[30n,40n)]`（两段保留） | 不变 | sg | steady | 是 | 文案 9：两段区间均显示 | I-22、I-30 | H-4、R-6、N-4/N-5 | D33-A |
| H-07 | steady（`local_gap`，`[[10n,20n)]`） | 报告 `[15n,25n)`、`[25n,30n)`、重复 `[10n,20n)`；随后完全重放同一报告 | same | E1 | `local_gap / E1 / —` | 第一次 `[[10n,30n)]`；重放后不变（幂等） | 不变 | sg | steady | 是 | 文案 9：一段区间 | I-30 | N-4、N-5、R-6 | D33-A |
| H-08 | steady（`unproven`） | 乱序报告 `[50n,60n)`、`[10n,20n)`、`[30n,40n)` | same | E1 | `local_gap / E1 / —` | `[[10n,20n),[30n,40n),[50n,60n)]`（有序、互不相邻） | 不变 | sg | steady | 是 | 文案 9：三段区间 | I-30 | N-4、N-5 | D33-A |
| H-09 | steady（`local_gap`，`[[10n,20n)]`） | 报告非法区间 `[20n,20n)`、`[30n,20n)`、`[-1n,5n)`（同一批含一条合法 `[40n,50n)`） | same | E1 | `local_gap / E1 / —`（原记录不变） | `[[10n,20n)]`：**整次报告拒绝**，合法项也不得部分写入 | 不变 | sg | steady | 是（原记录） | 不显示文案 8；记录协议违例日志 | I-30 | N-1、F-20 | D33-A |
| H-10 | steady（`unproven`） | 报告边界：`[0n,1n)`、`[2^64−2,2^64−1)` 合法；`[2^64−1,2^64)` 溢出、`[2^64−1,2^64−1)`（`from` 不可为最大值）、`[-1n,0n)` 负数 | same | E1 | `unproven / E1 / —`（整次拒绝） | `[]`：合法项因同批非法项一并拒绝；单独重报合法项则接受 | 不变 | sg | steady | 是 | 不显示文案 8；记录协议违例日志 | I-30 | N-2、N-4、F-20 | D33-A |
| H-11 | steady（`local_gap` 属 E1，`[[10n,20n),[30n,40n)]`） | Welcome，epoch 变为 E2 | changed | E2 | 新记录 `unproven / E2 / —`（或 Fresh `verified`） | `[]` | 新增 `{epoch:E1, gaps:[[10n,20n),[30n,40n)]}` | sg→sg+1 | rebuilding | 否 | 文案 2+3；历史显示两段缺口 | I-21、I-27、I-30 | A-1、A-2、T5 | D33-A |
| H-12 | steady（`local_gap` 属 E1，同上） | Welcome，epoch 变为 E2（`history_complete=false`） | changed | E2 | 新记录 `unproven / E2 / —`；**不得**继承 E1 缺口 | 新记录 `[]`；E1 区间只在 `integrityHistory` | 新增 E1 归档（两段） | sg→sg+1 | rebuilding | 否 | 文案 2+3；当前纪元无缺口、历史有缺口 | I-21、I-30 | A-3、H-4 | D33-A |
| H-13 | steady（`verified`，E2；历史有 E1 `[[10n,20n)]`） | 同 epoch 再次 `ReplayComplete{history_complete=true}` | same | E2 | 保持 `verified / E2 / —` | `[]` | **不变**（E1 归档不清除/不缩减） | sg | steady | 是 | 不得显示「历史完整」；E1 缺口仍可见 | I-21 | A-5、H-05、§10.4 | D33-A |
| H-14 | steady（E1，`local_gap`，`gaps=[[10n,20n),[30n,40n)]`） | ① epoch 变化被拒 Welcome（W3，`resync=true`）→ 同一临界区归档 E1 全部区间→写 E2 记录→观测 E2→关闭并重建 socket；② 重建后**当前协调器**在 rebuilding 中发起幂等归档重试，携带 E1 既有归档 + 合法新报告 `[25n,35n)`，fencing 为当前 `streamGen/batch/attempt`（非旧回调） | changed（仅第一次） | E1→E2；第二次保持 E2 | 第一次后新记录 `unproven 或 verified / E2 / —`；第二次当前记录**不变** | 当前 `[]`；E1 归档 `[[10n,20n),[25n,40n)]`（`[25n,35n)` 与 `[30n,40n)` 重叠合并；`[10n,20n)` 保留） | **一条** E1（第二次不新增、不覆盖、不丢区间、不重复区间） | sg→sg+1（第一次因拒绝 Welcome 关闭重连；第二次幂等重试不递增） | rebuilding（第二次后仍 rebuilding，不得因归档重试进入 steady） | 否 | 文案 2+3；历史显示两段；不得出现两条 E1 | I-21、I-27、I-30 | A-1、A-2、A-8、T5 | D33-A |
| H-15 | steady（E2，`verified`；历史 E1 `[[10n,20n)]`） | 旧 `streamGen`/旧 `batch,attempt` 的 `ReplayComplete`（自称 E1，`[[50n,60n)]`） | E1（迟到） | E2 | 保持 `verified / E2 / —` | `[]` | **不变**：不得新增/修改 E1 归档 | sg（旧帧） | steady | 是 | 不变；仅丢弃日志 | I-11、I-27 | §8.3、A-7、B-1 | D33-B |
| H-16 | steady（E1，`local_gap` `[[10n,20n)]`） | Welcome，epoch 变为 E2；归档写 `integrityHistory` 失败（注入） | changed | **E1（不切换）** | `epoch_unverified / null / "archive_failed"` | `[]`（当前记录；E1 区间保留在 `integrityDiagnosticSnapshot`，不得作为可消费的 `local_gap`） | 不变（不替换、不新增） | sg→sg+1 | fatal | 否 | 文案 8 +「完整性记录无法归属」 | I-27、I-29 | F-19、A-4 | D33-A |


### 17.10.1 H-14 展开：合法重复归档与 A-7 的边界

H-14 的测试主体是**合法的、受当前协调器控制的重复归档操作**，不是旧 epoch 迟到回调。二者必须分开验证：H-14 走 A-8，H-15 走 A-7。

| 步骤 | 动作 | 发起者 / 入口 | fencing | 输入 | 预期结果 |
| --- | --- | --- | --- | --- | --- |
| 1 | 初始状态 | — | — | E1 为当前 epoch；E1 当前记录 `local_gap`，`gaps=[[10n,20n),[30n,40n)]`；`integrityHistory` 无 E1 归档 | phase=steady；允许消费 |
| 2 | 第一次归档（epoch 切换） | 当前协调器；epoch 切换临界区 | 当前 `streamGen=sg`、`batch`、`attempt` | 归档 E1 的**全部**缺口区间 | 原子写入一条 E1 归档 `{gaps:[[10n,20n),[30n,40n)]}`；写新记录（E2）；`observedEpoch=E2`；`gen+1`；拒绝 Welcome 触发重连 → `streamGen+1`；phase=**rebuilding**、不可消费 |
| 3 | 第二次归档（幂等重试） | **当前协调器**显式调用归档 API（重试路径），非异步回调 | **当前** `streamGen=sg+1`、`batch`、`attempt`（重连后的当前值；幂等重试不换 socket、不增 `streamGen`） | 携带 E1 既有归档 + 合法新报告 `[25n,35n)` | E1 仍只有一条归档；`gaps=normalize([[10n,20n),[30n,40n)] ∪ [[25n,35n)]) = [[10n,20n),[25n,40n)]`；无重复、无丢失 |
| 4 | 触发条件校验 | 同上 | 同上 | A-8 ①–④ 全部满足 | 若任一不满足（旧 `streamGen`、旧 `attempt`、无既有归档、试图改 epoch/phase）→ 拒绝并记协议违例，不写入 |
| 5 | 第二次归档后的状态 | — | — | — | `observedEpoch` **保持 E2**；当前记录（E2）**不变**；`integrityHistory` 不新增第二条 E1；phase=**rebuilding（不变）**、继续不可消费；消费谓词不变 |
| 6 | 旧回调隔离 | 旧 `streamGen`/旧 `attempt` 的异步回调（H-15） | 旧值 → fencing 失败 | 自称 E1 的迟到报告 | 在 §8.3 第一道 fencing 即被丢弃：**不进入**归档合并、**不调用** A-1/A-8、**不修改** `integrityHistory`、**不改变**当前 phase |

**H-14 与 H-15 的分工（不得合并）**：

- **H-14**：合法、fencing 有效、由当前协调器发起的幂等重试；验证「重复归档不产生第二条记录、只做并集、不改当前 epoch」。
- **H-15**：旧 `streamGen`/旧 `attempt` 的迟到回调；验证 `A-7` 的「旧回调不得改写归档与当前记录」，属于 D33-B 的传输层 fencing。
- 不得把 H-14 的第二次归档伪装成旧 `streamGen` 回调来「顺便」覆盖 A-7；也不得因为 H-15 存在就删掉 H-14 的幂等性验证。

---

## 18. 债务登记（D-1 – D-12）

| # | 债务 | 影响 | 归属 |
| --- | --- | --- | --- |
| D-1 | 客户端无完整性记录类型，只有 `historyIncomplete` 提示；v6 已给出 `IntegrityRecord` 设计（§10.1.1），实施时必须先落地 | 跨重连丢失「已知缺口」；未落地则消费谓词永不满足（V-7） | D33-A（模型）、D33-E（判定） |
| D-2 | `resumeConsumption` 无 fencing，可被任意调用 | 自动确认即由此路径进入 | D33-B |
| D-3 | 无统一 reducer，UI 与 hooks 各自合并状态 | 迟到回调可覆盖 | D33-A |
| D-4 | `usePlatformConnection` 自动确认（:181-190） | 违反 I-4 | D33-B |
| D-5 | `grantedChannels` 只增不减、无来源校验 | 旧 epoch 通道被误用 | D33-D |
| D-6 | 测试缺 DOM 环境（C-26） | 上层行为不可测 | D33-F |
| D-7 | `contains_gap` 恒 false，但被客户端忽略 | 语义陷阱 | D33-E（文档） |
| D-8 | 无部署配置证明单实例 | V-1 阻断 | 运维/架构 |
| D-9 | CI 结果核验依赖本机 git 凭据（V-5） | 交付证据受限 | 仓库 |
| D-10 | 无业务状态持久化（也无 epoch 校验） | 刷新即丢状态；若将来引入必须补 §11.6 | D33-A（前置条件） |
| D-11 | epoch 不可比较、不持久化、无跨主机唯一保证（§11.0.3） | 多实例/时钟回退/PID 复用下「同一 epoch」推理可能失效，且客户端不可检测 | 服务端/运维（V-2b；改进需 D-30 级授权） |
| D-12 | CI 集成测试硬编码端口 50051，无回退/重试：runner 上 bind 返回 os error 10013（WSAEACCES）即整步失败 | Python job 偶发失败；同代码上轮通过、本轮失败；与提交内容无关 | 仓库/CI（本轮只调查，不改 ci.yml） |

---

## 19. 修改白名单（实施阶段适用）

| 阶段 | 允许修改（精确路径） |
| --- | --- |
| D33-A | `web/src/models.ts`、新增 `web/src/state/recoveryController.ts`（或等价单一文件） |
| D33-B | `web/src/api/pushChannel.ts`、`web/src/hooks/usePlatformConnection.ts` |
| D33-C | `web/src/state/recoveryController.ts`、`web/src/App.tsx`、确认 UI 组件（新增或 `web/src/components/` 下） |
| D33-D | `web/src/api/pushChannel.ts`（仅通道校验与票据）、`web/src/state/recoveryController.ts` |
| D33-E | `web/src/state/recoveryController.ts`、完整性记录模块（新增）、`web/src/App.tsx`（展示） |
| D33-F | `web/src/api/pushChannel.test.ts`、新增测试文件、`web/src/api/testing.ts`、`docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md`（仅状态更新） |

禁止：任何 `crates/`、`proto/`、`config/`、`.github/`、依赖文件（`package.json`、`Cargo.toml`、lock 文件）、`docs/D30_*.md`。

---

## 20. D33-A～F 阶段归属（八字段，每阶段唯一交付）

### 20.1 D33-A 类型与 reducer 骨架

| 字段 | 内容 |
| --- | --- |
| 输入 | 本设计 §5、§8、§11、§10 |
| 修改白名单 | `web/src/models.ts`、新增 `web/src/state/recoveryController.ts` |
| 实施任务 | 定义 `RecoveryPhase`、`BusinessStateRecord`、`IntegrityRecord`、`fencing key`；实现纯 reducer 与判定函数（`canConsume/canProbe/canConfirm/canOpenFresh`）；不接线 UI |
| 测试任务 | **纯函数 reducer 单测（无 DOM、无网络、无传输层接线）**：① 保留原有 reducer 迁移 **E-01/E-03/B-02/C-01/T1/T3/T7**；② 新增类型与归档模型 **E-17/E-18、H-06～H-14、H-16**（见下表）；③ **H-15 不在本阶段**（传输层旧回调 fencing，归 D33-B）；④ 跨阶段集成与覆盖率验收归 D33-F |
| 验收条件 | 类型与 reducer 落地；单测绿；**不改动运行时行为**（feature 未启用） |
| 前置依赖 | **V-1 得到证实；V-2a 已核实；V-2b 已书面接受或关闭**（见 §22） |
| 阻断条件 | V-1 未证实；V-2b 未接受；或要求把正在运行的 `App.tsx` 行为一并切换 |
| 回滚方式 | 纯新增 + 类型扩展，revert 提交即可，无运行时副作用 |

**D33-A 测试清单（19 条，与 §17.10 归属一致）**

| 组 | 测试 | 断言要点 | 测试类型 |
| --- | --- | --- | --- |
| 类型合法性 | E-17 | 构造 `kind=unproven` 且 `epoch=""` 被拒绝 → `epoch_unverified{reason:"empty"}`；不得接受空 epoch | 纯函数 |
| 类型合法性 | E-18 | 既有 `epoch_unverified` 在 `history_complete=true` 的普通重连后**不得**静默转成 `unproven`/`verified` | 纯函数 |
| 多缺口集合 | H-06 | 不连续区间 `[10n,20n)` 与 `[30n,40n)` 两段均保留 | 纯函数（`normalize`） |
| 多缺口集合 | H-07 | 重叠 `[15n,25n)`、相邻 `[25n,30n)` 合并为 `[10n,30n)`；重复区间去重；重放幂等 | 纯函数（`normalize`） |
| 多缺口集合 | H-08 | 乱序输入排序为有序、互不重叠、互不相邻 | 纯函数（`normalize`） |
| 多缺口集合 | H-09 | 同批含任一非法区间 → **整批拒绝**，合法项不得部分写入 | 纯函数（`normalize`） |
| 多缺口集合 | H-10 | uint64 边界：`[0n,1n)`、`[2^64−2,2^64−1)` 合法；`[2^64−1,2^64)`、`[2^64−1,2^64−1)`、负值非法；**任何区间不得包含 `2^64−1`** | 纯函数（`normalize`） |
| 历史归档 | H-11 | 多缺口完整归档：切换 epoch 时 E1 **全部**区间原子写入 `integrityHistory` | 纯函数（归档 reducer） |
| 历史归档 | H-12 | 新 epoch 不继承旧缺口；旧区间只在 `integrityHistory` | 纯函数（归档 reducer） |
| 历史归档 | H-13 | 新 epoch `history_complete=true` 不清除、不缩减旧归档 | 纯函数（归档 reducer） |
| 历史归档 | H-14 | 合法重复归档幂等：一条 E1、并集合并、不改当前 epoch/记录/phase（按 §17.10.1 的六步） | 纯函数（归档 reducer） |
| 历史归档 | H-16 | 归档失败（注入写失败）→ 不切换、不新增、当前记录 `epoch_unverified{reason:"archive_failed"}` 且进 fatal | 纯函数（失败原子性） |
| 原有迁移 | E-01、E-03、B-02、C-01、T1、T3、T7 | 原有 reducer 迁移不回归；期望不因本轮修订而改写 | 纯函数 |

**阶段职责边界（防止用改归属掩盖测试缺失）**

1. **D33-A 只做**：类型定义、纯 reducer、缺口规范化（N-1..N-7）、`IntegrityRecord` 四态、`integrityHistory` 归档模型、归档失败原子性（A-4/A-7/A-8）。所有断言通过直接喂入事件/记录完成，**不引入 DOM 环境、不新增依赖、不接传输层**。
2. **D33-B 独占**：传输层 `streamGen/batch/attempt` 注入与校验、旧 socket/旧回调 fencing、删除自动确认；**H-15 留在 D33-B**，不得移入 D33-A。
3. **D33-F 独占**：完整测试矩阵集成验收、覆盖率、跨阶段回归、DOM/E2E harness（C-26）；D33-A 不得为了「测试看起来齐全」把集成测试改挂到自己名下。
4. 若某断言必须依赖尚未实现的能力（真实 socket、UI 渲染、E2E），则明确标记为「D33-F 集成测试」并保持缺口可见；**不得**只改「阶段」列掩盖未实现。

### 20.2 D33-B 传输层 fencing 与移除自动确认

| 字段 | 内容 |
| --- | --- |
| 输入 | §8、§7.5、C-18 |
| 修改白名单 | `web/src/api/pushChannel.ts`、`web/src/hooks/usePlatformConnection.ts` |
| 实施任务 | 所有帧/回调携带并校验 `streamGen/batch/attempt`；删除自动确认（:181-190）；旧 socket/旧 streamGen 帧丢弃 |
| 测试任务 | **C-18 期望改为「丢弃 + 不提交」**；D-01/D-04/D-05 落地；E 组回归 |
| 验收条件 | C-18 由失败转通过；无自动 `resumeConsumption` 调用；既有 65 passed 不回归 |
| 前置依赖 | D33-A |
| 阻断条件 | 若删除自动确认导致现有 E2E 断言无法在单测内表达 → 需先补可注入测试 harness |
| 回滚方式 | revert；自动确认可通过开关临时恢复（仅用于对照，不得作为最终状态） |

### 20.3 D33-C 恢复协调器与确认 UI

| 字段 | 内容 |
| --- | --- |
| 输入 | §5、§7.1–7.4、§11、§15 |
| 修改白名单 | `web/src/state/recoveryController.ts`、`web/src/App.tsx`、确认 UI |
| 实施任务 | 接线 reducer：rebuilding/rebuildFailed/awaitingConfirmation；重建前证据 E1–E5；确认按钮与文案；业务状态四态判定 |
| 测试任务 | C-01..C-09（除通道校验）、B-01..B-05、S-01..S-07、C-20 重写 |
| 验收条件 | 无自动恢复；确认后才进入 freshConnecting；事务期间普通 Welcome 不迁移 |
| 前置依赖 | D33-B |
| 阻断条件 | V-1 未证实；或产品要求「确认不二次弹窗」被改为多次弹窗 |
| 回滚方式 | UI 与接线层 revert；reducer 可保留（未接线即无行为） |

### 20.4 D33-D Fresh 握手与通道校验

| 字段 | 内容 |
| --- | --- |
| 输入 | §7.3、§8，C-19 |
| 修改白名单 | `web/src/api/pushChannel.ts`（通道/票据）、`web/src/state/recoveryController.ts` |
| 实施任务 | Fresh 连接（`resume_after=0`、`resume_scope=[]`、新 socket）；票据绑定；V1–V5 校验；必需缺失 → fatal；可选缺失 → degraded |
| 测试任务 | C-03、C-04、C-05、D-06、D-07、G-03；C-19 期望更新 |
| 验收条件 | 必需通道缺失绝不消费；degraded 只提示；首条 Event 不丢 |
| 前置依赖 | D33-C |
| 阻断条件 | 服务端 Fresh 行为与 `hub.rs:335-388` 不一致（需重新核对） |
| 回滚方式 | revert；旧 `rebuildFresh` 路径保留 |

### 20.5 D33-E 完整性记录与缺口判定

| 字段 | 内容 |
| --- | --- |
| 输入 | §10、§12 |
| 修改白名单 | `web/src/state/recoveryController.ts`、完整性记录模块（新增）、`web/src/App.tsx`（展示） |
| 实施任务 | 四态记录按 epoch 归属；G-1..G-6 判定；H-1..H-7 规则；不可清除性 |
| 测试任务 | 接线与展示层集成：E-07、E-08、E-02，以及 H-01～H-05 的跨重连/跨 epoch 集成形态。纯模型口径（E-17/E-18、H-06～H-14、H-16）已由 **D33-A** 覆盖，本阶段不重复、不改归属；H-15 仍归 D33-B |
| 验收条件 | 缺口不被清除；跨 epoch 归档；`history_complete` 只推进同 epoch |
| 前置依赖 | D33-C |
| 阻断条件 | 无（纯客户端计算） |
| 回滚方式 | revert；记录模块可整体移除而不影响恢复主流程 |

### 20.6 D33-F 测试补齐与文档收尾

| 字段 | 内容 |
| --- | --- |
| 输入 | §17 全矩阵、C-18/C-20/C-26 |
| 修改白名单 | 测试文件、`web/src/api/testing.ts`、本设计文档状态 |
| 实施任务 | 70 条测试落地（P-01/P-02 不计入，待 D-10）；C-26 需 DOM 环境（引入方案须另行授权）；更新 D-30-D 条件清单（**不得自行判定 D-30-D 通过**） |
| 测试任务 | 全矩阵；覆盖率对齐 32 类（24 + v5 2 + v6 4 + v7 2） |
| 验收条件 | 全部条目可追溯；C-18/C-20/C-26 归属唯一且通过 |
| 前置依赖 | D33-A..E |
| 阻断条件 | 引入 DOM 测试框架需新依赖（**当前产品决策：有趣地限制依赖，最多 1 个 devDependency，且须单独批准**） |
| 回滚方式 | 仅测试与文档，revert 不影响生产 |

---

## 21. 回滚策略

1. 本设计不引入持久化与数据迁移，回滚无数据损失。
2. 每个阶段独立 commit；D33-X 回滚 = revert 该阶段提交，不改动其他阶段。
3. D33-B 删除自动确认后，若线上出现「无法自动恢复」的运营问题，只能以开关临时恢复并登记，**不得**把开关作为最终状态。
4. D33-D 的 fatal 路径若误判（必需通道判定错误），回滚到「仅提示、不 fatal」必须以产品决策形式记录，不得静默修改。

---

## 22. 协议限制（L）与未决风险（V）

### 22.1 协议限制（不可由客户端绕过）

> 编号说明（v6）：本节 `L-1..L-9` 是**协议限制**；§12.1 的缺口前置条件已改为 `G-1..G-6`，两者不得混用。

| # | 限制 |
| --- | --- |
| L-1 | 无 unary 通道授予接口（`system.proto:98-111`）→ 确认阶段无法预知通道 |
| L-2 | `ReplayComplete.contains_gap` 恒 false（`events.proto:169-173`）→ 不能用作完整性证据 |
| L-3 | 无客户端业务状态查询接口 → 只能靠 §11.2 的本地证明 |
| L-4 | 客户端无业务状态持久化（当前）→ 刷新必为空，符合 N-1 |
| L-5 | `Resynchronise` 无原因字段（`models.ts:79-92` cause 仅 `unknown`）→ UI 只能推断 |
| L-6 | 无 per-channel 授予/撤销接口 → 通道只能整体重建 |
| L-7 | `events.proto` 无「客户端是否曾有游标」字段 → N-4 不可满足 |
| L-8 | 服务端 Fresh 不判保留（`hub.rs` fresh 分支）→ Fresh 不产生缺口证据 |
| L-9 | `Welcome.epoch` 是 opaque 字符串，无排序/持久化/跨主机唯一保证（§11.0.3）→ 客户端只能相等比较 |

### 22.2 未决风险 / 阻断条件

| # | 风险 | 影响 | 状态 |
| --- | --- | --- | --- |
| V-1 | **部署是否单实例未证实**（仓库无 Dockerfile/compose/k8s/systemd；仅单进程绑定两个监听） | 多副本时 epoch/Journal 语义与本设计假设不同 | **阻断 D33-A** |
| V-2a | 同进程内 epoch 稳定且互异、同机重启高概率可区分（`hub.rs:36-53`、`:968-974`） | 若这条不成立，本设计全部「同一 epoch」前提失效 | **已核实**（不再阻断） |
| V-2b | epoch 碰撞：PID 复用 + 启动时刻相同、时钟回退、多主机空间重叠；客户端不可检测 | 「同一 epoch」可能误判为同一序列空间，旧记录被错误接受 | **阻断 D33-A**（需运维书面接受风险，或服务端引入持久化世代 D-11） |
| V-3 | 无服务端「客户端业务状态」查询 | 依赖本地证明 N-1..N-3 | 已接受（设计内） |
| V-4 | 确认阶段无法预知通道 | 可能出现「确认后才发现通道缺失」 | 已接受（文案 3/6） |
| V-5 | CI 结果核验依赖凭据：本仓库私有，匿名 API 403；v6 已用本机 git 凭据读取 Actions API（只读），可核验 run/job/日志 | 交付仍可能因凭据缺失而只能写「未核验」；不得据「无代码变更」推断 CI 无关（v6 已证伪该推断：同代码 CI 亦失败） | 持续（已缓解，未关闭） |
| V-6 | C-26 需 DOM 环境 | D33-F 可能受阻 | 未决 |
| V-7 | 完整性记录与缺口集合模型为本设计**新增**（当前无类型、无 `integrityHistory`）；若实施时先做通道/状态而暂不做记录，谓词永远无法满足 | D33-A 骨架必须先落 `IntegrityRecord`（判别联合）与 `integrityHistory`（按 epoch 唯一、保留全部区间），否则 D33-D/E 无法验收 | 未决（由 §20.1 验收条件约束） |

### 22.3 D33-A 的启动结论

**结论：D33-A 暂不具备启动条件。**

理由：本设计的全部状态迁移都建立在「epoch 是单个权威序列空间 + 部署是单实例」的前提上。V-2a（同进程互异、同机重启可区分）已由源码与现有单测核实；但 **V-2b（碰撞不可检测）无法由当前实现证明**，而 V-1（单实例）仍无运维证据。在二者关闭前实施，可能出现「按设计正确、按部署错误」的实现。

注意：**不得**把 V-2a 的核实解释为 V-2 全部关闭，也不得据此解除 §11.0.3 的碰撞风险。

解除条件（同时满足）：

1. V-1：以部署配置/运维记录证明单实例（或明确多实例下的 epoch 语义）。
2. V-2b：由运维/架构书面接受锁定风险（记录于 D-11），或服务端实现持久化世代/`instance_id` 后重新取证。
3. V-2a 证据复核：`hub.rs:36-53`、`:968-974` 在实施期间保持有效（若服务端改动 epoch 生成，必须重审本设计）。
4. 产品确认：确认不二次弹窗、确认文案（含「通道待验证」）、不提供取消重建按钮。

---

## 23. 修订对照（v3→v4 保留，v4→v5 与 v5→v6 增补）

### 23.1 六项 P1

| # | v3 | v4 | 落点 |
| --- | --- | --- | --- |
| P1-1 | 确认前要求通道已满足，且声称 unary 可预检通道 | 重建前仅 E1–E5；`awaitingConfirmation.freshChannels=unverified`；Fresh 后 V1–V5 校验；必需缺失 fatal | §7、§5.4 T11–T13、§10.5 C-2、§17 C 组 |
| P1-2 | 普通 Welcome 可把重建中推回 steady | Welcome 六类分类；phase×Welcome 矩阵；事务态一律丢弃；Fresh 绑定 `(streamGen,batch,attempt)` | §1.3、§5.2、T14–T16、§8、§13 |
| P1-3 | `resume_after=0` ⇒ 直接 steady | `BusinessStateRecord` 四态 + N-1..N-4 证明；S4a/S4b 分离；不明则保守 | §11、§4.2、T1/T2/T17、§17 B 组 |
| P1-4 | 缺口公式可脱离 epoch 使用 | G-1..G-6 前置；五类情形区分；Fresh/非法位置/跨 epoch 均不生成；缺口不可清除 | §12、§10、§17 E/H 组 |
| P1-5 | 两键/三键 fencing 混用 | 四代次定义 + 唯一 key + 回调携带矩阵 + 8 条禁止项 | §8、§17 D 组 |
| P1-6 | C-18/C-20/C-26 与阶段归属含糊 | 每测试唯一主要归属；每阶段八字段 | §16、§20 |

### 23.2 P2 与一致性修订

| # | v3 问题 | v4 处理 |
| --- | --- | --- |
| 1 | revalidating 语义含糊 | 删除；§4.2 R-4.2.1 说明协议上不可达 |
| 2 | 完整性四态与消费关系不明 | §10.1 明确唯一阻断态 `epoch_unverified`；§5.5 同步 |
| 3 | Fresh 驱逐被当作客户端缺口依据 | §10.3、§12.3 明确 Fresh 不判保留 |
| 4 | UI 文案与状态不同步 | §15 九条，与 §5.4/§13 一一对应 |
| 5 | 测试矩阵无迁移号 | §17 每条含迁移号或规则号 |
| 6 | 债务与阶段无映射 | §18 每项债务标注归属阶段 |
| 7 | 白名单路径不精确 | §19 精确文件 |
| 8 | connectionId 用途未定 | §4.4：仅诊断，不参与判定 |
| 9 | 「历史完整」措辞风险 | §15 文案 9、§10.4 禁止措辞 |
| 10 | C-18 期望错误未被指出 | §16.1、§17 C-09 明确 |

### 23.3 统计

章节 0–24 连续；状态 8；迁移 T1–T21；不变量 I-1–I-30；失败 F-01–F-20；测试 **70 条**（E18 / H16 / C11 / D9 / B5 / S8 / G3，另有 P-01/P-02 未来扩展 2 条不计入；v8 不新增测试，只重写 H-14 并明确归属）；阶段 6 个；债务 12 项；协议限制 9 条；归档规则 A-1–A-8；问题 P-01–P-27；风险 7 条（V-1、V-2a、V-2b、V-3..V-6）。

### 23.4 v4 → v5 修订对照

| # | v4 问题 | v5 处理 | 落点 |
| --- | --- | --- | --- |
| 1 | `BusinessStateRecord.epoch: number \| null`，与 proto/客户端 `string` 不一致 | 统一为 `string \| null`；新增 §11.0 三条契约（类型、比较、真实性质） | §11.0、§11.1、§1.3、§1.9 |
| 2 | V-2 要求「重启后严格单调递增」，当前实现不可满足 | 拆为 V-2a（可核验，已核实）与 V-2b（不可证明，仍阻断）；不改服务端、不虚构能力 | §22.2、§22.3、§18 D-11 |
| 3 | `freshChannels` 四词混用、消费权限不一致 | 唯一四态模型 + 唯一消费谓词；`degraded` 不再被写成 `unverified` | §5.1.1、§5.5、§5.2、§7.3、§13、§14、§10.5 C-8/C-9 |
| 4 | epoch 相同/不同被当成业务状态安全结论 | §11.0.4 三条边界；消费谓词要求 `epochVerified` | §11.0.4、§4.1 第 6 问、§5.5 |
| 5 | `epoch` 缺失/非法无失败路径 | 新增 F-17/F-18；`epoch_unverified` → fatal | §14、§10.1 |
| 6 | B-01/B-04 被标为「持久化」；测试数未随新增更新 | 改为「页面内存残留」；新增 E-09–E-11 与未来扩展 P-01/P-02（不计入） | §17.5、§17.1、§17.8、§17.9 |

### 23.5 v5 → v6 修订对照

| # | v5 问题 | v6 处理 | 落点 |
| --- | --- | --- | --- |
| 1 | T1 未初始化消费谓词的全部条件；三条连接路径无独立定义 | 新增 §5.4.1 P-1/P-2/P-3 逐字段契约 + P-1..P-5 规则；T1 改为原子提交；§5.1 定义六个控制器字段语义（含 `finalTicketVerified` 无票据置真的边界） | §5.1、§5.4 T1、§5.4.1、§5.5、§6 I-28 |
| 2 | epoch 相等被当成实例/安全证明；依赖它的推导未逐项审计 | 新增 §11.0.4.1 A-1..A-6 审计表（每项分列「代码能证明/部署前提/无法检测/V-2b 影响」）；§11.0.2 改为「仅标签匹配」 | §11.0.2、§11.0.4.1、§1.3、§12.1 G-2、§17 E-15 |
| 3 | 完整性记录未绑定当前 epoch；旧 epoch 结果可污染新状态 | 新增 §10.1.1 `IntegrityRecord` 模型 + R-1..R-5；§10.2 增补 5 行迁移；§5.5 谓词加入 `integrity.epoch === observedEpoch`；新增 I-27、F-19；§8.2 说明 epoch 不进 fencing key | §10.1.1、§10.2、§5.5、§6 I-27、§8.2、§8.3、§14 F-19 |
| 4 | 测试矩阵未覆盖首次初始化、epoch 绑定、回调隔离 | 新增 E-12/E-13/E-14/E-15/E-16、C-10/C-11、D-08/D-09、H-05、S-08（46→57）；§17.8 增补覆盖行 | §17.1、§17.3、§17.4、§17.2、§17.6、§17.8 |
| 5 | §1.2.1 的 Welcome 六类只在 v4 正文被引用，v5 未定义 | 保留并强化 §1.2.1 W1–W6 与 W-1..W-4；三条路径分别绑定 W2/W4/W1 | §1.2.1、§5.4.1、§17 |
| 6 | CI 失败未定位（v5 交付只写「未核验」） | 用本机 git 凭据只读读取 Actions API 与完整日志，定位为 runner 端口绑定 10013；登记 D-12 | §18 D-12、§0.4 CI-1 |

### 23.6 v6 → v7 修订对照

| # | v6 问题 | v7 处理 | 落点 |
| --- | --- | --- | --- |
| 1 | `IntegrityRecord.epoch: string` 必填，但迁移表写「epoch 缺失/解码失败 → epoch 置 null」 | 判别联合：三种合法 kind 的 `epoch` 必须非空；`epoch_unverified` 的 `epoch:null` + `reason` 必填；空串永不合法；禁止默认值与历史 epoch 冒充；`epoch_unverified` 不可静默恢复 | §10.1.1 R-1..R-3、§10.2、I-29、E-17/E-18 |
| 2 | `gap` 只能表达单个区间，与 H-4 多缺口并集/归档不一致 | `gaps: GapInterval[]`（`bigint` 半开区间）+ 规范化算法 N-1..N-7 + 归档 A-1..A-7（v8 增补 A-8）；只合并重叠/相邻，禁止跨空洞合并；幂等 | §10.1.1–§10.1.3、§12.5 H-1/H-2/H-4/H-6、I-30、H-06..H-14 |
| 3 | 消费谓词未说明 `epoch=null` 与多区间的影响 | §5.5 语义不变，补三项说明：null 双重阻断、区间不参与谓词、`epoch_unverified` 不可就地修复 | §5.5、R-8 |
| 4 | 测试矩阵未覆盖类型合法性与缺口集合 | 新增 E-17/E-18、H-06..H-14、H-15/H-16 共 13 条（57→70），新增 §17.10 专用 15 字段表 | §17.10、§17.8 |

### 23.7 v7 → v8 修订对照

| # | v7 问题 | v8 处理 | 落点 |
| --- | --- | --- | --- |
| 1 | H-14 把「合法重复归档」与「旧 epoch 迟到回调」混在同一场景，与 A-7 边界不清 | 重写 H-14 为当前协调器发起的合法幂等重试（六步展开）；新增 A-8 触发条件；A-7 原样保留并明确旧回调在第一道 fencing 被丢弃；H-15 独立负责旧回调 | §17.10、§17.10.1、§10.1.3 A-7/A-8 |
| 2 | §20.1 D33-A 测试任务仍是 v6 旧清单，与 §17.10 归属漂移 | 重写测试任务为 19 条清单（E-17/E-18、H-06～H-14、H-16 + 原有 7 条）；新增阶段职责边界；§20.5 明确集成口径不重复、不改归属 | §20.1、§20.2、§20.5、§20.6 |
| 3 | `GapInterval` 上下界术语写反；未声明 uint64 上限的表达限制 | 统一为 `fromSequence` 下界（包含）/`toSequence` 上界（不包含）；N-1 给出集合语义；N-2 明确值域；新增 N-2a 表达限制（无法包含 `2^64−1`，禁止溢出/浮点/饱和/截断绕过）；H-1、H-10 同步 | §10.1.1、§10.1.2、§12.5 H-1、§17.10 H-10 |
| 4 | 已审查的核心机制不得改动 | `IntegrityRecord` 判别联合、多缺口规范化 N-1..N-7、§5.5 唯一消费谓词、§13 Fresh 原子提交均**未改**；v8 不新增依赖、不实施代码 | §5.5、§10、§13 |

---

## 24. 停止声明

本文件为 D-33 v8 设计修订交付物。完成提交与推送后，工作**立即停止**：

- **最终状态：`D-33 v8 文档修订完成，等待人工独立审查。`**
- 未实施 D33-A～F 的任何代码改动。
- 未修改生产代码、测试、Proto、依赖、CI。
- 未启动 D-30-A、D-34、D-35、D-36。
- 未改变 D-30-D 验收结论（仍为 Conditional Pass，**不得视为关闭**）。
- 未宣布 D-33 Design Pass；未解除 V-1 或 V-2b。
- 未将任何 CI 结果解释为设计正确；v8 只修改本文档，不新增行为，也不以「无代码变更」推断 CI 无关（v6 已证伪该推断）。
- 未实施 `IntegrityRecord`/`integrityHistory`（V-7 仍未决）；未解除 V-1、V-2b；未宣布 D-33 Design Pass。

等待人工审查与明确批准。
