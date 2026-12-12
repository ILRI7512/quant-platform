# 公开迁移收尾与 M3.4 进入条件审查

> 审查日期：2026-12-12（Asia/Shanghai）
> 仓库：`ILRI7512/quant-platform`
> 审查基线：`81f0cccbd9fa14dd623da52db4d9005a7e13f674`（main）
> 旧归档仓库：`ILRI7512/quant-platform-history-archive`（Private）
> 结论：**READY WITH TECHNICAL DEBT**

本报告只做收尾核验与准入判断，不实现 M3.4，不修改业务代码、CI 标准、Ruleset 或仓库可见性。报告中的事实按来源分为四类：**[API]** GitHub API 实际返回、**[LOCAL]** 本机命令实际输出、**[HISTORY]** 既有报告/提交/测试记录、**[UNVERIFIED]** 本轮未核验。不得把后两类冒充为第一类。

---

## 1. 结论与边界

### 1.1 最终结论

**READY WITH TECHNICAL DEBT。** M3.4 的硬性 BLOCKER（B-1…B-6、B-10）已全部关闭；当前不存在已证实的数据丢失、错误水位推进、静默缺口跨越、epoch 污染或不可控背压问题。存在两项必须显式接受的非阻断技术债：

1. **D-28 / B-7（P1）**：CI 四个 Job 全部运行在 `windows-latest`，`#[cfg(unix)]` 路径没有 Linux 编译/测试证据。它不阻断 M3.4 *开工*，但必须在首个真实 worker spawn 合并前完成，或由人工再次书面接受。
2. **D-39（P2，本轮新登记）**：M3.4 前置的 40 项历史测试矩阵没有全部执行；关键路径已有测试证据，余项应在 M3.4 中逐项执行或书面降级。

D-27（Windows `.cmd`/`.bat` 实际启动）和“首个真实 worker spawn 的端到端证据”是 **M3.4 的交付物**，不是开工前门禁。把它们当成入口条件，会把“实现 M3.4”与“证明 M3.4 已实现”混为一谈。

### 1.2 本结论不表示

- 不表示 M3.4 已获授权。开工仍需人工明确授权（见 `docs/M3_4_PRECONDITIONS.md` §7）。
- 不表示 D-28 已解决，或 Linux 路径已有证据。
- 不表示 §4 的 40 项矩阵全部通过。
- 不表示公开仓库已适合作为商业开源项目使用；许可证与内部文档公开策略仍由权利人决定。
- 不表示当前 HEAD 之外的分支/提交已核验。

---

## 2. 公开迁移最终状态

### 2.1 仓库与可见性

| 项目 | 实际值 | 来源 |
| --- | --- | --- |
| 新仓库 | `ILRI7512/quant-platform`，id `1493480615`，Public | [API] |
| 默认分支 | `main` | [API] |
| main HEAD | `81f0cccbd9fa14dd623da52db4d9005a7e13f674` | [API] / [LOCAL] |
| 旧归档仓库 | `ILRI7512/quant-platform-history-archive`，id `1487838234`，Private | [API] |
| 归档 HEAD | `cd71532fbbd4226f1333c87ea10ba43ced79a2d5` | [API] |
| 标签 `m2-lean-audit-checkpoint` | `9e736d7e5a831e91f526c9a28030a667e05ad68f` | [API] / [LOCAL] |
| 标签 `m2-p0-start` | `6e6923739f0c6720d9db5b30adba6fcd3a5f5aa5` | [API] / [LOCAL] |
| `pushed_at` | 2026-12-12T04:09:51Z | [API] |
| `license` | `null` | [API] |
| `allow_forking` | `true` | [API] |
| Issues / Projects | 开启 / 开启 | [API] |
| Wiki | 关闭 | [API] |

[LOCAL] 在本机干净克隆 `quant-platform-post-migration-verify` 中执行 `git ls-remote --heads --tags origin`，返回的 main 与两个标签 SHA 与 API 完全一致；本地 HEAD 亦为 `81f0ccc`。

### 2.2 CI

