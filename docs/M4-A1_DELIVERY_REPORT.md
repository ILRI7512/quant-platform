# M4-A1 交付报告：XAUUSDm 只读行情适配器与 NDJSON staging

- 日期：2026-12-13（Asia/Shanghai）
- 定点修复：M4-A1-FIX，代码提交 47cbbe46058c5154081c37d61a09429878bf546d（父提交 072b3348836b61b837478055651ce769a9e91496）
- 定点修复：M4-A1-FIX-02，代码提交 62a656fd5ea28d80959f127c5c37fb239456666b（父提交 4fa76539e4f2cdb518bb69a40727ab25b41f7420）
- 定点修复：M4-A1-D08（历史边界），代码提交 54ef479224414aafebf77f2505bc9ffee946934c（父提交 2a1cab32a4bd05156b0649a9b7bca2018a25ab2f）
- 仓库：ILRI7512/quant-platform（public）
- 任务书：m14573（M4-A1）、m15499（M4-A1-FIX-02）、m15637（M4-A1-D08）
- 分支：m4-a1-xauusdm-readonly
- A1 初始代码提交：bf944c1610d991695f1b8aedb0361eed3787f0f9
- FIX-02 代码提交：62a656fd5ea28d80959f127c5c37fb239456666b
- FIX-02 报告 HEAD：74f9fe266df4fb4f876bbe20446b140789aaa305（随后仅修正本页表头，最终 HEAD 见交付答复）
- D08 报告 HEAD：本页提交（本轮报告提交，最终 HEAD 与 CI 见交付答复）
- PR：https://github.com/ILRI7512/quant-platform/pull/13（open，未合并）
- 最终结论：M4-A1-D08 定点修复 **READY FOR FINAL REVIEW**；PR #13 保持 open，等待最终人工审查。P0=0，P1=0（A1-D08 已关闭），P2=6（含新登记 A1-D09），P3=1（A1-D07）。
- 券商来源：`BROKER_PROVENANCE=UNVERIFIED`，`MT5_TERMINAL_SMOKE=PASS`。本轮修复后真实 `ranges` 退出 0，五个周期均返回经日期窗口独立验证的 `oldest_status=known`；`company=MetaQuotes Ltd.` 是终端厂商，不是 Exness 身份验证。

> 本报告只陈述已执行、可复核的证据。fixture 结果与真实终端结果分开记录；真实终端只完成只读 smoke，不宣称完成 Exness 交易时段、夏令时或一周真实数据验收。

## 1. 实际实施基线

| 项目 | 值 |
| --- | --- |
| 授权基线 | fab952aec702c9a2dc24937634019de4bd83274b |
| 实际分支起点 | fab952aec702c9a2dc24937634019de4bd83274b |
| 远端 main 实施时 | fab952aec702c9a2dc24937634019de4bd83274b |
| 远端 main 是否前进 | 否 |
| 默认分支 | main |
| main 保护 | 未修改；PR 必需，四个必需检查 |

PR 的 base.sha 由 GitHub API 返回 fab952aec702c9a2dc24937634019de4bd83274b，说明本次实施没有覆盖他人提交。

## 2. 分支、提交和 PR

| 项目 | 值 |
| --- | --- |
| 实施分支 | m4-a1-xauusdm-readonly |
| 代码提交 | bf944c1610d991695f1b8aedb0361eed3787f0f9 |
| 代码提交父提交 | fab952aec702c9a2dc24937634019de4bd83274b |
| 代码提交作者/提交者 | ILRI <241310704+ILRI7512@users.noreply.github.com> |
| PR | #13，id 5793720873 |
| PR 状态 | open，merged=false，mergeable_state=clean |
| 变更规模 | A1 基线 22 files，+3770，-0；FIX 增量 9 files，+558，-46 |
| FIX 代码提交 | 47cbbe46058c5154081c37d61a09429878bf546d（父 072b3348836b61b837478055651ce769a9e91496） |
| 合并 | 未执行，未修改 main |

PR 标题：M4-A1: read-only XAUUSDm market-data adapter and NDJSON staging。

## 3. 修改文件列表

全部路径在允许范围内（python/quant_runtime/ 与其 tests/fixtures）。没有修改 Rust、Cargo、proto、engine-server、gRPC、GitHub Actions、Ruleset 或 Git 历史。

| 文件 | 行数 | 目的 |
| --- | ---: | --- |
| python/quant_runtime/pyproject.toml | +4 | 增加 mt5 optional extra 与 quant-data 入口 |
| python/quant_runtime/src/quant_runtime/broker/__init__.py | +1 | 暴露 broker 子包 |
| python/quant_runtime/src/quant_runtime/broker/mt5.py | 492 | 只读 MT5 父/子协议、allowlist、env 清理 |
| python/quant_runtime/src/quant_runtime/data/__init__.py | +7 | 暴露 data 子包 |
| python/quant_runtime/src/quant_runtime/data/errors.py | 91 | 稳定错误码与退出码 |
| python/quant_runtime/src/quant_runtime/data/timeframes.py | 78 | 五周期、UTC 对齐、close_time |
| python/quant_runtime/src/quant_runtime/data/contract.py | 455 | schema_version=1 Bar、校验、去重、revision、逻辑哈希 |
| python/quant_runtime/src/quant_runtime/data/proc.py | 358 | 一次性子进程、硬超时、进程树回收、有界输出 |
| python/quant_runtime/src/quant_runtime/data/staging.py | 287 | 原子 NDJSON staging、完整性校验、Git 安全检查 |
| python/quant_runtime/src/quant_runtime/data/backfill.py | 180 | 有界分页、重叠去重、空结果分类 |
| python/quant_runtime/src/quant_runtime/data/cli.py | 252 | quant-data doctor/ranges/backfill/update |
| python/quant_runtime/tests/test_data_contract.py | 271 | Bar 契约、时间、校验、哈希、merge |
| python/quant_runtime/tests/test_data_mt5_adapter.py | 222 | 适配器、allowlist、子进程失败 |
| python/quant_runtime/tests/test_data_pagination.py | 175 | 分页、重叠、无进展、空结果分类 |
| python/quant_runtime/tests/test_data_proc.py | 98 | 真实子进程、超时、孙进程、有界流 |
| python/quant_runtime/tests/test_data_staging.py | 184 | 完整/不完整 staging、幂等、Git 安全 |
| python/quant_runtime/tests/test_data_weekend.py | 165 | 周末、跨周、周一开盘、空与故障 |
| python/quant_runtime/tests/test_data_cli.py | 235 | CLI 只读、退出码、真实 staging 写盘 |
| python/quant_runtime/tests/fixtures/fake_mt5/MetaTrader5.py | 159 | 无终端 fixture，记录调用边界 |
| python/quant_runtime/tests/fixtures/mt5_unavailable/MetaTrader5.py | +1 | 未安装 optional extra |
| python/quant_runtime/tests/fixtures/mt5_crash/MetaTrader5.py | +3 | 子进程非零/崩溃路径 |
| python/quant_runtime/tests/fixtures/proc_fixture.py | 52 | 真实退出、超时、树、无界输出 |

## 4. 新增依赖及其 optional 状态

- 唯一新增依赖声明：mt5 extra，MetaTrader5==5.0.6231。
- 该依赖是 optional extra，不属于基础 dependencies；不安装时包可导入，fixture 测试可运行。
- 未新增 pyarrow、SQLite、DuckDB、NATS、Redis、Kafka、ZeroMQ；未修改 Rust 依赖。
- 本机已安装 5.0.6231（PyPI 当前版本），并用该版本重新完成真实 doctor/ranges/H1 backfill。
- CI 的 Python Job 使用 pip install -e ".[test]"，不安装 mt5 extra，因此 CI 证明的是无 MetaTrader5 路径。

## 5. Bar 数据契约实现

实现位置：python/quant_runtime/src/quant_runtime/data/contract.py。

