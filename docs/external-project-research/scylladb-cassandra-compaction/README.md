# ScyllaDB / Apache Cassandra Compaction

调研日期：2026-05-21

## 参考项目

- ScyllaDB compaction strategies and CQL compaction options.
- Apache Cassandra Time Window Compaction Strategy (TWCS) documentation.

## 可借鉴点

- ScyllaDB 和 Cassandra 都把 compaction strategy 作为写入密集型宽表的核心设计参数，而不是只靠后台 vacuum / delete job 事后补救。
- TimeWindowCompactionStrategy 面向 time-series 和 TTL workload：同一时间窗口内的数据合并到少量 SSTable，窗口过期后可以更可靠地整窗回收。
- 官方文档都强调 TTL workload 应尽量使用单一 TTL / default TTL，避免不同 TTL 或显式 delete / overwrite 把新旧数据混进同一 SSTable，导致过期数据不能整窗丢弃。
- 这对 WebArchiver 的 crawl attempt hot rows 很直接：千亿级 attempt 不应依赖逐行删除热表；应该按 attempt day / shard 分区，近期热行使用固定 TTL 与 time-window compaction 思路，长期证据转向列式冷导出。

## 已落实到 WebArchiver

- `frontier_attempt_retention_plan()` 和 `GET /api/frontier/attempt-retention-plan` 仍返回 `parquet-iceberg-inspired-frontier-attempt-retention-plan-v1`，说明 hot rows + cold columnar exports 的总体分层。
- plan 新增 `hot_attempt_compaction.profile=scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1`，把热 attempt 行的存储提示记录为 `time_window_compaction_with_ttl`。
- `hot_attempt_compaction` 暴露 `time_window_days=1`、`ttl_days=<hot_retention_days>`、`estimated_active_time_windows`、`estimated_attempts_per_time_window`、`estimated_attempts_per_time_window_per_shard`、`partition_key=["attempt_day", "shard_id"]` 和 `clustering_columns=["attempted_at", "attempt_id"]`。
- `compaction_goal=drop_expired_time_windows_without_row_by_row_delete`，明确目标是让热 attempt 表按时间窗口过期，而不是让 operator 做逐行 delete。

## 边界

- 这是 capacity / schema policy hint，不会创建 ScyllaDB、Cassandra 或新 PostgreSQL 分区表。
- limitations 包含 `not_runtime_compaction_policy`：当前不会配置真实 TWCS、TTL、partition detach、Timescale compression 或 Postgres retention job。
- 它不改变现有 `frontier_attempts` runtime；只把后续十亿级 URL / 千亿次 crawl attempt 的热表保留策略记录为可审查 contract。
- 冷数据仍由 Parquet / Iceberg-style `cold_columnar_exports` 规划；热表 compaction 和冷导出是分层关系，不是二选一。

## 参考资料

- ScyllaDB compaction strategy overview: https://docs.scylladb.com/manual/stable/architecture/compaction/compaction-strategies.html
- ScyllaDB CQL compaction options: https://docs.scylladb.com/manual/stable/cql/compaction.html
- Apache Cassandra TWCS: https://cassandra.apache.org/doc/stable/cassandra/managing/operating/compaction/twcs.html
- Apache Cassandra compaction overview: https://cassandra.apache.org/doc/stable/cassandra/managing/operating/compaction/overview.html
