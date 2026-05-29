# Amazon SQS

## 基本信息

- 类型：managed message queue
- 主线归属：主线 2
- 官网：<https://aws.amazon.com/sqs/>
- 文档：<https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html>

## 为什么纳入

WebArchiver 的 frontier ready queue 正在从 projection diagnostic 走向 runtime claim path。SQS 的 visibility timeout 是最直接的参照：consumer 收到消息后，消息仍在队列中，但在可见性窗口内对其他 consumer 暂时不可见；如果 consumer 没有在窗口内完成并删除消息，消息会重新变得可见，可以被再次领取。

## 可借鉴点

- Claim 不等于删除。claim 后必须有 visibility / lease timeout，否则 worker crash 会让 ready row 永久卡住。
- 长任务需要 renewal / heartbeat 语义。SQS 用 `ChangeMessageVisibility` 延长或缩短单条消息可见性；WebArchiver 当前对应 `POST /api/frontier/ready-queue/claim-markers/{claim_marker_id}/renew`。
- Visibility timeout 不是 exactly-once。SQS standard queue 仍是 at-least-once delivery；WebArchiver 也必须保留 late worker result / duplicate claim 风险 evidence。
- 多次失败需要 dead-letter / max receive policy。WebArchiver 当前还没有 dead-letter queue 或 max-stalled policy，所以必须在 evidence 中明确标记。

## 与 WebArchiver 的差异

- SQS 是通用消息队列；WebArchiver 的 ready row 还要绑定 URL identity、host budget、topic frontier state、robots、crawl job 和 capture evidence。
- SQS 成功处理后 delete message；WebArchiver 成功抓取后还要更新 `topic_frontier_states` 的 retry/revisit/terminal 状态，并决定 hot queue row 是删除、延后还是重新 materialize。
- SQS visibility 是服务端队列语义；WebArchiver 当前只有数据库 row + manual stale-lease reclaim，不是分布式 queue service。

## 本轮落地

