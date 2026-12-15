# M4-A2 技术决策与实施任务书

**2026-12-15 状态更新**　A2-1、A2-2 及 A2-3.1 至 3.3 已合入 main。A2-3 分期工程结论已接受，整体验收仍保留。已批准第一批只读规则对齐及确定性口径修订。A2-4 尚未启动。

本文保留原始设计基线及未获修订的目标。已批准的确定性口径见 §8.6、§11 与 §12 第 9 项。其他设计差异见[阶段验收报告](M4-A2-3_ACCEPTANCE_REPORT.md)。第一批实际边界见[只读规则对齐报告](M4-A2-3_READONLY_ALIGNMENT_REPORT.md)和[数据契约](DATA_SCHEMA.md)。A2-1 和 A2-2 的交付记录仍见附录 D、E。

仓库：`ILRI7512/quant-platform`  
本地工作区：`D:/A-lianghua/quant-platform-post-migration-verify`  
基线：`bb4e505eb9245319f45a317ecc85ffc46fa5a9c3`（A2-1 设计基线；PR #14 squash 合并后的 main 为 `b3430045cd4e5f176108ea1e4c097e09c37368de`，A2-2 从该提交开始）
工作树：A2-2 代码/测试/文档改动，另有两个既有未跟踪文档 `docs/M4_A_TECHNICAL_DESIGN.md`、`docs/PROJECT_STATUS_AND_ROADMAP.md`。

---

## 0. 结论摘要

| 决策 | 结论 |
| --- | --- |
| 权威写入者 | **Python + pyarrow 单一写入者**；Rust 只读，不参与权威写入 |
| 权威格式 | 标准 Parquet（Apache Parquet），非 NDJSON、非 SQLite、非 DuckDB 文件 |
| 分区 | 按 `source/symbol/timeframe/schema_version/年/月`，**月分区**，单文件不跨月 |
| 提交模型 | 新 Parquet generation 先落盘，revision 文件再落盘，**manifest 最后原子替换**；manifest 是唯一提交记录 |
| 幂等键 | `(source, symbol, timeframe, timestamp)`；逻辑哈希排除 `ingest_time` |
| revision | 同键业务内容变化才构成 revision；旧值/新值写入不可变 revision JSON，manifest 只引用 |
| 质量状态 | `PASS / PASS_WITH_WARNINGS / INCOMPLETE / INVALID / UNKNOWN`，启发式休市不得伪装成已校验日历 |
| A1-D09 | 识别并保留证据，标记 `early_history_daily_like` 与 `minute_completeness=UNKNOWN`；不删除、不合成、不用 M1 聚合冒充高周期权威数据 |
| A2 拆分 | A2-1 存储与 Manifest；A2-2 恢复、并发与 CLI 写路径；A2-3 质量与多周期；A2-4 真实验收、文档与互操作 |
| 实施建议 | **批准进入 A2-1**；A2-2～A2-4 分阶段授权，不在本轮自动启动 |

---

## 1. 当前代码现状

### 1.1 仓库与依赖基线

- Python 包：`python/quant_runtime`，`requires-python = ">=3.11"`（`pyproject.toml:10`）。
- 核心依赖：`grpcio>=1.60`、`protobuf>=4.25`（`pyproject.toml:12-15`）。
- 可选依赖：`mt5 = ["MetaTrader5==5.0.6231"]`（`pyproject.toml:20`）；`test` 含 pytest、pytest-asyncio、grpcio-tools（`pyproject.toml:21-29`）。
- 当前 **没有 pyarrow 依赖**，也没有 Parquet 读写代码。
- `.gitignore:31` 已忽略 `/data/`；真实行情数据不会误入 Git。
- 本地当前没有 `data/` 目录；本轮不创建。

### 1.2 Bar 契约

文件：`python/quant_runtime/src/quant_runtime/data/contract.py`

| 位置 | 内容 |
| --- | --- |
| `contract.py:35` | `SCHEMA_VERSION = 1` |
| `contract.py:38-39` | `SOURCE = "exness-mt5"`、`SUPPORTED_SYMBOL = "XAUUSDm"` |
| `contract.py:76-93` | `@dataclass(frozen=True, slots=True) class Bar`：`schema_version, source, symbol, timeframe, timestamp, close_time, open, high, low, close, tick_volume, real_volume, spread_points, synthetic, ingest_time` |
| `contract.py:95-97` | `Bar.key = (source, symbol, timeframe, timestamp)` |
| `contract.py:99-117` | `to_json_dict()`：staging 的 UTC 字符串表示，固定键序 |
| `contract.py:121-128` | `Revision`：key、changed fields、前后 ingest_time、前后 hash、前后完整 Bar |
| `contract.py:131-140` | `MergeResult`：bars、inserted、unchanged、revisions |

关键语义：

- `validate_bar`（`contract.py:162`）要求 schema 1、source/symbol 精确、timeframe 在五周期内、timestamp 对齐、`close_time = timestamp + timeframe_ms`、价格为正且 high/low 一致、volume/spread 非负、synthetic 为 bool。
- `normalize_rates`（`contract.py:246`）在单个响应内折叠完全相同的重复行；**内容冲突的重复行直接抛 `INVALID_BAR`**，不会静默保留一条。
- `bar_content_hash`（`contract.py:308-326`）对 schema/source/symbol/timeframe/timestamp/close_time/4 个价格/tick_volume/real_volume/spread 存在性与值/synthetic 做 SHA256；**排除 `ingest_time`**。
- `dataset_content_hash`（`contract.py:347-353`）对按 `Bar.key` 排序后的逐 Bar 哈希再做 SHA256，返回 `sha256:<hex>`。
- `merge_bars`（`contract.py:356-408`）：同键同内容保留旧 `ingest_time`、计为 unchanged；同键内容变化时新行胜出，生成 `Revision`，记录 changed fields 与前后完整 Bar；新键插入。该函数是 A2 幂等/revision 的现成基础，不应重写语义。

### 1.3 NDJSON staging

文件：`python/quant_runtime/src/quant_runtime/data/staging.py`

| 位置 | 内容 |
| --- | --- |
| `staging.py:36` | `default_data_root()`：`QUANT_DATA_ROOT` 或 `data` |
| `staging.py:52` | `ensure_untracked_destination`：拒绝 Git 仓库内未被忽略的路径 |
| `staging.py:87` | `staging_path`：`<root>/staging/<source>/<symbol>/<timeframe>/<fromstamp>_<tostamp>.ndjson` |
| `staging.py:139` | `stage_bars`：先算 dataset hash，再写 header/rows/complete footer 到 `.tmp.<pid>`，flush + fsync 后 `os.replace`；异常删除临时文件 |
| `staging.py:218` | `inspect_staging`：校验 header schema、footer 完整、行数/哈希与 header/footer 一致 |
| `staging.py:272` | `read_staging`：拒绝不完整文件 |
| `staging.py:310` | `select_latest_staging`：按最新最后 Bar 时间、requested_to、文件名决定，不用 mtime；返回候选与依据 |

staging 的性质：**可检查的中间产物，不是权威存储**。它没有 revision 链、没有 manifest、没有跨运行提交语义；重复同一范围会覆盖同一路径。A2 必须保留 staging 作为审计/离线导入输入，但不能把 staging 当权威数据。

### 1.4 分页与空区间分类

文件：`python/quant_runtime/src/quant_runtime/data/backfill.py`

- `DEFAULT_PAGE_SPAN_MS = 7 days`、`DEFAULT_MAX_PAGES = 10_000`、`MAX_BARS = 5_000_000`。
- `collect_range`（`backfill.py:45`）：按页取 `[start, end]`，一 Bar 重叠，按 key merge；空页视为继续推进而非结束；返回 `RangeFetch`（bars、pages、empty_pages、inserted、unchanged、revisions、empty、first_observed、last_observed）。
- `classify_empty`（`backfill.py:150`）：保守分类 `future_range / history_exhausted / weekend_closure_heuristic / source_unavailable / empty_result`，明确是启发式，不是交易日历证明。

### 1.5 CLI

文件：`python/quant_runtime/src/quant_runtime/data/cli.py`

| 命令 | 行为 | 是否写盘 |
| --- | --- | --- |
| `doctor` | 终端、包、symbol、连接、maxbars、范围探测 | 否 |
| `ranges` | 五周期 latest/oldest，oldest 经日期窗口验证；unknown 不整体失败 | 否 |
| `backfill` | 拉取范围并写完整 NDJSON staging | 是（仅 staging） |
| `update` | 读取最新完整 staging，重取一 Bar 重叠，merge 后重写整个累积范围为新的 staging | 是（仅 staging） |

`update` 当前以 staging 为“上一状态”，不是权威存储；`backfill.py:248-258` 的 `merge_bars` 只用于 staging 累积。A2 必须让 `update` 以 manifest 的 last bar 为权威起点，而不是继续依赖 staging 选择。

退出码（`errors.py` 与 `cli.py:279-294`）：2 参数/配置，3 MT5/终端/symbol/API，4 空/无效/schema，5 超时，6 staging/子进程。A2 将 6 扩展为存储完整性/manifest/hash 不一致，新增 7=锁冲突；保留既有码语义。

### 1.6 测试现状

已存在的数据层测试（本轮只读核对，不修改）：

- `test_data_contract.py`：UTC/对齐/OHLC/非正价格/负 volume/负 spread/null spread/close_time/schema/symbol/重复冲突/排序/`ingest_time` 不影响哈希/价格变化影响哈希/spread presence 影响哈希/重复导入幂等/变更行 revision/merge 不改原序列/JSON roundtrip。
- `test_data_staging.py`：header/rows/footer、升序、空数据 footer、缺 footer、截断行、哈希不符、拒绝不完整、重复写逻辑哈希一致、不同 ingest_time 逻辑哈希一致、内容变化哈希变化、路径确定性、Git 忽略规则。
- `test_data_staging_selection.py`：mtime 不压过市场时间、跳过不完整、请求 to 的确定性 tie-break、空文件不作 baseline、symbol/timeframe/source 隔离。
- `test_data_pagination.py`：单页、多页重叠去重、空页不结束、一 Bar 重叠、max_pages 硬错误、中途失败不返回部分结果、None 不当历史结束、参数校验、周末/工作日/未来分类。
- `test_data_weekend.py`：空成功、跨周分页、重复周末回填逻辑一致、周一开盘对齐、空 vs API 失败、已知历史内空区间、oldest 前历史耗尽、latest 后源缺口。
- `test_data_cli.py`：只读命令不写、backfill 只写完整 staging、重复 backfill 稳定、update 无 staging 参数错误、第二次相同重叠无 revision、跨运行 close 变化可观察 revision、unsafe root。
- `test_data_mt5_adapter.py` / `test_data_proc.py`：只读 allowlist、子进程超时/崩溃/无孤儿。

