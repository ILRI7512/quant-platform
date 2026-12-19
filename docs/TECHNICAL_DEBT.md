# 技术债登记表（常驻）

- 版本：1.0
- 日期：2026-12-08
- 状态：M2 收尾时建立，此后**只增不删**（关闭时保留条目并标注 closed）

本文件是**唯一索引**。逐条详情仍留在两份阶段审计里，本表不复制它们的正文，
只记录 ID、状态、归属里程碑和阻塞条件——重复正文的那一天，两份副本就会开始
互相矛盾。

- 详情来源 A：`docs/M2_TECHNICAL_DEBT_AUDIT.md`（D-01…D-12，R-1…R-6）
- 详情来源 B：`docs/ARCHITECTURE_DEBT_FOR_M3.md`（D-13…D-21，R-7…R-10）

## 1. 记账规则

1. **每条必须有归属里程碑和解除条件。** 没有 owner 的条目不是债务，是感想。
2. **关闭时保留条目**，标题后的状态改为 `closed YYYY-MM-DD` 并补一句证据
   （测试名、文件行号或 ADR）。删行等于销毁审计线索。
3. **新增条目从 D-22 起编号**，不复用已关闭的号。
4. **风险（R-xx）与债务（D-xx）分开。** 债务是已知缺陷，风险是尚未发生的
   失败模式及其预防措施。
5. 严重度 S1 最高（数据错误或安全问题），S4 最低（整洁度）。

## 2. 债务总表

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-01 | 两个 listener 都没有 TLS | S2 | P0 | **closed 2026-12-08** | M2 | `tests/tls_e2e.rs` 5 例 + ADR-0014 |
| D-02 | 没有服务鉴权与授权 | S2 | P0 | **closed 2026-12-08**（角色条款延后） | M2 | `grpc/auth_layer.rs` 8 例；角色部分见 D-22 |
| D-03 | 没有性能基线 | S2 | P1 | **closed 2026-12-08** | M2 | `crates/bench-harness` + `docs/performance/M2_BASELINE.*` |
| D-04 | 事件总线仅进程内 | S2 | P0 | **已决策（ADR-0008 Accepted），未实现** | M4 | M4 行情中心之前落地 trait + 兼容性/性能证据 |
| D-05 | Journal 环形容量是编译期常量 | S3 | P2 | **closed 2026-12-08** | M2 | `BootConfig.journal_capacity` 已接线；见 D-21 |
| D-06 | `version_to_proto` 丢弃 `git_sha`/`build_time` | S3 | P2 | **closed 2026-12-08** | M2 | 映射测试 |
| D-07 | 协议版本只作为响应字段校验 | S3 | P2 | open | M3 | 出现第一个变更型 RPC，前置条件门生效 |
| D-08 | 任何地方都没有持久化 | — | — | **业务决定，不修** | — | 由存储里程碑决定 |
| D-09 | Python 运行时有库无进程模型 | S2 | P1 | **M3 首任务** | M3 | `crates/worker-supervisor` 交付并通过 §5 验收 |
| D-10 | Web ESLint 规则集极简 | S3 | P2 | open | 任意 | 引入 type-aware 规则 |
| D-11 | 拆解路径上的错误吞噬 | S3 | P2 | open（评审规则） | 持续 | 每个 `let _ =` 保留理由注释 |
| D-12 | 真实进程测试的端口竞态 | S3 | P2 | open | M3 | 改为父进程传入已绑定 fd，或 worker 侧 stdio 化 |
| D-13 | 落后 pump 让断线客户端误以为已同步 | S2 | **P1** | **closed 2026-12-12**（A…E 均完成） | M3，**任何 worker 运行前** | D-13-A：`hub.rs` S-01…S-05；D-13-B：`replay_snapshot()`/`bridge_snapshot()` + `ReplayComplete`；D-13-C：`Gap` 帧 + `Lagged` 路径（`protocol.rs`，G-01…G-06、LB-03/BR-01）；D-13-D：`features` 协商（K-01/K-02）；D-13-E：`classify_body` 统一控制帧谓词。客户端消费由 D-30-A/B/C 守门。 |
| D-14 | `EngineEvent` 是封闭枚举，无边界表示 | S3 | P2 | open | M4 | 依赖 ADR-0008 实施 |
| D-15 | 没有可注入时钟 | S3 | P2 | open | M3（ADR-0012 待批） | ADR-0012 被接受 |
| D-16 | 生命周期事件没有组件身份 | S3 | P2 | open | M5 | 加 `component` 字段（增量） |
| D-17 | 只有 push listener 能独立停止 | S3 | P2 | open | M5 | 通用化 `PushHandle` 模式 |
| D-18 | 订单意图/券商订单/成交在线上混同 | S3 | P2 | open | M5 | 回测里程碑拆分类型 |
| D-19 | WS 握手只校验协议 major | S3 | P2 | open | M3 | 给行为变更留评审窗口 |
| D-20 | `HealthProbe` 只有一个实现 | S3 | P2 | **M3 解决** | M3 | `WorkerSupervisor` 成为第二个实现（ADR-0015） |
| D-21 | `websocket.event_buffer` 校验后从未被读 | S4 | P2 | open | M3 或 M4 | 接线或被删除 |

## 3. M3 收尾新增（2026-12-08 复核时记账）

| ID | 摘要 | 严重度 | 优先级 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- |
| D-22 | 鉴权没有角色与作用域 | S3 | P3 | 多用户/远程部署里程碑 | 出现第一个需要区分的调用者身份；M3 明确不做 |
| D-23 | 子进程的孙进程不被回收（Windows 无 SIGTERM、无 job object） | S3 | P2 | M3 | worker 自行停止其子进程；测试只断言直接子进程 |
| D-24 | worker 端 `detail` 是 200 字节的损失性摘要，没有 `GetWorkerLogs` | S4 | P3 | 需要 UI 时 | 出现第一个"要看 worker 日志"的界面/接口需求 |
| D-25 | 崩溃循环检测是启发式：每 6 分钟失败一次的 worker 永远看起来健康 | S3 | P2 | M3 | 预算窗口与"连续 Serving 60 s 才重置"的实测覆盖；长周期故障由监控/审计补充 |
| D-26 | `restart.max_delay_ms >= restart.base_delay_ms` 未在配置层校验 | S4 | P3 | M3.6 | 退避代码落地时一并加入该校验与正反用例 |
| D-27 | Windows 上 `.exe`/`.bat`/`.cmd` 的**实际启动**行为未验证 | S4 | P3 | M3.4 | 首个真实 spawn 落地时补 `.cmd`、`.bat` 正反用例 |

D-22 取代 D-02 的延后条款；D-23…D-26 是 ADR-0015 自身承认的边界，写在这里是
为了不让它们在实现时被当成新发现。D-26 由 M3.1 自己记账：六条配置规则里唯一
没落地的那条，必须在 M3.6 关闭。

D-27 是 M3.1 审查（`m10425`）第 3 条要求的记录，**必须读作"未验证"，不是
"已验证"**。当前环境**是** Windows，所以这不是环境缺失；原因是 M3.1 的阶段约
束明确禁止启动任何子进程，因此无法执行真实 `.bat`/`.cmd` 来观察结果。于是：

- 已实现的只有**解析**侧：`in_directory` 在 Windows 上按 `PATHEXT` 顺序尝试
  `exe`/`cmd`/`bat`/`com`，这一点有 `#[cfg(windows)]` 单测覆盖（在本机实跑通过）。
