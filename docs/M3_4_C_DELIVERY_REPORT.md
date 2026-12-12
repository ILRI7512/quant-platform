# M3.4-C 交付报告：Worker 标准输出/错误输出排空与日志背压

结论：**M3.4-C COMPLETED WITH TECHNICAL DEBT**

- 基线：`d0622144fc50fe7ed31b491634ce222f7a1440a5`（M3.4-B 合并提交）
- 实施分支：`m3.4-c-bounded-log-drain`
- 实施提交：`aeda61638466b63c51aecca13f8b51d1ba21113f`（parent `d0622144`）
- 定点修正：`7c9872a50f888c2efbebd45408af7698cd5f7568`（clippy `map_or_identity`）
- PR：<https://github.com/ILRI7512/quant-platform/pull/5>
- 合并提交（main）：`17d47f8e4c1495b1d824b38d8a3a0595ed839196`
- 新增技术债：D-42（P2）、D-43（P3）；D-28/D-39/D-40/D-41 保持原状态。

---

## 1. 基线和最终提交 SHA

| 项 | 值 |
| --- | --- |
| 授权基线 | `d0622144fc50fe7ed31b491634ce222f7a1440a5` |
| 实施提交 | `aeda61638466b63c51aecca13f8b51d1ba21113f` |
| 修正提交 | `7c9872a50f888c2efbebd45408af7698cd5f7568` |
| PR 合并提交 | `17d47f8e4c1495b1d824b38d8a3a0595ed839196` |
| 本报告提交 | 由报告 PR 填写（见 §1.1） |

基线在实施开始前实测：`git rev-parse origin/main` 返回 `d0622144...`，与任务书一致；未重置、未覆盖远程。

### 1.1 报告提交

本报告与 `crates/worker-supervisor/src/logging.rs` 中一行重复 doc 注释的删除一起提交（纯注释，无行为变化；该重复在代码 PR 审查时发现，按“不为纯注释再开一次代码 PR”处理）。报告 PR 合并后的 main SHA 以最终答复和 GitHub 为准。

---

## 2. PR 链接及合并结果

| 项 | 值 |
| --- | --- |
| PR | <https://github.com/ILRI7512/quant-platform/pull/5> |
| 标题 | M3.4-C: bounded stdout stderr draining and backpressure |
| 合并方式 | merge commit（未 squash，未 force push） |
| 合并结果 | merged=true，sha=`17d47f8e4c1495b1d824b38d8a3a0595ed839196` |
| 直接 push main | 被 Ruleset 拒绝（GH013，要求 PR + 4 checks）；未修改 Ruleset，走正常 PR |

CI 运行：

| 运行 | ID | 结果 |
| --- | --- | --- |
| 分支 push | 48953946507 | 5/5 success |
| PR #5 | 48953952541 | 5/5 success |
| main 合并后 | 48954737678 | 见 §12 |

---

## 3. 实际修改文件与 diff

相对基线 `d0622144`：

```
 crates/worker-supervisor/src/lib.rs                |  16 +-
 crates/worker-supervisor/src/lifecycle.rs          | 349 +++++++++---
 crates/worker-supervisor/src/logging.rs            | 425 ++++++++++++++
 .../tests/fixtures/worker_fixture.py               | 152 +++++
 crates/worker-supervisor/tests/logging.rs          | 629 +++++++++++++++++++++
 docs/TECHNICAL_DEBT.md                             |   7 +
 6 files changed, 1506 insertions(+), 72 deletions(-)
```

无 `Cargo.toml`/`Cargo.lock` 变化，无新依赖，无 engine-server 或其它 crate 改动。

---

## 4. stdout reader 设计

实现：`crates/worker-supervisor/src/lifecycle.rs:798`（`read_stdout`）。

