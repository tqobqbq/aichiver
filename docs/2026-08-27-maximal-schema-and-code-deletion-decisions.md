# 极限删减：表 / 字段 / 约束 / 代码的当前决策

状态：**已实施**。本文记录最终决策；执行步骤、实测结果与验收记录见
[2026-08-27-maximal-schema-and-code-deletion-execution-plan.md](2026-08-27-maximal-schema-and-code-deletion-execution-plan.md)。
其中 WP11 已按 2026-08-28 的最终产品决策改为 apex-only blacklist；WP13 因 2026-08-29
PostgreSQL 吞吐门失败而整项放弃，最终继续持久化 `path_digest UUID`。

记录日期：2026-08-27。

前置证据来自 [2026-08-24-database-table-field-and-constraint-efficiency-audit.md](2026-08-24-database-table-field-and-constraint-efficiency-audit.md)
的 PostgreSQL 18.6 实测数字，本文不重复推导过程，只在结论处引用 bytes/row 与 rows/s。
密度契约（`ProjectSecond`、Capture ID 31/8/24、Artifact ID 23/40、URL digest 128-bit）不在本轮变更范围，
见 [persistence-density-decisions.md](persistence-density-decisions.md)。

## 1. 本轮尺度

项目尚未上线、库内无数据、允许直接改 schema 与大幅重构代码。因此本轮的判定标准与
2026-08-24 审计不同：

- **不存在迁移成本**，所以「以后再改代价太大」不再是保留字段的理由；反过来，**现在不改，
  以后就要付带数据的迁移代价**，这是加分项而不是减分项。
- **只保留唯一 `0001_fresh_schema`**，所有变更以重写 baseline 的方式落地，不新增 revision、
  不写 upgrade/backfill/downgrade。
- 允许删掉整个模块、整套 API 字段和对应前端类型，但**不允许删掉并发正确性原语**（见第 10 节）。
- 「删」的优先级排序按 `Δbytes/row × 预期行数` 排，不按字段数量排。

## 2. 结论总表

| 维度 | 现状 | 目标 | 变化 |
|---|---:|---:|---|
| 表 | 24 | 20 | 删 proxy/session 表、合并 frontend 两表，并以单列 `apex_blacklist` 取代旧规则表 |
| 外键 | 13 | 10 | 控制面 9 条继续保留；`apex_blacklist.apex_domain_id` 新增 1 条 CASCADE FK |
| CHECK | 60 | 25 | 删除死字段/热状态重复 CHECK；保留低频状态机与 label 形状约束 |
| 表级 UNIQUE | 10 | 8 | proxy UNIQUE 删除；frontend 名称唯一性改为宿主表部分唯一索引 |
| 显式索引 | 14 | 13 | 删 2 条零读取索引、新增 1 条部分唯一索引、重建 label 索引 |
| 删除的字段 | — | 24 | 见第 6 节；另有表示法转换与类型收缩；WP13 的 2 列删除已回滚 |
| 删除的源码 | — | 约 1100 行 | `capture/escalation/` 507 行 + proxy 运行面 + 对应测试 538 行 |

上表就是**最终落地值**。第 9 节 P2 已因吞吐下降超过 15% 的硬门而放弃，因此两条 URL 身份仍是
表级 `UNIQUE(..., path_digest, ...)`，不会转为表达式唯一索引。

按容量上界假设（约 `10^9` URL、`10^11` Capture）折算的存储节省量级约 **4.8 TB**，其中
**3.15 TB 来自两条零读取索引**，约 1.6 TB 来自 Capture / Artifact 的行内瘦身。这是设计上界折算值，
不是已验证部署规模。

## 3. 成本模型：为什么「删掉所有外键」是错误的优化轴

这是原始问题「能不能去除所有的外键和 constraint」的直接回答。

| 约束种类 | 每行存储成本 | 写入放大 | 读取收益 |
|---|---|---|---|
| `FOREIGN KEY` | **0 字节** | 引用行一次索引探测 + `KEY SHARE` 锁 | 无 |
| `CHECK` | **0 字节** | 一次表达式求值 | 无 |
| `NOT NULL` | **0 字节**（复用 null bitmap） | 无 | 允许省掉解码分支 |
| `PRIMARY KEY` / `UNIQUE` | **一整棵 B-tree**（实测 31.5～49.7 bytes/row） | 一次索引插入 + 页分裂 | 是身份协调器 |
| 普通索引 | 同上 | 同上 | 视是否真有读取 |

