# Open Bandit Pipeline

## 基本信息

- 类型：开源 logged bandit feedback / off-policy evaluation / bandit learning 框架
- 主线归属：主线 2
- GitHub：<https://github.com/st-tech/zr-obp>
- 相关参考：Vowpal Wabbit contextual bandit

## 为什么纳入

- WebArchiver 的 frontier 不能只做贪心 best-first；长期爬取需要保留一定探索，才能发现新主题分支并让 topic scorer 继续学习。
- Open Bandit Pipeline 的关键启发是：上线新策略前，需要从历史 logged bandit feedback 做 off-policy evaluation，而不是只看训练集分数。
- Vowpal Wabbit contextual bandit 进一步提醒本项目：若要未来做严肃 counterfactual evaluation，decision log 需要记录 context、action、reward/cost 和 action probability。

## 公开资料里的实现框架细节

- Open Bandit Pipeline 提供 dataset、policy、simulator 和 OPE 模块，支持 logged bandit data、policy learning 和多种 off-policy evaluation estimator。
- OBP 文档和 README 强调 logged bandit feedback 的标准化处理，以及用 IPW / doubly robust 等 estimator 评估候选 policy。
- Vowpal Wabbit contextual bandit 教程把上下文、动作、概率和 cost/reward 作为学习输入的核心结构。
- 它们都不是 crawler、frontier queue 或 topic scorer；对 WebArchiver 的价值是帮助定义“调度决策日志怎样才能支撑后续离线策略评估”。

## 与 WebArchiver 的相同点

- 都需要在 exploitation 和 exploration 之间平衡。
- 都需要从历史选择和后续 reward 中评估策略质量。
- 都需要避免只用被当前策略选择过的数据训练下一代策略而产生反馈偏差。

## 与 WebArchiver 的关键差异

- OBP / VW 处理通用 bandit 数据；WebArchiver 的 context 是 URL/topic/host/branch/strategy evidence，action 是选择某个 URL 或分支，reward 是 topic label、capture success、branch yield 或 useful-information hit。
- WebArchiver 当前只有 decision audit、attempt、branch yield 和 label evidence，还没有严格记录 action probability，因此不能声称已经支持 counterfactual policy evaluation。
- WebArchiver 的热路径必须保持低存储：需要先把 topic score bucket、uncertainty bucket、strategy version、branch yield bucket 这些 compact context 记录清楚，而不是保存 raw URL 或 raw branch key。

## 对本项目的启发

- Frontier decision audit 应逐步补齐 logged bandit feedback shape：context、action、reward 和 action probability。
- 在真正引入 bandit runtime 前，可以先提供 compact exploration profile，统计最近 decision audit 的 exploitation / exploration 比例和 logged-feedback readiness。
- branch yield metric 是 reward proxy，但不能返回 raw scope key；profile 应只暴露 selected count、positive/low-yield metric count 和 yield score summary。

## 本轮落地

