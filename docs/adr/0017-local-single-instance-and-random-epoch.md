# ADR-0017：本地单实例部署边界与安全随机 epoch

- **状态**：**Accepted**（2026-12-10）
- **日期**：2026-12-10
- **关联**：D-33（V-1、V-2a、V-2b、D-33/D-11）
- **取代**：无
- **被取代**：无

> 本 ADR 记录当前产品的部署支持边界，以及恢复标识（epoch）的生成方式。
> 第 11 章区分“已实施”“已取证”和“仍待 CI 验证”的内容。

---

## 1. Context

D-33 恢复设计依赖一个前提：客户端持有的 `resume_after` 只在一个恢复域内有意义。
如果同一份恢复状态被两个进程同时服务，或客户端把旧进程的 `resume_after` 交给新进程，
就会出现无法判定的“旧位置是否仍然有效”问题。

调查确认了当前实现的边界：

- `crates/engine-server/src/main.rs:48-60` 只创建一个 `Serving`，先绑定 gRPC 再绑定 WebSocket；
- `crates/engine-server/src/server.rs:212-223` 的 `serve_push_on` 在同进程内持有 `PushHandle`；
- `crates/engine-server/src/server.rs:294-298` 直接 `TcpListener::bind`，仓库内没有
  `SO_REUSEADDR`/`SO_REUSEPORT`；
- `crates/engine-server/src/ws/mod.rs:58-85` 的 `WsState` 持有进程内
  `Arc<Mutex<EventJournal>>`；
- `config/dev.toml` 使用 `127.0.0.1:50051`（gRPC）与 `127.0.0.1:50052`（WebSocket）；
- 仓库内没有 Docker、Compose、Kubernetes、Helm、systemd、Nginx 或负载均衡配置；
- `README.md:73`、`ARCHITECTURE.md:48-54`、`scripts/integration.*` 和 `ci.yml:93`
  都按单进程使用。

同时，旧的 epoch 由 `crates/engine-server/src/ws/hub.rs:36-53` 生成：

```text
format!("{:x}-{:x}-{:x}", process::id(), SystemTime nanos, EPOCH_COUNTER)
```

PID 会被操作系统复用，启动纳秒也可能因时钟回退而重复。跨主机时两个进程的
PID 和纳秒也没有任何互斥保证。因此旧方案不能为“两个 epoch 不同”提供可接受的
工程保证。

本 ADR 解决两个问题：

1. 用正式产品约束把恢复域限定为**单主机、单进程、单实例**；
2. 把 epoch 改为操作系统安全随机源生成的 128 bit 值，使两个进程启动得到相同
   epoch 的概率在工程上可以忽略。

---

## 2. Decision：LOCAL-SINGLE 支持边界

以下规则是当前产品的正式支持边界，不是临时建议。

| 编号 | 规则 |
| --- | --- |
| LOCAL-SINGLE-1 | 一个主机上只运行一个 `quant-engine` 进程，该进程构成一个恢复域 |
| LOCAL-SINGLE-2 | 同一个进程同时持有 gRPC 和 WebSocket 监听 |
| LOCAL-SINGLE-3 | 默认监听地址为 gRPC `127.0.0.1:50051`、WebSocket `127.0.0.1:50052` |
| LOCAL-SINGLE-4 | 不支持多副本、主备、蓝绿、滚动升级、反向代理负载均衡、跨进程会话粘滞或故障转移 |
| LOCAL-SINGLE-5 | 恢复状态只存在于进程内 `SharedJournal`，不跨进程或主机共享、迁移 |
| LOCAL-SINGLE-6 | 客户端不得跨 Engine 继续使用旧 `resume_after` |
| LOCAL-SINGLE-7 | 禁止通过不同端口或不同配置启动第二个 Engine，并让客户端连接到不同恢复域 |
| LOCAL-SINGLE-8 | 引入多实例、集群、容器编排、负载均衡或跨进程恢复之前，必须重新评估 epoch、恢复协议和 D-33 设计 |

这些规则约束的是**部署方式**。代码没有、也不打算通过单实例锁强制它们。

---

## 3. 不支持的部署拓扑

以下拓扑不在当前支持范围内。它们不是“尚未测试”，而是**明确不支持**：

| 拓扑 | 为什么不能直接使用 |
| --- | --- |
| 同一主机启动两个 Engine（不同端口） | 两个进程各有一个 `SharedJournal` 和一个 epoch，客户端可能把旧位置发给另一个恢复域 |
| 多主机副本 | 恢复状态不跨主机共享，没有任何机制把旧位置迁移到新主机 |
| 主备/故障转移 | 备进程没有主进程的 journal，接管后旧 `resume_after` 只能被拒绝或错误解释 |
| 蓝绿/滚动升级 | 新旧进程并存期间存在两个恢复域，客户端连接可能落在任意一个 |
| 反向代理负载均衡 | 没有会话粘滞，同一客户端的重连可能落到另一进程 |
| 容器编排横向扩容 | 每个副本都是独立恢复域，副本之间不共享 journal |

