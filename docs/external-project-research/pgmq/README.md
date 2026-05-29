# pgmq (Postgres Message Queue)

## 基本信息

- 类型：Postgres-native message queue extension
- 主线归属：主线 2
- 官网：<https://github.com/tembo-io/pgmq>
- 文档：<https://tembo.io/pgmq/>

## 为什么纳入

WebArchiver 当前 `frontier_ready_queue` 已 materialize 为 row 表，单行 claim 和 claim-next 候选扫描已使用 `SKIP LOCKED`，claim-next 已把 bounded scan 得到的 locked candidate row 交给共享 locked candidate helper，但还没有 pgmq 式单 SQL read/update、server-side visibility timeout enforcement、archive 表、partitioning，也没有把 dead-letter 与正常 retry 分开。pgmq 用 SQL 函数把 SQS 式 visibility timeout、archive 与 partitioned queue 全部封装在 Postgres 内部，是项目"保持 Postgres 优先"路线下最接近 production-ready 的参照。

## 可借鉴点

- 单一 `pgmq.read(queue_name, vt, qty)` 函数封装了 `SELECT ... FOR UPDATE SKIP LOCKED` + `UPDATE vt = now() + vt_seconds RETURNING *`，把 claim 变成一次 round-trip。WebArchiver 的 `claim_next_frontier_ready_queue_item` 当前仍是 bounded scan + locked candidate helper，可以直接借鉴这个 SQL 形态把 claim 收成 atomic helper。
- `pgmq.send(queue_name, msg, delay)` 与 `pgmq.archive(queue_name, msg_id)` / `pgmq.delete(queue_name, msg_id)` 明确分开 ack-and-delete 与 archive-on-completion。WebArchiver 当前是 ready row 直接改 status，没有 archive 表；archive 表能在 trillion-scale crawl 下显著降低 hot row 体积。
- pgmq 用 `pg_partman` 按时间分区 archive 表。这是 WebArchiver 后续做 attempt log + capture log 长期保留的最直接 Postgres 原生路径，避免引入 columnar 仓库。
- pgmq 0.34+ 把 partitioned queue 作为一等对象（`pgmq.create_partitioned`），按 `interval` 自动分区。这给 `frontier_ready_queue` / `frontier_attempts` 设计提供了 partition cadence + retention policy 的现成模板。
- visibility timeout 与 archive 是 server-side enforcement，不依赖外部 worker。WebArchiver 当前 `reclaim_expired_ready_queue_claims` 是 manual API；引入 pgmq 风格的 server-side `pgmq.read_with_poll(vt_expire=true)` 可以让 visibility 过期与 reclaim 在同一 SQL transaction 完成。

## 与 WebArchiver 的差异

- pgmq 的 message body 是 JSONB blob；WebArchiver 的 ready row 必须保持与 `topic_frontier_states`、`urls`、`host_budget_states`、`crawl_jobs` 的 FK lineage，不能退化成 opaque blob。
- pgmq 没有 priority queue 概念，消息按 enqueue 顺序消费；WebArchiver 必须保持 `(shard_id, ready_bucket, ready_at, priority_desc, url_id)` clustering key，否则丢失 topic relevance + branch yield ordering。
- pgmq 的 visibility timeout 是 row-level；WebArchiver 还要绑定 worker lease + lease token，避免 stale worker 在 row requeued 后提交过期 attempt result。

## 本轮落地

- 把 pgmq 写入 `docs/external-project-research/pgmq/README.md`，作为 `frontier_ready_queue` 演进的参照基线；当前已在 `application/frontier.py` 的 single-row claim 和 claim-next candidate scan 使用 `FOR UPDATE SKIP LOCKED`，claim-next 已用 locked candidate helper 避免 public re-query，下一步仍应复用 pgmq 的 SQL 形态把 claim 与 visibility timeout update 收成一次 round-trip。
- 追加 `GET /api/frontier/ready-queue/claim-pressure-profile` 作为进入 pgmq 式单 SQL dequeue 前的 read-only pressure gate：先观察 top candidate 是否常被 stale row、future eligibility、worker lease 或 host budget capacity 卡住，再决定是否把 claim-next 收敛为 `UPDATE ... RETURNING`。
- 不在本轮引入 pgmq 作为依赖，避免在主路径上替换 application-layer state machine；只把它当成设计参考。

## 2026-05-23 追加落地：single SQL claim plan

- 新增 `FrontierRunner.frontier_ready_queue_single_sql_claim_plan()` 和 `GET /api/frontier/ready-queue/single-sql-claim-plan`，返回 `pgmq-inspired-ready-queue-single-sql-claim-plan-v1`。
- plan 把 pgmq `read()` 的 `SELECT ... FOR UPDATE SKIP LOCKED` + `UPDATE visibility timeout RETURNING` 映射为 future `frontier_ready_queue` claim migration contract；`claim_model=select_for_update_skip_locked_plus_update_returning_visibility_timeout`；默认 5000 万 ready rows、10 万 claims/sec、300 秒 visibility timeout、256 bytes claim row、4096 shard 和 512 worker，输出 `estimated_in_flight_visibility_row_count` 和 `estimated_claim_state_gibibytes` 等 claim pressure 字段。
- `single_sql_claim_contract.reference_model=pgmq_read_select_for_update_skip_locked_update_vt_returning`，candidate selection 仍必须服从当前 `claim_order_policy`，mutation 是 same-statement claim + visibility timeout update，returning shape 保留 ready queue id、URL/state/domain ids、shard id、lease/attempt ids 和 `claim_expires_at`。
- migration requirements 明确 `add_or_reuse_claim_expires_at_visibility_column`、`single_statement_candidate_lock_and_claim_update`、`stale_projection_rejection_before_attempt_creation`、`host_budget_capacity_check_before_returning_claim`、`idempotent_result_commit_key_remains_claim_marker_attempt_url` 和 `manual_rollout_after_claim_pressure_profile_is_healthy`；必须保留 worker claim evidence、host budget gate、topic-aware claim ordering、stale projection rejection 和 `claim_marker_attempt_url` idempotent result commit key。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_pgmq_extension_install`、`not_single_sql_claim_runtime`、`not_ready_queue_migration`、`not_visibility_timeout_column_migration`、`not_background_reclaim_scheduler`、`not_claim_order_change`、`not_frontier_claim`、`not_crawler_execution`、`not_exactly_once_commit`、`raw_urls_not_returned` 和 `raw_worker_identity_not_returned`。

## 后续建议

1. 把 `frontier_ready_queue` 的 claim-next 从 bounded scan + locked candidate helper 升级为单 SQL `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1` + `UPDATE ... RETURNING`，并把 visibility timeout 推送给 row 本身 (`reclaim_at` column)，减少 `reclaim_expired_ready_queue_claims` 的扫描压力。
2. 引入 `frontier_attempt_archive` 表（按 `attempt_day` 分区），让 hot `frontier_attempts` 只保留 N 天 evidence，长期审计走 archive 分区表。pgmq 的 `pg_partman` 集成是参照模板。
3. 评估直接安装 pgmq extension 用于 trial run 跨进程 fan-out（worker 任务派发），不替代 frontier 主路径。

## 参考资料

- <https://github.com/tembo-io/pgmq>
- <https://tembo.io/blog/introducing-pgmq>
- <https://tembo.io/pgmq/api/sql/functions/>
