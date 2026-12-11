# M3 验收标准

- 版本：1.0
- 日期：2026-12-08
- 状态：**标准已定，M3 整体验收未完成。M3.1 阶段门已交付（§4bis）；M3.2 已通过人工验收（§4ter、§4ter.5）；M3.3 验收证据核对通过（ACCEPTED，§4quater、§4quater.6），待人工审查确认**
- 对应计划：`docs/M3_IMPLEMENTATION_PLAN.md`
- 上位决策：[ADR-0015](adr/0015-worker-supervision.md)（Accepted）

本文件只定义"什么算做完"。它不是验收报告——报告要在 M3 代码写完之后，
用现场重跑的证据填进 §5，届时本文件的 §5 才会从空模板变成结论。**现在不得
预填任何数字**，预填等于伪造验收。

---

## 1. 通过的定义

M3 通过需要**同时**满足五个条件。任一不满足即为不通过：

1. §2 的功能验收全部勾选，且证据是现场重跑得到的。
2. §3 的测试清单逐套件达标，用例数不低于 M2 基线。
3. §4 的性能指标全部有实测数值且达标。
4. §6 的债务关闭条件全部满足。
5. 六条验收命令全绿（见 §3.4）。

不通过时的处置：回到对应任务修复，不得通过调整本节定义来"达成"通过。

---

## 2. 功能验收

### 2.1 进程生命周期（对应 G-1、D-09）

| 编号 | 验收项 | 判定方法 | 状态 |
| --- | --- | --- | --- |
| F-1 | 配置启用的 worker 在引擎启动后被拉起 | `GetHealth` 出现该组件且为 `Serving` | 待验 |
| F-2 | 首行非 `hello` 时按 `start_timeout_ms` 判启动失败 | 假 worker 只输出日志 → 组件变 `Down`，detail 含超时 | 待验 |
| F-3 | 心跳在 `heartbeat_timeout_ms` 内未到达 → `Degraded` | 假 worker 静默 → 状态降级，detail 含 `no heartbeat for ...` | 待验 |
| F-4 | 心跳恢复后回到 `Serving` | 假 worker 恢复发言 → 状态回升 | 待验 |
| F-5 | 子进程被 `kill -9` / `TerminateProcess` 后自动重启 | 杀进程 → `Exited` → `Starting` → `Serving` | 待验 |
| F-6 | 连续失败达 `max_attempts` 后进入 `CrashLoop` 且不再重启 | 反复杀 → 状态停在 `CrashLoop`，无新 pid | 待验 |
| F-7 | 稳定 `stable_reset_ms` 后失败计数归零 | 恢复后等待 → 再杀一次应重新从 attempt 1 计数 | 待验 |
| F-8 | 优雅停止按四阶段顺序执行 | 审计日志顺序 `stop → SIGTERM → SIGKILL`，耗时符合配置 | 待验 |
| F-9 | 引擎退出后无存活的直接子进程 | 退出后检查进程表 | 待验 |
| F-10 | `enabled = false` 的 worker 完全不出现 | 健康快照无该组件，无进程 | 待验 |

### 2.2 健康集成（对应 G-2、D-20）

| 编号 | 验收项 | 判定方法 | 状态 |
| --- | --- | --- | --- |
| H-1 | worker 状态出现在同一 `HealthSnapshot` 中 | `GetHealth` 响应含多组件 | 待验 |
| H-2 | 未启动的 worker 不出现在快照中 | 快照只含 core-engine | 待验 |
| H-3 | 任一 worker `Down` 时整体 `overall()` 为 `Down` | 杀 worker 且不重启时查询 | 待验 |
| H-4 | `detail` 经脱敏，不含 token 或密码 | 注入含 token 的 stderr 日志后检索 | 待验 |
| H-5 | `detail` 长度 ≤ 200 字节 | 超长 detail 被截断 | 待验 |
| H-6 | `HealthProbe` 之外无第二个健康接口 | 代码检索确认 | 待验 |

### 2.3 协议与兼容（对应 G-3、G-4、G-5）

| 编号 | 验收项 | 判定方法 | 状态 |
| --- | --- | --- | --- |
| P-1 | worker 端协议与 Rust 解码器一致（golden 行） | 双向契约测试通过 | 待验 |
| P-2 | 未知字段与未知行类型被忽略 | 喂入含额外字段的行，不报错 | 待验 |
| P-3 | 超长行被截断并计数，不断流 | 喂入 8 KiB+ 行 | 待验 |
| P-4 | `heartbeat.at` 不影响活性判定 | 喂入伪造的未来时间戳，仍按到达时间判定 | 待验 |
| P-5 | 对外 proto 与协议版本未变 | `git diff proto/` 为空；`PROTOCOL_VERSION` 不变 | 待验 |
| P-6 | D-13 已修复：落后 pump 恢复后不再谎报已同步 | 专门的回归测试 | **通过**（2026-12-11，§4quater.6；`p6_a_real_pump_lag_is_never_reported_as_a_complete_resume`） |
| P-7 | D-19 有书面结论 | 评审记录（改或不改 + 理由） | 待验 |
| P-8 | D-21 已接线或已删除 | 配置项被读取，或已移除且文档同步 | 待验 |

