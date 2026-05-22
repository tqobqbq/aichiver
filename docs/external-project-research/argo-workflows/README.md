# Argo Workflows

## 基本信息

- 类型：Kubernetes-native workflow orchestration
- 主线归属：主线 3，辅助 generated crawler worker retry policy vocabulary
- 官网：<https://argoproj.github.io/workflows/>
- 文档：<https://argo-workflows.readthedocs.io/en/latest/>

## 为什么纳入

Argo Workflows 的 `retryStrategy` 把 retry limit、retry policy、conditional retry expression 和 backoff 配置放在 workflow spec 中。WebArchiver 当前不需要 Argo controller，但 generated crawler automation request ledger 需要同样清晰的 retry/backoff vocabulary，避免把 failed rows 简单等同于“马上重跑”。

## 可借鉴点

- retry policy 要和 workflow / request spec 分开表达，便于 operator 审查。
- `limit` / `retryPolicy` / `backoff` 这类字段应成为可见 contract，而不是隐藏在 worker 代码里。
- retry classification 应区分 retryable runtime failure、仍在 backoff 的失败、超过 retry limit 的失败，以及需要人工 review 的 validation / quality failure。
- read-only profile 可以先提供 retry readiness 和 policy visibility，后续再实现真正的 retry / redrive runtime。

## 与 WebArchiver 的差异

- Argo 是 Kubernetes workflow controller；WebArchiver 当前不创建 Workflow、Template、Pod 或 controller reconciliation loop。
- Argo 的 retry 会真正重新执行 step；WebArchiver 这里只做 failed request 的 bounded retry-backoff profile，不 requeue、不 claim、不执行 crawler。
- WebArchiver 的 profile 不返回 workflow manifest、request payload、raw worker identity、script source 或 token hash。

## 本轮落地

- 新增 `GET /api/generated-scripts/automation-requests/retry-backoff-profile?limit=20&max_retry_count=3&initial_backoff_seconds=300&max_backoff_seconds=3600`，响应 `airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1`。
- `retry_policy.reference_model=airflow_retry_exponential_backoff_and_argo_retry_strategy`，把 Airflow-style exponential backoff 与 Argo `retryStrategy` vocabulary 合并成本项目的 compact policy。
- service `generated_crawler_automation_request_retry_backoff_profile()` 只读扫描 `generated_crawler_automation_requests` 中 `request_status=failed` 的 bounded failed sample，可选 `automation_kind` 先过滤 schedule / sensor / repair queue kind。
- profile 输出 `retry_status_counts`、`failure_reason_counts`、`automation_kind_counts`、`retry_ready_count`、`retry_waiting_count`、`retry_exhausted_count`、`manual_review_required_count`、`backoff_bucket_counts` 和 bounded `retry_candidate_profiles`。
- limitations 包含 `read_only_retry_backoff_profile`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_airflow_dag`、`not_argo_workflow`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。

## 建议优先借鉴

1. `retryStrategy` 式显式 policy contract。
2. retry limit + backoff + retry policy 分层。
3. 先做 read-only classification，再做 mutation / worker runtime。

## 参考资料

- <https://argo-workflows.readthedocs.io/en/latest/retries/>
- <https://argo-workflows.readthedocs.io/en/latest/workflow-concepts/>
