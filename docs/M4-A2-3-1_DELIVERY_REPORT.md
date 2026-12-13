# M4-A2-3.1 交付报告 — 交易日历契约与只读数据质量引擎

M4-A2-3.1 COMPLETED / READY FOR REVIEW

本报告只描述 M4-A2-3.1 的落地范围。质量结论是**只读报告**，不是券商验收；
fixture 测试不是真实 MT5 验收。A2-3.2（质量持久化）、A2-3.3（完整集成）和
A2-4（Rust 互操作）未启动。

---

## 1. 基线 SHA 与工作树

| 项目 | 值 |
| --- | --- |
| 仓库 | `ILRI7512/quant-platform`（本地 `D:/A-lianghua/quant-platform-post-migration-verify`） |
| 基线分支 | `main` |
| 基线 SHA | `d33a31c21d6de5f7c01a2fc93eb70a7af28d31e5`（M4-A2-2 / PR #15 squash merge） |
| 基线 `origin/main` | 同 `d33a31c`；实施期间 main 未前进 |
| 实施分支 | `m4-a2-3-1-calendar-quality-engine` |
| 代码 HEAD | `9651ba16c2417e5743765efab836c5e6f2ce1c67` |
| PR | <https://github.com/ILRI7512/quant-platform/pull/16>（OPEN，未合并） |

基线工作树只有两份既存未跟踪文档，本阶段未修改、未提交：
`docs/M4_A_TECHNICAL_DESIGN.md`、`docs/PROJECT_STATUS_AND_ROADMAP.md`。实施期间
没有回退 main、没有修改 CI 门禁、没有写入 `data/` 权威目录。

## 2. 分支与 PR

- 分支：`m4-a2-3-1-calendar-quality-engine`，基于 `d33a31c`。
- PR #16：目标 `main`，状态 OPEN，未合并，等待人工验收。
- 没有强推 main、没有绕过分支保护、没有第二个 PR。

## 3. Commit 列表

| Commit | 内容 |
| --- | --- |
| `9651ba16c2417e5743765efab836c5e6f2ce1c67` | `Data: add read-only calendar and quality engine (A2-3.1)`：9 文件 +3013/−5 |
| 本报告所在 commit | 仅新增 `docs/M4-A2-3-1_DELIVERY_REPORT.md`（docs-only） |

代码提交中的文件、行数可用 `git show --stat 9651ba1` 复核。

## 4. 变更文件列表

| 文件 | 目的 |
| --- | --- |
| `python/quant_runtime/src/quant_runtime/data/calendar.py` （新增，539 行） | 版本化交易日历 Schema、只读 loader、UTC 预期 Bar 枚举、DST/跨日/节假日/生命周期校验 |
| `python/quant_runtime/src/quant_runtime/data/quality.py` （新增，1388 行） | 只读五态质量报告：Bar 契约、覆盖、月份连续、日历缺口、早期历史、跨周期一致性、审计输入 |
| `python/quant_runtime/src/quant_runtime/data/cli.py` | 新增 `quality report` 子命令；不改变既有命令 |
| `python/quant_runtime/src/quant_runtime/data/errors.py` | 新增 `CALENDAR_INVALID`（退出码 2） |
| `python/quant_runtime/tests/calendar_helpers.py` （新增） | 日历 fixture 与文件写入 helper |
| `python/quant_runtime/tests/test_data_calendar.py` （新增，15 tests） | 周末、跨日、DST、节假日、版本、状态、时区、重叠 session、生命周期 |
| `python/quant_runtime/tests/test_data_quality.py` （新增，30 tests） | 五态、缺口、覆盖、Bar 校验、只读、早期历史、跨周期、CLI |
| `docs/DATA_SCHEMA.md` | 新增 §3.1.3 日历/质量 Schema 与 CLI 契约 |
| `docs/TECHNICAL_DEBT.md` | 更新 D-49/D-50 状态，新增 D-57/D-58/D-59，新增 §16 |

本报告为第十个交付文件。无 Rust、proto、Web、engine-server、CI 配置改动。

## 5. 日历 Schema 与规则来源

日历是独立的、版本化的、operator 提供的 JSON artifact，不内嵌在 Store 中；
代码不附带生产日历。CLI 未指定 `--calendar` 时使用
`unavailable_calendar()`，即 `UNAVAILABLE`。Schema 版本
`calendar_schema_version = 1`，字段：