固定字段顺序（dataclass 与 staging JSON 相同）：

    schema_version, source, symbol, timeframe, timestamp, close_time, open, high, low, close, tick_volume, real_volume, spread_points, synthetic, ingest_time

| 约定 | 实现 |
| --- | --- |
| schema_version | 固定 1，其他值 SCHEMA_MISMATCH |
| source | 固定 exness-mt5 |
| symbol | 固定 XAUUSDm，其他 symbol 拒绝 |
| timestamp | int UTC epoch milliseconds，bar open |
| close_time | timestamp + timeframe 时长，逐 Bar 校验 |
| 价格 | float64，有限且大于 0 |
| 成交量 | int64，tick_volume 与 real_volume 均非负 |
| spread_points | nullable int，非负 |
| synthetic | bool，MT5 直读为 false |
| ingest_time | int UTC ms，不进入逻辑哈希 |
| 排序 | 按 timestamp 升序，严格唯一 |
| OHLC 关系 | high 不低于 open/close/low；low 不高于 open/close |
| 非法值 | 抛 INVALID_BAR 或 SCHEMA_MISMATCH，不静默修正 |

时间语义：只接受带显式 UTC offset 的 ISO 8601；naive 时间拒绝。M1/M5/M15/H1/H4 都整除 UTC 日，因此对齐校验只依赖周期长度，不宣称 Exness 交易时段。H1/H4 使用 MT5 enum 16385/16388。

## 6. 五周期读取实现

- M1、M5、M15、H1、H4 全部直接调用 MT5 copy_rates_range。
- 没有用固定数量 M1 分组生成权威 H1/H4。
- 父进程每操作启动一个新 Python 子进程；子进程只加载 optional MetaTrader5。
- 真实终端 ranges 返回五个周期均非空，oldest=2014-01-14，latest=2026-12-12。
- 真实终端 2026-12-11 00:00-06:00Z 读取结果：M1 361、M5 73、M15 25、H1 7、H4 2 根。

## 7. 分页和错误分类

实现位置：python/quant_runtime/src/quant_runtime/data/backfill.py 与 data/errors.py。

分页规则：

- 默认每页 7 天，CLI 可用 --page-span-days 调整；最大 10000 页；累计上限 5,000,000 Bar。
- 请求边界包含 start/end；每页最多 7 天，页与页之间保留一根 Bar 的重叠，再由 source+symbol+timeframe+timestamp 去重。
- 空页只增加 empty_pages，不结束整个区间（周末空页不等于历史结束）。
- API 返回 None 立即抛 API_RETURNED_NONE，不当成空历史。
- 游标不前进或超过最大页数抛 PAGINATION_NO_PROGRESS，不返回部分结果伪装成功。
- 中途异常向上传播，不返回已收到的一半数据。
- 最后一页是否截断和 maxbars 的真实行为仍待真实环境专项验证；真实 maxbars=100000000，本次范围远低于该值。

错误码（data/errors.py）与退出码：

| code | exit | 含义 |
| --- | ---: | --- |
| invalid_argument | 2 | 参数、时间、unsafe root |
| mt5_unavailable | 3 | optional extra 未安装 |
| terminal_unavailable | 3 | initialize false/异常 |
| symbol_not_found / symbol_not_selectable | 3 | symbol 不存在或不可选 |
| api_error / api_returned_none | 3 | API 异常或 None |
| empty_result / history_exhausted / pagination_no_progress | 4 | 空区间、历史耗尽、无进展 |
| timeout / cancelled | 5 | 子进程超时或父进程取消 |
| child_exit / staging_incomplete | 6 | 非零退出、staging 不完整 |
| invalid_bar / schema_mismatch | 4 | 契约拒绝 |

空结果进一步区分：not_empty、future_range、history_exhausted、weekend_closure_heuristic、source_unavailable、empty_result。周末标签明确是启发式，不是 Exness 日历事实。

说明：任务书中的 ingest_failure 在本实现中由具体原因码（api_error、api_returned_none、child_exit、timeout、invalid_bar、schema_mismatch）表达，而不是再折叠成单一字面值。这样不会把超时、API None 和坏 Bar 混为一类；该命名差异登记为 P2。

## 8. 去重、revision 和逻辑哈希

唯一键：source + symbol + timeframe + timestamp。

- 单次 MT5 响应内：完全相同重复折叠；同键不同内容立即 INVALID_BAR，不做 last-write-wins。
- 跨页/跨回填：merge_bars 保留未变行及原 ingest_time；内容变化作为 Revision 记录 changed fields 和 previous_ingest_time，不静默覆盖。
- 逻辑哈希不哈希 NDJSON 字节：bar_content_hash 使用固定小端二进制编码；dataset_content_hash 按唯一键排序后拼接每个 bar 的哈希。
- 哈希排除 ingest_time，所以重复回填不会因采集时间不同而变。
- 真实 H1 2026-12-01T00:00Z 至 2026-12-03T00:00Z：47 Bar，sha256:b73b8446761313a2334d01f68a97faf325554caea7a1b6a103cfabd2fb069089。
- 同一区间在 MetaTrader5 5.0.5735 与 5.0.6231 上得到相同逻辑哈希，分页页数不同不影响结果。

## 9. 子进程隔离和进程树回收

实现位置：python/quant_runtime/src/quant_runtime/data/proc.py 与 broker/mt5.py。

- 父进程不 import MetaTrader5；每次操作启动一次 python -m quant_runtime.broker.mt5。
- 参数为 argv 列表，不经过 shell；stdin 是 JSON 请求，stdout 最后一行是 JSON 响应。
- 硬超时由父进程计时；超时/取消走同一 reap 路径。
- Windows：kill-on-close Job Object + taskkill /F /T；直接子进程退出但孙进程仍持有管道时，关闭 Job 仍会回收。
- POSIX：start_new_session，超时/取消 killpg；直接子进程已退出后仍 killpg 清理孙进程。
- stdout/stderr 各 64 KiB 有界捕获，超限截断并标记，不无限读。
- 超时/取消后 wait 并确认直接子进程退出；真实测试再用 OS 级 pid_alive 确认孙进程消失。
- 真实 MT5 超时 0.05s：退出码 5，耗时 462ms，终止后无 quant_runtime.broker.mt5 进程。
- 环境变量不继承完整父环境：只放行 PATH/SYSTEMROOT/TEMP 等启动变量、locale、PYTHONPATH 与两个 fixture 变量；MT5_PASSWORD、BROKER_TOKEN 等不进入子进程。

真实子进程测试（tests/test_data_proc.py，8 个）：

- test_zero_exit_collects_both_streams
- test_nonzero_exit_is_not_success
- test_timeout_kills_the_direct_child
- test_timeout_reaps_the_grandchild
- test_cancellation_uses_the_same_reap_path
- test_grandchild_holding_pipes_does_not_survive
- test_oversized_stdout_and_stderr_are_bounded
- test_pid_alive_reports_the_test_process_and_not_pid_zero

这些测试是真实 OS 子进程，不是 mock。Windows 本地与 Windows CI 都通过；POSIX killpg 路径由代码实现，但 Python CI 只在 windows-latest 上跑，Linux CI 未覆盖该路径，登记 P2。

## 10. NDJSON staging 文件格式与完整性规则

实现位置：python/quant_runtime/src/quant_runtime/data/staging.py。

路径：<root>/staging/<source>/<symbol>/<timeframe>/<from>_<to>.ndjson，默认 root=data，根目录已被 .gitignore 的 /data/ 覆盖。

文件结构：

1. 第 1 行 header：type=header、schema_version、source、symbol、timeframe、requested_from、requested_to、bars、content_hash、writer。
2. 中间每行一个 Bar，timestamp 严格升序，JSON 紧凑、ensure_ascii、allow_nan=false。
3. 最后 1 行 footer：type=complete、bars、content_hash。

完整性：

