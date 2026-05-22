# Sidekiq

## 基本信息

- 类型：Ruby background job processor
- 主线归属：主线 2
- 项目：<https://github.com/sidekiq/sidekiq>
- Best Practices：<https://github.com/sidekiq/sidekiq/wiki/Best-Practices>
- Error Handling：<https://github.com/sidekiq/sidekiq/wiki/Error-Handling>
- Reliability：<https://github.com/sidekiq/sidekiq/wiki/Reliability>

## 为什么纳入

Sidekiq 的核心启发不是 Redis queue 本身，而是它明确要求 job 在 retry / crash / duplicate execution 场景下保持 idempotent and transactional。WebArchiver 的 frontier worker 也会处在 at-least-once 边界：ready row 可能已经 claimed，worker 可能迟交 result，lease 可能被 reclaim，terminal attempt 可能再次遇到相同 commit key。

因此本轮把 Sidekiq 的经验映射为 operator profile：先观察 worker claim evidence 和 result commit ledger coverage，再决定是否继续推进常驻 worker loop、dead-letter queue 或更强的 result writer。

## 可借鉴点

- job 参数应保持小而稳定。WebArchiver ready row 不复制 raw URL 或 payload，claim evidence 只保留 URL id、lease id、attempt id、crawl job id 和 compact worker evidence。
- at-least-once retry 要求 idempotent result handling。WebArchiver 当前用 `frontier_result_commit` evidence 和 `frontier_result_commits` unique ledger 表达 terminal attempt commit key。
- retry / error handling 需要区分 execution failure、late result 和 duplicate result。WebArchiver 已把 `frontier_claim_update`、`frontier_reclaim_evidence` 和 result commit ledger status 分开保存。
- reliability 机制不能被误读为 exactly-once。Sidekiq 仍要求 application job 自己做事务和幂等；WebArchiver 也不能把 worker lease 或 ledger insert 单独称为完整 worker side-effect exactly-once protocol。

## 与 WebArchiver 的差异

- Sidekiq 是通用 background job runtime；WebArchiver frontier row 是 URL / domain / topic / host budget / crawl job / capture lineage 的调度实体。
- Sidekiq job payload 可视为 opaque args；WebArchiver ready row 必须避免 raw URL、payload bytes 和 raw worker identity 泄漏到 operator profile。
- Sidekiq 的可靠性重点是 enqueue/fetch/retry；WebArchiver 还必须处理 per-URL visibility lease、worker/shard lease、attempt result commit、revisit/retry state update 和 learning feedback。
- 本轮不引入 Sidekiq、Redis 或新 worker runtime，只借鉴 at-least-once job 和 idempotent result contract vocabulary。

## 本轮落地

- 新增 `GET /api/frontier/ready-queue/worker-commit-profile?limit=100&attempt_limit=100&shard_id=7` / `FrontierRunner.frontier_ready_queue_worker_commit_profile()`。
- profile 为 `sidekiq-temporal-inspired-frontier-worker-commit-profile-v1`，source 为 `frontier_ready_queue_and_frontier_attempts`。
- profile 只读采样 `frontier_ready_queue` 中当前 claimed ready rows，并汇总 `worker_claim_coverage`：`worker_claim_evidence` 覆盖、claim payload、`frontier_lease_id`、`frontier_attempt_id`、claim status 和 `worker_lease_policy_required`。
- profile 同时只读采样最近 terminal `frontier_attempts`，检查 `result_json.frontier_result_commit`、`commit_key`、`ledger_status`、`frontier_result_commits` ledger row 和 `uq_frontier_result_commits_commit_key` 覆盖，汇总为 `result_commit_coverage`。
- `idempotency_contract.reference_model=sidekiq_at_least_once_idempotent_jobs`，`current_commit_evidence=frontier_result_commit`，`ledger_table=frontier_result_commits`，`commit_key_scope=frontier_lease_attempt_url`，`worker_claim_source=frontier_worker_leases`，`retry_policy=late_or_duplicate_worker_results_must_reuse_commit_key`。
- terminal attempt profile 只返回 `commit_key_digest_prefix`，不返回 raw commit key；ready row profile 不返回 raw `worker_id`。整体 limitations 包含 `bounded_claimed_ready_rows_only`、`bounded_recent_terminal_attempts_only`、`not_live_claim`、`not_worker_tick`、`not_lease_renewal`、`not_result_commit_writer`、`not_exactly_once_commit`、`raw_urls_not_returned`、`raw_worker_identity_not_returned` 和 `payload_bytes_not_read`。

## 后续建议

1. 用 worker commit profile 观察 claimed row 是否普遍带有 worker claim evidence，再决定是否把 `require_ready_queue_worker_lease=True` 作为默认运行策略。
2. 用 `result_commit_coverage` 观察 terminal attempt 是否普遍写入 `frontier_result_commit` 和 `frontier_result_commits` ledger row，再推进 late / duplicate worker result handler。
3. 在常驻 worker daemon 或 queue split 之前，先把缺口分成 worker claim evidence gap、ledger evidence gap、lease renewal gap 和 dead-letter / retry policy gap。

## 参考资料

- <https://github.com/sidekiq/sidekiq/wiki/Best-Practices>
- <https://github.com/sidekiq/sidekiq/wiki/Error-Handling>
- <https://github.com/sidekiq/sidekiq/wiki/Reliability>
