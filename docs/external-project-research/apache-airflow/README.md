# Apache Airflow

## 基本信息

- 类型：workflow orchestration / task scheduling
- 主线归属：主线 3，辅助主线 2 的 worker retry vocabulary
- 官网：<https://airflow.apache.org/>
- 文档：<https://airflow.apache.org/docs/apache-airflow/stable/>

## 为什么纳入

WebArchiver 的 generated crawler automation request ledger 已有 request、claim、heartbeat、renewal、completion、stale reclaim、dead-letter review 和 repair advisory，但在真正做自动 retry / backoff / redrive 前，需要先给 operator 一个只读 retry readiness 面：哪些 failed request 已经可重试，哪些仍在 backoff，哪些已超过尝试次数，哪些必须人工 review。

Airflow 的启发不在于引入 DAG runtime，而在于两个边界：

- deferrable operators 把“等待外部条件”与占用 worker slot 分开，提醒 WebArchiver 不应让等待 backoff 的 generated crawler request 被 worker 长期占住。
- task retry 参数提供 `retries`、retry delay、exponential backoff 和 max retry delay 这些稳定词汇，适合作为 operator profile 的 retry policy 字段。

## 可借鉴点

- 等待期应表达为可观察状态，而不是 worker 执行状态。
- retry policy 应显式暴露 max attempts、initial delay、max delay 和 backoff model。
- schema / validation / quality failure 不应盲目自动 retry，应优先进入人工或 spec repair review。
- retry readiness profile 应从 compact completion evidence 派生，不返回 raw task payload、worker identity 或 token。

## 与 WebArchiver 的差异

- Airflow 是 DAG scheduler；WebArchiver 这里只是 generated crawler automation request ledger 的只读 profile。
- Airflow 的 deferral / retry 由 scheduler 和 executor 管理；WebArchiver 当前不启动 scheduler daemon、不创建 worker runtime、不执行 retry。
- WebArchiver 的 profile 只读读取 `generated_crawler_automation_requests` failed rows，不创建 Airflow DAG、task instance、triggerer 或 operator。

## 本轮落地

- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_retry_backoff_profile()` 和 HTTP `GET /api/generated-scripts/automation-requests/retry-backoff-profile?limit=20&max_retry_count=3&initial_backoff_seconds=300&max_backoff_seconds=3600`。
- profile 为 `airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1`，source 为 `generated_crawler_automation_requests`。
- `retry_policy.reference_model=airflow_retry_exponential_backoff_and_argo_retry_strategy`，字段包含 `max_retry_count`、`initial_backoff_seconds`、`max_backoff_seconds` 和 `computed_from_fields`。
- service 只读取 `request_status=failed` 的 bounded failed sample，可选 `automation_kind=schedule|sensor|repair` 先过滤 worker queue kind。
- 输出 `retry_status_counts`、`retry_ready_count`、`retry_waiting_count`、`retry_exhausted_count`、`manual_review_required_count`、`backoff_bucket_counts` 和 bounded `retry_candidate_profiles`。
- `retry_candidate_profiles` 只保留 compact request/run/script ids、automation metadata、failure reason、claim count、backoff seconds、retry ready time、retry status 和 retry action；不返回 `request_json`、raw URL、raw worker identity、raw script source 或 claim token hash。
- limitations 包含 `read_only_retry_backoff_profile`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_airflow_dag`、`not_argo_workflow`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。

## 建议优先借鉴

1. 把 wait / backoff 状态从 worker execution 中分离出来。
2. 用 retry count、initial delay、max delay 和 exponential backoff 描述 retry policy。
3. 对 validation / quality 类失败默认要求 review，而不是直接自动 retry。

## 参考资料

- <https://airflow.apache.org/docs/apache-airflow/stable/authoring-and-scheduling/deferring.html>
- <https://airflow.apache.org/docs/apache-airflow/stable/authoring-and-scheduling/dynamic-task-mapping.html>
