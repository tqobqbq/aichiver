# 包晋升与回滚策略

## 文档定位

本文描述 route package 从试运行到 trusted active 的治理策略。当前已实现的是 MVP 版本，因此本文会区分”已采用的核心规则”和”后续阶段保留项”。

本文描述目标治理行为。如果遇到现实偏差，请配合阅读 `docs/current-state-and-architecture-debt.md`。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| route package 先 trial，再凭 evidence 晋升或拒绝 | lifecycle 状态机图、失败转移表、review/activate/freeze/refuse/autonomy/finalize 转移和测试已存在 | selected promotion 和更细 rollout policy 仍是后续阶段 |
| 失败版本可回滚且不污染正式 capture 统计 | trial success/failure 不直接更新正式 URL/domain counters；rollback 写状态和 note；Operator Dashboard 已集中展示 package review 和 pending handoff | selected promotion 和更细 rollout policy 仍是后续阶段 |
| 治理逻辑保持轻量，不拆出未使用的大型 registry | 通用状态转移在 `route_packages/lifecycle.py`，site-ai 专用治理留在 `site_ai/` | 未来出现第二消费者时再提升抽象层 |

## Package trust promotion

rollout 的最小治理单元是 route package，而不只是单个 generated script。

未确认的 AI 生成包以 trial package 方式开始：

- 可以执行有限数量的 routed URL
- 写入 isolated trial schema
- trial run 记录成功/失败 URL 计数和 acceptance 状态；trial schema / artifact namespace 由 package id 与 trial run id 派生
- trial success / failure 只作为 review evidence，不更新正式 URL / capture / domain 成功失败统计

当前 MVP 已实现 `promote_all` 整体 schema 晋升（文档级名称；代码符号为 `site_ai/records.py` 的 `promote_staging_records` + `package_promotion.promote_site_package_files`）。promotion 前必须先得到 `accepted` trial run；任何 trial 执行失败都会把该 run 标为 `needs_review`，不能直接晋升。selected promotion is reserved for a later phase。

当 runtime trial URL limit 用尽时，本次 capture/frontier attempt 记录 `blocked_trial_quota`。它不是 URL 持久状态；下一次运行会重新按当前 package 状态和运行时 limit 判断，不维护单独 fallback parking 状态。

## 目标

rollout 必须允许快速迭代，但不能让低质量生成包悄悄污染正式归档质量。

系统需要同时保留：

- 自动推进空间
- trial evidence
- 人工审核
- 明确回滚与终止能力

## 生命周期状态

当前实现使用 `SiteAiPackage.status` 和 `SiteAiTrialRun.status` 表达 route package 治理状态；通用转移规则在 `src/webarchiver/route_packages/lifecycle.py`，站点 AI 的 record view、codec、git snapshot、apex pause 等副作用留在 `src/webarchiver/site_ai/*_governance.py`。

### 状态机图

```mermaid
stateDiagram-v2
    [*] --> staging: create_staging_package
    staging --> staging: trial success below required streak
    staging --> candidate: required consecutive successes
    staging --> frozen: trial failure / assertion failure
    candidate --> approved: human approve + promote_all
    candidate --> refused: reject
    staging --> refused: reject
    frozen --> refused: reject or rewrite started
    approved --> autonomous: approve autonomy
    approved --> finalized: human finalize after production review
    approved --> frozen: production review freeze / human rewrite instruction
    autonomous --> frozen: production review freeze / human rewrite instruction
    finalized --> frozen: human rewrite instruction
```

`blocked_trial_quota` 不是持久状态；它只是本次 capture/frontier attempt 的 outcome。生产 review checkpoint 也不是状态：`production_success_count == threshold` 时只写 `review_checkpoint_json.action="llm_review_due"`，后续 LLM / human review 再决定是否 `finalized`、`frozen` 或继续 `approved`。

### 转移表