### 2.4 安全边界

| 编号 | 验收项 | 判定方法 | 状态 |
| --- | --- | --- | --- |
| S-1 | 无任何 RPC 能启动/停止/重启 worker | 方法枚举测试 + 代码检索 | 待验 |
| S-2 | 命令行中无密钥；凭据只经环境变量 | 配置校验拒绝含密钥的命令行 | 待验 |
| S-3 | worker 不监听端口 | 启动后检查无 listen socket | 待验 |
| S-4 | 启动/失败/重启/停止各有审计记录 | 检索审计输出 | 待验 |
| S-5 | 文档如实声明"非安全沙箱" | 人工核对 ADR-0015 与本文档 | 待验 |

---

## 3. 测试清单

### 3.1 最低用例数

| 套件 | M2 基线 | M3 最低要求 | 说明 |
| --- | --- | --- | --- |
| Rust `cargo test --workspace` | 249 | 249 + ≥ 45 | 新增：配置 ≥ 12、状态映射 ≥ 8、契约 ≥ 4、spawn ≥ 5、心跳 ≥ 4、崩溃 ≥ 6、关停 ≥ 4、端到端 ≥ 2 |
| Python `pytest` | 57 | 57 + ≥ 10 | worker 协议实现 |
| Web `npm test` | 73（68 + 5 skip） | 不低于 73 | M3 不改 Web，不得下降 |
| 集成 `integration.sh` | 全部通过 | 全部通过 + worker 阶段 | 新增一个阶段 |

### 3.2 分布要求

1. 八个 `WorkerState` 分支每个至少一例。
2. 六条配置校验规则每个至少一正一反两例。
3. 每个真实进程测试必须带超时，否则不算达标。
4. 不允许 `#[ignore]` 掉的用例计入数量。

### 3.3 禁止事项

- 不得删除 M2 的任何用例。
- 不得把断言放宽以让测试通过。
- 不得用 sleep 代替同步原语（超过 100 ms 的固定 sleep 视为不合格）。
- 不得让测试互相依赖执行顺序。

### 3.4 验收命令

```
cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
pytest python/quant_runtime/tests
npm --prefix web test
bash scripts/integration.sh
```

六条全绿是必要条件。任一条需要"重试一次才过"即视为不稳定，不得验收。

### 3.5 证据要求

验收报告中的每条证据必须包含：命令原文、退出码、关键输出行、执行时间戳。
**不得引用本文档的预期值充当实测值。**

---

## 4. 性能验收

对照 `docs/performance/M2_BASELINE.{md,json}`，release 构建，空载桌面，
必须显式设置 `QUANT_ENGINE_BIN=<repo>/target/release/quant-engine.exe`。

| 编号 | 指标 | 目标 | 实测 | 状态 |
| --- | --- | --- | --- | --- |
| PF-1 | `snapshot()` 开销（8 worker） | ≤ 100 µs p99 | | 待测 |
| PF-2 | supervisor 空转 CPU（2 worker） | < 0.1% 单核 | | 待测 |
| PF-3 | 启动到首个 `hello` | ≤ 2 s p95 | | 待测 |
| PF-4 | 检测到子进程死亡 | ≤ 2 × heartbeat_interval_ms | | 待测 |
| PF-5 | kill 后恢复 `Serving` | ≤ 3 × base_delay_ms | | 待测 |
| PF-6 | `ping` p50 回退 | ≤ +10% | | 待测 |
| PF-7 | 内存增量 | ≤ 4 MiB / worker | | 待测 |

PF-6 特别说明：M2 基线 `ping` p50 为 129.5 µs，M3 上限约 142 µs。同参数
（`--label`、迭代次数、payload）重跑才有可比性。

---

## 4bis. M3.1 阶段门记录（2026-12-08）

本记录只覆盖 M3.1（`[[workers]]` 配置 schema 与六条校验规则），**不构成 M3
验收**：§2 的功能验收仍全部未勾选，§5 仍然为空。它证明的是"进入 M3.2 的前置
条件已满足"。

### 4bis.1 交付范围