- **未**实现也**未**声称的：`Command::new` 能否把 `.cmd`/`.bat` 直接拉起。已知
  风险是 `.bat`/`.cmd` 由 `cmd.exe` 解释执行，`std::process::Command` 不经
  shell 时不能直接运行它们；这属于 spawn 语义，M3.4 落地时必须实测而不是推断。
- 校验只查 `is_file()`，从不声称"可执行"。见 `docs/SECURITY.md`
  「Working directory and relative commands」：把 `is_file()` 当成"能跑"是
  校验给不出的承诺。

关闭条件写明为"首个真实 spawn 落地时补 `.cmd`、`.bat` 正反用例"，避免后续
把"解析通过"误读为"启动通过"。

## 3bis. M3.1 交付记（2026-12-08）

M3.1（`[[workers]]` 配置 schema 与六条校验规则）已完成，**没有关闭任何债务**：
D-09 要等 `crates/worker-supervisor` 落地（M3.2..M3.8），D-20 要等 supervisor 成
为第二个 `HealthProbe` 实现。M3.1 只是把"worker 长什么样"钉死，让后续七个任务
有共同契约。

ADR-0015 于同日由 Proposed 改 Accepted（`docs/adr/0015-worker-supervision.md`
§Ratification record），批准范围仅限架构决定与 M3.1 这一个增量；M3.2 起的每个
任务仍需单独授权。

## 3ter. 2026-12-09 记账（第五轮裁决 J-1…J-5 之后）

第五轮把 D-13 / D-30 的设计定稿并获批准（ADR-0016 Accepted），但**没有关闭任何
债务**——设计定稿不是实现。本节只补记三条此前在协议与审计文档里被引用、却一直
没有进本表的编号，以及它们在批准后新增的约束。

| ID | 摘要 | 严重度 | 优先级 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- |
| D-28 | CI 只在 `windows-latest` 运行，`#[cfg(unix)]` 路径无编译与测试证据 | S2 | P1 | M3.4-A/D（**closed 2026-12-12**） | ✅ linux-rust Job 在 `ubuntu-latest` 编译并运行 `cargo test --workspace`（A.0 起）与 `cargo test -p quant-worker-supervisor --tests`（D 增加）；M3.4-D 合并后 Run 48961920989 的 Linux Rust Job 150592867993 实跑 27/16/14/8/11 全绿 |
| D-30 | 客户端重同步契约缺失：位置在应用前推进、无统一 `mustResync`、`SparseSequence` 悬空 | S2 | **P1** | M3.4（**closed 2026-12-12**；D-30-A/B/C 完成，D-30-D 于 2026-12-10 完成） | D-30-A/B/C 与 D-30-D 均已验收；C-01、C-05…C-09、C-11…C-28 全绿；D-32 于 2026-12-11 关闭。 |
| D-31 | `GoingAway.retry_after_ms` 是 `uint32`，无法表达"不要重连"；旧构建/第三方将以指数退避无限次重连 | S4 | P3 | 需要时 | D-30 客户端把 `PROTOCOL_ERROR` 定为终态；若要服务端强制终止，需要新增 Proto 字段 |
| D-32 | **Web 客户端把 `RESYNC_REQUIRED` 当成网络抖动**：`Welcome.resync_required` 仍进 `open`，`GoingAway` 的 `reason` 被忽略，拒绝后继续提交同一失效位置，形成恒定 1 次/秒的无限重握手；`onResync` 全仓零消费者 | **S1** | **P0** | **closed 2026-12-11**（D-30-D PASS） | ✅ C-11…C-28 全绿；C-17 先红（61 socket）后绿（1 socket）；D-30-D 于 2026-12-11 正式关闭 |

D-29 **未分配**（编号跳过，留待后续按需使用）。

### 3ter.1 D-13 在批准后新增的两条实现约束

这两条不改变 D-13 的严重度或归属，但它们**在解除条件里必须被满足**，否则
"实现了 Gap 机制"不等于"修好了 D-13"：

- **D-13-B**：`replay_after` 必须与重放快照**在同一把锁内**取出 `last_sequence`
  作为 `ReplayComplete.through`。若先取快照、后读水位，`through` 会大于实际重放
  末尾，客户端按 `<= through` 去重时会丢弃一帧本该应用的业务事件——静默丢数据。
- **D-13-C**：`Gap.lost_count` 的统计契约依赖"广播总线只承载 Journal 帧"这个
  前提。该前提目前是**隐含的**，没有写进任何类型或测试。若将来有旁路发布路径，
  `lost_count` 会静默失真。解除条件应包含"该前提被契约化或被测试守住"。

另有一处**新发现的竞态**（`suspected`，详见 `JOURNAL_GAP_PROTOCOL.md` §5.6.3）：
握手期间会话不 poll 广播总线，而 `event_buffer = 256` < `journal_capacity = 512`，
一次满环重放期间的发布即可让该会话在进入实时循环前就 `Lagged`，进而
`GoingAway` → 重连 → 再次重放，形成可能自持的重连循环。建议并入 D-13-B，并增补
矩阵用例 G-07（当前 34 项矩阵未覆盖）。**G-07 已于 2026-12-11 由 B-3 收尾关闭，见 §9。**

### 3ter.3 D-30-D 新增（2026-12-10）

| # | 债务 | 严重度 | 优先级 | 何时必须关闭 | 关闭条件 |
| --- | --- | --- | --- | --- | --- |
| D-33 | **Web 端没有组件/Hook 测试环境**：`vitest.config.ts` 是 `environment: "node"`，仓库无 jsdom 与 `@testing-library/react`，因此 `usePlatformConnection` 的重同步闸门（设计文档 C-26）无法被自动化验证；当前证据只到"通道状态机层" | S3 | P2 | D-30-A 验收前 | 引入 DOM 测试环境（需评估新增依赖），补 C-26，`web/src/hooks/` 至少有闸门用例 |

理由：C-26 断言的是"上层未清旧状态时不得假装连续"，属于 hook 行为；用 unit 级测试代替会夸大战果。本轮据实登记，不声称已覆盖。

### 3ter.2 D-30 的三项拆分

> **历史说明（2026-12-12）**：本表是 D-30 的原始分拆与门禁记录；D-30-A/B/C 已于 2026-12-11 完成，D-30 于 2026-12-12 关闭。

| 子项 | 内容 | 依赖 | 门禁 |
| --- | --- | --- | --- |
| **D-30-D** | 连接状态机 + 拒绝不重试 + 重同步闸门 + 上层接口（设计见 `docs/D30_CLIENT_RESYNC_DESIGN.md`） | — | ✅ **已完成 2026-12-10**（对应债号 **D-32** 关闭） |
| D-30-A | `last_sequence` 只在应用成功后推进（三水位 + 连续前缀推进） | **D-30-D** | **M3.4 硬性 Blocker** |
| D-30-B | 三维状态机 + `mustResync` 统一契约 | D-30-A | M3.4 前置 |
| D-30-C | Gap / ReplayComplete / `resync_required` 三条路径统一 | D-30-B、D-13-B | M3.4 前置 |

`SparseSequence` 的去留归 D-30 收尾决定，**不在 D-13 范围内**（ADR-0016 R-4）。