| 字段 | 说明 |
| --- | --- |
| `source_name` | 来源名称，必填 |
| `source_url` 或 `source_reference` | 可追溯来源；VERIFIED 必填其一 |
| `instrument` | 品种，必须与报告品种一致才参与缺口判定 |
| `timezone` | IANA 时区；session 时钟按该时区本地墙钟解释 |
| `calendar_version` | 日历版本；随 artifact 保存，加载后记录在报告 `calendar` 中 |
| `effective_from` / `effective_to` | 生效日期区间；VERIFIED/PROVISIONAL 必填 |
| `retrieved_at` | 获取时间，VERIFIED 必须是 ISO UTC |
| `verification_status` | `VERIFIED` / `PROVISIONAL` / `PENDING_OPERATOR` / `UNAVAILABLE` |
| `verification_notes` | 验证说明；VERIFIED 必填 |
| `weekly_sessions` | `weekday` 1..7（ISO，周一=1）、本地 `HH:MM` 起止；`end < start` 表示跨日（起止相同会被拒绝），`24:00` 只能作结束 |
| `holidays` | `date` + `closed` + 可选 `note`；非 closed 必须给出当日 `sessions`（可表达提前收盘），closed 不得带 sessions |

规则来源约束：

- 没有真实 Exness XAUUSDm 官方交易时段时，生产状态只能是
  `PENDING_OPERATOR` 或 `UNAVAILABLE`；测试 fixture 的 `VERIFIED` 只证明
  loader/引擎行为，不是券商日历。
- 日历规则不散落在缺口检测里；缺口检测只消费
  `TradingCalendar.expected_opens`。
- 版本化是 artifact 自身的不可变输入，不静默覆盖旧版本；报告记录
  `calendar_version` 与 `calendar_sha256`。
- 时间统一 UTC；session 用 IANA 时区 + `zoneinfo` 转 UTC，不用固定偏移冒充
  DST。春令时不存在的墙钟时间最多向前平移 3 小时，秋令时重复时间取
  `fold=0`，无法表示则拒绝。该策略的限制登记为 D-59。
- 区间统一左闭右开 `[from, to)`；只有完整落在 session 内且按 timeframe 对齐的
  Bar 才计入预期。

## 6. 日历验证状态

| 状态 | 本阶段落点 | 是否可判定确定性缺口 |
| --- | --- | --- |
| `VERIFIED` | 仅测试 fixture（带 source/effective/retrieved/notes） | 是，且在请求区间被日历覆盖时 |
| `PROVISIONAL` | 可加载；测试覆盖 | 否，只输出 suspected gap 警告 |
| `PENDING_OPERATOR` | 可加载，可无 session；测试覆盖 | 否，不把缺规则当无缺口 |
| `UNAVAILABLE` | CLI 默认；测试覆盖 | 否，质量最高 `UNKNOWN`（除非同时有 INVALID/INCOMPLETE 证据） |

真实 Exness XAUUSDm 日历**没有取得**。因此生产结论只能是
`PENDING_OPERATOR`/`UNAVAILABLE` 下的 `UNKNOWN` 或诊断，不能把通用外汇时间表
冒充券商 VERIFIED 日历。D-49 保持 open。

## 7. 五态质量规则

沿用 manifest 既有五态命名，不移除字段；语义别名固定：

| `status` | 语义 | 优先级 | 触发条件 |
| --- | --- | --- | --- |
| `PASS` | `VALID` | 0 | 请求区间内所有已启用检查通过 |
| `PASS_WITH_WARNINGS` | `DEGRADED` | 1 | 仅非致命问题：零成交量、预期外 Bar、PROVISIONAL 疑似缺口、跨周期 volume/spread 差异、早期历史标注 |
| `UNKNOWN` | `UNKNOWN` | 2 | 缺日历/日历不覆盖/日历状态不足，或跨周期无法比较；不能当 VALID |
| `INCOMPLETE` | `INCOMPLETE` | 3 | 请求区间未被数据覆盖、月份缺口、VERIFIED 日历下的确定缺口、跨周期 OHLC 差异 >1% |
| `INVALID` | `INVALID` | 4 | Store 完整性失败、Bar 违约、Parquet/manifest/revision 校验失败 |

固定优先级 `INVALID > INCOMPLETE > UNKNOWN > PASS_WITH_WARNINGS > PASS`，由
`STATUS_PRIORITY` 与 `_max_status` 实现，测试覆盖。缺失日历不会把 `PASS`
留下；仅有单根 Bar 不会让整个区间变 `PASS`；未回填历史按
`INCOMPLETE` 处理，不报 `INVALID`。

## 8. 缺口检测规则