| 项 | 结果 |
| --- | --- |
| `Config.workers: Vec<WorkerConfig>`，`#[serde(default)]` | 已实现，旧配置文件一字不改仍可启动 |
| 六条校验规则 | 全部实现，每条一个稳定规则名进入错误信息 |
| 错误信息含 worker 名与规则名 | 形如 `workers[0] ("python-runtime") violates rule "heartbeat-window": …` |
| `enabled = false` 无副作用 | 命令解析规则在文件系统查询之前短路返回 |
| 单文件堆积 | 拆为 `crates/engine/src/config/workers.rs`（`config.rs` 原地改名 `config/mod.rs`） |

六条规则标识符（错误信息与审计记录共用）：

`name`、`heartbeat-window`、`start-timeout`、`command`、`restart-bounds`、`credentials`。

**唯一未实现的一条**：`restart.max_delay_ms >= restart.base_delay_ms`。它是真
不变量，但读取这两个字段的是 M3.6 的退避代码；现在只实现一半会报出一个
supervisor 还无法处置的违规。已记入 ADR-0015 §M3.1 implementation record 与
`docs/TECHNICAL_DEBT.md`。

### 4bis.2 现场重跑证据

| 命令 | 结果 |
| --- | --- |
| `cargo test -p quant-engine --lib config::workers` | 26 passed，0 failed |
| `cargo test --workspace` | **275 passed**（M2 基线 249 + 新增 26，一例未减） |
| `cargo fmt --all -- --check` | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | 零告警 |
| 新依赖 | 无。仅用既有 `serde`、`toml`、`tracing` 与 `std` |

### 4bis.3 与 M2 的兼容性

`[[workers]]` 缺席时 `workers` 为空 `Vec`，`validate_workers` 立即返回 `Ok`。
`config/dev.toml`、`config/test.toml`、`config/auth.toml` 均未修改，全部仍可加载
（由 `a_configuration_without_a_workers_table_still_validates` 守住）。

### 4bis.4 本阶段不声称的事

- 不声称 supervisor 存在：`crates/worker-supervisor` 尚未创建（M3.2）。
- 不声称任何进程被启动、任何健康组件出现。
- 不声称 `heartbeat_timeout_ms` 等数值已在运行时被真正使用——M3.1 只校验它们
  的关系，读者不得把"被校验"误读为"被接线"（D-21 的教训）。

---

## 4ter. M3.2 阶段门记录（2026-12-09）

本记录只覆盖 M3.2（`worker-supervisor` crate 骨架、`WorkerState`、`report()`
纯映射），**不构成 M3 验收**：§2 的功能验收仍全部未勾选，§5 仍然为空。

### 4ter.1 交付范围

| 项 | 结果 |
| --- | --- |
| 新 crate `crates/worker-supervisor` | 已创建，依赖仅 `quant-engine` |
| 八种 `WorkerState` | `Disabled`、`Starting`、`Ready`、`Stale`、`Exited`、`CrashLoop`、`Stopping`、`Stopped` |
| `report(&self, component, now) -> Option<ComponentReport>` | 纯函数：无 I/O、无时钟读取，时间由参数传入 |
| `Disabled` 返回 `None` | 已实现；未启动的组件不出现在快照中 |
| 状态映射单测 ≥ 8 项 | **16 项**，八种状态全覆盖 |

映射表严格照抄 ADR-0015 §3：

| `WorkerState` | `Health` | `detail` |
| --- | --- | --- |
| `Disabled` | *(不记录，返回 `None`)* | — |
| `Starting{attempt}` | `Degraded` | `starting (attempt 2)` |
| `Ready{pid}` | `Serving` | `ready, pid 1234` |
| `Stale{last_beat}` | `Degraded` | `no heartbeat for 7.5s` |
| `Exited{code: Some(1)}` | `Down` | `exited with code 1, restart in 2s` |
| `Exited{code: None}` | `Down` | `exited without a status code, restart in 1.5s` |
| `CrashLoop{failures, window}` | `Down` | `crash loop: 5 failures in 300s` |
| `Stopping` / `Stopped` | `Down` | `stopped by operator` |

两个为"不伪造事实"而做的取舍：

- 信号致死没有退出码时，写 `exited without a status code` 而不是编一个 `0`。
- `detail` 在落入 `ComponentReport` 前裁到 `MAX_DETAIL_BYTES`（200），且裁切
  回退到字符边界——M3.5 会开始引用子进程 stderr，那里可能是任意 UTF-8，
  `&s[..200]` 会 panic。

### 4ter.2 现场重跑证据

| 命令 | 结果 |
| --- | --- |
| `cargo test -p quant-worker-supervisor` | **16 passed**，0 failed |
| `cargo test --workspace` | **307 passed**（M3.1 基线 291 + 新增 16，一例未减） |
| `cargo fmt --all -- --check` | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | 零告警 |
| 新依赖 | 无。仅 `quant-engine` 与 `std` |