**缺口**：没有任何 Parquet、manifest、文件锁、原子提交、revision 文件、数据质量、跨周期校验测试。A2 的测试必须新增，不能把 staging 测试当作存储测试。

### 1.7 Rust 与旧文档现状

- `Cargo.toml:3-10` workspace 六个 crate；`Cargo.toml:18-68` 依赖只有 tonic/prost/tokio/serde/tracing/sysinfo 等，**没有 arrow / parquet / polars / duckdb**。
- `docs/DATA_SCHEMA.md:3` 明确 “design only”；`DATA_SCHEMA.md:175-189` 的 bars schema 只有 timestamp/OHLC/volume/spread/synthetic，**没有** schema_version/source/symbol/timeframe/close_time/tick_volume/real_volume/ingest_time/logical_hash。它不能直接作为 A2 文件 schema。
- `docs/M4_A_TECHNICAL_DESIGN.md` 是 A1 前的未跟踪提案，其 §8/§9 提出 Parquet + manifest，但 §16.2 把 “no revision history” 登记为债务；这与本任务要求的旧值/新值可追溯冲突。本文取代该提案中 A2 相关部分。
- `docs/DATA_SCHEMA.md:19-21` 提出 SQLite 存 runs/orders/fills、DuckDB 读 Parquet；A2 仍不引入 SQLite/DuckDB，理由见 §2.3 / §5.5。A2-1 需要把 `DATA_SCHEMA.md` §3 更新为本文 schema（文档修改，不是本轮）。

---

## 2. Rust 与 Python 存储方案对比

### 2.1 方案 A：Python + pyarrow

**集成路径**

- MT5 官方 Python API 只能在 Python 进程调用；现有 `Mt5Client` 已把终端调用隔离在子进程，父进程拿到规范化 `Bar`。
- 父进程即 `quant-data` 进程，已经在做分页、去重、merge、staging；在同一进程加 Parquet 写入，不需要新的跨语言边界。
- 读取也由同一个 Python store 模块完成；Rust 后续用标准 Parquet reader 直接读文件，不需要 Python 参与。

**能力**

- pyarrow 提供完整 Parquet 写入/读取、Arrow schema、分区、row group、zstd、统计信息、footer metadata。
- 原子写可用 `tmp + fsync + os.replace`；Windows 同卷替换可用。
- 测试容易：pytest + temp_path，无需终端、无需 Rust 编译。

**成本**

- `pyarrow==26.0.1`：Apache-2.0；PyPI cp313 win_amd64 wheel 28,989,592 bytes（约 29 MB 压缩包）；无运行时 `requires_dist`；要求 Python >=3.11，与项目一致。
- 安装体积/时间是可量化的主要成本；作为可选 `data` extra 可以避免所有 gRPC 客户端安装它。
- 版本固定后文件字节可复现；跨 pyarrow 版本字节可能不同，用逻辑哈希区分“数据相同”与“文件字节相同”。

**风险**

- 大文件写入内存峰值；通过按月、按 row group、一次性写一个 month 控制。
- Windows 上读者持有 manifest 时 `os.replace` 可能失败；用 generation 文件 + 重试 + 明确 `StoreBusy` 处理，旧 manifest 保持有效。

### 2.2 方案 B：Rust + arrow-rs / parquet

**可选集成路径及代价**

1. **Rust 独立写入进程**：Python 把 staging NDJSON 路径交给 Rust 子进程，Rust 读 NDJSON、写 Parquet、更新 manifest。代价：新增 Rust 二进制、arrow/parquet 依赖、跨进程协议、错误码映射、两套校验逻辑；Python 与 Rust 都可能成为写入者，违反“不允许两个权威写入者”。
2. **PyO3 嵌入**：Rust 编译为 Python extension，Python 调用 Rust 写入。代价：maturin/构建链、PyO3 依赖、GIL/异常/内存边界、Windows 构建复杂度、CI 交叉编译；为了写一个 Parquet 文件引入长期二进制兼容负担。
3. **Rust 重写 MT5 适配器**：不可行，MT5 官方 API 只有 Python 包。
4. **只在 Rust 侧读取**：这是合理且低成本的；A2 不需要 Rust 写入即可满足“Rust 后续直接读取”。

**成本量化**

- 新增 `arrow` + `parquet` crate 及传递依赖，首次编译时间显著增加（分钟级），CI Rust job 变慢；需要固定 crate 版本并处理 Arrow/Parquet 类型映射。
- 若走 PyO3，额外需要 `pyo3`、构建脚本、wheel 平台矩阵；对一个本地单机项目是明显过度设计。
- 若走独立进程，需要定义“谁持有 manifest 锁”“失败如何回滚”“revision 谁写”，实际上把 A2 最重要的一致性逻辑复制到第二语言。

### 2.3 唯一推荐：方案 A（Python + pyarrow），Rust 只读

**决策理由（按优先级）**

1. **复用现有入口**：MT5 读取、Bar 契约、分页、merge、staging 全在 Python；写入放在同一进程，边界最少。
2. **单一权威写入者**：Python store 是唯一写 manifest/Parquet 的组件；Rust 只读，避免双写和双套 revision 逻辑。
3. **标准格式保留 Rust 读取能力**：Parquet 是语言中立的；Rust 后续用 `parquet`/arrow-rs 直接读，不需要 PyO3 或进程协议。
4. **正确性优先**：原子提交、锁、revision 文件、崩溃恢复都在一个语言内实现，测试可用 pytest + 临时目录完成，不依赖终端或 Rust 编译。
5. **成本可接受**：pyarrow 29 MB wheel 是唯一明显增量；作为可选 extra，gRPC 客户端不必安装。Rust 写入带来的跨语言复杂度远大于这个成本。

**明确拒绝**

- 不建立 Python 与 Rust 两套平行权威存储。
- 不在 A2 引入 PyO3。
- 不在 A2 让 Rust 写 manifest 或 Parquet。
- 不因为“Rust 是核心语言”而把批量文件写入搬到 Rust；核心语言不等于每个 IO 路径都必须用 Rust。

**Rust 互操作验收**

A2-4 增加一个 **dev-only、只读** 的 Rust 集成测试或示例：用 `parquet` crate 读取 A2 生成的 fixture 文件，断言 schema 映射和行数。该依赖只用于测试，不进入生产二进制；若审查认为 dev-dependency 也不应引入，则降级为手工验证并登记 P2 债务，但不能声称已自动证明。

---

## 3. 权威存储落点与分层

### 3.1 分层

| 层 | 位置 | 职责 | 生命周期 | 权威性 |
| --- | --- | --- | --- | --- |
| L0 MT5 原始读取 | 子进程内存/numpy | 终端返回的原始 rates；规范化前 | 一次调用 | 否，不落盘 |
| L1 NDJSON staging | `data/staging/...` | 可检查的规范化批次、离线导入输入、审计 | 保留，可重放/覆盖同范围 | 否 |
| L2 Parquet | `data/market/...` | 权威 Bar 数据，按月 generation | 长期；旧 generation 保留 | **是** |
| L3 Manifest | 每个 symbol+timeframe 一个 `manifest.json` | 提交记录、当前 generation 指针、质量摘要、revision 引用 | 每次提交原子替换 | **是（提交记录）** |
| L4 Revision 文件 | `.../revisions/<txn>.json` | 旧值/新值、changed fields、证据 | 不可变，长期保留 | 审计权威（不参与行情读取） |
| L5 质量报告 | 按需生成，`report --output` 可写 | 派生质量结论 | 可重建 | 否（派生） |

### 3.2 禁止

- 不把 staging 当权威数据；staging 无 revision 链、无 manifest、无提交记录。
- 不让 manifest 指向未完成写入的 Parquet。
- 不在 A2 引入 SQLite/DuckDB 作为必需写入路径；manifest 足够表达当前对象。
- 不建立第二套 Parquet 目录或第二写入者。

### 3.3 为什么不是 SQLite / DuckDB

- A2 的对象只有 Bar 文件和 manifest；没有 runs/orders/fills/plugin registry 这些需要事务的可变关系数据。
- SQLite 作为“只存 manifest”的替代会引入数据库文件、迁移和备份问题，却没有查询收益。
- DuckDB 是读取工具，不是写入格式；可以在 A3 以后作为可选分析 reader，不进入 A2 依赖。
- 月度 Parquet + JSON manifest 已能满足单周期读取、范围查询、增量更新、单文件校验和失败恢复。

---

## 4. Parquet Schema

### 4.1 文件级 schema（parquet_schema_version = 1）

文件列与 A1 `Bar` 契约一一对应，另加每行 `logical_hash`。列名保持 A1 名称，避免两套字段名。

| 列 | Arrow / Parquet 类型 | Null | 单位/约束 |
| --- | --- | --- | --- |
| `schema_version` | `uint16` | 否 | 必须为 1（A1 Bar 契约版本） |
| `source` | `string`（dictionary） | 否 | `exness-mt5` |
| `symbol` | `string`（dictionary） | 否 | `XAUUSDm` |
| `timeframe` | `string`（dictionary） | 否 | `M1/M5/M15/H1/H4` |
| `timestamp` | `timestamp[ms, UTC]` | 否 | Bar 开盘时间；语义即 `timestamp_utc_ms`；必须按周期对齐 |
| `close_time` | `timestamp[ms, UTC]` | 否 | `timestamp + timeframe_ms` |
| `open` | `float64` | 否 | >0，有限 |
| `high` | `float64` | 否 | >0，有限，>= open/close/low |
| `low` | `float64` | 否 | >0，有限，<= open/close/high |
| `close` | `float64` | 否 | >0，有限 |
| `tick_volume` | `int64` | 否 | >=0 |
| `real_volume` | `int64` | 否 | >=0 |
| `spread_points` | `int32` | 是 | 缺失为 null；存在时 >=0；单位是 points，不是价格 |
| `synthetic` | `bool` | 否 | 真实数据必须 false；true 只允许 fixture/显式合成 |
| `ingest_time` | `timestamp[ms, UTC]` | 否 | 本次写入/修订时间；不参与逻辑哈希 |
| `logical_hash` | `fixed_size_binary[32]` | 否 | `bar_content_hash(bar)` 的 32 字节 SHA256；与 A1 算法完全一致 |

说明：

