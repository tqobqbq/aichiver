# 包晋升与回滚策略

## 文档定位

本文描述 route package 从试运行到 trusted active 的治理策略。当前已实现的是 MVP 版本，因此本文会区分”已采用的核心规则”和”后续阶段保留项”。

本文描述目标治理行为。如果遇到现实偏差，请配合阅读 `docs/current-state-and-architecture-debt.md`。

## Package trust promotion

rollout 的最小治理单元是 route package，而不只是单个 generated script。

未确认的 AI 生成包以 trial package 方式开始：

- 可以执行有限数量的 routed URL
- 写入 isolated trial schema
- trial run 记录成功/失败 URL 计数和 acceptance 状态；trial schema / artifact namespace 由 package id 与 trial run id 派生
- trial success / failure 只作为 review evidence，不更新正式 URL / capture / domain 成功失败统计

当前 MVP 已实现 `promote_all` 整体 schema 晋升。promotion 前必须先得到 `accepted` trial run；任何 trial 执行失败都会把该 run 标为 `needs_review`，不能直接晋升。selected promotion is reserved for a later phase。

当 runtime trial URL limit 用尽时，本次 capture/frontier attempt 记录 `blocked_trial_quota`。它不是 URL 持久状态；下一次运行会重新按当前 package 状态和运行时 limit 判断，不维护单独 fallback parking 状态。

## 目标

rollout 必须允许快速迭代，但不能让低质量生成包悄悄污染正式归档质量。

系统需要同时保留：

- 自动推进空间
- trial evidence
- 人工审核
- 明确回滚与终止能力

## 生命周期状态

route package 的治理语义至少应覆盖：

- `draft`
- `validated`
- `trial`
- `active`
- `disabled`
- `rejected`
- `rolled_back`

具体实现可以通过状态值，也可以通过状态加元数据组合表达。关键是 review gate 和 rollback 能力，而不是某个枚举字面值。

### 当前实现

当前代码中 `DomainRoutePackage.status` 使用以下字符串值：

- `draft`
- `validated`
- `trial`
- `active`
- `disabled`
- `rejected`
- `rolled_back`

`review_package()` 将通过静态 router contract 检查的包标为 `validated`，`activate_package()` 只接受 `validated` 包。`rollback()` 会把目标包重新激活，并将同一 apex domain 下被替换的 active 包标为 `rolled_back`，同时写入 `review_note="rollback"` 作为审计线索。

## 验证门槛

在 activation 前，至少应确认：

- 静态安全检查通过
- schema 相关验证通过
- 样本执行成功
- 关键字段填充率可接受
- 目标 rollout 范围内输出质量可接受
- 审核元数据和人工复核路径仍可用

## 激活原则

v1 倾向在强自验证之后允许更自动的推进，但仍必须保留人工把关：

- validation 先完成
- validation evidence 被保存
- 自动推进仍应处于受控 rollout 范围
- 人工 reviewer 可以 approve、reject、pause、stop
- approval state 必须可审计

## rollout 维度

一条 rollout 记录理应能表达：

- package version
- rollout scope
- rollout limit
- failure threshold
- current rollout status

典型 scope 包括：

- 某域名的前 N 次 capture
- 某些 page type
- 某些 workspace / domain 组合

## Circuit breaking

当质量下降时，activated package 必须可回滚。触发条件可以包括：

- 重复执行失败
- schema mismatch
- 关键字段大量为空
- 输出结构漂移
- reviewer 发现语义性损坏

## 回滚行为

回滚时应满足：

- 停止使用失败版本
- 尽可能恢复上一个稳定 active 版本
- 保持 crawl / archive 流程可继续
- 写入 audit 证据
- 保留调查所需元数据

## 审核要求

最小审核清单：

- 安全验证结果已理解
- 样本输出符合预期 schema
- 代表性页面经过人工抽查
- 与上一活跃版本的差异已审阅
- reviewer、时间、理由可审计

## 当前 MVP 与后续阶段的边界

当前已采用并写入主文档的稳定事实：

- trial schema 隔离
- trial success / failure acceptance scoring
- promotion requires `acceptance_status=accepted`
- `blocked_trial_quota` as an attempt/result outcome
- `promote_all`
- rejection 后不需要释放 URL parking row，因为 trial quota block 不落盘
- artifact namespace derived from package id and trial run id

后续阶段再决定的内容：

- selected promotion 的粒度
- 更复杂的 rollout scope 模型
- 更自动的质量阈值和 circuit breaking 策略