### 4ter.3 边界核查

| 检查 | 结果 |
| --- | --- |
| `git diff 07d5c7d -- crates/engine-api/` | 空（零改动） |
| `worker-supervisor/Cargo.toml` 含 tonic/prost/axum/hyper/engine-server/tokio | 无 |
| `src/` 中 `Command::new` / `std::process` / `std::fs` | 无 |
| 生产代码（`state.rs:1-233`）中的瞬时时钟读取 | 无；`Instant::now()` 全部在 `#[cfg(test)]` 内作为传入参数 |
| 启动任何子进程 | 无 |

### 4ter.4 本阶段不声称的事

- 不声称能启动进程：`spawn`、stdio、握手、心跳、重启、关停全部未实现（M3.4–M3.7）。
- 不声称 `WorkerSupervisor` 存在：本阶段只有状态机与映射，`HealthProbe` 实现
  与接线在 M3.8。
- 不声称 `Config.workers` 在运行时被消费：M3.2 的 crate 不读取配置。
- 不声称 Windows `.cmd`/`.bat` 的实际启动已验证——D-27 仍然开着（M3.4）。

---

### 4ter.5 人工验收记录

| 项 | 值 |
| --- | --- |
| 阶段 | M3.2（`worker-supervisor` 骨架、`WorkerState`、`report()` 纯映射） |
| 提交 | `5ee5e1e`（代码）、`a1acdf7`（阶段门文档） |
| 结论 | **通过** |
| 日期 | 2026-12-09 |

验收方给出的依据（逐条对应 §4ter.1–4ter.3 的证据）：

1. 新增 `worker-supervisor` crate，依赖边界符合要求。
2. 八种 `WorkerState` 均已实现。
3. `report()` 保持纯函数设计。
4. 时间差采用 saturating 处理。
5. `detail` 裁切保证 UTF-8 字符边界安全。
6. 新增 16 项测试。
7. Workspace 测试 307 passed，0 failed。
8. fmt、clippy 全部通过。
9. 未引入进程启动、文件系统操作及运行时依赖。
10. 文档和阶段提交记录已同步。

随验收一并下达的后续约束：

- 保留 M3.2 两个提交，**不进行无必要的重构**。
- **D-27 保持开放**，直到 M3.4 实际验证 Windows `.cmd`/`.bat` 启动行为。
- 不提前实现 M3.4–M3.8 的功能。
- 进入 M3.3 需人工批准；批准前只提交任务范围与设计，不写实现代码。

---

## 4quater. M3.3 阶段门记录（2026-12-09）

### 4quater.1 交付范围

| 文件 | 状态 | 内容 |
| --- | --- | --- |
| `python/quant_runtime/src/quant_runtime/protocol.py` | 新增 | 行构造与解析，无 I/O、无时钟、无线程 |
| `python/quant_runtime/src/quant_runtime/worker.py` | 新增 | `LineReader`（有界读取）、读线程、心跳循环、两条关停路径 |
| `python/quant_runtime/src/quant_runtime/__init__.py` | 修改 | 改为 PEP 562 惰性导出，使包导入不再拉入 `grpc` |
| `python/quant_runtime/src/quant_runtime/__main__.py` | 修改 | `worker` 子命令在**任何传输导入之前**分发 |
| `python/quant_runtime/tests/test_worker.py` | 新增 | 26 项：主路径、容错、协议线、退出路径、契约、sink 的 flush 契约 |
| `python/quant_runtime/tests/test_worker_bounds.py` | 新增 | 25 项：`MAX_LINE_BYTES` 边界与重同步 |
| `python/quant_runtime/tests/test_worker_contract.py` | 新增 | 13 项：golden lines，逐字节固定协议 |
| `docs/M3.3_TASK_BRIEF.md` | 修改 | v1.0 → v1.1；§6 歧义修正；新增 §2.8 输入边界 |

零 Rust 改动、零 proto 改动、零新依赖。

### 4quater.2 现场重跑证据

| 命令 | 结果 |
| --- | --- |
| `cd python/quant_runtime && python -m pytest tests -q` | **111 passed, 10 skipped** |
| `cargo test --workspace` | **307 passed, 0 failed**（与 M3.2 基线一致） |
| `cargo fmt --all -- --check` | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | 零告警 |

端到端（真实子进程，`python -m quant_runtime worker --heartbeat-interval-ms 80`，
向 stdin 写入 `{"type":"stop"}`）：