- `timestamp` / `close_time` 在 Parquet 中用逻辑 timestamp；物理值是 int64 UTC epoch 毫秒。若下游需要整数，可直接 `cast`，不改变语义。
- `logical_hash` 是新增列，但不改变 A1 Bar 的业务字段；它由现有 `bar_content_hash` 计算，排除 `ingest_time`，也排除自身。
- **不增加行级 `revision` 列**。revision 是“文件/数据集级提交事件”，由 manifest + revision 文件表达；行级 revision 计数没有消费者，且会让“业务内容相同但 revision 不同”产生无意义字节差异。若未来需要行级审计，用 revision 文件按 key 查询，不靠列。
- `schema_version` 仍是 A1 Bar 的 1；文件格式版本单独用 `parquet_schema_version=1`，不把两个版本号混为一个。

### 4.2 文件 footer metadata

每个 Parquet 文件写入以下 key（不进入行数据）：

| Key | 值 |
| --- | --- |
| `quant.parquet_schema_version` | `1` |
| `quant.bar_schema_version` | `1` |
| `quant.source` | `exness-mt5` |
| `quant.symbol` | `XAUUSDm` |
| `quant.timeframe` | `M1` 等 |
| `quant.month` | `2026-11` |
| `quant.generation` | 整数，从 1 开始 |
| `quant.rows` | 行数 |
| `quant.content_hash` | `dataset_content_hash(rows)`，`sha256:<hex>` |
| `quant.writer` | `quant-runtime <version> / pyarrow <version>` |
| `quant.created_at` | RFC3339 UTC |

footer 的 `content_hash` 是防御性的：manifest 记录的文件 SHA 与 footer 逻辑哈希同时校验，单靠篡改 manifest 不能让错误数据通过。

### 4.3 Schema 演进

- A2 只写 `parquet_schema_version=1`、`schema_version=1`。
- 未来 v2：写到 `v2/...` 新目录，manifest 的 `schema_version` 升为 2；v1 文件保留可读，不做原地迁移。
- reader 遇到未知 `parquet_schema_version` / `schema_version` 必须拒绝，不得猜测列。
- 允许未来新增 nullable 列并保持旧列语义；新增列必须有默认/null 语义和迁移说明。A2 不预留空列。

### 4.4 与 A1 契约的兼容

- 现有 `Bar`、`bar_content_hash`、`dataset_content_hash`、`merge_bars` 不改语义；A2 store 直接复用。
- 不改变 `close_time` 派生、UTC 对齐、五周期、source/symbol 约束。
- `spread_points` 仍可 null；Parquet nullable int32 与 A1 一致。
- `synthetic` 仍为 bool；真实数据写入时由 adapter/import 保证 false，quality 对 true 行报警。
- A2 不修改 MT5 adapter；只在 store/import 层消费现有 `Bar`。

---

## 5. 目录与分区

### 5.1 目录

```
data/
  market/
    exness-mt5/
      XAUUSDm/
        M1/
          manifest.json
          v1/
            2026/
              2026-11.g0001.parquet
              2026-12.g0001.parquet
              2026-12.g0002.parquet   # 当前 generation（示例）
          revisions/
            2026-12-13T02-45-08Z-4f2a1c.json
        M5/
          manifest.json
          v1/...
          revisions/...
        M15/...
        H1/...
        H4/...
  staging/
    exness-mt5/XAUUSDm/M1/...
```

- `manifest.json` 在 timeframe 根，是当前 schema 的提交记录；`v1/` 是 schema 版本目录。
- 未来 v2 使用 `v2/`，manifest 更新 `schema_version`；v1 保留。
- `revisions/` 与 `v1/` 同级；revision 文件不属于行情读取路径，但属于审计与 verify 范围。
- 不创建按日目录；月分区足够避免小文件。
- 路径全部相对 timeframe 根写入 manifest，避免机器绝对路径泄露。

### 5.2 分区粒度

- 一个文件 = 一个 `source/symbol/timeframe/schema_version/月`。
- 不跨月；不按日；不按年（年会强迫追加时重写整年）。
- 单文件目标：M1 一个月约 2 万～3 万 Bar，zstd 压缩后约 0.3～1.5 MB；其他周期更小。该数字是设计目标，A2-4 用真实数据记录实际大小。
- 若某月异常超过 64 MB（当前数据形态不应发生），不自动拆日；先记录 P2，评估半月中旬切分，避免引入小文件。

### 5.3 Row group / 压缩

- `compression = zstd`，`compression_level = 3`。
- `row_group_size = 65536`（一个月 M1 通常一个 row group；不为小文件制造大量 row group）。
- `write_statistics = True`（时间/价格 min-max，供后续 predicate pushdown）。
- `use_dictionary = True` 用于 source/symbol/timeframe/synthetic 等低基数列。
- `data_page_version = "1.0"` 固定字节行为。
- `write_page_index = False`（A2 没有消费者；避免额外字节）。
- 未来若按月文件增长到多 row group，row group 目标仍是 64k 行；不按 Bar 数切文件。

### 5.4 文件命名

`<YYYY>-<MM>.g<NNNN>.parquet`

- `NNNN` 从 `0001` 开始，每次该月产生新文件递增；当前 generation 由 manifest 指向。
- 旧 generation 不删除、不覆盖；因此读者永远能打开 manifest 指向的文件。
- 不用 UUID 作为文件名；generation 可排序、可审计、可预测。
- manifest 中 `path` 形如 `v1/2026/2026-12.g0002.parquet`。

### 5.5 增量如何落盘

- 新增/修订影响某月：写该月新 generation（全月重写），旧 generation 保留。
- 不影响某月：不写该月文件。
- 跨多月的命令：所有受影响月的新 generation 先落盘，最后一次性提交 manifest（§6.4）；任一失败不提交任何 manifest 变更。
- 读取：manifest → 选月 → 只读相交文件 → 按 timestamp 范围过滤；旧 generation 不会被读，除非显式 `--generation` 审计。

---

## 6. 幂等与 Revision

### 6.1 三个哈希，不混淆

| 名称 | 计算对象 | 是否含 ingest_time | 用途 |
| --- | --- | --- | --- |
| 行 `logical_hash` | 单 Bar 业务字段（A1 `bar_content_hash`） | 否 | 判断同键内容是否变化；幂等 |
| 文件 `content_hash` | 文件内所有 Bar 的 `logical_hash` 排序后 SHA256（A1 `dataset_content_hash`） | 否 | 判断文件逻辑内容是否相同；重复导入比较 |
| 文件 `sha256` | 磁盘字节（含压缩、footer、ingest_time、writer 版本） | 是（间接） | 文件完整性；manifest 校验 |
| `store_content_hash` | 各月 `content_hash` 按月份排序后 SHA256 | 否 | 跨文件/跨 writer 的整库逻辑比较 |

**禁止**：用文件 `sha256` 判断“数据是否相同”；用 `content_hash` 判断“字节是否相同”。

### 6.2 幂等键与批次规则

- Bar 身份键：`(source, symbol, timeframe, timestamp)`。
- 批次先做：
  1. 逐 Bar `validate_bar`；
  2. `strict_sorted_unique`（升序、无重复）；
  3. 同键不同内容的批内冲突 → **整批拒绝**，错误码 `REVISION_CONFLICT_IN_BATCH`，不进入 merge、不写文件。理由：同一轮 MT5 响应/同一批次内出现两个不同版本，是源数据矛盾，不是跨运行 revision。
- 通过后再与权威月数据 `merge_bars`：
  - 同键同 `logical_hash`：unchanged；保留旧 `ingest_time`；不写。
  - 同键不同 `logical_hash`：revision；新值胜出；记录旧/新完整 Bar；写 revision 文件；该月重写。
  - 新键：inserted；写该月。
- 跨运行同内容、不同 `ingest_time`：`logical_hash` 相同 → unchanged；不写、不产生 revision、不 bump manifest revision。
- 重复运行相同回填：所有 Bar unchanged → 不写任何 Parquet、不写 revision、不写 manifest；输出与首次相同（除运行时间字段）。这是“确定性”的定义。

### 6.3 Revision 文件

**为什么不在 manifest 里塞完整旧/新值**：manifest 是高频重写的提交记录；完整 revision 值会让 manifest 无界增长，且 manifest 损坏会丢失全部历史。把 revision 明细放入不可变 JSON 文件，manifest 只存引用，既保持原子提交，又保留可追溯性。

路径：`.../<timeframe>/revisions/<txn_id>.json`

`txn_id` 建议：`<UTC yyyy-mm-ddTHH-MM-SSZ>-<content-derived 8 hex>`，例如 `2026-12-13T02-45-08Z-4f2a1c3d`。同一内容/同一前态的重复提交不会产生新文件（因为无变化），所以不需要严格内容寻址；但 txn_id 必须唯一、可排序、无路径分隔符。

结构：

```json
{
  "revision_schema_version": 1,
  "revision_id": "2026-12-13T02-45-08Z-4f2a1c3d",
  "source": "exness-mt5",
  "symbol": "XAUUSDm",
  "timeframe": "M1",
  "committed_at": "2026-12-13T02:45:08.000Z",
  "command": "import",
  "staging": {
    "path": "staging/exness-mt5/XAUUSDm/M1/....ndjson",
    "content_hash": "sha256:..."
  },
  "entries": [
    {
      "key": ["exness-mt5", "XAUUSDm", "M1", 1796083200000],
      "fields": ["close", "tick_volume"],
      "previous_hash": "sha256:...",
      "new_hash": "sha256:...",
      "previous": { "schema_version": 1, "source": "exness-mt5", "...": "完整旧 Bar JSON" },
      "new": { "schema_version": 1, "source": "exness-mt5", "...": "完整新 Bar JSON" }
    }
  ]
}
```

规则：

- `entries` 只包含 revision，不包含 inserted/unchanged。
- 旧/新 Bar 用 `Bar.to_json_dict()` 的固定键序，UTC 字符串；不写账户、登录、服务器、终端路径。
- revision 文件写入顺序：在 manifest 之前；未提交的 revision 文件是 orphan，不参与读取，只由 `recover` 报告/隔离。
- manifest 的 `revision_files[]` 引用 `revision_id/path/sha256/entries`；`verify` 校验文件 SHA 与 entry 的 hash 链。
- revision 文件永不修改；同一 key 的多次 revision 形成链（上一次 new_hash == 下一次 previous_hash），由 `verify --revisions` 检查连续性。

### 6.4 提交顺序（单次写入事务）

事务边界：一次 `import` / `backfill` / `update` 命令所触及的全部月份；要么全部提交，要么全部不提交（旧 manifest 保持不变）。