### 3ter.4 D-13-A 已完成的部分（2026-12-09，`be7cfb5` 之后的第一个代码提交）

> **历史说明（2026-12-12）**：本节记录 2026-12-09 的部分完成状态，已被 D-13 于 2026-12-12 关闭取代；保留原文作为审计线索。

D-13-A（序号模型）已落地，但它**只解开 D-13 的一半**，D-13 仍为 `open`：

| 已满足 | 证据 |
| --- | --- |
| 正序号只有一个来源 | `EventJournal::reserve()` 与 `EventJournal::record()` 均已删除 |
| 控制帧不占序号 | `SEQUENCE_CONTROL = 0`；`Welcome`/`Error`/`Pong`/`Ack`/`GoingAway` 全部携带 0 |
| 序号稠密 | 保留区间恒为 `evicted_before+1..=last_sequence`，不再有洞 |
| Fresh 不被误判 | `replay_after` 在淘汰判定**之前**短路 `resume_after == 0`（AUD-18 代码侧） |
| 两个水位显式化 | `first_available_sequence() == evicted_before + 1`；`Replay::Messages.history_complete` |

**解除条件中仍未满足的部分**（因此不得关闭）：

1. ~~`history_complete` 还没有到达客户端~~ —— **已解除**，见 §3ter.5；
2. `Gap` 仍不存在，`Lagged` 依旧只写 `warn!` 并静默漏帧（D-13-C）；
3. ~~竞态 B（§3ter.1 末段）未验证，G-07 未实现~~ —— **G-07 已于 2026-12-11 关闭，见 §9**；
4. AUD-18 的客户端消费侧（收到 `history_complete == false` 时做什么）属 D-30-A，未实现。

### 3ter.5 D-13-B 已完成的部分（ReplayComplete 与恢复边界）

> **历史说明（2026-12-12）**：本节记录 2026-12-09 的部分完成状态，已被 D-13 于 2026-12-12 关闭取代；保留原文作为审计线索。

D-13-B 已落地：**客户端现在能知道"这次恢复的历史是否完整"**，并且恢复期的
"重放 / 实时"边界由服务端排序。D-13 仍为 `open`，因为 Gap 与 `Lagged` 塌缩未处理。

| 已满足 | 证据 |
| --- | --- |
| 恢复终点有显式信号 | `ReplayComplete{through, replayed, contains_gap}`（`ServerMessage` oneof 14），`sequence == 0`，不进 Journal、不参与重放、不推进消费位置 |
| 重放水位原子取得 | `SharedJournal::replay_snapshot()` 在**一把锁**内完成水位读取、淘汰判定与帧复制（§3ter.1 的 D-13-B 约束） |
| 桥接水位原子取得 | `SharedJournal::bridge_snapshot(after, keep)`，`through >= replay_snapshot().through` 由并发用例守护 |
| 桥接区间被淘汰时不静默 | `GoingAway{ResyncRequired}` + `CLOSE_REASON_RESYNC_REQUIRED = 5`，**不发假造的长度** |
| 重放与实时恰好接续一次 | 订阅在初始重放成功后建立；桥接快照 `(through, frames]` 逐帧补发；`sequence <= through` 的实时帧被丢弃（R-01，代码在 `session.rs` 的 `bus.recv()` 分支） |
| 历史是否残缺可被表达 | `Welcome.history_complete`（11）与 `Welcome.first_available_sequence`（10）；`Hello.resume_scope`（6）为**空或含未知枚举**、或**不覆盖本次授予集**时返回 `history_complete = false`（v3.2 起为集合覆盖判定，不再是"非空即可"） |
| 不可恢复即结束，不伪装成功边界 | v3.2：`ReplayOutcome::Unavailable` 的三种情形与覆盖判定失败都会置 `resync_required`，随后 `GoingAway(ResyncRequired)`；不订阅、不桥接、不发 `ReplayComplete`（`HandshakeOutcome::Resynchronise`） |
| 序号唯一与稠密 | D-13-A，`SEQUENCE_CONTROL = 0`，保留区间恒为 `evicted_before+1..=last_sequence` |

**未满足、因此仍开放**：

1. **D-13-C**：`Gap` 帧不存在；`broadcast` 的 `Lagged` 仍只 `warn!` 后静默跳过，
   `contains_gap` 恒为 `false`（当前没有合法路径把它置为 `true`）。总线塌缩丢帧
   不会再被误报为"历史完整"——`ReplayComplete` 只声明**重放阶段**的完整性，
   这一点已写入字段注释——但**实时阶段的漏帧仍然不可见**，这正是 D-13-C 要解决的。
2. **G-07**：重放与实时投递的竞态只做了结构保证与一个边界用例
   （`the_recovery_boundary_does_not_duplicate_live_frames`），未做负载下的
   高并发乱序验证。**该缺口已于 2026-12-11 由 LB-03/BR-01 关闭，见 §9。**
3. **D-30**：客户端消费侧的三水位模型未实现；`history_complete == false` 时
   目前只记录日志，不改变消费行为。
4. **范围扩张补偿**：v3.2 只做到"扩张即拒绝恢复"，`G \ P` 的历史回补仍归 D-30；
   `resume_scope` 的语义是集合而非指纹，尚无压缩形式。
4. 桥接探针的发送超时仍依赖 `send_timeout`，不是独立的设计机制（与 `G-02` 同类）。

### 3ter.3 AUD-15 与 D-19 是同一件事

AUD-15（WS 握手只比 `major`）即本表 **D-19**。第五轮确认它**不阻塞 D-13**：
方案 D 用 `features` 承载能力，不借 `minor` 表达传输语义，因此两个版本的语义
分歧不会污染 Gap 协商。D-19 仍 open，仍在 M3 内给评审窗口。

## 4. 风险登记（跨阶段）

| ID | 风险 | 触发 | 后果 | 预防 |
| --- | --- | --- | --- | --- |
| R-1 | 鉴权加了但未统一执行 | 某个 RPC 或 WS 路径漏检 | 一个未鉴权缺口摧毁整体防护 | 单一门 + 枚举全部方法断言拒绝 |
| R-2 | TLS 接在适配器下方 | `serve_on` 长出 TLS 分支 | 明文/TLS 路径分叉，未测的一支腐化 | 同一个 `serve_on` 接已包装的 listener |
| R-3 | 性能优化改变语义 | 在用例里优化 | 为数字牺牲正确性 | 基线只测量，不为达标重构生产路径 |
| R-4 | 总线抽象成为新的耦合 | trait 暴露传输概念 | 领域层 import broker 类型 | trait 只用 `EngineEvent` 词汇表达 |
| R-5 | 跨进程总线让本地部署变重 | broker 变成必需 | 单机桌面安装需要额外守护进程 | 进程内实现保持默认，跨进程 opt-in |
| R-6 | 重构中测试数下降 | 禁用套件而非修复 | 绿灯但证明得更少 | 验收报告必须逐套件对比计数 |
| R-7 | 总线 trait 变成第二套协议 | 边界未批先写远程实现 | 两种互不兼容的"事件流" | ADR-0008 先定词汇；D-14 后定线上形式 |
| R-8 | 第二个写入者引发 epoch 抖动 | worker 既发布又推进 epoch | 客户端不断重同步，回放失效 | pump 保持唯一序号写入者 |
| R-9 | 债务登记表膨胀失效 | 无人排期的 D-xx 堆积 | 文档变成表演 | 每条必须有 owner 与解除条件 |
| R-10 | worker 在 D-13 修复前被接入 | ADR-0010/0015 先落地 | 截断的历史被当成完整历史处理 | D-13 是 P1，必须与第一个 worker 同里程碑关闭 |
| R-11 | worker 监管变成"第二个进程管理器" | 有人为 MT5 单独写一套启停 | 三套生命周期语义互不一致 | 只有 `crates/worker-supervisor` 一个实现，M4-M6 复用 |
| R-12 | 健康上报被 worker 自述支配 | worker 自称 `serving` 而无心跳 | 死进程仍显示健康 | 健康由 supervisor 观测（到达时间）判定，不信自述 |