- 所有权：`spawn` 返回的 `BufReader<ChildStdout>` 被移入独立 Tokio 任务（`lifecycle.rs:451`）；reader 不持有 `Child`、不修改 `WorkerState`。
- 读取：`read_line`（`lifecycle.rs:878`）用 `fill_buf()/consume()`，单行上限 `MAX_LINE_BYTES = 8 * 1024`（`lifecycle.rs:56`）。超限行不累积内容：清空已收字节并继续排空到换行，返回 `ReadLine::Oversize { bytes }`。
- 协议兼容：`parse_line`（`lifecycle.rs:924`）保持既有 protocol-1 解析；heartbeat/bye/hello/protocol error 走生命周期事件通道，`type="log"` 或无法分类为控制消息的文本走日志队列。未知类型仍按原策略忽略。
- 控制事件与日志分离：控制事件用 `events.send(...).await`（容量 64，`lifecycle.rs:450`）可靠传递；普通日志用 `LogSink` 的非阻塞 `try_send`，reader 不会等待消费者。
- EOF/读取错误：先记录 `ReaderStatus` 与统计，再尽力向生命周期发送 `Eof`/`ReadFailed`/`Protocol`；发送失败只标记 `reader_stopped`，不 panic。
- 超长行后恢复：`Oversize` 只发送一次生命周期事件，reader 继续读下一行；C-10 证明后续 heartbeat 仍被识别。

---

## 5. stderr reader 设计

实现：`crates/worker-supervisor/src/lifecycle.rs:846`（`read_stderr`）。

- `ChildStderr` 不实现 `AsyncBufRead`，因此在线程内包一层 `BufReader::new(stderr)`（`lifecycle.rs:452`），其它边界与 stdout 相同。
- stderr **绝不进入协议解析**：每行只做有界 UTF-8 转换（`bounded_line_text`，`logging.rs:329`），截断标记随事件上报。
- 超长行：与 stdout 共用 `read_line` 的 8 KiB 上限；只记录 `bytes` 与 `truncated`，不保留内容。
- EOF / 读取错误：`ReaderStatus::Eof/Failed` 可观测；日志事件是 best-effort。
- reader 不控制 Child 生命周期；停止/终止仍由协调器唯一负责。

---

## 6. 日志队列及背压策略

实现：`crates/worker-supervisor/src/logging.rs`。

| 常量 | 值 | 位置 |
| --- | --- | --- |
| `LOG_QUEUE_CAPACITY` | 256 个事件 | `logging.rs:21` |
| `MAX_LOG_TEXT_BYTES` | 1024 B/事件 | `logging.rs:27` |
| `MAX_READER_DETAIL_BYTES` | 200 B（错误摘要） | `logging.rs:30` |
| `MAX_LINE_BYTES` | 8192 B/原始行 | `lifecycle.rs:56` |
| 生命周期事件通道 | 64 | `lifecycle.rs:450` |
| 命令通道 | 4 | `lifecycle.rs:240` |

- 单一有界 `tokio::sync::mpsc::channel(256)`（`logging.rs:204`），stdout/stderr 共用。**不使 用无界 channel。**
- 投递永远非阻塞：`try_send`（`logging.rs:311`）；`Full` 增加 `dropped_overflow`，`Closed` 增加 `dropped_closed`，reader 继续排空 OS 管道。
- 可靠 vs 有损：heartbeat/bye/protocol error/EOF 的生命周期语义走独立控制通道，不受日志丢弃影响；普通日志与“EOF/ReaderError 的日志副本”是 best-effort。EOF/错误的权威状态是 `ReaderStatus`（`logging.rs:86`）与 `WorkerLogStats`（`logging.rs:101`），不依赖队列。
- 消费者退出：receiver drop 后 `try_send` 返回 Closed，只计数，不阻塞、不 panic。
- shutdown 不等消费者：协调器不 join 消费者，停止路径只依赖控制通道与 reader 收敛。

该“单队列全局上界、非每流上界”的取舍登记为 **D-42**。

---

## 7. 内存缓冲上界计算

理论最坏驻留（不含 Tokio 运行时自身）：

1. 日志队列：`256 × (1024 B 文本 + ≤128 B 结构开销)` ≈ **294,912 B**。
   - `LogEvent` 含 stream/kind/Instant/bytes/truncated/dropped_before；128 B 为保守估计。
2. 两个 reader 的行缓冲：每 reader `8192 B 行 Vec + 8192 B BufReader 块`；2 × 16,384 = **32,768 B**。
3. 生命周期事件通道 64 × 小结构 + 命令通道 4 × 小结构：保守 **< 8,192 B**。
4. `MAX_READER_DETAIL_BYTES` 错误摘要：**≤ 200 B/reader**。

