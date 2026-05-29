# Citus (distributed Postgres)

## 基本信息

- 类型：Postgres extension for sharding / distributed tables
- 主线归属：主线 1 + 主线 2 + 主线 3（所有 hot 表都受 10^11 行影响）
- 官网：<https://github.com/citusdata/citus>
- 文档：<https://docs.citusdata.com/en/stable/>

## 为什么纳入

WebArchiver 的目标规模是 10^9 URL × 10^11 capture attempts。单 Postgres 节点无法承载这种规模的 `urls`、`frontier_attempts`、`captures`、`capture_search_documents` 和 `topic_link_observations`。Citus 提供 Postgres 兼容的分布式分片，让 `CREATE EXTENSION citus` + `create_distributed_table` 把现有表水平扩展到 N 个 worker，而不需要重写应用代码。它是 "stay on Postgres" 策略下唯一不需要彻底换栈的扩展路径。

## 可借鉴点

- **分布列纪律**：Citus 强制每个 distributed table 选一个 distribution column；所有 join 必须 co-locate 在同一 distribution column。这强制 WebArchiver 提前选定 sharding key（候选：`host_hash`、`apex_domain_id`、`url_id_hash`），否则 join 跨 shard 会触发 reference table 复制或 broadcast。
- **Reference table** 是小维度数据的全节点复制（topic profile、capability policy、scorer version、codebooks）。WebArchiver 当前的 `topic_scorer_versions`、`frontier_strategy_versions`、`route_packages` 是天然的 reference table 候选。
- **Colocation group**：`urls` + `topic_frontier_states` + `frontier_ready_queue` + `frontier_attempts` 都按 `host_hash` 分布并放在同一 colocation group，可以在单个 shard 上完成 frontier claim、lease 写入、attempt commit 的本地 transaction，不需要分布式 2PC。
- **Rebalancer**：`SELECT rebalance_table_shards()` 在不停机的前提下重新分配 shard。这给 WebArchiver 的 worker rebalance plan（`frontier_worker_rebalance_plan()`）提供了对应的物理 shard movement primitive，而不只是 owner reassignment。
- **Tenant isolation**：multi-tenant pattern (`SELECT isolate_tenant_to_new_shard(...)`) 可以把巨型 host（例如 reddit.com）单独放到一个 shard，避免其他 host 受 hot shard 拖累。
- **Query routing**：Citus coordinator 把 query 路由到匹配 distribution column 的 worker；不带分布列的 query 会触发 broadcast，coordinator 暴露 `SET citus.multi_shard_modify_mode` 让你显式声明意图。这强制 WebArchiver API endpoint 在生成 SQL 时带上分布列条件。

## 与 WebArchiver 的差异

- Citus 不支持跨 shard `FOREIGN KEY`，除非两端都是 reference table 或 co-located。WebArchiver 当前 FK 密集（`frontier_attempts.url_id -> urls.id`、`frontier_ready_queue.url_id`、`topic_link_edges.source_url_id`），上 Citus 前必须先选定 colocation group。
- Citus 不支持 `SERIAL`/`BIGSERIAL`（在多节点环境下会冲突），需要改为 `bigint` + 应用侧 ID 生成（snowflake / xid / `next_id_from_distributed_sequence`）。
- Citus 不支持 `LISTEN/NOTIFY` 跨节点。WebArchiver 如果在 worker pool 中使用 LISTEN/NOTIFY 进行 wake-up，必须改为 polling 或 pgmq。
- Citus enterprise 才有 columnar storage、Citus MX 多 coordinator；社区版只有单 coordinator。

## 本轮落地

- 写入 `docs/external-project-research/citus/README.md`，作为后续 sharding migration 路径的参照基线。
- 不在本轮引入 Citus 依赖；只在新表设计、新索引设计时主动选择 distribution column 候选（`url_id`、`apex_domain_id`、`canonical_hash_prefix`），避免后续 sharding 时撞墙。
- 当前所有迁移已经使用了 `apex_domain_id` / `full_domain_id` 外键，与 Citus colocation pattern 高度兼容。
- 本轮继续落地：新增 `frontier_citus_distribution_plan()` 和 `GET /api/frontier/citus-distribution-plan`，返回 `citus-inspired-frontier-distribution-plan-v1`。该 plan 把 `urls`、`topic_frontier_states`、`frontier_ready_queue` 和 `frontier_attempts` 规划到 `distribution_model=citus_co_located_frontier_hot_tables_by_host_hash`，主分布列为 `host_hash_prefix`，colocation group 为 `frontier_host_locality`；旧 `frontier_leases` 表不再是 hot table 规划对象，`claim_marker_id` 是 attempts / ready queue / result commit evidence 的当前 claim marker identity。`reference_table_candidates` 包含 `topic_scorer_versions`、`frontier_strategy_versions`、`route_packages`、`domain_route_packages` 和 `codebooks`。limitations 明确 `not_citus_extension_install`、`not_distributed_table_migration`、`not_shard_rebalance_operation`、`not_application_id_generator`、`not_cross_shard_foreign_key_validation` 和 `not_runtime_query_router`。

## 后续建议

1. 在 schema 文档 `docs/schema.md` 中标注每个大表的候选 distribution column 与 colocation group；新表必须先回答 "这张表用什么 distribution column" 才能进入 migration review。
2. 把 `topic_scorer_versions`、`frontier_strategy_versions`、`codebooks`、`route_packages` 标记为 reference table 候选，在文档里固化它们的 read-mostly 特性。
3. 评估在 staging 环境用 Citus single-node mode 跑 frontier benchmark；如果不超出现有 SQL 兼容性，正式 sharding 只需要 promote distributed coordinator。
4. 引入 application-side ID generator (snowflake / xid)，把 `BIGSERIAL` 从未来 hot 表中替换掉，为 Citus 与未来分布式 ID 兼容做准备。

## 参考资料

- <https://docs.citusdata.com/en/stable/develop/reference_distributed_tables.html>
- <https://docs.citusdata.com/en/stable/develop/reference_colocation.html>
- <https://docs.citusdata.com/en/stable/admin_guide/cluster_management.html#rebalance-shards>