## 4bis. 2026-12-08 复核补记

收尾复核时发现两个与错误码有关的真实缺口，已当场修复——记录在此是因为
它们说明"文档声称的规则"与"测试守住的规则"之间曾经有距离：

- **平台错误码 vs gRPC 状态码的隔离此前无测试。** `API_SPEC.md` 写明了
  "两套数字编码空间不能混用"，`6` 是碰撞点（平台 `RISK_REJECTED` vs gRPC
  `ALREADY_EXISTS`），但没有任何测试断言这一点。已补
  `the_platform_code_never_travels_as_the_status_number`
  （`crates/engine-server/src/grpc/status.rs`）。
- **`Unauthenticated` 从未被唯一性测试枚举。** `every_variant_has_a_distinct_wire_code`
  的样本数组漏了它，意味着"每个变体都有唯一线上码"这个不变量对它无效。
  已补入样本（`crates/engine/src/error.rs`）。
- **`API_SPEC.md` 的错误码表缺 `UNAUTHENTICATED = 9`**，且写着"Only the first
  eight are reachable in M0"，与已实现的 M2 状态矛盾。已补表并新增一节说明
  两个编码空间的关系。

这三条都不改变架构，但都属于"文档说了、代码没守"的类型——M3 起新增协议规则
时，规则与测试必须同批交付。

## 5. M3 期间必须关闭

按先后顺序，且都是 M3 的验收前提：

1. **D-09** — 首任务，`worker-supervisor` 落地。
2. **D-20** — 作为 D-09 的副产品关闭（第二个 `HealthProbe` 实现）。
3. **D-13** — 在**任何 worker 真正运行**之前关闭（R-10）。
4. **D-19** — M3 内给一个评审窗口决定是否收紧 minor 校验。
5. **D-21** — 接线或删除，二选一，不留到 M4。
6. **D-23 / D-25** — 与 supervisor 同批交付或显式记录为接受的风险。

## 6. 本表不声称的事

- 不声称任何条目已排期。"M3"指"第一个需要它的里程碑"。
- 不声称测试套件覆盖了这些条目。D-xx 大多没有测试，因为写它们时没有改代码。
- 不重开 ADR-0008 的决策。D-04 引用它，不重述、不修订。

### 3ter.6 D-13-B 引入的客户端侧回归（2026-12-09 审查认定）

D-13-B（`65bfe63`）让服务端学会拒绝"不可证明的恢复"，但 Web 客户端没有跟上，
形成一个**随 D-13-B 一起上线**的缺陷，已登记为 **D-32（S1/P0）**：

| 事实 | 位置 | 后果 |
| --- | --- | --- |
| `Welcome.resync_required = true` 仍执行 `setState("open")` | `web/src/api/pushChannel.ts:374` | UI 显示已连接，随后 1 秒后掉回重连，徽章 1Hz 闪烁 |
| `case "goingAway"` 从不读 `decoded.reason` | `web/src/api/pushChannel.ts:390-398` | 无法区分 `RESYNC_REQUIRED` 与普通重启 |
| `attempt` 在每次 `Welcome` 被清零 | `web/src/api/pushChannel.ts:355` | 退避永远停在第 1 档，循环恒定 1 次/秒 |
| `onResync` 全仓无消费者 | `web/src/hooks/usePlatformConnection.ts:96-112` | 业务状态无人清理 |
| 服务端 `retry_after_ms` 固定 1000 | `crates/engine-server/src/ws/session.rs:838` | 循环节奏确定 |

**触发条件是普通操作**：客户端在离线期间 `subscribe()` 新频道，重连时 `resumeScope`
变宽，服务端按 v3.2 覆盖判定拒绝 → 进入死循环。

修复方案与 18 项测试矩阵见 `docs/D30_CLIENT_RESYNC_DESIGN.md`（**设计，未实施**）。
在 D-30-D 落地前，**D-13-B 的"拒绝"语义在 Web 端是不可用的**——服务端正确拒绝了，
但客户端会把它变成无限重试，且业务状态完全不动。

本轮**只写设计**：没有修改任何生产代码，D-13 / D-30 保持 `open`。

## 7. D-33 前置阻断状态（2026-12-10）

| 项 | 状态 | 证据 |
| --- | --- | --- |
| V-1 单机单实例约束 | **Closed** | [ADR-0017](adr/0017-local-single-instance-and-random-epoch.md) §11.1：一个 PID 同时持有 50051/50052；约束见 LOCAL-SINGLE-1..8 |
| V-2a epoch 生成时机与传播 | **Resolved**（复核保留） | ADR-0017 §11.2；生成时机与传播路径未变 |
| V-2b epoch 碰撞风险 | **Resolved** | ADR-0017 §11.3：128 bit OS 随机源；本地测试 5 项，CI 结果另见任务报告 |
| **D-33/D-11** epoch 唯一性债务 | **Closed** | 随 V-1、V-2b 关闭；不再承诺跨主机唯一 |

**编号区分**：本节及 ADR-0017 的 **D-33/D-11** 指 D-33 设计文档中的
"epoch 不可比较/不持久化/无跨主机唯一保证"债务。上表第 2 节中的
**D-11**（"拆解路径上的错误吞噬"）是另一个问题，两者不得合并、不得互相
引用为关闭依据。

D-33 内部债务号一律写成 `D-33/D-xx`，避免与本文件的 `D-xx` 冲突。

## 8. B-4 实施轮新增（2026-12-11）

