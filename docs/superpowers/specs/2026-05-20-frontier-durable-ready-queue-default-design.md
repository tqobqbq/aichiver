# Frontier Durable Ready Queue Default Design

Date: 2026-05-20

## Context

WebArchiver has three product lines that must stay connected:

- Wayback-like preservation and replay.
- Search-engine-like topic frontier scheduling and learning.
- AI-generated site-specific crawlers that save useful information instead of repeated page chrome.

The current code already contains the right frontier primitives: `topic_frontier_states`, `frontier_attempts`, `frontier_leases`, `host_budget_states`, `frontier_ready_queue`, stale lease reclaim, and opt-in ready-queue execution. The remaining scale problem is that the default `FrontierRunner.run_next()` path still performs a bounded projection over URL/frontier state rows and selects from memory. At 10^9 URLs and 10^11 crawl attempts, that bounded projection must not be the live scheduler claim source.

## External Project Mapping

The first implementation round follows the patterns already documented in `docs/external-project-research/`:

- Crawlee, Frontera, Nutch, and StormCrawler: separate URL identity, queue/frontier state, attempt log, and worker feedback.
- pgmq, SQS, BullMQ, and Temporal: claim work with visibility/lease semantics, return stale claims to the queue, and accept at-least-once execution as the explicit baseline.
- Bigtable/HBase/Cassandra and RocksDB: keep the hot ready row compact and query-shaped: `shard_id`, `ready_bucket`, `ready_at`, `priority_desc`, and `url_id`.
- Kafka/Flink: keep compact latest state separate from append-only attempt history and recovery evidence.

This round deliberately does not introduce Kafka, Citus, TimescaleDB, RedisBloom, or a separate queue service. The simplest aligned step is to make the existing Postgres-backed hot queue the default runtime path.

## Design

`FrontierRunner.run_next()` becomes a durable-ready-queue-first orchestration method:

1. Try `run_next_from_frontier_ready_queue(db, crawl_job_id=...)` without a specific row id. This claims the first ready row through `claim_next_frontier_ready_queue_item()`, executes it, updates the same lease/attempt/frontier/host-budget facts, and advances the ready row.
2. If a ready row is claimed and executed, return that ready-queue result. The result includes `default_run_next_source="frontier_ready_queue"` and no longer advertises `not_default_run_next_path`.
3. If the ready queue has no claimable rows, use the existing bounded projection path as a compatibility fallback. Before falling back, run a bounded `sync_frontier_ready_queue()` so newly eligible projected rows are materialized for future calls. The fallback result includes evidence that it used `runtime_projection_fallback`.
4. Keep `project_frontier()` and `sync_frontier_ready_queue()` as backfill, diagnostics, and compatibility tools. They are no longer the preferred live scheduler source.

The ready-queue execution bridge remains intentionally synchronous in this round. It is a safer stepping stone than adding a full worker daemon because it reuses existing attempt, lease, host-budget, and learning-event logic while changing the default claim source.

## Data Flow

Discovery and scoring continue to update `topic_frontier_states`. A bounded sync materializes eligible states into `frontier_ready_queue`. Default `run_next()` then reads ready queue rows in hot-key order, claims with `FOR UPDATE SKIP LOCKED`, creates `frontier_leases` and `frontier_attempts`, executes the script, and writes terminal evidence back to the attempt, lease, host budget, frontier state, and ready row.

When no ready row is available, the old projection path can still select and execute a URL so existing operators and tests keep working. That fallback is explicitly marked as a compatibility path and should shrink over later rounds.

## Error Handling

The existing ready-queue bridge behavior is retained:

- Script exceptions mark the attempt and lease failed, release host budget, move the ready row back to retry, and re-raise.
- Trial quota blocked results mark the ready row blocked to avoid immediate repeated claims.
- Trial captures finish the attempt and lease but do not count as formal frontier success.
- Stale lease reclaim can return a claimed ready row to retry.

The only new behavior is default-path evidence: successful ready-queue execution returned by `run_next()` should state that the default source is `frontier_ready_queue`; fallback projection results should state `runtime_projection_fallback`.

## Testing

Tests must prove behavior, not just implementation shape:

- `run_next()` uses `run_next_from_frontier_ready_queue()` first and returns its result without calling the projection selector.
- If the ready queue has no claimable row, `run_next()` syncs a bounded projection and falls back to the existing projection path.
- Ready-queue run-next payloads no longer include `not_default_run_next_path`; they include `default_run_next_source`.
- Existing opt-in ready-queue tests keep passing.
- Existing projection-run-next tests keep passing through fallback behavior.

## Scope Boundaries

This design does not implement:

- A daemon worker loop.
- Exactly-once result commit.
- Queue partitioning or retention enforcement.
- Dead-letter queues.
- Citus/Timescale/Kafka/OpenSearch deployment.
- A full global WARC/CDX index.
- AI generated crawler runtime changes.

Those remain later iterations. This round moves the main scheduler path toward the requested billion-URL architecture without replacing the current system wholesale.

## Self-Review

- Placeholder scan: no placeholders remain.
- Consistency check: ready queue is the default execution source; projection is a sync/fallback source.
- Scope check: one implementation plan can cover this change because it modifies one frontier execution boundary plus docs/tests.
- Ambiguity check: fallback is explicitly preserved, and success criteria are evidence-based.