合计保守上界 **< 360 KiB**（294,912 + 32,768 + 8,192 + 400 ≈ 336,272 B），与日志总量无关。

**测量限制**：未采集进程 RSS。证据是（a）所有事件文本经 `MAX_LOG_TEXT_BYTES` 截断（C-11 实测 `longest_event_text=1024`），（b）原始行经 8 KiB 上限且超长内容不保留，（c）10 MiB 压力下队列计数停在 256、其余全部计入 drop。因此“有界”是代码常量 + 计数证据，不是 RSS 实测；报告中不把理论值冒充实测值。

---

## 8. reader 任务所有权及清理机制

- `supervise` 内创建 `stdout_reader`、`stderr_reader` 两个 `JoinHandle`（`lifecycle.rs:451-452`），由协调器独占，不暴露给调用方。
- 生命周期结束（正常退出/异常/stop/terminate）后：
  1. 进入 `READER_SETTLE_GRACE = 2 s`（`lifecycle.rs:63`）等待两个 reader 自然 EOF；
  2. 删除控制事件发送端以唤醒阻塞中的控制发送；
  3. 仍未完成的 reader 执行 `abort()` 后再 `await`，确保 JoinHandle 被消费；
  4. 归因：`Ok` 保留 reader 自己写入的状态；`Err(is_cancelled)` 记 `Cancelled`；其它 `Err` 记 `Failed`（`lifecycle.rs:599` 附近）。
- `cleanup_budget` 计入 2 s reader grace（`lifecycle.rs:246`），避免 Drop 的有界清理先于 reader 收敛。
- `WorkerHandle::take_logs`（`lifecycle.rs:305`）移交 receiver；`log_stats`（`:314`）读原子计数。消费者是否读取不影响 reader。
- 未把取消误报为 EOF：取消只写 `ReaderStatus::Cancelled`；EOF 只由真实 `ReadLine::Eof` 写入。
- 不破坏 B 阶段单一 Child 所有权：reader 从未 `kill/wait` Child。
- 2 s 后仍挂起的 abort 路径没有真实子进程覆盖，登记为 **D-43**。

---

## 9. C-01 至 C-16 测试结果

命令：`cargo test -p quant-worker-supervisor --test logging -- --nocapture`
结果：`14 passed; 0 failed; 0 ignored; finished in 1.49s`（exit 0）。C-07/C-08 位于 lib 单测。

| 编号 | 测试名 | 机制 | 结果 |
| --- | --- | --- | --- |
| C-01 | `c01_stdout_is_continuously_drained` | 真实 Python 子进程 flood，等待 `stdout_lines > 256` | PASS |
| C-02 | `c02_stderr_is_continuously_drained` | 真实子进程 stderr flood，接受 Exited/Stopped | PASS |
| C-03 | `c03_stdout_and_stderr_are_drained_concurrently` | 双线程同时写，两 reader 均推进 | PASS |
| C-04 | `c04_a_full_queue_keeps_draining_the_pipe` | 不消费日志，管道仍被排空 | PASS |
| C-05 | `c05_dropped_counter_is_accurate` | 728 行，256 入队，474 overflow | PASS |
| C-06 | `c06_a_closed_log_consumer_does_not_stop_draining` | drop receiver 后继续排空 | PASS |
| C-07 | `c07_stdout_reader_error_is_reported` | 合成 `FailingReader`（真实管道读错误不可稳定注入） | PASS |
| C-08 | `c08_stderr_reader_error_is_reported` | 同上 | PASS |
| C-09 | `c09_an_overlong_line_is_bounded` | 远超 8 KiB 单行，有界丢弃 | PASS |
| C-10 | `c10_heartbeat_is_recognized_after_an_overlong_line` | 超长行后 heartbeat 仍被识别 | PASS |
| C-11 | `c11_stdout_ten_mebibytes_are_drained` | 10 MiB stdout 压力 | PASS |
| C-12 | `c12_stderr_ten_mebibytes_are_drained` | 10 MiB stderr 压力 | PASS |
| C-13 | `c13_both_pipes_drain_ten_mebibytes_without_deadlock` | 双管道各 10 MiB 并发 | PASS |
| C-14 | `c14_shutdown_is_independent_of_log_consumption` | flood 期间 shutdown | PASS |
| C-15 | `c15_both_readers_exit` | 两个 reader 最终退出 | PASS |
| C-16 | `c16_a_full_queue_still_stops_and_reaps` | 队列满时 stop/reap | PASS |