B-4（D-13-C/D/E）关闭后登记的非阻断项。四项均**不阻断 B-4**，也不改变 G-01…G-06、
K-01…K-02 的结论。B-6（2026-12-11）关闭了其中 D-34、D-35、D-37；D-36 保留至下一次协议扩展。

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-34 | Web 的 `applied` 可跨越 Gap：Gap 本身不推进水位，但其后业务帧应用成功时 `applied` 会推进到该帧（Gap@2 后 event3 → `applied=3`）。因此 `applied` 是"连续已处理业务前缀"，不是"无洞前缀" | S2 | P1 | closed（2026-12-11） | B-6（D-30-B/C） | 已由 `recoveryController.test.ts` 的 "gap requires a confirmed rebuild before consumption (D-34)"（Gap → `requestResync` → `canConsume=false`，确认 Fresh 后才恢复）与 `pushChannel.test.ts` 的 "does not advance the applied prefix across an unresolved Gap when the application refuses (D-34)"（`applied=1`、`received=3`）守住；验收前补测 T1–T5（`web/src/hooks/usePlatformConnection.consumption.test.ts`）与 `settleRecoveryConsumption` 单测，锁定 pending Gap 必须先于 `resumeDrain`，不删除原断言 |
| D-35 | `usePlatformConnection` 的 `pendingGaps` 上限 32，溢出时 `shift()` 静默丢弃最旧 Gap 报告（恢复尚未到 steady 时） | S3 | P2 | closed（2026-12-11） | B-6 | 已改为 `pendingGapQueue.ts` 的区间合并；超过 32 个不相交区间时折叠为单一保守 hull（`collapsed=true`，保留有界内存），并由 `pendingGapQueue.test.ts` 的邻接合并、非邻接保留、第 33 个区间折叠、200 次观察仍单一区间用例守住 |
| D-36 | `session::message_channel` 对 `FrameKind::Event` 的嵌套映射仍有 `_ => None`；未来新增业务 `ServerMessage` 变体时编译器不会强制补频道映射，可能静默不投递 | S4 | P3 | open | 下一次协议扩展 | 将 Event 分类与频道映射合并为单一穷尽 match，或在 `protocol.rs` 的变体清单旁加编译期/测试守卫 |
| D-37 | `ReplayComplete.contains_gap=true` 的回放路径无独立测试断言：`session.rs:204-258` 按真实 Gap 累计，但 `tests/push_channel.rs:1098` 只断言 `!contains_gap` | S3 | P1 | closed（2026-12-11） | B-6 | 已由真实 socket 用例 `d37_a_replayed_gap_makes_the_terminator_report_an_incomplete_window` 守住：`push_gap` 仅入回放 → 握手 → `ReplayComplete.contains_gap=true` 且前置帧含 `Gap`。该测试同时暴露并修复 `session.rs` 回放 `keep` 过滤把 `Gap` 排除的缺陷（B-4/D-37 注释）；Web 侧由 `pushChannel.test.ts` 的 "keeps the stream incomplete when ReplayComplete reports contains_gap (D-37)" 守住 |
## 9. B-3 收尾（G-07 / RB-08，2026-12-11）

B-3（D-13-B）的剩余两项验收已关闭。本节只记录证据与由此暴露的非阻断项，
不改写前文的 D-13/D-30 状态，也不宣称 M3.4 可以启动。

| 项 | 证据 | 结果 |
| --- | --- | --- |
| G-07 | `a_lagged_receiver_during_the_bridge_is_detected_before_the_terminator`（LB-03）与 `a_bridge_terminates_while_a_continuous_publisher_is_running`（BR-01，独立 Tokio 持续发布器；原 `a_bridge_under_continuous_writes_terminates` 保留为有界辅助），`crates/engine-server/tests/push_channel.rs` | ✅ 桥接期真实 `Lagged` 不产生 `ReplayComplete`，只 `GoingAway(SubscriberOverflow)`；持续写入下 `through` 固定为桥接快照水位，桥接帧不丢不重，实时帧从 `through+1` 起稠密接续 |
| RB-08 | 复用 `d37_a_replayed_gap_makes_the_terminator_report_an_incomplete_window`；六条断言逐项映射见 `docs/D13_B_TEST_MATRIX.md` §7.1 | ✅ 真实 Gap 入 Journal/入回放，`contains_gap=true` 与前置 Gap 帧一致；未新建等价测试 |
| D-37 | 上述 RB-08 用例即 D-37 的守门测试 | 保持 closed，不重复计债 |
| 测试设施 | `RecoveryGate`（`crates/engine-server/src/ws/session.rs`）：`SessionConfig` 默认 `None`，无配置/环境入口；未 `arm()` 为空操作。`snapshot` 只记录桥接快照水位，供测试对账，不参与任何会话决策 | 仅测试路径注入，生产默认行为不变 |

**门禁**：`cargo test -p quant-engine-server --test push_channel` 43 passed；
`cargo test --workspace` 362 passed；Python 111 passed + 10 skipped；Web 256 passed + 28 skipped；
`pwsh -File scripts/integration.ps1` 全阶段通过；CI 四 Job 见对应提交记录。

本轮未发现新的 P0/P1 代码债。新增一条测试设施债：

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-38 | `RecoveryGate` 与 `SessionConfig.recovery_gate` 是 `pub` 的测试注入面（`#[doc(hidden)]`、无配置/环境入口）。外部嵌入方若直接构造 `SessionConfig`，可让会话停在恢复阶段；生产二进制与 TOML 均无法触达 | S4 | P3 | open | 下一次测试设施调整 | 用 Cargo feature 或独立 test-support crate 承载该注入面，或改为仅在测试构建中存在的接口；在此之前保持 `doc(hidden)` 与默认 `None` |
| D-39 | M3.4 前置测试矩阵仍有未执行项（40 项历史矩阵中的余项；关键路径已有 S-01…S-05、B-3 子集、G-01…G-06、K-01…K-02、C-01…C-28 等证据） | S3 | P2 | open（**2026-12-12 M3.4-D 审计降级**：40 项全部属 Journal/Replay/客户端；与 Worker spawn/生命周期/排空直接相关 0 项） | M3.4 实施/收尾 | 在 M3.4 中逐项执行，或按 `PUBLIC_MIGRATION_CLOSEOUT.md` §8 书面降级；不得把未执行项宣称为通过 |

## 10. M3.4-B 实施轮新增（2026-12-12）

M3.4-B 让单个真实 Worker 具备 hello 之后的 heartbeat、Stale、自然退出、
graceful stop、强制终止和 wait/reap 生命周期。以下两项是实施中确认的
**非阻断**限制：不改变 B-01…B-14 的结论，也不把 M3.4-C/D 的工作提前完成。

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-40 | `WorkerHandle` 的取消安全边界是"Tokio runtime 仍存活"：`shutdown()` 的观察者可以取消而协调器继续停止/回收；`Drop` 只做有界 best-effort drain，不能 await。若调用方在 drop 之后立即销毁 runtime，协调器任务随 runtime 一起消失，子进程不再被本进程 wait/reap。另一个限制是不提供自动重启，退出后只报告 `Exited` | S3 | P2 | **closed 2026-12-12** | M3.4-D 实施 | ✅ supervisor 改为每 Worker 独立 OS 线程 + 独立 current-thread runtime，`Child` 唯一所有权在 `supervise` 栈内；调用方 runtime 销毁不再影响 stop/reap；D40-01…D40-08 真实子进程覆盖。仍不提供自动重启（后续重启预算阶段） |
| D-41 | B-13 无法在当前操作系统上稳定制造真实的 kill/wait 失败，因此"回收失败"路径用 `StopFailure` + `WorkerState::StopFailed` 的类型化投影与 200 字节截断单测守住，真实失败注入未覆盖 | S4 | P3 | open | M3.4-D 平台矩阵或独立 test-support 注入面 | 提供不进入生产产物的故障注入（如 test-only trait/fd），或由平台矩阵证明错误路径；在此之前不得宣称 B-13 是真实 OS 失败注入 |

