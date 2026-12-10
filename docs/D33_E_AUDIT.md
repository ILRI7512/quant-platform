# D33-E 审计记录：H-02/V2 冲突与白名单扩展

## 1. 范围与基线

- 仓库：`ILRI7512/quant-platform`，分支 `main`。
- 冻结设计：`docs/D33_CLIENT_RECOVERY_BOUNDARY_DESIGN.md` v8，未修改，未创建 v9。
- D33-E 实现提交：`f3e897cba33b5b9188b7fd4b8878699e67c2b738`。
- 本记录只处理两项审查意见：H-02 与 §7.3 V2 的冲突、D33-E 对 `models.ts` / `pushChannel.ts` 的白名单扩展。不重新实施 D33-E，不重构 RecoveryController，不启动 D33-F。

## 2. H-02 与 V2 的冲突定案

### 2.1 冲突事实

`§17.2 H-02` 将 “Fresh Welcome 的 epoch 与初始记录不同” 描述为一次可完成的恢复：batch/attempt 不变、gen 与 streamGen 递增、进入 `steady` 并可消费。

`§7.3 V2` 与 `§14 F-09` 要求相反：Fresh Welcome 的 epoch 与 E1 记录（或当前票据）不一致时，视为新事务，**不得提交本次票据**，必须回到 `rebuilding`，同 batch、attempt+1。

两者不可能同时成立：前者要求同一票据跨 epoch 提交并进入 `steady`，后者要求该提交被拒绝。

### 2.2 定案

**D33-E 采用 V2 的安全提交约束，H-02 中与之冲突的 “changed-epoch Fresh → steady” 不作为本阶段有效验收要求。**

理由：

1. V2 是 `commitFreshWelcome` 的显式前置条件；H-02 是验收场景表的一行预期，未定义票据校验的例外。
2. 允许 changed-epoch Fresh 提交，会让旧 epoch 的票据为 new epoch 的业务状态背书，破坏 “票据只证明其签发 epoch 的通道”这一边界。
3. §10.2 要求 epoch 变化时把旧记录连同全部 gaps 原子归档；先提交再归档会留下可消费的中间态。

因此：

- 不因 H-02 的预期放宽 epoch 校验。
- 不删除、不弱化 V2 的现有测试。
- H-02 的 changed-epoch 场景不标记为通过；其 same-epoch 的 “缺口归档为历史、不报告为已修复” 行为仍验证。
- 若未来要改为 H-02 语义，必须另行授权设计变更；不得在 D33-E 或后续实现中暗改。

### 2.3 与设计原文的关系

本记录不修改冻结设计。上述定案是对 v8 内部冲突的执行优先级说明，不是对 §17.2 原文的改写。

## 3. changed-epoch Fresh 的实际代码路径

入口与顺序（`web/src/state/recoveryController.ts`）：

1. `commitFreshWelcome(state, welcome)` 先由 `transactionFence(state)` 取得调用时票据，要求 `state.txnTicket` 等于该票据；票据在请求启动时冻结，回调不重读全局。
2. V2 分支位于 `recoveryController.ts:964`：
   `epoch.epoch !== ticket.epoch || epoch.epoch !== state.observedEpoch`。
3. 命中后：
   - `status: "epoch_changed"`；
   - `enterRebuilding(...)`，同 batch，`attempt: state.attempt + 1`；
   - 旧 `integrity` 连同全部 gaps 写入 `integrityHistory`，`archivedAtStreamGen` 记录当前 streamGen；
   - 按 `welcome.historyComplete` 为新 epoch 建立 `verified` 或 `unproven` 记录，gaps 为空；
   - 返回，不进入 `steady`。
4. 上层对 `epoch_changed` 不发布 open、不消费事件；`canConsume` 对 `rebuilding` 返回 false。

测试依据：

- `web/src/state/recoveryController.test.ts` 的 `archives the old epoch's gaps when V2 refuses a Fresh commit for a new epoch`（:1490）：断言 `epoch_changed`、`rebuilding`、旧缺口进入 `integrityHistory`、新记录 `verified` 且 gaps 为空、`canConsume` 为 false。
- 同文件 `H-02 refuses a changed-epoch Fresh commit while keeping the gap archived (V2 wins)`（:1534）：同一断言集，明确记录 H-02 冲突的定案。

## 4. same-epoch Fresh 的缺口保留

`commitFreshWelcome` 在非 epoch_changed 路径计算：

```ts
const preservedGaps =
  state.integrity !== null &&
  state.integrity.kind === "local_gap" &&
  state.integrity.epoch === epoch.epoch
    ? state.integrity.gaps
    : [];
```

即：只有当前 epoch 的 `local_gap` 被原样带入 Fresh 后的记录；Fresh 的成功不会把 `local_gap` 清空或改写成 `verified`，也不会把历史归档的缺口复制到新 epoch。`historyComplete` 只决定新记录是 `verified` 还是 `unproven`，不决定已有缺口是否存在。

新增测试 `same-epoch Fresh commit preserves a current local_gap without reporting it repaired` 覆盖：当前 epoch 的 `local_gap` 在 Fresh 提交后仍为 `local_gap`、区间不变、source 为 `fresh`、旧 `integrityHistory` 不变、可消费。