1. 获取 `symbol+timeframe` 写锁（`O_CREAT|O_EXCL`，内容含 pid、started_at）。
2. 读取当前 manifest；校验其引用的所有文件存在、SHA/schema/rows/first/last/content_hash 通过。任一失败：拒绝写入（`MANIFEST_INVALID` / `FILE_INTEGRITY`），不“修复后继续”。
3. 拉取/读取数据，逐 Bar 校验，批内冲突拒绝；与权威月数据 merge；计算每月的 inserted/revisions。
4. 对每个受影响月：
   - 生成新 generation 文件到 `<month>.g<NNNN>.parquet.tmp.<pid>`；
   - 写 Arrow table，`flush` + `fsync` + `close`；
   - 计算文件 SHA256；
   - `os.replace` 到最终 generation 路径（不覆盖旧 generation）。
5. 若有 revision：写 `revisions/<txn_id>.json.tmp.<pid>`，fsync，rename；计算 SHA256。
6. 构造新 manifest（内存中）：更新受影响月 entry、追加 `revision_files` 引用、bump `manifest_revision`、更新 `last_committed_at`/totals/quality 摘要。
7. 写 `manifest.json.tmp.<pid>`，fsync，close，`os.replace` 到 `manifest.json`。
8. 释放锁。

**manifest 最后写**，因此不会指向未完成文件；任何 4/5/6 失败都只留下 orphan，旧 manifest 仍指向完整旧 generation。7 的 rename 是提交点：rename 前读者看到旧 manifest，rename 后看到新 manifest，没有中间态。

**Windows 说明**：不假设跨文件事务，也不假设目录 fsync。NTFS 上 `os.replace` 对同卷文件是原子的；掉电可能丢失最后一次 rename，但结果是“旧 manifest + 完整旧文件”或“新 manifest + 完整新文件”之一，不会出现半文件。这个保证在文档中明确为 crash-consistent，不是 ACID 两文件事务。

### 6.5 崩溃矩阵

| 崩溃点 | 磁盘状态 | 下次启动/verify | 是否丢数据 |
| --- | --- | --- | --- |
| 4 写 tmp 中 | 旧 manifest + 旧 generation + tmp | 报 temp；旧数据可读 | 否（本次未提交） |
| 4 rename 后、5 前 | 旧 manifest + 新 generation orphan | 报 orphan；旧数据可读 | 否（本次未提交） |
| 5 写 revision tmp 中 | 同上 + revision tmp | 报 temp/orphan；旧数据可读 | 否 |
| 5 rename 后、7 前 | 旧 manifest + 新 generation + revision orphan | 报 orphan；旧数据可读 | 否（revision 未提交） |
| 7 写 manifest tmp 中 | 旧 manifest + 全部新文件 | 旧数据可读；orphan 报告 | 否 |
| 7 rename 后 | 新 manifest + 全部新文件 | 新数据可读；完整 | 否（提交成功） |
| 锁持有者崩溃 | 锁文件残留 | 写入拒绝；`recover --force-unlock` 需人工确认 | 否 |

### 6.6 并发

- **单写者**：每个 `symbol+timeframe` 一个锁文件 `.../M1/.write.lock`。第二个写者 `StoreLocked` 退出 7。
- 不同 timeframe 可并行写；它们有独立 manifest 和锁。
- 读者不加锁：manifest 原子替换 + generation 不删除，读者要么读旧 manifest+旧文件，要么读新 manifest+新文件；不会读到半个文件。
- 读者打开 manifest 失败（极小窗口/文件被占用）重试一次；仍失败报 `MANIFEST_BUSY`，不猜测。
- 锁内容不写主机名/用户名；只写 pid、started_at、tool version。陈旧锁不自动抢占；`--force-unlock` 必须人工确认没有 writer。
- `verify` / `status` / `report` / `inspect` 不获取写锁，不创建目录，不写 manifest。

### 6.7 恢复

`recover` 是显式写命令，支持 `--dry-run`：

- 扫描 `*.tmp.*`：默认只报告；`--remove-temp` 删除。
- 扫描未引用的 `*.g*.parquet`：默认报告；`--quarantine-orphans` 移到 `_orphans/<timestamp>/`（不删除）；`--remove-orphans` 仅在文件通过完整校验且用户明确时删除。
- 扫描未引用的 revision 文件：报告；`--quarantine-orphans` 一并隔离。
- manifest 缺失/损坏：`--rebuild-manifest` 才重建。它只接受**完整校验通过**的 generation；按月份选最高有效 generation；写新 manifest 并在 `repair` 记录中写明来源与丢失的 revision 历史。若最高有效 generation 低于当前引用（文件损坏），必须再加 `--allow-rollback`，并记录 `rollback` 事件；否则拒绝。
- 不自动删除任何通过校验的 Parquet；不自动把 orphan 当权威数据。

---

## 7. Manifest 设计

### 7.1 位置与范围

每个 `source/symbol/timeframe` 一个 `manifest.json`；M1/M5/M15/H1/H4 各自独立。manifest 不跨 timeframe 共享，避免一个周期写入阻塞其他周期。

### 7.2 结构

```json
{
  "manifest_schema_version": 1,
  "store": "quant-platform",
  "source": "exness-mt5",
  "symbol": "XAUUSDm",
  "timeframe": "M1",
  "schema_version": 1,
  "manifest_revision": 7,
  "created_at": "2026-12-12T00:00:00.000Z",
  "last_committed_at": "2026-12-13T02:45:08.000Z",
  "last_command": "import",
  "provenance": {
    "status": "unverified",
    "terminal_build": 6410,
    "package_version": "5.0.6231",
    "observed_at": "2026-12-13T02:40:00.000Z"
  },
  "writer": {
    "quant_runtime_version": "0.1.0",
    "pyarrow_version": "26.0.1",
    "python_version": "3.13.x"
  },
  "months": [
    {
      "month": "2026-11",
      "path": "v1/2026/2026-11.g0001.parquet",
      "generation": 1,
      "sha256": "64-hex-lowercase",
      "bytes": 123456,
      "rows": 10080,
      "first_open_time_ms": 1793491200000,
      "last_open_time_ms": 1796083200000,
      "content_hash": "sha256:...",
      "previous": {
        "generation": 0,
        "path": null,
        "sha256": null,
        "content_hash": null
      },
      "revision": 1,
      "written_at": "2026-12-12T00:00:00.000Z",
      "source_staging": {
        "path": "staging/exness-mt5/XAUUSDm/M1/1793491200000_1796083200000.ndjson",
        "content_hash": "sha256:...",
        "bars": 10080
      },
      "quality": {
        "status": "PASS_WITH_WARNINGS",
        "errors": 0,
        "warnings": 2,
        "gaps": 2,
        "unexplained_gaps": 0,
        "minute_completeness": "unknown",
        "flags": ["early_history_daily_like"]
      }
    }
  ],
  "revision_files": [
    {
      "revision_id": "2026-12-13T02-45-08Z-4f2a1c3d",
      "path": "revisions/2026-12-13T02-45-08Z-4f2a1c3d.json",
      "sha256": "64-hex-lowercase",
      "entries": 2,
      "committed_at": "2026-12-13T02:45:08.000Z"
    }
  ],
  "totals": {
    "months": 1,
    "rows": 10080,
    "first_open_time_ms": 1793491200000,
    "last_open_time_ms": 1796083200000,
    "bytes": 123456,
    "store_content_hash": "sha256:..."
  }
}
```

### 7.3 必填字段

- 顶层：`manifest_schema_version, store, source, symbol, timeframe, schema_version, manifest_revision, created_at, last_committed_at, provenance, writer, months, revision_files, totals`。
- 月 entry：`month, path, generation, sha256, bytes, rows, first_open_time_ms, last_open_time_ms, content_hash, previous, revision, written_at, source_staging, quality`。
- revision file 引用：`revision_id, path, sha256, entries, committed_at`。
- 禁止：账号、登录、服务器地址、密码、token、终端安装路径、cookie；`provenance.status` 只能是 `unverified` 或未来有独立证据的 `verified`，A2 固定 `unverified`。

### 7.4 更新顺序与一致性

- manifest 是提交记录；先文件、后 revision、最后 manifest（§6.4）。
- `manifest_revision` 单调递增；无数据变化不写 manifest、不递增。
- `totals.store_content_hash` = 对各月 `month + ":" + content_hash` 按月份排序后 SHA256；不是单文件 `dataset_content_hash`，避免把“整库”和“单文件”混为一谈。
- `totals.first/last` 取所有月的 min/max；空 store 不写 manifest（或写空 manifest？A2 选择：首次成功写入才创建 manifest；read-only `status` 对缺失 manifest 输出 `absent` 并退出 0）。
- `previous` 只指向上一个当前 generation（用于审计/回滚线索）；不构成完整链；完整历史靠旧 generation 文件本身 + revision 文件。

### 7.5 Verify / Repair

`verify` 默认只读：

1. 解析 manifest，检查 schema/版本/字段。
2. 对每个月：文件存在、SHA256、文件 footer schema、rows、升序、唯一键、first/last、footer `content_hash`。
3. 月份之间：无重叠、无重复 key、时间顺序一致。
4. revision 文件：存在、SHA、entries 哈希链、key 对应月份。
5. 不引用未列出的 `.g*.parquet`；发现 orphan 报告，不自动采用。
6. 任一失败退出 6；全部通过退出 0。

`verify --repair-manifest`：仅在 manifest 缺失/损坏时使用；扫描通过完整校验的 generation，选每月最高有效 generation，重建 manifest 并记录 `repair`；若需要降低 generation，必须 `--allow-rollback`。它不修复 Parquet 文件，不删除数据。

---

## 8. 数据质量体系

### 8.1 基础校验（写入前 + verify）

| 检查 | 级别 | 行为 |
| --- | --- | --- |
| schema_version / parquet_schema_version 未知 | error | 拒绝读写 |
| source/symbol/timeframe 不符 | error | 拒绝 |
| timestamp 未对齐 / close_time 不符 | error | 拒绝 |
| 价格 <=0 / 非有限 | error | 拒绝 |
| high < max(open,close,low) 或 low > min(open,close,high) | error | 拒绝 |
| tick_volume/real_volume <0 | error | 拒绝 |
| spread_points <0 | error | 拒绝；null 合法 |
| synthetic 非 bool | error | 拒绝 |
| 文件 SHA/manifest 不符 | error | verify 失败，不读作权威 |
| 文件 rows/first/last/content_hash 不符 | error | verify 失败 |
| 同文件重复 key / 降序 | error | 拒绝 |
| 月份间重叠 / 重复 key | error | verify 失败 |
| 价格跳变超过阈值 | warning | 保留，标记 `jump_warning`；默认阈值 10%，可配置，不删除 |
| synthetic=true 的真实数据 | warning | 标记 `synthetic_rows_present`，质量不得 PASS |

### 8.2 连续性与缺口