所有进程行为测试使用真实 Python 子进程（`tests/fixtures/worker_fixture.py`），无 Mock spawn。C-07/C-08 是唯一合成 I/O 错误：在 Windows/Linux 上无法把“真实管道读失败”稳定注入，按任务书 §8 说明限制、不增加生产故障开关。全部测试有硬超时（测试侧 `timeout`），无无限挂起。

---

## 10. 10 MiB 压力测试实测数据

命令：`cargo test -p quant-worker-supervisor --test logging c11 -- --nocapture` 等。

| 测试 | 输出字节 | 行数 | 耗时 | 队列溢出 | closed | reader 终态 | 子进程终态 | 最长事件 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| C-11 stdout | 10,490,995 | 2,531 | 1.4789651 s | 2,277 | 0 | Eof | Exited(0) | 1024 B |
| C-12 stderr | 10,488,320 | 2,560 | 1.4739915 s | 2,306 | 0 | Eof | Exited(0) | ≤1024 B |
| C-13 双管道 | stdout 10,490,995 / stderr 10,488,320 | 2,531 / 2,560 | 1.4856057 s | 4,837 | 0 | 双 Eof | Exited(0) | — |
| C-05 | 128,000 | 728 | — | 474 | 0 | — | Exited(0) | — |
| C-14 shutdown | flood 中 | — | 18.3059 ms | — | — | — | Stopped（未强制） | — |

结论：10 MiB 输出期间父进程持续排空，无死锁、无永久阻塞；队列占用固定 256，溢出全部显式计数；两条管道并发时无互相等待；shutdown 不受日志消费者影响。

---

## 11. A/B 全部回归结果

| 套件 | 命令 | 结果 |
| --- | --- | --- |
| 全工作区 | `cargo test --workspace` | **414 passed / 0 failed / 0 ignored**（B 基线 394，+20） |
| worker-supervisor 单测 | `cargo test -p quant-worker-supervisor --lib` | 25 passed（含 C-07/C-08 与日志计数单测） |
| A 真实进程 | `cargo test -p quant-worker-supervisor --test spawn` | 12 passed |
| B 生命周期 | `cargo test -p quant-worker-supervisor --test lifecycle` | 15 passed（2.88 s） |
| C 日志 | `cargo test -p quant-worker-supervisor --test logging` | 14 passed（1.49 s） |
| engine-server 真实进程 | `cargo test -p quant-engine-server --test real_process` | 7 passed（5.09 s） |
| 格式 | `cargo fmt --all -- --check` | exit 0 |
| Clippy | `cargo clippy --workspace --all-targets -- -D warnings` | exit 0 |

A/B 既有测试未删除、未弱化；heartbeat/EOF/状态竞态行为保持。首次 CI 暴露本地 clippy 1.97.1 与 CI 1.100.1 的 `clippy::map-or-identity` 差异，已定点修正 `7c9872a`，之后 5 Job 全绿。

---

## 12. 五个 CI Job 的实际执行结果

### 12.1 PR #5（Run 48953952541）

| Job | Job ID | 开始–结束（UTC） | 结果 |
| --- | --- | --- | --- |
| Rust | 150567441729 | 08:45:24–08:47:31 | success |
| Linux Rust | 150567441704 | 08:45:24–08:46:02 | success |
| Python | 150567441500 | 08:45:25–08:48:45 | success |
| Web | 150567441848 | 08:45:24–08:46:25 | success |
| End-to-end (real processes) | 150568416462 | 08:48:48–08:52:09 | success |

### 12.2 分支 push（Run 48953946507）