- 先算 dataset_content_hash，再写 header/rows/footer，避免 header 与 footer 不一致。
- 写临时文件 <target>.tmp.<pid>，flush + fsync 后 os.replace 原子改名；中断只留临时文件，不会留下一个名字正常但内容截断的正式文件。
- inspect_staging 逐行解析并重算哈希，同时校验 header/footer 的 bars 与 hash；任何不一致返回 incomplete。
- read_staging 拒绝不完整文件。
- 空区间也写完整的两行文件（header+complete，bars=0）。
- 相同输入重复写得到相同逻辑哈希；ingest_time 变化不改变逻辑哈希。
- 写盘前执行 git check-ignore -q；在 Git 仓库内只允许可证明被忽略的路径；1（未忽略）和其他非零（git 无法回答）都拒绝。
- staging 可删除、可重生成；A2 后 Parquet/manifest 才是权威存储。

真实空周末证据：M5 2026-12-12T00:00Z 至 12:00Z 写 2 行文件，bars=0，content_hash=sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855。

## 11. 安全 allowlist 测试结果

- ALLOWED_MT5_CALLS 只含 initialize、shutdown、last_error、version、terminal_info、symbol_select、symbol_info、symbols_get、copy_rates_from、copy_rates_from_pos、copy_rates_range。
- FORBIDDEN_MT5_CALLS 显式列出 order_*、positions_*、history_*、account_info*、login。
- 子进程拒绝 action 不在 doctor/ranges/rates 的请求。
- 子进程拒绝请求 JSON 中出现 login/password/server/account/token 字段。
- 父进程协议没有凭据字段；initialize 只接收可选 terminal_path；不读取余额、净值、杠杆、持仓、交易历史。
- 真实调用边界由 fixture 的调用日志验证，而不是只 grep 源码：
  - test_only_allowlisted_mt5_calls_were_made
  - test_rates_path_also_stays_inside_the_allowlist
  - test_request_credentials_are_refused_before_the_adapter_runs
  - test_unknown_action_is_refused
  - test_unrelated_parent_secrets_do_not_reach_the_child

重要限制：initialize(path) 不代表终端未登录。终端可能使用已保存账户。本适配器不主动传凭据、不读账户、不宣称未登录；只读行情 API 是唯一数据来源。

## 12. fixture 测试统计

Python 总收集 249，执行 239 passed、10 skipped、0 failed。A1 新增 124 个数据测试：

| 文件 | 数量 |
| --- | ---: |
| test_data_contract.py | 40 |
| test_data_mt5_adapter.py | 27 |
| test_data_staging.py | 16 |
| test_data_pagination.py | 12 |
| test_data_cli.py | 12 |
| test_data_weekend.py | 9 |
| test_data_proc.py | 8 |

覆盖：五周期合法 Bar、非法 OHLC/NaN/Inf/负量/负 spread/时间戳不对齐/close_time 错误；适配器初始化失败、symbol 缺失/不可选、None、空区间、API 异常、五周期传参；单页/多页/重叠/重复/空页/无进展/中途失败；相同重复、内容 revision、不同分页、不同 ingest_time、相同/不同哈希；真实子进程正常/非零/超时/取消/树回收/有界输出；staging 完整/空/中断/重复/哈希/Git 安全；周末无新 Bar、跨周、周一开盘、空与故障。

无 MetaTrader5 时：fixture 通过注入 fake_mt5 运行；test_missing_mt5_extra_is_exit_3 证明未安装 extra 是 mt5_unavailable，不是崩溃；CI Python Job 未安装 mt5 extra，全部通过。

## 13. 原有 Python / Rust / Web / 集成回归

| 套件 | 命令 | 结果 |
| --- | --- | --- |
| Python | python -m pytest -q | 239 passed，10 skipped，0 failed（约 11.3s） |
| Rust | cargo fmt --all -- --check | 退出 0 |
| Rust | cargo clippy --workspace --all-targets -- -D warnings | 退出 0 |
| Rust | cargo test --workspace | 452 passed，0 failed，0 ignored |
| Web | npm run typecheck / lint / build | 退出 0 |
| Web | npm test | 256 passed，28 skipped |
| 集成 | pwsh scripts/integration.ps1 | 退出 0；Python 125、Web 277/7 skipped、journal 2、crash 21/5 skipped、auth 阶段通过 |
| E2E | CI End-to-end (real processes) | success，15:47:02Z 至 15:50:29Z |

Web 与集成测试 stderr 中既有 ECONNREFUSED 3000 为预期日志，不是本次失败。

## 14. CI 各 Job 实际状态

代码提交 bf944c1 的 PR run：48993172428，conclusion=success，15:43:47Z 至 15:50:30Z。

| Job | id | 结果 | 时间（UTC） |
| --- | ---: | --- | --- |
| Linux Rust | 150692181374 | success | 15:43:50-15:44:42 |
| Rust | 150692181561 | success | 15:43:50-15:46:14 |
| Python | 150692181581 | success | 15:43:49-15:46:59 |
| Web | 150692181620 | success | 15:43:50-15:44:39 |
| End-to-end (real processes) | 150693214897 | success | 15:47:02-15:50:29 |

同一提交的 push run：48993130296，conclusion=success，15:43:20Z 至 15:50:38Z；End-to-end Job 150693150210 success 15:46:49-15:50:38。

文档提交会触发同等工作流重跑；最终 PR 状态在交付答复中记录。本报告不声称文档提交的 CI 已提前完成。

## 15. 真实 MT5 只读 smoke 与来源边界

状态：`MT5_TERMINAL_SMOKE=PASS`，`REAL_MT5_HISTORY_SMOKE=PASS`（本地只读 smoke，不等同 A3 真实数据验收）。

来源状态：`BROKER_PROVENANCE=UNVERIFIED`。

| 能证明的事项 | 证据 | 不能证明的事项 |
| --- | --- | --- |
| 本机安装的 MT5 终端可 initialize | doctor 退出 0，connected=true | 终端登录的是 Exness 服务器 |
| XAUUSDm 对当前终端可见 | symbol_info visible=true，digits=3，point=0.001 | 账户身份、余额、净值、杠杆或持仓 |
| 本机终端可读 XAUUSDm 历史与当前 Bar | ranges/backfill/update 返回真实 Bar | 数据由 Exness 官方提供或经 Exness 独立签名 |
| 只读调用边界 | 运行期 allowlist，无订单/持仓/历史账户调用 | 券商交易时段、点差来源、服务器时区 |

`company=MetaQuotes Ltd.` 与 `name=MetaTrader 5` 是终端厂商/产品信息，不是券商身份。`source=exness-mt5` 是既有数据契约中的数据集标签，不构成独立来源验证。如果操作者确认当前终端连接 Exness，只能记录 `BROKER_PROVENANCE=OPERATOR_ASSERTED`，不能写成系统独立验证。

环境：

- 终端：C:/Program Files/MetaTrader 5/terminal64.exe（本机既有终端，未安装、未登录新账户、未输入凭据）。
- terminal_info：company=MetaQuotes Ltd.，name=MetaTrader 5，build=6230，maxbars=100000000，connected=true。
- MetaTrader5 Python 包：5.0.6231（与 optional extra 固定版本一致；升级后重新执行 doctor/ranges/H1 backfill）。
- 账户身份、余额、净值、杠杆、持仓、交易历史：未读取。

只读证据：

