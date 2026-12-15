# M4-A2-3 第一批只读规则对齐与验收补证

2026-12-15 · 第一批本地验收记录 · 已批准按条件发布

基线为 [main@43e65ae](https://github.com/ILRI7512/quant-platform/commit/43e65ae9ff3647b3035ac87b2d18bd60e57ceed0)，本地分支 `m4-a2-3-readonly-alignment`。按[任务书](M4-A2-3_NEXT_TASK_BRIEF.md)第 2 节实施。已接受[阶段验收报告](M4-A2-3_ACCEPTANCE_REPORT.md)中的分期工程结论，采用[方案 A](M4-A2-3_MANIFEST_QUALITY_DECISION_DRAFT.md)并修订[确定性验收口径](M4-A2_TECHNICAL_DECISION.md)。

## 1. 交付范围

| 入口 | 本轮变更 | 使用边界 |
| --- | --- | --- |
| [五周期联合诊断](../python/quant_runtime/src/quant_runtime/data/early_history.py) | 显式核查 M1、M5、M15、H1 和 H4 的首 20 根中的连续 5 根 | 独立诊断，只读，不持久化。单周期质量报告保留原 10 根及 23–25 小时提示 |
| [周期对统计](../python/quant_runtime/src/quant_runtime/data/quality.py) | 按已比较数量计算差异率，零分母返回 `null`。重复周期对复用一次校验及统计，按请求顺序重放结果和问题 | 仍按请求区间精确比较 OHLC。未切换到容差或按月评级 |
| [历史报告](../python/quant_runtime/src/quant_runtime/data/quality_reports.py)和[当前绑定](../python/quant_runtime/src/quant_runtime/data/quality_binding.py) | 记录实际引擎版本，单独保留调用者标签。旧 v1 可查、可验、ID 不变 | 升级后旧报告与当前引擎存在差异，需要继续沿用旧证据时应查看历史。新旧结果不能直接比较 |
| [CLI](../python/quant_runtime/src/quant_runtime/data/cli.py)及[契约](DATA_SCHEMA.md) | 新入口显式要求根目录和五周期授权，补齐错误、退出码及版本说明 | 未增加写入参数、生产访问或派生索引。既有 `quality report --persist` 的发布范围不变 |

## 2. 操作与结果判读

仅对已获准读取五个周期全部已提交月份和修订的数据使用以下入口。`$root` 应是经确认的本地测试根目录。命令不接受 `--persist`。

```powershell
quant-data quality early-history --root $root --all-timeframes --json
```

- 可选 `--from`、`--to` 只标注候选序列是否有实际开盘点落入 UTC `[from,to)`。请带显式时区偏移，精度为整毫秒，允许末尾补零。无法精确表示为毫秒的值在读取前退出 2。采样始终从历史最早处开始。核对每根 Bar 的开盘时间、OHLC 及 tick volume，允许不同日期的数值变化。
- `joint_result=MATCH` 表示同一连续窗口出现五周期类日线证据。时间间隔严格为一天，组内各周期的首根时间跨度不超过一天。只有四个共同点、缺少周期、样本不足或部分命中时保留 `UNKNOWN`。五个周期都有足够样本且均无候选时才给 `NO_MATCH`。三周期共现单列。
- `groups` 表示具体匹配窗口。`fields_match` 在顶层概括五个样本集合中的全部共同开盘点。较早一根不符而随后 5 根相符时，顶层字段可为假，联合仍可命中。`evidence` 逐周期记录原始行数、时间边界、清单和月文件及修订 SHA-256。诊断不输出原始价格。
- `minute_completeness` 始终为 `UNKNOWN`。命令成功退出 0，参数无效退出 2，结构或读取错误退出 6。若两次读取期间清单变化，返回 `store_io`、`retryable=true`，待输入稳定后重查。

### 跨周期统计

| 受控样本 | 已比较 / 不匹配 / 参考不足 | 差异率 | 周期对结果 |
| --- | --- | --- | --- |
| 两根 M5，第一根不一致，第二根参考不足 | 1 / 1 / 1 | 1.0 | UNKNOWN |
| 两根 M5，第一根一致，第二根参考不足 | 1 / 0 / 1 | 0.0 | UNKNOWN |
| 两根 M5，显式 M1 缺失或损坏 | 0 / 0 / 2 | null | UNKNOWN |
| 完整参考，共 100 根，1 根不同 | 100 / 1 / 0 | 0.01 | PASS_WITH_WARNINGS |
| 完整参考，共 100 根，2 根不同 | 100 / 2 / 0 | 0.02 | INCOMPLETE |

上表是周期对结果。整体五态还要考虑日历、覆盖和更高优先级的错误。原先约 `5e-7` 的价格差异仍算不匹配。窗口右端开盘点排除，跨月阈值仍按整个请求区间计算。未修改真实成交量或 spread 语义。

### 报告身份和历史兼容

1. 先校验命令、文件及历史完整性。`quality report` 退出 0 仍可能返回 `INVALID`。普通 `verify` 遇非法清单退出 6，非法价格可退出 4。`verify --quality` 对非法行退出 6。历史 `quality verify --report-id` 遇合法 ID 不存在和文件损坏均退出 6，需查 `invalid[0].code`。绑定入口遇合法 ID 不存在退出 4。
2. 再检查 `quality_binding.state` 和全部原因。`status --quality` 对正常完成的三种结果均退出 0。`verify --quality` 只在 `MATCH` 时退出 0。缺证据优先给 `UNVERIFIABLE`，同时保留已知变化。
3. 再核对原五态、日历及分钟完整性。历史输入 `MATCH` 可以与 `INCOMPLETE` 并存。区间 `PASS` 可以与早期分钟完整性未知并存。生产使用仍需独立证据。

实际引擎标记为 `quality_report.engine_version=a2-3.1.1`。v1 外层 `quality_engine_version` 继续记录 `rule_version` 标签。非空自定义标签不能选择旧算法，空白标签在持久化和只读入口均退出 2。比较时任一标记或标签不同都会产生 `quality_engine_version_changed`。当前绑定对非默认标签仍采取保守判定。

**升级影响**　旧记录没有独立引擎标记。旧 ID 继续有效，当前核对会发现版本变化。重新生成的内容和 ID 会变化，包括未启用跨周期的报告。两份旧记录之间沿用原比较语义。消费端应处理可空差异率。

**混用旧读取器的限制。** 复审用基线代码复现了两种误判。新记录携带旧默认标签 `a2-3.1.0` 时，旧版当前绑定可能误给 `MATCH`。两份报告的标签一致时，即使使用新版标签或自定义标签，旧版也可能误给 `COMPARABLE`。新版能识别引擎变化，分别给出 `STALE` 和 `NOT_COMPARABLE`。凡涉及新报告的跨版本比较或当前绑定，都应使用新版读取器。沿用 v1 文件格式以保留历史可读性，未向旧程序安装保护逻辑。

## 3. 验证与独立复审

Windows、Python 3.13.5、pytest 9.1.1、pyarrow 26.0.1、Rust 与 Cargo 1.97.1、Node.js 24.15.0、npm 11.12.1。最终复跑前后核对了 12 个源码与测试文件的 SHA-256。真实进程指本地 Rust 测试引擎。各阶段有重叠，不累加用例数。

| 最终检查 | 实测结果 |
| --- | --- |
| 质量、Store、CLI 等 14 个文件 | 507 通过。原 372 项加本轮 135 项 |
| Python 全量离线 | 839 通过、10 跳过，全部来自 `test_integration.py` 的 `QUANT_GRPC_ENDPOINT` 条件 |
| Rust | `cargo fmt --all -- --check`、Clippy 全目标警告视为错误、全目标构建通过。工作区 452 通过、0 忽略 |
| Web 离线 | 类型检查、lint、构建通过，测试 256 通过、28 跳过 |
| `pwsh -NoProfile -File scripts/integration.ps1` | 退出 0，`All integration stages passed`。连接引擎后 Python 849 通过，强制鉴权另跑 10 项通过 |
| Web 真实进程 | 开放策略 277 通过、7 跳过，日志专项 2 通过，崩溃恢复 21 通过、5 跳过，强制鉴权 24 通过、2 跳过 |
| 独立 CLI 子进程 | 五周期各 5 根得到 `MATCH`，修改 H4 首根后得到 `UNKNOWN` 和部分命中。重复清单键退出 6，空参数和禁用参数退出 2。文件集合、哈希和修改时间未被诊断改变 |

Web 离线时未设置引擎与推送地址，[真实传输](../web/src/api/live.test.ts#L55) 26 项及[日志专项](../web/src/api/liveJournal.test.ts#L48) 2 项按条件跳过。开放配置跳过 5 项要求鉴权的用例，强制鉴权配置跳过 2 项仅适用于开放策略的用例。日志专项只在 `QUANT_JOURNAL_TEST=1` 的专用配置执行。崩溃恢复阶段只跑开放配置的真实传输套件。

复跑时指向本仓库 `python/quant_runtime/src`，在 `python/quant_runtime` 目录执行 `python -B -m pytest -p no:cacheprovider -q -rs --tb=short tests`。专项为[原九文件](M4-A2-3_ACCEPTANCE_REPORT.md)和以下五个回归文件。

- [联合检测与边界](../python/quant_runtime/tests/test_data_early_history.py) 74 项，[独立 CLI](../python/quant_runtime/tests/test_data_early_history_cli.py) 27 项。
- [跨周期统计](../python/quant_runtime/tests/test_data_quality_ratios.py) 12 项，[引擎与标签](../python/quant_runtime/tests/test_data_quality_engine_version.py) 10 项，[哈希和退出码](../python/quant_runtime/tests/test_data_quality_contract.py) 12 项。

在系统临时目录或构建输出目录中使用隔离的合成 Store 和测试日历。两个时钟下先独立构造记录，确认 `quality_content_hash` 与 `report_id` 相同，文件 `report_hash` 各自可校验且不同。重复发布复用首份记录。由变更前代码实际生成的两份 v1 报告分别使用旧标签和预先指定的新版标签，升级后均可核验，绑定均为 `STALE`，与新报告比较均为 `NOT_COMPARABLE`。旧文件哈希保持不变。

**基线对照。** 不同生成时钟下的内容哈希、幂等复用、目录迁移、现有五态与退出码、约 `5e-7` 的精确比较以及 1% 阈值属于已有行为的回归保护。改前失败的样本包括原五周期正例、部分参考不匹配仍显示 0、无分母仍显示 0，以及同一规则标签无法区分实际引擎。首次周期对专项为 5 失败、6 通过。旧 CLI 对新增入口返回命令未知。初次修复后又按独立复审的反例先复现、再修正。

独立复审及修复涉及以下问题。

| 发现 | 修复和复验 |
| --- | --- |
| 目录联接越过选择范围、普通文件占据目录被当成缺席 | 逐级检查路径类型，拒绝空根、根及下层重解析点、多重硬链接文件和非法祖先。实测越界联接未读取目标清单 |
| 错误输出回显、重复清单键、修订哈希缺失 | 新诊断使用受控消息及周期详情，拒绝顶层和嵌套重复键，补充已校验修订的相对路径与 SHA |
| 多周期交错提交拼出从未共存的证据 | 每个输入只解析和验证一次，采样后复查所有清单的原始字节哈希及缺席状态。检测到变化时不输出联合命中 |
| 参考库缺失时漏计目标、重复选项重复校验 | 先保留已知目标，缺失参考计入不足。每个周期对只算一次，不改变请求次序和重复问题数 |
| 空白规则标签在两个入口退出不同 | 在报告构造前拒绝，两个入口一致返回参数错误 |
| [PR #19](https://github.com/ILRI7512/quant-platform/pull/19) 首轮复审 P2，2004 年样本的时间边界丢失 1 毫秒 | 仅在五周期诊断中用整数换算。独立进程验证从零点开始的 1 毫秒窗口包含首根，从第 1 毫秒开始的窗口排除首根，带偏移的等价输入一致 |
| 首轮复审 P3，修订文件哈希正确但修订键可与内容矛盾 | [共享读取器](../python/quant_runtime/src/quant_runtime/data/store_manifest.py)核对清单数据集、新旧 Bar、完整修订键及整数时间戳。补测四个字段及整条修订来自错误周期，独立进程遇错误键退出 6，未改写数据 |
| 第二轮复审 P2，亚毫秒输入被截断，可能反转区间交集 | 在解析原始输入时拒绝超出整毫秒精度的非零部分，覆盖小数点、逗号、纳秒及合法补零。独立进程分别验证退出 2 和 0 |
| 第二轮复审 P3，重复字段可掩盖矛盾的修订键，兼容字段可能与正式字段不符 | 修订 JSON 和诊断读取的清单共用严格解析。修订键在所有层级不得重复，变更字段名须为非空字符串。兼容副本若存在须与正式字段一致，缺省仍兼容。重新计算文件 SHA 后，诊断和普通 `verify` 均拒绝 9 个异常样本 |

**本地与 PR 前两轮独立复审**　未发现 P0 或 P1。本地复核覆盖了 7,776 组首根偏移组合。PR 首个提交 `d828f4c` 复核了 16,807 组偏移和两代读取器的 6 组对照。第二次提交 `e5c96e0` 另核对 20,000 个整毫秒与时区组合、16 种非法修订输入及 9 组跨版本对照。P2 旧读取器混用风险保留，已补充版本限制与回退方式。P3 任务书行号及旧代码注释已更正。

## 4. 仍保留的边界

- 每个周期独立提交。双遍读取无法识别两次读取之间变更后恢复原字节的情况，也无法保证返回后输入不变化。路径检查与实际打开文件之间仍存在并发替换窗口。仅在受控的目录树使用。
- 本机真实测试了 NTFS 联接、悬空联接和硬链接。创建普通符号链接受到 Windows 权限限制，文件符号链接分支使用模拟元数据测试。测试未宣称跨平台实机覆盖。
- 本轮未连接真实 MT5，未读取生产行情，未修改权威 Store，未交付月摘要或索引。五周期[真实日历](M4-A2-3_CALENDAR_OPERATOR_MATERIALS.md)继续为 `PENDING_OPERATOR`。D-49、D-50、D-53、D-59 均保持开放。
- 第一批未改变价格判据、缺口分类、回测准入或其他第二批业务规则。A2-4 未启动。回退本地改动只涉及代码和文档。旧版程序缺少独立引擎标记校验能力，回退前应将新报告与旧消费者隔离，保留审计文件。

本报告记录本地门禁与独立审查结果。发布还需核对分支与 PR 的 GitHub Actions、最新 HEAD 独立复审及合并后的主线 CI。
