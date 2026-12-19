# M4-A2-4 第一阶段离线验收对照

2026-12-19 · 基线 [main@342fdff](https://github.com/ILRI7512/quant-platform/commit/342fdffc307929fff7f9250a2e09057e96b2a095) · 本地分支 `m4-a2-4-offline`

**本地工程验证覆盖原 12 项中的 11 项。第 10 项只取得合成证据。** [原任务书 §11–12](M4-A2_TECHNICAL_DECISION.md#12-验收标准) 的真实跨月回填、增量、早期窗口及操作员签认仍待另行授权。没有接触生产 Store、连接真实 MT5、迁移历史报告或启动 A3。

## A2-3 收口

接受截至基线的分期工程交付及 F1–F5。保持 `a2-3.1.3`，未调整业务评级。方案 A 采用独立报告与当前 Store 快照核对。取消本阶段强制 manifest 月级质量回写，不建派生索引。月内占位字段不代表已执行质量检查，也不提供全月质量查询。原整体验收中其余未满足的项目继续保留。

| [已批准规则编号](M4-A2-3_B2_PHASE2.md#2-11-项决策的实施位置) | 本阶段裁决 |
| --- | --- |
| 01、02 | 保留基础缺口解释、结构校验和单边窗口纠错。取消本阶段父 ID 等追踪扩展，延期窗口外缺月改级。按实际缺失计数核对，展示明细可能截断。 |
| 03 | 非空交易样本须有可信时段、已完成且确定的日历枚举和正数预期及实测量。零预期单独核实休市，半根与完整收盘分开判读。 |
| 04、05、08 | 保留精确价格比较和现有量、点差规则。取消本阶段并行容差统计，延期 real 量统计、点差改级及跳价阈值。 |
| 06、07 | 每个目标周期独立核对覆盖，再显式指定所需配对，检查实比、参考不足和差异。按需分 UTC 月查询，取消内置月切片。保留严格权威行校验。 |
| 09 | 联合诊断与区间评级分开。风险命中和未命中均不能证明早期分钟完整。 |
| 10、11 | 沿用 JSON 判读、引擎版本和旧记录读取。延期严格退出，取消任意输出路径。只读脚本固定完整选项，禁止透传写开关及其缩写。 |

既有恢复预检、F6–F8 和其他 P2/P3 保留记录。若要对具体修订字段下结论，应比较旧新行。没有扩展预检权限、恢复机制或存量写入路径。

## 原 12 项证据

以下 Python 测试位于 [tests](../python/quant_runtime/tests/)。所有样本均在隔离目录构造。编号对应原条款，表内通过仅限所述范围。

| # | 结论 | 可复核的证据 |
| --- | --- | --- |
| 1 | 通过 | `test_data_store_cli.py::test_repeat_import_via_cli_is_unchanged` 对同一暂存文件重复导入，核查新增与修订均为零、清单字节不变、无孤立项及文件内容哈希一致。 |
| 2 | 通过 | `test_data_contract.py` 重复键拒绝、`test_data_store_import.py` 跨月分区与冲突校验。五周期跨月样本逐库核对首尾、行数及完整性。 |
| 3 | 通过 | `test_data_store_crash.py::test_writer_process_exit_at_commit_boundaries` 提交后读回两个月分别变更 close 和 tick_volume 的完整旧新行及清单所引用的修订。 |
| 4 | 通过 | `test_ingest_time_does_not_change_bar_or_dataset_hash` 与 `test_ingest_time_change_does_not_revision` 检查采集时间变化、哈希与零修订。 |
| 5 | 通过 | `test_data_store_cli.py::test_verify_single_file` 在无清单目录核验单文件，再破坏行逻辑哈希验证拒绝。另见 `test_data_store_schema.py` 和 `test_data_store_verify.py` 的列、页脚和内容哈希检查。 |
| 6 | 通过 | 两个月的写入子进程在第一个 generation、修订和清单发布前后退出。清单发布前保留原清单和原数据，发布后读到完整新快照。 |
| 7 | 通过 | 同一测试覆盖 7 个退出点，包括完整临时清单尚未发布的情形。验证残锁拒写、令牌解锁、预检、隔离路径和恢复后数据。临时残片由截短模拟，使用 `os._exit` 跳过清理。未模拟硬件掉电。 |
| 8 | 通过 | [单周期 inspect](../python/quant_runtime/tests/test_data_inspect.py) 在其他周期清单损坏时仍能独立查询。验证已提交月文件路径、文件内零基行号、generation、跨月、修订、毫秒与只读边界。 |
| 9 | 通过 | `test_independent_clocks_then_idempotent_publication` 和 `test_repeat_is_idempotent_and_does_not_overwrite` 检查独立创建时的内容哈希、ID、各自文件哈希和重复发布不改旧文件。 |
| 10 | **待真实窗口** | `test_data_early_history.py` 及对应 CLI 测试覆盖五周期日线样、部分命中与正常日内情况。需在授权环境核对终端原始行数、导入行数、证据及风险标记。独立联合诊断不会改变普通报告。 |
| 11 | 通过 | [Rust 测试](../crates/engine/tests/a2_parquet.rs) 独立解码 [Python 写出的两行样本](../crates/engine/tests/fixtures/a2_synthetic.parquet)，核对 16 列、11 个页脚字段、UTC 毫秒、空点差、64 位量和已知哈希值。[Python 测试](../python/quant_runtime/tests/test_data_store_rust_fixture.py) 固定页脚时钟重建样本并逐字节比对。 |
| 12 | 通过 | 新入口仅查询，未增加服务、交易 API 或 Rust 生产读写路径。`cargo tree --locked --workspace --edges normal,build` 无 Parquet、Arrow 或 Zstd。仅开发依赖 `parquet =59.3.3`，关闭默认特性，仅启用 Zstd。 |

## CLI 判读与重复更新验收

- `inspect` 复用严格单周期快照。窗口和条数只限输出，仍需有权读取该周期全部已提交月份和修订。只在受控根目录使用，局部授权时用获准的隔离样本。见[参数及返回值](DATA_SCHEMA.md#inspect-committed-bars-m4-a2-4)。
- `quality report` 退出 0 仅表示已生成报告。检查质量五态、错误、样本量、覆盖和配对证据。历史核验另查指定 ID、检查数和绑定。绑定 `MATCH` 说明输入匹配，联合诊断 `MATCH` 提示可疑日线样。缺证和未解释差异仍需处理。
- `backfill` 默认仅暂存，显式 `--store` 后检查嵌套导入结果。无清单的 `update` 可以只写暂存。即使 `update --dry-run` 也取数。上述行为用模拟适配器核对，未连接真实终端。
- **2026-12-19 已批准将重复更新的“0 写入”按权威数据零变更验收。** 允许正常写入暂存文件以及创建和释放临时锁。空返回退出 4，不能计作重复更新通过。
- `test_data_cli.py::TestStoreCli::test_increment_then_repeat_writes_only_staging` 先新增一根并修订一根，再重复取得相同的非空重叠数据。检查 `authoritative=true`、`store_import.status=unchanged`、零新增、零修订、空影响月份、清单版本及全部权威文件字节和修改时间不变。

## 本地实测

Windows、Python 3.13.5、PyArrow 26.0.1、Rust 1.97.1、Node.js 24.15.0。显式使用当前检出的 `python/quant_runtime/src`，临时根目录与已安装的其他检出隔离。

| 验证 | 结果 |
| --- | --- |
| CLI、崩溃、互操作样本专项 | 139 通过，含 38 项 inspect |
| Python 离线全量 | 1,231 通过，10 项需要引擎的测试跳过 |
| Rust | 格式、全工作区严格 Clippy、全目标构建通过，工作区 453 通过 |
| Web 离线 | 类型、lint、构建通过，256 通过，28 跳过。测试环境有本机 3000 端口连接拒绝日志 |
| [集成脚本](../scripts/integration.ps1) | 退出 0。Python 1,241 通过，鉴权 10 通过。Web 常规 277 通过、7 跳过，日志淘汰 2 通过，硬退出重启后 21 通过、5 跳过，鉴权 24 通过、2 跳过。不同模式的结果有重叠 |

首次受限环境的 Windows `tasklist` 被拒绝，进程存活断言失败。正常权限下原用例与完整脚本均通过，未更改断言。复审复现 Windows 较早采集时间输出异常，已改为仅在 `inspect` 使用整数毫秒 UTC 格式化并回归。尚未执行远端 CI。

另用临时样本对照以下工程结果。数据来自测试构造函数，使用含周末的全天合成日历，与券商时段无关。

- UTC 2026-01-29 至 02-05 左闭右开。M1、M5、M15、H1、H4 分别为 10,080、2,016、672、168、42 根。两月重复导入无变更，跨月定位核对成功。四个高周期各与 M1 比较，实比共 2,898 根，无参考不足或不一致。五周期联合诊断为 `NO_MATCH`，分钟完整性仍为 `UNKNOWN`。
- 2026 年 1 月连续合成 M1 共 44,640 根，单次本地导入耗时 2.77 秒，核验 1.00 秒，单文件 2,113,634 字节，进程峰值工作集 216,768,512 字节。导入计时从暂存已生成开始，峰值包含样本构造。仅作离线观察，不设性能阈值。

下一步需独立批准真实终端、数据读取范围和隔离临时根写入。按[操作员清单](M4-A2-3_CALENDAR_OPERATOR_MATERIALS.md)先冻结事件预期，再执行真实跨月一周、增量与重复、早期窗口及月度性能核验。五周期真实日历仍为 `PENDING_OPERATOR`，分钟完整性仍为 `UNKNOWN`。
