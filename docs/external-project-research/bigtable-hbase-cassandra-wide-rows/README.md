# Bigtable / HBase / Cassandra wide rows

## 参考项目

- Google Cloud Bigtable schema design best practices: row key driven access, row ranges, short row keys, hotspot avoidance, and structured row key segments.
- Apache HBase Reference Guide: lexicographic rowkey ordering and hotspotting risks from poorly designed row keys.
- Apache Cassandra documentation: wide-column storage, partition keys, clustering columns, and query-driven data modeling.

## 可借鉴点

- Bigtable / HBase / Cassandra all force storage layout to be designed around the query. For WebArchiver frontier work, the hot query is not "find any URL by string"; it is "scan the next ready URL for a shard / time bucket / priority band".
- A wide row / sorted row key layout is a good reference for a compact hot frontier queue: keep the primary hot key as shard + ready bucket + next eligible time + priority + URL id, and store only compact state pointers and digests in the hot path.
- Row key / partition key design must avoid hotspot concentration. The frontier ready-row layout should include shard or salt material before time, because a pure timestamp prefix would push many writes into one region / tablet / partition.
- Cassandra clustering columns map well to `ready_row_key`: `partition_key = shard_id, ready_bucket` and `clustering_columns = next_eligible_at_ms, priority_desc, url_id`. Bigtable / HBase would encode the same ordering as a delimited row key.
- Ready bucket width is also a scan-pressure choice. At billion-URL scale, `ready_bucket_seconds` and `shard_count` should be checked for expected rows per bucket per shard before treating a row-key shape as tractable.
- The append-only attempt log should be separate from the hot queue. A trillion attempt records belong in compact attempt-day / shard partitions with retention/export policy, not in the live ready queue row.

## 已落实到 WebArchiver

- Added `frontier_hot_queue_storage_plan()` as a capacity diagnostic, exposed by `GET /api/frontier/hot-queue-storage-plan`.
- The profile is `cassandra-rocksdb-inspired-frontier-hot-queue-storage-plan-v1`.
- The model is `compact_hot_queue_plus_append_only_attempt_log`: one compact hot frontier row estimate for active schedulable URLs, plus a separate append-only attempt log estimate for high-volume crawl evidence.
- The diagnostic exposes `ready_row_key`, `hot_queue.row_shape`, `attempt_log.row_shape`, per-shard sizing, total GiB/TiB estimates, and limitations including `not_runtime_storage_engine` and `not_attempt_retention_policy`.
- Added `frontier_ready_row_key()` as per-item bounded frontier page evidence, exposed with `GET /api/frontier/page?include_ready_key=true&ready_bucket_seconds=300`.
- The profile is `cassandra-rocksdb-inspired-frontier-ready-row-key-v1`; it maps current projection rows to `compact_hot_queue_ready_row` partition/clustering/value shape without creating a durable queue, runtime storage engine, worker lease, or raw URL store.
- Added `frontier_ready_bucket_scan_plan()` and `GET /api/frontier/ready-bucket-scan-plan`.
- The profile is `bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1`; it estimates `expected_rows_per_ready_bucket_per_shard`, `estimated_pages_per_ready_bucket_per_shard`, and scan pressure for future compact ready buckets.
- Added `ix_frontier_ready_queue_topic_claim_ordering` for shard-local claim scans and `ix_frontier_ready_queue_global_topic_claim_ordering` for unsharded `global_ready_bucket_topic_order`.
- Shard-bound workers keep the hot-key shape `shard_id + ready_bucket + topic score + branch yield + ready_at + priority + url_id`; global preview / claim-next moves `shard_id` behind ready bucket, topic score, branch yield, ready time and priority so shard id is only a tie-breaker.

## 边界

- This is capacity planning and schema-shape evidence, not a new runtime storage engine.
- It does not replace `topic_frontier_states`, `frontier_attempts`, ready queue claim markers, or embedded `frontier_attempts.result_json.frontier_decision_audit` evidence.
- It does not store raw URL strings in the hot queue plan; raw URLs remain outside the compact hot key path.
- It is not a durable request queue implementation, worker lease, compaction policy, or attempt retention policy.
- The ready bucket scan plan assumes uniform distribution; it is not a runtime queue scan, hotspot detector, or proof that production traffic will be evenly distributed.
