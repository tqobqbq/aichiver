# BullMQ

## 基本信息

- 类型：Redis-backed job queue
- 主线归属：主线 2
- 官网：<https://bullmq.io/>
- 文档：<https://docs.bullmq.io/guide/workers/stalled-jobs>

## 为什么纳入

WebArchiver 已经有 ready-row claim marker 和 `reclaim_expired_ready_queue_claims()` 兼容入口，但在迈向 worker 化 frontier 前，需要把“claim 后 worker 丢失、超时、重新收敛”的运行语义说清楚。BullMQ 的 stalled jobs 模型提供了一个直接参照：worker 处理 job 时持有 lock，正常 worker 会持续续租；如果 lock 没有按期续上，job 会被判定为 stalled，并按队列策略重新处理或失败。

## 可借鉴点

- Claim 必须有可过期的 lock / visibility window，不能假设 worker 一定会主动完成。
- Stalled reclaim 需要和正常完成路径共享同一套状态 vocabulary，否则 operator 很难区分成功、失败、被阻塞和 worker 丢失。
- Reclaim 行为必须有明确边界：是否立即 requeue、是否进入 dead-letter / failed 状态、是否有最大 stalled 次数。
- lock renewal 是独立能力；如果当前系统没有后台续租协议，应明确标记 `not_lock_renewal_protocol`，避免把一次性 TTL claim 误认为完整 worker runtime。

## 与 WebArchiver 的差异

- BullMQ 是通用 job queue；WebArchiver 的 frontier 还需要 URL identity、host politeness、topic relevance、robots、archive evidence 和 AI route package 治理。
- BullMQ 可以把 stalled job 重新放回队列；当前 WebArchiver 的 `reclaim_expired_ready_queue_claims()` 会从 ready-row claim marker 找到过期 claim，把 matching selected attempt 标为 `expired`、归还 host in-flight，并且只在存在匹配 `frontier_ready_queue` claimed row 时把该 row 重新设为 `retry`。它仍不是后台 stalled scanner 或完整 max-stalled policy。
- BullMQ 的 stalled/max-stalled 策略是队列运行时行为；WebArchiver 当前只有手动 reclaim endpoint，不是后台 reclaim scheduler。

## 本轮落地

