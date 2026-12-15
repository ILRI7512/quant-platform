# M4-A2-3.3 真实交易日历验收清单

**当前结论为 `PENDING_OPERATOR`。** 未收到可核验的生产日历、独立边界样本或获准的真实行情窗口。没有连接 MT5，没有读取真实行情。下列五个周期均未验收。软件测试、CI、测试日历中的 `VERIFIED` 和命令退出码均不能代替操作员签认。

对应[任务书第 4 节](M4-A2-3-3_TASK_BRIEF.md#4-真实日历验收单)与[日历契约](DATA_SCHEMA.md#313-trading-calendar-and-read-only-quality-report-m4-a2-31-implemented)。只核对已获准的本地只读数据。不得下载、回填、修复或重写 Store。

## 1. 验收前确认适用范围

- [ ] 记录来源名称、可复查的原始公告或文件引用、适用交易环境及产品。确认适用于 XAUUSDm。`exness-mt5` 是数据标签，不能单独证明来源。
- [ ] 核对原始日历文件 SHA-256、`calendar_schema_version=1`、版本、`retrieved_at`、`source_url` 或 `source_reference`、核验人或角色、核验时间与 `verification_notes`。同版本文件内容变更须重新核对。
- [ ] 核实 IANA 时区、当地生效首尾日期、每周时段、例外交易日与全天闭市表。明确适用期间。对没有规则的期间不外推。
- [ ] 确认授权的本地只读数据范围及明确的 UTC `[from,to)`。只把脱敏引用、汇总和差异写入验收记录，排除终端路径、账户、密钥、原始行情和带私有绝对路径的完整报告。
- [ ] 先从外部依据独立列出预期 UTC 开盘点和休市区间，再运行程序逐项比对。拒绝把测试示例、通用交易时段、由引擎输出反推的预期当作生产证据。

## 2. 边界样本

| 检查项 | 独立证据及判据 | 本次状态 |
| --- | --- | --- |
| 正常交易日、日间停盘 | 标明停盘前最后一根、复市第一根，只计完整落在会话内且周期对齐的 Bar | 待提供 |
| 周末、跨午夜 | 核实会话起始日、次日收盘和跨日休市，按当地日期与 UTC 两种表示核对 | 待提供 |
| 假日与特殊开收盘 | 对照整日闭市、延迟开盘、提前收盘，逐项检查例外时段 | 待提供 |
| DST 切换 | 分别检查春季不存在时刻与秋季重复时刻。软件按整小时向前尝试至多 3 小时、重复时刻取第一次。核实周表和例外覆盖后实际 UTC 时段无重叠，包含跨夜与无相邻假日的情形。若实际规则不同，记录差异并核实显式 UTC 或特殊时段 | 待提供 |
| 区间与身份 | 核对首尾边界、跨有效期、品种错配。日历未覆盖整段时不能据此断言缺口 | 待提供 |
| 早期历史 | 识别类日线前缀，保留 `minute_completeness=UNKNOWN`。高周期聚合只用于对照 | 待提供 |

某类事件确实不适用时，记录不适用的来源依据。数据不足时标明未验收。

## 3. 只读核对流程

在仓库根运行。由获准的操作员提供 `$root`、`$calendar`、`$tf`、`$fromUtc`、`$toUtc`。仅在已有对应的历史报告时提供 `$id`。不使用 `--persist`。

```powershell
$env:PYTHONPATH = (Resolve-Path -LiteralPath 'python/quant_runtime/src').Path
Get-FileHash -LiteralPath $calendar -Algorithm SHA256
python -B -m quant_runtime.data.cli quality report --root $root --source exness-mt5 --symbol XAUUSDm --timeframe $tf --from $fromUtc --to $toUtc --calendar $calendar --json
```

1. 检查 `calendar.verification_status`、`instrument_matches`、`covers_request`，以及 `calendar.file_sha256`、`inputs.calendar_sha256` 与原始 SHA。核实 `checks.calendar_gap.performed`、`definitive`，并比对 `expected_bars`、`observed_bars`、`missing_bars`、`unexpected_bars` 与原始样本。超过展开上限的窗口分段复核。
2. 已有报告时，先核对其身份、请求区间、跨周期选项及原始质量，再校验它与本次快照的关系。没有报告时单列“无历史报告”，不自动创建。以下命令须分别记录输出和退出码。

```powershell
python -B -m quant_runtime.data.cli quality show --root $root --report-id $id --json
python -B -m quant_runtime.data.cli status --root $root --timeframe $tf --quality --report-id $id --calendar $calendar --json
python -B -m quant_runtime.data.cli verify --root $root --timeframe $tf --quality --report-id $id --calendar $calendar --json
```

3. 分开记录日历规则是否符合独立证据、历史输入是否匹配和行情原始五态。`MATCH` 不宣告日历获得生产认证。有效的历史报告仍可能为 `INCOMPLETE`。保留未解释差异和证据缺口。

## 4. 操作员记录

按周期、窗口与事件分别填行。记录版本、SHA、来源引用、预期与实测时刻、数量、差异处置、可选报告 ID 及匹配状态。每项结论只覆盖已核验的范围。

| 周期 | UTC 窗口及事件 | 来源 / 版本 / SHA | 独立预期及实测差异 | 报告 ID / 匹配 / 五态 | 操作员及时间 | 日历验收 |
| --- | --- | --- | --- | --- | --- | --- |
| M1 | 待授权 | 待提供 | 未执行 | 未执行 | 待签认 | PENDING_OPERATOR |
| M5 | 待授权 | 待提供 | 未执行 | 未执行 | 待签认 | PENDING_OPERATOR |
| M15 | 待授权 | 待提供 | 未执行 | 未执行 | 待签认 | PENDING_OPERATOR |
| H1 | 待授权 | 待提供 | 未执行 | 未执行 | 待签认 | PENDING_OPERATOR |
| H4 | 待授权 | 待提供 | 未执行 | 未执行 | 待签认 | PENDING_OPERATOR |

仅在来源、授权和独立样本齐备且差异已说明后签认。规则与独立证据冲突时记录未通过，缺少材料时继续待核验。D-49、D-50、D-53 和 D-59 分别保留各自的解除条件。
