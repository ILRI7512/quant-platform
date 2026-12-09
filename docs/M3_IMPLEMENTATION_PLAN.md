# M3 实施计划（开发任务书）

- 版本：1.0
- 日期：2026-12-08
- 状态：待人工批准后才开始编码
- 上位决策：[ADR-0015](adr/0015-worker-supervision.md)（Accepted）、[ADR-0008](adr/0008-cross-process-event-bus.md)（Accepted，不实现）
- 输入证据：`docs/M2_TECHNICAL_DEBT_AUDIT.md`、`docs/ARCHITECTURE_DEBT_FOR_M3.md`、`docs/TECHNICAL_DEBT.md`

本文件是 M3 的**唯一施工依据**。ADR-0015 记录"为什么这样决定"，本文件记录
"按什么顺序、由谁、用什么证据交付"。两者冲突时以 ADR 为准并回来改本文件。

---

## 1. 目标与非目标

### 1.1 目标

M3 只做一件事：**给平台装上进程监管的地基**，让 Python 运行时从"一个库"
变成"一个被监管的进程"，并且这个监管机制在后续三个里程碑里被复用而不是被
重写。

| 编号 | 目标 | 对应债务 |
| --- | --- | --- |
| G-1 | Worker 进程可启动、可探活、可停止、可重启 | D-09 |
| G-2 | Worker 健康并入现有 `HealthSnapshot`，不另立模型 | D-09 / D-20 |
| G-3 | 落后 pump 不再让断线客户端误以为已同步 | D-13 |
| G-4 | 给 WS 协议 minor 校验一个评审窗口 | D-19 |
| G-5 | `websocket.event_buffer` 接线或删除，不留死配置 | D-21 |

### 1.2 非目标（明确不做）

以下每一条都曾被某个相邻需求顺手带出来过，故显式拒绝：

1. **不接 MT5。** 不登录、不读账户、不发送任何交易请求。
2. **不做交易域。** 不引入 `Order`/`Position`/`Fill`/`Broker` 任何具体类型。
3. **不实现跨进程事件总线。** ADR-0008 只批准了架构方向，实现留给 M4，且
   必须有真正的消费者（行情中心）才动工。
4. **不做策略运行时、不做回测引擎、不接 LEAN。** 那是 M6 的范围。
5. **不做 RBAC 与 Scope。** M3 保留 TLS + 身份认证 + 基础授权 + 最小权限，
   `AuthPolicy` 作为注入点存在但不扩展（D-22）。
6. **不引入持久化。** 不写库、不写文件、无 WAL。
7. **不让 worker 发布事件。** 序号与 epoch 的唯一写入者仍是 journal
   （ADR-0007、风险 R-8）。
8. **不加沙箱。** M3 的隔离是故障隔离，不是安全隔离（同用户、同文件系统）。

---

## 2. 模块架构

### 2.1 新增与改动的落点

| 位置 | 性质 | 内容 |
| --- | --- | --- |
| `crates/worker-supervisor/` | **新增 crate** | `WorkerSupervisor`、`WorkerHandle`、状态机、退避策略、stdio 协议编解码 |
| `crates/engine/src/config.rs` | 扩展 | 新增 `workers: Vec<WorkerConfig>` 字段（`#[serde(default)]`） |
| `crates/engine-api/` | **不改** | `HealthProbe` 已是 trait，`EngineApp::with_health_probe` 已是注入点 |
| `crates/engine-server/src/app.rs` | 接线 | 构造 supervisor 并作为 `dyn HealthProbe` 传入 |
| `crates/engine-server/src/main.rs` | 接线 | 启动 supervisor；`stopping` 之后驱动关停；`stopped` 之前必须停完 |
| `python/quant_runtime/src/quant_runtime/worker.py` | 新增模块 | 实现 stdio JSONL 协议、心跳循环、优雅退出 |
| `python/quant_runtime/src/quant_runtime/__main__.py` | 扩展 | 新增 `worker` 子命令 |
| `proto/quant/v1/` | **不改** | stdio 协议不经过 protobuf，协议版本不 bump |

### 2.2 分层与依赖方向

```
engine-server  ->  worker-supervisor  ->  engine-api  ->  engine
   (适配/接线)      (进程监管)         (HealthProbe)    (Health 值对象)
```

单向、无环。三条自我约束：

