# Feast

调研日期：2026-05-23

## 项目定位

Feast 是开源 feature store，强调 offline / online 特征访问的一致边界。官方文档把 point-in-time correct feature set 作为核心能力之一：训练数据生成时要按 entity 与 event timestamp 做时间正确的 join，避免未来特征泄漏到训练样本；feature retrieval 文档也把 offline historical retrieval 与 online serving retrieval 分开。

参考资料：

- 官方文档首页：`https://docs.feast.dev/`
- Point-in-time joins：`https://docs.feast.dev/getting-started/concepts/point-in-time-joins`
- Feature retrieval：`https://docs.feast.dev/getting-started/concepts/feature-retrieval`

## 对 WebArchiver 的启发

- Frontier logged bandit feedback 不应只检查 selected decision 是否有 `action_probability`，还需要把 delayed reward join 边界显式化：decision event time、selected URL id、attempt outcome、topic label、saved-information signal 和 branch-yield signal 要能组成 compact reward row。
- 十亿 URL / 千亿 crawl 下，不应把 reward join profile 做成 raw URL 或 page text export；先提供 bounded recent preview、join coverage、reward bucket counts 和 compact integer IDs，后续再做分区 JSONL/Parquet export。
- Point-in-time correct export job 是更重的后续能力：需要按 decision event time 防止未来 label / attempt evidence 泄漏到训练窗口；当前 runtime profile 只能声明 `not_point_in_time_correct_export_job`，不能冒充完整训练表。

## 本轮落地

- 新增 `TopicLearningService.frontier_reward_join_profile()` 和 `GET /api/topic-review/frontier-reward-join-profile`。
- profile 为 `feast-inspired-frontier-reward-join-profile-v1`，source 为 `frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics`。
- service 从 bounded recent embedded `frontier_attempts.result_json.frontier_decision_audit`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics` 生成 compact reward rows；每行 profile 为 `feast-inspired-frontier-compact-reward-row-v1`，只包含 `decision_id`、`selected_url_id`、`attempt_id`、`topic_label_id`、`behavior_policy_id`、`action_probability_present`、topic label bucket、capture success bucket、saved-information bucket 和 final reward bucket。
- `reward_join` 输出 `join_status`、blockers、decision-to-attempt / decision-to-label join rates、logged-feedback coverage、reward bucket counts、topic label bucket counts、capture bucket counts、saved-information bucket counts 和 branch reward summary。
- `point_in_time_contract` 明确 `entity_key=selected_url_id`、`event_time=frontier_attempts.started_at_or_created_at`、attempt / label join 边界和 `reward_observed_after_decision=true`。
- limitations 明确 `compact_profile_only`、`bounded_recent_decisions_only`、`not_materialized_training_table`、`not_point_in_time_correct_export_job`、`not_counterfactual_policy_evaluation`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 新增 `TopicLearningService.frontier_reward_training_export_readiness_profile()` 和 `GET /api/topic-review/frontier-reward-training-export-readiness-profile`。
- profile 为 `feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1`，source 为 `frontier_reward_join_and_candidate_action_profiles`，用于把 Feast point-in-time export contract 与 Open Bandit logged feedback rows 对齐到 bounded readiness 诊断。
- 响应输出 compact `training_row_profiles`，每行只包含 `decision_id`、`selected_url_id`、`decision_day`、`export_shard_id`、`behavior_policy_id`、`action_probability_present`、`candidate_set_hash_prefix`、selected candidate action coverage、reward bucket、topic label bucket、capture success bucket 和 saved-information bucket，不返回 raw URL、page text 或 branch scope key。
- `training_export_readiness` 汇总 `training_export_profile_ready` / `needs_more_training_export_evidence`、blockers、logged-feedback coverage、behavior-policy coverage、candidate snapshot coverage、selected candidate action coverage、candidate-set hash coverage、reward observed coverage、event-time coverage、reward bucket counts 和 decision-day partition counts。
- `training_export_contract` 明确 `entity_key=selected_url_id`、`event_time=frontier_attempts.started_at_or_created_at`、`partition_key=decision_day_plus_selected_url_id_mod_4096`、`candidate_action_join=decision_id_plus_selected_url_id_from_candidate_snapshot`、`point_in_time_correct_export_required_before_training=true`，并继续声明 `not_materialized_training_table`、`not_point_in_time_correct_export_job` 和 `not_logged_bandit_export_job`。
- 新增 `TopicLearningService.frontier_reward_training_snapshot_manifest_plan()` 和 `GET /api/topic-review/frontier-reward-training-snapshot-manifest-plan`。
- profile 为 `feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1`，用于把未来 reward training export 的 partition manifest、source watermark、point-in-time cutoff 和 checkpoint interval 先固定为 metadata-only contract。
- 响应只读取 bounded recent selected `frontier_attempts.result_json.frontier_decision_audit`，按 `decision_day/selected_url_id_mod_export_shard_count` 输出 compact `manifest_entry_profiles`，每行只包含 decision day、export shard、partition key、row count、source watermark、point-in-time cutoff、behavior policy id 和 candidate-set hash presence，不返回 raw URL、page text 或 branch scope key。
- limitations 明确 `metadata_only`、`not_runtime_export_job`、`not_snapshot_writer`、`not_delta_table`、`not_materialized_training_table`、`not_point_in_time_correct_export_job` 和 `not_logged_bandit_export_job`，因此它只是 manifest/checkpoint 计划，不写 snapshot、不导出 rows、不训练或做 OPE。

## 后续改进

- 建立按 decision day / shard / selected URL id 分区的 materialized reward join export job，并让它消费 snapshot manifest plan 的 watermark / cutoff / content digest contract。
- 给 export job 加 point-in-time cutoff 参数，避免未来 label 或 delayed attempt outcome 泄漏到训练窗口。
- 与 OBP / VW / Metarank profile 对齐，把 compact reward rows 转为训练/评估输入，而不是直接暴露 raw frontier audit JSON。
