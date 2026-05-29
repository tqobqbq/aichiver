# Vowpal Wabbit

调研日期：2026-05-21

官方资料：

- https://vowpalwabbit.org/
- https://vowpalwabbit.org/docs/vowpal_wabbit/python/latest/tutorials/python_Contextual_bandits_and_Vowpal_Wabbit.html
- https://github.com/VowpalWabbit/vowpal_wabbit

## 与 WebArchiver 的关系

Vowpal Wabbit 是面向 online learning、contextual bandit 和大规模线性模型的项目。它对 WebArchiver 第二条主线的启发不是“直接引入 VW runtime”，而是把探索策略、历史决策、反馈和模型版本之间的关系显式化。

对 focused crawler 来说，frontier scorer 选择某些链接，本质上是在当前上下文下采取 action；后续人工 label、抓取成功、branch yield 和保存质量就是 delayed feedback。如果没有保存 scorer version、选择证据和反馈聚合，就无法判断一个新 scorer 是否真的应该上线。

## 可直接借鉴的设计

- scorer promotion 不能只看训练集上的当前分数；需要把 logged feedback、branch yield 和探索覆盖纳入人工 review。
- promotion profile 应明确区分 `review_candidate`、`needs_branch_yield_review` 和 `blocked`，避免把没有线上/近线反馈的 scorer 直接激活。
- 输出只应包含 compact policy evidence：example count、false-positive regression、parameter drift、branch metric count、selected count、low-yield branch count 和 average yield score。
- branch scope key、URL、anchor、surrounding text 等高基数或敏感上下文不应出现在 promotion profile 中。
- 当前阶段应明确 `not_counterfactual_policy_evaluation` 和 `not_online_ab_test`，避免 operator 把 bounded diagnostic 当成完整 off-policy evaluation。

## 本项目当前落地

新增 `GET /api/topic-review/scorer-promotion-risk-profile`，profile 为 `vowpal-wabbit-inspired-topic-scorer-promotion-risk-profile-v1`。

该 endpoint 聚合最近 topic scorer versions 与 `BranchYieldMetric`，为每个 scorer 输出 activation decision、false-positive regression、parameter drift、branch yield 覆盖和 promotion status。它不会创建 learning run、不会激活 scorer、不会返回 raw URL 或 branch scope key；人工激活仍必须走 `POST /api/topic-review/scorer-versions/{scorer_version_id}/activate`。

新增 `TopicLearningService.frontier_logged_bandit_feedback_capacity_plan()` 和 `GET /api/topic-review/frontier-logged-bandit-feedback-capacity-plan`，profile 为 `open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1`，把 VW `action:cost:probability | compact_context_features` 形状映射为 frontier 的 `compact_context_action_reward_propensity_rows` 容量与 contract plan。selected runtime decision audit 会在 `decision_json.logged_bandit_feedback.profile=open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1` 写入 compact `frontier_runtime_deterministic_policy` metadata，包含 `behavior_policy_id`、`behavior_policy_kind=deterministic_best_first`、`action_probability=1.0`、`selection_probability=1.0` 和 `propensity_model=deterministic_selected_action_probability`；它只估算 logged feedback rows、candidate action rows、reward join rows、retained policy evaluation rows、总 GiB/TiB 和 per-shard sizing；`ope_contract` 明确 `behavior_policy_required=true`、`action_probability_required=true`，current sources 为 `frontier_attempts.result_json.frontier_decision_audit`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics`。当前 gaps 是 `selected_runtime_action_probability_logged_as_deterministic_propensity_only`、`historical_decisions_may_lack_action_probability`、`candidate_action_set_compact_profile_only`、`candidate_action_set_not_materialized` 和 `reward_join_compact_profile_only`，limitations 明确 `not_runtime_bandit_policy`、`not_logged_bandit_export_job`、`not_counterfactual_policy_evaluation`、`not_exploration_probability_logger`、`not_full_candidate_action_export_job`、`not_materialized_candidate_action_table`、`not_point_in_time_correct_reward_export_job`、`not_online_training_job` 和 `not_automatic_strategy_activation`，因此它仍不是 VW runtime、OPE estimator 或 online A/B。新增 `TopicLearningService.frontier_candidate_action_profile()` 和 `GET /api/topic-review/frontier-candidate-action-profile`，响应 `open-bandit-metarank-inspired-frontier-candidate-action-profile-v1`，用 compact `candidate_action_rows` 预览 action-dependent candidate set，不返回 raw URL。

## 后续改进

- 为 frontier decision audit 增加更明确的 exploration policy evidence，例如 epsilon / policy id / propensity，占位到未来 off-policy evaluation。
- 将 branch yield 与 selected / not-selected candidate snapshot 结合，形成 bounded counterfactual replay，而不是只看已选择链接的 yield。
- 引入 time-based backtest 或 A/B shadow policy 后，再把 `not_counterfactual_policy_evaluation` 限制收窄。
