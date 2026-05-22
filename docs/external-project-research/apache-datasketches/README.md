# Apache DataSketches

调研日期：2026-05-20

## 基本信息

- 类型：近似数据概要 / sketch library
- 主线归属：主线 2，frontier / 调度 / 迭代抓取
- 参考项目：Apache DataSketches HLL / CPC sketches；Redis HyperLogLog 作为 operator 熟悉的同类 distinct-counting 参照

## 为什么纳入

十亿级 URL 和千亿次 crawl 下，operator 需要持续估算 frontier、已见 URL、host shard 或 topic slice 的 distinct cardinality。如果每个 shard 都保存 raw URL list 或完整 set 来回答“规模大概是多少”，会直接破坏数据尽量做小的目标。

Apache DataSketches 的 HLL sketch 用固定大小概要给出 cardinality estimate，并支持 union / merge。Redis HyperLogLog 也提供 `PFADD`、`PFCOUNT`、`PFMERGE` 这一类近似 distinct counter。它们适合为 WebArchiver 设计 compact frontier cardinality evidence，但不等价于 URL-seen membership store。

## 对本项目的启发

- 用 `relative_standard_error` 明确估算误差目标，而不是只暴露一个计数。
- 用 HLL `lgK` 和 register count 估算每 shard sketch 的内存边界。
- 用 mergeable sketch candidates 规划 future per-host / per-shard / per-topic distinct URL 估算。
- 明确区分 cardinality estimate 与 duplicate suppression：估算“有多少不同 URL”和判断“这个 URL 是否见过”不是同一个问题。

## WebArchiver 当前落点

`scheduler.url_identity.frontier_cardinality_sketch_plan()` 和 `GET /api/frontier/cardinality-sketch-plan` 输出 `datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1`，按 `expected_url_count`、`relative_standard_error` 和 `shard_count` 给出推荐 `recommended_lg_k`、register count、per-shard bytes、total bytes，以及 Apache DataSketches HLL_4 / HLL_6 / HLL_8 和 Redis HyperLogLog 的配置形状。

该响应是 capacity diagnostic：帮助估算 future compact cardinality evidence 的体积，不创建 runtime counter，不执行 URL membership check，也不保存 raw URL。

`GET /api/frontier/cardinality-observation-profile` 进一步返回 `datasketches-inspired-frontier-cardinality-observation-profile-v1`，从 bounded runtime frontier projection 聚合 projected URL count、observed full-domain / apex-domain / host-queue counts、status counts、topic score bucket counts 和 sketch candidate dimensions。它用于把当前小样本 projection 对齐到 future per-shard HLL counters，但仍不创建 runtime HLL counter、不保存 raw URL，也不替代 URL-seen store。

## 边界

- `capacity_plan_only`
- `not_runtime_counter`
- `not_runtime_hll_counter`
- `approximate_estimate`
- `not_url_seen_store`
- `not_deduplication_decision`
