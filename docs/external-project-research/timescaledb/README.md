# TimescaleDB (hypertables + continuous aggregates)

## 基本信息

- 类型：time-series Postgres extension
- 主线归属：主线 1（capture 时间序列）+ 主线 2（attempt log / branch yield rolling）
- 官网：<https://github.com/timescale/timescaledb>
- 文档：<https://docs.timescale.com/>

## 为什么纳入

WebArchiver 的 `frontier_attempts`、`capture_search_documents`、`topic_link_observations`、`discovery_observations` 都是 append-heavy、按时间访问、查询窗口集中在最近 N 小时/N 天的表；decision audit 现在嵌入 `frontier_attempts.result_json.frontier_decision_audit`。在 10^11 capture 规模下，这些表需要：

- 时间分区（避免单表 B-tree 退化）
- 老分区压缩（10x-100x 空间节约）
- 老分区可移到便宜存储
- 滚动聚合的物化视图（host 级、topic 级、scorer version 级的 KPI 不能每次都全表扫描）

TimescaleDB 把这四件事打包成 hypertable + retention policy + compression policy + continuous aggregate，对外仍然是普通 Postgres 表，查询不需要改写。

## 可借鉴点

- **Hypertable**：`SELECT create_hypertable('frontier_attempts', 'created_at', chunk_time_interval => INTERVAL '1 day')` 把表自动按 day 分块，每个 chunk 是独立 PG 表，查询时 planner 做 chunk pruning。
- **Compression policy**：`SELECT add_compression_policy('frontier_attempts', INTERVAL '7 days')` 把超过 7 天的 chunk 自动用 columnar compression（gorilla / simple-8b / dictionary）压缩，典型节省 10-20x 空间。压缩后 chunk 仍可读，但不可 UPDATE。
- **Retention policy**：`SELECT add_retention_policy('frontier_attempts', INTERVAL '90 days')` 自动 drop 老 chunk，避免人工 archive job。
- **Continuous aggregate**：`CREATE MATERIALIZED VIEW host_attempt_hourly_v1 WITH (timescaledb.continuous) AS SELECT time_bucket('1 hour', created_at) AS hour, apex_domain_id, count(*) FILTER (...), ...` 自动增量刷新；hour 级 host stats 不再需要按 attempts 表全表 group by。
- **Real-time aggregate**：continuous aggregate 默认 union 最新（未物化的）数据，所以最新 hour 的统计也是准确的。
- **Reorder policy**：把 hot chunk 按 `(apex_domain_id, created_at DESC)` 重排，让最常见的 "本 host 最近 attempts" query 变成顺序读。

## 与 WebArchiver 的差异

- WebArchiver 目前所有 append 表都是普通 Postgres 表，没有时间分区。10^11 attempt 不可能在单表 + 单 B-tree 索引下生存。
- WebArchiver 当前的"compact diagnostic profile"（例如 `frontier_attempt_retention_plan`）只是估算 cold export，没有 hypertable 这种 in-DB 压缩选项；TimescaleDB 让冷分层不需要离开 PG。
- WebArchiver 当前不依赖物化视图；scorecard endpoint 每次都重算最近 attempts 的 metric。continuous aggregate 可以让 scorecard 直接读已物化的 hourly metric，把响应延迟从 O(attempts in window) 降到 O(buckets in window)。
- TimescaleDB 不支持 Citus 风格的水平分片；它是单节点 + chunk-level partitioning。多节点版（TimescaleDB MN）已经 deprecated。所以 TimescaleDB 与 Citus 是 "二选一" 的扩展方向。

## 本轮落地

- 写入 `docs/external-project-research/timescaledb/README.md` 作为后续 attempt log / capture log 长期保留路径的参照基线。
- 不在本轮安装 extension；只在新 append-heavy 表 schema review 时主动评估 `time_bucket()` 是否能解决"老数据 scan 越来越慢"的问题。
- 现有 `frontier_attempt_retention_plan` capacity profile 应该升级为 "TimescaleDB hypertable + 7d compression + 90d retention" 的具体推荐，而不是抽象的 columnar cold export。
- 本轮继续落地：`frontier_attempt_retention_plan()` / `GET /api/frontier/attempt-retention-plan` 已新增 `timescaledb_hot_store.profile=timescaledb-inspired-frontier-attempt-hot-store-plan-v1` 和 `continuous_aggregate_plan.profile=timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1`。前者用 `hypertable_with_compressed_chunks`、`compression_policy.compress_after_days`、`retention_policy.drop_after_days` 和 `reorder_policy.index_hint=["apex_domain_id", "created_at DESC"]` 估算 Postgres-native hot store；后者建议 `host_attempt_hourly_v1`、`topic_label_daily_v1` 和 `scorer_version_daily_kpi_v1`，让 scorecard 后续读 hourly/daily buckets 而不是 attempt rows。limitations 明确 `not_timescaledb_extension_install`、`not_hypertable_migration` 和 `not_continuous_aggregate_creation`。

## 后续建议

1. 在 staging 环境装 TimescaleDB extension，把 `frontier_attempts` 转成 hypertable（`chunk_time_interval => '1 day'`），测试老 chunk 自动压缩后的查询性能。
2. 把 `host_attempt_hourly_v1`、`topic_label_daily_v1`、`scorer_version_daily_kpi_v1` 实现为 continuous aggregate，scorecard endpoint 改读这些视图。
3. 把 `add_retention_policy` 设置为 `frontier_attempts` 90 天、`topic_link_observations` 180 天，把人工 archive 移除。
4. 评估 Citus + TimescaleDB 二选一：Citus 提供水平 sharding，TimescaleDB 提供时间分区 + 压缩。如果优先 sharding，则 TimescaleDB 让步；如果优先压缩 + 时间分区，TimescaleDB 优先，Citus 仅作为远期目标。

## 参考资料

- <https://docs.timescale.com/use-timescale/latest/hypertables/>
- <https://docs.timescale.com/use-timescale/latest/compression/>
- <https://docs.timescale.com/use-timescale/latest/continuous-aggregates/>
