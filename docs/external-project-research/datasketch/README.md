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
- 对十亿级 saved records，热路径不应保存 raw useful text 或 raw field values 来做相似度 join；signature row、LSH bucket entry 和 candidate pair row 应只保存 digest、bucket 和低基数质量证据。
- LSH index 只能生成候选，不应直接删除 payload 或自动跳过 storage；storage-skip 必须由显式策略版本、manual review gate 和质量阈值控制。

## 本轮落地

- 新增 `GeneratedScriptRunService.content_near_duplicate_index_plan()` 和 `GET /api/generated-scripts/content-near-duplicate-index-plan`。
- profile 为 `datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1`，`dedupe_model=compact_minhash_lsh_saved_content_signature_index`。
- plan 按 saved record count、retained signature windows、MinHash permutation/hash bytes、LSH band count、bucket row bytes、candidate pair rate、candidate pair row bytes、shard count 和 target LSH entries per shard 估算 `estimated_signature_row_count`、`estimated_lsh_bucket_entry_count`、`estimated_candidate_pair_count`、总 GiB/TiB、per-shard sizing 和 `index_pressure`。
- `signature_row_shape`、`lsh_bucket_entry_shape` 和 `candidate_pair_row_shape` 只保存 site/window/band/hash key、record identity digest、MinHash signature bytes、useful text digest prefix、template/field/quality buckets 和 candidate-pair bucket。
- `dedupe_boundaries.signature_source=saved_information_summary_useful_text_digest_and_readability_signal`，`index_strategy=minhash_lsh_candidate_generation_before_manual_storage_policy_activation`，`storage_skip_policy=manual_strategy_descriptor_required_before_runtime_skip`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_storage_skip_decision`、`not_payload_delete_decision`、`not_exact_content_hash`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。

## 参考资料

- MinHash LSH docs: <https://ekzhu.com/datasketch/lsh.html>
- API docs: <https://ekzhu.com/datasketch/documentation.html>
- GitHub: <https://github.com/ekzhu/datasketch>
