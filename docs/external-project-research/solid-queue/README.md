# Solid Queue

## 基本信息

- 类型：Rails / Active Job database-backed queue backend
- 主线归属：主线 2
- 官网：<https://github.com/rails/solid_queue>
- Rails Guide：<https://guides.rubyonrails.org/active_job_basics.html>

## 为什么纳入

WebArchiver 当前 `frontier_ready_queue` 已经是 Postgres-first hot queue：单行 claim 和 claim-next candidate scan 使用 `FOR UPDATE SKIP LOCKED`，worker/shard lease 与 per-attempt lease 分层，但 `claim_next_frontier_ready_queue_item()` 仍是 bounded scan + locked candidate helper。Solid Queue 是 Rails 8 默认的 Database-backed Active Job backend，公开把数据库队列、worker/dispatcher/scheduler、delayed/recurring job、concurrency control、queue order priority 和 `FOR UPDATE SKIP LOCKED` 放在同一设计面里，适合作为“先用数据库队列做实，再用观测数据决定是否拆到更专用 queue/runtime”的参照。

## 可借鉴点

- Solid Queue 明确支持 delayed jobs、concurrency controls、recurring jobs、pausing queues、job numeric priority、queue order priority 和 bulk enqueue。WebArchiver ready queue 后续也应把“等待到期”“worker ownership”“manual pause/suppression”“topic priority”“queue scope order”拆成可观测字段，而不是只看一条 priority score。
- Solid Queue 在可用时使用 `FOR UPDATE SKIP LOCKED`，避免多 worker polling job 时阻塞等待 row lock。WebArchiver 已在 claim row lock 使用同一 primitive，但仍需保留 `not_single_sql_dequeue_update`，因为 stale-row recheck、host budget、worker lease 和 attempt creation 仍在 application transaction 中完成。
- Solid Queue 推荐高性能场景使用支持 `FOR UPDATE SKIP LOCKED` 的 MySQL 8+ / PostgreSQL 9.5+，同时提醒深队列下 ready executions 表过大可能拖慢 polling query。WebArchiver 的 `frontier_ready_queue` 面向十亿级 URL，更需要 hot table 小型化、bounded diagnostic 和 stale-row cleanup，而不是无限堆积 ready rows。
- queue order priority 与 numeric job priority 是不同控制面。WebArchiver 当前已有 `single_shard_hot_key_order` 与 `global_ready_bucket_topic_order`，本轮的 claim pressure profile 继续沿用同一 order，专门观测前缀 candidate 中 stale / blocked / claimable 的比例。
- Solid Queue 可使用独立 queue database，也可与应用库同库但要谨慎处理 transaction coupling。WebArchiver 目前把 frontier state、ready queue、lease 和 attempt 放在同一数据库事务中，这有利于 lineage，但后续若把 queue 拆库，就必须显式补足 result commit 和 enqueue-after-commit 边界。

## 与 WebArchiver 的差异

- Solid Queue 是通用 background job backend；WebArchiver ready row 不是 opaque job body，必须绑定 URL identity、topic frontier state、host budget、robots/domain policy、crawl job、worker lease、capture/replay evidence 和 learning feedback。
- Solid Queue job 完成后可进入 finished / failed lifecycle；WebArchiver 成功后常常要转为 revisit，失败后转 retry，trial blocked 还要保留能力/配额 evidence。
- Solid Queue 的 queue priority 面向 Rails job queue order；WebArchiver 的 claim order 同时考虑 ready bucket、topic score bucket、branch yield、ready time、priority desc、shard 和 URL id。
- Solid Queue 是 Ruby/Rails runtime；WebArchiver 不应为了 frontier 主路径引入 Rails 依赖，只借鉴 database queue shape 和 pressure observability。

## 本轮落地

- 新增 `GET /api/frontier/ready-queue/claim-pressure-profile` / `FrontierRunner.frontier_ready_queue_claim_pressure_profile()`，返回 `solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1`。
- 该 profile 按当前 claim order 只读采样 `frontier_ready_queue` 前缀，重新读取当前 URL/domain/frontier state，并检查 worker lease、host budget policy/capacity，将 candidate 分类为 `claimable`、`blocked` 或 `stale`。
- 响应包含 `claimability_counts`、`reason_counts`、bounded `candidate_profiles` 和 `single_row_dequeue_readiness.profile=solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1`，并暴露 `would_single_row_dequeue_stall_on_top_candidate` 与 `bounded_scan_required_to_find_first_claimable`，用于判断如果把 claim-next 改成单行 dequeue，是否会被 top stale / blocked candidate 卡住。
- limitations 明确 `read_only_pressure_profile`、`not_live_claim`、`not_row_lock`、`not_queue_mutation`、`not_single_sql_dequeue_update` 和 `raw_urls_not_returned`，因此它不是 claim、reconcile、worker lease 或单 SQL dequeue 实现。

## 后续建议

1. 用 claim pressure profile 观察 `would_single_row_dequeue_stall_on_top_candidate` 和 `bounded_scan_required_to_find_first_claimable`，当 top candidate 长期可 claim 时再推进 pgmq / Graphile / Solid Queue 式单 row dequeue。
2. 把 pressure profile 的原因分布接入低基数 health/metrics：`url-missing-or-deleted`、`frontier-next-eligible-at`、`host-budget-capacity` 等可以指导 reconcile、host pacing 或 sync policy。
3. 若深队列 polling 变慢，优先缩小 hot table 和 cleanup/reconcile stale rows，再评估 partitioning、dedicated queue DB 或专用 frontier service。

## 参考资料

- <https://github.com/rails/solid_queue>
- <https://guides.rubyonrails.org/active_job_basics.html>
