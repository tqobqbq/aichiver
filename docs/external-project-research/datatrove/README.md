# DataTrove

## 项目定位

DataTrove 是 Hugging Face 的 large-scale text processing pipeline library，面向 filtering、deduplication、tokenization 等 web-scale corpus processing。对 WebArchiver 的启发是：AI 生成爬虫保存的 useful text 和 structured records 最终会形成长期语料，应提前把 near-duplicate filtering、质量过滤、manifest 和 pipeline stage 边界规划好。

## 关键机制

- DataTrove 把 text processing 拆成 platform-agnostic pipeline blocks，适合本地、集群或云环境执行。
- 项目文档和 examples 明确包含 MinHash deduplication、sentence deduplication 和 exact substring deduplication，说明 web-scale dedup 不应只有一种 fingerprint。
- 大规模 dedup 通常是批处理 / 分阶段 pipeline：先生成 signature 或中间 artifact，再做 bucket/candidate/rewrite，而不是在 ingest 热路径里全量比较 raw text。
- 对 WebArchiver，DataTrove 更适合作为 generated crawler saved content 的后续 compaction / learning export 参照，而不是直接引入 runtime dependency。

## 对 WebArchiver 的启发

- WebArchiver 已有 generated run summaries、learning export capacity plan、monitoring change evidence plan；near-duplicate content index 应复用这些 compact summaries，成为 learning backlog / promotion readiness 的输入，而不是新增 raw corpus table。
- `signature_window`、`shard_id`、`site_hash` 和 `record_identity_digest` 应成为索引边界，支持窗口化重建和分片迁移。
- exact hash、SimHash、MinHash LSH 和 substring dedup 可分阶段组合；本轮只落 MinHash LSH capacity plan，避免把 runtime 行为扩大到 payload deletion。

## 本轮落地

- 新增 `datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1` capacity / contract plan。
- plan 的 `external_references` 包含 `datatrove_large_scale_text_deduplication`，用于把 DataTrove-style large-scale text processing 约束到 WebArchiver 的 compact generated crawler evidence。
- 明确 `not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_storage_skip_decision`、`not_payload_delete_decision`、`raw_text_not_returned` 和 `raw_field_values_not_returned`，避免把 corpus dedup pipeline 误报为在线删除逻辑。
- 新增 `datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1`，用于把 recent generated run summaries 转成 future index feed readiness：输出 index-feed ready run count、signature row candidate count、LSH bucket entry candidate count、manual review candidate count、partition counts 和 bounded feed row profiles。
- 该 profile 仍然是 metadata-only review surface，limitations 包含 `not_index_writer`、`not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_storage_skip_decision`、`not_payload_delete_decision` 和 raw data 不返回；真正 DataTrove-style dedup pipeline 仍是后续批处理能力。

## 参考资料

- GitHub: <https://github.com/huggingface/datatrove>
- MinHash deduplication example: <https://github.com/huggingface/datatrove/blob/main/examples/minhash_deduplication.py>