- `TopicLearningService.frontier_exploration_policy_profile()` 新增 `open-bandit-vowpal-inspired-frontier-exploration-policy-profile-v1`。
- `GET /api/topic-review/frontier-exploration-policy-profile` 从 bounded recent `frontier_attempts.result_json.frontier_decision_audit` 和 `branch_yield_metrics` 生成 compact policy profile。
- profile 输出 selection mode counts、topic score buckets、uncertainty buckets、strategy version counts、exploration rate、logged-feedback coverage、branch yield summary 和 recommended policy adjustment。
- selected runtime decision audit 会在 `decision_json.logged_bandit_feedback.profile=open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1` 写入 compact `frontier_runtime_deterministic_policy` metadata，包含 `behavior_policy_id`、`behavior_policy_kind=deterministic_best_first`、`action_probability=1.0`、`selection_probability=1.0`、`propensity_model=deterministic_selected_action_probability`、selected URL integer id、candidate action count/rank 和 candidate set hash prefix，不保存 raw URL 或 raw branch scope key。
- `logged_bandit_feedback_shape` 明确 context/action/reward/action_probability，并声明 raw URL 与 raw branch scope key 不进入 profile。
- limitations 明确 `not_runtime_bandit_policy`、`not_counterfactual_policy_evaluation`、`deterministic_selected_action_probability_only`、`not_exploration_probability_logger` 和 `not_automatic_strategy_activation`。
- `TopicLearningService.frontier_logged_bandit_feedback_capacity_plan()` 新增 `open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1`。
- `GET /api/topic-review/frontier-logged-bandit-feedback-capacity-plan` 估算千亿级 frontier decision feedback、candidate action sample、reward join 和 retained policy evaluation rows 的 compact OPE log sizing。
- plan 的 `feedback_model=compact_context_action_reward_propensity_rows`；`logged_feedback_row_shape` 只保留 decision day/shard/id、低基数 context buckets、selected URL id、candidate set digest、behavior policy id、`action_probability` 和 delayed reward buckets，不保存 raw URL、raw page text 或 raw branch scope key。
- `ope_contract` 明确 Open Bandit Pipeline feedback keys、VW `action:cost:probability | compact_context_features`、`behavior_policy_required=true` 和 `action_probability_required=true`。
- runtime gaps 明确 `selected_runtime_action_probability_logged_as_deterministic_propensity_only`、`historical_decisions_may_lack_action_probability`、`candidate_action_set_compact_profile_only`、`candidate_action_set_not_materialized` 和 `reward_join_compact_profile_only`；limitations 继续声明 `capacity_plan_only`、`contract_plan_only`、`not_runtime_bandit_policy`、`not_logged_bandit_export_job`、`not_counterfactual_policy_evaluation`、`not_exploration_probability_logger`、`not_full_candidate_action_export_job`、`not_materialized_candidate_action_table`、`not_point_in_time_correct_reward_export_job`、`not_online_training_job` 和 `not_automatic_strategy_activation`。
- 新增 `TopicLearningService.frontier_candidate_action_profile()` 和 `GET /api/topic-review/frontier-candidate-action-profile`，响应 `open-bandit-metarank-inspired-frontier-candidate-action-profile-v1`。它从 bounded recent `frontier_attempts_result_json_frontier_decision_audit_candidate_snapshots_logged_feedback_metadata` 生成 compact `candidate_action_rows`，只保留 `decision_id`、`selected_url_id`、`candidate_url_id`、`candidate_frontier_id`、`candidate_rank`、`candidate_status`、selected flag、`candidate_set_hash_prefix` 和低基数 buckets；limitations 包含 `not_materialized_candidate_action_table`、`not_full_candidate_action_export_job` 和 `raw_urls_not_returned`。
- 新增 `TopicLearningService.frontier_reward_training_export_readiness_profile()` 和 `GET /api/topic-review/frontier-reward-training-export-readiness-profile`，响应 `feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1`。它把 bounded reward join 与 candidate action evidence 合并为 compact `training_row_profiles`，只保留 decision / selected URL integer ids、decision day、export shard、behavior policy id、action-probability presence、candidate-set hash prefix、selected candidate rank 和 reward buckets；`training_export_readiness` 汇总 logged-feedback、behavior-policy、candidate snapshot、selected candidate action、candidate-set hash、reward observed 和 event-time coverage。limitations 包含 `not_materialized_training_table`、`not_point_in_time_correct_export_job`、`not_logged_bandit_export_job`、`not_full_candidate_action_export_job` 和 `raw_urls_not_returned`，因此它只是 OBP-style training export readiness profile，不创建 logged bandit export 或 OPE training table。
- 新增 `TopicLearningService.frontier_reward_training_snapshot_manifest_plan()` 和 `GET /api/topic-review/frontier-reward-training-snapshot-manifest-plan`，响应 `feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1`。它把 OBP-style training rows 的未来 export 边界拆成 metadata-only partition manifest：按 decision day 和 selected URL shard 输出 bounded `manifest_entry_profiles`，只保留 partition key、row count、source watermark、point-in-time cutoff、behavior policy id 和 candidate-set hash presence；limitations 包含 `not_runtime_export_job`、`not_snapshot_writer`、`not_delta_table`、`not_materialized_training_table`、`not_point_in_time_correct_export_job` 和 `not_logged_bandit_export_job`，因此仍不创建 OPE table、export job 或训练任务。

## 建议优先借鉴

1. 先把 frontier decision audit 补成可评估的 logged feedback schema。
2. 再做离线 exploration / exploitation scorecard 和策略风险评估。
3. 最后才考虑在线 contextual bandit runtime；上线前必须保留人工 activation gate。

## 参考资料

- <https://github.com/st-tech/zr-obp>
- <https://zr-obp.readthedocs.io/>
- <https://vowpalwabbit.org/docs/vowpal_wabbit/python/latest/tutorials/python_Contextual_bandits_and_Vowpal_Wabbit.html>