- `worker-supervisor` **不依赖** tonic、prost、axum，也不依赖 `engine-server`。
- `engine` 与 `engine-api` **一个字符都不改**。若发现必须改，先停下写 ADR。
- supervisor 不认识 gRPC。它只认识"一个子进程"和"一份 `ComponentReport`"。

### 2.3 为什么不放在 `engine-server`

`engine-server` 在 ADR-0002 里被定义为"薄适配器"：读请求、建上下文、调用用例、
翻译结果。进程启停不是请求翻译，塞进去会让适配器长出生命周期状态机。

### 2.4 为什么不放在 `engine-api`

`engine-api` 是应用层，trait 与用例在其中，但**不执行 I/O**。派生进程、读管道、
发信号都是 I/O。

---

## 3. 数据模型

### 3.1 配置（Rust，`crates/engine/src/config.rs`）

```rust
pub struct WorkerConfig {
    pub name: String,              // 必填，唯一，用作 ComponentReport.component
    pub enabled: bool,             // 默认 false —— 未配置就不会启动任何进程
    pub command: String,           // 必填
    pub args: Vec<String>,         // 默认空
    pub cwd: Option<PathBuf>,      // 默认 None = 继承父进程
    pub env: BTreeMap<String, String>, // 默认空；只允许追加，不允许清除父进程环境
    pub start_timeout_ms: u64,     // 默认 5000
    pub heartbeat_interval_ms: u64,// 默认 1000，worker 主动发送间隔
    pub heartbeat_timeout_ms: u64, // 默认 3000，超过即判定过期
    pub grace_shutdown_ms: u64,    // 默认 5000，stop 到 SIGTERM 的窗口
    pub grace_terminate_ms: u64,   // 默认 2000，SIGTERM 到 SIGKILL 的窗口
    pub restart: RestartConfig,    // 退避与预算
}
```

`RestartConfig`：`base_delay_ms`（默认 1000）、`max_delay_ms`（默认 60000）、
`max_attempts`（默认 5）、`budget_window_ms`（默认 300000）、
`stable_reset_ms`（默认 60000，连续 Serving 这么久才清零失败计数）。

全部结构带 `#[serde(deny_unknown_fields)]`，与既有 `Config` 一致：拼错字段名
必须启动失败，不能静默忽略。校验规则（`Config::validate` 内）：

| 规则 | 失败后果 |
| --- | --- |
| `name` 非空、只允许 `[a-z0-9-]`、互不重复 | 启动失败，列出冲突的两个名字 |
| `heartbeat_timeout_ms > heartbeat_interval_ms` | 启动失败（否则永远误判过期） |
| `start_timeout_ms >= 1000` | 启动失败（太小会把慢启动误判为崩溃） |
| `enabled = true` 时 `command` 非空且能解析到可执行文件 | 启动失败，报解析后的绝对路径 |
| `max_attempts >= 1`、`budget_window_ms >= base_delay_ms` | 启动失败 |
| 命令行中不得出现密钥 | 见 §7 安全边界 |

### 3.2 状态（Rust，`crates/worker-supervisor/src/state.rs`）

运行时状态是**内部**的，只有映射结果进入 `HealthSnapshot`：

```rust
enum WorkerState {
    Disabled,
    Starting { attempt: u32, since: Instant },
    Ready { pid: u32, last_beat: Instant, beats: u64 },
    Stale { pid: u32, last_beat: Instant },
    Exited { code: Option<i32>, restart_at: Instant, attempt: u32 },
    CrashLoop { failures: u32, window: Duration },
    Stopping { pid: u32 },
    Stopped,
}
```

`report(&self) -> Option<ComponentReport>` 是**纯函数**，无 I/O、无时钟读取
（时间从 `Instant` 参数传入）。映射表严格照抄 ADR-0015 §4，其中最关键的一条：
`Disabled` 返回 `None` —— 未配置的 worker 不出现在快照里，因为"从未启动的
组件不该出现在健康报告中"是 `CoreOnlyProbe` 已经确立的规则。

### 3.3 线上协议（stdio JSONL）

协议细节归 ADR-0015 §5，此处只固化对本计划有约束力的三点：

1. **首行必须是 `hello`**，超时未收到即判定启动失败。
2. **`heartbeat.at` 只是参考值**，活性由 supervisor 用本地单调钟按**到达时间**
   判定。子进程的时钟不是信任边界（风险 R-12）。