```
rc = 0
   {'type': 'hello', 'protocol': 1, 'worker': 'python-runtime', 'version': '0.1.0', 'pid': 16740}
   {'type': 'heartbeat', 'seq': 1, 'at': '2026-12-09T02:10:04Z', 'status': 'serving', 'detail': ''}
   {'type': 'heartbeat', 'seq': 2, 'at': '2026-12-09T02:10:04Z', 'status': 'serving', 'detail': ''}
   {'type': 'bye', 'reason': 'shutdown requested'}
stderr: <empty>
CRLF present: False
```

这次端到端的**能力边界**必须写清楚。它在子进程退出后一次性读走全部输出，因此只能
证明「没有丢行、没有 CRLF、退出码正确」，**不能证明逐行 flush**——一个把输出全部攒到
进程退出才刷的 worker，会给出完全相同的输出。逐行 flush 由 4quater.4ter 的五个用例在
进程内证明：那里用的是真正块缓冲的管道，以及能区分 `write` 与 `flush` 的 sink。

### 4quater.3 实施中发现并修复的缺陷

1. **超长行判断顺序错误（真实缺陷，被测试抓住）。** 首版 `LineReader` 先查换行、
   再查长度，于是一次 `read(4096)` 若恰好带回整条超长行，`find(b"\n")` 会先命中，
   整行被原样返回，长度上限**从未生效**。四个边界测试同时失败暴露了它。修正为
   **先判长度、再找换行**，并区分两种超限：缓冲已超限（进入排空态）与换行已到达
   但行长超限（直接返回 `OVERSIZE`）。
2. **包导入急切加载 `grpc`（阻断已批准约束）。** `quant_runtime/__init__.py`
   原先在导入时 `from quant_runtime.client import SystemClient`，而
   `python -m quant_runtime worker` 必然先执行包 `__init__` —— 因此"不 import
   grpc"在结构上不可能成立。改为 PEP 562 惰性导出后，`import quant_runtime`
   不再加载 grpc（有回归测试守护），`from quant_runtime import SystemClient` 行为不变。
3. **worker `--help` 文本含非 ASCII 字符。** 本机 stdout 编码为 `gbk`，help 文本
   中的 `§` 被渲染成 `��`。改为纯 ASCII 文本，并加测试断言 help 输出可被
   `decode("ascii")`。
4. **入口分派误匹配。** 首版用 `"worker" in argv` 判断，会把合法的
   `--target worker version` 误当成 worker 子命令。改为只在 `argv[0]` 上判断，
   并加测试固定该行为。

### 4quater.4 边界核查

| 检查 | 方法 | 结果 |
| --- | --- | --- |
| 不 import grpc | 子进程 `import quant_runtime.worker` 后查 `sys.modules` | `False` |
| 不启动子进程 | AST 扫描 `worker.py` 的 import，禁用 `subprocess`/`multiprocessing` | 通过 |
| 协议线纯 ASCII | `out.getvalue().decode("ascii")` | 通过 |
| 行尾为裸 `\n` | 断言 `b"\r\n" not in raw` | 通过 |
| 超过 8192 字节被丢弃且可恢复 | `test_worker_bounds.py` 25 项 | 通过 |
| 超长行之后的 `stop` 仍生效 | `test_a_stop_after_an_oversized_line_still_works` | 通过 |
| `stop` 不等待下一个节拍 | 5000ms 节拍下实测 < 2s | 通过 |

### 4quater.4bis 验收复核：测试时序（2026-12-09，提交 `dc97ae3`）

验收方指出 `test_worker.py` 的 `PipeFeeder._run()` 以 `time.sleep(delay)` 驱动输入，
并对照 §3.3「不得用 sleep 代替同步原语（超过 100 ms 的固定 sleep 视为不合格）」
要求判定。**结论：构成违反，已改为事件驱动。**

**判定依据。** 原来的延迟是 `0.12`、`0.25`、`0.3`、`0.15` 秒，全部越过 §3.3 的
100 ms 线。更重要的是用途：这些 sleep 表达的是「等 worker 发出若干行之后，再写入
下一段输入」这一**顺序断言**，却写成了「睡够 N 毫秒，赌它已经发出」。这正是
§3.3 禁止的用法——它把一条关于顺序的事实，变成了一次对调度器的赌博。对照组
`test_a_stop_after_an_oversized_line_still_works` 尤其明显：断言的是「超长行之后
的 stop 仍然生效」，而能否生效与等多久毫无因果关系。

**修法。** 新增 `RecordingSink`：带 `threading.Condition` 的写入端，在**换行
边界**把完整行入账并 `notify_all`。`PipeFeeder` 的脚本单元由 `(delay, payload)`
改为 `(after_lines, payload)`，语义是「当 sink 已积累 `after_lines` 行时写入」，
`0` 表示不等待。`worker.run` 的 `out_stream` 由 `io.BytesIO` 换成
`RecordingSink`，断言仍然在 worker 返回后对**全部**行执行。