| 命令 | 结果 |
| --- | --- |
| quant-data doctor | 退出 0；XAUUSDm visible=true，digits=3，point=0.001，trade_mode=4；version=[500,6230,"25 Sep 2026"] |
| quant-data ranges（FIX-02 前） | 退出 0；五周期均非空，oldest=2014-01-14，latest=2026-12-12；FIX-02 后见 §23.4，真实越界 None 使该命令退出 3 |
| H1 backfill 2026-12-01T00:00Z 至 2026-12-03T00:00Z | 退出 0；47 Bar；1 页；content_hash=b73b8446...069089 |
| 同一 H1 区间重复执行 | 47 Bar，相同 content_hash，不产生重复键 |
| 2026-12-11T00:00Z 至 06:00Z 五周期 | M1 361、M5 73、M15 25、H1 7、H4 2 |
| update（H1，从 staged 尾部继续） | 161 Bar，5 页，写入 staging |
| 周末 M5 2026-12-12T00:00Z 至 12:00Z | 0 Bar，退出 4，classification=weekend_closure_heuristic |
| 0.05s 超时 | 退出 5，耗时 462ms，终止后无 quant_runtime.broker.mt5 子进程 |

真实证据与 fixture 的区分：

- 真实：上述 doctor/ranges/backfill/update/超时；数据来自本机终端，写入外部 staging 根 D:/A-lianghua/quant-platform-tooling/m4a1-smoke-data 与 m4a1-smoke-data-pinned。
- fixture：tests/fixtures/fake_mt5 的 MetaTrader5.py；不访问终端，只验证父/子协议、allowlist 与规范化路径。
- 未把 fixture 结果标为真实行情；未使用其他券商 symbol 替代 XAUUSDm；未修改系统时间或伪造 Bar。
- 只读 API 无法证明终端当前登录账户或经纪商服务器身份；本报告只声明本机终端与 XAUUSDm symbol 的真实读取，不声明账户状态。

真实一周数据验收留给 A3；本次不把两天 H1 或六小时五周期当作完整行情验收。

## 16. 周末补充指令覆盖

| 要求 | 结果 |
| --- | --- |
| 周末无新 Bar 不判故障 | 真实 M5 空区间退出 4，classification=weekend_closure_heuristic；test_no_new_bars_is_an_empty_success_not_a_failure |
| 周末休市区间 | 空区间仍写完整 staging（header+complete，bars=0），不写半截文件 |
| 周末跨周分页 | test_cross_week_pagination_keeps_bars_on_both_sides |
| 周末重复回填 | test_repeated_weekend_backfill_has_the_same_logical_content |
| 周一开盘边界 | test_monday_open_bar_is_aligned_and_closes_inside_monday |
| 空行情与 API 故障区别 | test_empty_and_api_failure_are_different_outcomes；API None 抛 api_returned_none，空区间退出 4 |
| 历史结束与休市区别 | test_before_oldest_bar_is_history_exhaustion、test_after_latest_bar_is_a_source_gap、test_weekend_after_latest_bar_stays_a_heuristic |
| 休市判断性质 | 只标记为启发式；没有 Exness 交易日历依据，不写成确定事实 |
| 是否读取历史行情 | FIX-02 前：是，本机终端五周期有历史，oldest=2014-01-14；FIX-02 后：位置探测越界返回 None，按契约报 `API_RETURNED_NONE`（§23.4）；本轮修复后：退出 0，五周期 `known`（§24.5） |
| 真实 smoke 是否完成 | 是，只读 smoke；完整 A3 真实数据验收未完成 |
| 周一开盘后需补做 | M1 2026-12-14T00:00Z 首根 Bar、周五收盘到周一开盘缺口、首根 H1/H4 边界、周末后 update 的 revision、maxbars 截断、Exness 交易时段与 DST |

## 17. 未完成事项和技术债

P0：0。P1：0（A1-D08 已关闭）。P2：6（A1-D01～A1-D05、A1-D09）。P3：1（A1-D07）。

| id | 级别 | 内容 | 影响与后续 |
| --- | --- | --- | --- |
| A1-D01 | P2 | 最新未收盘 Bar 未被显式标记为 provisional | update 到 now 时可能写入当前 Bar；revision 会在下次读取时记录变化。A2 必须把尾部 Bar 当作临时值，不能当已结算数据 |
| A1-D02 | P2 | POSIX killpg 路径未进入 CI | Python CI 是 windows-latest；生产 MT5 只支持 Windows，但测试/未来平台仍需 Linux 专项 Job 或本地 POSIX 证据 |
| A1-D03 | P2 | maxbars 截断行为未专项探测 | 真实 maxbars=100000000，本次范围远低；A3 需构造大范围或核对 MT5 文档/实际截断 |
| A1-D04 | P2 | ingest_failure 无单一字面码 | 具体原因码更细；不影响区分，但文档命名与任务书不完全一致 |
| A1-D05 | P2 | Exness 交易时段、H1/H4 实际边界、DST、日常/周末休市未经验证 | 本实现只验证 UTC 对齐和周末启发式；A3 用真实交易日历与多周数据验收 |
| A1-D07 | P3 | 真实已结算区间没有观察到跨次 revision | fixture 已覆盖字段/哈希；未结算 Bar 的真实 revision 由 A3 验证 |
| A1-D08 | P1（已关闭） | 真实 MT5 5.0.6231 的位置探测在历史越界处返回 None，而 FIX-02 规定 None 必须报 `API_RETURNED_NONE`、不得当历史边界 | 已于 2026-12-13 关闭：位置搜索只产生候选，`copy_rates_from` 有界日期窗口独立验证；真实 `ranges` 退出 0、五周期 known。依据见 §24 |
| A1-D09 | P2 | 终端早期历史在多周期呈现相同日线样 Bar，分钟级历史完整性未验证 | 不影响 `oldest` 定义与本次边界修复；A3 用交易日历和多周期数据交叉验证，禁止用 `oldest` 推断分钟级完整性 |

其他未完成但不属于 A1 的项：Parquet、manifest、质量系统、replay、DuckDB/SQLite、A2/A3、实时行情中心、预测、策略、回测、交易。均未启动。

## 18. 是否越权

- 未修改 Rust/Cargo workspace、proto、engine-server、gRPC 协议、GitHub Actions、Ruleset、仓库可见性、Git 历史。
- 未修改账户/交易执行模块、M3.4 Worker/Supervisor。
- 未引入 SQLite/DuckDB/NATS/Redis/Kafka/ZeroMQ/pyarrow。
- 未合并 PR，未 force push，未重写历史，未提交真实行情数据。
- 修改路径 22 个，全部在 python/quant_runtime/ 与其 tests/fixtures；pyproject.toml 仅增加 mt5 extra 和 quant-data 入口。
- 两份未跟踪设计文档 docs/M4_A_TECHNICAL_DESIGN.md、docs/PROJECT_STATUS_AND_ROADMAP.md 仍未提交，未被本次提交带入。

## 19. 风险、回滚与 D33 兼容性

风险：

- 真实 smoke 只覆盖当前终端与会话；不能替代 A3 多周验收。
- staging 是非权威中间产物，不能作为下游唯一数据源。
- 未收盘 Bar 的 finality 由 A2 负责。
- 子进程隔离降低 MT5 DLL 阻塞引擎的风险，但父进程强杀/宿主断电不在进程内保证范围。

回滚：

- 关闭 PR #13 或删除分支即可；main 未变，仍是 fab952a。
- 本地无 schema/数据库迁移；外部 staging 目录可直接删除。
- optional extra 不安装时不影响原有 Python/Rust/Web。

D33 兼容性：

- 只新增 broker/data 子包与 quant-data CLI，不改动 D33-A 至 D33-F 已验收的恢复边界、single-flight、确认契约或错误路径。
- 未接入 engine-server、Journal、Replay、Push Channel；不会改变 D33 运行路径。

## 20. 验收门禁核对