3. **未知字段与未知行类型必须忽略**，不得报错。这条是为了让 M5 的 MT5
   connector 复用同一套 supervisor 时不必先升级 Rust 侧。

### 3.4 `HealthSnapshot` 集成

不改模型，只增加组件：

```
core-engine            Serving   control plane accepting requests
python-runtime         Serving   ready, pid 1234
mt5-connector          (未启动，不记录)
```

多 worker 时每个 worker 一个组件，`overall()` 的既有最坏值偏置自动生效：
任一 worker `Down` 则整体 `Down`。这正是我们想要的效果，不需要新规则。

---

## 4. 接口规范

### 4.1 对 `engine-api` 的接口（唯一）

```rust
impl HealthProbe for WorkerSupervisor {
    fn snapshot(&self) -> HealthSnapshot;
}
```

无其它 trait。**不新增** `WorkerService` RPC、不新增 proto 消息、不新增对外
HTTP 路由。M3 结束时，worker 的存在对外只有一个表现：`/health` 里多了几行。

### 4.2 对 `engine-server` 的接口

```rust
pub struct WorkerSupervisor { /* ... */ }

impl WorkerSupervisor {
    pub fn from_config(workers: &[WorkerConfig]) -> Result<Self, WorkerError>;
    pub fn start_all(&self) -> Result<(), WorkerError>;   // 非阻塞，立即返回
    pub fn shutdown(&self, deadline: Instant) -> ShutdownReport;
}

pub struct ShutdownReport {
    pub stopped: Vec<String>,
    pub forced: Vec<String>,      // 需要 SIGKILL 才停下的
    pub abandoned: Vec<String>,   // 到 deadline 仍未停下
}
```

`start_all` 必须立即返回：启动失败不阻塞控制平面上线。一个 worker 起不来是
`Down`，不是进程启动失败——除非配置本身非法，那时在 `validate` 阶段就拒绝。

### 4.3 对 Python 的接口

`python -m quant_runtime worker`：

- 从 stdin 读控制行（`stop`），向 stdout 写状态行，stderr 写日志。
- 收到 `stop` 后停止心跳、写 `bye`、退出码 0。
- 启动时第一行输出 `hello`，之后按 `heartbeat_interval_ms` 发 `heartbeat`。
- **不连接引擎**。M3 的 worker 是被监管的空壳，连接引擎是 M4 的事。这一点
  必须写进代码注释，避免有人以为"worker 已经能干活了"。

---

## 5. 故障恢复机制

### 5.1 状态转移

```
Disabled ──(配置启用)──> Starting ──hello──> Ready
                            │                 │
                     超时/退出           心跳超时
                            │                 │
                            v                 v
                          Exited <──────  Stale
                            │                 │
                      预算未耗尽          下一拍到达
                            │                 │
                            v                 v
                        Starting           Ready
                            │
                      预算耗尽
                            v
                        CrashLoop（不再重启，直到运维介入）
```

### 5.2 退避

`delay = min(base * 2^(attempt-1), max) * jitter(0.8..1.2)`。`attempt` 在连续
`stable_reset_ms` 处于 `Ready` 后归零。

固定 1 秒重启被明确拒绝：一个 200 ms 就崩的 worker 会变成 5 Hz 的 fork 炸弹。

### 5.3 预算

`max_attempts` 次启动失败必须在 `budget_window_ms` 内才计数；超出窗口的失败
不累计（否则一个每月崩一次的 worker 最终也会进 `CrashLoop`）。预算耗尽后
状态停在 `CrashLoop`，`detail` 写明"crash loop: N failures in M s"，**不再自动
重启**，直到进程重启或运维干预。

### 5.4 关停顺序

由 `main.rs` 在 `events.lifecycle("stopping", ...)` 之后同步驱动：

```
stdin: stop
  -> 等待 grace_shutdown_ms（worker 自行退出则结束）
  -> SIGTERM（Windows 上为 TerminateProcess 前的最后一次机会）
  -> 等待 grace_terminate_ms
  -> SIGKILL / TerminateProcess
  -> join 线程，回收句柄
```

四个阶段都要落审计日志（worker 名、阶段、耗时）。**worker 必须在进程退出
之前停完**：留下孤儿进程的关停不算关停。