| 项目 | 实际值 | 来源 |
| --- | --- | --- |
| 最新 Run | `48931824446`，`workflow_dispatch`，success | [API] |
| 时间 | 2026-12-12T04:38:23Z — 04:49:05Z | [API] |
| HEAD | `81f0cccbd9fa14dd623da52db4d9005a7e13f674` | [API] |
| Rust | success，11 steps，04:38:27—04:44:15Z | [API] |
| Python | success，9 steps，04:38:27—04:41:49Z | [API] |
| Web | success，14 steps，04:38:29—04:39:43Z | [API] |
| End-to-end (real processes) | success，16 steps，04:44:18—04:49:04Z | [API] |

同一 HEAD 还存在历史 Run `48929156935`（`push`，2026-12-12T04:09:47—04:09:51Z，failure）。该失败是 GitHub Actions 计费未启动导致的运行失败，不是测试断言失败；随后 `48931824446` 在同一 HEAD 上四 Job 全绿。历史失败 Check 仍在 UI 中可见，作为 P3 记录，不影响当前状态。

### 2.3 Ruleset 与安全设置

| 项目 | 实际值 | 来源 |
| --- | --- | --- |
| Ruleset | `main-protection`，id `29346362`，active | [API] |
| 目标 | `~DEFAULT_BRANCH` | [API] |
| 规则 | deletion、non_fast_forward、pull_request、required_status_checks | [API] |
| PR 审批数 | 0 | [API] |
| Required checks | Rust / Python / Web / End-to-end (real processes) | [API] |
| strict required checks | `true` | [API] |
| bypass actors | `[]` | [API] |
| 分支保护 | `protected=true`；经典 `protection.enabled=false` | [API] |
| Secret scanning | enabled | [API] |
| Push protection | enabled | [API] |
| 开放 secret alerts | `0` | [API] |
| Non-provider patterns | disabled | [API] |
| Validity checks | disabled | [API] |
| Dependabot security updates | disabled | [API] |
| Actions 允许策略 | selected；`sha_pinning_required=true` | [API] |
| 允许的 actions 模式 | 6 个（checkout、setup-python、setup-node、upload-artifact、rust-toolchain、rust-cache） | [API] |
| 默认 workflow 权限 | `read` | [API] |
| workflow 可批准 PR review | `false` | [API] |

> 说明：`branches/main` 的 `protection.enabled=false` 不表示 main 未受保护；保护由 Ruleset 提供，Required Checks 与 no-bypass 均来自 Ruleset。不要为了“看起来完整”再启用一套经典保护，造成两套规则漂移。

---

## 3. P2/P3 技术债审查

审查对象为 `PUBLIC_REPOSITORY_ACCEPTANCE_REPORT.md` F 节。每一项按“是否阻断后续开发”和“是否阻断 M3.4”重新判断；不把理论风险升级为 P0。