**但这一版把 flush 契约写成了一句不成立的注释。** 首版 `RecordingSink` 在
`write()` 里就入账并唤醒，`flush()` 是空操作；注释却声称「a worker that
buffered its output would never wake a waiter」。两者相反。后果是删掉 `emit()`
里的 `out_stream.flush()`，全部用例仍然通过（见 4quater.4ter 的变异对照），
即该保证当时**并未被测试**。已在 4quater.4ter 修正。

**断言强度未降低。** 唯一放宽的是把 `seqs` 的非空断言由「存在心跳」改为显式
`len(seqs) >= 2`——原来只断言 `"heartbeat" in kinds`，即一条心跳即可通过；现在
要求至少两条。其余断言逐字保留。

| 项 | 改前 | 改后 |
| --- | --- | --- |
| `time.sleep` 出现次数（`tests/`） | 1（`PipeFeeder._run`） | **0** |
| 超过 100 ms 的固定 sleep | 4 处（0.12/0.15/0.25/0.3） | **0** |
| `test_worker.py` 用例数 | 22 | **22** |
| `test_worker.py` 耗时 | 3.94 s | **1.01 s** |
| 全套 Python 用例 | 107 passed / 10 skipped | **107 passed / 10 skipped** |
| Rust workspace | 307 passed | **307 passed** |

**稳定性证据。** 连续 6 次执行 `pytest tests/test_worker.py -q`，六次耗时依次为
`1.03s / 1.01s / 0.99s / 0.97s / 0.99s / 0.98s`，方差极小——去掉了对固定延时的
依赖后，用例不再随机器负载漂移。（原文把六次记成了「连续 5 次」，此处改正。）

**残留的等待。** 有两处 2 s 上界，都不是同步原语：`PipeFeeder.__exit__` 的
`join(timeout=5.0)`，以及 `test_a_line_reaches_a_buffered_pipe_immediately` 里
读线程的 `arrived.wait(timeout=2.0)`。前者用于发现「喂入线程卡死」，后者用于发现
「行没被 flush 出来」——两者都是**失败判定**，条件成立即刻返回，不做任何固定时长
的睡眠。§3.3 针对的是用固定 sleep 当同步手段，不是禁止有界等待。

`PipeFeeder` 的门控超时现在会让测试**显式失败**而不是静默继续：超时时不再写入
（写入会让运行在门控从未满足的情况下变绿），并把失败记录到 `_failure`，由
`__exit__` 在测试线程上抛成 `AssertionError`。

### 4quater.4ter 验收复核：flush 契约（2026-12-09，提交 `eb2e0bd`）

验收方指出 4quater.4bis 的 `RecordingSink` 使 flush 保证事实上未被测试。
**结论：成立，已修正。**

**判定依据。** 三处叠加，任何一处单独都足以让结论不成立：

1. `RecordingSink.write()` 完成入账并 `notify_all`，`flush()` 是空操作。删掉
   `emit()` 的 `out_stream.flush()`，等待方照样被唤醒。
2. `PipeFeeder` 调用 `wait_for_lines()` 却不看返回值。门控超时后它照常写入，
   于是「顺序前提从未满足」的运行仍然是绿的——这正是 §3.3 想去掉的那类侥幸。
3. `test_a_line_is_readable_immediately_after_it_is_written` 用
   `buffering=0` 的无缓冲流，`flush()` 在其上是恒等操作，从结构上不可能证明必要性。

**修法。**

| 项 | 改前 | 改后 |
| --- | --- | --- |
| `write()` | 入账 + 唤醒 | 只入缓冲，不发布不唤醒 |
| `flush()` | 空操作 | 提交完整行 + `notify_all` |
| 半行（无换行结尾） | 不可能出现 | 保留为 pending，不当作一行 |
| 门控超时 | 静默继续写入 | 停止写入，`__exit__` 抛 `AssertionError` |
| 管道用例 | `buffering=0`，`flush` 恒等 | 块缓冲 `io.BufferedWriter`，不 close 直到断言之后 |

**变异对照（决定性证据）。** 在 `worker.py` 的 `emit()` 中把
`out_stream.flush()` 替换为 `pass`，跑同一套 `test_worker.py`：

| 测试文件 | 变异下的结果 |
| --- | --- |
| 改前（提交 `dc97ae3`） | **22 passed** —— 完全没察觉 |
| 改后（本轮） | **17 failed, 9 passed** |

这一对照就是本轮修复的全部意义所在：改前那 22 个通过并不包含任何 flush 证据。

**新增四个用例。**