### 5.5 已知且接受的故障面

- Windows 没有 SIGTERM，且 M3 不使用 job object，**孙进程可能在父进程被杀后
  存活**（D-23）。缓解：worker 自己负责停掉它的子进程；测试只断言直接子进程。
- 崩溃循环检测是启发式的：每 6 分钟失败一次的 worker 永远看起来健康（D-25）。
  缓解：预算窗口 + 实测覆盖；长周期故障交给监控与审计日志。

---

## 6. 测试方案

### 6.1 分层

| 层 | 位置 | 覆盖内容 | 是否需要真实进程 |
| --- | --- | --- | --- |
| 单元 | `worker-supervisor/src/**` | 状态映射（8 种 × 边界）、退避计算、预算判定、JSONL 编解码、超长行截断、未知字段忽略 | 否 |
| 契约 | `worker-supervisor/tests/protocol_contract.rs` | 用 golden 行验证 Rust 解码器与 Python 编码器一致；反向亦然 | 否（读固定样本） |
| 集成 | `worker-supervisor/tests/spawn.rs` | 真实 `python -m quant_runtime worker`：握手、心跳、优雅停止 | 是 |
| 真实故障 | `worker-supervisor/tests/crash.rs` | `kill -9` / `TerminateProcess` 后检测、重启、crash loop 封顶 | 是 |
| 端到端 | `crates/engine-server/tests/worker_e2e.rs` | 引擎带 worker 启动，`GetHealth` 返回 worker 组件；SIGKILL 引擎后无残留 | 是 |
| 回归 | `scripts/integration.sh` | 既有 379 例不得减少；新增 worker 阶段 | 是 |

### 6.2 硬性要求

1. **每个状态映射分支至少一个测试。** 映射表有 8 个状态，测试数不得少于 8。
2. **真实进程测试必须有超时。** 任何 `wait_for` 超过 10 s 视为失败，不允许
   无限等待导致 CI 挂死。
3. **测试不得依赖端口。** stdio 方案的好处之一就是没有端口竞态（这同时是
   D-12 的方向）。若某个测试需要端口，说明设计被破坏了。
4. **不删除任何既有测试。** M2 的 379 例是基线，M3 只能增加。
5. **Python 侧测试不进集成测试。** `pytest python/quant_runtime/tests` 独立跑，
   由 `integration.sh` 调用一次。

### 6.3 验收命令

```
cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
pytest python/quant_runtime/tests
npm --prefix web test
bash scripts/integration.sh
```

六条全绿且用例数不低于 M2 基线，才允许进入 M4。

---

## 7. 安全边界

| 边界 | 规则 | 违反时的后果 |
| --- | --- | --- |
| 谁能启动进程 | 只有本地 `Config`。没有任何请求路径能启动、停止或重启 worker | 若发现远程可控入口，视为 P0 缺陷 |
| 命令行与凭据 | 命令行**不得**出现密钥、token、密码。凭据只经环境变量继承，与 `AuthConfig::token_env` 同一规则 | 配置校验期拒绝启动并指出字段 |
| 子进程输出 | stdout 只解析不回显到界面；stderr 经 `redact` 脱敏后才进日志 | 未脱敏进日志视为缺陷 |
| 权限 | 与引擎同用户、同文件系统。**M3 不是安全沙箱**，是故障隔离 | 文档必须如实说明，不得暗示隔离 |
| 网络 | worker 不监听任何端口，不出网 | 出现 listen 视为设计回退 |
| 审计 | 启动、失败、重启、停止各一条审计记录，含 worker 名与原因 | 缺审计视为缺陷 |

---

## 8. 性能验收指标

全部对照 `docs/performance/M2_BASELINE.{md,json}`（label `M2 final acceptance
recheck (release), idle desktop`），release 构建，空载桌面。

| 指标 | 目标 | 测量方法 |
| --- | --- | --- |
| `snapshot()` 开销（8 worker） | ≤ 100 µs p99 | 基准测试循环 10k 次，纯计算，无锁竞争 |
| supervisor 空转 CPU（2 worker） | < 0.1% 单核 | 60 s 采样 `GetProcessTimes` |
| 启动到首个 `hello` | ≤ 2 s p95 | 集成测试记录时间戳 |
| 检测到子进程死亡 | ≤ 2 × heartbeat_interval_ms | kill 后轮询 `GetHealth` |
| kill 后恢复 `Serving` | ≤ 3 × base_delay_ms | 同上 |
| `ping` p50 回退 | ≤ +10% | bench-harness 同参数重跑 |
| 内存增量 | ≤ 4 MiB / worker（Rust 侧簿记，不含子进程） | 进程私有工作集对比 |

