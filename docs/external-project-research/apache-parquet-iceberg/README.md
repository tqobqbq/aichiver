# Apache Parquet / Apache Iceberg

## 参考项目

- Apache Parquet: columnar file format for efficient storage and retrieval.
- Apache Iceberg: table format for large analytic datasets, with partition specs and metadata-driven table evolution.

## 可借鉴点

- Apache Parquet is a better reference for cold attempt evidence than row-store JSON. Trillion-scale frontier attempts should be exportable as columnar records keyed by attempt day, shard, status, duration and compact evidence pointers.
- Apache Iceberg's table metadata and partition spec model is useful for describing long-lived crawl attempt datasets without baking every physical file into the API response.
- The live scheduler should keep only recent `hot_attempt_rows`; older attempt evidence should be represented as `cold_columnar_exports` with compact columns and bounded audit sampling.
- Columnar export is not a substitute for the live queue. It supports scorecard backfills, offline learning, and audit analytics after hot rows age out.

## 已落实到 WebArchiver

- Added `frontier_attempt_retention_plan()` and `GET /api/frontier/attempt-retention-plan`.
- The profile is `parquet-iceberg-inspired-frontier-attempt-retention-plan-v1`.
- The model is `hot_attempt_rows_plus_columnar_cold_exports`: recent attempts stay in compact hot rows, while long-horizon evidence is sized as Parquet / Iceberg-style columnar exports.
- The response exposes `retention_horizon_days`, `hot_retention_days`, `daily_attempt_count`, `hot_attempt_rows`, `cold_columnar_exports.partition_spec`, `audit_sampling`, and limitations including `not_runtime_export_job` and `not_lossless_raw_audit_store`.

## 边界

- This is capacity planning, not a runtime export job.
- It does not enforce retention, legal hold, deletion, or compaction.
- It does not promise lossless raw decision snapshots; audit sampling is explicit and bounded.
- It does not replace `frontier_attempts` while attempts are hot, and it does not become the live frontier queue.
