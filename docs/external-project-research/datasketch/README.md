# datasketch

## 项目定位

`datasketch` 是 Python probabilistic data structure 库，包含 MinHash、Weighted MinHash、MinHash LSH、LSH Forest、LSH Ensemble、HyperLogLog 等结构。对 WebArchiver 最直接的启发是：正文近重复检测不需要保存完整文本或完整相似度矩阵，可以先把有用正文转换为 compact MinHash signature，再用 LSH bucket 生成候选集合。

## 关键机制

- MinHash 用于估计 set 的 Jaccard similarity，适合把正文 shingles、字段 token 或 normalized useful text 表达成 compact signature。
- MinHash LSH 用 bucket index 支持 sub-linear approximate neighbor query，避免对所有已有内容做 O(n) 比较。
- LSH 的 threshold 和 `num_perm` 需要在初始化时确定；更高 permutation count 改善质量，但会增加 signature/index 成本。
- datasketch 支持 Redis、Cassandra、MongoDB 等存储后端，说明 large index 应拆成可外置、可分片的 bucket store，而不是塞进 generated run JSON。
- MinHash LSH 是近似查询，不是精确 duplicate proof；仍需要 manual storage policy 或后续 verifier 决定是否跳过保存。

## 对 WebArchiver 的启发

- Generated crawler 的 `saved_information_summary` 已经有 useful text digest、near-duplicate SimHash advisory 和 promotion blocker；下一步应把 near-duplicate pressure 扩展成独立 MinHash LSH signature index capacity contract。
- 在真正写入 MinHash/LSH index 之前，需要一个 recent-run readiness profile，确认哪些 generated runs 已有 useful-text digest、readability signal、低模板噪声和 saved-information hit rate evidence。
- 对十亿级 saved records，热路径不应保存 raw useful text 或 raw field values 来做相似度 join；signature row、LSH bucket entry 和 candidate pair row 应只保存 digest、bucket 和低基数质量证据。
- LSH index 只能生成候选，不应直接删除 payload 或自动跳过 storage；storage-skip 必须由显式策略版本、manual review gate 和质量阈值控制。

## 本轮落地

- 新增 `GeneratedScriptRunService.content_near_duplicate_index_plan()` 和 `GET /api/generated-scripts/content-near-duplicate-index-plan`。
- profile 为 `datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1`，`dedupe_model=compact_minhash_lsh_saved_content_signature_index`。
- plan 按 saved record count、retained signature windows、MinHash permutation/hash bytes、LSH band count、bucket row bytes、candidate pair rate、candidate pair row bytes、shard count 和 target LSH entries per shard 估算 `estimated_signature_row_count`、`estimated_lsh_bucket_entry_count`、`estimated_candidate_pair_count`、总 GiB/TiB、per-shard sizing 和 `index_pressure`。
- `signature_row_shape`、`lsh_bucket_entry_shape` 和 `candidate_pair_row_shape` 只保存 site/window/band/hash key、record identity digest、MinHash signature bytes、useful text digest prefix、template/field/quality buckets 和 candidate-pair bucket。
- `dedupe_boundaries.signature_source=saved_information_summary_useful_text_digest_and_readability_signal`，`index_strategy=minhash_lsh_candidate_generation_before_manual_storage_policy_activation`，`storage_skip_policy=manual_strategy_descriptor_required_before_runtime_skip`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_storage_skip_decision`、`not_payload_delete_decision`、`not_exact_content_hash`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 新增 `GeneratedScriptRunService.content_near_duplicate_signature_profile()` 和 `GET /api/generated-scripts/content-near-duplicate-signature-profile`。
- profile 为 `datasketch-inspired-generated-content-near-duplicate-signature-profile-v1`，`source=generated_script_runs.saved_information_summary_near_duplicate_evidence`，从 recent run 的 compact `saved_information_summary` 聚合 signature readiness，而不是写 runtime MinHash index。
- 聚合层输出 `signature_ready_run_count`、`signature_readiness_counts`、useful text uniqueness rate 和 near-duplicate candidate / cluster counts。
- `run_profiles` 只保留 run/script id、acceptance status、readiness status、signature pressure score、digest/readability/saved-information rates、near-duplicate candidate counts 和 recommended index action；不返回 raw URL、raw text、raw field value 或 script source。
- `signature_index_policy.reference=datasketch_minhash_lsh_saved_useful_text_signatures`，LSH candidate generation 仍需后续人工策略审核。
- recommended action 只进入 review/learning evidence，例如 `collect_signature_evidence`、`prepare_manual_lsh_storage_skip_review` 或 `eligible_for_lsh_signature_index`，不自动 storage-skip、不删除 payload、不训练模型、不晋升脚本。
- 新增 `GeneratedScriptRunService.content_near_duplicate_index_feed_readiness_profile()` 和 `GET /api/generated-scripts/content-near-duplicate-index-feed-readiness-profile`。
- profile 为 `datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1`，`source=generated_script_runs.saved_information_summary_for_near_duplicate_index_feed`，把 recent run signature evidence 对齐到未来 MinHash/LSH index feed，输出 `index_feed_ready_run_count`、`signature_row_candidate_count`、`lsh_bucket_entry_candidate_count`、`manual_review_candidate_count`、partition counts 和 bounded `feed_row_profiles`，partition key 是 `script_id_mod_1024_plus_recent_signature_window`。
- `index_feed_contract` 连接 `datasketch-inspired-generated-content-near-duplicate-signature-profile-v1` 与 `datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1`；limitations 包含 `not_index_writer`、`not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_storage_skip_decision` 和 raw data 不返回，因此它只是 feed readiness review，不写 index、不跳过保存、不删除 payload。

## 参考资料

- MinHash LSH docs: <https://ekzhu.com/datasketch/lsh.html>
- API docs: <https://ekzhu.com/datasketch/documentation.html>
- GitHub: <https://github.com/ekzhu/datasketch>