## 11. M3.4-C 实施轮新增（2026-12-12）

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-42 | stdout 与 stderr 共用一个容量 256 的有界日志队列（全局上界，不是每流上界）。一条持续刷屏的 stderr 可以占满全部槽位，使 stdout 普通日志在队列满期间被丢弃；EOF/ReaderError 事件也走同一队列，因此**可能**被丢弃。ReaderStatus 与 dropped 计数不依赖队列，仍可观测，生命周期控制事件走独立通道不受影响。若消费者按"每条 stdout 日志都必须看到"设计，会观察到有损。 | S3 | P2 | open | M3.4-D / engine-server 接线（出现真实日志消费者时） | 出现需要按流公平性或可靠日志投递的消费者时，改为每流独立有界队列，或把 ReaderStatus 作为唯一权威并把日志队列明确标注为 best-effort；在此之前不得宣称日志队列提供每流容量保证 |
| D-43 | reader 在 `READER_SETTLE_GRACE`（2 s）后仍存活时的 `abort` 路径与 `Cancelled` 归因没有真实子进程覆盖：真实 Python 子进程退出后两条管道都及时关闭，C-15 只能证明正常 EOF 下两个 reader 退出、C-14 证明 flood 期间 shutdown 不阻塞。现有覆盖是 `lifecycle.rs` 中清理归因代码 + 类型化 `ReaderStatus::Cancelled`，不是 OS 级挂起注入。 | S4 | P3 | **closed 2026-12-12** | M3.4-D 实施 | ✅ `worker_fixture.py` 的 `orphan-pipes` 模式让孙进程持有两条管道；`d43_a_pipe_holder_outliving_the_child_is_aborted` 实测 2.43 s，断言 `READER_SETTLE_GRACE` 超时、两个 reader 均为 `Cancelled` 且 holder 可回收；Linux CI lifecycle 16 passed |

B 阶段另外确认：stderr 在生命周期内保持打开但不读取，完整的 stderr 排空和
日志策略仍属于 M3.4-C，不在本阶段登记为新的 B 债。

## 12. M3.4-D 实施轮（2026-12-12）

M3.4-D 处理 runtime 生命周期边界，并收尾 D-28/D-39/D-41/D-42/D-43。
本轮未发现新的 P0/P1 代码债；D-40、D-43、D-28 关闭，D-39 按书面审计降级，
D-41/D-42 保留。新增一条平台能力边界债：

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-44 | supervisor 的独立 OS 线程消除了调用方 Tokio runtime 销毁导致的 stop/reap 丢失，但仍有两个不可覆盖窗口：supervisor 线程自身 panic 时只能依赖 `Command::kill_on_drop(true)` 终止子进程，无法 wait/reap；整个宿主进程退出（含被 OS 杀死）时没有进程级 supervisor 代为回收。两者都不是当前代码可修复的正确性缺陷，而是进程内监督的能力边界。 | S4 | P3 | open（**2026-12-12 M3.4-E 接线验证**：worker 状态通道关闭时健康探针映射 `StopFailed{SupervisorGone}` → `Down`，`shutdown` 返回真实 `StopFailed`；正常关闭由 `StopReport` 证明。宿主退出窗口仍无进程内答案） | engine-server 接线 / 独立进程级 supervisor 阶段 | 生产接线需明确接受"宿主进程存活期间保证 stop/reap"；跨宿主进程退出由操作系统或外部 supervisor 负责，不得宣称进程内可保证 |

## 13. M3.4-E 实施轮（2026-12-12）

M3.4-E 把已经验收的 Worker Supervisor 接入 engine-server。本轮未发现新的
P0 级代码债；D-41（真实回收失败注入）与 D-42（共享有界日志队列）按原状态保留，
D-44 增加接线后的可观测性证据但仍保持 open。

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-44 | 同上：正常关闭可证明 reap；supervisor 线程 panic 可通过关闭的状态通道观测为 `StopFailed{SupervisorGone}`；宿主进程被强制终止时没有进程内回收保证 | S4 | P3 | open | engine-server 接线 / 独立进程级 supervisor 阶段 | 同原解除条件；M3.4-E 只接线与观测，不引入独立守护进程，也不声称宿主强杀后仍能 reap |

M3.4-E 的日志消费者只持续排空既有 256 槽有界队列并丢弃 payload，未增加日志平台或
每流公平性；D-42 的“best-effort、按流容量不保证”结论不变。

## 14. M4-A2-1 实施轮新增（2026-12-13）

M4-A2-1 建立 Python + pyarrow 单一写入者、月分区 Parquet、manifest 最后原子
提交和 symbol+timeframe 写锁。以下条目均为**非阻断**实现边界；P0=0、P1=0。
A2-1 只保证安全失败，不实现自动恢复（A2-2）或质量判定（A2-3）。

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-45 | pyarrow 26.0.1 被放进 `data` optional extra，但仍是约百 MB 级依赖；Windows 上 pyarrow 物化 UTC 时间戳还依赖 `tzdata==2025.3`（CPython `zoneinfo` 无系统库），故 `data` extra 同时带入该小型包。仅用 A1 staging/CLI 的安装不应被迫拉取它们 | S3 | P3 | open | A2-4 打包/首个部署 | 提供不装 pyarrow/tzdata 的纯 A1 安装路径（已由 optional extra 提供）并在部署文档中实测安装体积；若打包体积成为问题，评估拆分 reader/writer 包 |
| D-46 | 跨文件提交不是 ACID 事务：Parquet generation、revision JSON、manifest 是三次独立落盘。崩溃时旧 manifest 始终有效，但新 generation/revision 可能成为 orphan。A2-2 已提供 manifest 权威的显式 `recover`、隔离区与故障注入，但提交本身仍非单事务 | S2 | P2 | **open（2026-12-13 A2-2 mitigated）** | A2-3/A2-4 或未来事务化提交 | A2-2 的解除条件（显式 recover/orphan 策略 + 故障注入）已满足；若未来要求“无需人工即可自动一致”，需改为单文件提交或可重放事务日志，届时不得把当前恢复流程宣称为 ACID |
| D-47 | orphan 只由 `scan_orphans` 报告（未引用的 generation、`.tmp.`、未引用 revision、`manifest.json.tmp.*`），不自动删除、不自动采用；长期运行会累积磁盘占用 | S3 | P2 | **closed 2026-12-13** | A2-2 实施 | ✅ `cleanup` 默认 dry-run、`--apply` 需有效 manifest 且在锁内重扫，保护 current/previous/revision 引用；只删 temp/orphan，corrupt 需 `--include-corrupt`；审计 `audit/cleanup-*.json`；23 个维护测试覆盖“绝不删除已引用文件” |
| D-48 | 写锁是 `O_CREAT` + `O_EXCL` 文件锁；进程被杀后留下陈旧锁，第二个写入者退出 7，必须人工确认后删除，工具不自动判定锁所有者已死 | S3 | P2 | **closed 2026-12-13** | A2-2 实施 | ✅ `lock inspect` 区分 current/active/stale/other-host/corrupt；`lock recover` 仅接受同 host、PID 不存在、锁龄达标且精确 `--confirm-token`，先移入 quarantine 再复核 token；不自动偷锁 |
| D-49 | 没有真实交易日历：manifest `quality.status` 固定 `UNKNOWN`，缺口/休市/边界无法判定；A2-1 不把启发式休市伪装成已校验 | S2 | P2 | open（2026-12-13 A2-3.1 已实现可审计日历契约与五态只读引擎；真实 Exness XAUUSDm 日历仍为 PENDING_OPERATOR，未取得可验证来源） | A2-3 质量 / operator | 引入可审计的日历来源与五态质量判定；A1-D09 证据继续保留 |
| D-50 | 继承 A1-D09：早期历史在各周期上呈“日线样”，分钟级完整性未验证；A2-1 不删除、不合成、不用 M1 聚合冒充高周期权威数据 | S2 | P2 | open（A2-3.1 质量报告已持续标注 `early_history_daily_like` 与 `minute_completeness=UNKNOWN`） | A3 真实性/完整性验收 | 用独立来源或券商历史证明分钟级完整性；否则在质量状态中持续标注 `early_history_daily_like` / `minute_completeness=UNKNOWN` |
| D-51 | A2 Python 写出的 Parquet 需经 Rust 独立读取验证 | S3 | P2 | 本地验证通过，待合入关闭 | A2-4 互操作 | [只读测试](../crates/engine/tests/a2_parquet.rs)覆盖 16 列、UTC 毫秒、可空点差及页脚。[Python 重建](../python/quant_runtime/tests/test_data_store_rust_fixture.py)核对合成样本。依赖仅供测试 |