## 5. `firstAvailableSequence` 的来源与缺失行为

- 协议：`proto/quant/v1/events.proto:231`，`uint64 first_available_sequence = 10`。非 optional，protobuf 缺省值为 0，注释定义其为服务端仍能回放的最低序号。
- 解码：`web/src/api/frames.ts:143` 解码为 `bigint`，`:183` 放入 Welcome 对象。
- 透传：`web/src/models.ts:273` 的 `WelcomeObservation.firstAvailableSequence?: bigint | null`；`web/src/api/pushChannel.ts` 在构造 `WelcomeObservation` 时原值透传（约 `:646`），不做转换、不补默认值。
- 使用：`recoveryController.ts:139` 的 `evictionGap(resumeAfter, firstAvailableSequence)`。null / undefined / 0 / 小于等于 `resumeAfter` / 超出 uint64 上界均返回 `null`，不产生缺口。
- 缺失行为：字段缺失（测试夹具）或为 0（协议未提供保留窗口）时，`applyOrdinaryWelcome` 不写 `local_gap`，新记录保持 `verified` 且 gaps 为空。新增测试 `does not infer an eviction gap when the Welcome carries no firstAvailableSequence` 锁定该行为。

## 6. 白名单扩展逐项审计

v8 §19 给 D33-E 的白名单是：`web/src/state/recoveryController.ts`、完整性记录模块（如有）、`web/src/App.tsx`。实际提交额外修改 `web/src/models.ts` 与 `web/src/api/pushChannel.ts`。

### 6.1 models.ts 新字段的必要性

`firstAvailableSequence` 是 Welcome 已经携带、解码层已经产出的事实。没有它，controller 只能把每次 resync 当作 “历史完整” 或 “完全未知”，无法区分 “服务器仍保留 [resumeAfter+1, firstAvailable) 已淘汰” 与 “没有淘汰”。`WelcomeObservation` 是 controller 唯一接收 Welcome 的类型；不扩展该类型，缺口计算就没有合法输入。

### 6.2 pushChannel.ts 字段透传的必要性

`pushChannel` 是 Welcome 帧到 `WelcomeObservation` 的唯一构造点。字段已在 `decoded.firstAvailableSequence` 上，若不在此透传，controller 永远收到 undefined。该修改是一行字段赋值，不改变帧分类、不改变回调时序、不新增分支。

### 6.3 是否存在不修改这两个文件的可靠替代

没有。替代方案只能是：

- 在 controller 的异步回调里重新读取全局/连接对象 —— 违反 “事务身份在请求启动时捕获、禁止回调时重读全局” 的既有约束，且会把 stale 帧的字段读成当前连接的值；
- 让上层在回调之外另行注入字段 —— 仍要改 `WelcomeObservation` 的类型或增加旁路参数，同样超出白名单，且引入第二条数据通路。

当前实现是最小、单向、无状态的数据通路扩展。

### 6.4 是否引入新协议语义或传输行为

没有。字段本来就在 wire 协议与解码层；没有新增帧、没有改变 `resume_after`、没有改变 `resync_required` / `history_complete` 的判定，也没有改变重连或重试策略。传输层只是在已有对象上多复制一个已有字段。

### 6.5 对 D33-A～D 已验收行为的影响

- 字段为 0/缺失时，`evictionGap` 返回 null，行为与扩展前一致（不产生缺口）。
- 非零时只在 `resync_required` 的 Welcome 且 controller 处于可接收状态时记录缺口；不改变 Fresh 票据、握手、频道校验、重连或消费门禁。
- 既有测试全部保留；新增测试只增加断言，不替换旧断言。

### 6.6 结论

将 `models.ts` 与 `pushChannel.ts` 记录为 **D33-E 的必要白名单扩展**：仅 Welcome 数据透传，不改变传输语义，不影响 D33-A～D 已验收行为，是可靠计算淘汰缺口的最小变更。不回滚该字段。

## 7. 测试与门禁

- 新增 2 条 controller 测试：same-epoch `local_gap` 保留、缺失字段不推断缺口。
- D33-E 既有 15 条测试全部保留；V2 测试未删除、未 skip、未降低断言。
- 本地门禁结果记录于交付报告：typecheck、lint、test、build、`git diff --check`。

## 8. 残留问题

1. H-02 的 changed-epoch → steady 预期仍未实现，且按本定案不应实现；若未来改变，需设计变更授权。
2. changed-epoch Fresh 的旧缺口只归档，不映射到新 epoch。这是 §10.2/§10.3 的既定语义，不是缺陷。
3. 真实运行时 `firstAvailableSequence` 总是存在（uint64 缺省 0），字段缺失只可能出现在测试夹具；缺失路径的测试用于锁定 “不推断” 契约。

## 9. 未做事项

- 未修改冻结设计 v8，未创建 v9。
- 未重构 RecoveryController，未修改 D33-A～D 的已验收实现。
- 未启动 D33-F。
- 未修改 Rust、Python、proto、CI、依赖。
