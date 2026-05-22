# Xor / Binary Fuse / Ribbon Static Filters

## 基本信息

- 类型：static approximate membership filters
- 主线归属：主线 2
- 代表资料：
  - RocksDB Ribbon filter blog：<https://rocksdb.org/blog/2021/12/29/ribbon-filter.html>
  - RocksDB Bloom filter Wiki：<https://github.com/facebook/rocksdb/wiki/RocksDB-Bloom-Filter>
  - Xor filters paper：<https://arxiv.org/abs/1912.08258>
  - Binary fuse filters paper：<https://arxiv.org/abs/2201.01174>

## 为什么纳入

WebArchiver 的 frontier 目标是十亿级 URL 和千亿次抓取。URL-seen 层既需要在线写入，也会累积大量已经稳定的历史 segment。如果所有历史 URL 都放在一个 mutable Bloom filter 或单一 RedisBloom key 中，内存会随历史规模持续增长；但 sealed / checkpointed URL segment 一旦不再追加，就可以使用 static filter 换取更低内存。

Ribbon、Xor 和 Binary fuse filter 都提供了 “static set, approximate membership, no raw key storage in filter” 的设计参考。它们不能替代 authoritative URL digest store，但适合作为 sealed URL-seen segment 的 precheck 层。

## 公开资料里的实现框架细节

- RocksDB Ribbon filter 是 Bloom filter 的 drop-in alternative，面向 SST / partition 这类构建后基本不可变的 key set。
- RocksDB 资料描述 Ribbon 相对 Bloom 节省约 30% filter space，但 construction CPU 更高，构建时临时内存约 230 bits/key。
- Xor filter 是 static approximate membership filter，论文摘要强调比 Bloom / Cuckoo 更小更快，并且空间接近 theoretical lower bound。
- Binary fuse filter 继续优化 Xor filter，论文摘要描述其空间在 storage lower bound 的 13% 内，且 construction 可比 Xor filter 更快。
- 这些 static filter 都不适合对同一个 filter 持续追加 URL；新 URL 应先进入 hot mutable tier，定期 checkpoint/seal 后重建 static segment filter。

## 与 WebArchiver 的相同点

- 都把 membership result 视为 definitely absent / possibly present，而不是确定存在。
- 都需要明确 false positive 可能伤害 recall：一个未见 URL 可能被判为 seen。
- 都适合和 compact canonical digest 配合，避免在 filter key 或诊断 profile 中复制 raw URL。

## 与 WebArchiver 的关键差异

- 这些项目/论文提供数据结构，不提供 crawler frontier lifecycle、topic scoring、host politeness、worker lease 或 attempt evidence。
- Static filter 需要 build / seal / publish 生命周期；当前 WebArchiver 本轮只提供 capacity plan，不构建 filter，不写 segment，也不执行 membership check。
- 任何 possibly-present 结果都必须回查 authoritative digest store，不能直接永久丢弃 URL。

## 对本项目的启发

- 新增 `scheduler.url_identity.frontier_tiered_seen_filter_plan()` 和 `GET /api/frontier/tiered-seen-filter-plan`。
- profile 为 `ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1`，建模 hot mutable Bloom + cold sealed static filter tiers。
- 默认以 10 亿 URL、5000 万 hot mutable URLs、1% false positive、1024 shards 和 256 sealed segments 估算：
  - all-mutable Bloom baseline 的 byte count / GiB。
  - hot mutable Bloom tier 的 shard sizing。
  - sealed Ribbon / Xor / Binary fuse candidates 的 per-segment sizing。
  - recommended hot Bloom + sealed Ribbon tier 相比 all-mutable Bloom 的 byte saving。
- `dedupe_boundaries` 明确 `authoritative_store_required=true`，false positive 必须先查 authoritative digest store，再决定是否 suppression。
- limitations 包含 `not_url_seen_store`、`not_runtime_membership_check`、`not_filter_builder`、`not_sealed_segment_writer`、`false_positive_possible`、`static_filters_require_rebuild_for_new_keys` 和 `raw_urls_not_returned`。

## 建议优先借鉴

1. Online frontier ingest 只写 hot mutable URL-seen tier，避免 sealed segment 重写。
2. Checkpoint 后把历史 URL digest segment build 成 static Ribbon / Binary fuse filter。
3. URL suppression 前必须查 authoritative digest store，Bloom/Ribbon/Xor 只做 precheck。
4. Filter profile 只暴露容量、segment、hash prefix 和 false-positive budget，不返回 raw URL 或 canonical key。

## 参考资料

- <https://rocksdb.org/blog/2021/12/29/ribbon-filter.html>
- <https://github.com/facebook/rocksdb/wiki/RocksDB-Bloom-Filter>
- <https://arxiv.org/abs/1912.08258>
- <https://arxiv.org/abs/2201.01174>