A2-1 的验证证据：`python/quant_runtime/tests/test_data_store_schema.py`（9）、
`test_data_store_import.py`（14）、`test_data_store_lock.py`（7）、
`test_data_store_crash.py`（8）、`test_data_store_verify.py`（13）、
`test_data_store_cli.py`（9）；全量 Python 334 passed / 10 skipped（2026-12-13，
Python 3.13.5，pyarrow 26.0.1）。CI 使用 Python 3.11 与 `.[test]`，结果以 PR
Run 为准。


## 15. M4-A2-2 实施轮新增（2026-12-13）

M4-A2-2 补齐 orphan 显式清理、陈旧锁人工恢复、manifest 权威的崩溃恢复、
`update` 增量写入与 `backfill --store`。本轮未发现新的 P0/P1；D-47、D-48
关闭，D-46 按解除条件降级为 mitigated，D-45、D-49、D-50、D-51 保留。

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-52 | `update` 与 `recover` 校验 manifest 时会把该 timeframe 的全部已提交 Bar 读入内存（`load_validated_store`）；这是 A2-1 的“全量回读校验”语义，历史很长时内存/时间随数据量线性增长，尚不是流式校验 | S3 | P2 | open | A2-3/A2-4 或大规模历史阶段 | 需要处理超大历史时，改为按文件流式校验并只加载锚点附近数据；在此之前不得宣称 update 的复杂度与历史长度无关 |
| D-53 | 真实 MT5 端到端验收未执行：本机 `terminal64.exe` 在运行但 `initialize` 返回 `last_error=-6: Terminal: Authorization failed`，因此只完成 fixture/真实文件级验证 | S3 | P2 | open（待 operator） | A2-2 真实验收 / operator | 在已授权登录的终端上执行一次 dry-run、一次增量、一次重复更新、一次无新增、一次跨月；不得用 fixture 冒充真实验收 |
| D-54 | `cleanup` 不清理 `quarantine/` 与 `audit/`：恢复移入的损坏/未提交文件与审计 JSON 会持续累积，且扫描有意跳过这两个目录 | S3 | P3 | open | 运维/后续保留策略 | 提供带确认的 quarantine/audit 保留或导出策略；在此之前不得宣称清理命令会释放全部磁盘 |
| D-55 | `cleanup --apply` 的审计文件是删除后的记录：删除前会预创建 `audit/` 目录，但若最终 JSON 写入仍失败（如磁盘满），文件已删除而完整删除清单可能缺失，命令以退出码 6 报告 | S4 | P3 | open | 后续审计加固 | 改为删除前写意图记录并逐项追加，或使用可恢复日志；当前失败会显式报错，不会静默成功 |
| D-56 | `recover --apply` 在移动未提交/临时文件并完成 manifest 校验后才写恢复审计；若最终审计 JSON 写入失败（如磁盘满），恢复已生效且文件在 quarantine 中，但命令以错误退出且没有恢复审计记录。cleanup 的同类问题见 D-55 | S4 | P3 | open | 后续审计加固 | 先写可恢复的意图记录，或把审计写入纳入可回滚步骤；失败时必须明确报告“恢复已生效、审计缺失” |

A2-2 的测试证据见 `test_data_store_maintenance.py`（24）与
`test_data_cli.py::TestStoreCli`（6）；全量 Python 与 CI 结果以交付报告和
PR Run 为准。

## 16. M4-A2-3.1 实施轮新增（2026-12-13）

M4-A2-3.1 建立只读交易日历契约（`calendar.py`）、五态只读质量引擎
（`quality.py`）和 `quant-data quality report`。本轮不修改权威行情数据，不进入
A2-3.2 质量持久化、A2-3.3 完整集成或 A2-4。日历缺口只在覆盖请求区间的
`VERIFIED` 日历下成为确定结论；`PROVISIONAL` 只诊断，`PENDING_OPERATOR`/
`UNAVAILABLE` 不把“没有规则”解释成“没有缺口”。

D-49 与 D-50 仍为 open：本阶段提供的是可审计机制与标注，不是真实券商日历或
分钟级完整性证明。D-46 保持 mitigated；D-52、D-53、D-54、D-55、D-56 原状保留。

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-57 | 质量报告为防止无界扩张设置硬上限：日历预期 Bar 最多 5,000,000 根（超出转 `UNKNOWN`）、issues 最多 500 条、gaps 最多 1,000 段。超长区间或大面积损坏时报告会截断并只保留计数，审计者无法从单份 JSON 看到全部条目 | S4 | P3 | open | A2-3.2/A2-4 或大规模历史 | 提供分页/游标或按文件分片的质量报告；在此之前不得把被截断的报告当作完整清单，`counts.issues_omitted` 必须保留 |
| D-58 | `quality report` 的“人类可读输出”与 JSON 模式一样输出缩进 JSON，没有独立的表格/摘要渲染；脚本与非交互审计可用，但人工快速阅读仍靠 jq 或外部工具 | S4 | P3 | open | CLI 体验阶段 | 增加稳定的文本摘要（状态、范围、关键计数、前 N 个缺口），且不改变 JSON 契约与退出码 |
| D-59 | 日历把 session 时钟解释为声明 IANA 时区的本地墙钟；春令时跳变造成的“不存在的本地时间”按最多 3 小时向前平移，秋令时重复时间取 `fold=0`。若真实 venue 对跳变日的开收盘另有规则（或规则无法用该模型表达），只能改用显式 UTC 日历或特殊 session，加载器不会猜测 | S3 | P3 | open | 真实日历接入 / operator | 以真实 venue 规则验证 DST 边界；对无法表达的规则提供显式 UTC 清单或逐日 special session，并记录来源 |

验证证据：`tests/test_data_calendar.py`（15）、`tests/test_data_quality.py`
（30，含参数化）；全量 Python 408 passed / 10 skipped（2026-12-13，Python
3.13.5、pyarrow 26.0.1、tzdata 2025.3）。质量报告只读性由执行前后文件 SHA 与
目录快照断言，不获取写锁，不创建 generation/revision/quarantine/audit。


## 17. M4-A2-3.2 实施轮新增（2026-12-13）

M4-A2-3.2 在 A2-3.1 只读报告之上增加独立、不可变的质量报告持久化、历史查询、
校验和比较。报告目录 `data/quality-reports/<source>/<symbol>/<timeframe>/<report_id>.json`
与 Parquet Store 分离；写入只发生在该目录，不修改 Parquet、manifest、revision、
calendar、generation 或 A2-3.1 质量规则。D-49、D-50 仍为 open：本轮持久化的是
当前质量结论（包括 `UNKNOWN`），不是真实券商日历或分钟级完整性证明。
D-46 保持 mitigated；D-52、D-53、D-54、D-55、D-56 原状保留。