如果未来需要上述任一拓扑，必须先完成第 10 章列出的重新评估，不能只靠增加副本数。

---

## 4. `SharedJournal` 的进程内恢复边界

`SharedJournal` 是恢复状态的唯一持有者：

- 它由 `WsState::new` 在进程启动时创建；
- 它是 `Arc<Mutex<EventJournal>>`，只在当前进程内共享；
- 它不写磁盘、不通过网络复制、不提供跨进程读取接口；
- 进程退出后，ring 中的消息和 epoch 一起消失；
- 新进程会生成新 epoch，因此旧 `resume_after` 不可能被当作当前位置接受。

这条边界是 D-33 的恢复语义基础：**epoch 变化意味着旧位置失效**。
它不依赖部署者“记得清理旧状态”，因为旧状态根本不落地。

---

## 5. 不开发单实例锁的原因

曾评估过 PID 文件、文件锁、命名互斥量和端口独占等单实例机制。决定**不实现**，理由如下：

1. 当前支持边界已经由产品约束明确限定；锁不能替代部署约束，只能把误配置
   从“两个恢复域”变成“第二个进程启动失败”。
2. 端口绑定本身已经提供一层事实上的互斥：同一主机同一端口第二次 bind 会失败。
   但端口可配置，所以这层互斥不是完整保证；ADR 不把它写成保证。
3. PID 文件在崩溃后残留、PID 复用和容器环境下都不可靠，需要额外清理逻辑；
   这会把一个部署约束问题扩大成进程协调机制。
4. 当前没有多实例需求。为一个不支持的拓扑增加启动期全局状态，会扩大攻击面
   和运维复杂度，却不改善单实例路径的正确性。
5. 如果未来确实需要多实例，正确的第一步是重新设计恢复域的隔离和 epoch 契约，
   而不是补一个锁。

因此：**不新增 PID 文件、文件锁、OS 级单实例锁或额外进程协调机制。**

---

## 6. Decision：128 bit 操作系统安全随机 epoch

新的 epoch 生成方式：

```rust
pub fn new_epoch() -> std::io::Result<String> {
    let mut bytes = [0_u8; 16];
    getrandom::fill(&mut bytes).map_err(std::io::Error::from)?;
    Ok(format!("{:032x}", u128::from_be_bytes(bytes)))
}
```

规则：

| 编号 | 规则 |
| --- | --- |
| EPOCH-RANDOM-1 | 随机源必须是操作系统安全随机源（`getrandom`） |
| EPOCH-RANDOM-2 | 每次生成 16 字节（128 bit），不截断、不复用 |
| EPOCH-RANDOM-3 | 编码为 32 位小写十六进制字符串，保留原有 `String` 接口 |
| EPOCH-RANDOM-4 | 不修改 Proto、Web、Python 的 epoch 字段类型或比较逻辑 |
| EPOCH-RANDOM-5 | 不引入额外持久化机制；epoch 仍然只表示“当前进程的序列空间” |
| EPOCH-RANDOM-6 | 不因为“只用于进程识别”而降级为弱随机源 |

实现位置：`crates/engine-server/src/ws/hub.rs` 的 `new_epoch` 与私有
`new_epoch_from`。`new_epoch_from` 只用于测试注入，不暴露为生产配置项。

依赖声明：

- 根 `Cargo.toml` 的 `[workspace.dependencies]`：
  `getrandom = { version = "0.3", features = ["std"] }`；
- `crates/engine-server/Cargo.toml`：`getrandom.workspace = true`；
- `Cargo.lock` 锁定 `getrandom 0.3.4`。

`features = ["std"]` 是必需的：`getrandom 0.3.4` 没有默认 feature，且
`From<getrandom::Error> for std::io::Error` 只在 `std` feature 下存在。

---

## 7. 随机源失败处理

随机源失败必须显式失败，不能静默降级。

| 编号 | 规则 |
| --- | --- |
| EPOCH-ERROR-1 | `new_epoch` 返回 `std::io::Result<String>` |
| EPOCH-ERROR-2 | 失败通过构造链向上传播，启动流程失败退出 |
| EPOCH-ERROR-3 | 禁止回退到 PID、时间戳、计数器或任何弱随机方案 |
| EPOCH-ERROR-4 | 禁止用 `unwrap`、`expect` 或默认值掩盖随机源错误 |
| EPOCH-ERROR-5 | 测试通过依赖注入构造失败，不为测试增加生产环境变量或分支 |