任何一项未达标都不得用"优化"绕过：先判断是实现问题还是指标不合理，后者要
改本节而不是改数据。

---

## 9. 任务拆分与依赖图

### 9.1 依赖图

```
M3.1 配置 schema 与校验
  |
  v
M3.2 crate 骨架 + 状态机 + 纯映射           M3.0 D-13 pump lag 修复
  |                                              |
  v                                              |
M3.3 Python worker 端协议实现                     |
  |                                              |
  v                                              |
M3.4 spawn 与握手 <───────────────────────────────┘（D-13 必须先绿）
  |
  v
M3.5 心跳活性判定
  |
  v
M3.6 异常退出与重启策略
  |
  v
M3.7 优雅停止与关停接线
  |
  v
M3.8 HealthProbe 集成 + 基线 + 验收报告
  |
  +--> M3.9 D-19 WS minor 评审窗口（可与其他任务并行）
  +--> M3.10 D-21 event_buffer 接线或删除（可并行）
```

### 9.2 任务表

| 编号 | 任务 | 交付物 | 验收条件 |
| --- | --- | --- | --- |
| M3.1 | `WorkerConfig` + `RestartConfig` + 校验规则 | `crates/engine/src/config.rs` 扩展、配置测试 ≥ 12 例 | 六条校验规则各有正反用例；`deny_unknown_fields` 生效 |
| M3.2 | `worker-supervisor` 骨架、`WorkerState`、`report()` | crate + 状态映射单测 ≥ 8 例 | 8 个状态全覆盖；`Disabled` 返回 `None`；映射函数无 I/O |
| M3.3 | Python `worker.py` + `worker` 子命令 | `worker.py`、`test_worker.py` ≥ 10 例 | hello 必为首行；heartbeat 按间隔；`stop` 后 `bye` + 退出码 0；未知输入不崩溃 |
| M3.4 | spawn、首行握手、启动超时 | `spawn.rs`、集成测试 ≥ 5 例 | 真实 Python 进程握手成功；无 hello 时按 `start_timeout_ms` 判失败；`.cmd`/`.bat` 的实际启动正反用例（关闭 D-27） |
| M3.5 | 心跳到达时间判定与 `Stale` | 集成测试 ≥ 4 例 | 假 worker（不发言）在 `heartbeat_timeout_ms` 后变 `Degraded`；恢复发言回 `Serving` |
| M3.6 | 退出检测、退避、预算、crash loop | `crash.rs` ≥ 6 例 | kill 后自动重启；连续失败进 `CrashLoop` 且不再重启；稳定 60 s 后计数归零 |
| M3.7 | 优雅停止、四阶段关停、`main.rs` 接线 | 关停测试 ≥ 4 例 | 顺序正确；超时走 SIGKILL；进程退出后无存活直接子进程 |
| M3.8 | `HealthProbe` 集成、性能对照、验收报告 | `docs/M3_ACCEPTANCE.md` | `GetHealth` 含 worker 组件；§8 七项指标全部有数；六条验收命令全绿 |
| M3.0 | D-13 pump lag 修复 | pump 修改 + 测试 | 落后 pump 在恢复时不再谎报已同步 |
| M3.9 | D-19 WS minor 评审 | 评审结论（改或不改 + 理由） | 有书面结论，不能是"再看看" |
| M3.10 | D-21 `event_buffer` 接线或删除 | 二选一的实现 | 配置项被读取，或被移除且文档同步 |

### 9.3 第一个开发任务

**M3.1 — Worker 配置 schema 与校验。**

选它做第一步的理由：它没有 I/O、没有并发、没有外部依赖，却能一次性把
"worker 长什么样"钉死。配置形状定了，后面七个任务的接口才有共同语言；
配错了，后面全是返工。

验收标准（全部满足才允许进 M3.2）：

1. `Config` 新增 `workers: Vec<WorkerConfig>`，带 `#[serde(default)]`，**旧
   配置文件一字不改仍能启动**。