| # | 门禁 | 结果 | 证据 |
| ---: | --- | --- | --- |
| 1 | Bar 契约测试 | PASS | 41 个 contract 测试 |
| 2 | 五周期时间转换 | PASS | 五个对齐/close_time/真实 ranges |
| 3 | MT5 fixture 测试 | PASS | 32 个 adapter 测试 |
| 4 | 分页测试 | PASS | 12 个 pagination 测试 |
| 5 | 去重与幂等 | PASS | merge/reingest/staging 重复测试 |
| 6 | 逻辑哈希 | PASS | ingest_time 无关、内容变化敏感、分页顺序无关 |
| 7 | 真实子进程 | PASS | 8 个 proc 真实 OS 子进程 |
| 8 | 子进程树回收 | PASS（Windows） | 孙进程 pid_alive 消失；POSIX 未 CI |
| 9 | staging 测试 | PASS | 完整/空/不完整/重复/Git 安全 |
| 10 | 安全 allowlist | PASS | 运行期调用日志与凭据拒绝 |
| 11 | 未安装 MetaTrader5 时测试 | PASS | CI Python Job 未装 extra |
| 12 | 原有 Python 测试 | PASS | 258 passed / 10 skipped；A1 data 合计 143 passed |
| 13 | Rust/Web/集成无回归 | PASS | 452 Rust、256 Web、集成退出 0 |
| 14 | CI 必需检查 | PASS | A1 基线 run 48993172428；FIX 代码提交 run 49001916998，五个 Job success |
| 15 | 无越权修改 | PASS | 22 文件均在允许路径；FIX 9 文件均在 python/quant_runtime |
| 16 | FIX 跨次 revision | PASS | fixture 覆盖 0/1 revision、字段、旧/新哈希、ingest_time 排除 |
| 17 | FIX staging selection | PASS | mtime 冲突、损坏、空、隔离、确定性 tie |
| 18 | FIX 来源证据 | PASS | BROKER_PROVENANCE=UNVERIFIED，不把厂商当券商 |

## 21. 停止状态

- 本轮完成 M4-A1-FIX 的 FIX-01/FIX-02/FIX-03/FIX-04、对应测试、真实只读 smoke 复核和报告证据修正。
- PR #13 保持 open，未合并；main 未改动；修复提交 47cbbe4 已推送到 PR 分支，等待 CI 与最终人工审查。
- 不启动 M4-A2、M4-A3、M4-B、预测、回测、策略或真实交易。
- 等待人工审查。


## 22. M4-A1-FIX 定点修复

日期：2026-12-13。修复前 HEAD：`072b3348836b61b837478055651ce769a9e91496`；修复后代码 HEAD：`47cbbe46058c5154081c37d61a09429878bf546d`（父提交 `072b3348836b61b837478055651ce769a9e91496`）。分支 `m4-a1-xauusdm-readonly`，PR #13 保持 open，不合并。代码提交 9 files，+558/-46，新增 `python/quant_runtime/tests/test_data_staging_selection.py`。

### 22.1 FIX-01 历史起点查询

- 移除 `ranges` 中对 `copy_rates_from(..., 1970-01-01, ...)` 的依赖。官方 API 语义是返回开盘时间小于等于给定日期的 Bar，因此 1970 年查询不是“最早历史”的可靠契约；本机终端即使把 1970 截断到 2014，也不能把该行为当成 API 保证。
- 改为有界位置探测：`copy_rates_from_pos(symbol, timeframe, position, 1)`，指数步进找不可用位置，再二分最高可用位置，最多 64 次探测，位置上限 100,000,000。找不到边界或结果不稳定时返回 `oldest_status=unknown`，不猜日期；`latest` 为空时返回 `no_history`；`None` 与异常仍按 API 错误分类，不解释成“历史已结束”。
- 输出新增 `oldest_status` 与 `oldest_method=copy_rates_from_pos_bounded_search`。真实 `ranges` 仍返回五周期非空、`oldest=2014-01-14`、`oldest_status=known`，耗时仍为秒级。
- fixture 的 `copy_rates_from` 现在按文档过滤 `time <= date_from`，1970 返回空列表，不再靠写死返回最早 Bar。
- 测试：`TestRanges::test_ranges_returns_latest_and_oldest_per_timeframe`、`test_ranges_never_queries_a_pre_history_date`、`test_empty_history_is_not_silently_an_oldest_bar`、`test_an_empty_latest_list_is_no_history`、`test_an_unbracketable_search_is_unknown_not_a_guessed_date`、`test_from_pos_none_is_not_silently_empty`、`test_fake_copy_rates_from_uses_documented_open_time_filter`。

### 22.2 FIX-02 跨次回填 revision

- `update` 现在先用 `read_staging`/`inspect_staging` 验证旧 staging 的 header、rows、footer、bar 数与逻辑内容哈希，再取重叠区间，用 `merge_bars` 按唯一键 `source+symbol+timeframe+timestamp` 比较。
- 键相同且逻辑内容一致：`unchanged`，保留旧 `ingest_time`；键相同但内容不同：`revision`，不静默覆盖；新键：`inserted`。
- `Revision` 携带旧/新 Bar、旧/新内容哈希、变化字段与旧/新 `ingest_time`；`revision_to_dict` 把这些写进 CLI 的 `revision_details`。`ingest_time` 不参与行情内容比较，单独变化不算 revision。
- `update` 输出 `bars/fetched_bars/pages/empty_pages/inserted/unchanged/revisions/fetch_revisions/revision_details/staging/staging_selection`，并写回合并后的完整 staging，不建立永久 revision 数据库。
- 测试：`test_second_update_with_identical_overlap_reports_no_revision`、`test_cross_run_close_change_is_an_observable_revision`、`TestMerge::test_changed_row_is_a_revision_not_a_silent_overwrite`、`test_identical_reingest_is_idempotent_and_keeps_ingest_time`、`test_ingest_time_alone_is_not_a_revision`。
- 真实 smoke：历史已结算 Bar 的重复读取为 `fetched_bars=2`、`unchanged=2`、`revisions=0`；真实未结算 Bar 的 revision 留给 A3，fixture 已覆盖字段与哈希。不把 fixture revision 写成真实行情 revision。

### 22.3 FIX-03 update 的 staging 选择

- 不再按 mtime 选择。`select_latest_staging` 按 `source/symbol/timeframe` 目录隔离候选，对每个文件执行完整性与逻辑哈希校验，只保留完整且非空的 staging，最后 Bar 的行情时间最大者优先；时间相同再按 `requested_to`、再按文件名确定性选择。
- 选择依据和全部候选（完整/不完整、bar 数、last timestamp、requested_to、原因）写入 `staging_selection`；没有有效候选时明确报错，不从错误时间静默开始。
- 测试：`test_mtime_does_not_beat_a_newer_market_timestamp`、`test_incomplete_newer_file_is_skipped`、`test_ties_use_requested_to_deterministically`、`test_complete_but_empty_file_is_not_a_baseline`、`test_timeframe_symbol_and_source_are_isolated`。
- 真实 smoke：先生成 H1 2026-12-01T00Z–12-02T00Z（24 Bar），再生成 12-01T00Z–12-05T00Z（91 Bar），随后重写较早范围使它的 mtime 最新；`update --to 2026-12-05T00Z` 仍选择 last timestamp=2026-12-04T21Z 的 91 Bar 文件，输出 `basis=latest last-bar timestamp; then latest requested_to; then filename ascending`。

### 22.4 FIX-04 来源证据

- 本机 MT5 终端只读 smoke 状态为 `MT5_TERMINAL_SMOKE=PASS`；`ranges/backfill/update` 读取到真实 Bar。
- 终端 `company=MetaQuotes Ltd.`、`name=MetaTrader 5` 是终端厂商/产品，不是券商身份；未调用账户、余额、持仓、交易历史或需要凭据的接口。
- 无法独立验证当前服务器是 Exness，因此明确记录 `BROKER_PROVENANCE=UNVERIFIED`。`source=exness-mt5` 只是既有数据契约的数据集标签，不是来源证明；`contract.py` 已加同样说明。操作者若自行确认，只能记为 `BROKER_PROVENANCE=OPERATOR_ASSERTED`，不能写成系统验证。
- §15 已把“MT5 API 连通性 / symbol 可见性 / 历史行情读取 / 券商来源独立验证”分开陈述。

### 22.5 回归与 CI