结论：**删索引 ≫ 删外键**。两条零读取的 Capture 反向索引单独就是 3.15 TB 量级，超过全部 13 条外键
能省下的存储（0 字节）的无穷多倍。把「去掉所有外键」当成存储优化，方向本身是错的。

外键真实的成本是**写入路径上的一次探测和一把共享锁**。因此判定规则不是「删或不删」，而是
**按写入频率分层**：

- **Capture 速率表**（`get_captures`、`post_captures`、`artifacts`、`get_urls`、`post_urls`、
  `get_url_states`）：**不落任何外键**，完整性由 writer + graph verifier 保证。这一条上一轮已经实施。
- **控制面 / 标注速率表**（`apex_domains`、`full_domains`、`crawl_plans`、`llm_jobs`、
  `site_ai_frontend_release_manifests`、`topic_page_labels`）：**保留外键**。

## 4. 为什么最终 10 条外键必须留在库里

「只在业务代码层约束」在本项目不成立，原因不是工程偏好，而是本项目自己的信任边界设定：

- Authoring 平面的 LLM 被授予**应用级完整 SQL / DML / DDL 权限**
  （`docs/requirements-and-framework.md:286`、`docs/architecture.md:175`、
  `docs/persistence-principles.md:226`）。
- 被 accept 的 package 是**完全受信代码**，可以绕过 `ctx.db` 直接写库。
- Operator 可以执行裸 SQL。

也就是说，应用层只能保证**官方 writer 路径**，无法枚举全部合法写入入口。在这种前提下，
数据库约束是唯一覆盖所有写入者的执行点。控制面表的写入频率是「每域名 / 每 job / 每 plan」量级，
外键成本可忽略；而一条悬挂的 `site_ai_package_id` 会让整个域名路由静默失效。

最终 10 条：

| 引用列 | 目标 | 动作 | 保留理由 |
|---|---|---|---|
| `apex_domains.site_ai_package_id` | `site_ai_packages` | RESTRICT | 域名路由身份，悬挂即静默错路由 |
| `apex_domains.pending_site_ai_package_id` | `site_ai_packages` | RESTRICT | 同上，且是 accept 流程的删除栅栏 |
| `llm_jobs.apex_domain_id` | `apex_domains` | RESTRICT | job 目标必须存在 |
| `llm_jobs.target_package_id` | `site_ai_packages` | RESTRICT | 激活目标必须存在 |
| `crawl_plans.site_ai_package_id` | `site_ai_packages` | CASCADE | 删包连带清计划 |
| `crawl_plans.apex_domain_id` | `apex_domains` | CASCADE | 删域名连带清计划 |
| `full_domains.apex_domain_id` | `apex_domains` | — | 域名树结构 |
| `topic_page_labels.url_id` | `get_urls` | — | 标注速率 ≪ Capture 速率；成本相对 LLM 调用可忽略 |
| `site_ai_frontend_release_manifests.package_id` | `site_ai_packages` | CASCADE | 删包连带清前端发布 |
| `apex_blacklist.apex_domain_id` | `apex_domains` | CASCADE | blacklist 只表达 apex membership；apex 删除后该 membership 无独立意义 |

**代码层约束的正确定位**：不是替代数据库约束，而是覆盖数据库表达不了的东西 ——
跨表状态机合法性、claim owner/epoch/token 栅栏、CAS `rowcount == 1`、COMMIT-unknown 回读、
陈旧证据拒绝、packfile 短写/fsync/committed-tail。这些本轮全部不动。

## 5. 删表与合并（24 → 20）

### 5.1 `proxy_endpoints` —— 整表删除

`ProxyPool`（`src/aichiver/capture/escalation/proxy_pool.py:70`）在生产路径**从未被实例化**；
只有 `build_proxy_pool_status(db, settings)`（`:264`）被 `application/platform/readiness.py:9,208` 引用，
用于渲染一个恒为空的状态块。`proxy_pool_enabled` 默认 `False`（`settings.py:118`）。