传播链（按当前调用关系）：

```text
getrandom::fill
  -> new_epoch
  -> EventJournal::with_capacity / EventJournal::new
  -> SharedJournal::with_capacity / SharedJournal::new
  -> WsState::new
  -> serve_push_on
  -> 进程启动失败
```

`EventJournal`、`SharedJournal`、`WsState` 的这些构造函数因此返回
`io::Result<Self>`。这扩大了内部构造接口的错误面，但没有改变恢复协议、
没有增加重试，也没有把失败推迟到连接建立之后。

---

## 8. 残余碰撞风险与风险接受记录

128 bit 安全随机值的空间为 `2^128`。在工程尺度上，两次进程启动得到相同
epoch 的概率极低，但**不是数学意义上的绝对唯一**：

- 随机源理论上可能重复输出；
- 操作系统或硬件随机源可能失效或被虚拟化层错误实现；
- 本 ADR 不提供跨主机、跨恢复域的全局唯一性证明。

**风险接受记录**：已批准接受该极低概率碰撞风险，作为“进程重启后旧
`resume_after` 必须被拒绝”这一判断的工程基础。

风险接受的范围严格限定为：

- 可以使用 128 bit 安全随机 epoch；
- 可以在文档中写“工程上极高概率唯一”；
- 不能写“绝对不会碰撞”；
- 不能把风险接受解释为允许弱随机源、静默降级或忽略随机源错误。

残余风险的处理方式：如果未来发现碰撞或随机源不可信，按第 10 章重新评估，
不回退到旧格式。

---

## 9. 影响范围

| 范围 | 影响 |
| --- | --- |
| 服务端构造链 | `EventJournal`、`SharedJournal`、`WsState`、`serve_push_on` 的错误类型向外传播 `io::Error` |
| 启动行为 | 随机源失败时进程启动失败，而不是带着弱 epoch 继续运行 |
| 恢复协议 | 不变：epoch 仍是字符串，客户端仍只做相等比较 |
| Proto | 不变：`Hello.epoch`、`Welcome.epoch` 仍为 `string` |
| Web 客户端 | 不变：`web/src/api/pushChannel.ts:486` 仍比较 `decoded.epoch !== this.epoch` |
| Python 客户端 | 不变：stub 中 epoch 仍为 `str` |
| 持久化 | 不变：epoch 不落盘，journal 不跨进程共享 |
| 数据迁移 | 不需要 |
| D-30 授权 | 不需要重新授权 |

旧 epoch 的格式假设已检查：客户端和服务端都没有长度、分隔符或字段解析，
只做字符串相等比较。因此把 32 位 hex 替换旧的 `pid-nanos-counter` 不需要协议兼容层。

---

## 10. 未来扩展时必须重新评估的内容

出现以下任一情况时，本 ADR 的结论不再自动成立：

1. 同一主机运行两个及以上 Engine；
2. 引入容器编排、副本、主备、蓝绿或滚动升级；
3. 引入反向代理、负载均衡或任何跨进程会话路由；
4. 恢复状态需要跨进程或跨主机共享、迁移或持久化；
5. 需要把 epoch 用作跨恢复域的全局唯一标识；
6. 需要从 epoch 推导时间、进程或部署信息；
7. 需要支持客户端跨 Engine 复用 `resume_after`；
8. 操作系统随机源在目标平台不可用或不可信。

重新评估至少必须回答：

- 恢复域如何隔离；
- 旧 epoch 如何被拒绝；
- 是否存在多个 journal；
- 客户端重连如何路由到正确恢复域；
- epoch 的唯一性边界是否需要更强保证；
- D-33 的确认契约和唯一消费谓词是否仍然成立。

在这些问题回答之前，不得通过增加副本或负载均衡绕过 LOCAL-SINGLE。

---

## 11. 状态与证据

### 11.1 V-1：单机单实例约束

**状态：Closed（2026-12-10）**

取证环境：用户当前 Windows 主机，仓库 `D:\A-lianghua\quant-platform`，
二进制 `target/debug/quant-engine.exe`，配置 `config/dev.toml`。

执行的命令（PowerShell）：

```powershell
Get-Date -Format o
Get-Process quant-engine | Select-Object Id,ProcessName,StartTime | Format-Table -AutoSize
Get-NetTCPConnection -State Listen -LocalPort 50051,50052 |
  Select-Object LocalAddress,LocalPort,OwningProcess,State |
  Sort-Object LocalPort | Format-Table -AutoSize
Get-CimInstance Win32_Process -Filter "Name='quant-engine.exe'" |
  Select-Object ProcessId,ExecutablePath,CommandLine | Format-List
Get-NetTCPConnection -OwningProcess <PID> |
  Select-Object LocalAddress,LocalPort,RemoteAddress,RemotePort,State |
  Sort-Object State,LocalPort | Format-Table -AutoSize
```