| 用例 | 断言 |
| --- | --- |
| `test_write_alone_does_not_publish_a_line` | `write()` 后 `lines == []`、`pending` 仍持字节、`wait_for_lines(1, 0.2) is False` |
| `test_flush_publishes_the_pending_line` | `flush()` 后 `lines == [b'{"type":"hello"}']`、`pending == b""`、等待方被唤醒 |
| `test_flush_does_not_publish_a_trailing_fragment` | 半行不被当作一行；补齐换行后才发布 |
| `test_the_worker_flushes_every_line_it_writes` | 正常跑完后 `pending == b""`，且 hello 在首、bye 在尾 |

第三个用例覆盖「换行边界识别与完整行记录」这一保留要求：`flush()` 只提交到最后一个
换行符为止，尾部残片留在 pending。

**能力边界（不声称的事）。** 逐行 flush **没有**被任何子进程用例独立验证。
`test_worker.py` 里确有三处 `subprocess.run`（`test_the_worker_module_does_not_import_grpc`、
`test_the_package_does_not_load_grpc_on_import`、`test_the_lazy_exports_still_resolve`），
但它们全部用 `capture_output=True` 在**进程退出后**一次性取输出，用于探测 `sys.modules`
的导入契约——这种读法对「逐行 flush」完全不敏感，攒到退出再刷也给同样结果。
4quater.2 的端到端同样是手工运行、退出后一次性读。

所以逐行 flush 的证据全部来自进程内用例，其可信度建立在上面那张变异对照表上，
而不是建立在任何子进程输出上；M3.4 真正 spawn worker 时才具备做该验证的条件。

### 4quater.5 本阶段不声称的事

- 不声称 supervisor 能拉起 worker —— **spawn 是 M3.4**。
- 不声称心跳被真正判定 —— **判定逻辑是 M3.5**，本阶段只保证"发得出来"。
- 不声称 worker 连接引擎 —— **那是 M4**。
- 不声称 Windows `.cmd`/`.bat` 的启动行为已验证 —— **D-27 保持开放至 M3.4**。

### 4quater.6 验收记录（2026-12-11）

| 项 | 值 |
| --- | --- |
| 阶段 | M3.3（worker stdio 协议运行时） |
| 结论 | **通过（ACCEPTED）**；待人工审查确认 |
| 日期 | 2026-12-11 |
| 已提交依据 | `83f323f`（stdin 读取修复；已推送并通过 CI） |
| 本轮证据 | 工作树中的 `python/quant_runtime/tests/test_worker_subprocess.py`（4 项）与 `crates/engine-server/tests/push_channel.rs` 的 P-6 专项（1 项）；截至记录时尚未提交 |

本轮逐项核对 `docs/M3.3_TASK_BRIEF.md` §5.1 的八项要求：

| # | 要求 | 证据 | 结论 |
| --- | --- | --- | --- |
| 1 | 首行 hello，字段含 protocol/worker/version/pid | `test_hello_has_the_exact_field_set_from_the_adr`、`test_hello_serialises_to_the_documented_byte_sequence`；真实子进程用例同时校验首行类型与 pid | PASS |
| 2 | 按配置间隔持续 heartbeat，seq 单调 | `test_heartbeats_follow_the_configured_interval`（200 ms，连续 4 拍，seq 1–4，相邻间隔 0.6x–2x）、`test_heartbeats_are_monotonic_and_precede_the_farewell` | PASS |
| 3 | stdin 收到 stop 后输出 bye、退出码 0，且不要求关闭 stdin | `test_stop_is_honoured_on_a_real_subprocess_without_closing_stdin`（真实 Popen，stdin 保持打开）、`test_stop_produces_bye_and_a_zero_exit` | PASS |
| 4 | stdin EOF 后退出码 0，不输出 bye | `test_eof_exits_zero_without_a_bye` | PASS |
| 5 | 未知行、未知字段、非法 JSON 不崩溃且心跳不断 | `test_unparseable_input_does_not_stop_the_heartbeat`（garbage/blank/unknown-type/array/invalid-utf8）、`test_stop_is_accepted_in_every_shape_the_supervisor_may_send`（含 with-unknown-field） | PASS |
| 6 | 协议线纯 ASCII | `test_every_line_is_pure_ascii`、`test_every_line_ends_with_a_bare_newline`；golden 字节序列用例固定编码 | PASS |
| 7 | 不 import grpc、不打开 socket | `test_the_worker_module_does_not_import_grpc`、`test_the_package_does_not_load_grpc_on_import`；`test_no_socket_is_created_during_startup_heartbeat_or_stop` 在真实子进程中用 `sys.addaudithook` 记录 `socket.*` 事件并断言为空。**边界**：这是 Python 运行时的审计证据，不是 OS 级沙箱证明；源码检索未见 `socket` 或网络库导入，worker 运行路径只依赖标准库与 `quant_runtime.protocol` | PASS |
| 8 | 超长行安全丢弃，进程不崩溃、读线程不退出，其后 stop 仍生效 | `test_stop_after_an_oversized_line_on_a_real_subprocess`（真实 Popen，8193 字节后 stop 仍生效，说明读线程仍在运行）；`test_a_line_one_byte_over_the_bound_is_discarded` 等边界用例 | PASS |