字段全部无生产写入者：`success_count`、`failure_count`、`last_used_at`、`cooldown_until`、
`created_at`、`updated_at`、`weight`、`health`、`enabled`、`proxy_url`、`label`。

**明确保留**显式 proxy 路径：`api/routes/archive/routes.py:76-92`、
`cli/workflow_commands.py:49,163`、`capture/requests_capture/facade.py:91-141`、
`transport_pool.py`、`proxy_transport.py`。即「单次请求可以指定 proxy URL」这个能力不受影响，
被删掉的只是「库里维护一个 proxy 池并自动轮换」这套从未启用的机制。

连带删：4 条 CHECK、1 条 UNIQUE、`sequence_policy` 中 `proxy_endpoints.id` 条目。

### 5.2 `apex_sessions` —— 整表删除

`ApexSessionStore`（`capture/escalation/session.py:146`）**零生产调用者**。
`cookies_json`、`flags_json` 是纯 pass-through，`login_succeeded`、`browser_floor`、`user_agent`
无读取者。连带删 2 条 CHECK、2 条外键（其中一条指向已被删的 `proxy_endpoints`）。

### 5.3 `site_ai_frontend_registrations` —— 合并进 `site_ai_packages`

该表主键是 `package_id` 单列，即与 package **严格 1:1**。独立成表的成本是一整棵 PK B-tree
加一次 join，收益为零。

合并为 `site_ai_packages` 上两个可空列 `frontend_registered_name` / `frontend_static_root`，
配一条成对形状 CHECK（`(a IS NULL) = (b IS NULL)`），原表的名称唯一约束转为宿主表上的
**部分唯一索引**（`WHERE frontend_registered_name IS NOT NULL`）。

### 5.4 `site_ai_frontend_release_retentions` —— 合并进 `site_ai_frontend_release_manifests`

该表只有一个有效字段 `superseded_until`，挂在 manifest 的主键上。直接下沉为 manifest 的可空列。

### 5.5 blacklist —— `apex_blacklist(apex_domain_id)` 单列表

2026-08-28 的最终产品决策覆盖了原先“保留通用规则表”的方案：blacklist **只表达 apex membership**，
不再支持 `exact / host / path_prefix / glob` 规则，也不提供运行时 `list/add/remove` SDK 能力。

最终持久化形状只有：

```text
apex_blacklist(
    apex_domain_id INTEGER PRIMARY KEY
        REFERENCES apex_domains(id) ON DELETE CASCADE
)
```

没有 surrogate id、pattern、kind、enabled、generation、created/updated timestamp，也没有额外索引或 CHECK。
选择 FK 主键而不是重复保存 hostname，是因为 `apex_domains.id` 已经是 canonical apex identity；删除 apex 后
blacklist membership 也失去意义，因此 `ON DELETE CASCADE` 是精确语义。

进程启动时只执行一次 JOIN：`apex_blacklist -> apex_domains`，读取 `apex_hostname` 并构造不可变
`frozenset[str]` 单例。运行期唯一接口是 `matches(url) -> bool`：canonicalize URL、提取 apex、做内存集合查询。
首次加载后每次 `matches` **零 SQL**；数据库中的 membership 改动要到进程重启后才可见，不做 hot reload、
不做 generation polling。Package SDK 只保留 matcher 协议。

## 6. 删字段（31 个）

### 6.1 Capture / Artifact 平面（收益最大）

| 表 | 删除 | Δ bytes/row | 依据 |
|---|---|---:|---|
| `artifacts` | `created_at` | **-8.061** | 无任何生产读取者；时间信息已在 Capture ID 的 31-bit finish 段 |
| `get_captures` | `proxy_endpoint_id` | 0（单独删无对齐收益） | 经全部现存入口结构性恒为 NULL |
| `get_captures` | `content_type_code` → SMALLINT | 与上一项合并后 **-8.061** | 见 6.5 |
| `post_captures` | `proxy_endpoint_id` + SMALLINT CT | **-8.028** | 同上 |

删 `proxy_endpoint_id` 必须与 SMALLINT 收缩**一起做**才有收益 —— 单独删只是留下一个对齐洞。

### 6.2 零读取索引（收益最大的单项）