| ID | 摘要 | 严重度 | 优先级 | 状态 | 归属 | 解除条件 |
| --- | --- | --- | --- | --- | --- | --- |
| D-60 | 不可覆盖发布依赖硬链接：先写临时文件并校验，再用 `os.link` 原子发布；FAT/exFAT 或部分网络文件系统不支持硬链接时返回 `STORE_IO`，不会退化为覆盖写。失败是安全的，但这类目录无法持久化报告 | S3 | P3 | open | 部署/存储选型 | 在部署文档中要求本地 NTFS/POSIX 文件系统；若必须支持无硬链接目录，需另行设计带锁的 no-overwrite 发布并证明竞态安全 |
| D-61 | `quality list`/`verify` 每次都完整读取并校验每份报告（含完整 `quality_report`），没有索引或摘要文件；历史报告很多时，时间和内存随总字节数线性增长 | S3 | P2 | open | A2-4 或历史规模增大时 | 增加不可变索引/摘要缓存（仍以报告文件为权威），或把列表字段与完整 payload 分离；在此之前不得宣称列表为常数开销 |
| D-62 | 报告永久保留，`cleanup` 有意不扫描 `quality-reports`；没有删除、归档或保留期命令。报告只增不减，磁盘由 operator 管理 | S4 | P3 | open | 运维/保留策略 | 提供带确认的导出/归档/保留策略，且不得让普通质量检查静默删除历史 |
| D-63 | 报告 schema 版本是严格匹配的：当前 loader 只接受 `report_schema_version=1`。未来升级 schema 后，旧报告会被 `list/verify/show` 视为 invalid，而不是用旧 reader 读取 | S3 | P2 | open | 首次报告 schema 升级前 | 在 schema v2 落地前提供旧版本 reader 或显式迁移/只读兼容层；升级时先验证历史可读性 |
| D-64 | 比较以“完整 finding 对象的 canonical hash”为身份，没有稳定 finding id。同一 `code` 下仅 message 措辞改变会被计为 resolved+added，而不是 changed；这是可解释的精确比较，但不是语义比较 | S3 | P3 | open | 质量规则引入稳定 finding id 时 | 为 finding 增加稳定 id/版本，再按 id 比较并单独报告 message 变化；在此之前报告必须把 added/resolved 解释为对象级差异 |
| D-65 | `report_hash` 只证明内容自洽和未被意外修改；没有签名或密钥，能写该目录的人可以重算 hash。它不提供对抗性篡改证明 | S3 | P3 | open | 需要审计可信度时 | 引入外部签名/只追加日志或受控目录权限；在此之前不得把 hash 当作对抗内部写者的证明 |
| D-66 | 报告目录位于 `data/` 下，但不在 Store manifest、`cleanup` 或备份一致性检查内；备份/恢复工具若只处理 `market/` 会漏掉审计报告 | S3 | P3 | open | 备份/运维文档 | 在备份与恢复文档中显式包含 `quality-reports`，并区分“权威数据恢复”和“审计历史恢复” |
| D-67 | 硬链接发布后仅尽力同步目录。若系统不支持打开目录或目录 `fsync` 失败，`written=true` 仍表示报告已发布，断电后目录项可能丢失 | S3 | P2 | open | 审计存储 | 需要断电持久性时，为各支持平台定义并验证目录同步策略，区分已发布和已持久化两种结果 |
| D-68 | v1 的内容哈希包含绝对路径 `dataset_dir`，输入指纹保留 `cross_timeframes` 的顺序和重复项。迁移数据目录或调整选项顺序可能改变 `report_id` | S4 | P3 | open | 报告指纹版本升级 | 明确跨目录复现和跨周期检查顺序的语义，升级时保留 v1 报告的读取与校验能力 |

首次交付的验证证据见 `tests/test_data_quality_reports.py`（24）。全量 Python
432 passed / 10 skipped（2026-12-13，Python 3.13.5、pyarrow 26.0.1、
tzdata 2025.3）；Rust/Web/CI 结果以交付报告为准。只读性由测试执行前后
Parquet/manifest/revision/calendar SHA 与目录快照断言；报告写入失败、硬链接
竞态、fsync 失败、临时文件残留和 hash 篡改均有覆盖。

2026-12-15 审查补充 D-67 和 D-68。专项测试已增至 40 项，包含双进程发布、
目录同步失败和损坏报告的诊断。复测结果见[交付报告](M4-A2-3-2_DELIVERY_REPORT.md)。

### 2026-12-15 第二轮修复后的边界

- D-57 的 500 条上限保留。比较时只要一侧有省略项，就以
  `findings_truncated` 停止明细推断，保留总数、遗漏数及总数变化。
  仍需分页或分片才能恢复完整明细。
- D-63 仍跟踪未来的报告封装版本升级。当前封装版本保持 1。新增跨周期输入使用
  `input_schema_version=2`，旧版报告仍按原指纹读取和验证。缺少历史辅助快照时
  返回 `auxiliary_inputs_unavailable`，不能根据现有 Store 还原当时的辅助数据。
- 每个周期从同一份 manifest 字节读取版本并计算摘要。各周期有各自的提交时间，
  目前没有跨周期全局事务。质量报告不获取 Store 写锁。
- D-64 仍按完整明细对象比较。新增的跨周期 OHLC、量差及点差问题包含目标和
  参考周期。旧明细保留原字段。另按实际检查组合比较结果，避免相同计数掩盖
  异常所在周期的变化。明细增加字段后，重新评估可能产生新报告 ID。
- D-61 仍为全量扫描。遇到无法检查的目录或无法读取的报告文件时返回 `store_io`，不将扫描不完整
  解释为历史为空或验证成功。
- 报告读写拒绝重定向的报告根目录，发布前重新核验目录身份。也检查 `market`、
  已支持的来源、品种和五个周期目录是否反向联接到报告树。所有这些位置的
  现有联接均须可解析，避免悬空的 NTFS 短名在创建目录时生效。新增来源或品种时
  需同步扩展这一检查。不会递归扫描行情文件。D-65 的受控目录
  前提仍然适用，路径校验不能防止拥有目录写权限的进程在系统调用间替换目录。
  D-60、D-67、D-68 的文件系统、断电和可移植性限制仍然存在。

### 2026-12-15 M4-A2-3.3 只读核对的适用范围

- [按报告 ID 核对](DATA_SCHEMA.md#315-checking-a-historical-quality-report-against-the-store-m4-a2-33)
  只说明报告与各周期读取时的输入是否一致，不能保证返回时仍为最新，也没有跨周期事务。
  D-61 的报告扫描成本以及全量文件校验成本仍在。单次调用复用相同周期的快照。
- 未实施月级质量回写。原始 manifest SHA 属于报告指纹，回填该报告 ID 会改变原始 SHA。
  顶层质量别名也无法表达局部区间和多组检查选项。写入之前需另行决定不可变数据身份、
  月覆盖规则、换代失效、并发提交与恢复协议。
- [真实日历验收清单](M4-A2-3-3_CALENDAR_ACCEPTANCE.md)的五个周期均待操作员核验。
  D-49、D-50、D-53、D-59 保持原状态。合成样本只验证程序行为，无法证明真实时段、
  早期分钟完整性、经纪商的夏令时规则或 MT5 端到端可用性。