| 转移 | 入口状态 | 出口状态 | 触发 | 失败 / 阻塞语义 | 测试 |
|---|---|---|---|---|---|
| `create_staging_package` | none | package `staging`, trial `running` | site-ai materialize 后创建 staging package | 无 trial URL 时保持 `not_evaluated` | `test_site_ai_g3_governance.py` package creation paths |
| `record_trial_success` below threshold | trial `running`, package `staging` | trial `running`, package `staging` | 单次 trial 成功但未达 required streak | 不晋升，不写 production state | `test_route_package_lifecycle.py::test_documented_trial_success_transitions` |
| `record_trial_success` reaches threshold | trial `running`, package `staging` | trial `candidate`, package `candidate` | consecutive successes 达到 manifest policy | 候选等待人工 review，后续 capture 被阻塞为 pending review | `test_route_package_lifecycle.py::test_documented_trial_success_transitions` |
| `record_trial_failure` | trial `running`, package `staging` | trial `failed`, package `frozen` | assertion/runtime failure | 清 staging records、pause apex、记录 compact failure evidence | `test_route_package_lifecycle.py::test_trial_failure_decision_freezes_package_for_review` |
| `approve_candidate_package` | package `candidate` | package `approved` | human approve + historical acceptance + git snapshot | 缺 staging rows、历史覆盖下降或无 git commit 时拒绝晋升 | `test_site_ai_g3_governance.py::test_approve_candidate_promotes_records_and_enables_production_render` |
| `reject_candidate_package` | package `staging` / `candidate` / `frozen` | package `refused` | human reject | 清 staging records、丢弃 package files、恢复 apex active | `test_route_package_lifecycle.py::test_documented_package_review_transitions` |
| `record_production_success` checkpoint | package `approved` | package `approved` + checkpoint | production success count hits threshold | 已有 checkpoint 时不重复打开 review | `test_route_package_lifecycle.py::test_documented_production_checkpoint_transitions` |
| `record_production_review_decision(finalize)` | package `approved` | package `finalized` | LLM review 后 human finalize | 未完成 LLM review 时拒绝 finalize | `test_site_ai_g3_governance.py::test_human_finalize_decision_is_terminal` |
| `record_production_review_decision(freeze_and_rewrite)` / human instruction | package `approved` / `autonomous` / `finalized` | package `frozen` | reviewer 要求 rewrite 或质量下降 | pause apex，保留 review evidence | `test_site_ai_g3_governance.py::test_human_instruction_freezes_package_and_records_review_history` |
| `approve_autonomy` | package `approved` | package `autonomous` | autonomy manifest enabled + human approval | 未 approved 或 manifest 未启用时拒绝 | `test_site_ai_autonomy.py::test_approve_autonomy_transitions_approved_package` |
| `mark_package_rewrite_started` | package `frozen` | old package `refused`, new package starts `staging` | LLM rewrite begins | 清旧 compact failure evidence，review history 记录 rewrite | `test_route_package_lifecycle.py::test_documented_package_review_transitions` |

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

## rollout 维度（明确远期目标，未实现）

当前没有 rollout 记录模型或表。一条 rollout 记录理应能表达：

- package version
- rollout scope
- rollout limit
- failure threshold
- current rollout status

典型 scope 包括：

- 某域名的前 N 次 capture
- 某些 page type
- 某些 workspace / domain 组合

## Circuit breaking（部分实现；自动阈值熔断为明确远期目标）

已实现的冻结路径：trial 失败冻结与 production_review 决策冻结（`route_packages/lifecycle.py`、`site_ai/production_review.py`）。基于质量指标越阈的**自动**熔断未实现。当质量下降时，activated package 必须可停用。触发条件可以包括：

- 重复执行失败
- schema mismatch
- 关键字段大量为空
- 输出结构漂移
- reviewer 发现语义性损坏

## 回滚行为

当前实际回滚形态：rewrite 流程**拒绝旧包并新开一个 staging 包**（`route_packages/lifecycle.py` 的 freeze_and_rewrite 路径），没有"恢复上一个稳定版本"机制，也没有 `rolled_back` 状态。版本恢复保留为远期目标。回滚（停用）时应满足：

- 停止使用失败版本
- ~~尽可能恢复上一个稳定 active 版本~~（远期目标，未实现）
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