| 编号 | 原始等级 | 实际风险 | 影响范围 | 是否阻断 M3.4 | 处理建议 | 计划阶段 |
| --- | --- | --- | --- | --- | --- | --- |
| PM-01 无 LICENSE | P2 | P2：公开仓库默认保留全部权利，外部无法合法复用；不是凭据/数据/安全边界问题 | 仓库法律元数据、README | 否 | 登记技术债；由权利人决定是否采用专有许可或开源许可，禁止代理添加 | 公开后运营决策；不在 M3.4 |
| PM-02 内部 strategy/backtest/roadmap 文档公开 | P2 | P2：披露内部计划与设计，非凭据、非个人数据；公开动作已由用户授权 | `docs/` | 否 | 登记技术债；后续文档维护时逐篇判断是否需要移出或脱敏 | 后续文档治理；不在 M3.4 |
| PM-03 本机路径/用户名/PID/硬件信息 | P2 | P2：属于非敏感环境信息；未发现真实姓名、手机号、令牌或私钥 | `docs/adr/0017...`、`docs/performance/M2_BASELINE.*`、`M2_RECHECK.md`、审计文档 | 否 | 登记技术债；在下一次文档维护中泛化或移除，不为此重写历史 | 后续文档治理；不在 M3.4 |
| PM-04 Secret scanning non-provider/validity disabled | P2 | P2：监控覆盖不完整；Secret scanning 与 push protection 已启用，当前开放告警 0 | 仓库安全设置 | 否 | 登记技术债；按组织计划启用，不以“未启用”推断存在泄露 | 公开后安全加固；不在 M3.4 |
| PM-05 Dependabot security updates disabled | P2 | P2：依赖漏洞不会自动开 PR；当前无已知开放漏洞证据 | 依赖供应链 | 否 | 登记技术债；建立依赖更新策略后启用 | 公开后运维；不在 M3.4 |
| PM-06 Ruleset 要求 0 个审批 | P2 | P2：单人维护下的治理风险；Required Checks + no bypass 已提供主要技术门禁 | 合并治理 | 否 | 登记技术债；有第二维护者时改为至少 1 个审批 | 团队扩张时；不在 M3.4 |
| PM-07 经典分支保护未启用 | P2 | P3：Ruleset 已覆盖 deletion/non-fast-forward/PR/required checks；再启用经典保护会增加双规则漂移 | 分支治理 | 否 | 无需处理；保持单一 Ruleset 事实源 | 不处理 |
| PM-08 历史失败 Check `48929156935` | P2 | P3：同一 HEAD 的后续 Run 已全绿；失败原因是计费未启动，不是测试失败 | CI 历史记录 | 否 | 无需处理；在验收记录中注明 | 已记录 |
| PM-09 Node 20 弃用 annotation | P3 | P3：CI 维护性提示，不影响当前通过 | Web/Actions | 否 | 登记技术债；升级依赖 action 时一并处理 | 下一次 CI 维护 |
| PM-10 测试/示例占位 secrets | P3 | P3：均为测试/示例值，无真实凭据；不得因此关闭 secret scanning | 测试夹具、示例配置 | 否 | 无需处理；保持扫描开启 | 不处理 |
| PM-11 Workflow 未设 `timeout-minutes` | P3 | P3：异常挂起时可能消耗更多分钟数，不影响正确性 | CI 运行成本 | 否 | 登记技术债；下一次 CI 维护统一加超时 | 下一次 CI 维护 |
| PM-12 Issues/PR 默认开启 | P3 | P3：公开交互面，需要运营；无安全阻断 | 仓库协作面 | 否 | 无需立即处理；按社区策略决定 | 公开运营 |
| PM-13 Actions 允许列表使用 `@*` | P3 | P3：`sha_pinning_required=true` 已强制 40 位 SHA；通配模式本身不构成未固定版本 | Actions 供应链 | 否 | 无需处理；保留 SHA 强制 | 不处理 |

**审查结论。** 以上 13 项均不满足阻断判据：没有真实凭据泄露、权限绕过、数据丢失、并发状态错误、安全边界失效、关键 CI 缺失或明确法律/隐私风险。PM-01 的许可证问题是权利与复用问题，不是当前 M3.4 的正确性/安全阻断；PM-03 的环境信息已在公开前审计中确认非凭据、非个人敏感数据。不得为了降低理论风险新增设计任务。

---

## 4. M3.4 前置条件逐项核验

证据优先级：当前 main 的代码/测试/CI > 既有验收记录 > 文档声明。文档声明不能单独证明实现。

