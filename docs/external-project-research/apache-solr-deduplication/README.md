# Apache Solr Deduplication

## 基本信息

- 类型：搜索索引侧 duplicate / near duplicate signature update processor
- 主线归属：主线 2，兼顾主线 3 的 useful-content evidence 和主线 1 的派生搜索层
- 官方文档：<https://solr.apache.org/guide/solr/latest/indexing-guide/de-duplication.html>
- 相关组件：`SignatureUpdateProcessorFactory`、`TextProfileSignature`、`signatureField`、`overwriteDupes`

## 为什么纳入

- Apache Solr 把 duplicate / near duplicate 检测放在索引更新链路里，适合给 WebArchiver 的 search-index evidence 边界定型。
- Solr 的 model 明确区分 signature 生成、signature 字段存储和是否覆盖重复文档；这正好对应 WebArchiver 当前“先暴露 evidence，不自动删除”的策略。
- `TextProfileSignature` 说明 near duplicate 可以用 fuzzy textual signature 表达，但这类签名应被标注为派生证据，而不是原始归档 hash。

## 公开资料里的实现框架细节

- `SignatureUpdateProcessorFactory` 可以在 update request processor chain 中为文档生成 signature。
- `signatureField` 是保存 fingerprint / signature 的 schema 字段。
- `signatureClass` 可选择 exact duplicate hash，也可选择 `TextProfileSignature` 这类 near duplicate fuzzy hashing。
- `overwriteDupes=false` 可以只生成 signature，不在索引更新时覆盖重复文档；这给 WebArchiver 的 evidence-only 设计提供了清晰边界。
- SolrCloud 中用 signature 做覆盖式 dedupe 有 routing / shard 约束；因此在大规模系统里，把 signature 先作为 evidence 暴露通常比直接删除或覆盖更保守。

## 与 WebArchiver 的相同点

- 都需要在 search/index layer 保留 compact duplicate evidence，避免每次判断都回读完整 artifact。
- 都需要区分 exact duplicate hash 和 near duplicate / fuzzy signature。
- 都需要让 operator 知道某个 signature 是否只是 evidence，还是已经参与了 mutation / dedupe decision。

## 与 WebArchiver 的关键差异

- Solr 是搜索平台；WebArchiver 同时承担 capture、replay、frontier、AI generated crawler governance 和保存证据。
- Solr 的 deduplication processor 可以参与索引写入时覆盖文档；WebArchiver 当前不使用 near duplicate signature 修改 capture、artifact 或 search document 生命周期。
- WebArchiver 的原始归档证据仍是 artifact 与 raw `content_hash`，近似重复判断只能来自派生 readable text。

## 对本项目的启发

- 把 near duplicate evidence 做成显式字段，而不是藏在 search scoring 或 dedupe helper 里。
- 使用 profile / algorithm / source / limitations 描述 signature，避免后续更换 extractor 或 hash 算法时混淆。
- 保留 `overwriteDupes=false` 式边界：先生成 signature evidence，后续若要自动 dedupe，再单独设计阈值、审计和恢复路径。

## 本轮已借鉴

- `readability_signal.near_duplicate_signature` 现在记录 `profile=simhash-inspired-readable-near-duplicate-signature-v1`、`algorithm=simhash64-token-frequency`、`source=readable_text_preview` 和 64-bit `fingerprint_hex`。
- 该 evidence 带有 `near_duplicate_evidence_only`、`not_exact_content_hash` 和 `not_deduplication_decision` limitations。
- indexed search result 会暴露 `near_duplicate_signature` fingerprint，便于 operator 对比轻微改写正文；当前不会按它自动 dedupe。
- `GET /api/search?deduplicate=true` 仍只优先使用 exact `useful_text_signature.digest`，缺失时回退 raw artifact `content_hash`。
- Generated run 的 `saved_information_summary` 现在会把 hamming distance 8 内的 SimHash pair 汇总为 `near_duplicate_storage_skip_advisory.profile=simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1`；该 advisory 只保留 pair index、distance 和 counts，limitations 包含 `not_storage_skip_decision` 与 `not_payload_delete_decision`，仍不等同于 Solr overwrite 或自动去重。

## 建议优先借鉴

1. 后续如果 near duplicate evidence 进入 clustering，应新增独立 review surface，不要复用 exact dedupe path。
2. 如果要按 near duplicate 自动合并结果，应记录阈值、Hamming distance、样本窗口和被合并 capture 明细。
3. search backend 外置到 Solr / OpenSearch 时，应把 `near_duplicate_signature.fingerprint_hex` 设计成 keyword/signature field，而不是 analyzed text。

## 参考资料

- Apache Solr Reference Guide: De-Duplication, <https://solr.apache.org/guide/solr/latest/indexing-guide/de-duplication.html>
- Apache Solr TextProfileSignature notes, <https://cwiki.apache.org/confluence/display/solr/TextProfileSignature>
