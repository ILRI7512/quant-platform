# M4-A2-3.3 交付报告

2026-12-15　基线为 [PR #17](https://github.com/ILRI7512/quant-platform/pull/17) 合入后的 [1ee7ac9](https://github.com/ILRI7512/quant-platform/commit/1ee7ac9732e09ff8fcf50ef756557471657645f7)。

| 验收对象 | 交付结论 |
| --- | --- |
| [只读工程集成](DATA_SCHEMA.md#315-checking-a-historical-quality-report-against-the-store-m4-a2-33) | 已实现按 ID 核对。工程测试只使用隔离合成 Store 与本地测试引擎 |
| [真实日历](M4-A2-3-3_CALENDAR_ACCEPTANCE.md) | 五个周期均为 `PENDING_OPERATOR`。缺少可核验的实际来源、独立样本及获准窗口 |
| 权威质量摘要 | 未实施回写。未新增或更新任何生产 manifest、质量报告或日历 |

## 使用与解释

```powershell
quant-data status --root $root --timeframe M1 --quality --report-id $id --calendar $calendar --json
quant-data verify --root $root --timeframe M1 --quality --report-id $id --calendar $calendar --json
```

- 两条命令使用报告中的 UTC 区间和原始选项。历史完整性、输入一致性和原质量五态分别展示。`quality verify` 仍仅检查历史。
- `status` 对三个正常状态都返回 0。`verify` 仅对 `MATCH` 返回 0，对 `STALE` 或 `UNVERIFIABLE` 返回 6 并保留完整结果。参数或日历无效返回 2，报告不存在返回 4，损坏、重复、扫描或读取失败返回 6。
- 缺证据时仍展示能确定的差异。双方都明确无日历时可匹配，历史报告使用了文件而本次未提供时证据不足。即使输入一致，原质量也可能是 `UNKNOWN` 或 `INCOMPLETE`。

## 实施与审查

按[任务书](M4-A2-3-3_TASK_BRIEF.md)和[实施计划](superpowers/plans/2026-12-15-m4-a2-3-3.md)分工。新增的 [quality_binding.py](../python/quant_runtime/src/quant_runtime/data/quality_binding.py) 负责逐周期读取同一份 manifest 原始字节、验证已引用的文件、比对历史证据和汇总结果。跨周期组合复用质量引擎的选择函数，按检查顺序保留重复项，同一周期只取一次快照。旧 v1 报告若已执行跨周期检查但缺辅助身份，保留证据不足。

新增主周期、上下文和只读三个测试文件，并扩展日历、质量引擎与 Store CLI 测试。共享报告验证器现在拒绝版本或代次类型冒用、ISO 文字与毫秒时间矛盾的记录。日历读取拒绝重复键、非有限数值、非法时区、畸形时刻和重叠的特殊时段。有效报告的序列化、指纹算法、质量规则版本和容差保持原状。

| 提交前独立审查 | 修复与回归 |
| --- | --- |
| 特殊交易时段可能重叠并误报匹配 | 按当地日期检查同日、前后日及跨午夜有效时段，同时检查 DST 换算后的重叠，允许首尾相接。重复或重叠日历返回 `calendar_invalid` |
| 损坏修订中的数值溢出及历史摘要矛盾 | 转为文件完整性错误，核对历史行数、首尾时间、内容哈希和区间。按引擎格式直接比较 UTC 时间，避免浮点反解析丢失 1 毫秒 |
| 部分证据缺失掩盖已知变化 | 继续比较月文件、修订列表、内容哈希、日历 SHA 及不同组合的共有检查 |
| 自引用、非法周期和深层时区 | 读取 Store 前检查跨周期方向。处理时区异常和跨平台分隔符 |
| 旧命令缩写与只读保护 | 保持 `--r` 的原有含义，同时拦截 CLI 已导入的写入函数和定义模块入口 |

## 首次 CI 后的独立复审与修复

[首版提交](https://github.com/ILRI7512/quant-platform/commit/e7d4f258daf456d70d256d8e374d7f6327040a6b)的[推送检查](https://github.com/ILRI7512/quant-platform/actions/runs/49475442925)与[PR 检查](https://github.com/ILRI7512/quant-platform/actions/runs/49475459658)均通过。独立复审未发现 P0 或 P1，复现了两项 P2 和一项 P3。

- 按生效区间内的时区偏移变化日检查普通周表，套用闭市或替换时段，并检查相邻日的跨午夜会话。纽约 2026-03-08 的合成样本中，02:30 顺延至 03:30，下一段从 03:00 开始时拒绝，恰好 03:30 开始时接受。无关的相邻闭市不再影响结论。另以努克 2026-03-28 的跨日跳时样本验证前日 23:30 收盘延至生效首日 00:30 时的重叠。
- 即使历史记录没有可选 ISO 文字，也验证非空毫秒值能否表示 UTC 时间。对照实际存在的 `coverage.requested_*`，不混用推断区间。
- 两份文件明细缺失时，仍用历史月份序列识别增减。结果保留证据不足和已知差异。

在[第二版提交](https://github.com/ILRI7512/quant-platform/commit/6c11126499cdf2506abb874238984599293fe830)的[推送检查](https://github.com/ILRI7512/quant-platform/actions/runs/49478030505)与[PR 检查](https://github.com/ILRI7512/quant-platform/actions/runs/49478038342)通过后，复审又确认两组 P2 和一项 P3。已补充以下回归。

- 如果会话跨夜后收盘因跳时再次越过午夜，检查实际落入首日的完整 UTC 起止。拒绝起止倒置或重叠。按 UTC 排序后，时段仅改变顺序且仍各自独立时允许加载。
- 对仍存在的月份名称、文件列表和行数等证据分别核对。矛盾时返回报告损坏，避免误报 Store 变化。即使整个历史数据集摘要缺失，非空月份或修订明细仍可证明确有变化，最终状态维持 `UNVERIFIABLE`。

[第三版提交](https://github.com/ILRI7512/quant-platform/commit/a61df384f9e963928b35ed1abfd39c6815bab1de)的[推送检查](https://github.com/ILRI7512/quant-platform/actions/runs/49480355528)与[PR 检查](https://github.com/ILRI7512/quant-platform/actions/runs/49480362461)通过后，独立复审用部分字段缺失的历史报告复现两项 P2。修复后，每个已提交月份最少一行，主代次不得小于任一已知月代次。已知的下限与汇总矛盾时返回 6。主周期代次缺失时保留已执行的跨周期检查，仍可报告辅助变化。证据不全的结果不会升级为匹配。

## 本地验证

以下命令使用当前分支源码。Python 从 `python/quant_runtime` 运行，`PYTHONPATH` 指向该目录下的 `src` 和 `tests`。Rust 和集成脚本从根目录运行，Web 从 `web` 运行。

| 检查 | 结果 |
| --- | --- |
| 日历、质量、历史报告、绑定、Store schema、校验与 CLI 共九个文件 | 372 项通过 |
| `python -m pytest tests -q -rs` | 704 项通过，10 项等待引擎端点，均来自 `test_integration.py` |
| `cargo fmt --all -- --check`、`cargo clippy --workspace --all-targets -- -D warnings`、`cargo build --workspace --all-targets` | 均成功。Windows 构建日志有链接器创建库的输出提示 |
| `npm run typecheck`、`npm run lint`、`npm run build`、`npm test` | 均成功。离线 256 项通过，依赖测试引擎及特定配置的 28 项在集成阶段分组验证 |
| `pwsh -NoProfile -File scripts/integration.ps1` | 退出 0，输出 `All integration stages passed`。Rust 工作区 452 项通过，真实引擎下 Python 714 项通过 |
| Web 实际传输、日志淘汰、崩溃恢复和鉴权 | 开放策略 277 项通过，日志专项 2 项通过，恢复后 21 项通过，强制鉴权 24 项通过。鉴权阶段另跑 Python 集成 10 项通过。各阶段存在重叠，不累加为独立用例数 |

真实 CLI 子进程使用临时合成样本验证 M1、M5、M15、H1、H4 的匹配状态与原质量。M1 缺日历时两个命令分别返回 0 和 6，仅更改 manifest 排版时也分别返回 0 和 6，历史验证依然成功。Windows 独占报告文件或目录时两个命令均返回 6 和 `store_io`。

只读回归核对目录集合、文件 SHA-256 和修改时间，覆盖目录迁移、成功、非匹配、损坏文件及子进程中断。并发测试由合成写者在读取第 1 代时发布第 2 代，本次核对使用第 1 代，后续核对能发现变化。

## 发布边界与回滚

- GitHub Actions 与最新 HEAD 独立复审以对应 PR 的实际记录为准。由人工决定是否合并。
- 单个周期可复核，多个周期没有全局事务。读取及校验有全量扫描成本。目录需受控，报告哈希不提供签名认证。详见[遗留边界](TECHNICAL_DEBT.md#2026-12-15-m4-a2-33-只读核对的适用范围)。
- 复审保留两个基线限制。现有日历引擎枚举前后两天时，完全落在有效期外的跳时时段也可能导致请求返回 `UNKNOWN`，并被归为 `calendar_range_too_large`。极远期 UTC 毫秒格式化也有浮点精度限制，已在 2514 年的合成样本中观察到 1 毫秒差异。本阶段沿用引擎的枚举与时间格式，未修改报告的质量判定规则。
- 要撤回新入口，可回退本次代码提交。没有数据迁移、质量写入或新增报告格式需要回滚。不接入真实 MT5，不启动 A2-4，D-49、D-50、D-53、D-59 均保留。