| 项目 | 结果 |
| --- | --- |
| A1 data 测试 | 137 passed |
| 全量 Python | 252 passed / 10 skipped |
| Rust workspace | 452 passed / 0 failed / 0 ignored |
| Web | 256 passed / 28 skipped |
| 集成脚本 | `scripts/integration.ps1` 退出 0，All integration stages passed |
| 真实 ranges（FIX-02 前） | 退出 0，五周期非空，oldest_status=known；FIX-02 后该命令退出 3，见 §23.4 |
| 真实 update selection | 退出 0，选择行情时间最新文件，不受 mtime 干扰 |

代码提交 `47cbbe4` 的 PR run `49001916998`：conclusion=success，2026-12-12T17:09:01Z 至 17:16:09Z。五个 Job 均 success：

| Job | id | 结果 | 时间（UTC） |
| --- | ---: | --- | --- |
| Linux Rust | 150720438029 | success | 17:09:04-17:09:54 |
| Rust | 150720438210 | success | 17:09:04-17:11:24 |
| Python | 150720438309 | success | 17:09:04-17:12:38 |
| Web | 150720438360 | success | 17:09:05-17:10:19 |
| End-to-end (real processes) | 150721638574 | success | 17:12:40-17:16:08 |

同一提交的 push run `49001913310` 也 success（17:08:59Z 至 17:15:08Z）。报告文档提交会触发同等工作流重跑，本报告不提前声称该次结果；最终 PR 状态在交付答复中记录。

### 22.6 新增技术债

| id | 级别 | 内容 | 影响 |
| --- | --- | --- | --- |
| A1-D06 | P2（已关闭） | FIX-01 曾把 `copy_rates_from_pos` 的 None 当作历史搜索上界，可能把失败位置当作最早 Bar | 已于 2026-12-13 关闭：None 现抛 `API_RETURNED_NONE`（retryable，带位置与 last_error），不再返回 `oldest_status=known`；空列表才是边界。关闭依据见 §23 |
| A1-D07 | P3 | 真实已结算区间没有观察到跨次 revision | fixture 已覆盖字段/哈希；未结算 Bar 的真实 revision 由 A3 验证 |
| A1-D08 | P1（已关闭） | 真实 MT5 5.0.6231 越界位置返回 None，按 FIX-02 契约必须报 `API_RETURNED_NONE` | 已于 2026-12-13 关闭：M4-A1-D08 修复保留位置搜索作为候选，改用 `copy_rates_from` 有界日期窗口独立验证；真实 `ranges` 退出 0、五周期 known。关闭依据见 §24 |

### 22.7 越权核对

- 未合并 PR、未修改 main、未改 Ruleset、未 force push、未重写历史。
- 未进入 A2/A3/M4-B；未修改 Rust、proto、engine-server、Web、CI；未新增 SQLite/DuckDB/消息队列/框架。
- 未删除测试、未降低断言、未把 fixture 当真实行情、未把来源写成已验证。

## 23. M4-A1-FIX-02：历史位置 None 与空列表区分

日期：2026-12-13。修复前 HEAD：`4fa76539e4f2cdb518bb69a40727ab25b41f7420`；代码 HEAD：`62a656fd5ea28d80959f127c5c37fb239456666b`（父提交 `4fa76539e4f2cdb518bb69a40727ab25b41f7420`）。代码提交 3 files，+131/-14；报告随最终提交更新。PR #13 保持 open，不合并。

### 23.1 行为修正

- `_probe_position` 的返回类型由 `list | None` 改为 `list`。三个结果现在互斥：
  - 非空列表：该位置有 Bar，继续指数/二分搜索；
  - 空列表：该位置无可用的 Bar，作为搜索上界；
  - `None`：异常 API 返回，抛 `DataErrorCode.API_RETURNED_NONE`，`retryable=True`，message 含 `position` 与 `last_error`，不当作边界。
- 未实现隐式重试。一次 None 即显式报错，不会重试后降级成空列表，也不会把失败位置写成 `oldest_status=known`、伪造日期或 Bar。
- 探测抛出异常仍抛 `API_ERROR`（retryable），同样不是边界。
- 原有“无历史”“历史不足”“无法确定边界”“探测上限”路径不变；fixture 的越界响应改为空列表，None 只由显式注入产生。

### 23.2 新增测试

| 测试 | 覆盖 |
| --- | --- |
| `TestRanges::test_a_nonzero_probe_none_after_a_good_latest_is_an_api_error` | 真实子进程 fixture：最新 Bar 成功，仅 position=1 返回 None；断言 `API_RETURNED_NONE`、retryable、消息含位置 |
| `TestRanges::test_a_nonzero_probe_exception_is_an_api_error_not_a_boundary` | 真实子进程 fixture：最新 Bar 成功，仅 position=1 抛异常；断言 `API_ERROR` |
| `TestHistoryProbeBoundary::test_nonzero_none_is_an_api_error_after_a_good_latest` | 直接对 `_oldest_bar` 注入成功 latest 与 None 探测；断言不返回 oldest |
| `TestHistoryProbeBoundary::test_empty_historical_probe_is_a_search_boundary` | 非空 Bar → 空列表 → 二分完成；断言 `known` 与探测位置序列 |
| `TestHistoryProbeBoundary::test_bar_historical_probe_continues_the_search` | 历史位置正常返回 Bar 时继续搜索并收敛到最早 Bar |
| `TestHistoryProbeBoundary::test_probe_exception_is_an_api_error_not_a_boundary` | 探测异常不降级为边界 |

### 23.3 回归结果

| 项目 | 结果 |
| --- | --- |
| 新增/定点 adapter 测试 | 38 passed |
| 全部 A1 data tests | 143 passed |
| 全量 Python | 258 passed / 10 skipped |
| Rust workspace | 452 passed / 0 failed / 0 ignored；fmt/clippy 退出 0 |
| Web | typecheck/lint/build 退出 0；256 passed / 28 skipped |
| 集成 | `scripts/integration.ps1` 退出 0，All integration stages passed（工作区并发时曾出现一次 vitest worker `Channel closed` 抖动，单独重跑通过；未改测试） |

### 23.4 真实终端观察（不是 fixture）

FIX-02 后用本机既有 MT5 终端重新执行只读 `quant-data ranges --json`：

- 退出码 3，错误 `api_returned_none`；
- message：`copy_rates_from_pos(position=4194304) returned None (last_error=-1: Terminal: Call failed)`；
- 该终端先前 `doctor` 可读、XAUUSDm 可见、历史区间可 backfill；因此这不是 fixture 或未安装 extra。

结论：真实 MT5 5.0.6231 的位置探测在越界处返回 None，而不是空列表。按本轮明确契约，None 必须作为 API 错误，不能再据此返回 `oldest`。因此真实 `ranges` 从“可能返回偏晚 oldest”变为“明确失败”，行情区间读取/回填/分页未受影响。该真实行为与 fixture 的空列表边界不同，登记为 A1-D08（P1）。

不得把本条写成 A3 真实数据验收；周一开盘、未结算 Bar revision、Exness 交易时段/DST 仍未验证，`BROKER_PROVENANCE=UNVERIFIED` 不变。

> 状态更新（2026-12-13）：A1-D08 已在 §24 关闭；本节保留 FIX-02 当时的行为与真实失败证据，不追溯改写。

### 23.5 A1-D06 关闭依据

1. `None` 不再被 `_oldest_bar` 解释为搜索边界，相关三处 `rows is None or not rows` 已移除。
2. None 走统一 `API_RETURNED_NONE`，retryable，可诊断位置和 `last_error`，不会返回 `oldest_status=known`。
3. 上述 6 个新增测试覆盖“最新成功、仅历史位置 None/异常/空/正常”四种情况；原有测试全部保留。
4. 因此原 A1-D06 所描述的“None 被当边界导致 oldest 可能偏晚”已不可能发生；新暴露的真实 API 边界语义问题另行登记 A1-D08。