| 索引 | 状态 |
|---|---|
| `ix_get_captures_artifact_id_id` `[artifact_id, id]` | **删除** —— `src/` 内无任何按 `artifact_id` 的过滤 |
| `ix_post_captures_response_artifact_id_id` `[response_artifact_id, id]` | **删除** —— 同上 |

已逐条 grep 全部 `artifact_id` / `response_artifact_id` 过滤点确认：只有
`request_artifact_id` 被真正用于查询，而它由复合索引
`ix_post_captures_request_artifact_url [request_artifact_id, url_id, id]` 覆盖。

实测 B-tree 31.539 bytes/row。按 `10^11` Capture 上界折算 **约 3.15 TB**。

### 6.3 控制面时间戳与死统计

| 表 | 删除 |
|---|---|
| `apex_domains` | `created_at`、`updated_at`、`crawl_count`、`success_count`、`failure_count`、`seen_http`、`seen_https` |
| `site_ai_packages` | `created_at`、`updated_at` |
| `llm_jobs` | `created_at`、`updated_at` |
| `crawl_plans` | `created_at`、`updated_at` |
| `topic_term_candidates` | `created_at`（排序改用 `id DESC`，不在任何 payload 中） |

`crawl_count` / `success_count` / `failure_count` **无写入者**，却一路暴露到前端
（`frontend/src/features/crawl/components/FrontierState.tsx:104` 显示恒为 0 的数字）——
这比省字节更重要：它是会误导 operator 的假数据。

`seen_http` / `seen_https` 只在 `storage/shared.py:_mark_apex_seen_schemes` 被写入，无判定读取者。

`created_at` / `updated_at` 在控制面表上无查询、无排序、无审计消费者。**注意例外**：
`topic_page_labels.created_at` 和 `apex_rate_limit_windows.window_ends_at` 是真读取者，保留。

连带删除 12 条 `>= 0` 的 `ProjectSecond` 守卫 CHECK —— 这些 CHECK 在编码器已经 fail-closed
的前提下是纯重复。

### 6.4 `topic_page_labels`

| 删除 | 依据 |
|---|---|
| `feature_schema_version` | `application/learning/review.py:836` 证明它与 feature blob 头部字段重复；CHECK 本身写死 `= 1` |
| `sample_weight` | `review.py:460-462` 证明它精确等于 `1.0 if source is HUMAN else confidence`，完全可推导 |

`source_kind VARCHAR(8)` → **有序 `source_code SMALLINT`**（`human = 2`、`llm = 1`），权威索引重建为
`(url_id, source_code DESC, created_at DESC, id DESC)`。这既省 heap（实测组合收益 -10.855 bytes/row），
也省 CPU：权威查询从 `CASE` on VARCHAR 的 **130.429 ms** 降到有序 SMALLINT 的 **99.377 ms**（-23.8%）。

`created_at`：**保留**。`frontend/src/features/review/components/LabelHistory.tsx:110` 真实展示，
且 `ix_topic_page_labels_url_history` / `ix_topic_page_labels_recent` 依赖它排序。

### 6.5 `content_type_codes.id`：`INTEGER` → `SMALLINT`

codebook 表，上限 32,767 个不同 Content-Type。**不回收码值**，写满即 fail closed。
必须与 `get_captures.content_type_code`、`post_captures.content_type_code`、
`post_urls.request_content_type_code` 同步收缩，否则无收益。

`post_urls` 身份索引实测从 INTEGER CT 的 49.709 降到 SMALLINT CT 的 40.665 bytes/row。

沿用既有先例：`get_captures.content_type_code` **本来就没有**指向 `content_type_codes` 的外键
（Capture 速率表不落外键），本轮不改变这一点。

### 6.6 `apex_rate_limit_windows`

| 变更 | 依据 |
|---|---|
| 删 `window_started_at` | 可由 `window_ends_at - duration` 无损推出 |
| `duration_ns BIGINT` → `duration_seconds INTEGER` | `capture/politeness/postgres.py:453-459` 已经拒绝亚秒和非整秒 duration，BIGINT 的纳秒精度无人可用 |
| 主键改 `(apex_hostname, duration_seconds)` | 随上一项 |
| 删全部 4 条 CHECK | 单写入者 + `ProjectSecond` 编码器 fail-closed；这是每请求写入的热表 |