- 对每个 timeframe，按 timestamp 升序扫描；`step = timeframe_ms`。
- `diff == step`：连续。
- `diff > step` 且 `diff % step == 0`：候选缺口，`missing = diff/step - 1`。
- `diff % step != 0`：`misaligned_gap`，error；不得当成普通缺口。
- 只统计**观测首尾之间**的内部缺口；首尾之外是 `history_exhausted` / `future_range`，不算缺失。
- 报告必须跨月合并相邻文件后再判断缺口，避免月初/月末被误报。

缺口分类（全部带 `heuristic=true/false`）：

| 分类 | 判定 | 是否证明休市 |
| --- | --- | --- |
| `weekend_closure_heuristic` | 缺口落在周五 20:00 UTC 至周一 02:00 UTC 窗口，且 <=72h | 否，启发式 |
| `daily_break_heuristic` | 同一 UTC 时刻（±5 分钟）在 >=3 个不同工作日重复出现 | 否，启发式 |
| `calendar_closure` | 仅当操作者提供 `--calendar` 文件且区间命中 | 是（对输入日历而言，不是券商日历） |
| `history_exhausted` | 早于该周期观测到的最早 Bar | 否，只是范围边界 |
| `future_range` | 晚于观测到的最新 Bar | 否，只是范围边界 |
| `unexplained` | 以上都不满足 | 否，必须保留可见 |

**禁止**：

- 把所有 `diff > step` 都叫“数据缺失”。
- 把 weekend/daily 启发式写成“已确认休市”。
- 用 `oldest` 推断分钟级完整。
- 自动删除可疑 Bar 或自动补 Bar。

缺口记录字段：`gap_id`（source/symbol/TF/start/end 的稳定 hash）、symbol、timeframe、start_open_time、end_open_time、missing_bars、classification、heuristic、evidence、should_backfill、backfill_status、first_seen_at、last_checked_at。`gap_id` 不含 classification，分类变化不改变身份。

### 8.3 多周期交叉验证

目的：发现“高周期 Bar 与 M1 聚合不一致”的可疑数据；**不把 M1 聚合当作高周期权威数据**。

对每个 H 周期 Bar（H ∈ M5/M15/H1/H4）：

1. 取 M1 中 `open >= H.open` 且 `open < H.close` 的所有 Bar。
2. 期望数量 `expected = H.timeframe_ms / 60_000`。
3. 若 M1 覆盖不足（数量 < expected，且区间内存在 M1 缺口）：标记 `insufficient_m1_coverage`，不判 mismatch。
4. 若覆盖完整：聚合 `open=first.open, high=max, low=min, close=last.close`；价格容差 `1e-6`（绝对），超出则 `cross_timeframe_mismatch`。
5. `tick_volume`/real_volume：sum 与 H 的值比较；因券商 tick 统计口径不确定，差异只记 `volume_mismatch_informational`，不作为 error。
6. `spread_points`：不比较高周期与 M1（语义不同），只检查各自非负。
7. 结果写入 quality report：`checked_bars, insufficient, mismatch, mismatch_ratio, samples`。
8. 任何 mismatch 不自动修改数据；`mismatch_ratio > 1%` 时该月 `INCOMPLETE`（可疑），否则 `PASS_WITH_WARNINGS`；`INVALID` 只用于结构性错误。

### 8.4 A1-D09 早期“日线样”数据

已知证据（A1 交付报告 §24.2/§24.9，`docs/M4-A1_DELIVERY_REPORT.md:591`）：本机终端在 2014-01-14 起的早期历史中，M1/M5/M15/H1/H4 的首根及随后若干根 OHLC/tick_volume 相同、相邻间隔为 1 天，表现更像终端/券商早期历史只含日线数据。该现象不由适配器构造，不能用 `oldest` 推断分钟级完整。

A2 的处理：

1. **检测**（不修改数据）：
   - 对每个 TF，取观测最早起的前 N 根（默认 20）；
   - 若连续 K 根（默认 5）`timestamp` 间隔恰为 86,400,000 ms，且 OHLC/tick_volume 完全相同；
   - 且至少 3 个 TF 同时满足，首根时间相同/相邻一天；
   - 标记区间 `early_history_daily_like`。
2. **记录**：quality report 写入每个 TF 的 first/last/count、相同字段、step_ms、样本 key；manifest 月 quality `flags` 含 `early_history_daily_like`，`minute_completeness="unknown"`。
3. **状态**：该月最多 `PASS_WITH_WARNINGS`；若用户请求“分钟级完整”结论，返回 `UNKNOWN`，不得 PASS。
4. **禁止**：删除、截断、合成、用 M1 聚合补高周期、把 `oldest known` 当完整证明。
5. **A3 扩展**：用真实交易日历、更多历史窗口和多周期一致性做最终判定；A2 只做检测和证据保留。

### 8.5 质量状态与使用限制

优先级：`INVALID > INCOMPLETE > UNKNOWN > PASS_WITH_WARNINGS > PASS`。

| 状态 | 判定 | 读取 | 回测/研究使用 |
| --- | --- | --- | --- |
| `PASS` | 无 error、无 warning、无未解释缺口、minute_completeness 非 unknown | 允许 | 允许 |
| `PASS_WITH_WARNINGS` | 无 error；有启发式休市/跳变/volume informational/early_history 等 warning | 允许 | 允许，但运行记录必须带 warning 与 flags |
| `INCOMPLETE` | 无结构错误，但存在 `unexplained` 缺口或 cross-TF mismatch 超阈值；或分钟级完整未证 | 允许 | 仅显式 `allow_degraded_data`；不得用于“完整历史”声明 |
| `INVALID` | schema/hash/rows/order/OHLC 等结构错误 | 拒绝作为权威 | 禁止 |
| `UNKNOWN` | manifest 缺失/未 verify/证据不足，无法判定 | 只读原始文件可，但不作为权威 | 禁止 |

### 8.6 质量报告确定性

**2026-12-15 已批准修订。** 验收时先在相同数据、目录、区间、主辅快照、日历、引擎与有序参数下，用不同生成时间独立构造两份记录，再另测重复发布。

- `quality_content_hash` 是移除 `generated_at` 后整个质量结果的规范 JSON SHA-256。独立生成必须相同。
- `report_id` 是完整指纹的规范 JSON SHA-256，包含输入、指纹版本和质量内容哈希。相同条件下 ID 稳定，重复发布复用已有记录。目录迁移、选项顺序、引擎版本或清单字节变化均可能改变 ID。
- `report_hash` 对移除该字段后的整份外层记录求哈希，包含创建时间。按文件逐份校验，不要求跨时钟相等。历史 v1 保留原 ID 和字节。
- 方案 A 保持只读绑定。报告为独立派生文件，权威清单不引用报告，不回写月摘要。仅 `quality report --persist` 显式发布。

原设计的 `--output`、`--fail-on-incomplete` 及 `INVALID` 退出 4 仍待单独裁定。当前 `quality report` 生成成功即退出 0，脚本必须检查 JSON 中的质量结论。

---

## 9. A1-D09 处理方案（独立验收）

A1-D09 不是“修数据”，而是“不得把未证明的分钟级历史当成完整”。A2 的验收要求：

1. 在受控 fixture 中构造五周期“首 5 根相同 OHLC/tick_volume、间隔 1 天”的数据，detector 必须标记所有受影响 TF，且不删除/不改写任何 Bar。
2. 构造正常日内五周期 fixture，detector 不得误报。
3. 构造只有部分 TF 呈日线样、其他 TF 正常的数据，标记 `partial_early_history_daily_like`，状态 `UNKNOWN`，不得 PASS。
4. 对真实早期窗口（A2-4，operator 授权后）只读拉取并导入临时 root：报告必须出现 `early_history_daily_like`、`minute_completeness=unknown`、证据字段；行数与终端返回一致；无合成 Bar。
5. 任何情况下，`oldest_status=known` 只表示“该周期 API 返回的第一根”，不表示分钟级完整；报告不得把两者混写。
6. A1-D09 在 A2 保持 P2 技术债，不因 A2 关闭；A3 用日历与更完整证据决定是否降级/关闭。

---

## 10. CLI 设计

在现有 `quant-data` 上扩展，不新建第二个 CLI，不重复实现。

### 10.1 命令矩阵

| 命令 | 模式 | 输入 | 输出 | 写盘 | 退出码 |
| --- | --- | --- | --- | --- | --- |
| `doctor` | 只读 | 终端/symbol | 连接、版本、maxbars、范围探测 | 否 | 0/3/5 |
| `ranges` | 只读 | symbol/TF | latest/oldest/status | 否 | 0/3/4 |
| `status` | 只读 | root/symbol/TF | manifest 状态、月份、rows、first/last、quality、lock/orphan | 否 | 0/6 |
| `backfill` | 写 | TF/from/to | 拉取 + staging + store 导入 | 是 | 0/2/3/4/5/6/7 |
| `import` | 写 | staging 文件 | 离线导入权威 store | 是 | 0/2/4/6/7 |
| `update` | 写 | TF/可选 from/to | 从 manifest last bar 增量更新 | 是 | 0/2/3/4/5/6/7 |
| `verify` | 只读（默认） | root/TF/--all-generations/--file | 完整性/质量 | 默认否；`--repair-manifest` 写 manifest | 0/4/6 |
| `inspect` | 只读 | TF/from/to/limit | 行、来源文件、locator | 否 | 0/2/4/6 |
| `report` | 只读 | TF/from/to | 质量 JSON/表；`--output` 写派生文件 | 仅 `--output` | 0/4 |
| `recover` | 写 | root/TF/flags | temp/orphan/manifest 修复计划与执行 | 是 | 0/2/6/7 |

说明：

- `backfill` 保留 A1 的 staging 行为；默认同时导入 store（A2 目标）。`--staging-only` 保留旧行为，便于对照/回滚。
- `import` 是唯一离线写入口：读 staging、校验、merge、写 Parquet；测试可用它避免 MT5。
- `update` **不再**从 staging 选上一状态；它读 manifest 的 last bar，回退一个 Bar 重叠，拉取到 now/指定 to，再走同一 import 核心。没有 manifest 时明确报错“先 backfill”，不隐式创建。
- `verify --file <path>` 独立校验单个 Parquet（footer schema、rows、sort、unique、content_hash、logical_hash），不需要 manifest；满足“Parquet 文件可独立校验”。
- `verify --all-generations` 校验历史 generation；默认只校验 manifest 当前引用。
- `inspect` 的 locator 输出相对路径 + row index + generation，便于定位 revision 证据。
- 不增加 `gaps` 独立命令；缺口在 `report` / `status` 中输出，避免重复实现。
- 不增加 `replay`；确定性 replay 属于 A3（需要完整 CLI 与真实数据验收）。
- 不增加任何 `--trade`/`--live`/`--order` 参数，连 stub 都没有。

### 10.2 公共参数与输出