2. 六条校验规则各有一个通过用例与一个拒绝用例，共 ≥ 12 例。
3. 拒绝时的错误信息必须包含 worker 名与具体规则名，而不是笼统的"配置错误"。
4. `enabled = false` 的 worker 不产生任何副作用，且不出现在健康快照中。
5. 既有 249 例 `cargo test --workspace` 全绿，一例不少。
6. `cargo clippy -D warnings` 干净。

---

## 10. 回滚方案

| 层级 | 操作 | 影响 |
| --- | --- | --- |
| 整体回滚 | 删除 `crates/worker-supervisor`、移除 `Config.workers`、`main.rs` 去掉接线 | 回到 M2 行为，`CoreOnlyProbe` 继续工作，**无需数据迁移**（M3 无持久化） |
| 部分回滚 | 配置里设 `enabled = false` | 进程不启动；引擎其余部分不受影响 |
| 单任务回滚 | 每个任务一个 commit，可单独 revert | M3.0/M3.9/M3.10 与 supervisor 主线无耦合，可独立回退 |
| 紧急止血 | 环境变量或配置关闭 supervisor 构造 | 需要在 M3.8 预留该开关，且开关本身要被测试 |

不允许的回滚方式：注释掉测试、把断言改成 `assert!(true)`、删掉失败用例。

---

## 11. 复用清单（不重复造轮子）

| 已有的东西 | 怎么复用 | 不做什么 |
| --- | --- | --- |
| `HealthSnapshot` / `ComponentReport` / `Health` | 直接作为 worker 状态的对外表示 | 不新建 `WorkerHealth` 类型 |
| `HealthProbe` trait | supervisor 实现它 | 不加第二个健康接口 |
| `EngineApp::with_health_probe` | 现成注入点 | 不改 `app.rs` 的构造逻辑 |
| `redact.rs` | 脱敏 worker stderr | 不写第二套脱敏 |
| `tracing` + 既有审计设施 | 启动/失败/重启/停止留痕 | 不建第二套日志通道 |
| `Config::validate` 模式 | 配置校验就地扩展 | 不建独立配置加载器 |
| ADR-0010 的 stdio 论证 | 直接沿用作为通道选择依据 | 不重新论证 socket vs stdio |
| `crates/engine-server/tests/real_process.rs` 的模式 | 真实进程测试照抄结构 | 不新造测试脚手架 |

### 11.1 明确不复用（并说明为什么）

- **不复用 gRPC 做父子通信**：需要端口、需要鉴权、有竞态，三条理由已在
  ADR-0010 与 ADR-0015 中记录。
- **不复用 PyO3**：会把 Python 解释器塞进 Rust 进程，破坏独立进程隔离原则。
- **不复用 systemd / supervisord**：不可移植，且对 `/health` 不可见。

---

## 12. 与 M2 的差异报告

| 维度 | M2 结束状态 | M3 结束状态 | 兼容性 |
| --- | --- | --- | --- |
| 进程数 | 1（引擎） | 1 + N（按配置） | `enabled=false` 时与 M2 完全相同 |
| 健康快照组件 | 1（`core-engine`） | 1 + N | 增量，旧客户端无需改动 |
| 协议版本 | 3.0 | 3.0 | **不 bump**（stdio 不是对外协议） |
| 对外 RPC | 5 个（含 ping） | 不变 | 无新增 |
| 配置文件 | 无 `workers` 字段 | 新增可选字段 | `#[serde(default)]`，旧文件可读 |
| EventBus | 进程内 | 进程内（不变） | ADR-0008 未实现 |
| 交易能力 | 无 | 无 | M3 不碰 |

---

## 13. 进入 M4 的放行条件

1. `docs/M3_ACCEPTANCE.md` 结论为"通过"，且六条验收命令的证据是**现场重跑**
   的，不得引用本文档中的预期值。
2. `docs/TECHNICAL_DEBT.md` 中 D-09、D-13、D-20、D-21 已关闭，D-19 有书面
   结论，D-23/D-25 已显式记录为接受的风险。
3. 测试总数 ≥ M2 的 379（逐套件对比，不允许某一套件下降）。
4. §8 七项性能指标全部有实测数。
5. ADR-0015 状态由 Proposed 改为 Accepted（人工批准）。**已于 2026-12-08 完成。**