## 7. 需要协议替换而不是直接删的一项

`get_url_states.last_complete_get_capture_id`（实测 **-7.898 bytes/row**）是**载荷性字段**，
不能裸删：`application/learning/review.py:478` 用它做陈旧页面证据拒绝 ——

```python
if state.last_complete_get_capture_id != capture_id:
    raise PageEvidenceUnavailable(...)
```

维护它的代价是 `capture/persistence/writer.py:88-126` 的
`_retain_greatest_complete_get_capture`：**每写一个 Capture 多一次 `get_url_states` UPDATE**
（带 `case(...)` 和 `rowcount != 1` 校验）。也就是说这个字段同时在花存储和花每-Capture 的写入。

替换协议：

1. Capture writer 与 label writer 都先 `SELECT ... FROM get_url_states WHERE url_id = :id FOR UPDATE`。
2. label writer 拿到行锁后，用已有索引 `ix_get_captures_url_id [url_id, id]` 读
   `MAX(id) WHERE url_id = :id`，与 `capture_id` 比较。
3. 不等即 `PageEvidenceUnavailable`，语义与现状逐字等价。

净效果：删掉 7.898 bytes/row **和**每-Capture 的那次额外 UPDATE，把成本挪到频率低得多的
label 写入路径上的一次索引 `MAX` 探测。这是本轮唯一「删字段反而更快」的项。

## 8. `get_url_states` 的 5 条 CHECK：删除

| CHECK | 官方写入路径的保证 |
|---|---|
| `last_processing_error_kind BETWEEN 0 AND 20` | 由 `CodedStrEnum` 枚举生成，不可能越界 |
| `last_fetch_error_kind BETWEEN 0 AND 20` | 同上 |
| `processing_consecutive_failures >= 0` | `process_url.py:339-340` 写的是 `LEAST(... + 1, 32767)` |
| `processing_completed_count >= 0` | `process_url.py:323-326` 写的是饱和 `CASE WHEN ... < max THEN +1 ELSE ... END` |
| `score_version >= 0` | 单调递增单写入者 |

实测 5 条 CHECK 在批量 UPDATE 下 388,768 vs 无 CHECK 406,029 rows/s（约 -4.3%，方差较大）。
`get_url_states` 是 frontier 结算的最热写入表，每 URL 每轮都写。

**前置条件**：删掉 `error_kind` 的范围 CHECK 后，行解码器必须对越界码值 fail-closed 返回
`UNKNOWN` 而不是抛异常 —— 否则一次 Authoring 平面的裸 SQL 写入会让整个 frontier 读取路径崩掉。
这个改动与 CHECK 删除**必须同一个 work package 内完成**。

## 9. `path_digest` → 表达式唯一索引（P2，**已整项放弃**）

该候选原本计划删除 `get_urls` / `post_urls` 的 `path_digest UUID` heap 列，并改成
`md5(path)::uuid` 表达式唯一索引。存储收益仍成立：GET 约 -16.188 bytes/row、POST 约
-16.532 bytes/row；但执行方案明确规定 **插入吞吐下降超过 15% 就整项回滚**。

2026-08-29 在 PostgreSQL 18.6 上按 100,000 行、8 轮交替插入重测，结果为：

| 身份 | 持久化 digest 中位数 | expression 中位数 | expression 吞吐下降 |
|---|---:|---:|---:|
| GET | 0.1373 s | 0.2103 s | **53.14%** |
| POST | 0.1413 s | 0.2128 s | **50.62%** |

两者都远超 15% 硬门，因此 WP13 **整项放弃并回滚**，不再讨论局部保留。

最终 URL identity 继续使用 Python 侧完整 **XXH3-128** 摘要装入 PostgreSQL UUID：

```text
GET  UNIQUE(full_domain_id, is_https, path_digest)
POST UNIQUE(full_domain_id, is_https, path_digest, request_content_type_code)
```

所有 lookup 仍同时比较精确 `path = :path`；摘要碰撞不能错误复用另一条 exact path。
最终 schema 不含 `md5(path)` expression index，也不需要为该候选增加 PostgreSQL major-upgrade `REINDEX`
特殊规则。

