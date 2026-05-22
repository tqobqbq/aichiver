# Graphile Worker

## 基本信息

- 类型：PostgreSQL-backed job queue for Node.js
- 主线归属：主线 2
- 官网：<https://worker.graphile.org/>
- 文档：<https://worker.graphile.org/docs>
- Scaling tips：<https://worker.graphile.org/docs/scaling>
- Performance：<https://worker.graphile.org/docs/performance>
- PostgreSQL locking reference：<https://www.postgresql.org/docs/current/sql-select.html>

## 为什么纳入

WebArchiver 当前坚持 Postgres-first，`frontier_ready_queue` 已经是 runtime hot queue，并且单行 claim / claim-next 候选扫描都使用 `FOR UPDATE SKIP LOCKED`。Graphile Worker 是一个成熟的 PostgreSQL-backed job queue，明确选择“不引入独立队列服务”来保持基础设施简单，同时用 Postgres transaction、`LISTEN/NOTIFY`、`SKIP LOCKED`、retry/backoff 和 small jobs table 维护吞吐与延迟。

它对 WebArchiver 的价值不是直接替换 frontier，而是给当前路线一个现实边界：Postgres 队列可以先支撑相当长一段规模，但必须诚实保留 at-least-once、small hot table、完成后清理、失败保留和数据库瓶颈说明。

## 可借鉴点

- at-least-once 是合理 baseline。Graphile Worker 会自动重试失败 job；WebArchiver 也应继续把 frontier execution 标成 at-least-once，依靠 lease token、attempt id 和 result commit ledger 降低 late result 风险，而不是宣称 exactly-once。
- `LISTEN/NOTIFY` 适合降低空轮询延迟。WebArchiver 现在的 background maintenance / worker tick 仍是周期式；后续可以把 ready queue sync 或 worker tick wakeup 改成 Postgres notification，但不应把通知当成 durable queue state。
- `SKIP LOCKED` 是多 worker 竞争队列表的正确 row-lock primitive。PostgreSQL 文档也明确它适合 queue-like table 规避锁等待，但会看到不一致视图；WebArchiver 的证据应说明 claim lock 用了 `FOR UPDATE SKIP LOCKED`，同时保留非 exactly-once 边界。
- keep the jobs table small。Graphile Worker 完成后会清理 job，perma-fail job 留给调试。WebArchiver 不能简单 delete ready row，因为 revisit/retry 需要调度状态；但 hot `frontier_ready_queue` 仍应只保存活跃可调度行，长期 evidence 进入 `frontier_attempts`、`frontier_result_commits` 和后续 cold attempt archive。
- 队列性能终点仍是 PostgreSQL。Graphile Worker 文档说明 Postgres 队列适合简化基础设施，但不是超大平台规模的专用队列替代；WebArchiver 面向 10^9 URL / 10^11 crawl 时，也需要 Citus/partitioning/cold exports 或独立 queue/runtime 作为后续选项。

## 与 WebArchiver 的差异

- Graphile Worker 的 job payload 是通用 task；WebArchiver 的 ready row 必须绑定 URL identity、topic frontier state、host budget、robots、crawl job、worker lease 和 capture evidence。
- Graphile Worker 完成 job 后可删除；WebArchiver 成功后通常要把 row 延后到 revisit，失败后进入 retry，blocked trial 要保留 blocked evidence。
- Graphile Worker 用 named queues 处理串行化；WebArchiver 需要 topic score、branch yield、ready bucket、host politeness 和 shard ownership 共同决定顺序。
- Graphile Worker 是 Node runtime；WebArchiver 当前是 Python/FastAPI/SQLAlchemy，不应为 frontier 主路径引入 Node 依赖。

## 本轮落地

- 新增本外部项目记录，把 Graphile Worker 放入 `docs/external-project-research/README.md`。
- `claim_frontier_ready_queue_item()` 的 claim response 现在携带 `claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1`，记录 claim row lock 使用 `FOR UPDATE SKIP LOCKED`。
- `claim_next_frontier_ready_queue_item()` 现在把 bounded scan 得到的 locked candidate row 交给共享 locked candidate helper，并在 limitations 记录 `locked_candidate_claim`；它仍不是单 SQL dequeue/update。
- `run_next_from_frontier_ready_queue()` 会把同一 `claim_locking_evidence` 透传到 execution response、attempt result 和 lease result。
- ready-queue run-next limitations 不再保留过期的 `not_skip_locked`，改为 `not_single_sql_dequeue_update`，因为当前仍是 claim commit 后同步执行，不是单 SQL dequeue/update 或 exactly-once side-effect commit。
- 本轮进一步新增 `solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1`，用同一 claim order 只读观测前缀 candidate 的 stale / blocked / claimable 分布，避免在没有压力证据时直接把 bounded scan 改成单行 dequeue。

## 后续建议

1. 把 `claim_next_frontier_ready_queue_item()` 从 bounded scan + locked candidate helper 收敛成一条 PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1` + `UPDATE ... RETURNING` helper，减少候选锁窗口。
2. 给 `frontier_ready_queue` 增加 hot-row cleanup/reconciliation policy：captured + long-future revisit 是否保留在 hot table，还是转回 `topic_frontier_states` 等下一次 sync。
3. 如果 worker tick 需要低延迟，评估 Postgres `LISTEN/NOTIFY` 只作为 wakeup hint，状态仍以 `frontier_ready_queue` / lease tables 为准。