- `reclaim_expired_ready_queue_claims()` 现在从 `frontier_ready_queue.row_key_json.claim.claim_expires_at` 找到 stale claim marker，同步过期 matching selected `frontier_attempts`，再 requeue 同 URL、`crawl_status=claimed` 且 `row_key_json.claim.claim_marker_id` 匹配的 ready row。
- 匹配 row 会被改回 `crawl_status=retry`，`ready_at` / `ready_bucket` 更新到 reclaim 时间，使它重新进入 `claim-preview` / `claim-next` 的 ready scan。
- row 的 `row_key_json.claim` 会标记 `status=expired`、`expired_at` 和 `requeued_at`；`row_key_json.reclaim.profile=sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1` 记录当前仍不是后台 reclaim scheduler、dead-letter queue 或 exactly-once commit。单行 claim 和 claim-next 候选扫描已使用 `SKIP LOCKED`，claim-next 已用 locked candidate helper 避免 public re-query，但仍不是单 SQL visibility-timeout dequeue。
- Generated crawler automation request ledger 也开始采用同一 visibility 思路：`POST /api/generated-scripts/automation-requests/{request_id}/claim` 只把 pending request 变成 claimed，写入 `claim_expires_at` 和 token hash evidence。该 endpoint 返回 `temporal-sqs-inspired-generated-crawler-automation-request-claim-v1`，但 limitations 明确 `claim_only`、`not_worker_heartbeat`、`not_claim_renewal`、`not_completion_protocol` 和 `not_crawler_execution`，因此只是可见性 claim，不是完整 worker queue runtime。
- 同一 ledger 新增 `POST /api/generated-scripts/automation-requests/claim-next`，返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1`，按 `request_status=pending`、`requested_at`、`id` 做 `bounded_pending_scan` 并 claim 下一条 pending request。limitations 包含 `claim_next_only`、`not_worker_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_cursor_advancement`、`claim_token_returned_once`、`claim_token_hash_only_persisted` 和 `request_json_not_returned`；它对应 SQS `ReceiveMessage` + visibility timeout 的最小 worker polling primitive，不是 crawler executor、DeleteMessage、redrive task 或 cursor advancement。
- 同一 ledger 新增 `POST /api/generated-scripts/automation-requests/{request_id}/complete`，借鉴 SQS DeleteMessage receipt handle 边界，用 `claim_token` 验证 ownership 后把 claimed request settle 为 `completed` 或 `failed`。响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1`，completion limitations 明确 `completion_only`、`claim_token_required`、`claim_token_hash_only_verified`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime` 和 `not_cursor_advancement`；它不是 crawler executor、renewal loop、dead-letter policy 或 schedule cursor advancement。
- 同一 ledger 继续新增 `POST /api/generated-scripts/automation-requests/{request_id}/renew`，借鉴 SQS `ChangeMessageVisibility` 的显式 visibility timeout extension，用 matching worker + matching `claim_token` hash 延长未过期 claimed row 的 `claim_expires_at`。响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1`，返回 `renewal_only`、`renewed_at`、`visibility_timeout_seconds` 和 hash prefix evidence；limitations 明确 `not_worker_heartbeat_loop`、`not_background_claim_renewal`、`not_completion_protocol`、`not_crawler_execution` 和 `not_cursor_advancement`。
- 同一 ledger 新增 `GET /api/generated-scripts/automation-requests/health-profile?limit=20&max_stalled_count=3`，返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1`，用 bounded recent sample 暴露 `claim_pressure`、`stale_claim_count`、`renewable_claim_count`、`max_stalled_risk_count` 和 `dead_lettered_request_count`。limitations 包含 `read_only_health_profile`、`bounded_recent_sample`、`not_reclaim_operation`、`not_request_claim`、`not_background_reclaim_scheduler` 和 `not_crawler_execution`；它对应 SQS queue pressure visibility，不是 ReceiveMessage / ChangeMessageVisibility / redrive mutation。
- 同一 ledger 新增 `GET /api/generated-scripts/automation-requests/dead-letter-review?limit=20`，返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1`。它只读 failed rows，返回 `review_cards`、`failure_reason_counts`、`completion_profile_counts` 和 `dead_lettered_request_count`；limitations 包含 `read_only_dead_letter_review`、`not_retry_operation`、`raw_worker_identity_not_returned`、`claim_token_hash_not_returned` 和 `not_crawler_execution`。它对应 SQS dead-letter queue / redrive policy 的人工 review 面，不是 redrive API、ReceiveMessage、DeleteMessage 或后台 worker queue runtime。
- 同一 ledger 新增 `POST /api/generated-scripts/automation-requests/{request_id}/requeue`，返回 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1`。它只允许 failed row 被 reviewer 手动重置为 pending，并清空 claim token hash / completion metadata、`reset_claim_count=true`；limitations 包含 `manual_requeue_only`、`failed_request_only`、`not_background_redrive_task`、`not_request_claim`、`not_crawler_execution` 和 `not_cursor_advancement`。它对应 SQS DLQ redrive 的最小人工入口，不是 bulk redrive task、ReceiveMessage、DeleteMessage 或 worker runtime。
- 同一 ledger 继续新增 `POST /api/generated-scripts/automation-requests/reclaim-stale`，把 `request_status=claimed` 且 `claim_expires_at` 过期的 rows 手动收敛。响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1`，暴露 `reclaim_limit`、`max_stalled_count`、`reclaimed_request_count`、`dead_lettered_request_count`、`expired_claim_count` 和 limitations `bounded_reclaim`、`stale_claim_reclaim_only`、`max_stalled_policy`、`not_background_reclaim_scheduler`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`；它是 SQS visibility timeout expiry + `maxReceiveCount` 的最小应用内对应，不是后台 worker queue runtime 或独立 dead-letter queue。

## 后续建议

1. 真正 worker 化时，result commit 必须校验 lease token / attempt id，避免 stale worker 在 row requeued 后提交过期结果。
3. 如果 claim-next 变成多 worker 主路径，需要把当前 row lock / `SKIP LOCKED` 候选扫描和 locked candidate helper 收敛成单 SQL claim + visibility timeout update，或 CAS update。

## 参考资料

- <https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html>
