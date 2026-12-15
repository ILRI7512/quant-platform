# M4-A2-3 阶段验收报告

2026-12-15 · 分期工程结论已接受，整体验收保留 · 审查基线 [main@43e65ae](https://github.com/ILRI7512/quant-platform/commit/43e65ae9ff3647b3035ac87b2d18bd60e57ceed0)

**审批后说明**　下文记录审查基线的实际行为和当时建议。已批准第一批只读开发、方案 A 及确定性口径修订。修订后的 §12 第 9 项及最新试验证据见[第一批交付报告](M4-A2-3_READONLY_ALIGNMENT_REPORT.md)。第 10 项的真实早期窗口仍待验。

**建议按 3.1、3.2、3.3 已交付的工程范围有条件收口，暂缓签署原 A2-3 整体验收。** 三次合并和合并后 CI 均已核实。当前可以生成质量报告、核查历史文件并判断输入是否仍匹配。原技术决策第 12 节第 9、10 项仍有可复现的差距，尚不能签署完整历史、生产日历或整月质量证明。

| 审批对象 | 建议结论 | 后续依据 |
| --- | --- | --- |
| 3.1 只读质量引擎 | 接受已实现的五态、日历差集、单周期早期提示和跨周期诊断。保留第 2、3 节差异 | [3.1 交付报告](M4-A2-3-1_DELIVERY_REPORT.md) |
| 3.2 派生报告 | 接受独立存储、幂等发布、历史核验及比较。保留哈希命名和迁移决策 | [3.2 交付报告](M4-A2-3-2_DELIVERY_REPORT.md) |
| 3.3 当前输入核对 | 接受按 ID 的只读核对和 CLI 集成。真实日历五个周期均为 `PENDING_OPERATOR` | [任务书](M4-A2-3-3_TASK_BRIEF.md) · [交付报告](M4-A2-3-3_DELIVERY_REPORT.md) · [材料单](M4-A2-3_CALENDAR_OPERATOR_MATERIALS.md) |
| 原 A2-3 整体 | 暂不签署全部达标。未实现权威月摘要，未证明早期分钟完整性 | [回写决策草案](M4-A2-3_MANIFEST_QUALITY_DECISION_DRAFT.md) · [下一阶段任务书](M4-A2-3_NEXT_TASK_BRIEF.md) |

本轮只复核代码、测试、合并及记录。未访问真实行情或 MT5，未改权威 Store，未启动 A2-4。下文的接受建议不修改原决策、债务台账或既有交付报告。

## 1. 合并与测试证据

逐一核对 GitHub PR、Git 首父链和两类工作流事件。以下均为合入 `main` 的双亲提交，第二父为对应 PR 最终 HEAD，二者的 Git 文件树各自相同。每个链接对应运行的最终结果均为 5/5 作业成功。合并时间取 GitHub 的 `merged_at`，已转换为北京时间。

| 范围 | 最终 HEAD → 合并提交 | 合并时间 | 分支 push | PR | main push |
| --- | --- | --- | --- | --- | --- |
| [3.1 · #16](https://github.com/ILRI7512/quant-platform/pull/16) | `ce8c406` → [74a9e11](https://github.com/ILRI7512/quant-platform/commit/74a9e11fe810193873b681227319010959027838) | 12-13 18:32:39 | [#78](https://github.com/ILRI7512/quant-platform/actions/runs/49090342258) | [#79](https://github.com/ILRI7512/quant-platform/actions/runs/49090348060) | [#80](https://github.com/ILRI7512/quant-platform/actions/runs/49098795669) |
| [3.2 · #17](https://github.com/ILRI7512/quant-platform/pull/17) | `8763abc` → [1ee7ac9](https://github.com/ILRI7512/quant-platform/commit/1ee7ac9732e09ff8fcf50ef756557471657645f7) | 12-15 13:20:08 | [#93](https://github.com/ILRI7512/quant-platform/actions/runs/49467963632) | [#94](https://github.com/ILRI7512/quant-platform/actions/runs/49467967113) | [#95](https://github.com/ILRI7512/quant-platform/actions/runs/49470156530) |
| [3.3 · #18](https://github.com/ILRI7512/quant-platform/pull/18) | `9ebcc71` → [43e65ae](https://github.com/ILRI7512/quant-platform/commit/43e65ae9ff3647b3035ac87b2d18bd60e57ceed0) | 12-15 15:01:54 | [#102](https://github.com/ILRI7512/quant-platform/actions/runs/49482452618) | [#103](https://github.com/ILRI7512/quant-platform/actions/runs/49482459731) | [#104](https://github.com/ILRI7512/quant-platform/actions/runs/49484334845) |

**保留 CI 异常记录。** #104 [首次 Windows Rust 作业](https://github.com/ILRI7512/quant-platform/actions/runs/49484334845/job/152335252239)中 `worker_integration` 四项失败，三项等待 hello 超时，一项未取得 PID，端到端作业跳过。同一 SHA [重跑](https://github.com/ILRI7512/quant-platform/actions/runs/49484334845/job/152337423604)该组 15/15 通过，端到端通过。此前本地同树连续三次各 15/15，工作区 452 项通过。未调整超时，根因未确定。复发时保留启动时间、子进程退出、标准错误和执行器负载信息，单独排查。

| 证据层 | 已核实结果 | 解释 |
| --- | --- | --- |
| 3.1 交付记录第 12 节 | 专项 45，离线 Python 408 通过、10 跳过 | 报告内早期 CI 提交不是最终 HEAD。该版 [test_integration.py](https://github.com/ILRI7512/quant-platform/blob/74a9e11fe810193873b681227319010959027838/python/quant_runtime/tests/test_integration.py) 的跳过条件为未设置 `QUANT_GRPC_ENDPOINT`，不能据此判断 MT5 状态 |
| 3.2 末次交付记录 | 启用 NTFS 短名后专项 139，离线 517 通过、10 跳过，连接测试引擎 527 通过 | 采用报告开头复审后的数字，保留早期不同环境的记录 |
| 3.3 交付记录与既有集成日志 | 专项 372，离线 Python 704 通过、10 跳过，真实测试引擎进程 Python 714、Rust 452 通过。Web 离线 256 通过、28 跳过，连接引擎 277，日志、恢复、鉴权分别 2、21、24 通过 | `scripts/integration.ps1` 成功。鉴权另有 Python 10 项。各组可能重叠，不累加。真实进程仅指本地测试引擎 |
| 本轮同树复跑 | Windows、Python 3.13.5、pyarrow 26.0.1。九文件专项 372 通过，全量离线 704 通过、10 跳过，均为引擎端点条件 | 受跟踪树 `5e621c196d66a0e86a3f4c73753858b4cec538e3`。本轮未重新启动集成进程。另做第 3 节的临时样本试验 |

复跑位置为 `python/quant_runtime`，`PYTHONPATH` 依次指向该目录的 `src`、`tests`。使用支持短名的系统临时目录。全量命令为 `python -B -m pytest -p no:cacheprovider -q -rs --tb=short`。专项在同一命令后指定 `tests/` 下的 `test_data_calendar.py`、`test_data_quality.py`、`test_data_quality_reports.py`、`test_data_quality_binding.py`、`test_data_quality_binding_context.py`、`test_data_quality_binding_readonly.py`、`test_data_store_schema.py`、`test_data_store_verify.py`、`test_data_store_cli.py`。

## 2. 原决策与实际能力

以[原始决策](M4-A2_TECHNICAL_DECISION.md)第 8、9、10、11、12 节为验收参照，以[当前契约](DATA_SCHEMA.md)、分期任务书及代码核实现状。分期范围已交付不等于自动批准所有规格变更。表内定位以本报告基线为准。

| 原决策 | 当前证据与差异 | 判定及处置 |
| --- | --- | --- |
| §8.1、§8.5 基础校验和状态 | [Store 校验](../python/quant_runtime/src/quant_runtime/data/store.py#L430)及[状态汇总](../python/quant_runtime/src/quant_runtime/data/quality.py#L1345)保留 `INVALID > INCOMPLETE > UNKNOWN > PASS_WITH_WARNINGS > PASS`。缺 manifest 归 `INCOMPLETE`，原文为 `UNKNOWN`。原 §8.5 要求 `PASS` 的分钟完整性已知，当前区间 `PASS` 可与 `early_history.minute_completeness=UNKNOWN` 并存。状态不自动执行回测准入 | 优先级通过。缺库、完整性和使用门槛需单独核准 |
| §8.1 风险告警 | 尚无可配置的 10% 跳价告警。权威路径拒绝 `synthetic=true`，严于原先保留并警告的设想 | 跳价未交付。建议维持拒绝合成行，补记决策 |
| §8.2 区间与缺口 | [覆盖检查](../python/quant_runtime/src/quant_runtime/data/quality.py#L1217)同时检查请求首尾和整个清单的月份连续性，窗口外缺月也能导致 `INCOMPLETE`。[日历差集](../python/quant_runtime/src/quant_runtime/data/quality.py#L389)要求品种和全窗口适用。`VERIFIED` 的缺口有判定效力，`PROVISIONAL` 只提示。未按原文输出六类分类、稳定 `gap_id` 及跟踪记录 | 部分。需裁定首尾、跨月、启发式及记录粒度。未证实休市不可视为已确认 |
| §8.3 跨周期 | [比较逻辑](../python/quant_runtime/src/quant_runtime/data/quality.py#L1024)按实际选定的周期对和请求区间精确比较 OHLC。原文要求绝对容差 `1e-6`、按月判断 1% 阈值。目前只对比 tick 量，未对比 real 量，另对可比较的 spread 超 1 点告警。参考不足时有比例误读风险 | 部分。先核准阈值和统计口径，明确展示已知差异和未比较数量 |
| §8.4、§9、§12 第 10 项 A1-D09 | [单周期前缀检测](../python/quant_runtime/src/quant_runtime/data/quality.py#L265)仅适用 M1/M5/M15，至少 10 根，间隔 23–25 小时。无五周期共现、OHLC/tick 联合证据和部分命中标记。只在前缀与请求相交时给出相应提示 | 原正例不通过，真实窗口待另行授权。禁止从最早一根或未触发提示推断分钟完整 |
| §8.6、§12 第 9 项 确定性 | [内容哈希](../python/quant_runtime/src/quant_runtime/data/quality_reports.py#L328)排除生成时间。[报告 ID 和文件哈希](../python/quant_runtime/src/quant_runtime/data/quality_reports.py#L445)用途不同。外层 `report_hash` 包含时钟，原文要求它跨次相同 | 严格按旧名未通过。建议以内容哈希验收确定性，保留 v1 文件完整性语义，待批准 |
| §8.6、§10、§11 CLI | [当前入口](../python/quant_runtime/src/quant_runtime/data/cli.py#L733)为 `quality report`，显式 `--persist` 发布派生记录。没有原 `--output`、`--fail-on-incomplete`。生成成功时 `INVALID` 也可退出 0，原定为 4。普通 `verify` 对非法 manifest 退出 6，但[行校验错误可退出 4](../python/quant_runtime/src/quant_runtime/data/errors.py#L63) | 旧脚本不可只读退出码。另行决定兼容选项、状态码迁移和消费者契约 |
| §11 质量摘要及核对 | [核对实现](../python/quant_runtime/src/quant_runtime/data/quality_binding.py#L399)比较主辅快照、跨周期选择和日历，未向权威 manifest 回写。顶层质量重建为 `UNKNOWN`。按 ID 的核对不能提供权威整月摘要 | 3.3 只读边界通过。原月摘要未交付，见决策草案 |
| §11 禁止事项 | [只读回归](../python/quant_runtime/tests/test_data_quality_binding_readonly.py)覆盖成功、失败和中断。聚合只作比较，无自动删补、硬编码真实日历或权威聚合写入 | 本次核对路径通过。未据此授权生产使用 |

## 3. 可复核的反例

使用[测试辅助函数](../python/quant_runtime/tests/store_helpers.py)和[报告夹具](../python/quant_runtime/tests/test_data_quality_reports.py)在系统临时目录隔离生成数据。以下为本轮独立试验，不计入 pytest 用例数，尚未固化为仓库回归。

| 输入和操作 | 本轮观察 | 验收含义 |
| --- | --- | --- |
| 从 2026-01-01 00:00 UTC 起，五周期各 5 根，相同 OHLC/tick，间隔 86,400,000 ms。再各取 10 根 | 5 根时五个 `daily_like_prefix` 均为假。10 根时仅 M1/M5/M15 为真。读取前后文件 SHA 集合一致 | 复现 §9 正例漏报，不能以现有单周期测试关闭 D-50 |
| 以 M5 为主周期，使用默认范围。5 根 M1 对应一根 M5，M5 的 high 和 close 比聚合高约 `5e-7`，量一致。再追加一根无参考的 M5 | 首次跨周期结果 `INCOMPLETE`，比例 1。第二次 `UNKNOWN`，`compared=1`、`mismatched=1`、`insufficient=1`、`mismatch_ratio=0.0` | [不足分支](../python/quant_runtime/src/quant_runtime/data/quality.py#L1088)提前返回。零值不能表示已比较部分无差异 |
| 同一路径、120 根 M1、相同窗口、测试日历和选项。时钟相差两秒，分别独立构造记录，再依次持久化到临时目录 | 两次 `quality_content_hash` 及 `report_id` 相同，`report_hash` 不同。第二次发布幂等复用首份文件 | 不能用复用文件的字节相等替代独立生成试验 |
| 120 根连续 M1 和覆盖该窗口的测试日历。另用同一临时库生成无日历历史记录，再把 Parquet 的 open 列改为 −1 | 完整样本返回 `PASS`，早期分钟完整性仍为 `UNKNOWN`。行错误使普通 `verify` 退出 4（`invalid_bar`），`verify --quality` [转为](../python/quant_runtime/src/quant_runtime/data/quality_binding.py#L70) 6（`file_integrity`） | 区间质量、完整历史和命令失败类型须分别解释 |
| 仅将临时 M1 的 manifest 改为非法 JSON，再分别运行 `quality report` 和普通 `verify` | 前者返回 `status=INVALID`、退出 0，后者退出 6 | 自动化须同时检查命令结果和业务状态 |

[现有 CLI 矩阵](../python/quant_runtime/tests/test_data_store_cli.py#L167)还证明，历史完整性、输入匹配、原质量和生产签认要分开记录。`quality verify` 只核验历史。对于 `status --quality` 和 `verify --quality`，`MATCH` 分别退出 0/0，原质量仍可为 `UNKNOWN` 或 `INCOMPLETE`。原 `PASS` 也可对应 `STALE` 或 `UNVERIFIABLE`，此时分别退出 0/6。参数错误、有效 ID 未找到、完整性或 I/O 失败分别为 2、4、6。核对限于各输入读取时的快照，无跨周期全局事务保证。

## 4. 未关闭债务与决策顺序

按[技术债务台账](TECHNICAL_DEBT.md#L384) D-45 至 D-68 及后续处置文字复核。早期行的 D-46 以后文为准，已缓解但仍需保留崩溃回归。D-47、D-48 已关闭。其余 21 项保持开放。3.2 报告中把真实日历指向 D-53 的表述应按台账解读为 D-49。

| 优先级及编号 | 风险与解除证据 |
| --- | --- |
| P2 · D-49、D-50、D-53 | 分别需要真实日历及独立边界证据、早期分钟历史的独立证明、另行授权的 MT5 真实更新验收。三者不能相互替代 |
| P2 · D-51、D-52、D-61 | Rust 只读互操作、单周期全量回读开销、历史报告扫描成本。分别需要跨语言样本、按文件流式校验并仅加载锚点附近数据、可验证的查询方案 |
| P2 · D-63、D-67 | 旧报告升级与发布持久性。需要跨版本读取、回退以及断电恢复证据 |
| P3 · D-45、D-54、D-55、D-56 | 可选依赖与时区部署、隔离及审计保留、清理与恢复后的审计失败。保留安装、保留期和故障测试要求 |
| P3 · D-57、D-58、D-59 | 展开与截断上限、人工阅读、DST 规则。先按边界分段核对，取得交易场所时钟证据 |
| P3 · D-60、D-62、D-64、D-65、D-66、D-68 | 硬链接文件系统、归档、差异身份、缺少签名、独立备份、路径及选项敏感性。需要平台、完整性、迁移和恢复策略 |

[3.3 交付报告末节](M4-A2-3-3_DELIVERY_REPORT.md#L72)还记录两项限制。有效期外邻日的 DST 跳时可使枚举失败并被归为 `calendar_range_too_large`。极远期的合成时间在 2514 年曾观察到 1 毫秒偏差。均保留复核，未擅自分配债务编号。

## 5. 独立复审与审批建议

三路并行调查分别核对原始规则、写入协议和日历债务。四份文稿由未参与撰写的审查者分别静态复核，修订后逐份复查。复审覆盖范围及结果如下。

| 文稿 | 已处理的复审意见 |
| --- | --- |
| 阶段验收 | 补验区间 `PASS` 与分钟完整性未知并存、普通校验与绑定对非法行的不同退出码，修正测试条件和债务解除要求 |
| 操作员材料 | 补齐按 ID 查询的五周期目录探测、整棵报告目录扫描、可能新增的 M1 读取权限，以及窗口外计算和未执行状态 |
| 回写决策 | 模拟未知清单版本与唯一旧版临时清单并存，确认旧工具提出提升建议。未应用恢复。补入旧写者隔离、共同快照、分钟证据和原 §7.4 例外的审批条件 |
| 下一阶段任务书 | 明确错开一天时的共同开盘点数和 1% 周期对阈值，区分局部结果与顶层评级 |

修订后未发现阻塞四稿送审的问题。此结论只覆盖文稿与证据解释。前述规则差异、真实环境验收与写入协议风险仍保留，未认证生产可用性。

**建议下一步**先审批只读规则和兼容目标，优先处理 A1-D09 漏报、部分参考时的统计及自动化误判。操作员可独立准备脱敏材料。待证据齐备后另行安排只读签认。回写、真实终端及 A2-4 均需分别决策。