| 场景 | 行为 |
| --- | --- |
| 正常休市（周末/节假日） | 日历不产生预期 Bar，不算缺口 |
| 交易时段内缺 Bar | 仅覆盖区间的 `VERIFIED` 日历下输出每段 `calendar_gap` error，状态 `INCOMPLETE`；`PROVISIONAL` 只 warning |
| 历史尚未回填 | 请求起点早于数据集首根，或晚于末根 close，`coverage.complete=false`，状态 `INCOMPLETE` |
| MT5 未提供数据 | 引擎无法区分“从未写入”和“写入后缺失”；有 VERIFIED 日历且落在 session 内即按缺口报，否则只能靠 coverage/诊断，不能猜 |
| 时间戳异常 / 未对齐 | Bar 契约失败，`INVALID` |
| 重复 Bar / 同键冲突 | 重复 key 为 Bar 契约错误；同键不同内容由 Store 的 revision/import 拒绝，质量报告读当前权威内容 |
| 内容 revision | revision 文件是审计历史，不是质量问题；报告记录 revision SHA，当前 Bar 以 manifest 为准 |
| 不完整检测区间 | 明确 `coverage.complete=false` + reason，不静默当完整 |

禁止自动生成/填充/删除/修复 Bar，禁止修改 manifest。预期枚举上限
5,000,000 根，超出转 `UNKNOWN`（D-57）；每段缺口最多 1,000 段，issues 最多
500 条，截断计数保留。

## 9. 跨周期一致性规则

- 参考周期必须是更低周期；`M1` 只能作 reference，不能作 target。
- 请求 M1 时，显式 `--cross-timeframe` 目标必须是更高周期；请求高周期时，
  显式目标是更低周期 reference；高周期无显式列表且存在 M1 manifest 时，
  自动以 M1 为 reference。
- 按 target 周期分组参考 Bar，比较时间边界、OHLC、Bar 数、volume 和 spread；
  target 原生数据与低周期聚合结果逐项比较。
- 参考缺失、不可读或不完整：`UNKNOWN` + `insufficient`，**绝不**强行 PASS；
  M1 缺失 1 根即不把比较解释为一致。
- OHLC 差异比例 ≤1% 记 `PASS_WITH_WARNINGS`，>1% 记 `INCOMPLETE`；
  volume/spread 差异只记 warning（口径差异，不作为硬失败）。
- M1 聚合只用于一致性验证，**不写入**任何高周期权威数据；不实现重采样写路径。

## 10. CLI 使用方法

```
quant-data quality report --timeframe M1 --from 2026-01-01T00:00:00Z --to 2026-01-02T00:00:00Z
quant-data quality report --timeframe M1 --calendar calendars/XAUUSDm.json --json
quant-data quality report --timeframe H1 --cross-timeframe M1
quant-data quality report --timeframe M1 --no-auto-cross --rule-version a2-3.1.0
```

通用参数沿用 A1/A2：`--json`、`--root`、`--terminal`、`--timeout`；另支持
`--source`、`--symbol`。默认无日历（`UNAVAILABLE`）。退出码：0 表示报告已
生成（质量状态在 payload 中，不用退出码承载 PASS/FAIL）；2 表示参数错误或
日历无效（`calendar_invalid`）；3/4/5 沿用 A1 的 MT5/数据/超时语义。人类可读
输出目前与 JSON 模式一样是缩进 JSON（D-58）。

## 11. 只读保证的测试证据

`test_quality_report_does_not_write_or_lock` 在执行前后对权威目录做文件 SHA
映射与目录集合快照，断言：

- `manifest.json`、所有月 Parquet、所有 revision 文件 SHA 不变；
- staging 文件 SHA 不变；
- 不创建 generation、`quarantine/`、`audit/`、cleanup/recovery 记录；
- 不创建或持有 `.write.lock`；
- 报告 `read_only=true`，`inputs` 记录 manifest/month/revision/calendar SHA。

CLI 测试 `test_quality_cli_is_read_only_and_reports_unknown_without_calendar`
与 `test_quality_cli_accepts_a_verified_calendar_and_stays_read_only` 通过
subprocess 复核同样边界。实现不调用 lock/cleanup/recover/import 写路径，也不
写入临时文件到权威目录。

## 12. 测试结果

| 范围 | 结果 |
| --- | --- |
| 日历测试 `test_data_calendar.py` | 15 passed |
| 质量测试 `test_data_quality.py` | 30 passed（含参数化） |
| 定向合计 | 45 passed in 4.38s |
| 全量 Python | **408 passed, 10 skipped in 39.27s** |
| 基线对比 | A2-2 为 363 passed / 10 skipped；新增 45，无回归 |

执行环境：Python 3.13.5、pyarrow 26.0.1、tzdata 2025.3、Windows；
`PYTHONPATH="src;tests"`。10 个 skip 为既有“无 MT5 终端”用例。测试使用真实
文件结构与确定性 fixture；**不是**真实 MT5 券商验收。

## 13. CI 全部 Job 结果

CI 以 PR #16 与分支 push 为准，代码提交 `9651ba1`：

