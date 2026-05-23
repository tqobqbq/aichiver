# RQ

## 基本信息

- 类型：Python Redis-backed background job queue
- 主线归属：主线 3，辅助 generated crawler automation request failed-registry / retry requeue boundary
- 官网：<https://python-rq.org/>
- 文档：<https://python-rq.org/docs/job_registries/>

## 为什么纳入

RQ 的 Job Registries 把 started、finished、failed、deferred、scheduled、canceled 这些 job lifecycle views 分开。对 WebArchiver 来说，直接启发不是引入 Redis/RQ，而是把 failed request 当作可观察、可按策略小批量处理的 registry：先按 retry policy 分类，再只把 eligible 的 failed row 放回 pending。

## 可借鉴点

- failed jobs 应有可枚举 registry / view，operator 能按 bounded window 审查和处理。
- requeue 不应等价于 retry all；需要 limit、status filter、lock 和 clear mutation boundary。
- started/failed/finished registry 的概念可以映射为 generated crawler request ledger 的 pending/claimed/completed/failed states，而不是复制 job payload。
- WebArchiver 的 failed retry mutation 必须保留 retry evidence，例如 `claim_count`、failure reason、backoff status 和 policy 参数。

## 与 WebArchiver 的差异

- RQ 使用 Redis queue / registries；WebArchiver 当前使用 Postgres `generated_crawler_automation_requests` ledger。
- RQ worker 会执行 job；WebArchiver 的 retry requeue only primitive 不 claim、不启动 worker、不执行 crawler。
- RQ job args 可以由应用定义；WebArchiver 的 operator response 不返回 `request_json`、raw URL、raw worker identity、script source 或 claim token hash。

## 本轮落地

- 新增 `GeneratedScriptRunService.retry_requeue_ready_generated_crawler_automation_requests()` 和 HTTP `POST /api/generated-scripts/automation-requests/retry-requeue-ready`。
- 响应 profile 为 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1`，source 为 `generated_crawler_automation_requests`。
- 请求体必须包含 `reviewer`，可选 `limit`、`automation_kind`、`max_retry_count`、`initial_backoff_seconds` 和 `max_backoff_seconds`。
- service 对 `request_status=failed` rows 做 bounded failed scan，使用 row lock / `SKIP LOCKED`，并可按 `automation_kind=schedule|sensor|repair` 过滤。
- 每个 failed row 先按 `celery_airflow_argo_retry_backoff_policy` 分类；只有 `retry_status=retry_ready` 的 row 改回 `pending`。
- `retry_waiting`、`retry_exhausted` 和 `manual_review_required` rows 进入 compact `refused_request_profiles`，不 mutation。
- successful batch retry requeue 清空 worker ownership、claim expiry、claim token hash 和 completion metadata，但保留 `claim_count`，并写入 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-metadata-v1`。
- 响应返回 `sampled_failed_request_count`、`retry_requeue_ready_truncated`、`retry_requeued_count`、`skipped_request_count`、`retry_status_counts`、`requeued_requests` 和 `refused_request_profiles`。
- limitations 包含 `bounded_retry_requeue_ready`、`skip_locked_failed_scan`、`failed_request_only`、`retry_ready_only`、`claim_count_preserved`、`not_background_retry_worker`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 新增 `GeneratedScriptRunService.requeue_dead_letter_generated_crawler_automation_requests()` 和 HTTP `POST /api/generated-scripts/automation-requests/dead-letter-requeue`，响应 `rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-v1`。
- 该 endpoint 按 RQ failed registry redrive vocabulary 做 bounded dead-letter requeue：只扫描 `request_status=failed`、可选 `automation_kind` 的小窗口，使用 `skip_locked_failed_scan`，只 redrive 带 dead-letter metadata 的 rows。
- 成功 rows 写入 `rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-metadata-v1`，清空 worker ownership、claim expiry、claim token hash 和 completion metadata，并 `claim_count_reset=true`。
- 响应返回 `sampled_failed_request_count`、`dead_letter_requeue_truncated`、`dead_letter_requeued_count`、`skipped_request_count`、`completion_profile_counts`、`requeued_requests` 和 `skipped_request_profiles`；limitations 包含 `bounded_dead_letter_requeue`、`dead_letter_metadata_required`、`not_background_redrive_task`、`not_bulk_redrive`、`not_request_claim`、`not_crawler_execution` 和 `raw_urls_not_returned`。

## 建议优先借鉴

1. 把 failed request 看成 registry view，所有批处理都必须 bounded。
2. 批量 retry requeue 只处理 policy-ready rows，waiting / exhausted / manual-review rows 只返回 compact refusal。
3. 真正后台 retry worker 之前，先观察 `retry_status_counts`、refused profiles 和 requeued count，避免无界 redrive。

## 参考资料

- <https://python-rq.org/docs/job_registries/>