- `--root` 默认 `data`；`--symbol XAUUSDm`；`--timeframe`；`--from`/`--to` ISO8601 带 UTC offset；`--json`；`--log-level`。
- `--dry-run`：写命令执行全部校验、打印计划（月份、generation、inserted/revisions、目标文件），不获取/不写盘；不创建 root、不建锁。
- 人类输出短表；`--json` 稳定机器 JSON 到 stdout；错误到 stderr，JSON 模式含 `error.code`。
- 退出码：0 成功/通过/带 warning；2 参数/配置；3 MT5/终端/symbol/API；4 数据/schema/质量 INVALID；5 超时；6 完整性/manifest/hash；7 锁冲突。
- 只读命令不创建 data root、不建锁、不写 manifest、不写 report（除显式 `--output`）。

### 10.3 写命令的共同规则

- 先校验参数/root/锁；再读 manifest；再决定写哪些月。
- 所有写命令都受 `symbol+timeframe` 锁保护；`--dry-run` 除外。
- 写命令失败不留下“部分权威数据”；按 §6.4 旧 manifest 保持有效。
- 输出必须列出：affected_months、generations、inserted、unchanged、revisions、manifest_revision_before/after、orphans（如有）。

---

## 11. M4-A2 实施拆分

### A2-1 权威 Parquet 存储与 Manifest

**范围**

- 新增 `store.py`：路径、schema、Parquet writer/reader、generation、manifest、锁、原子提交。
- 新增 `store_manifest.py`（或 store 内模块）：manifest 读写、校验、revision 文件引用。
- `pyproject.toml` 增加 `data = ["pyarrow==26.0.1"]`；`test` 增加 pyarrow（或 CI 安装 `.[test,data]`）。
- 最小 `import` 路径：staging → store，含幂等、revision、批内冲突拒绝。
- 文档：更新 `docs/DATA_SCHEMA.md` §3 为本文 schema；新增 ADR-0018（Python pyarrow 单一写入者）。

**代码边界**

允许：`data/store.py`、`data/store_manifest.py`、`data/errors.py`、`data/cli.py`（仅 import/status/verify 最小命令）、`pyproject.toml`、`tests/test_data_store*.py`、`docs/DATA_SCHEMA.md`、`docs/adr/0018-*.md`。

禁止：MT5 adapter、Rust、proto、Web、D33、D30、真实回填、A3。

**测试**

- schema roundtrip（所有 nullable/类型/UTC）。
- 月分区/文件命名/generation。
- 同数据重复 import：无写、无 revision、manifest 不变。
- ingest_time 不同、内容相同：无 revision。
- 内容变化：revision 文件 + 旧/新完整 Bar + manifest 引用。
- 批内同键冲突：整批拒绝。
- manifest 最后写：临时 manifest 写失败后旧 manifest 仍有效。
- 文件 SHA vs content_hash vs logical_hash 三者区分。
- 锁：第二个写者退出 7。
- `verify --file` 独立校验。

**验收**

- 临时目录两月数据；重复 import 两次，第二次 0 写、0 revision、manifest 字节不变（除允许的检查时间字段；本设计选择不写）。
- 人为破坏一个 Parquet 字节：verify 退出 6，旧 manifest 不被采用。
- 人为在 manifest 写前崩溃：旧 store 可读，orphan 被报告。
- P0=0/P1=0；无生产代码越界。

**停止条件**

- 任一 P0/P1 失败；或需要改 MT5 adapter/Rust 才能继续；或真实回填才能验证（应留 A2-4）。

### A2-2 恢复、并发与 CLI 写路径

**范围**

- `recover`、`status`、`verify --repair-manifest`、`backfill`/`update` 写路径。
- 多月份事务、orphan 扫描/隔离、陈旧锁、读者/写者并发。
- `update` 从 manifest last bar 增量；`backfill --staging-only` 保持旧行为。

**代码边界**

允许：`data/store.py`、`data/recover.py`（或 store 内）、`data/cli.py`、`tests/test_data_store_recovery.py`、`tests/test_data_store_cli.py`。

禁止：质量引擎（A2-3）、Rust、真实验收。

**测试**

- 模拟写进程在 generation/revision/manifest 各阶段退出；旧 store 可读。
- `recover --remove-temp`、`--quarantine-orphans`、`--rebuild-manifest`。
- 两个写者并发：一个成功，一个退出 7。
- 读者在写者提交前后读取：只看到完整旧/新状态。
- 多月份 backfill 中途失败：旧 manifest 不变，无部分月提交。
- `update` 无 manifest 明确报错；有 manifest 时只取一 Bar 重叠。

**验收**

- 崩溃矩阵 §6.5 每一行有测试/可复现实验。
- 不删除任何通过校验的 Parquet；orphan 只隔离/报告。
- 并发读者测试无“半文件”/无 manifest 指向缺失文件。

**停止条件**

- 恢复逻辑需要自动猜测/抢占锁；或需要改 A1 staging 语义；或真实数据才能验证。

### A2-3 数据质量、连续性与多周期

**范围**

- 新增 `quality.py`：基础校验、缺口分类、跨周期、A1-D09 detector、状态机、报告确定性。
- `report`、`verify --quality`、`status` 质量摘要。
- manifest 月 quality 摘要（status/errors/warnings/gaps/unexplained/flags/minute_completeness）。

**代码边界**

允许：`data/quality.py`、`data/store.py`（只加 hook）、`data/cli.py`、`tests/test_data_quality.py`、`tests/fixtures/quality/*`。

禁止：自动删/补 Bar；M1 聚合写入权威；真实日历硬编码；Rust。

**测试**

- 五状态判定与优先级。
- 内部缺口 vs 首尾边界；跨月合并缺口。
- weekend/daily/calendar/unexplained 分类；启发式标记。
- 跨周期完整/不足/mismatch/volume informational。
- A1-D09 正/负/部分。
- 按 §8.6 独立构造两份报告，核对内容哈希和 ID，分别校验文件哈希，再验证幂等发布。
- 价格跳变 warning、synthetic warning。

**验收**

- 所有状态都有 fixture；没有“所有间隔都是缺失”的误报。
- A1-D09 真实早期窗口（A2-4）可标记；本阶段用 fixture 验收。
- 原 CLI 退出策略仍待单独裁定。现行命令按[数据契约](DATA_SCHEMA.md)分别验证参数、文件完整性、绑定和质量五态。

**停止条件**

- 需要券商日历才能继续（登记 P2，不阻塞）；或需要改 Bar 契约；或误报率无法接受且需重新设计（需人工决策）。

### A2-4 CLI、真实历史回填与验收

**范围**

- 完整 CLI：status/import/backfill/update/verify/inspect/report/recover。
- 真实一周跨月验收（五周期）+ 早期窗口 A1-D09 验收 + 重复回填/增量/verify/report。
- CI 安装 pyarrow；性能/体积记录；文档；Rust 只读互操作测试（dev-only）。
- 技术债登记。

**代码边界**

允许：CLI/store/quality 的收尾、测试、CI workflow（仅 Python job 安装 extra）、文档、dev-only Rust 测试。

禁止：A3 replay、实时订阅、预测/特征/回测/策略/风控/交易、D-04、SQLite/DuckDB 服务、PR 合并（按授权）。

**验收**

- §12 的 12 条全部通过。
- 真实一周：五周期 rows/first/last、重复 backfill content_hash 相同、verify 通过、report 状态可解释。
- 增量：连续两次 update，第二次无新 Bar 时 0 写/0 revision。
- 早期窗口：A1-D09 标记 + 证据 + 行数不丢。
- Rust dev-only 读取 fixture 成功；或明确登记未做原因。
- 性能：记录 M1 单月写入/verify 时间、文件大小、内存峰值；不设虚构上限。

**停止条件**

- 真实终端不可用：记录 block，不用 fixture 冒充真实验收；A2-4 可部分完成，但不得宣称真实数据通过。
- 任何 P0/P1；或需要 A3/实时/交易范围。

---

## 12. 验收标准

| # | 标准 | 验证方式 | 阶段 |
| --- | --- | --- | --- |
| 1 | 同一批数据重复导入结果确定 | 同一 staging 连续 import 两次：0 inserted/0 revision，manifest 不变；文件 content_hash 相同 | A2-1 |
| 2 | 不产生重复 Bar | 文件内唯一键 + 月份间无重叠；verify 检查 | A2-1 |
| 3 | 真实行情变化识别为 revision | 修改同键 close/tick_volume；revision 文件含旧/新完整 Bar；manifest 引用 | A2-1 |
| 4 | ingest_time 变化不造成 revision | 同内容不同 ingest_time；logical_hash 相同；0 revision | A2-1 |
| 5 | Parquet 文件可独立校验 | `verify --file` 不读 manifest；footer schema/rows/content_hash/logical_hash 通过 | A2-1 |
| 6 | Manifest 不指向未完成文件 | 崩溃矩阵 §6.5；manifest 最后写；旧 manifest 始终可读 | A2-2 |
| 7 | 写入中断可恢复 | 在 generation/revision/manifest 各点杀进程；recover 报告/隔离；旧 store 可读 | A2-2 |
| 8 | 多周期可独立读取 | 五个 manifest/目录独立；`inspect` 单 TF 不依赖其他 TF | A2-2 |
| 9 | 质量报告可重复生成 | 按 §8.6 在固定输入下独立构造，`quality_content_hash` 与 `report_id` 相同，每份 `report_hash` 可重算，重复发布不改旧文件 | A2-3 |
| 10 | 可疑早期历史识别并保留证据 | A1-D09 fixture + 真实早期窗口；标记/证据；不删/不补 | A2-3/4 |
| 11 | Rust 后续可直接读取 | dev-only parquet crate 读取 fixture；schema 映射通过 | A2-4 |
| 12 | 不启动实时/预测/交易即可完成 A2 | 代码边界/依赖审计；无新服务；无交易 API | A2-4 |

补充门禁：

- 所有 A2 测试不依赖 MetaTrader5 安装；CI 用 fixture 合成数据。
- 真实验收由 operator 在已连接终端执行，记录 terminal build/package；不接受凭据入仓。
- 每个阶段结束更新 `docs/TECHNICAL_DEBT.md`（只登记未解决项），不把 P2/P3 夸大为 P0/P1。

---

## 13. 风险、回滚与 D33 兼容性