| Run | Event | 结果 | 链接 |
| --- | --- | --- | --- |
| `49086237224` | pull_request | success（2026-12-13T08:24:15Z） | <https://github.com/ILRI7512/quant-platform/actions/runs/49086237224> |
| `49086184206` | push | success（2026-12-13T08:25:13Z） | <https://github.com/ILRI7512/quant-platform/actions/runs/49086184206> |

PR Run 的 5 个 Job（全部 success）：

| Job ID | Job | 开始 (UTC) | 完成 (UTC) |
| --- | --- | --- | --- |
| `150992204534` | Linux Rust | 08:17:23 | 08:18:20 |
| `150992204854` | Rust | 08:17:23 | 08:19:39 |
| `150992204860` | Python | 08:17:23 | 08:20:14 |
| `150992204868` | Web | 08:17:23 | 08:18:19 |
| `150993013229` | End-to-end (real processes) | 08:20:16 | 08:24:14 |

push Run 的 5 个 Job 同样全部 success：Web `150992041669`、Linux Rust
`150992041853`、Python `150992041906`、Rust `150992041969`、End-to-end
`150993129236`。两套 Run 均无可疑跳过；本报告所在 docs-only commit 由同一
四类必需检查覆盖。

## 14. 真实 MT5 是否执行

**没有执行真实 MT5 端到端验收。** 本阶段未调用账户、订单、持仓或交易 API；
历史读取也未被当作验收。此前 A2-2 记录本机终端
`initialize` 返回 `last_error=-6: Terminal: Authorization failed`，D-53 保持
open（待 operator）。本报告所有“通过”均为 fixture/单元/集成测试结论，不能
表述为券商验收。

## 15. 未关闭技术债

| ID | 状态 | 与本阶段关系 |
| --- | --- | --- |
| D-46 | open（mitigated） | 跨文件提交仍非 ACID；A2-2 已有显式 recover，本阶段只读不改变 |
| D-49 | open | 已实现可审计日历契约与引擎；真实 Exness 日历仍待 operator |
| D-50 | open | 报告持续标注 `early_history_daily_like` / `minute_completeness=UNKNOWN`，未证明分钟完整 |
| D-52 | open | 质量/update 仍全量回读 Store，历史很长时内存线性增长 |
| D-53 | open（待 operator） | 真实 MT5 验收未执行 |
| D-54 / D-55 / D-56 | open | quarantine/audit 保留与审计事务性；本阶段未改 |
| D-57 | **新增 open** | 报告硬上限（预期 5,000,000 根、issues 500、gaps 1,000）导致超长区间截断 |
| D-58 | **新增 open** | 人类可读输出仍为缩进 JSON，无独立文本摘要 |
| D-59 | **新增 open** | DST 春令时不存在墙钟最多前移 3 小时、秋令时 fold=0；真实 venue 规则待验证 |

本阶段没有为了关闭债务扩大实现范围；D-49/D-50 仍 open 是如实状态。

## 16. P0/P1/P2/P3 问题清单

- **P0 = 0**：未发现数据丢失、错误推进质量状态、把缺口静默跨越、越权写入权威
  数据或 read-only 违约。
- **P1 = 0**：未发现必须在本阶段修复的正确性/安全性缺陷。
- **P2 = 0 新增**；既存 P2 保留：D-46（mitigated）、D-49、D-50、D-52、D-53。
- **P3 = 3 新增**：D-57、D-58、D-59；既存 P3 保留：D-54、D-55、D-56。

已知限制（均非阻断）：真实日历缺失使生产质量最高只能到 `UNKNOWN` 或诊断；
MT5 是否提供数据无法由本引擎区分；跨周期 volume/spread 口径差异只告警；报告
在超长区间会截断。

## 17. 后续 A2-3.2 的必要输入

1. operator 提供的真实 Exness XAUUSDm 日历（含来源、版本、生效区间、验证
   说明），或明确维持 `PENDING_OPERATOR` 并以 `UNKNOWN` 交付。
2. 决定质量状态是否持久化进 manifest（A2-3.2 范围）、写入时机与回滚语义；
   在此之前不得把只读报告冒充已提交质量结论。
3. 真实 MT5 验收窗口（D-53）与 operator 授权。
4. D-52 的流式校验方案；D-57 的报告分页/分片；D-59 的 DST 真实规则验证。
5. 确认 A2-3.1 的只读边界和 M1“仅验证不写入”约束在 A2-3.2 继续成立。

---

**最终状态：M4-A2-3.1 COMPLETED / READY FOR REVIEW。** PR #16 保持 OPEN，
等待人工验收；未开始 A2-3.2、A2-3.3 或 A2-4。
