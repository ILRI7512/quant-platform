# M4-A2-3.2 质量报告持久化与历史追踪交付报告

日期：2026-12-13（UTC）
仓库：`ILRI7512/quant-platform`
分支：`m4-a2-3-2-quality-report-persistence`
代码提交：`103998c991d2ecfb6de4f70d9e7214f35b15327a`
Pull Request：#17（OPEN，未合并）
基线：`74a9e11fe810193873b681227319010959027838`

## 2026-12-15 短名联接与历史读取复核

提交 `eb79c4b` 的 [Push #91](https://github.com/ILRI7512/quant-platform/actions/runs/49465830813)
和 [PR #92](https://github.com/ILRI7512/quant-platform/actions/runs/49465835850)
全部通过。独立复审在启用 NTFS 短名的卷上发现，悬空的 M5 联接指向
`QUALIT~1` 时，创建 `quality-reports` 会让它重新生效。旧实现拒绝了最终 JSON，
但此时 M5 已可见新增目录。修复前的回归测试确认了这一现象。

- 创建任何目录前，严格解析已支持的 Store 身份路径上所有现有联接。找不到目标
  时退出 2，报告根保持不存在，M5 仍悬空，M1 文件哈希与目录集合不变。
  Windows 上首次发布也须使用已支持身份的规范大小写。
- 独占单个报告文件时，`list` 和全量 `verify` 均以 `store_io` 退出 6，
  并提供相对路径。可读取但内容损坏的报告仍逐份诊断。
- 主周期缺失、损坏或为空而跳过检查时，不能从是否执行了检查推断辅助数据
  已变化。选项相同且实际检查组合变化时，辅助变化为 `null`，已知的主数据
  变更仍予保留。有效主周期自动启用 M1 的行为不变。

本地 Windows、Python 3.13.5 分两种卷验证。未启用 8.3 的卷跳过短名用例，
连接真实引擎后 526 项通过、1 项跳过。改用启用短名的系统临时目录后，
质量专项 139 项通过（报告 99、引擎 40），Python 全量 517 项通过、10 项
等待真实引擎。运行 `pwsh -NoProfile -File scripts/integration.ps1` 后，
Python **527 项全部通过**。两次集成均退出 0。

Rust 格式、Clippy、全目标构建及工作区测试通过。Web 类型检查、lint、构建
通过，单元测试 256 项通过、28 项跳过，连接真实引擎后 277 项通过、7 项跳过。
日志淘汰 2 项通过，崩溃恢复 21 项通过、5 项跳过，鉴权 Python 10 项通过、
Web 24 项通过及 2 项跳过。本次提交的 CI 见对应 HEAD 的
[PR Checks](https://github.com/ILRI7512/quant-platform/pull/17/checks)。

## 2026-12-15 第二轮推送后的独立复审与补充修复

第二轮修复提交 `0902f40` 的
[Push #89](https://github.com/ILRI7512/quant-platform/actions/runs/49463510910)
和 [PR #90](https://github.com/ILRI7512/quant-platform/actions/runs/49463520439)
共 10 个任务全部通过。随后独立复审用合成数据复现了三种现有测试没有覆盖的情形。
以下修复仍限于 M4-A2-3.2。后续提交的 CI 以对应 HEAD 的
[PR Checks](https://github.com/ILRI7512/quant-platform/pull/17/checks) 为准。

| 复审发现 | 修复后验证 |
| --- | --- |
| Store 侧目录反向联接到报告目录 | 已覆盖 `market`、来源、品种、本周期和其他受支持周期，也检查悬空联接。Windows 真实 NTFS 联接下，持久化退出 2，Store 文件 SHA 和目录集合保持一致。独立外挂的 Store 仍可使用。 |
| 目录被独占时，部分扫描误报验证通过 | 真实 Windows 句柄独占 M5 目录时，列表、校验、按 ID 读取和比较均返回 `store_io` 并退出 6。释放句柄后，校验重新检查两份报告并准确标出损坏项。起始目录不存在仍视为空历史。 |
| M5 与 M15 异常互换，总状态与异常总数不变 | 按每组检查比较状态、计数、原因及示例，排除辅助输入版本本身。新增 OHLC、量差和点差明细标识目标和参考周期。旧明细缺少周期标签时，逐组比较仍能识别变化。 |

同时补齐空 manifest 的身份核验、JSON 重复键、文件名大小写、文件不可读、
历史过滤参数和并发临时文件消失测试。未改变跨周期容差、状态规则或权威 Store
的写入和锁协议。旧报告按原字段校验。新增周期标签可能改变相应报告的 ID。

补充修复后在 Windows、Python 3.13.5 下复跑本地门禁。

| 验证范围 | 结果 |
| --- | --- |
| 质量报告和引擎专项 | 共 131 项通过，报告 91 项、引擎 40 项 |
| Python 全量 | 未启动引擎时 509 项通过、10 项跳过。连接真实引擎后 519 项全部通过。 |
| Rust | 格式、Clippy、全目标构建、工作区测试通过 |
| Web | 类型检查、lint、构建通过。单元测试 256 项通过、28 项跳过。连接真实引擎后 277 项通过、7 项跳过。 |
| `pwsh -NoProfile -File scripts/integration.ps1` | 退出 0。日志淘汰 2 项通过，崩溃恢复 21 项通过、5 项跳过，鉴权 Python 10 项通过、Web 24 项通过及 2 项跳过。 |

## 2026-12-15 第二轮审查修复

本轮基于 `f9e46cd` 修复 5 项 P1 和 3 项 P2。原提交的
[Push #87](https://github.com/ILRI7512/quant-platform/actions/runs/49459636156)
与 [PR #88](https://github.com/ILRI7512/quant-platform/actions/runs/49459641486)
均成功。新提交的结果以 [PR #17 的 Checks](https://github.com/ILRI7512/quant-platform/pull/17/checks)
为准。下方第一轮记录和第 1–17 节保留历史交付时的版本、行号和验证数据。

| 问题 | 修复及回归验证 |
| --- | --- |
| P1-1 报告根目录重定向 | 从解析后的数据根逐段检查，拒绝指向 `market` 的报告根联接。对真实目录联接验证 Store 的文件哈希、目录集合均未变化。 |
| P1-2 Windows 目录别名 | 拒绝盘符、设备名、尾点和尾空格，检查磁盘上已有目录的大小写。创建目录后和发布前均重新校验。 |
| P1-3 自动检查及辅助数据版本 | 记录实际检查组合及各辅助周期的 generation、manifest SHA 和内容哈希。自动启用 M1 导致检查范围改变时不可比。即使聚合不变，辅助版本变更也会产生新 ID。 |
| P1-4 并发提交 | 解析和哈希共享同一份 manifest 字节。测试在读文件期间对主周期、辅助周期分别导入新一代，确认原快照的代次和 SHA 仍一致。 |
| P1-5 明细截断 | 501 条降到 500 条时，报告保留两侧总数并指出总数发生变化。任一侧截断即返回 `NOT_COMPARABLE` 和 `findings_truncated`，明细差异及质量变化推断为 `null`。 |
| P2-1 目录层级错位 | 报告位于根目录、少一级或多一级均计入无效项，可按 ID 诊断。 |
| P2-2 临时文件越界 | JSON 与临时文件共用遍历逻辑，不进入链接目录，过滤解析到根外的文件。 |
| P2-3 计数一致性 | 摘要与内嵌计数、明细严重度及遗漏数必须一致，重新计算整份文件的哈希也无法掩盖两组计数矛盾。 |

报告封装版本保持 1。新跨周期报告使用第 2 版输入指纹，未执行跨周期检查的报告沿用
第 1 版。旧跨周期报告可以读取并验证，但缺少辅助身份时不能推断数据未变化。
各周期独立取快照。未新增写锁、Store 写入、清理逻辑或跨周期事务。
字段与兼容性规则见 [DATA_SCHEMA.md §3.1.4](DATA_SCHEMA.md#314-persisted-quality-reports-and-comparison-m4-a2-32-implemented)。

### 第二轮本地验证

Windows、Python 3.13.5。全部行情用例使用隔离的合成数据。

| 命令或阶段 | 结果 |
| --- | --- |
| `python -m pytest tests/test_data_quality_reports.py tests/test_data_quality.py -q` | 107 项通过，含 68 项报告测试、39 项质量引擎测试 |
| `python -m pytest tests -q` | 485 项通过，10 项等待本地引擎 |
| Rust 格式、Clippy 和工作区全目标构建 | 均通过 |
| Web 类型检查、lint、构建与单元测试 | 均通过，256 项通过，28 项跳过 |
| `pwsh -NoProfile -File scripts/integration.ps1` | 退出 0。Rust 工作区测试通过，Python 连接真实引擎后 495 项全部通过，Web 传输 277 项通过、7 项跳过。日志淘汰、进程崩溃恢复和鉴权阶段均通过。 |

## 2026-12-15 第一轮审查修复

本次在 `20b673a` 上复现并修复了两项 P1。第 1–17 节中的原始提交、测试计数和
CI 记录保留为首次交付证据。第一轮提交为 `f9e46cd`。

- 比较时逐项核对 `fingerprint.input.quality_options`。变更 `auto_cross` 或
  `cross_timeframes` 会返回 `NOT_COMPARABLE` 和原因 `quality_options_changed`。
  两侧摘要和 `dimensions.quality_options` 展示选项，`change_summary` 标明变化。
  两份报告保留各自的状态，`findings`、`findings_changed` 和
  `quality_result_changed` 为 `null`。
- 解析时拒绝 `NaN`、正负无穷和浮点数溢出。过深的 JSON、文件内非法 ID 和
  无法表示的时间戳也按 `quality_report_invalid` 处理。批量扫描继续校验其他报告。
- 按 ID 读取和扫描共用路径检查，忽略指向报告根目录外的链接。来源、品种或周期
  与目录不符的报告标为无效。同 ID 的两个完整副本仍同时标记为重复。
- 补充真实双进程竞争发布和目录 `fsync` 失败测试。保留 v1 指纹和发布语义，
  断电持久性与报告 ID 可移植性限制见 [D-67、D-68](TECHNICAL_DEBT.md)。
- 在 Windows 上复现了首次并发创建目录时的路径误判。若解析结果与根目录
  不匹配，重新解析一次，并对同一根目录执行包含关系检查。真实 NTFS 目录
  联接指向根外时，写入路径仍被拒绝。

本地验证使用 Windows 和 Python 3.13.5。质量报告专项共 40 项通过，较原版新增
16 项。未启动引擎时，Python 全量 448 项通过，10 项集成测试跳过。另用两组
独立进程对新目录进行 500 和 1,500 轮竞争发布，每轮均有一次写入和一次幂等
采纳，合计 2,000 份 JSON，无临时文件残留。

`pwsh -NoProfile -File scripts/integration.ps1` 退出码为 0。连接真实本地引擎后，
Python 458 项全部通过。Rust 工作区测试、Web 传输、日志淘汰、进程崩溃恢复和
鉴权阶段均通过。CLI 实测同目录混有非有限数值报告时，`list` 返回 0 并标记
无效报告，`show` 读取该报告和 `verify` 批量校验均返回 6。

## 1. 摘要

本轮在已合并的 M4-A2-3.1 只读质量引擎之上，实现独立、不可变的质量报告持久化、
稳定指纹与幂等、历史查询/校验、双报告比较。写入仅发生在
`data/quality-reports/`，不修改 Parquet、manifest、revision、calendar 或
A2-3.1 质量规则。

- 代码：新增 2 个文件（`quality_reports.py` 1272 行、测试 656 行），修改 4 个文件。
- 测试：24 个新测试；全量 Python 432 passed / 10 skipped。
- 集成：`pwsh` 下全部阶段通过（与 CI 同一 shell）。
- 问题：P0=0，P1=0；新增 P2 两项、P3 五项，均登记为技术债。
- CI：代码提交的 push/PR 两套 Run 已启动，报告落盘时仍在运行；结果以 PR Checks 为准。

## 2. 基线与工作树保护

### 2.1 起始状态

- 执行前 `git fetch origin`，`origin/main` 为
  `74a9e11fe810193873b681227319010959027838`（PR #16 合并提交），与任务预期一致。
- 基于该 SHA 创建分支 `m4-a2-3-2-quality-report-persistence`；未回退、未使用旧基线。
- 未修改 `main`，未合并任何 PR。

### 2.2 工作树保护

两份既存未跟踪文档全程保留，未删除、未覆盖、未加入提交：

- `docs/M4_A_TECHNICAL_DESIGN.md`
- `docs/PROJECT_STATUS_AND_ROADMAP.md`

提交时使用显式文件列表，未使用 `git add -A` 或强制重置。集成运行产生的两个日志
（`integration-run.log`、`integration-pwsh.log`）在提交前删除，未进入版本库。

## 3. 目标与范围

实现质量报告持久化、指纹/幂等、历史查询、报告比较，并保持 A2-3.1 只读引擎与
权威 Store 不变。

明确未做：A2-3.3、A2-4、Rust Parquet Writer、实时消费者、Kafka/Redis/PostgreSQL、
MT5 下载、自动修复、自动删除报告、质量规则重设计。所有新代码为 Python，仅依赖
标准库与既有 `quant_runtime` 模块。

## 4. 报告存储格式

### 4.1 目录

```
<data-root>/quality-reports/<source>/<symbol>/<timeframe>/<report_id>.json
```

`QualityReportPaths`（`quality_reports.py:204`）从 Store 身份派生报告路径，
`_safe_component` 与 `_resolve_child` 阻止路径穿越。报告目录与 Parquet Store
并列而非嵌套，`cleanup` 不扫描该目录。

### 4.2 报告字段

`REPORT_SCHEMA_VERSION=1`（`quality_reports.py:33`）。记录至少包含：

- `report_schema_version`、`report_id`、`created_at`、`store`
- `source`、`symbol`、`timeframe`、`requested_range`
- `generation`、`manifest_hash`、`store_content_hash`
- `calendar_version`、`calendar_status`、`calendar_sha256`
- `quality_engine_version`、`quality_status`
- `findings`、`counts`、`fingerprint`、`quality_report`、`report_hash`

`findings` 与内嵌 `quality_report.issues` 必须完全一致；完整质量报告被原样保存，
因此单份 JSON 可独立审计，不依赖重新运行引擎。字段集合与版本约束由
`REPORT_FIELDS` 与 `_validate_record`（`quality_reports.py:422`）校验。

## 5. 指纹、report_id 与幂等

### 5.1 指纹组成

`compute_report_input_fingerprint`（`quality_reports.py:249`）覆盖：

- `input_schema_version`
- `report_schema_version`
- `quality_engine_version`
- Store 身份与 `source/symbol/timeframe`
- `generation`、`manifest_hash`、`store_content_hash`
- `requested_range`
- `calendar{version,status,sha256}`
- 质量选项（跨周期目标、auto-cross）

`compute_report_fingerprint`（`:304`）再绑定质量结果内容哈希：
`quality_content_hash(report)` 对完整质量报告做 canonical JSON SHA256，并排除仅表示
运行时刻的 `generated_at`。`report_id` 是指纹的 SHA256（`:323`），不是时间戳。

`report_hash` 对完整记录去掉自身后计算（`:327`），用于检测意外修改或损坏。

### 5.2 幂等规则

| 场景 | 结果 |
| --- | --- |
| 数据/日历/规则/请求完全相同 | 同一 `report_id`；若已存在且内容一致，`written=false`、`idempotent=true`，原文件字节与 mtime 不变 |
| 同一 `report_id` 但内容不同 | `QUALITY_REPORT_CONFLICT`，拒绝写入，历史保留 |
| generation 变化 | 新指纹，新报告 |
| manifest 内容或 store content hash 变化 | 新指纹，新报告 |
| calendar 版本或状态变化 | 新指纹，新报告 |
| 质量引擎版本变化 | 新指纹，新报告 |
| 报告 schema 版本变化 | 新指纹，新报告 |
| 仅 `created_at`/运行时刻不同 | 不构成新报告 |

即“同状态同规则不重复生产，状态变化必留新记录，历史永不覆盖”。

## 6. 原子发布与故障恢复

`_publish_record`（`quality_reports.py:628`）顺序：

1. 创建报告目录。
2. 在目标目录创建隐藏临时文件 `.<report_id>.<random>.tmp`。
3. 写入 canonical JSON、`fsync` 文件。
4. 回读临时文件并做完整记录校验。
5. 使用 `os.link(temp, target)` 原子发布；目标已存在则不会覆盖。
6. 尝试同步目录，最后清理临时文件。目录 `fsync` 失败不影响 `written=true`，
   断电后目录项可能丢失。

若目标已存在，`_adopt_existing`（`:608`）要求已存在记录的指纹与内容哈希都一致，
否则报冲突。因此并发发布只有一个赢家，其他进程只会幂等采纳或明确失败。

对 `mkstemp`、文件 `fsync` 和 `os.link` 注入失败时，命令返回 `STORE_IO`，
测试确认不留新目标文件或临时文件，已有报告保持可读。进程被强制中断时，
临时文件可能残留，`list` 和 `verify` 会将其列在 `orphaned_temp_files` 中。

## 7. 历史查询与校验

`list_quality_reports`（`quality_reports.py:897`）扫描报告目录，返回：

- `reports`：按 `created_at` 降序、`report_id` 次序稳定排序的摘要。
- `invalid_reports`：无法解析、hash 不符或 id 不匹配的文件。
- `orphaned_temp_files`：遗留临时文件。
- `total`、`limit`、`offset`。

过滤条件：`source`、`symbol`、`timeframe`、请求区间 `requested_from/to`、
创建时间 `created_from/to`、`quality_status`。默认 100 条，上限 1000 条。

`get_quality_report`（`:1001`）按 id 读取并完整校验。
`verify_quality_reports`（`:1028`）支持单份或全量校验；缺失返回
`QUALITY_REPORT_NOT_FOUND`，损坏或重复 id 返回 `QUALITY_REPORT_INVALID`，
验证成功返回真实相对路径。

## 8. 报告比较

`compare_quality_reports`（`quality_reports.py:1156`）先判定可比性。以下任一不同即
返回 `NOT_COMPARABLE`，且 `findings`、`quality_result_changed` 明确为 `null`，
不解释为改善或恶化：

- 报告 schema 版本
- source / symbol / timeframe
- requested range
- quality engine 版本

可比较时输出：

- `dimensions`：generation、manifest hash、store content hash、calendar 版本/状态/
  SHA256、engine、schema、quality status，每项含 base/target/changed。
- `findings.added/resolved/persistent`：以完整 finding 对象的 canonical hash 为身份，
  用多重集计数，避免重复 finding 被吞掉。
- `change_summary`：`data_changed`、`calendar_changed`、
  `quality_engine_changed`、`report_schema_changed`、`quality_status_changed`、
  `findings_changed`、`quality_result_changed`。

因此“数据变化”“日历变化”“规则版本变化”“质量结果真正变化”在输出中分开表达，
不会把版本变化误报为质量改善。

## 9. CLI

`quant-data quality` 扩展为：

```text
quality report --timeframe T [--from ...] [--to ...] [--calendar PATH]
               [--cross-timeframe T ...] [--no-auto-cross] [--rule-version V]
               [--persist]
quality list [--source S] [--symbol S] [--timeframe T]
             [--from ...] [--to ...] [--created-from ...] [--created-to ...]
             [--status ST] [--limit N] [--offset N]
quality show --report-id ID
quality verify [--report-id ID]
quality compare --base ID --target ID
```

- `report` 默认仍只读；只有 `--persist` 写报告。输出含 `ok`、`report_id`、
  `path`、`written`、`idempotent` 与完整 `quality_report`。
- `list/show/verify/compare` 均支持既有的 `--json`、`--root` 约定。
- `verify` 失败返回退出码 6；参数/日历错误沿用 A2-3.1 的 2；报告不存在返回 4。
- 人类可读输出沿用项目现有缩进 JSON 风格（P3 D-58 已登记）。

## 10. 只读边界

新增写入只针对 `quality-reports/`。以下对象在本轮代码中没有任何写入路径：

- Parquet 文件、manifest、revision、generation
- calendar 文件与其状态
- A2-3.1 质量规则与质量引擎输出
- Store 锁、quarantine、audit

测试 `test_persistence_is_read_only_for_store_and_calendar` 在持久化前后采集
Parquet/manifest/revision/calendar 的 SHA256 与目录集合，断言完全一致；报告中不产生
Store 锁、quarantine、audit 或 revision。写入失败也不会触碰 Store。

## 11. 测试

新增 `python/quant_runtime/tests/test_data_quality_reports.py`，24 个测试：

- 写入/读取/结构/字段完整性；`report_id` 与 `report_hash` 重算。
- 相同指纹重复执行幂等，文件字节与 mtime 不变。
- generation、manifest hash、store content hash 变化产生新报告。
- calendar 版本、calendar 状态、engine 版本、schema 版本变化产生新报告。
- 篡改 `report_hash`、损坏 JSON、重复 `report_id`、缺失报告。
- `mkstemp`、写入/fsync、`os.link` 失败：返回 `STORE_IO`，不留目标/临时文件，
  旧报告仍可读。
- 并发发布竞态：只采纳内容一致的既有报告。
- 目标目录身份不匹配：`INVALID_ARGUMENT`，且不产生报告（本轮自检发现并修复）。
- list 的全字段过滤、排序、分页、非法分页参数。
- CLI `persist/show/list/verify/compare` 与退出码。
- compare：同报告、数据变化、findings resolved/added/persistent、calendar 变化、
  engine 与 requested range 的 `NOT_COMPARABLE`。
- 只读快照（Store 与 calendar 的 SHA/目录）。

执行结果：

```text
cd python/quant_runtime
PYTHONPATH="src;tests" python -m pytest tests/test_data_quality_reports.py -q
24 passed in 7.61s

PYTHONPATH="src;tests" python -m pytest -q
432 passed, 10 skipped in 48.55s
```

A2-3.1 基线为 408 passed / 10 skipped；本轮新增 24，A2-2/A2-3.1 无回归。
10 个 skip 来自 `tests/test_integration.py`，需要设置 `QUANT_GRPC_ENDPOINT`
并启动本地引擎。

## 12. 本地工程门禁

- Rust：`cargo fmt --all -- --check && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace`，退出码 0。
- Web：`npm run typecheck && npm run lint && npm run build && npm test`，退出码 0；277 passed / 7 skipped。
- Python：全量 432 passed / 10 skipped。
- 集成：`pwsh -NoProfile -File scripts/integration.ps1`，退出码 0，日志末行
  `== All integration stages passed ==`。阶段包括 Python live（441 passed）、
  Web transports（277 passed / 7 skipped）、journal（2 passed）、crash/recovery、
  auth gate（10 passed、431 deselected）、最终 Web live（24 passed / 2 skipped）。
- 说明：首次用 Windows PowerShell 5.1 运行，auth gate 阶段
  `Get-GrpcStatus` 报空值方法调用；改用与 CI 相同的 `pwsh` 7.6.7 后全阶段通过。
  该差异来自宿主 shell，不是本轮代码路径。

## 13. CI

代码提交 `103998c` 触发的两套 Run（push `49104743844`、PR `49104782958`）
在报告提交 `b8f43ef` 推送时被 concurrency 取消；这是新提交取代旧运行，不是测试失败。

报告提交 `b8f43ef` 的 CI 已完成，全部 success：

- push Run `49104990690`：Rust `151051472468`、Web `151051472724`、Python
  `151051472765`、Linux Rust `151051472747`、End-to-end `151052516322`，
  11:39:56–11:46:28Z，均 success。
- pull_request Run `49104995835`：Python `151051487412`、Rust `151051487661`、
  Web `151051487777`、Linux Rust `151051487782`、End-to-end `151052603873`，
  11:39:58–11:48:15Z，均 success。

本报告更新提交为 docs-only；其 CI 结果见 PR #17 Checks。若尚未完成，不得写成已通过。

## 14. Git 与 PR

- 功能分支：`m4-a2-3-2-quality-report-persistence`
- 代码提交：`103998c991d2ecfb6de4f70d9e7214f35b15327a`
  （`M4-A2-3.2: persist and compare quality reports`，6 files，+2252/−23）
- PR：#17 `https://github.com/ILRI7512/quant-platform/pull/17`
- PR base：`main` @ `74a9e11fe810193873b681227319010959027838`
- 报告提交：`b8f43ef18bdf1975b434eb7d56e9190c7cca92ed`
  （`M4-A2-3.2: add delivery report`，1 file，+315）
- 已验证 PR head：`b8f43ef18bdf1975b434eb7d56e9190c7cca92ed`
- 状态：OPEN，`merged=false`，未自行合并；`main` 未修改。
- 工作树：仅两份既存未跟踪文档保留。

## 15. 技术债

P0=0，P1=0。本轮自检发现“报告记录身份与目标目录不一致仍可能写入”的缺口，已在
提交前修复为 `INVALID_ARGUMENT` 并新增测试，不保留为 P1。

新增 P2：

- **D-61**：`quality list/verify` 每次全量读取并校验报告，无索引；规模大时线性增长。
- **D-63**：报告 schema 严格匹配；未来 v2 升级前需提供旧版本 reader 或迁移层。

新增 P3：

- **D-60**：不可覆盖发布依赖硬链接；FAT/exFAT 等不支持时安全失败但无法持久化。
- **D-62**：报告永久保留，无删除/归档/保留策略。
- **D-64**：finding 无稳定 id，message 措辞变化会表现为 resolved+added。
- **D-65**：`report_hash` 非对抗性，不能证明抵御有写权限者的篡改。
- **D-66**：报告目录不在 Store manifest/备份一致性检查内。

D-49（真实日历）、D-50（分钟完整性）、D-52、D-53、D-54…D-56 原状保留；D-46 仍为
mitigated。

## 16. 风险与回滚

- 报告目录独立于权威 Store，删除 `quality-reports/` 只损失审计历史，不影响行情数据。
- 新代码不参与 Store 读写路径；将 PR 关闭或回退分支即可回到 A2-3.1 行为。
- 无 schema 迁移、无数据回填、无锁格式变化，回滚不需要处理 Store。
- 只读测试已证明持久化不改变 Parquet/manifest/revision/calendar。
- 真实券商日历仍待 operator（D-53）；本轮不把 fixture 当生产验收，也不把
  `UNKNOWN` 质量结论包装成通过。

## 17. 未完成事项与下一步

- 等待 PR #17 的 CI 完成与人工审查；**不自行合并**。
- A2-3.3（真实 operator 日历验收、质量持久化接入 manifest）未开始。
- A2-4 未开始。
- 报告的人类可读格式化、索引/保留策略为后续技术债，不在本轮扩大范围。