### 13.1 风险

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| pyarrow 安装体积/时间 | 开发/CI 变慢 | 可选 `data` extra；仅 data job 安装；固定版本 |
| pyarrow 版本变化导致字节不同 | 误报文件损坏 | 逻辑 content_hash 独立于字节；manifest 记录 writer 版本；验收固定 26.0.1 |
| Windows 读者占用 manifest，replace 失败 | 写失败 | generation 不覆盖；manifest 重试；`StoreBusy`；旧状态有效 |
| 掉电丢失最后一次 rename | 极端情况下回退到旧提交 | crash-consistent 语义；verify 发现 orphan；不出现半文件 |
| 陈旧锁 | 写入阻塞 | 不自动抢占；`recover --force-unlock` 人工确认 |
| orphan generation 占磁盘 | 磁盘增长 | `status`/`recover` 报告；隔离/显式删除；不自动删 |
| 缺口启发式误判真实故障为休市 | 质量过乐观 | 全部标 `heuristic`；`unexplained` 保留；报告人工复核 |
| A1-D09 被误当数据丢失 | 误删/误补 | 只标记 `UNKNOWN`；不删/不补；A3 再判 |
| 跨周期 volume 口径不同 | 误报 | volume 差异仅 informational；不作为 error |
| 全量历史一次导入耗时/失败重做 | 运维成本 | 按月/按年分批命令；事务内 manifest 一次提交；记录 P2 可恢复性 |
| manifest 损坏丢失 revision 历史 | 审计缺口 | revision 文件独立不可变；repair 记录丢失范围；不宣称完整 |
| 数据许可/泄露 | 合规 | data/ 忽略；manifest 无账号/服务器/路径；fixture 合成 |

### 13.2 回滚

- 代码回滚：A2 新增 store/quality/CLI 路径；回滚代码不影响 `data/` 已有文件；A1 staging/CLI 仍可用。
- 数据回滚：旧 generation 保留；manifest `previous` + generation 文件可人工指回；`recover --allow-rollback` 仅用于 manifest 重建，不自动改数据。
- 格式回滚：`v1/` 不原地迁移；未来 v2 可并存；删除 `v2/` 不影响 v1。
- 不做破坏性迁移；不删除旧 Parquet；不覆盖 generation。

### 13.3 D33 / D30 / M4-A1 兼容性

- A2 只改 `python/quant_runtime/data`、`pyproject.toml`、测试、文档；不触碰 D33-A～F 的客户端恢复边界、WebSocket/journal/event bus、D30 的客户端 resync 设计。
- 不修改 MT5 adapter 的只读 allowlist；不新增 account/order/trade 调用。
- 不修改 Rust/proto/Web/engine-server；A2 是离线批量文件管线，不引入跨进程事件总线（D-04 仍留给 M4-B）。
- `data/` 已忽略；A2 不改变运行时网络/协议/客户端状态机。
- D-30-A 仍由 M3_4 B-5 阻塞，与本任务无关；A2 不声称关闭 D-30。
- M4-A1 已合并代码保持稳定；A2 只消费其 `Bar`/hash/merge/staging。

---

## 14. 依赖与实施成本

### 14.1 依赖

| 依赖 | 版本 | 许可 | 用途 | 成本 |
| --- | --- | --- | --- | --- |
| pyarrow | `==26.0.1` | Apache-2.0 | Parquet 读写、Arrow schema、zstd | cp313 win_amd64 wheel 28,989,592 bytes；无运行时依赖；Python >=3.11；安装约数十秒内（按机器） |
| pytest 等 | 既有 | 既有 | 测试 | 无新增 |
| MetaTrader5 | `==5.0.6231`（既有 optional） | 券商包 | 真实验收 | 仅 operator 安装；CI 不装 |
| Rust `parquet`/arrow（dev-only，A2-4 可选） | 固定版本 | Apache-2.0/MIT | 只读互操作测试 | 仅测试编译；不进入生产二进制 |

- 不引入 SQLite/DuckDB/Kafka/Redis/消息总线/云服务。
- pyarrow 作为 `data` extra，不强制所有 `quant-runtime` 用户安装；`quant-data` 在缺失时返回明确 `DATA_EXTRA_MISSING`（退出 2），不 ImportError 崩溃。
- CI：Python job 改为 `pip install -e ".[test,data]"`；Rust/Web job 不变。

### 14.2 存储/运行成本估算

- M1 12 年约 3.4M Bar（A1 实测边界 3,395,839）；zstd 月文件估算 0.3～1.5 MB，全历史约 50～150 MB；其他周期更小。该范围是设计估算，A2-4 记录实际值。
- 每次修订重写该月文件；旧 generation 保留，磁盘随修订次数增长。修订通常只影响最近月份，增长可控。
- 写入内存峰值按单月 Bar 计，不按全历史；全量命令按月份流式处理，manifest 最后提交。
- 运行时间：单月 M1 写入/verify 预计秒级；全量历史取决于终端分页，A2-4 记录实际，不设虚构 SLA。

### 14.3 人力成本（量级）

| 阶段 | 估算 |
| --- | --- |
| A2-1 | 3～4 人日 |
| A2-2 | 2～3 人日 |
| A2-3 | 3～4 人日 |
| A2-4 | 2～3 人日 |
| 合计 | 约 10～14 人日（不含等待真实终端/数据的时间） |

估算只用于排期，不作为验收承诺；实际以阶段门禁为准。

---

## 15. 最终决策

**D1. 权威写入者**：Python + pyarrow 单一写入者；Rust 只读。拒绝 Rust 写入、PyO3、双写、第二套权威存储。

**D2. 权威格式与布局**：标准 Parquet，`data/market/<source>/<symbol>/<timeframe>/v1/<year>/<month>.g<NNNN>.parquet`；月分区；每 TF 一个 manifest；旧 generation 保留。

**D3. Schema**：`parquet_schema_version=1`，列如 §4.1；行级 `logical_hash`；不设行级 revision 列；revision 由不可变 JSON 文件 + manifest 引用表达。

**D4. 幂等/Revision/提交**：键 `(source,symbol,timeframe,timestamp)`；逻辑哈希排除 ingest_time；同内容不写；同键内容变化才 revision；新 generation → revision 文件 → manifest 最后原子替换；manifest 是唯一提交记录。

**D5. 质量**：五状态；缺口分类全部标注启发式；跨周期只做校验不改写；A1-D09 标记 `early_history_daily_like` / `minute_completeness=UNKNOWN`，不删不补。

**D6. A2 拆分**：A2-1 存储/Manifest；A2-2 恢复/并发/CLI 写路径；A2-3 质量/多周期；A2-4 真实验收/文档/互操作。每阶段独立验收、独立停止。

**结论**：

- 设计层面 **P0=0，P1=0**；剩余为 P2/P3 技术债（§13.1、§11 各阶段登记）。
- 已具备进入 **A2-1** 的条件；建议只批准 A2-1，A2-2～A2-4 分阶段授权。
- 本轮不自动启动 A2 代码实施；不修改生产代码；不执行真实回填；不创建 PR；不合并。

---

## 附录 A：最小修改文件清单（实施时）

| 文件 | 阶段 | 目的 |
| --- | --- | --- |
| `python/quant_runtime/pyproject.toml` | A2-1 | 增加 `data` extra（pyarrow==26.0.1）；test extra 安装 |
| `python/quant_runtime/src/quant_runtime/data/store.py` | A2-1 | 路径、Parquet schema/writer/reader、generation、原子写 |
| `python/quant_runtime/src/quant_runtime/data/store_manifest.py` | A2-1 | manifest/revision 文件读写与校验 |
| `python/quant_runtime/src/quant_runtime/data/errors.py` | A2-1/2 | 新增 StoreLocked/ManifestInvalid/FileIntegrity/RevisionConflict/DataExtraMissing |
| `python/quant_runtime/src/quant_runtime/data/quality.py` | A2-3 | 校验、缺口、跨周期、A1-D09、状态 |
| `python/quant_runtime/src/quant_runtime/data/recover.py` | A2-2 | temp/orphan/manifest 重建（或并入 store） |
| `python/quant_runtime/src/quant_runtime/data/cli.py` | A2-1/2/4 | status/import/update/verify/inspect/report/recover；保留 doctor/ranges/backfill |
| `python/quant_runtime/tests/test_data_store.py` | A2-1 | schema/幂等/revision/manifest/锁 |
| `python/quant_runtime/tests/test_data_store_recovery.py` | A2-2 | 崩溃/并发/orphan/rebuild |
| `python/quant_runtime/tests/test_data_quality.py` | A2-3 | 质量/缺口/跨周期/A1-D09 |
| `python/quant_runtime/tests/test_data_store_cli.py` | A2-2/4 | CLI 写路径/退出码/JSON |
| `docs/DATA_SCHEMA.md` | A2-1 | §3 更新为本文 schema；说明与旧设计的差异 |
| `docs/adr/0018-python-pyarrow-authoritative-store.md` | A2-1 | 记录唯一写入者决策 |
| `.github/workflows/*.yml` | A2-4 | Python job 安装 `.[test,data]`（仅此改动） |
| `crates/*/tests/parquet_read.rs`（dev-only，可选） | A2-4 | Rust 只读互操作证明 |

**不修改**：`broker/mt5.py`、D33/D30 文档、Web、proto、engine-server、worker-supervisor、Ruleset。

## 附录 B：关键测试矩阵

| 组 | 必测 |
| --- | --- |
| store schema | 五周期、nullable spread、UTC、logical_hash、footer metadata、schema 版本拒绝 |
| store idempotency | 重复 import 0 写、不同 ingest_time 0 revision、内容变化 revision、批内冲突拒绝 |
| manifest | 最后写、revision 引用、totals、缺文件、坏 SHA、未知 schema、repair |
| recovery | temp/orphan、各崩溃点、stale lock、多月份中途失败、rollback 需显式 |
| concurrency | 双写者、读者提交前后、不同 TF 并行 |
| quality | 五状态、内部/边界缺口、跨月缺口、weekend/daily/calendar/unexplained、跳变、synthetic |
| cross-TF | 完整、M1 不足、价格 mismatch、volume informational、阈值 |
| A1-D09 | 全 TF 日线样、正常日内、部分 TF、证据字段、不删不补 |
| CLI | 只读不写、dry-run 不写、退出码、JSON、verify --file、report_hash |
| security | manifest 无账号/服务器/路径；无交易 API；fixture 合成 |

## 附录 C：与旧文档的差异

| 旧文档/提案 | 差异 | 处理 |
| --- | --- | --- |
| `docs/DATA_SCHEMA.md:175-189` | 缺 A1 字段（schema/source/symbol/TF/close_time/tick/real/ingest/logical_hash），volume 为 float64 | A2-1 更新 §3；本文为准 |
| `docs/M4_A_TECHNICAL_DESIGN.md` §8/§9 | 无 revision 文件/旧新值；§16.2 把 no revision history 当债务 | 本文取代 A2 部分；revision 文件解决 |
| 旧提案 A2 含 replay | 本任务未要求 replay；A2-4 只做到 inspect/verify/report | replay 留 A3 |
| 旧提案 SQLite/DuckDB | A2 仍不引入 | manifest 足够；A3 以后按需 |
| 旧提案 “manifest 可直接写” | 本文新增 revision 文件 + 旧 generation 保留 | 更强可追溯/崩溃恢复 |

