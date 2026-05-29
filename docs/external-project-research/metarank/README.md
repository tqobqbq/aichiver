# Metarank

调研日期：2026-05-23

## 基本信息

- 类型：开源 ranking / personalization / recommendation service
- 主线归属：主线 2
- 官方文档：<https://docs.metarank.ai/>
- GitHub：<https://github.com/metarank/metarank>

## 为什么纳入

- WebArchiver 的 frontier ranking 后续如果要从人工 label、capture result、branch yield 和 generated crawler saved-information outcome 中学习，需要先证明事件流能拼成 ranking feedback，而不是直接训练或切换线上 ranker。
- Metarank 的关键启发是把 item/user metadata、ranking events、interaction events、feature values 和 click-through training boundary 拆清楚；ranking request id / event id 是后续 interaction join 的核心。
- 对 WebArchiver 来说，`frontier_attempts.result_json.frontier_decision_audit` 更像 ranking event，`frontier_attempts` / `topic_page_labels` 更像 interaction / judgment event，`TopicFrontierState.metadata_json.topic_feature_log` 是 feature event。当前最缺的不是模型，而是 bounded readiness surface。

## 公开资料里的实现框架细节

- Metarank API 的 `/feedback` endpoint 接收 item、user、interaction 和 ranking event。
- `/rank/<model name>` 的 request id 后续会用于 join ranking / impression / interaction feedback；items 里可带 per-item fields，response 可带 feature values。
- Metarank training 会把 ranking 和 interaction events join 成 click-throughs，再从 click-through 中生成 implicit judgment lists 供 ranking model 学习。
- 配置层把 features、models、state persistence、training click-through persistence 和 data sources 拆开；模型训练和 serving 不是单个隐藏函数。

## 与 WebArchiver 的相同点

- 都需要把“候选被展示/选择”与“后续反馈”分开记录，再通过稳定 key join。
- 都需要把 feature evidence、ranking decision 和 interaction/reward evidence 拆成可审计边界。
- 都需要避免把 raw item text 或用户/站点敏感信息塞进长期模型日志。

## 与 WebArchiver 的关键差异

- Metarank 面向搜索/推荐 personalization；WebArchiver 的 frontier ranking 会改变未来抓取、存储和学习数据分布，错误选择会产生更长期的偏差。
- Metarank 的 interaction 通常来自用户点击、购买或 impression；WebArchiver 的 reward 来自 capture success、topic label、saved information yield、branch yield 和 generated crawler outcome。
- WebArchiver 当前没有 runtime Metarank service、click-through store、ranker training job 或 automatic model activation；本轮只做 readiness profile。

## 本轮落地

- 新增 `TopicLearningService.frontier_ranking_feedback_readiness_profile()` 和 `GET /api/topic-review/frontier-ranking-feedback-readiness-profile`。
- 响应 profile 为 `metarank-inspired-frontier-ranking-feedback-readiness-profile-v1`，source 为 `frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics`。
- service 从 bounded recent `frontier_attempts.result_json.frontier_decision_audit`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics` 汇总 ranking feedback readiness。
- `sample` 输出 `ranking_event_count`、`ranking_event_with_action_probability_count`、`ranking_event_with_strategy_version_count`、`selected_url_id_count`、`terminal_attempt_count`、`attempt_result_event_count`、`topic_label_event_count` 和 `branch_yield_metric_count`。
- `join_readiness` 输出 `decision_to_attempt_join_ready_count`、`decision_to_label_join_ready_count`、`reward_signal_event_count`、`readiness_status`、`blockers`、`action_probability_coverage_rate`、`decision_to_attempt_join_coverage_rate` 和 `decision_to_label_join_coverage_rate`。
- readiness status 为 `ready_for_offline_feedback_join` 或 `needs_more_feedback_evidence`；blockers 包含 `action_probability_missing`、`selected_url_id_missing` 和 `reward_signal_missing`。
- `event_stream_contract` 明确 `ranking_event=frontier_attempts.result_json.frontier_decision_audit`、`interaction_event=frontier_attempts + topic_page_labels`、`item_event=topic_frontier_states/url_id metadata (not read here)`、`reward_join_key=selected_url_id/url_id` 和 `action_probability_required=true`。
- `metarank_boundaries` 明确 feature events 来自 `compact_topic_feature_log`，feedback join 只是 `bounded_readiness_profile_only`，ranker training 是 `not_runtime_ranker_training`。
- limitations 包含 `compact_profile_only`、`bounded_recent_decisions_only`、`bounded_recent_attempts_only`、`bounded_recent_labels_only`、`bounded_branch_yield_metrics_only`、`not_runtime_ranker`、`not_feedback_join_job`、`not_model_training`、`not_counterfactual_policy_evaluation`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 新增 `TopicLearningService.frontier_candidate_action_profile()` 和 `GET /api/topic-review/frontier-candidate-action-profile`，响应 `open-bandit-metarank-inspired-frontier-candidate-action-profile-v1`，用于按 ranking event 的 action set / position 边界预览 candidate set。profile 从 `frontier_attempts_result_json_frontier_decision_audit_candidate_snapshots_logged_feedback_metadata` 输出 compact `candidate_action_rows`，包含 `candidate_url_id`、`candidate_frontier_id`、`candidate_rank`、`candidate_status`、`candidate_set_hash_prefix` 和 selected flag，不返回 raw URL；remaining limitations 是 `not_materialized_candidate_action_table`、`not_full_candidate_action_export_job`、`not_counterfactual_policy_evaluation` 和 `raw_urls_not_returned`。

## 建议优先借鉴

1. 先让 frontier decision audit 稳定记录 ranking event id / selected URL id / action probability / strategy version。
2. 再把 attempt、label、saved-information 和 branch-yield outcome join 成 offline feedback artifact。
3. 最后才考虑 ranker training、model registry 和 runtime rerank；任何 activation 都必须保留人工 gate。

## 参考资料

- <https://docs.metarank.ai/>
- <https://github.com/metarank/metarank>
- <https://github.com/metarank/metarank/blob/master/doc/api.md>
- <https://github.com/metarank/metarank/blob/master/doc/click-models.md>
- <https://github.com/metarank/metarank/blob/master/doc/event-schema.md>
