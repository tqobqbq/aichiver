# Apache Kafka

## 参考项目

- Apache Kafka: distributed event streaming platform with partitioned topics, retained logs, and compacted topics.
- Kafka log compaction: a retention mode that keeps at least the latest value for each message key, while tombstone records represent deletes.
- Source: https://github.com/apache/kafka/blob/trunk/docs/design/design.md#log-compaction

## 可借鉴点

- Frontier state updates are not the same artifact as crawl attempt history. Attempt history is append-only evidence; mutable frontier state needs a keyed recovery model where the latest value per URL can be rebuilt without replaying every historical update forever.
- Kafka's compacted topic boundary is useful for WebArchiver's billion-URL frontier: key by compact `url_id`, retain a small uncompacted head for recent state changes, and compact older updates into latest state plus tombstones.
- Tombstones need explicit sizing. A retired or deleted frontier URL should be represented as a compact delete marker in a future state stream, not as a raw URL payload.
- Partitioning should use hashed URL identity rather than raw URL strings. This keeps state shards small and avoids leaking raw URL text into the hot mutable-state path.

## 已落实到 WebArchiver

- Added `frontier_state_log_compaction_plan()` and `GET /api/frontier/state-log-compaction-plan`.
- The profile is `kafka-inspired-frontier-state-log-compaction-plan-v1`.
- The model is `keyed_compacted_latest_frontier_state_plus_uncompacted_update_head`: compact latest state snapshot, bounded recent update head, tombstone delete markers, and `url_id_hash` partitioning are sized separately.
- The response exposes `expected_frontier_url_count`, `expected_state_update_count`, `latest_state_snapshot`, `uncompacted_update_head`, `tombstones`, `partitioning`, `compaction_policy`, `raw_url_persisted=false`, and limitations including `not_runtime_log`, `not_exactly_once_guarantee`, and `not_attempt_history_store`.
- Added `FrontierRunner.reconcile_frontier_ready_queue()` and `POST /api/frontier/ready-queue/reconcile`.
- The ready-queue reconciliation profile is `kafka-inspired-frontier-ready-queue-reconciliation-v1`: it treats the latest URL/domain/frontier state as the compacted value, marks stale claimable hot rows with compact `row_key_json.reconciliation` evidence, and returns `mutated_row_count`, `stale_reason_counts`, and `mutated_status_counts` without raw URLs.

## 边界

- This is capacity planning, not a runtime Kafka topic, producer, consumer, or recovery job.
- Ready-queue reconciliation is a bounded Postgres maintenance primitive, not a Kafka log cleaner, full queue compactor, or delete reconciliation job.
- It does not provide exactly-once guarantees, distributed worker ownership, or leases.
- It does not replace append-only `frontier_attempts`, decision audits, or columnar cold exports.
- It does not persist raw URLs in the compact state plan; URL identity is represented by integer ids and hashed partitions.
