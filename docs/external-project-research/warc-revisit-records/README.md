# WARC Revisit Records

调研日期：2026-05-20

## 关注点

WARC revisit records 给归档系统提供了一个标准化边界：当新 capture 的 payload 与已归档 payload 重复或可由既有记录代表时，WARC 可以用 `WARC-Type: revisit` 记录本次访问证据，并通过引用字段指向已有记录，而不是再次保存完整 payload。对 WebArchiver 来说，基础 artifact 保存路径已经按 sha256 content address 写入并按 `(content_hash, size_bytes)` 复用；WARC revisit 层负责把这种 payload identity 转成标准导出证据，并为后续引用计数、生命周期和跨后端不可变对象策略留下边界。

## 可借鉴点

- `WARC-Payload-Digest` 适合作为 payload identity 的核心证据；当前 WARC export 已按导出 payload bytes 重新计算 sha256。
- `WARC-Refers-To`、`WARC-Refers-To-Target-URI` 和 `WARC-Refers-To-Date` 可以描述 revisit record 指向的既有 capture。
- digest index 不应保存完整 URL 或原始 payload，只需要 compact digest、content length bucket、content type bucket 和 storage pointer 这类定位证据。
- revisit record 与 access-control、payload integrity verification、replay 选择是不同边界；容量计划不能被误解为运行时去重决策。

## 已落地到 WebArchiver