| Job | Job ID | 开始–结束（UTC） | 结果 |
| --- | --- | --- | --- |
| Linux Rust | 150567425091 | 08:45:21–08:45:54 | success |
| Rust | 150567425096 | 08:45:22–08:47:35 | success |
| Web | 150567424670 | 08:45:21–08:46:29 | success |
| Python | 150567425111 | 08:45:21–08:48:47 | success |
| End-to-end (real processes) | 150568426999 | 08:48:49–08:51:38 | success |

### 12.3 main 合并后（Run 48954737678）

| Job | Job ID | 开始–结束（UTC） | 结果 |
| --- | --- | --- | --- |
| Linux Rust | 150569964975 | 08:54:10–08:54:42 | success |
| Rust | 150569965055 | 08:54:10–08:55:56 | success |
| Web | 150569965074 | 08:54:10–08:55:15 | success |
| Python | 150569965152 | 08:54:10–08:57:03 | success |
| End-to-end (real processes) | 150570819843 | 08:57:05–09:00:01 | success |

五个 Job 均实际启动并成功；run 48954737678 整体 conclusion=success（08:54:07–09:00:01Z）。未执行或未成功的不计为通过。

---

## 13. 技术债更新情况

`docs/TECHNICAL_DEBT.md` 新增 §11（仅 +7 行，未改旧记录）：

| ID | 级别 | 状态 | 内容 | 归属 |
| --- | --- | --- | --- | --- |
| D-42 | S3 / P2 | open | stdout/stderr 共用 256 容量队列（全局上界，非每流）；刷屏 stderr 可占满槽位使 stdout 普通日志被丢弃；EOF/ReaderError 日志副本也可能被丢弃。ReaderStatus 与 drop 计数不依赖队列，生命周期控制事件不受影响。 | M3.4-D / engine-server 接线（出现真实消费者时） |
| D-43 | S4 / P3 | open | 2 s 后 abort 与 `Cancelled` 归因无真实子进程覆盖；C-15 只证明正常 EOF，C-14 只证明 flood 期间 shutdown。需要 test-support 故障注入或平台矩阵。 | M3.4-D / 独立 test-support |

保持 open 且未改描述：D-28、D-39、D-40、D-41。D-40（runtime 销毁边界）未因 reader 清理而关闭；D-41（真实回收失败注入）仍未覆盖。

---

## 14. 越权检查

| 禁止项 | 是否发生 | 证据 |
| --- | --- | --- |
| M3.4-D | 否 | diff 仅 worker-supervisor + 技术债 |
| engine-server 接线 | 否 | `crates/engine-server` 无改动 |
| 多 Worker 调度 | 否 | 单 Child 所有权不变 |
| Journal/Replay/Recovery/Push Channel | 否 | 无相关文件改动 |
| MT5 协议/策略/交易逻辑 | 否 | 无改动 |
| GitHub Ruleset/可见性/历史 | 否 | 未调用；直接 push 被拒绝后走 PR |
| force push | 否 | 分支正常 push + merge commit |
| 删除/弱化现有测试 | 否 | 414 > 394，A/B 套件数不变 |
| 删除/弱化 D-28/39/40/41 | 否 | 仅追加 §11 |
| 新增外部依赖 | 否 | 无 Cargo.toml/lock 变化 |
| Shell 拼接 / PATH 二次查找 / .cmd/.bat | 否 | spawn 未改；A/B 测试全过 |
| 取消 env_clear/allowlist、扩大 hello 上限 | 否 | spawn.rs 未改 |
| 日志进入命令执行路径/记录凭据 | 否 | 日志只进有界队列与计数；无环境变量值输出 |

---

## 15. 最终结论

**M3.4-C COMPLETED WITH TECHNICAL DEBT**

- stdout/stderr 均持续排空，10 MiB 单管道与双管道并发压力下无死锁、无阻塞、队列固定 256、溢出显式计数。
- 生命周期控制事件与普通日志分离；日志丢弃不影响 heartbeat/EOF/stop/reap。
- reader 由协调器独占并在所有结束路径收敛；取消/失败/EOF 可区分且可观测。
- 遗留 D-42（共享队列公平性/可靠投递）与 D-43（abort 路径真实覆盖）为非阻断技术债，已在 TECHNICAL_DEBT 登记并指定后续阶段。

停止点：不进入 M3.4-D，不接入 engine-server，等待人工审查与下一阶段授权。
