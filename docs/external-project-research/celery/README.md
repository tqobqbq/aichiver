# Celery

## 基本信息

- 类型：Python distributed task queue / worker runtime
- 主线归属：主线 3，辅助 generated crawler automation request retry / worker 边界
- 官网：<https://docs.celeryq.dev/>
- 文档：<https://docs.celeryq.dev/en/stable/userguide/tasks.html>

## 为什么纳入

Celery 的 task 文档把 worker ack、redelivery、idempotent task、manual retry、`autoretry_for`、`max_retries`、`retry_backoff` 和 `retry_jitter` 放在同一套 worker contract 中。WebArchiver 当前不引入 Celery broker / worker，但 generated crawler automation request ledger 已经有 claim、heartbeat、completion、manual requeue 和 retry-backoff profile；下一步需要一个比 broad manual requeue 更窄的 mutation：只有 policy 判断为 retry-ready 的 failed request 才能重新入 pending，并且不能把 retry count 清零。

## 可借鉴点

- worker task 应假设 at-least-once / redelivery 风险，业务提交必须可幂等。
- retry policy 应显式包含 max retries、backoff 和 jitter / delay 边界，不能隐藏在 worker 代码里。
- 自动 retry 应限制在 transient failure；schema、validation、quality 和 max-stalled 这类失败应先人工 review。
- retry mutation 应保留 attempt / claim count evidence，避免无限重试。

## 与 WebArchiver 的差异

- Celery 是 broker + worker runtime；WebArchiver 这里只在 Postgres request ledger 上做 policy-checked row mutation。
- Celery worker 会执行 task；WebArchiver 的 retry requeue 只把 eligible failed row 变回 pending，不 claim、不启动 worker、不执行 crawler。
- WebArchiver 不返回 task args、request payload、raw URL、worker identity、script source 或 token hash。

## 本轮落地

- 新增 `GeneratedScriptRunService.retry_requeue_failed_generated_crawler_automation_request()` 和 HTTP `POST /api/generated-scripts/automation-requests/{request_id}/retry-requeue`。
- 响应 profile 为 `celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-v1`，source 为 `generated_crawler_automation_requests`。
- 请求体必须包含 `reviewer`，可选 `max_retry_count`、`initial_backoff_seconds` 和 `max_backoff_seconds`。
- service 对目标 row 使用 row lock，只允许 `request_status=failed` 且 retry-backoff classification 为 `retry_ready` 的 row 变回 `pending`。
- `retry_policy.reference_model=celery_airflow_argo_retry_backoff_policy`，从 `generated_crawler_automation_requests.completion_json`、`completed_at` 和 `claim_count` 计算 retry status。
- successful retry requeue 清空 worker ownership、claim expiry、claim token hash、completion metadata，但 `claim_count_preserved`，响应返回 `preserved_claim_count`，且 `reset_claim_count=false`，让下一次 claim 继续累加 retry attempts。
- `retry_waiting`、`retry_exhausted` 和 `manual_review_required` rows 返回 `retry_requeue_result=not_retry_ready`，不 commit、不 mutation。
- limitations 包含 `policy_checked_retry_requeue_only`、`failed_request_only`、`retry_ready_only`、`claim_count_preserved`、`not_background_retry_worker`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。

## 本轮继续落地

- 新增 `GeneratedScriptRunService.retry_requeue_ready_generated_crawler_automation_requests()` 和 HTTP `POST /api/generated-scripts/automation-requests/retry-requeue-ready`，把 single-row retry gate 扩展为 bounded failed-registry mutation。
- 响应 profile 为 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1`，仍使用 `celery_airflow_argo_retry_backoff_policy` 判断 retry readiness。
- 请求体必须包含 `reviewer`，可选 `limit`、`automation_kind`、`max_retry_count`、`initial_backoff_seconds` 和 `max_backoff_seconds`。
- service 使用 `SKIP LOCKED` 做 bounded failed scan，只把 `retry_ready` rows 改回 pending；`retry_waiting`、`retry_exhausted` 和 `manual_review_required` rows 进入 compact `refused_request_profiles`。
- successful rows 写入 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-metadata-v1`，保留 `claim_count`，返回 `retry_requeued_count`、`skipped_request_count`、`sampled_failed_request_count` 和 `retry_requeue_ready_truncated`。
- limitations 包含 `bounded_retry_requeue_ready`、`skip_locked_failed_scan`、`retry_ready_only`、`claim_count_preserved`、`not_background_retry_worker`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。

## 建议优先借鉴

1. Retry mutation 保留 attempt evidence，不重置计数。
2. 自动/半自动 retry 只处理 transient failure。
3. Worker runtime 之前先把 policy-checked queue mutation 做成可审查原语。

## 参考资料

- <https://docs.celeryq.dev/en/stable/userguide/tasks.html>