| 条件 | 结论 | 证据 | 是否阻断 M3.4 |
| --- | --- | --- | --- |
| B-1 ADR-0016 Accepted | 通过 | `docs/adr/0016-journal-sequence-model.md` 状态 Accepted；§10 J-1…J-5 裁决表 | 否 |
| B-2 D-13-A 序号模型 | 通过 | `crates/engine-server/src/ws/hub.rs` S-01…S-05；`reserve()/record()` 删除；`SEQUENCE_CONTROL=0` | 否 |
| B-3 D-13-B `ReplayComplete` | 通过（2026-12-11） | `replay_snapshot()`/`bridge_snapshot()` 单锁；`ReplayComplete`；G-07/LB-03/BR-01；`cargo test -p quant-engine-server --test push_channel` 43 passed（历史记录） | 否 |
| B-4 D-13-C/D/E Gap/能力/控制帧 | 通过（2026-12-11） | `protocol.rs` `classify_body`；Gap 帧；`Hello/Welcome.features` gap-frames；G-01…G-06、K-01…K-02；提交 `1c18451` | 否 |
| B-5 D-30-A 三水位 | 通过（2026-12-11） | `web/src/api/pushChannel.ts:321-332` received/applied/retentionFloor；`:1075-1143` 连续前缀 drain；C-01/C-05…C-09；提交 `103c234` | 否 |
| B-6 D-30-B/C 三维状态机与统一契约 | 通过（2026-12-11） | `recoveryDimensions.ts`、`pendingGapQueue.ts`、`recoveryController.ts:1178-1187` 单一 `requestResync`；C-02…C-04、F-07…F-10；提交 `fb38740`、`f965fbf` | 否 |
| B-10 D-30-D/D-32 重同步闭环 | 通过（2026-12-11） | `docs/D30_CLIENT_RESYNC_DESIGN.md` §9.4 PASS/Closed；C-11…C-28；C-17 61→1 socket | 否 |
| B-7 D-28 Linux CI | **未完成，显式接受** | `.github/workflows/ci.yml` 四个 Job 均 `runs-on: windows-latest`；`main.rs:100`、`real_process.rs:38/237/713` 有 `#[cfg(unix)]`；D-28 open P1 | 否（开工）；**是（首个 spawn 合并前）** |
| B-8 竞态 B 缓解 | 通过 | G-07 由 LB-03/BR-01 确定性覆盖；残余生产负载证据仍在 D-13 历史讨论中 | 否 |
| B-9 D-31 旧客户端重连 | 接受 | D-31 open P3；D-30 客户端已把 `PROTOCOL_ERROR` 定为终态；旧构建仅运维可见性 | 否 |
| §6.1 B-2…B-6 全绿 | 通过 | 同上；当前 main 的测试与 2026-12-12 CI 全绿 | 否 |
| §6.2 40 项矩阵全部执行或书面降级 | **部分** | 已执行 S-01…S-05、B-3 子集、G-01…G-06、K-01…K-02、C-01…C-28 等；其余未逐项执行，登记为 D-39 | 否（已书面降级） |
| §6.3 本地/CI 门禁 | 通过（当前 HEAD） | CI Run `48931824446` 四 Job success；本轮只读审计未重跑全套本地测试 | 否 |
| §6.4 首个真实 worker spawn E2E | **未完成，属于 M3.4** | `crates/worker-supervisor` 仅有 `lib.rs`/`state.rs`，无 spawn/stdio/`Command::new`；这是 M3.4 交付物 | 否（不是入口） |
| D-27 `.cmd`/`.bat` 实测 | **未完成，属于 M3.4** | `TECHNICAL_DEBT.md` D-27 明确“首个真实 spawn 落地时补正反用例” | 否（不是入口） |
| D-13 / D-30 债务关闭 | 通过（本报告同批文档） | `TECHNICAL_DEBT.md` D-13、D-30 已 closed 2026-12-12，证据逐条对应测试 | 否 |

**为什么不是 BLOCKED。** 没有发现当前代码中已证实的数据丢失、错误推进 `applied`、`resume_after` 超过连续成功应用位置、缺口静默跨越、epoch 污染、背压静默丢弃、无界队列或恢复真实竞态。已关闭的 B-5/B-6 正是这些属性的守门项；B-3 的 G-07 已覆盖重放期 `Lagged`。D-28 是平台覆盖缺口，不是已证实的功能错误；它被明确限制为“首个真实 spawn 合并前必须完成或再次接受”，因此不把整个项目停在此处。

**为什么不是 READY FOR M3.4。** D-28 仍未完成，D-39 的矩阵余项仍未执行；把这两项称为“已满足”会违反“不得将尚未执行的前置条件标记为完成”。因此结论是带技术债的 READY，而不是无条件 READY。

---

## 5. 十二类场景的代码与测试证据摘要

