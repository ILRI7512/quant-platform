# M3.4-D 基线核查

本文件是 M3.4-D 的第一阶段只读核查记录。核查完成后未重置、未覆盖、未丢弃任何
工作区内容；A/B/C 的已验收设计未被重新打开。

## 1. 实际基线

| 项 | 实测值 |
| --- | --- |
| 仓库 | `D:/A-lianghua/quant-platform-post-migration-verify` |
| 远程 | <https://github.com/ILRI7512/quant-platform> |
| 分支 | `main` |
| HEAD | `5b138fa99c3d861df852b43c6849b92280c03e37` |
| 授权基线 | `5b138fa99c3d861df852b43c6849b92280c03e37`（一致） |
| 工作树 | clean（`git status --short` 无输出） |
| 标签 | `m2-lean-audit-checkpoint`=`9e736d7e5a831e91f526c9a28030a667e05ad68f`、`m2-p0-start`=`6e6923739f0c6720d9db5b30adba6fcd3a5f5aa5` |

A/B/C 对应提交：

| 阶段 | 提交 |
| --- | --- |
| A.0 Linux 基线 Job | `d6e8b3e68c3b5fd5d51c3d7b419d2521571d9df5`（合并 `5b04caaa8286d6c6135704a8077ef96a5d6b29a2`） |
| A spawn/hello | `bb9daa8e68a689955266984d577cce4bf1fe696e`（合并 `a1a901b2b3ebc9f79a288c699a4fe748f0a36357`） |
| B 生命周期 | `6d5041c18aaab8f3fd40ee082cc669ca48de4bd7`（合并 `d0622144fc50fe7ed31b491634ce222f7a1440a5`） |
| C 排空/背压 | `aeda61638466b63c51aecca13f8b51d1ba21113f`、`7c9872a50f888c2efbebd45408af7698cd5f7568`（合并 `17d47f8e4c1495b1d824b38d8a3a0595ed839196`） |
| C 交付报告 | `5b138fa99c3d861df852b43c6849b92280c03e37`（报告 PR #6 合并） |

基线 `5b138fa` 的 CI：Run `48956185091` success，五个 Job 全部 success
（Rust `150576911201`、Linux Rust `150576937793`、Python `150576956092`、
Web `150576910618`、End-to-end `150576909688`）。其中 End-to-end 首次因宿主机
端口 `127.0.0.1:50052` 绑定失败，仅重跑失败 Job 后成功，Job 内测试未改动。

## 2. 代码结构（核查时）

`crates/worker-supervisor/src`：

| 文件 | 行数（约） | 职责 |
| --- | --- | --- |
| `lib.rs` | 58 | 公开导出 |
| `spawn.rs` | 526 | `SpawnSpec`、唯一一次进程创建、hello 握手、环境 allowlist、终止 |
| `lifecycle.rs` | 1039 | `WorkerHandle`、`supervise`、hello 后状态机、stop/kill/reap、reader 清理 |
| `logging.rs` | 424 | 有界日志队列、stdout/stderr 排空、`ReaderStatus` |
| `state.rs` | 556 | `WorkerState` 纯状态机与健康投影 |
| `error.rs` | 263 | 类型化启动/停止错误 |

测试：`tests/spawn.rs` 407 行、`tests/lifecycle.rs` 545 行、
`tests/logging.rs` 629 行；`tests/runtime.rs` 在 M3.4-D 新增。

## 3. 现有测试证据（核查时）

| 套件 | 通过数 | 说明 |
| --- | --- | --- |
| `cargo test --workspace` | 414 passed / 0 failed / 0 ignored | C 阶段交付值 |
| worker-supervisor lib（state 等） | 27 | 纯状态机/投影 |
| `tests/spawn.rs` A-01…A-12 | 12 | 7 个真实 Python 子进程，0 mock |
| `tests/lifecycle.rs` B-01…B-14 | 15 | 真实子进程 heartbeat/stop/kill/reap |
| `tests/logging.rs` C-01…C-16 | 14 | 真实 10 MiB 排空、满队列、消费者退出 |
| `quant-engine-server` `tests/real_process.rs` | 7 | 引擎侧真实进程基线 |
| `tests/push_channel.rs` | 44 | D-13/D-30 相关，不属本阶段 |

CI：五个 Job 已存在；`linux-rust` 自 A.0 起在 `ubuntu-latest` 执行
`cargo test --workspace` 与显式 `real_process`，但此前未显式列出
worker-supervisor 的 Unix 集成测试（工作区命令已包含它们）。

## 4. 六项技术债的当前状态

| ID | 登记位置 | 核查时状态 | 本阶段处置 |
| --- | --- | --- | --- |
| D-28 | `docs/TECHNICAL_DEBT.md:100` | S2/P1 open：CI 只在 Windows 运行 | 核实 Linux Job 已存在并成功；增加显式 supervisor 步骤后关闭 |
| D-39 | `docs/TECHNICAL_DEBT.md:330` | S3/P2 open：40 项历史矩阵未全执行 | 审计矩阵归属；与本阶段无关的项记录降级理由，保留债务 |
| D-40 | `docs/TECHNICAL_DEBT.md:340` | S3/P2 open：runtime 销毁后无法 wait/reap、Drop 不能 await | 改为独立 OS 线程 + 独立 current-thread runtime；新增 8 个真实进程测试 |
| D-41 | `docs/TECHNICAL_DEBT.md:341` | S4/P3 open：无真实 OS kill/wait 失败注入 | 评估后可移植性；无可验证注入面则保留 |
| D-42 | `docs/TECHNICAL_DEBT.md:347` | S3/P2 open：stdout/stderr 共用 256 队列，流间不公平 | 评估是否影响生命周期/回收；无真实消费者则保留 |
| D-43 | `docs/TECHNICAL_DEBT.md:348` | S4/P3 open：abort/Cancelled 无真实进程覆盖 | 增加“孙进程占住管道”的 test-only 注入，覆盖真实 abort 路径 |

`docs/JOURNAL_GAP_PROTOCOL.md` §10 的 40 项矩阵（S-01…S-05、R-01…R-06、
F-01…F-10、G-01…G-07、C-01…C-09、K-01…K-02、M-01）属于 Journal/Replay/客户端，
与 worker 进程启动、生命周期、排空无直接对应项；详见交付报告 §3。

## 5. 本阶段实施范围

只修改 `crates/worker-supervisor`、其测试 fixture、`.github/workflows/ci.yml`
和文档；不接入 engine-server，不进入多 Worker 调度，不修改 Journal/Replay/
Recovery/Push Channel/MT5/策略引擎，不改变 Worker 启动安全边界，不新增依赖。

D-40 的实现选择：`WorkerHandle::start` 为每个 Worker 建立一个命名 OS 线程，
线程内构建独立的 current-thread Tokio runtime；`supervise` 仍是 Child 的唯一
所有者，负责 graceful stop、强制终止与 wait/reap。调用方 runtime 被销毁时，
线程继续完成停止和回收；`Drop` 只发送 stop 请求，不 abort 监督线程。