## 10. 必须存活的不变量

以下机制在本轮**一个都不动**，任何删减若与它们冲突则删减作废：

- `INSERT ... ON CONFLICT` 由数据库 UNIQUE 仲裁 —— 这是身份协调器，不是输入校验，
  不能「挪到业务代码层」。
- CAS `rowcount == 1` 判定；claim owner / epoch / token / current-revision 栅栏。
- COMMIT-unknown 回读；陈旧页面证据拒绝（第 7 节给的是等价替换，不是删除）。
- packfile 短写 / fsync / committed-tail 协议；读取路径 fail-closed。
- 低频状态机形状 CHECK：`ck_llm_jobs_candidate_commit_shape`、
  `ck_llm_jobs_activation_journal_shape`、`ck_site_ai_packages_current_commit`、
  `sweep_state` 单行 `id = 1`、`crawl_plans` 形状约束、frontend 成对形状约束。
  这些表的写入频率是「每 job / 每 plan」，CHECK 成本可忽略，而它们保护的是不可自动恢复的
  持久工作流状态。
- 全部主键与身份 UNIQUE。
- `llm_jobs.review_instruction`（authoring prompt 消费，`workflow_conversation.py:70-96`）、
  `topic_term_candidates.evidence_json`（`review.py:373,385,799`）、
  `sweep_state` 全部字段（`frontier/runner.py:1161,1203,1355,1478,1615-1622` 重启恢复）、
  `topic_keyword_matcher_state.generation`（`keyword_matcher.py:177-266`）。

## 11. 明确否决的更激进选项

| 选项 | 否决理由 |
|---|---|
| 删掉最终全部 10 条外键 | 第 3、4 节：省 0 字节，且 Authoring 平面持有完整 SQL，库约束是唯一覆盖所有写入者的执行点 |
| `get_urls` 与 `get_url_states` 合并回一张表 | 冷身份与热状态混在一页会让 frontier 结算 UPDATE 反复重写不变的 `path`，与上一轮 hot/cold 拆分的实测收益直接相反 |
| `get_captures` 与 `post_captures` 合并 | POST 行宽 68.272 vs GET 60.244；合并会把 POST 的两个 artifact 列强加到全部 GET 行上，净变差 |
| 删掉 `artifact_files` | packfile 定位与 committed-tail 恢复的根事实，删了无法重建 |
| 把 Content-Type 文本内联进 Capture | 与 SMALLINT codebook 方向完全相反，每行多几十字节 |
| `final_url_override` 拆侧表 | 该列可空且稀疏，NULL 只占 bitmap 一位；拆表反而多一棵 B-tree |
| 删 `topic_page_labels.created_at` | 前端真实展示 + 两条索引依赖其排序 |
| 恢复通用 blacklist rule kinds / hot reload | 第 5.5 节：最终产品需求只要 apex membership；额外规则种类与 generation polling 都是无用复杂度 |
| URL 身份 expression hash（`md5` 或 `hashtextextended`） | 第 9 节：`md5` 实测吞吐硬门失败；内部 hash 还额外有跨版本稳定性风险 |
| 起源表拆分（按 apex 分表） | 与「Capture 不分区、不分库分表」的既有契约冲突，且无实测依据 |

## 12. 分级与可放弃边界

| 级别 | 内容 | 特征 |
|---|---|---|
| **P0** | 删 2 表、合并 2 表、删 2 条零读取索引、删 24 个字段与 30 条 CHECK、删 `capture/escalation/` 与 proxy 运行面 | 纯删除，无协议变更，收益占总量的绝大部分（含全部 3.15 TB） |
| **P1** | SMALLINT CT 收缩、`source_kind` → `source_code`、`last_complete_get_capture_id` 协议替换、`apex_rate_limit_windows` 重构、`get_url_states` 5 条 CHECK + 解码器 fail-closed、apex-only blacklist 启动单例 | 需要表示法或协议替换，每项自带定向验收 |
| **P2** | `path_digest` → `md5(path)::uuid` 表达式唯一索引 | **已因 50%+ 插入吞吐下降放弃并回滚** |

P2 放弃的容量机会成本约 42 GB（按 `10^9` URL 上界）；P0+P1 的主要 TB 级收益全部保留。
