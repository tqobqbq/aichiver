# 极限删减：日期性最终决定摘要

> 状态：**Historical final decision**，决定期2026-08-27～29；实施记录见
> `2026-08-27-maximal-schema-and-code-deletion-execution-plan.md`。
> 当前合同仍以`requirements-and-framework.md`与持久化领域文档为准。原354行推导从Git history读取。

## 1. 当轮落地规模

当轮把 public schema 从 24 表收缩到 20 表。下列数量只对应 2026-08-29，后续 schema 已变化：

```text
20 tables
10 foreign keys
25 CHECK constraints
8 table-level UNIQUE constraints
13 explicit indexes
```

主要收益来自删表、删死字段、两条零读取索引和高基数行瘦身；按当时`10^9` URL/`10^11` Capture设计上界估算，P0+P1约节省4.8TB，其中约3.15TB来自两条无consumer索引。该数字是容量上界推导，不是已部署规模。

## 2. 最终决定

### 表与状态owner

- 删除持久`proxy_endpoints`与`apex_sessions`；保留per-request显式`proxy_url`。
- `site_ai_frontend_registrations`合并进`site_ai_packages`。
- frontend retention合并进release manifest宿主表。
- blacklist收敛为单列`apex_blacklist(apex_domain_id)` FK表；进程启动时一次JOIN加载immutable apex set。

### 字段、索引与表示

- 删除控制面无读取`created_at/updated_at`和死统计；保留真实排序、恢复与UI使用的时间字段。
- 删除`artifacts.created_at`及两条无读取Capture Artifact反向索引。
- Capture不再保存proxy endpoint；Content-Type code收缩为SMALLINT并在耗尽时fail closed。
- `topic_page_labels`删除重复schema/sample字段，source改有序code并重建human-first authority index；保留`created_at`、confidence、feature/evidence与历史查询索引。
- `apex_rate_limit_windows`删除可推导start、duration改整秒并收敛identity。
- 删除`get_url_states.last_complete_get_capture_id`；latest GET Capture由同一state-row锁序下的`MAX(id)`推导，保留stale evidence语义。
- 删除5条hot-state CHECK前，先让raw SQL非法code和overflow decoder fail closed。

### 必须保留

- 当轮 10 条 FK、identity UNIQUE、PK、必要 NOT NULL 与 CAS；2026-09-23 再次精简约束，当前数量与理由见[持久化原则](persistence-principles.md#约束边界)；
- URL cold/hot split、Capture GET/POST分表、ArtifactFile与packfile committed-tail事实；
- `crawl_plans`、workflow/current commit、label authority和frontend currentness所需状态；
- exact path collision复核和typed capture graph verifier。

## 3. WP13：明确放弃expression URL identity

候选计划删除`get_urls/post_urls.path_digest UUID`，改`md5(path)::uuid` expression UNIQUE，硬门为insert throughput下降小于15%。

PostgreSQL 18.6、100,000行、8轮交替中位数：

| identity | persisted digest | expression | 耗时增加 | 吞吐下降 |
|---|---:|---:|---:|---:|
| GET | 0.1373s | 0.2103s | 53.14% | 约 34.70% |
| POST | 0.1413s | 0.2128s | 50.62% | 约 33.61% |

因此整项回滚。最终保持：

```text
GET  UNIQUE(full_domain_id, is_https, path_digest)
POST UNIQUE(full_domain_id, is_https, path_digest, request_content_type_code)
path_digest = full XXH3-128(path UTF-8) in UUID
```

所有lookup仍比较exact`path = :path`；摘要碰撞不得复用另一条identity。

## 4. 明确否决的激进选项

- 删除全部FK：几乎不省空间，且无法覆盖完整SQL写入者；
- 合并GET URL与state：会让热UPDATE反复重写冷path；
- 合并GET/POST Capture：POST额外列会放大全部GET行；
- 删除ArtifactFile：会失去packfile定位与committed-tail恢复根事实；
- 恢复通用blacklist kinds/hot reload：没有产品需求；
- expression/internal hash identity：吞吐门失败且有跨版本风险；
- 按apex分表/分区：与当前单表合同冲突且无实测收益。

## 5. 证据与现行解释

当轮决定依赖2026-08-24 PostgreSQL审计与2026-08-29执行测试。后续代码或Owner决定如有变化，必须先进入现行需求/领域合同；本文只解释为什么当时删除或保留，不再维护待执行checklist。