- `reclaim_expired_ready_queue_claims()` 的 expired claim / selected attempt result 增加 `frontier_reclaim_evidence.profile=sqs-bullmq-inspired-stalled-claim-reclaim-v1`。
- 该 evidence 记录 `visibility_timeout_seconds`、`reclaim_limit`、`reclaim_action=expire_claim_and_selected_attempt`、`requeues_url_immediately=false`、`at_least_once_risk=true` 和 limitations。
- 与上一轮 `frontier_claim_update.profile=frontier-claim-update-contract-v1` 配合，worker loss / manual reclaim 路径现在和正常 terminal 路径共享 `scheduler_claim` / `capture_execute` / `frontier_state_update` stage vocabulary。
- 本轮继续补齐：如果 expired claim marker 来自 `frontier_ready_queue` claim，`reclaim_expired_ready_queue_claims()` 会把同 URL、`crawl_status=claimed` 且 claim marker id 匹配的 ready row 改回 `retry`，更新 `ready_at` / `ready_bucket`，并写入 `row_key_json.reclaim.profile=sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1`。
- Generated crawler automation request ledger 新增 claim-only lease primitive：`POST /api/generated-scripts/automation-requests/{request_id}/claim` 写入 worker、claim expiry、claim count 和 token hash evidence。它先不实现 stalled scanner / renewal / completion protocol，并用 `not_worker_heartbeat`、`not_claim_renewal`、`not_completion_protocol` 和 `not_crawler_execution` 固定声明边界。
- Generated crawler automation request ledger 新增 claim-next polling primitive：`POST /api/generated-scripts/automation-requests/claim-next` 返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1`，按 `request_status=pending`、`requested_at`、`id` 做 `bounded_pending_scan` 并 claim 下一条 pending request。limitations 包含 `claim_next_only`、`not_worker_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_cursor_advancement`、`claim_token_returned_once`、`claim_token_hash_only_persisted` 和 `request_json_not_returned`；它借鉴 BullMQ `getNextJob`，但不是 worker processor、lock renewal loop、stalled checker 或 crawler executor。
- Generated crawler automation request ledger 继续新增 token-checked completion primitive：`POST /api/generated-scripts/automation-requests/{request_id}/complete` 只允许 matching worker + matching `claim_token` hash 把 claimed request 变成 `completed` 或 `failed`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1`。limitations 包含 `completion_only`、`claim_token_required`、`claim_token_hash_only_verified`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime` 和 `not_cursor_advancement`；它仍不实现 stalled scanner、lock renewal、dead-letter policy 或 crawler executor。
- Generated crawler automation request ledger 继续补齐 claim renewal primitive：`POST /api/generated-scripts/automation-requests/{request_id}/renew` 只允许 matching worker + matching `claim_token` hash + unexpired claimed row 延长 `claim_expires_at`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1`。limitations 包含 `renewal_only`、`claim_token_required`、`claim_token_hash_only_verified`、`not_worker_heartbeat_loop`、`not_background_claim_renewal`、`not_completion_protocol`、`not_crawler_execution` 和 `not_cursor_advancement`；它借鉴 BullMQ lock renewal / stalled job 边界，但不是后台 lock renewal loop、heartbeat history store 或 worker executor。
- Generated crawler automation request ledger 新增 read-only health profile：`GET /api/generated-scripts/automation-requests/health-profile?limit=20&max_stalled_count=3` 返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1`，用 bounded recent sample 暴露 `claim_pressure`、`stale_claim_count`、`renewable_claim_count`、`max_stalled_risk_count` 和 `dead_lettered_request_count`。limitations 包含 `read_only_health_profile`、`bounded_recent_sample`、`not_reclaim_operation`、`not_request_claim`、`not_worker_heartbeat_loop`、`not_background_reclaim_scheduler` 和 `not_crawler_execution`；它是 stalled pressure 可观察性，不是后台 stalled checker 或 lock renewal loop。
- Generated crawler automation request ledger 新增 read-only failed/dead-letter review：`GET /api/generated-scripts/automation-requests/dead-letter-review?limit=20` 返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1`，只读取 failed rows 并返回 `review_cards`、`failure_reason_counts`、`completion_profile_counts` 和 `dead_lettered_request_count`。limitations 包含 `read_only_dead_letter_review`、`not_retry_operation`、`raw_worker_identity_not_returned`、`claim_token_hash_not_returned` 和 `not_crawler_execution`；它是 BullMQ failed-set / max-stalled operator review surface，不是 `retryJobs`、后台 stalled checker、独立 dead-letter queue 或 worker executor。
- Generated crawler automation request ledger 新增 manual requeue primitive：`POST /api/generated-scripts/automation-requests/{request_id}/requeue` 返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1`，只允许 reviewer 把 failed row 重置为 pending，清空 completion metadata 并 `reset_claim_count=true`。limitations 包含 `manual_requeue_only`、`failed_request_only`、`not_background_redrive_task`、`not_request_claim`、`not_crawler_execution` 和 `not_cursor_advancement`；它借鉴 BullMQ failed job retry，但不是 `retryJobs` 批处理、后台 worker retry loop 或 crawler executor。
- Generated crawler automation request ledger 新增 bounded dead-letter redrive primitive：`GeneratedScriptRunService.requeue_dead_letter_generated_crawler_automation_requests()` 和 `POST /api/generated-scripts/automation-requests/dead-letter-requeue` 返回 `rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-v1`，只把带 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1` 的 failed rows 改回 pending，普通 failed rows 进入 `skipped_request_profiles`。成功 rows 写入 `rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-metadata-v1` 并 `claim_count_reset=true`；响应包含 `sampled_failed_request_count`、`dead_letter_requeue_truncated`、`dead_letter_requeued_count` 和 `skipped_request_profiles`。limitations 包含 `bounded_dead_letter_requeue`、`skip_locked_failed_scan`、`dead_letter_metadata_required`、`failed_request_only`、`not_background_redrive_task`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`；它借鉴 BullMQ failed set redrive，但不是后台 stalled checker、bulk retry all、worker fetch 或 crawler executor。
- Generated crawler automation request ledger 再补齐 stale reclaim + max-stalled primitive：`POST /api/generated-scripts/automation-requests/reclaim-stale` 会把 `request_status=claimed` 且 `claim_expires_at` 过期的 rows 收敛；未达到 `max_stalled_count` 的 row 改回 `request_status=pending`，达到阈值的 row 改为 `request_status=failed` / `completion_status=failed` 并写 compact dead-letter `completion_json` evidence。响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1`，limitations 包含 `bounded_reclaim`、`stale_claim_reclaim_only`、`max_stalled_policy`、`not_background_reclaim_scheduler`、`not_claim_renewal`、`not_worker_heartbeat` 和 `not_crawler_execution`；它是手动 stalled-claim requeue + max-stalled failure policy，不是 BullMQ 式后台 stalled checker、独立 dead-letter queue 或 lock renewal loop。

## 后续建议

1. 真正 worker 化前，先实现 idempotent result commit key，避免 expired worker 后续提交与 retry worker 结果冲突。
2. 如果引入后台 reclaim scheduler，应在 `frontier_reclaim_evidence` 中加入 scheduler run id、扫描窗口、claimed lease age bucket 和 max-stalled policy。
3. 如果未来支持立即 requeue，应把 `requeues_url_immediately` 改为真实策略字段，并记录 dead-letter / max-stalled 边界。

## 参考资料

- <https://docs.bullmq.io/guide/workers/stalled-jobs>
- <https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html>