本节只摘录与 M3.4 准入直接相关的结论；完整审计见 `D30_CLIENT_RESYNC_DESIGN.md`、`D13_B_TEST_MATRIX.md` 及既有报告。

| 场景 | 当前行为（代码证据） | 已有测试 | 判断 |
| --- | --- | --- | --- |
| 正常连续接收 | `pushChannel.ts:1075-1143` 按连续 `next` 推进 `applied` | `pushChannel.test.ts` 连续前缀用例 | 通过 |
| 重复事件 | `:941/987/995` 去重与 pending 检查 | 重复帧用例 | 通过 |
| 乱序事件 | 连续前缀不前进，等待缺口；不把乱序帧计入 applied | 乱序/缺口用例 | 通过 |
| 中间序列缺失 | 缺失处不推进 applied；Gap/恢复路径触发 | Gap、`resync_required` 用例 | 通过 |
| 应用失败 | 消费结果失败不推进 applied；按恢复契约处理 | `usePlatformConnection` 消费失败用例 | 通过 |
| 批量部分成功 | 只推进连续成功前缀；部分成功不越过失败点 | 连续前缀/批量用例 | 通过 |
| epoch 变化 | Fresh/epoch 隔离；不沿用旧 epoch 水位 | Fresh、Welcome 用例 | 通过 |
| 重连 | `resumeAfter=max(applied, retentionFloor)`；不提交 received | `:1021-1022`；恢复位置用例 | 通过 |
| journal 淘汰 | 以 `retentionFloor` 下界恢复；不可证明时 resync | Fresh/淘汰用例 | 通过 |
| 消费者变慢 | `maxBufferedEvents` 默认 1024；队列满丢弃 socket 重放而非静默丢帧 | 背压用例 | 通过（有界，显式失败） |
| 队列达到上限 | `:997-1008` 关闭/重放 socket；不把 received 当 applied | 队列满用例 | 通过 |
| 恢复与实时交界 | 服务端订阅后置、桥接快照、R-01 过滤；客户端单飞 drain | B-3/B-5/B-6 用例 | 通过 |

**边界。** 这些结论来自当前 main 的代码与既有测试记录；本轮没有重新执行全套测试，不能把“既有记录”写成“本轮实测”。D-39 记录的正是矩阵未逐项执行的部分。

---

## 6. 文档更新

本轮只修改以下文件：

| 文件 | 目的 | 变更性质 |
| --- | --- | --- |
| `docs/M3_4_PRECONDITIONS.md` | 把“当前不可开工”改为带技术债的 READY；区分准入清单与 DoD；修正 B-3/B-4/B-5/B-6 的过期状态 | 状态与事实同步 |
| `docs/TECHNICAL_DEBT.md` | 关闭 D-13、D-30、D-32；登记 D-39；标注 D-28 的准入接受；给历史章节加“已被取代”说明 | 债务台账同步 |
| `docs/PUBLIC_MIGRATION_CLOSEOUT.md` | 本报告 | 新增收尾记录 |

**变更规模与前后差异（工作区实测）。** 两份现有文档合计 `+28 / −17`：`docs/M3_4_PRECONDITIONS.md` `+17 / −13`，`docs/TECHNICAL_DEBT.md` `+11 / −4`；本报告为新增文件，不计入上述 diff。关键前后差异如下：

| 文件 | 修改前 | 修改后 |
| --- | --- | --- |
| `docs/M3_4_PRECONDITIONS.md` | 状态“当前仍不可开工”；基线 `65bfe63`；B-3/B-4/B-5/B-6 行尾仍称“M3.4 仍不可开工”；§6 被当作准入条件 | 状态“READY WITH TECHNICAL DEBT”；基线 `81f0ccc`；B-3/B-4/B-5/B-6 过期结论改为已关闭；§6 明确标注为 DoD、不是准入清单 |
| `docs/TECHNICAL_DEBT.md` | D-13 open（C/D/E 未做）；D-30 open（余 A/B/C）；D-32 仅写“已修复”；D-28 未标注准入接受；无 D-39 | D-13、D-30、D-32 closed 并补测试证据；D-28 标注 2026-12-12 显式接受；新增 D-39；历史章节加“已被取代”说明 |
| `docs/PUBLIC_MIGRATION_CLOSEOUT.md` | 不存在 | 本报告 |