---

*本文主体只做技术决策，不构成 A2-2～A2-4 的实施授权；A2-1 的实施记录见附录 D。*

---

## 附录 D：A2-1 实施记录（2026-12-13）

基线 `bb4e505eb9245319f45a317ecc85ffc46fa5a9c3`；分支
`m4-a2-1-parquet-store`；PR 保持 OPEN，不合并。本节只记录实际落地与证据，
不改变 §15 的设计结论，也不提前宣称 A2-2/3/4 完成。

### D.1 实际文件

| 文件 | 内容 |
| --- | --- |
| `python/quant_runtime/src/quant_runtime/data/store.py` | `StorePaths`、16 列 Arrow schema、Parquet 原子写/回读、manifest 深度校验、写锁、orphan 扫描、幂等导入、status/verify |
| `python/quant_runtime/src/quant_runtime/data/store_manifest.py` | `MonthEntry`/`RevisionRef`/`Manifest`、manifest 原子读写、revision 不可变写入、`store_content_hash` |
| `python/quant_runtime/src/quant_runtime/data/errors.py` | `STORE_LOCKED=7`、`MANIFEST_INVALID=6`、`FILE_INTEGRITY=6`、`REVISION_CONFLICT_IN_BATCH=4`、`DATA_EXTRA_MISSING=2`、`STORE_IO=6` |
| `python/quant_runtime/src/quant_runtime/data/cli.py` | A1 命令保留；新增 `import`/`status`/`verify`（`verify --file`、`--dry-run`） |
| `python/quant_runtime/pyproject.toml` | `data = ["pyarrow==26.0.1", "tzdata==2025.3"]`；test extra 安装 pyarrow/tzdata 以便真实读写测试（Windows 的 `zoneinfo` 无系统库，缺 tzdata 时 pyarrow 无法物化 UTC 时间戳） |
| `python/quant_runtime/tests/store_helpers.py` + 6 个 `test_data_store_*.py` | 60 个 A2-1 测试；全部用临时目录/确定性 fixture，无需 MetaTrader5 |
| `docs/DATA_SCHEMA.md` | §3.1/§3.1.1 改为已实施 schema、manifest/revision/哈希/锁 |
| `docs/TECHNICAL_DEBT.md` | §14 登记 D-45…D-51 |
| `docs/adr/0018-python-pyarrow-authoritative-store.md` | 单一写入者与提交模型决策 |

### D.2 与设计的一处最小偏差

设计 §4 的字段名是 `logical_hash fixed_size_binary[32]`；实现同样使用 32 字节
fixed-size binary，但 A1 `bar_content_hash()` 返回原始 32 字节 SHA-256，而
revision JSON 中记录的是 `bar_content_hex()` 的 `sha256:<hex>` 字符串。两者在
Parquet 行内与 manifest 中的类型/字符串形式不同但语义一致，已由 schema 测试与
revision 测试分别锁定。

### D.3 提交与崩溃安全

提交顺序在 `store._commit_import()`：先在锁内写完全部受影响月份的新
generation（临时文件 + `fsync` + `os.replace` + 回读校验），再写 revision JSON，
最后原子替换 manifest。故障注入覆盖：写 Parquet 前、Parquet 临时文件阶段、
generation 后 revision 前、revision 后 manifest 前、manifest 临时文件阶段、
manifest `os.replace` 失败；每种情况下旧 manifest 仍有效，未提交文件只成为
orphan。下一次导入用 `_next_generation()` 跳过已占用的 generation（例如首次导入
在 manifest 前失败留下 `g0001`，重试写 `g0002` 且 manifest 只引用后者），既不
采用也不删除 orphan；恢复/清理策略仍是 A2-2，不在本阶段。

### D.4 测试与门禁

- A2-1 目标测试：60 passed（schema 9、import 14、lock 7、crash 8、verify 13、CLI 9）。
- 全量 Python：**334 passed, 10 skipped**（既有 A1 274 passed + 新增 60；跳过项为原有无 MT5 环境用例）。
- 真实 Parquet 读写：每个 import/verify 测试都实际写盘、回读并校验文件 SHA/rows/content_hash；不是 mock。
- 重复导入：`unchanged`，不新增 generation、不写 revision、manifest 字节不变。
- 写锁：同数据集第二写者退出 7；不同 timeframe 可并行；陈旧锁不自动删除。
- A1 回归：`test_data_cli.py` 等既有套件包含在 334 passed 内。
- CI：见 PR Run；本记录不预填结论。



---

## 附录 E：A2-2 实施记录（2026-12-13）

基线 `b3430045cd4e5f176108ea1e4c097e09c37368de`（PR #14 squash 合并后的
main）；分支 `m4-a2-2-storage-recovery`。本节只记录落地与证据，不改变
§4–§7 的存储设计，也不提前宣称 A2-3/A2-4 完成。

### E.1 实际文件

| 文件 | 内容 |
| --- | --- |
| `python/quant_runtime/src/quant_runtime/data/store_maintenance.py` | 新增：只读盘点、显式清理、陈旧锁检查/恢复、manifest 权威恢复、quarantine/audit |
| `python/quant_runtime/src/quant_runtime/data/store.py` | 锁 payload 增加 host；`lock_state` 返回 host；`write_lock` 异常清理只删本进程创建的 inode |
| `python/quant_runtime/src/quant_runtime/data/cli.py` | 新增 `cleanup`（`--dry-run`/`--apply`）、`lock inspect`/`lock recover`、`recover`（`--dry-run`/`--report`/`--apply --confirm`）；`update --dry-run`；`backfill --store` |
| `python/quant_runtime/src/quant_runtime/data/errors.py` | 新增 `CLEANUP_UNSAFE`（2）、`RECOVERY_UNSAFE`（7）、`LOCK_RECOVERY_UNSAFE`（7） |
| `python/quant_runtime/tests/test_data_store_maintenance.py` | 23 个维护/恢复/锁测试，含 promotion 失败回滚与锁恢复审计失败回归 |
| `python/quant_runtime/tests/test_data_cli.py` | `TestStoreCli` 6 个端到端 CLI 测试；`cleanup --dry-run` 显式覆盖 |
| `docs/DATA_SCHEMA.md` | 新增 §3.1.2 维护/恢复/增量写路径 |
| `docs/TECHNICAL_DEBT.md` | D-47/D-48 关闭，D-46 mitigated；新增 D-52…D-55 |

### E.2 提交与恢复语义

- Manifest 仍是唯一提交记录。清理、恢复、update、backfill `--store` 都最终
  经过 `import_staging_file()`，没有绕过 manifest 直接写 Parquet 的路径。
- 清理默认 dry-run；`--apply` 在锁内重新读取并验证 manifest，保护 current、
  previous 与 revision 引用，只删除 temp/未引用 generation/未引用 revision；
  corrupt 需显式 `--include-corrupt`；审计写 `audit/cleanup-*.json`。
- 锁恢复只接受同 host、PID 不存在、锁龄达标且精确 token；先移入 quarantine
  再复核 token，活跃/其他主机/损坏锁一律拒绝。
- 恢复不采用未提交 generation；有效 manifest 下把未提交/临时/损坏未引用文件
  移入 `quarantine/<UTC>-<rand>/`。仅当 manifest 缺失/损坏且恰好一个
  `manifest.json.tmp.*` 可验证时提升该 temp；无候选、多候选、引用文件损坏
  或 unknown 文件均拒绝 `--apply`。最终校验失败回滚已移动文件。`recover --apply` 还要求显式 `--confirm`，避免仅凭 `--apply` 误触发恢复。
- `update` 以 manifest 最后一根已提交 Bar 为锚，回退一个 timeframe 取数；
  `--dry-run` 不写 staging/ generation/ manifest；无新增数据不产生 generation。
- `backfill --store` 保留 A1 staging，再显式导入完整 staging；空批次不导入，
  不完整批次由同一批校验拒绝。

### E.3 测试与真实文件证据

- `test_data_store_maintenance.py`：21 passed。
- `test_data_cli.py::TestStoreCli`：6 passed。
- 全量 Python：**363 passed, 10 skipped**（Python 3.13.5，pyarrow 26.0.1；
  跳过项为既有无 MT5 环境用例）。
- fixture 真实文件 E2E（临时目录、真实 Parquet/manifest/lock，不是 mock）：
  `backfill --store` 写入 4 根 H1；同数据 `update` 为 unchanged 且不新增
  generation；最新 Bar 变化生成 1 个 revision 和 generation 2；`verify`
  rows=4、revision_files=1；人为写入的未引用 `g0099` 被 cleanup dry-run 识别、
  `--apply` 删除且写审计；`recover --dry-run` 为 clean。所有步骤退出码 0。
- 真实 Windows 陈旧锁演练：子进程创建锁后被 kill（PID 3452），
  `lock inspect` 分类 `stale_pid_missing`、`can_recover=true`；
  `lock recover --confirm-token <token>` 退出 0 并写
  `audit/lock-recover-*.json`；活跃同 host 锁分类 `active_same_host`，
  recover 退出 7 且锁保留。

### E.4 真实 MT5 验收状态（未执行）

本机 `terminal64.exe` 在运行，但 `quant-data doctor --json` 与显式
`--terminal "C:/Program Files/MetaTrader 5/terminal64.exe"` 均退出 3：
`terminal_unavailable`，`MT5 initialize failed (last_error=-6: Terminal:
Authorization failed)`。因此真实 MT5 的增量/重复/无新增/跨月/中断恢复演练
**未执行**，必须由已授权登录的 operator 补做；不得用 fixture 结果冒充。

### E.5 与 A2-1/D33 的兼容性

- A1 命令 `doctor/ranges/backfill/update` 保留；无 manifest 时 `update`
  仍走原 A1 staging fallback。
- A2-1 的 16 列 schema、manifest/revision 字段、`import`/`status`/`verify`
  不变；A2-2 只增加显式维护与写路径。
- 未修改 Rust、Proto、Web、engine-server、D33-A～F 安全边界，未引入新框架/
  消息队列/数据库。

### E.6 残余边界

D-46 仍非 ACID（已按解除条件 mitigated）；D-52 `update`/`recover` 的
全量回读校验随历史线性增长；D-53 真实 MT5 验收待 operator；D-54
quarantine/audit 不自动清理；D-55 cleanup 审计文件非事务化。以上均登记为
P2/P3，不阻断 A2-2 的安全实施。
