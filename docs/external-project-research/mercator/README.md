# Mercator

## 基本信息

- 类型：学术 / 研究型 scalable web crawler
- 主线归属：主线 2
- 论文：Allan Heydon、Marc Najork，"Mercator: A Scalable, Extensible Web Crawler"，World Wide Web 2(4):219-229，1999
- 公开资料：Google Research publication page、Mercator paper PDF、Stanford Introduction to Information Retrieval 的 URL frontier 章节

## 公开资料里的实现框架细节

- Mercator 把 scalable crawler 拆成 URL frontier、URL-seen test、content-seen test、URL filters、DNS resolver、worker threads、document processors 和 checkpointing 等模块。
- 论文明确把 scalability 定义为 bounded memory：大多数数据结构放在 disk 上，只把小部分缓存留在 memory 中。
- URL-seen 先于 frontier 膨胀发生，用于避免已见 URL 反复进入 frontier。
- content-seen 与 URL-seen 分开，说明 URL 规范化去重和内容指纹去重是两层不同问题。
- Mercator 使用 host locality 友好的 URL checksum：把 host name checksum 与 full URL checksum 组合，让同 host URL 在 disk-backed URL set 中更接近。
- Stanford IR 对 Mercator-style frontier 的总结把 priority 与 politeness 拆成 front queues 和 back queues：front queues 管优先级，back queues 管 host politeness。

## 与 WebArchiver 的相同点

- 都需要用 bounded memory / disk-backed data path 思考十亿级 URL 和千亿次 crawl，而不是把完整 URL 队列或完整候选集放进内存。
- 都需要在 frontier 前后区分 URL identity、URL-seen / duplicate suppression、content-seen / capture duplicate 和 host politeness。
- WebArchiver 已有 `scheduler.url_identity`、`duplicate_cluster_key`、`frontier_host_partition()`、host budget、bounded candidate snapshot 和 keyset frontier page，可承接 Mercator 的 compact identity 和 frontier/locality evidence。

## 与 WebArchiver 的关键差异

- Mercator 是通用 web crawler runtime；WebArchiver 还要保存归档证据、replay、topic relevance learning、AI generated crawler 和 useful-information policy。
- Mercator 的 URL-seen / content-seen 是 crawler core data structure；WebArchiver 当前新增的 `mercator_host_locality_key()` 只是 diagnostic identity evidence，不是新的 URL-seen store 或 content-seen fingerprint table。
- Mercator-style front queues / back queues 是完整 frontier implementation；WebArchiver 当前仍是 runtime projection + host budget + bounded diagnostic evidence，不是 durable front/back queue manager。

## 对本项目的启发

- `scheduler.url_identity` 应继续集中管理 canonical key、duplicate hash、host partition 和 host-locality identity，避免 sitemap ingest、frontier page、graph export 各自实现 URL identity。
- `mercator_host_locality_key()` 用 normalized host SHA-256 prefix 拼接 canonical URL SHA-256 suffix，产出 `mercator-inspired-host-locality-url-key-v1`，让 operator/export 可以看到同 host URL 的 locality key 前缀一致。
- `GET /api/frontier/page?include_locality_key=true` 可以在 bounded page item 上返回 `frontier_locality_key`，辅助未来 disk-backed URL set、shard scan 和 URL-seen 设计；limitations 必须包含 `not_url_seen_store`、`not_content_seen_fingerprint` 和 `diagnostic_identity_only`。
- `GET /api/captures/content-seen-observation-profile` 把 content-seen 边界落到 capture payload digest metadata：响应 `mercator-warc-revisit-inspired-content-seen-observation-profile-v1`，从最近 `capture_payload_digest_index` rows 汇总 distinct / reusable content digest counts、content seen reuse rate、bounded `top_content_seen_digests`、top shards 和 content type code counts；它只返回 digest prefix、count、content length bucket evidence 和低基数 code，不返回 raw URL、artifact path 或 payload bytes。
- 该 content-seen profile 明确 `content_seen_key=sha256_payload_digest_plus_content_length`，并把 `url_seen_boundary=separate_canonical_url_seen_filter_or_store`、`payload_byte_compare_required_before_runtime_deduplication=true` 和 limitations `not_runtime_content_seen_store` / `not_payload_byte_compare` 写进响应，避免把 digest observation 误当成 runtime content-seen store 或 dedupe decision。
- 后续真正补 URL-seen / content-seen 时，应把 URL duplicate、content duplicate、topic duplicate 和 template duplicate 分开，不要把一个 canonical URL hash 当成所有去重问题的答案。
- front queues / back queues 的思路适合后续把 topic priority 与 host politeness 分成两个更清晰的队列层；当前 host budget 与 strategy ranking 只是这个方向的前置证据。

## 建议优先借鉴

1. 用 bounded memory / disk-backed data structures 约束 URL-seen、frontier 和 content-seen 设计。
2. 保留 host locality identity，让同 host URL 在 future disk-backed set 或 shard export 中有更好的局部性。
3. 明确 URL-seen、content-seen、frontier priority 和 host politeness 是四个边界，不应混成一个字段；当前 content-seen observation 只证明 digest evidence 形状，不做 runtime 去重。
4. 把 front queues / back queues 作为后续 frontier implementation 的参考，但当前只记录 diagnostic identity evidence，不 claim 完整 Mercator frontier。

## 参考资料

- <https://research.google/pubs/mercator-a-scalable-extensible-web-crawler/>
- <https://www.cs.ucr.edu/~vagelis/classes/CS172/publications/scalable-crawler.pdf>
- <https://nlp.stanford.edu/IR-book/html/htmledition/the-url-frontier-1.html>