- 新增 `capture_payload_dedupe_plan()`，作为 capture payload dedupe / WARC revisit 的 capacity diagnostic。
- 新增 `GET /api/captures/payload-dedupe-plan`，返回 `warc-revisit-content-addressed-payload-dedupe-plan-v1`。
- 响应的 `dedupe_model=payload_digest_index_plus_warc_revisit_records`，会估算 raw / unique / deduplicated payload bytes、sha256 digest index 总量和 per-shard sizing。
- `revisit_record_plan` 明确记录 `WARC-Type: revisit`、`payload_persisted=false`、`WARC-Refers-To`、`WARC-Refers-To-Target-URI`、`WARC-Refers-To-Date` 和 `WARC-Payload-Digest` 映射。
- 新增 `GET /api/captures/payload-digest-index-key`，返回 `warc-revisit-payload-digest-index-key-v1`，把单个 sha256 payload digest 映射为 compact `index_key`、`shard_id`、`content_length_bucket` 和 `content_type_bucket`；limitations 包含 `diagnostic_index_key_only`，且明确 `raw_url_persisted=false`、`payload_persisted=false`。
- 新增 `capture_payload_reuse_observation_profile()` 和 `GET /api/captures/payload-reuse-observation-profile`，返回 `warc-revisit-payload-reuse-observation-profile-v1`，从 bounded artifact metadata sample 聚合 duplicate payload digest groups、dedupe candidate bytes 和 bounded `top_duplicate_payloads`；`top_duplicate_payload_truncated` 明确说明热点 duplicate payload preview 是否被截断。测试 `test_capture_payload_reuse_observation_profile_marks_top_duplicates_truncated` 覆盖该边界。该 profile 只返回 digest prefix / count / size / content type code，不返回 raw URL、artifact path、完整 digest 或 payload bytes。
- 新增 `capture_revisit_candidate_profile()` 和 `GET /api/captures/{capture_kind}/{capture_id}/revisit-candidate-profile`，返回 `warc-revisit-candidate-profile-v1`，用当前 capture response artifact digest 做 bounded 既有 capture match，并只返回 digest、content length、content type code、reference capture ids、`matching_payload_count` 和 `warc_revisit_record` 映射。
- 新增运行期 `capture_payload_digest_index`：成功 capture 经 `ArchiveService` 或 frontier 成功 attempt 后会 best-effort upsert compact digest row，字段包含 normalized sha256 payload digest、digest prefix、shard、content length、length bucket、content type code、capture kind/id、response artifact id 和 capture time；不保存 raw URL、artifact storage path 或 payload bytes。`revisit-candidate-profile` 优先读取该索引，索引不可用时 rollback 后回退旧 artifact scan。
- 新增 `capture_payload_digest_index_observation_profile()` 和 `GET /api/captures/payload-digest-index-observation-profile`，返回 `warc-revisit-payload-digest-index-observation-profile-v1`，从最近 `capture_payload_digest_index` rows 观察 duplicate digest clusters、malformed row count、`top_shards` 和 `content_length_buckets`。该 profile 只返回 digest prefix、index row count、content length、content type code 和 dedupe candidate bytes，不返回 raw URL、artifact path 或 payload bytes；limitations 包含 `bounded_payload_digest_index_sample_only`、`index_metadata_only`、`not_payload_byte_compare` 和 `not_runtime_deduplication_store`。
- 新增 `capture_content_seen_observation_profile()` 和 `GET /api/captures/content-seen-observation-profile`，返回 `mercator-warc-revisit-inspired-content-seen-observation-profile-v1`，把 WARC revisit digest index 作为 Mercator-style content-seen 的 metadata-only observation surface。响应输出 distinct / reusable content digest counts、content seen reuse rate、bounded `top_content_seen_digests`、top shards 和 content type code counts；top digest 只返回 payload digest prefix、content seen count、capture kind counts、content length min/max、content type code、shard ids 和 `content_seen_status=reusable_payload_digest`，不返回 raw URL、artifact path 或 payload bytes。`content_seen_boundaries` 明确 URL-seen 是 separate canonical URL seen filter/store，content-seen key 是 `sha256_payload_digest_plus_content_length`，runtime dedupe 前仍需要 payload byte compare；limitations 包含 `content_seen_observation_only`、`not_url_seen_store`、`not_runtime_content_seen_store`、`not_payload_byte_compare`、`not_runtime_deduplication_decision` 和 `not_warc_revisit_decision`。
- `shared_storage.content_addressed_artifact_key()` 统一 GET/POST artifact key 形状；`store_get_artifact()` 与 `store_post_artifact()` 都先查未删除同 digest/size row，已有则不再写对象存储。GET response key 为 `get-artifacts/{digest_prefix}/{digest}.html|.bin`，POST request body key 为 `post-artifacts/{digest_prefix}/{digest}.bin`。
- 该 candidate profile 明确 `raw_url_not_returned` 和 `payload_bytes_not_returned`，不返回 URL、artifact storage path 或 payload bytes。
- limitations 包含 `capacity_plan_only`、`not_payload_byte_compare`、`not_access_control_decision` 和 `not_payload_integrity_verification`；运行期索引提供 digest-match evidence，但仍不是 payload byte compare、access-control decision、replay selection 或最终 content-addressed blob store。
- `/api/captures/{capture_kind}/{capture_id}/export.warc` 已支持受限 export-layer revisit writer：当导出时真实 payload sha256 与 artifact digest 一致、且存在更早的同 digest/length reference capture 时，writer 输出 `WARC-Type: revisit`，附加 `WARC-Profile=http://netpreserve.org/warc/1.1/revisit/identical-payload-digest`、`WARC-Refers-To`、`WARC-Refers-To-Target-URI`、`WARC-Refers-To-Date` 和 `WARC-Truncated: length`，并只保留截断 HTTP response header block，不重复写 duplicate body。
- 单 capture WACZ export 会继续生成 CDXJ，CDXJ 的 offset/length 指向实际 revisit record，digest 仍使用原始 payload 的 `WARC-Payload-Digest`。
- 新增 `artifact_storage_immutable_write_policy_audit()`，返回 `content-addressed-artifact-immutable-write-policy-audit-v1`，用 GET/POST artifact metadata 和 bounded storage key listing 检查 content-addressed key 形状、path digest 与 DB `content_hash` 是否一致、同一 storage path 是否被多行引用，以及存储列表中疑似 content-addressed namespace 的 malformed key。
- 该 audit 只返回 storage key、artifact kind、digest metadata、计数和 bounded examples；不读取 payload bytes、不执行 delete，也不声称已经验证 backend object lock。`immutable_write_policy` 明确本地 backend 应复用既有 content-addressed key、S3 backend 应使用 conditional put (`IfNoneMatch="*"`)。
- 该 audit 已暴露为 CLI `storage-audit --immutable-write-policy-audit` 和 HTTP `GET /api/captures/artifact-storage-immutable-write-policy-audit`，便于 operator UI 或维护任务在删除计划之前先检查 key-shape / digest-path 风险；两者仍是只读 metadata profile。
- 对超大对象桶，CLI `storage-audit --immutable-write-policy-audit --page` 和 HTTP `paged=true&cursor=...` 会返回 `content-addressed-artifact-immutable-write-policy-audit-page-v1`，只扫描当前 storage key page，并只查询当前页 key 对应的 active artifact rows；这适合滚动审计，但不是跨页一致快照。

## 未做

- 还没有引用计数 GC、跨 backend object-lock verification 或 payload byte compare；当前复用基于 sha256 digest/size evidence，immutable write policy audit 只做 metadata/key-shape 诊断。
- 还没有把 replay lookup、search dedupe 或 access-control 绑定到 payload digest index。
- candidate profile 仍是 digest match evidence，不做 payload byte compare，也不是 runtime deduplication decision；下一步才是把 artifact payload 保存路径演进为真正 content-addressed blob reference。

## 参考

- IIPC hosted WARC 1.1 specification: https://iipc.github.io/warc-specifications/specifications/warc-format/warc-1.1/
- IIPC WARC fields list: https://iipc.github.io/warc-specifications/guidelines/warc-fields/