实际输出（时间 `2026-12-10T14:30:48+08:00`）：

```text
   Id ProcessName  StartTime
   -- -----------  ---------
19264 quant-engine 2026/12/10 14:30:11

LocalAddress LocalPort OwningProcess  State
------------ --------- -------------  -----
127.0.0.1        50051         19264 Listen
127.0.0.1        50052         19264 Listen
```

同一 PID 的进程信息：

```text
ProcessId      : 19264
ExecutablePath : D:\A-lianghua\quant-platform\.\target\debug\quant-engine.exe
CommandLine    : "D:\A-lianghua\quant-platform\.\target\debug\quant-engine.exe" --config config/dev.toml
```

该 PID 的全部 TCP 端点：

```text
LocalAddress LocalPort RemoteAddress RemotePort  State
------------ --------- ------------- ----------  -----
127.0.0.1        50051 0.0.0.0                0 Listen
127.0.0.1        50052 0.0.0.0                0 Listen
```

结论：

- 取证时只有一个 `quant-engine` 进程（PID 19264）；
- gRPC `50051` 与 WebSocket `50052` 都由该 PID 持有；
- 两个监听地址都是 `127.0.0.1`；
- 该进程没有其它监听端口，也没有远端连接；
- 没有第二个 Engine 实例连接到不同恢复域。

取证后已停止该进程。该证据证明的是**取证时刻**的部署状态，不是对所有未来
启动的持续保证；持续保证来自第 2 章的产品约束，而不是运行时锁。

### 11.2 V-2a：epoch 生成时机与传播

**状态：Resolved（复核后保留）**

复核结果：

- epoch 在进程启动、创建 `EventJournal` 时生成一次（`hub.rs` 的
  `EventJournal::with_capacity`）；
- epoch 随后进入 `Welcome`、位置校验和重放判断；
- 客户端只做字符串相等比较；
- 进程重启后新 epoch 与旧 epoch 不同，旧 epoch + 旧 position 被拒绝。

本次实现没有改变生成时机或传播路径，只改变了生成算法。

### 11.3 V-2b：epoch 碰撞风险

**状态：Resolved（实现与本地测试完成；CI 结果见任务报告）**

实现证据：

- `crates/engine-server/src/ws/hub.rs` 的 `new_epoch` / `new_epoch_from`；
- 随机源失败通过 `io::Error` 传播；
- 不存在 PID、时间戳、计数器回退路径；
- 依赖锁定 `getrandom 0.3.4`，显式启用 `std` feature。

测试证据（本地）：

| 测试 | 断言 |
| --- | --- |
| `an_epoch_encodes_known_bytes_as_lowercase_hex` | 输入 `00..0f` 得到 `000102030405060708090a0b0c0d0e0f` |
| `a_generated_epoch_is_128_bits_of_lowercase_hex` | 实际输出匹配 `^[0-9a-f]{32}$` |
| `two_generated_epochs_differ` | 连续两次生成不相等，且都符合格式 |
| `a_random_source_failure_is_returned_and_never_replaced` | 注入失败必须返回 `Err` |
| `two_journals_have_different_epochs`（加强） | 两个 journal 的 epoch 都符合 32 位 hex，且不相等 |

未完成项：CI 四个 Job 的最终状态必须在任务报告中单独记录，本 ADR 不把
本地测试写成 CI 通过。

### 11.4 D-33/D-11：epoch 唯一性债务

**状态：Closed（随 V-1、V-2b 关闭）**

关闭依据：

- 恢复域被正式限定为单主机、单进程；
- 进程内 epoch 使用 OS 安全随机源；
- 旧 `resume_after` 在 epoch 变化后被拒绝；
- 不再承诺、也不需要跨主机全局唯一。

注意：本 ADR 的 `D-33/D-11` 与 `docs/TECHNICAL_DEBT.md` 中同号的
“错误吞噬”债务是**两个不同的问题**，不得合并。

---

## 12. 决策摘要

- 当前产品只支持单主机、单进程、单恢复域；
- 不实现单实例锁、PID 文件或额外进程协调；
- epoch 改为 128 bit OS 安全随机值，32 位小写 hex；
- 随机源失败显式向上传播，进程启动失败；
- 接受极低概率碰撞风险，但不宣称绝对唯一；
- 任何多实例或跨进程恢复需求都必须先重新评估本 ADR。