未修改：业务代码、Rust/Python/Web 架构、CI 测试标准、Ruleset、仓库可见性、Git 历史。两份现有 docs 是本次任务明确允许更新的状态记录；历史“公开迁移提交不得包含两个受保护 docs”的约束针对迁移提交，不针对本次状态同步。

---

## 7. 尚未解决的问题及其影响

| 问题 | 影响 | 处理 |
| --- | --- | --- |
| D-28 / B-7：无 Linux CI | `#[cfg(unix)]` 路径无编译证据；M3.4 若触及跨平台进程语义，可能在 Linux 上编译失败或行为不同 | 首个真实 spawn 合并前加 Linux 编译/测试门禁，或人工再次书面接受 |
| D-39：矩阵余项未执行 | 部分边界场景只有设计条目，没有逐项运行证据 | 在 M3.4 中逐项执行或书面降级；不得声称全部通过 |
| D-27：`.cmd`/`.bat` 未实测 | Windows 启动语义仍未被真实进程验证 | M3.4 交付时补正反用例 |
| D-31：旧客户端无界重连 | 运维可见性/资源消耗，不影响当前客户端正确性 | P3；随协议扩展处理 |
| 无 LICENSE | 外部复用权利不明确 | 权利人决策；不在 M3.4 |
| 内部文档公开、环境信息 | 信息公开范围问题 | 后续文档治理；不在 M3.4 |

---

## 8. 证据来源与未核验事项

### 8.1 已实际核验

- [API] 仓库可见性、HEAD、两个标签、Ruleset、Actions 策略、Secret Scanning/Push Protection、开放告警、最新 Run 与四 Job。
- [LOCAL] 干净克隆 HEAD 与 `git ls-remote`；当前工作区仅两份文档修改；`crates/worker-supervisor` 无 spawn 实现；CI 四个 Job 均为 Windows。
- [HISTORY] B-1…B-6、B-10 的既有验收记录、测试名与提交；D-13/D-30 的关闭证据。

### 8.2 未核验

- [UNVERIFIED] 经典分支保护 API 的完整历史（当前只读 `branches/main` 显示 `protection.enabled=false`）。
- [UNVERIFIED] Dependabot 告警全量列表（本轮只核验 security updates 开关，未拉取所有依赖告警）。
- [UNVERIFIED] 组织级 Actions 策略、组织级 secret scanning 策略、GitHub Advanced Security 的组织配置。
- [UNVERIFIED] 本轮未重新执行全套 Rust/Python/Web/E2E 测试；以 Run `48931824446` 为当前 HEAD 的 CI 证据。
- [UNVERIFIED] 除 main 外的分支、PR、Issues 内容未逐项审查。
- [UNVERIFIED] 旧归档仓库的 Actions 运行与产物未在本轮重新核对；其 Private 状态与 HEAD 已核验。

---

## 9. 建议的准入决定

建议人工审查后作如下决定：

1. **允许进入 M3.4 实施准备**，但不得在未授权前写业务代码或启动真实 worker。
2. 在 M3.4 任务书中把以下内容写成硬性交付项：
   - D-27 的 `.cmd`/`.bat` 正反用例；
   - 首个真实 worker spawn 的 E2E；
   - D-28 的 Linux 编译/测试门禁（或人工再次书面接受）；
   - D-39 矩阵余项的逐项执行或书面降级。
3. 合并首个真实 spawn 前，若 D-28 仍未完成，必须再次由人工明确接受，不能默认放行。
4. 不在 M3.4 中顺手处理许可证、内部文档、历史环境信息等 P2/P3；它们不属于本阶段。

---

## 10. 停止点

本报告完成即停止。未实施 M3.4，未修改业务代码、CI 标准、Ruleset 或仓库可见性，未改变 Git 历史。文档变更按仓库规则走分支、PR、Required Checks；只有 CI 全绿后才可宣称本次收尾完成。