## 24. M4-A1-D08 定点修复：历史边界的有界日期窗口验证（关闭 A1-D08）

日期：2026-12-13（Asia/Shanghai）。修复前 HEAD：`2a1cab32a4bd05156b0649a9b7bca2018a25ab2f`；代码 HEAD：`54ef479224414aafebf77f2505bc9ffee946934c`（父提交 `2a1cab3`）；报告 HEAD 见交付答复。代码提交 4 files，+404/−97。PR #13 保持 open，未合并，未改 main。

### 24.1 问题

FIX-02 把 `copy_rates_from_pos` 的 `None` 统一判为 `API_RETURNED_NONE`，避免把 API 故障当成历史边界。但真实终端在**历史越界**位置同样返回 `None`：

```text
copy_rates_from_pos(position=4194304)
returned None
last_error=(-1, 'Terminal: Call failed')
```

因此 FIX-02 后真实 `quant-data ranges` 退出 3；而 fixture 的“越界返回空列表”与真实终端不一致。本轮要同时满足：不把任何 `None` 直接解释为历史结束、不把真实越界永远当成瞬时故障、不伪造最早 Bar/日期/数量、不破坏既有区间读取与回填。

### 24.2 第一阶段：真实 API 行为验证（只读）

环境：本机既有 MetaTrader 5 终端 build 6410，`version=500/6410`，`connected=true`，`maxbars=100000000`，XAUUSDm 可见。仅调用 allowlist 内的 `initialize/version/terminal_info/symbol_select/symbol_info/copy_rates_*`；未登录新账户，未读取余额、持仓、订单、交易历史，未调用任何交易 API。

| 探测 | 观察 |
| --- | --- |
| `copy_rates_from_pos`，M1，position=0/1/2/100/1k/10k/100k/1M/2M/3M/3,395,839，count=1 | 均返回真实 Bar；position 递增走向更早历史 |
| M1 `pos=3,395,839` / `3,395,840` | 前者 1 根（`2014-01-14T00:00:00Z`），后者 `None`，`last_error=(-1, 'Terminal: Call failed')` |
| M5/M15/H1/H4 边界 | `682,051/682,052`、`228,926/228,927`、`58,872/58,873`、`16,745/16,746`，模式与 M1 相同 |
| 越界位置的 `count=1/2/5/10` | 均返回 `None`，不是空列表；加大 `count` 不能把越界变成部分结果 |
| 边界内批量 | `pos=3,395,836,count=10` 返回 4 根；`pos=3,395,839,count=10` 返回 1 根；按可用历史截断 |
| `copy_rates_from` 语义 | 返回开盘时间不晚于 `date_from`、按时间升序、至多 `count` 根；非最早日期 `2021-04-19T16:23Z` 减 1s 返回 `16:22Z` |
| `copy_rates_from` 早于历史 | 1970/2000/2013 及候选日减 1s 均返回最早 Bar `2014-01-14T00:00:00Z`；即使 `count=1,000,000` 也只返回 1 根 |
| `copy_rates_range` 早于历史 | 2010、2013-12-31..2014-01-02 返回最早 Bar；2014-01-01..20 返回 6 根 |
| `last_error` | 成功为 `(1, 'Success')`；越界为 `(-1, 'Terminal: Call failed')`；官方 API 未把 -1 定义为边界专用，不能单独据此判定 |

五周期候选独立验证：

| 周期 | 边界下/上（position） | 搜索探测次数 | `copy_rates_from(candidate-1s, 2)` |
| --- | --- | ---: | --- |
| M1 | 3,395,839 / 3,395,840 | 45 | 只返回 candidate |
| M5 | 682,051 / 682,052 | 41 | 只返回 candidate |
| M15 | 228,926 / 228,927 | 37 | 只返回 candidate |
| H1 | 58,872 / 58,873 | 33 | 只返回 candidate |
| H4 | 16,745 / 16,746 | 31 | 只返回 candidate |

上表说明：`copy_rates_from_pos` 的 `None` 不能单独区分“越界”和“调用失败”；`copy_rates_from` 的日期窗口在候选处返回“没有更早 Bar”的可核对证据。两者必须组合使用，且日期窗口是权威证据，位置搜索只负责产生候选。

范围说明：本机终端在 2014-01-14 起的早期历史中，M1/M5/M15/H1/H4 的首根及随后若干根 OHLC/tick_volume 相同、相邻间隔为 1 天，表现更像终端/券商早期历史只含日线数据。这不改变 `oldest` 作为“该周期 API 返回的第一根 Bar”的定义，也不由本适配器构造；但它说明不能用 `oldest` 推断分钟级历史完整性。本轮不修正券商数据，登记为 A1-D09（P2），留待 A3 用交易日历与多周期交叉验证。

### 24.3 方案选择

| 方案 | 判断 |
| --- | --- |
| A：批量位置探测 | 可找到候选，但跨边界返回 `None` 时仍无法区分越界与瞬时失败；不能单独作为权威证据 |
| B：时间范围探测 | 日期窗口可证明候选之前没有更早 Bar，但需要一个候选和停止规则；固定 1970 日期属于被禁止的推断方式 |
| C：混合策略（采用） | 位置搜索产生候选，`copy_rates_from(candidate-1s, 2)` 独立验证；冲突或无法验证时返回 `unknown`，绝不返回 `known` |
| D：明确降级 | 作为 C 的失败路径保留：验证不可用时 `oldest_status=unknown`，`ranges` 仍输出 latest 与其余可靠信息，不整体失败 |

选择 C 的理由：复用已 allowlist 的只读 API，不新增依赖/框架；不依赖 1970 哨兵；不通过隐式重试把故障洗成正常；验证失败时保留可读数据并显式降级，符合“宁可 unknown 也不伪造”的约束。

### 24.4 实现与修改文件

修改文件：

- `python/quant_runtime/src/quant_runtime/broker/mt5.py`
- `python/quant_runtime/tests/fixtures/fake_mt5/MetaTrader5.py`
- `python/quant_runtime/tests/test_data_mt5_adapter.py`
- `python/quant_runtime/tests/test_data_cli.py`
- `docs/M4-A1_DELIVERY_REPORT.md`（本节）

实现要点：

- 新增 `_read_rates_from`：只做有界日期窗口读取；`None` 仍抛 `API_RETURNED_NONE`（retryable，带 `last_error`），异常抛 `API_ERROR`，不转换为空结果。
- 新增冻结数据类 `OldestBoundary(bar, status, reason, error)`，把“结果”和“为什么未知”一起返回。
- `_probe_position` 保持严格：空列表才是搜索边界；`None` 抛 `API_RETURNED_NONE`，绝不返回日期。
- `_oldest_bar` 保留指数探测 + 二分的候选生成；`None` 只作为**临时上界**，不作为结论。最终候选重新探测后，必须通过日期窗口验证：

| 验证结果 | `oldest_status` / `oldest_reason` |
| --- | --- |
| 第一根就是候选 | `known` / `verified_by_copy_rates_from` |
| `None` 或异常 | `unknown` / `verification_error` |
| 空列表 | `unknown` / `verification_empty` |
| 第一根早于候选 | `unknown` / `verification_found_older_bar` |
| 最终候选探测异常/为空 | `unknown` / `candidate_error`、`candidate_missing` |
| 搜索达到上限或无法收敛 | `unknown` / `search_limit` |
| 位置探测非 None 异常 | `unknown` / `probe_error` |

- `_ranges` 输出新增 `oldest_reason`、`oldest_error`，`oldest_method=copy_rates_from_pos_date_verified`；`oldest_status=unknown` 不再让整个 `ranges` 抛错，latest 读取失败仍按 API 错误退出 3。
- CLI 在 `oldest unknown` 时退出 0，保留 latest 与各周期可读状态；不吞掉 latest 的真实 API 错误。
- 不使用 1970 哨兵、不隐式重试、不构造 Bar、不改 UTC/Bar schema/逻辑哈希/分页/去重/revision/staging 语义。