P-6 / D-13 专项：`p6_a_real_pump_lag_is_never_reported_as_a_complete_resume`（`crates/engine-server/tests/push_channel.rs:1848`，辅助函数 `:129`）。测试在 current-thread runtime 上先发布 1 条基线事件，再同步发布 3000 条（事件总线容量 1024），使 pump 真实发生 `Lagged`；随后从 journal 的 `replay_after` 中找到真实 `Gap`（非手工注入），断言其序号晚于客户端恢复位置。客户端以 `baseline` 和同 epoch 恢复并声明 `gap-frames` 能力，断言 `Welcome.history_complete=true`、`resync_required=false`；`recover_bounded` 后断言 `ReplayComplete.contains_gap=true`、重放帧中包含该 `Gap`、`through >= gap.sequence`、`replayed == before.len()`。这证明落后 pump 的恢复窗口不会被报告为完整同步。

现场门禁（2026-12-11）：

| 命令 | 结果 |
| --- | --- |
| `python -m pytest tests -q`（`python/quant_runtime`） | **115 passed, 10 skipped**（125 collected；M3.3 四个文件 68 项，即 26+25+13+4；既有 57 项保留，即 47 passed + 10 skipped） |
| `cargo test --workspace` | **363 passed, 0 failed**；其中 `push_channel` 44 passed |
| `cargo fmt --all -- --check` | 干净 |
| `cargo clippy --workspace --all-targets -- -D warnings` | 零告警 |
| `git diff --check` | 退出码 0 |
| 稳定性复跑 | 真实子进程 4 项连续 5 次通过（1.40–1.42 s）；P-6 专项连续 5 次通过（0.07–0.10 s） |

**能力边界。** 本节只完成 M3.3 阶段门与 P-6；不声称 supervisor 能拉起 worker、不声称心跳被超时判定、不声称 worker 连接引擎，也不声称 Windows `.cmd`/`.bat` 启动已验证（D-27 仍开放）。这些分别属于 M3.4、M3.5、M4。M3.4 未启动、未授权；§2 其余条目仍按 M3 整体验收口径处理。

---

## 5. 验收结论（M3 完成后填写）

> 本节现在为空。填写时必须包含：结论（通过/不通过）、六条命令的实测输出、
> §2 各表的勾选结果、§4 七项实测值、与 M2 的逐套件用例数对比、遗留问题。

（待 M3 实施完成后填写）

---

## 6. 债务关闭条件

| 债务 | 关闭条件 | 状态 |
| --- | --- | --- |
| D-09 | `crates/worker-supervisor` 交付，F-1…F-10 全绿 | 待关 |
| D-20 | `WorkerSupervisor` 成为 `HealthProbe` 的第二个实现，H-1…H-6 全绿 | 待关 |
| D-13 | P-6 通过，且在任何 worker 真正运行之前完成 | **已关闭**（2026-12-11，§4quater.6） |
| D-19 | P-7 有书面结论 | 待关 |
| D-21 | P-8 完成 | 待关 |
| D-23 | 要么修好，要么在 `TECHNICAL_DEBT.md` 显式记为接受的风险 | 待关 |
| D-25 | 同上 | 待关 |

关闭时按 `docs/TECHNICAL_DEBT.md` §1 的规则：保留条目、改状态、补证据行。

---

## 7. 不通过的常见情形（预先声明）

这些情形看起来像"差不多过了"，实际上必须判不通过：

1. 某个测试靠 sleep 才绿。
2. `CrashLoop` 只测了"进了状态"，没测"不再重启"。
3. 关停测试只断言进程消失，没断言四阶段顺序。
4. 健康快照里有 worker 组件，但 worker 其实是假的（不读真实进程状态）。
5. 性能数字来自 debug 构建。
6. 用例总数达标但某一套件下降（用新增套件掩盖减少的用例）。
7. 证据是本文档的预期值，不是现场重跑。

---

## 8. 本文件不声称的事

- 不声称 M3 已开始，也不声称任何一项已通过。
- 不声称 §2 的验收项是完备的：它覆盖了 ADR-0015 承诺的范围，不覆盖 M4 的
  多 worker 编排与跨进程事件。
- 不替代 `docs/TECHNICAL_DEBT.md`：债务状态以那份文件为准，本文件只引用。
