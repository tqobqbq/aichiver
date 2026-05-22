# RedisBloom

## 基本信息

- 类型：Redis probabilistic data structure module / Redis Stack component
- 主线归属：主线 2
- 官方文档：<https://redis.io/docs/latest/commands/bf.reserve/>
- 相关命令：`BF.RESERVE`、`CF.RESERVE`

## 为什么纳入

WebArchiver 的目标是十亿级 URL 和千亿次 crawl。只靠可读 URL 字符串、JSON audit 或普通数据库唯一索引来判断 URL 是否见过，会让 frontier 的内存和 IO 成本失控。RedisBloom 提供了适合作为 URL-seen 前置层的 probabilistic approximate membership 思路：Bloom filter 用固定 false positive rate 换取很小的内存占用，Cuckoo filter 则在类似方向上提供删除能力。

## 公开资料里的实现框架细节

- `BF.RESERVE key error_rate capacity` 会用指定 `error_rate` 和 `capacity` 创建 Bloom filter。
- Redis 官方文档给出标准 sizing 公式：`bits_per_key = -ln(error_rate) / ln(2)^2`，最佳 hash 函数数量为 `ceil(-ln(error_rate) / ln(2))`。
- 1% false positive rate 对应 7 个 hash functions 和 9.585 bits per item。
- RedisBloom filter 可以扩展，但文档建议预先 reserve 估算 capacity，因为追加 sub-filter 会增加 memory 和 CPU 查询成本。
- `CF.RESERVE` 代表 Cuckoo filter reserve 方向；它适合需要删除的 seen-set 变体，但扩展和 error-rate 行为需要单独评估。

## 与 WebArchiver 的相同点

- 都需要低成本判断 URL 是否已经见过。
- 都需要把 capacity、false positive rate 和 shard sizing 作为可审计参数，而不是把 URL-seen 层做成隐式全局集合。
- 都需要明确 false positive 会影响 recall：可能把一个实际未见 URL 判为已见。

## 与 WebArchiver 的关键差异

- RedisBloom 是运行时数据结构；WebArchiver 当前只新增 capacity planning diagnostic，没有连接 Redis，也没有执行 membership check。
- RedisBloom 不负责 URL canonicalization、topic relevance、host budget、crawl attempt lifecycle 或 content-seen fingerprint。
- Bloom filter 的 false positive 只适合 URL-seen 前置判断，不能替代 canonical digest、content hash、useful text signature 或人工 audit evidence。

## 对本项目的启发

- `scheduler.url_identity.frontier_url_seen_filter_plan()` 现在生成 `redisbloom-rocksdb-inspired-url-seen-filter-plan-v1`，按 `expected_url_count`、`false_positive_rate` 和 `shard_count` 输出 `bits_per_key`、`hash_function_count`、总 bytes/GiB、per-shard sizing 和 RedisBloom reserve command shape。
- `GET /api/frontier/seen-filter-plan?expected_url_count=1000000000&false_positive_rate=0.01&shard_count=1024` 提供 operator-facing sizing evidence。
- `scheduler.url_identity.frontier_url_seen_filter_key()` 和 `GET /api/frontier/seen-filter-key?url=...&shard_count=1024` 现在输出 `redisbloom-rocksdb-inspired-url-seen-filter-key-v1`，把 canonical frontier URL 映射为 `canonical_hash_prefix`、`shard_id` 和 compact `filter_key`，且 `raw_url_persisted=false`。
- `GET /api/frontier/seen-filter-observation-profile?limit=100&false_positive_rate=0.01` 现在输出 `redisbloom-rocksdb-inspired-url-seen-observation-profile-v1`，从 bounded runtime frontier projection 聚合 canonical key count、canonical duplicate URL count、duplicate rate、status counts、false-positive sample budget 和 hashed duplicate clusters；响应不返回 raw URL、canonical key 或 URL query 参数，并用 `top_duplicate_cluster_limit`、`top_duplicate_cluster_count`、`top_duplicate_cluster_truncated` 标明 duplicate cluster top list 的边界。
- limitations 必须保留 `capacity_plan_only`、`diagnostic_key_only`、`not_url_seen_store`、`not_runtime_membership_check`、`false_positive_possible` 和 `not_content_seen_fingerprint`，避免把容量估算或单 URL key evidence 误当成已上线的 URL-seen store。

## 建议优先借鉴

1. 用 false positive rate 和 capacity 明确 URL-seen approximate membership 的成本/召回 tradeoff。
2. 用 shard-level plan 支撑后续分布式部署，而不是默认单个巨大 filter。
3. 删除需求明确时再考虑 Cuckoo filter；默认 URL-seen 先按 append-mostly Bloom filter 设计。
4. URL-seen、content-seen 和 useful-text duplicate 必须保持三层边界。

## 参考资料

- <https://redis.io/docs/latest/commands/bf.reserve/>
- <https://redis.io/docs/latest/commands/cf.reserve/>
