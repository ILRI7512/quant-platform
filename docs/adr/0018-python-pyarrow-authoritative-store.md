# ADR-0018：Python + pyarrow 作为权威行情存储的唯一写入者

- **状态**：**Accepted**（2026-12-13）
- **日期**：2026-12-13
- **里程碑**：M4-A2-1
- **关联**：`docs/M4-A2_TECHNICAL_DECISION.md`、`docs/DATA_SCHEMA.md` §3.1、D-45…D-51
- **取代**：ADR-0005 中“M0 不落存储”的延期状态（仅行情 Parquet 部分）；SQLite/DuckDB 仍延期
- **被取代**：无

---

## 1. Context

M4-A1 已能通过只读 MT5 adapter 把历史 bar 写入 NDJSON staging，但还没有
权威历史存储。M4-A2 需要回答三个不能含糊的问题：

1. 谁写权威文件？Rust engine-server 与 Python runtime 都在仓库里，双写会带
   来跨语言 schema 漂移和锁语义分裂。
2. 什么算“已提交”？单个 Parquet 文件写入完成不等于数据集一致；需要一个
   最后更新的权威记录。
3. 重复导入、业务内容修正、崩溃和并发写如何不破坏已有数据？

约束：

- 只能复用现有 A1 `Bar`/`bar_content_hash`/`merge_bars` 契约，不能另造
  行级哈希；
- 不引入 SQLite/DuckDB/Redis/Kafka/消息总线，也不新增第二套权威存储；
- Rust 本阶段不读也不写 Parquet；
- 真实行情数据不得进入 Git（`/data/` 已忽略）。

## 2. Decision

**Python + `pyarrow==26.0.1` 是唯一权威写入者；Parquet 是唯一权威历史行情
格式；`manifest.json` 是唯一权威提交记录；Rust 只读（后续阶段）。**

具体规则：

| 编号 | 规则 |
| --- | --- |
| STORE-1 | 路径固定为 `data/market/<source>/<symbol>/<timeframe>/v1/<year>/<YYYY-MM>.g<NNNN>.parquet`，按月分区、不跨月 |
| STORE-2 | 每个 timeframe 一个 `manifest.json` 和 `revisions/<txn_id>.json`；manifest 最后原子替换 |
| STORE-3 | generation 不可变；更新写 `g<NNNN+1>`，不覆盖旧文件 |
| STORE-4 | 幂等键 `(source, symbol, timeframe, timestamp)`；行 `logical_hash` 排除 `ingest_time` |
| STORE-5 | 同键同业务内容 = `unchanged`，不写 Parquet/revision/manifest；同键业务变化 = 新 generation + 不可变 revision；批内同键冲突整批拒绝 |
| STORE-6 | 写入顺序：锁 → 校验旧 manifest → 新 generation 临时文件 + `fsync` + `os.replace` + 回读 → revision JSON → manifest 临时文件 + `fsync` + `os.replace` → 释放锁 |
| STORE-7 | 锁是 symbol+timeframe 级 `O_CREAT` + `O_EXCL` 文件锁，记录 pid/started_at/tool/token；冲突退出 7；陈旧锁不自动删除 |
| STORE-8 | 四种哈希分开：行 `logical_hash`、月 `content_hash`、文件字节 SHA-256、`store_content_hash` |
| STORE-9 | `provenance.status` 固定 `unverified`；质量状态在 A2-3 前固定 `UNKNOWN` |

### 2.1 被拒绝的方案

| 方案 | 拒绝理由 |
| --- | --- |
| Rust 写 Parquet/Manifest | 需要把 A1 契约复制到 Rust，双写锁与 schema 演进无法单点保证；且 A1 adapter 已在 Python |
| PyO3 把 Python 嵌入 Rust | 增加进程内生命周期、GIL 与崩溃边界，收益不抵复杂度 |
| SQLite/DuckDB 作为权威存储 | 与既有月分区 Parquet 设计冲突，且引入第二套事务/文件格式；分析需求可由后续只读扫描满足 |
| 文件写完即提交（无 manifest） | 无法区分 orphan 与已提交 generation，也无法原子表达多月份/多文件一致状态 |
| 覆盖旧 generation | 破坏可追溯性与并发读者的稳定快照 |

## 3. Consequences

### 3.1 Positive

- 单一写入者，A1 `Bar`/`merge_bars`/`bar_content_hash` 语义只有一份实现。
- manifest 最后替换，任何崩溃点旧 manifest 仍指向完整文件；未提交文件只会
  成为可报告的 orphan。
- 读者不需要锁：manifest 是提交点，旧 generation 不被覆盖。
- 行级逻辑哈希与字节 SHA 分离，能区分“数据变了”和“文件重新编码了”。
- 所有测试可在无 MetaTrader5 环境运行，CI 可真实写盘/回读。

### 3.2 Negative

- 跨 Parquet、revision、manifest 三次落盘不是 ACID 事务；A2-1 只保证安全
  失败，自动恢复/清理留给 A2-2（D-46/D-47）。
- pyarrow 是较大依赖，放入 `data` optional extra，纯 A1 使用不必安装（D-45）。
- 进程被杀会留下陈旧锁，需人工确认后删除（D-48）。
- 没有真实交易日历，质量状态暂为 `UNKNOWN`（D-49）。
- Rust 只读互操作尚未证明（D-51）。

### 3.3 Mitigation

- 崩溃注入测试覆盖六个提交节点；每种情况断言旧 manifest 字节不变。
- 重复导入测试断言 manifest 字节不变、generation 不增。
- 锁测试覆盖同数据集竞争、不同 timeframe 并行、异常退出释放本进程锁、
  Windows 上旧 Parquet 读取不阻塞新 generation 写入。
- 全量 Python 回归与 A1 测试同套件运行。

## 4. Implementation

| 文件 | 职责 |
| --- | --- |
| `python/quant_runtime/src/quant_runtime/data/store.py` | 路径、schema、Parquet 原子写/读、manifest 校验、锁、导入、status/verify |
| `python/quant_runtime/src/quant_runtime/data/store_manifest.py` | manifest/revision 数据类与原子文件操作 |
| `python/quant_runtime/src/quant_runtime/data/cli.py` | `import`/`status`/`verify`；A1 命令不变 |
| `python/quant_runtime/pyproject.toml` | `data` extra 与 test extra |
| `python/quant_runtime/tests/test_data_store_*.py` | 60 个 A2-1 测试 |

CLI 退出码：0 成功、2 参数、3 MT5/终端、4 数据/schema、5 超时、6
manifest/文件/哈希、7 锁冲突。

## 5. Verification

- A2-1 目标测试 60 passed；全量 Python 334 passed / 10 skipped（2026-12-13，
  Python 3.13.5，pyarrow 26.0.1）。
- 每个测试真实写盘并用 `pyarrow.parquet` 回读，校验 16 列 schema、footer
  metadata、行数与 SHA/content_hash。
- CI 以 Python 3.11 执行 `pip install -e ".[test]"` 与 `pytest tests -q`；
  具体 Run 状态见 PR。
- 未执行真实 MT5 回填；未修改 Rust/Proto/Web/engine-server。

## 6. Status

A2-1 已实施并提交 PR，**READY FOR REVIEW，不合并**。A2-2（恢复/并发/CLI 写
路径）、A2-3（质量/多周期）、A2-4（真实验收/文档/Rust 互操作）未开始，需单独
授权。
