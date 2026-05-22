# RocksDB Bloom Filter

## 基本信息

- 类型：LSM storage engine Bloom filter mechanism
- 主线归属：主线 2
- 官方 Wiki：<https://github.com/facebook/rocksdb/wiki/RocksDB-Bloom-Filter>
- 相关配置：`NewBloomFilterPolicy(bits_per_key)`

## 为什么纳入

WebArchiver 后续如果把 URL-seen、host-locality key 或 duplicate digest 放入 disk-backed store，就需要一个能减少无效 point lookup / prefix lookup 的存储层设计。RocksDB Bloom filter 文档提供了 LSM/SST 级 membership precheck 的边界：filter 能快速判断 key definitely absent 或 possibly present，但不能替代真实 key/value store。

## 公开资料里的实现框架细节

- RocksDB 在配置 filter policy 后，会让新建 SST 文件携带 Bloom filter，用于判断 SST 可能包含某个 key。
- Bloom filter 是 bit array；多个 hash functions 把 key 映射到多个 bit。
- 查询时如果任一 bit 未设置，key definitely does not exist；如果都设置，只能说明 key may exist。
- RocksDB 文档把 `bits_per_key` 作为主要配置参数，并用 `NewBloomFilterPolicy(bits_per_key)` 展示配置形状。
- Basic Operations 示例使用 10 bits per key；这与 1% false positive 约 9.585 bits per item 的容量估算接近。

## 与 WebArchiver 的相同点

- 都需要把大规模 URL identity 放在 disk-backed / shard-friendly 路径上。
- 都需要把 Bloom filter 作为 lookup acceleration，而不是唯一事实来源。
- Mercator-style host locality key 可以和 RocksDB prefix/SST locality 思路配合，减少跨 host 随机读压力。

## 与 WebArchiver 的关键差异

- RocksDB 是 storage engine；WebArchiver 当前没有引入 RocksDB runtime，也没有新增 URL-seen SST。
- RocksDB Bloom filter 是 SST/prefix lookup 加速；它不处理 crawler politeness、topic scoring、worker assignment 或 replay evidence。
- `frontier_url_seen_filter_plan()` 只输出 capacity plan，不创建 RocksDB column family、不执行 compaction、不提供 membership API。

## 对本项目的启发

- `frontier_url_seen_filter_plan()` 的 `storage_candidates` 包含 RocksDB Bloom filter 配置形状：`NewBloomFilterPolicy(bits_per_key)`。
- 该 plan 用 `bits_per_key` 把 RedisBloom / RocksDB 两类实现映射到同一个 operator-facing capacity surface。
- `frontier_url_seen_filter_key()` 现在补齐单 URL key evidence，输出 `redisbloom-rocksdb-inspired-url-seen-filter-key-v1`、canonical hash prefix、shard id 和 compact filter key，用于检查 future RocksDB/RedisBloom membership key 是否短、稳定且不持久化 raw URL。
- `GET /api/frontier/seen-filter-observation-profile` 会把当前 bounded projection 的 canonical duplicate evidence 压缩成 `redisbloom-rocksdb-inspired-url-seen-observation-profile-v1`，只返回 canonical hash prefix、cluster item count、status counts 和 false-positive budget，不返回 raw URL 或 canonical key；`top_duplicate_clusters` 还带 `top_duplicate_cluster_limit`、`top_duplicate_cluster_count` 和 `top_duplicate_cluster_truncated`，明确这是 bounded top list。
- limitations 包含 `not_runtime_membership_check`，提醒 operator 仍需要真实 URL-seen table/store 作为 authoritative backing store。

## 建议优先借鉴

1. 将 Bloom filter 定位为 disk-backed URL-seen store 的加速层。
2. 把 `bits_per_key`、prefix/locality key 和 shard strategy 一起设计。
3. 保持 URL canonical digest 与可读 URL 分离，避免 SST key 直接使用长 URL 字符串。
4. 不把 SST-level Bloom filter 误当成 content-seen 或 useful-text dedupe。

## 参考资料

- <https://github.com/facebook/rocksdb/wiki/RocksDB-Bloom-Filter>
- <https://github.com/facebook/rocksdb/wiki/basic-operations>
