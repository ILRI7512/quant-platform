# M4-A2-3.3 开发任务书 · 报告与当前 Store 核对、真实交易日历验收

**状态**　2026-12-15 已批准实施。工程证据见[交付报告](M4-A2-3-3_DELIVERY_REPORT.md)，真实日历证据见[操作员验收清单](M4-A2-3-3_CALENDAR_ACCEPTANCE.md)。

**基线**　[PR #17](https://github.com/ILRI7512/quant-platform/pull/17) 合入 `main` 的 [`1ee7ac9`](https://github.com/ILRI7512/quant-platform/commit/1ee7ac9732e09ff8fcf50ef756557471657645f7)。[合并后 CI #95](https://github.com/ILRI7512/quant-platform/actions/runs/49470156530) 5/5 通过。新开发从核实后的 `origin/main` 开始，保留 PR #17 原分支及两份既有本地文档。

## 1. 本阶段需要回答的三个问题

| 问题 | 证据 | 可交付的结论 |
| --- | --- | --- |
| 这份历史报告完整吗？ | 现有 `quality verify`、报告哈希、指纹、目录身份、计数 | 历史文件有效或无效 |
| 它仍对应本次读取的 Store、辅助周期和日历吗？ | 本期拟新增的只读核对，按明确的报告 ID 读取当前输入 | 匹配、已变化或证据不足，限定到报告记录的区间和选项 |
| 该日历可以用于真实 Exness XAUUSDm 验收吗？ | 操作员核验的来源、规则版本、生效区间和独立边界样本 | 人工验收通过、未通过或待操作员提供材料 |

即使三项均通过，报告的原始质量仍可能是 `INCOMPLETE`。任何一项都不能替代另外两项。报告完整性不证明签名或对抗性防篡改。

## 2. 本轮建议与尚未决定的写入语义

[上轮交付报告 §17](M4-A2-3-2_DELIVERY_REPORT.md#17-未完成事项与下一步) 要求真实日历验收及质量报告接入 manifest。[早期 A2 决策](M4-A2_TECHNICAL_DECISION.md#a2-3-数据质量连续性与多周期) 还列有月级摘要、`status` 和 `verify --quality`。建议先实现下表前两项，第三项单列写入决策。

| 工作项 | 建议范围 | 完成依据 |
| --- | --- | --- |
| 工程集成 | 由已持久化报告反查当前 manifest，提供按 ID 的只读状态与严格校验 | 第 3 节状态矩阵、回归测试、只读快照和独立复审 |
| 真实日历 | 制定并执行第 4 节的验收程序。材料不足时可交付程序和待验收清单 | 独立记录操作员证据状态，不随工程 CI 自动通过 |
| 权威月摘要及回写 | 本方案不写入顶层 `quality_status`、`months[].quality` 或 `report_id` | 若选择落盘，另行评审写入协议。只读集成完成时这项仍未实施 |

**选择只读核对的原因**　[manifest 解析器](../python/quant_runtime/src/quant_runtime/data/store_manifest.py#L495) 从月条目推导 generation，顶层质量别名重建为 `UNKNOWN`。[现有指纹](../python/quant_runtime/src/quant_runtime/data/quality_reports.py#L383) 包含原始 manifest SHA-256。基线实验在隔离临时目录生成 5 根合成 M1 和一份测试日历报告，重放指纹一致。仅在内存副本把顶层字段改为 `PASS` 后，重新解析仍为 `UNKNOWN`，generation 和内容哈希不变，原始字节哈希已经不同。向被哈希的 manifest 写入本报告 ID 也会让报告立即失配。

**若后续选择回写**，须先决定质量依据绑定哪一代不可变数据，怎样切断报告 ID 与 manifest 哈希的循环依赖，如何证明区间完整覆盖某一月，以及导入换代、并发、崩溃恢复、旧读者和回滚如何处理。跨月或局部报告不能直接覆盖整月结论。本任务书保留这项决策，未授权写入。

## 3. 只读接口

以下两条接口由本阶段提供。参数示例以 PowerShell 变量表示，`$root`、`$id`、`$calendar` 由调用方显式提供。

```powershell
quant-data status --root $root --timeframe M1 --quality --report-id $id --calendar $calendar --json
quant-data verify --root $root --timeframe M1 --quality --report-id $id --calendar $calendar --json
```

- `--quality` 模式同时要求 `--timeframe` 和 `--report-id`，沿用 `--source`、`--symbol` 默认值。禁止与 `--file`、`--month` 混用。使用报告内的原始区间和选项，不按时间挑“最新”报告，也不从报告里的路径读取文件。
- 该模式返回专用 JSON，包含 `ok`、`report_id`、`report_valid`、`reported_quality_status`、`requested_range`、`quality_binding`。后者包含 `state`、稳定顺序的 `reasons`、`recorded`、`observed` 两组证据。原始五态与匹配状态分别展示，不产生“当前全库已通过”字段。
- `MATCH` 只说明输入一致。主周期核对来源、品种、周期、generation、manifest_revision、原始 SHA、内容哈希、月文件和 revision 证据。重新验证引用的文件，不能只看 generation。辅助周期按实际检查顺序和重复次数核对各自快照。每个周期独立读取，结果对应本次捕获的快照，不承诺跨周期原子性。
- 比较日历原始 SHA、状态、版本、品种及有效期，校验当前规则版本。无日历的历史报告和当前输入都明确为 `UNAVAILABLE` 时可确认“同样没有日历”，原始质量不得升级。报告曾用文件但当前未提供时，返回证据不足。只因目录迁移不推断数据变化，不用重新生成的报告 ID 作为唯一依据。
- 不带新选项的 `status`、`verify` 及 `quality report/list/show/verify/compare` 保持现有格式和退出码。原有 `quality report --persist` 仍是独立报告发布入口。新接口不得创建目录、临时文件、锁或报告。

| 场景 | 预期结果 | status 退出码 | verify 退出码 |
| --- | --- | ---: | ---: |
| 完整、可核验且证据一致，包括原结论为 UNKNOWN 或 INCOMPLETE | `MATCH` | 0 | 0 |
| 已知主数据、辅助快照、有效检查组合、日历或规则版本变化 | `STALE`，列出差异 | 0 | 6 |
| 缺主数据、空库、旧跨周期 v1 缺少辅助身份、缺少所需日历或其他证据不完整 | `UNVERIFIABLE`，列出缺失项 | 0 | 6 |
| 参数错误、调用者指定的身份与报告不符、显式日历不可读或格式错误 | 结构化错误 | 2 | 2 |
| ID 合法但报告不存在 | `quality_report_not_found` | 4 | 4 |
| 报告损坏、重复、扫描不完整、manifest 身份错误、Store 文件损坏或读取失败 | 沿用现有错误分类，禁止输出匹配 | 6 | 6 |

先处理错误，再处理证据不足，最后判断已知变化。已知差异与缺失原因都需要保留。正常返回时 `ok` 反映所请求的命令是否成功，严格校验遇到非匹配时仍返回完整核对结果。历史 v1 报告缺少的证据不得从现有 Store 倒填。

## 4. 真实日历验收单

**起始状态为 `PENDING_OPERATOR`。** 仓库没有随代码交付的生产日历。示例中的 `example.invalid`、测试辅助函数生成的 `test-fixture` 和 JSON 自报的 `VERIFIED` 均不能证明来源真实。`exness-mt5` 是数据来源标签。D-49、D-50、D-53、D-59 分开跟踪。

| 操作员提供或核验 | 归档内容 | 拒绝或待补情形 |
| --- | --- | --- |
| 实际来源与适用范围 | 可复核的 `source_url` 或 `source_reference`、`source_name`、产品及适用交易环境、取得时间和核验说明 | 无来源、通用时段表、品种或适用范围不符 |
| 原始日历文件 | schema v1、XAUUSDm、版本、IANA 时区、生效首尾日期、周交易时段、假日和特殊时段、原始文件 SHA-256 | 缺少必填字段、超出有效期、同版本内容变化未说明 |
| 独立对照样本 | 来源所示的当地开收盘与对应 UTC 预期，覆盖正常日、周末、日间停盘、跨午夜、节假日、提前收盘和适用的 DST 切换 | 只拿引擎自己的输出作预期。确不适用的边界须说明依据 |
| 授权范围与记录 | 经许可的只读数据根、明确 UTC 半开区间、周期、核验人员或角色、时间、结论、差异与证据引用 | 没有获准窗口时不访问真实数据。仓库不记录账户、凭据、终端路径或原始行情 |

**执行方法**　有获准的本地数据及日历后，可用以下已有命令逐周期核对。此处只给出执行方法，本轮未执行真实环境验收。

```powershell
quant-data quality report --root $root --source exness-mt5 --symbol XAUUSDm --timeframe $tf --from $fromUtc --to $toUtc --calendar $calendar --json
```

1. 按 M1、M5、M15、H1、H4 分别记录已覆盖窗口和缺项。使用显式 UTC `[from,to)`，按当地日期核实有效期，并用独立样本检查完整对齐的 Bar。没有样本的周期标为未验收。
2. 对照 `calendar.file_sha256`、`inputs.calendar_sha256` 和原始文件 SHA。检查 `instrument_matches`、`covers_request`、`checks.calendar_gap.performed` 与 `definitive`。核实 `expected_bars`、`missing_bars`、`unexpected_bars` 及差异原因。退出码 0 只说明生成了报告。
3. 分开记录“规则与操作员证据一致”和“行情有无缺口”。缺失权威日历时保留 `UNKNOWN` 或已有的 `INCOMPLETE/INVALID`。早期类日线数据的分钟完整性仍为 `UNKNOWN`。真实 MT5 下载、增量写入、全量回填及 Rust 互操作留在独立验收范围。

**逐窗口记录模板**　每个周期和边界各填一行。缺失材料如实保留。仅在来源已核实、声明范围的样本齐全且差异已解释后，才记录该范围通过。

| 周期与 UTC 区间 | 事件及独立预期 | 日历版本、SHA 与来源引用 | 实测及差异 | 操作员、时间与结论 |
| --- | --- | --- | --- | --- |
| 待授权 | 待提供 | 待提供 | 未运行 | PENDING_OPERATOR |

## 5. 工程交付与停止条件

- 按[分步实施计划](superpowers/plans/2026-12-15-m4-a2-3-3.md)先做隔离合成测试。合成样本可以验证逻辑，不能关闭真实日历验收。
- 成功、失败、并发提交和异常退出均核对权威 Store、staging、历史报告、日历的目录集合与文件哈希。并发测试中的受控写入只来自独立测试写者。引入隐式写入、误判匹配、伪造生产验收或修改既有报告均阻断交付。
- 交付报告分别记录工程测试、真实日历证据、权威回写决策和遗留问题。若仅工程通过，明确为“只读集成已通过，真实日历待验收，权威回写未实施”。
- 在独立分支完成本地门禁、真实进程集成和独立审查修复后创建新 PR。等待 GitHub Actions 全部结束，再对最新 HEAD 独立复审，保留人工合并。范围不含生产日历发布、MT5 操作或 A2-4。