### 24.5 真实终端结果（不是 fixture）

本轮修复后用本机既有 MT5 终端执行只读 `quant-data ranges --json`：退出码 0。

| 周期 | oldest | oldest_status / method / reason | latest |
| --- | --- | --- | --- |
| M1 | `1389657600`（2014-01-14T00:00:00Z） | `known` / `copy_rates_from_pos_date_verified` / `verified_by_copy_rates_from` | `1797026220`（2026-12-11T21:57:00Z） |
| M5 | `1389657600` | 同上 | `1797026100`（21:55:00Z） |
| M15 | `1389657600` | 同上 | `1797025500`（21:45:00Z） |
| H1 | `1389657600` | 同上 | `1797022800`（21:00:00Z） |
| H4 | `1389657600` | 同上 | `1797019200`（20:00:00Z） |

`oldest_error=null`，`maxbars=100000000`，五周期 `empty=false`。这是当前终端/当前服务器的一次只读观察，不证明 Exness 身份，也不构成 A3 真实交易日历验收；`BROKER_PROVENANCE=UNVERIFIED` 不变。

### 24.6 测试

fixture 已按真实终端语义修正：

- `copy_rates_from_pos` 越界默认返回 `None`；只有显式 `from_pos_empty_beyond` 才返回空列表（保留空列表边界分支的测试能力）。
- `copy_rates_from` 在 `date_from` 早于历史时返回最早 Bar，而不是空列表；非最早日期返回其前一根。
- 边界内批量请求按可用数量截断；支持注入 `from_date_none`、`from_date_raises`、`from_date_empty`。

新增/改写的关键测试：

| 测试 | 覆盖 |
| --- | --- |
| `TestRanges::test_ranges_returns_latest_and_oldest_per_timeframe` | 真实子进程 fixture 下五周期 known；验证调用 `copy_rates_from` 的日期是 candidate−1s、count=2，不是 1970 |
| `TestRanges::test_ranges_verifies_with_a_bounded_date_window_not_1970` | 明确断言不使用 1970 哨兵 |
| `TestRanges::test_an_empty_list_boundary_is_still_verified_known` | 空列表边界仍需日期窗口验证后才 known |
| `TestRanges::test_a_nonzero_probe_none_after_a_good_latest_is_oldest_unknown` | 有效位置出现瞬时 `None` 时降级 unknown，不伪造边界 |
| `TestRanges::test_a_nonzero_probe_exception_is_oldest_unknown_not_a_boundary` | 探测异常降级 unknown，不当作边界 |
| `TestRanges::test_last_error_does_not_decide_the_boundary` | `-1`/`0`/`10004` 都不单独决定边界 |
| `TestRanges::test_verification_none_is_unknown_not_known` | 验证 `None` → unknown |
| `TestRanges::test_verification_exception_is_unknown_not_known` | 验证异常 → unknown |
| `TestRanges::test_verification_empty_is_unknown_not_known` | 验证空 → unknown |
| `TestHistoryProbeBoundary::test_verification_older_bar_is_unknown` | 验证发现更早 Bar → unknown |
| `TestRanges::test_an_unbracketable_search_is_unknown_not_a_guessed_date` | 搜索无法收敛 → unknown，不猜日期 |
| `TestRanges::test_an_empty_latest_list_is_no_history` | 无 latest → `no_history` |
| `TestRanges::test_from_pos_none_is_not_silently_empty` | latest 读取 `None` 仍是 API 错误，不是空历史 |
| `TestReadOnlyCommands::test_ranges_oldest_unknown_still_outputs_latest_and_exits_zero` | CLI unknown 退出 0 且保留 latest |
| `TestReadOnlyCommands::test_ranges_oldest_probe_exception_is_unknown_not_a_failure` | CLI 探测异常退出 0、reason=probe_error |
| `TestReadOnlyCommands::test_ranges_verification_none_is_unknown_not_a_failure` | CLI 验证 `None` 退出 0、reason=verification_error |
| `TestReadOnlyCommands::test_ranges_latest_none_is_still_exit_three` | latest 失败仍退出 3 |
| `test_fake_copy_rates_from_returns_the_oldest_bar_before_history` | fixture 与真实 `copy_rates_from` 早于历史行为一致 |
| `test_fake_copy_rates_from_pos_truncates_a_batch_at_the_boundary` | 边界内批量按可用数量截断 |

结果：适配器 + CLI 定点测试 68 passed；A1 data tests 159 passed；全量 Python 274 passed / 10 skipped（FIX-02 为 258/10，新增 16 项）。未删除测试、未降低断言、未用跳过代替修复。

### 24.7 回归与 CI

| 项目 | 结果 |
| --- | --- |
| A1 data tests | 159 passed |
| 全量 Python | 274 passed / 10 skipped |
| Rust | `cargo fmt --all --check` 0；`cargo clippy --workspace --all-targets -- -D warnings` 0；`cargo test --workspace` 452 passed / 0 failed |
| Web | typecheck/lint/build 0；256 passed / 28 skipped |
| 集成 | `scripts/integration.ps1` 0，All integration stages passed |
| 真实 `ranges` | 退出 0，五周期 known（见 §24.5） |

代码提交 `54ef479` 的 CI：PR run `49054433947` success（02:04:42Z–02:10:41Z），push run `49054430802` success（02:04:39Z–02:10:00Z）。五个 Job：

| Job | PR run id | PR 结果 | push run id | push 结果 |
| --- | ---: | --- | ---: | --- |
| Web | 150890906539 | success | 150890895936 | success |
| Rust | 150890906593 | success | 150890896111 | success |
| Linux Rust | 150890906631 | success | 150890896072 | success |
| Python | 150890906679 | success | 150890896202 | success |
| End-to-end (real processes) | 150891820877 | success | 150891642719 | success |

报告提交会触发同等工作流重跑；本报告不把代码提交的 CI 冒充报告 HEAD 的 CI，最终报告 HEAD 的五个 Job 在交付答复中记录。

### 24.8 A1-D08 关闭依据

1. 真实 `ranges` 从退出 3 恢复为退出 0，五周期 `oldest_status=known`，且每根 oldest 都经过独立日期窗口验证。
2. `None` 仍不会被直接解释为历史边界；它只作为临时上界，最终必须由日期窗口确认。
3. 验证发现更早 Bar、验证返回 `None`/空/异常、候选探测失败时，一律 `unknown`，不返回伪造 oldest。
4. `unknown` 不丢弃 latest 或其他周期；latest 的真实失败仍退出 3，不会被 unknown 吞掉。
5. 新增测试覆盖 known/unknown/API error 三类 CLI 行为，以及 `last_error`、批量截断、验证窗口等边界条件。
6. 未改 Bar schema、UTC、逻辑哈希、分页、去重、revision、staging 语义；未删除或放宽既有测试。

因此 A1-D08 关闭。剩余限制登记为 A1-D09（P2）：早期历史的周期构成未验证，不能用 `oldest` 推断分钟级完整性；A3 用真实交易日历和多周期数据验收。

### 24.9 越权核对与剩余债务

- 未合并 PR #13、未修改 main、未创建第二个 PR、未 force push、未重写历史、未修改 Ruleset。
- 未修改 Rust、proto、engine-server、Web、CI；未新增 SQLite/DuckDB/消息队列/框架；未进入 A2/A3/M4-B。
- 未读取账户、余额、订单、持仓、交易历史；未调用交易 API；未登录新账户。
- 工作区仅保留两个既有未跟踪文档：`docs/M4_A_TECHNICAL_DESIGN.md`、`docs/PROJECT_STATUS_AND_ROADMAP.md`，本轮未修改。

剩余债务：A1-D01～A1-D05（P2）、A1-D09（P2，新增）、A1-D07（P3）；A1-D06、A1-D08 已关闭。
