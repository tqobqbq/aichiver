# 极限删减：执行方案

状态：**主体执行完成，最终验收已收口**。决策依据见
[2026-08-27-maximal-schema-and-code-deletion-decisions.md](2026-08-27-maximal-schema-and-code-deletion-decisions.md)，
实测数字来源见 [2026-08-24-database-table-field-and-constraint-efficiency-audit.md](2026-08-24-database-table-field-and-constraint-efficiency-audit.md)。

记录日期：2026-08-27。

## 0. 交付边界

- 库内无数据，允许 drop/reset。**未明确授权时不得 reset live DSN。**
- 只维护唯一 baseline `migrations/versions/0001_fresh_schema.py`：**原地重写**，
  不新增 revision、不写 upgrade/backfill/dual-read/dual-write/downgrade。
- 每个 work package（WP）结束时 `make test` 必须全绿；不允许留「下一个 WP 再修」的红灯。
- 每个 WP 是一个独立 commit，可单独 revert。
- WP 之间的依赖是严格的，不得乱序（第 2 节给出依赖图）。

## 1. 全局前提

### 1.1 每个「触及 schema 的 WP」的标准收口动作

改 schema 的 WP 都必须在**同一个 commit 内**同步以下 8 处，否则 `schema-drift-check` 会红：

| # | 文件 | 动作 |
|---|---|---|
| 1 | `src/aichiver/db/models/*.py` | ORM 列/约束/索引定义 |
| 2 | `migrations/versions/0001_fresh_schema.py` | baseline DDL |
| 3 | `src/aichiver/db/schema_status/tables.py` | 表与列清单 |
| 4 | `src/aichiver/db/schema_status/indexes.py` | 索引清单 |
| 5 | `src/aichiver/db/schema_status/constraints.py` | FK/CHECK/UNIQUE 清单（注意 `BETWEEN`/`IN` 归一化正则） |
| 6 | `src/aichiver/db/schema_status/sequences.py` + `src/aichiver/db/sequence_policy.py` | 序列策略条目 |
| 7 | `src/aichiver/db/schema_status/ownership.py` | 表归属 |
| 8 | `src/aichiver/db/schema_status/fingerprint.py` | `@cache _metadata_fingerprint()` 覆盖 ownership + alembic + `project_second` 函数体 + 序列策略 + 逐表指纹；**新增表达式索引时表达式文本必须进指纹** |

以及 `tests/unit/db/schema_support.py` 的 `EXPECTED_TABLES` 硬编码表名清单。

### 1.2 每个 schema WP 的最小验收门

```bash
make test                                   # 全量单测 + contract
python3 -m pytest tests/unit/db tests/integration/db -q
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
make local-schema-drift-check               # ORM / migration / live 三方一致
make local-readiness
```

`reset-local-schema --bootstrap` 必须能重建零号哨兵（ArtifactFile 0、空 Artifact 0、1-byte pack 0、
默认 package 0），这是每个 WP 的硬门槛。

### 1.3 WP0：基线与回滚点

```bash
git switch -c schema-maximal-deletion
make test 2>&1 | tail -40                   # 记录基线通过数与耗时
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
make local-schema-drift-check               # 记录基线 fingerprint 值
```

把基线的通过用例数、fingerprint 十六进制值、以及 `\dt+` 的表尺寸输出记到本文件第 14 节。

## 2. Work package 总览与依赖

| WP | 内容 | 依赖 | 级别 | 触及 schema |
|---|---|---|---|---|
| 0 | 基线与回滚点 | — | — | 否 |
| 1 | 删 proxy 运行面与 `capture/escalation/` | 0 | P0 | 否 |
| 2 | 删 `proxy_endpoints`、`apex_sessions` 两张表 | 1 | P0 | 是 |
| 3 | 前端注册 / retention 合并进宿主表 | 0 | P0 | 是 |
| 4 | 控制面时间戳与死统计字段删除（含 API + 前端） | 3 | P0 | 是 |
| 5 | 删 2 条零读取索引 + `artifacts.created_at` | 0 | P0 | 是 |
| 6 | Content-Type SMALLINT 收缩 | 5 | P1 | 是 |
| 7 | `topic_page_labels` 瘦身 + `source_code` + 索引重建 | 0 | P1 | 是 |
| 8 | `apex_rate_limit_windows` 重构 | 0 | P1 | 是 |
| 9 | `last_complete_get_capture_id` 协议替换 | 5 | P1 | 是 |
| 10 | `get_url_states` 5 条 CHECK + 解码器 fail-closed | 9 | P1 | 是 |
| 11 | apex-only blacklist：`apex_blacklist(apex_domain_id)` + 启动单例 | 0 | P1 | 是 |
| 12 | 文档收口 | 1–11 + WP13 结果 | — | 否 |
| 13 | `path_digest` → `md5(path)::uuid` 表达式唯一索引 | 6 | **P2，已放弃** | 是 |

WP1→2、WP3→4、WP5→6、WP9→10、WP6→13 是硬依赖。其余可并行或重排。
**WP13 已按硬门整项放弃并回滚**，不影响其他 WP；最终 URL identity 保留持久化 XXH3-128 UUID digest。

---

## WP1 — 删 proxy 运行面与 `capture/escalation/`

**目标**：删掉从未在生产被实例化的 proxy 池与 session store，以及其一路暴露到 API 和 readiness 的空壳状态面。
**必须保留**：单次请求显式指定 proxy URL 的能力。

### 1.1 整目录删除

```
src/aichiver/capture/escalation/__init__.py
src/aichiver/capture/escalation/proxy_pool.py      (304 行)
src/aichiver/capture/escalation/session.py         (202 行)
```

先确认 `build_proxy_pool_status` 的唯一引用点（`application/platform/readiness.py:9,208`）已在 1.3 处理。

### 1.2 settings

`src/aichiver/settings.py`：删 `proxy_pool_enabled`（`:118`）、`proxy_cooldown_seconds`（`:119`），
以及 `:264-265`、`:284-285` 的对应导出/校验条目。

### 1.3 readiness 与 overview

- `src/aichiver/application/platform/readiness.py`：删 `:9` 的 import、`:202`
  `runtime_configuration.proxy_pool_enabled`、`:208` 的 `result["proxy_pool"]`。
- `src/aichiver/api/routes/overview.py`：`_RUNTIME_SURFACE_KEYS`（`:14`）改为 `("storage",)`，
  删 `:88` 分支与 `:104-120` 的 `_proxy_runtime_item`。

### 1.4 `proxy_endpoint_id` 全链路拆除

| 文件 | 位置 |
|---|---|
| `src/aichiver/capture/proxy_context.py` | 删 `proxy_endpoint_id` ContextVar 及读写（`:13-54`）；**保留 `_capture_proxy_url`** |
| `src/aichiver/application/archive/capture.py` | `:182, 229, 297, 309-315, 330-340` |
| `src/aichiver/application/archive/service.py` | `:49-50, 77-78` |
| `src/aichiver/capture/persistence/models.py` | `:48, 63-69` |
| `src/aichiver/capture/persistence/writer.py` | `:51` |
| `src/aichiver/capture/persistence/serialization.py` | `:19` |
| `src/aichiver/capture/persistence/readback.py` | `:109` |
| `src/aichiver/capture/persistence/graph.py` | `:188, 212, 353` |
| `src/aichiver/replay/capture_lookup/graph.py` | `:58, 65, 166, 189` |
| `src/aichiver/replay/capture_lookup/validation.py` | `:151, 154` |
| `src/aichiver/site_ai/runtime/context/archive.py` | `:164`（`proxy_endpoint_id=None`） |

**明确不动**：`api/routes/archive/routes.py:76-92`、`cli/workflow_commands.py:49,163`、
`capture/requests_capture/facade.py:91-141`、`capture/transport_pool.py`、`capture/proxy_transport.py`。

### 1.5 测试

删除（共 538 行）：

```
tests/unit/capture/escalation/test_cookies.py          (128)
tests/unit/capture/escalation/test_models.py           (10)
tests/unit/capture/test_proxy_context.py               (55)
tests/integration/capture/escalation/test_cookies.py   (45)
tests/integration/capture/escalation/test_models.py    (50)
tests/integration/capture/escalation/test_proxy_pool.py (250)
```

修改：`tests/contract/test_settings_views.py`、`tests/unit/api/routes/test_overview.py`、
`tests/unit/application/platform/test_readiness.py`、
`tests/integration/application/platform/test_readiness.py`、
`tests/unit/application/archive/test_service.py`、
`tests/integration/capture/test_id_persistence.py`、
`tests/integration/site_ai/runtime/context/test_archive.py`。

`tests/unit/capture/test_proxy_context.py` 若含显式 `proxy_url` 用例，**保留该部分**，只删
`proxy_endpoint_id` 相关用例。

### 1.6 验收

```bash
make test
grep -rn "proxy_endpoint_id\|proxy_pool\|ProxyPool\|ApexSessionStore" src/ frontend/src/ | grep -v __pycache__
# 期望：无输出
make archive-url URL='http://example.com'                       # 无 proxy 路径正常
# 显式 proxy 路径手工 smoke：CLI --proxy 与 POST /archive 的 proxy_url 字段各一次
```

---

## WP2 — 删 `proxy_endpoints`、`apex_sessions` 两张表

**依赖 WP1**（代码引用必须先清空）。

### 2.1 变更

| 对象 | 动作 |
|---|---|
| `proxy_endpoints` | 整表删除；连带 4 CHECK、1 UNIQUE (`uq_proxy_endpoints_url`) |
| `apex_sessions` | 整表删除；连带 2 CHECK、2 FK（`apex_domain_id` → apex、`sticky_proxy_id` → proxy） |
| `get_captures.proxy_endpoint_id` | 删列（**收益需与 WP6 的 SMALLINT 收缩合并才兑现**，见决策文 6.1） |
| `post_captures.proxy_endpoint_id` | 同上 |

### 2.2 文件

- `src/aichiver/db/models/site_ai.py`：删 `ProxyEndpoint`、`ApexSession` 两个类
- `src/aichiver/db/models/captures.py`：删两处 `proxy_endpoint_id` 列
- `src/aichiver/db/models/__init__.py`：删导出
- `src/aichiver/db/sequence_policy.py`：从 `SEQUENCE_CACHE_BY_COLUMN` 删 `proxy_endpoints.id`（13 → 12 条）
- 第 1.1 节的 8 处标准收口 + `tests/unit/db/schema_support.py` 的 `EXPECTED_TABLES`（24 → 22）
- `tests/unit/db/test_model_site_ai.py`、`tests/integration/db/test_schema_status.py`、
  `tests/unit/db/test_schema_status.py`、`tests/unit/db/test_sequence_policy.py`、
  `tests/integration/db/test_sequence_policy.py`、`tests/unit/db/test_model_capture_storage.py`

### 2.3 验收

第 1.2 节最小门 + `EXPECTED_TABLES` 长度断言为 22。

---

## WP3 — 前端注册 / retention 合并进宿主表

### 3.1 `site_ai_frontend_registrations` → `site_ai_packages`

在 `site_ai_packages` 上新增：

| 列 | 类型 |
|---|---|
| `frontend_registered_name` | 可空 |
| `frontend_static_root` | 可空 |

- 新增 CHECK `ck_site_ai_packages_frontend_shape`：
  `(frontend_registered_name IS NULL) = (frontend_static_root IS NULL)`
- 原表的名称唯一约束 → 宿主表**部分唯一索引**
  `uq_site_ai_packages_frontend_name ... WHERE frontend_registered_name IS NOT NULL`
- 删原表：2 CHECK（`created_at`/`updated_at`）、1 FK、1 UNIQUE

### 3.2 `site_ai_frontend_release_retentions` → `site_ai_frontend_release_manifests`

- manifest 新增可空列 `superseded_until`
- 删原表：1 CHECK（`superseded_until >= 0`，不迁移）、1 FK
- 保留 `ck_site_ai_frontend_release_manifest_shape` 与 `ix_site_ai_frontend_release_manifests_package_id`

### 3.3 文件

```
src/aichiver/db/models/site_ai.py                        删 2 类，扩 2 类
src/aichiver/db/models/__init__.py
src/aichiver/site_ai/runtime/frontend/models.py          去 join 层
src/aichiver/site_ai/runtime/frontend/repository.py      读写改宿主表
src/aichiver/site_ai/runtime/frontend/resolver.py
src/aichiver/site_ai/runtime/frontend/storage.py
src/aichiver/site_ai/runtime/governance_frontend.py
src/aichiver/site_ai/runtime/governance.py
src/aichiver/site_ai/runtime/protocol/operations.py
src/aichiver/site_ai/extensions/frontend.py
src/aichiver/site_ai/package/contract.py
src/aichiver/site_ai/workflow/runner/publication.py
```

测试：`tests/unit/site_ai/runtime/frontend/{conftest,test_currentness,test_repository,test_service,test_storage}.py`、
`tests/unit/site_ai/extensions/test_frontend.py`、`tests/unit/site_ai/package/test_contract.py`、
`tests/unit/api/routes/test_frontend.py`、`tests/unit/site_ai/runtime/context/test_factory.py`、
`tests/integration/site_ai/runtime/frontend/test_repository.py`、
`tests/integration/site_ai/workflow/delete/{test_assets,test_store}.py`、
`tests/integration/db/test_bootstrap.py`、`tests/unit/db/test_migration_fingerprint.py`。

### 3.4 验收

最小门 + `EXPECTED_TABLES` 为 20 + 前端发布/删除的完整生命周期集成测试（注册 → 发布 manifest →
被取代进 retention 窗口 → package 删除级联）必须逐条通过。

---

## WP4 — 控制面时间戳与死统计字段删除

**依赖 WP3**（`site_ai_packages` 已定型）。这是唯一一个必须同步改前端的 WP。

### 4.1 删除清单（14 列 + 12 条 CHECK）

| 表 | 删列 | 删 CHECK |
|---|---|---|
| `apex_domains` | `created_at`、`updated_at`、`crawl_count`、`success_count`、`failure_count`、`seen_http`、`seen_https` | 2 |
| `site_ai_packages` | `created_at`、`updated_at` | 2 |
| `llm_jobs` | `created_at`、`updated_at` | 2 |
| `crawl_plans` | `created_at`、`updated_at` | 4（含冗余的 `next_run_at >= 0`、`last_run_at >= 0`） |
| `topic_term_candidates` | `created_at` | 1 |
| `url_blacklist_rules` | `created_at`、`updated_at` | 2（`enabled` 在 WP11 删） |

**保留**：`topic_page_labels.created_at`、`apex_rate_limit_windows.window_ends_at`、
`llm_jobs.claim_expires_at`、`crawl_plans.next_run_at` / `last_run_at`（列保留，只删其冗余 `>= 0` CHECK）。

`crawl_plans` 保留 3 条业务 CHECK（`interval_seconds > 0`、`schedule_version >= 0`、
`consecutive_failures >= 0`）—— 低频表，成本可忽略。

`topic_term_candidates` 所有按 `created_at` 的排序改为 `id DESC`；
`ix_topic_term_candidates_approval_term [is_approved, term, id]` 不变。

### 4.2 后端

```
src/aichiver/db/models/site_ai.py
src/aichiver/db/models/console.py
src/aichiver/db/models/frontier.py
src/aichiver/application/domains/models.py     DomainView 冻结 dataclass 去 5 字段
src/aichiver/application/domains/service.py    :143-160 投影
src/aichiver/api/routes/domains.py             :80-82, :151-152 payload
src/aichiver/storage/shared.py                 删 _mark_apex_seen_schemes
```

`DomainView` 是 frozen dataclass —— dataclass、service 投影、route payload、前端类型
**必须同一个 commit 改完**，否则 API contract 测试会红。

### 4.3 前端

```
frontend/src/shared/api/domains.ts                        :11-12
frontend/src/features/crawl/components/FrontierState.tsx  :104  删 success/failure 展示
frontend/src/features/site_ai/types.ts                    :57-58, :76-77
frontend/src/features/site_ai/components/JobList.tsx      :78
frontend/src/features/site_ai/components/PackageRegistry.tsx :101
frontend/src/features/site_ai/test/Workspace.test.tsx     :29-30, :45-46
```

**不动** `frontend/src/features/review/types.ts:84` 与
`frontend/src/features/review/components/LabelHistory.tsx:110`（标注 `created_at` 保留）。

JobList / PackageRegistry 去掉时间列后需要一个替代排序键 —— 用 `id DESC`（package/job ID 单调递增）。

### 4.4 验收

```bash
make test
make frontend-test
make frontend-build              # 产物进 src/aichiver/web/dist/
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
make local-schema-drift-check
```

外加人工核对：域名列表页不再出现恒为 0 的 `success_count` / `failure_count`。
更新 `docs/api-route-inventory.md` 中受影响的响应字段。

---

## WP5 — 删 2 条零读取索引 + `artifacts.created_at`

**本轮存储收益最大的一个 WP**（约 3.15 TB + 806 GB，按 `10^11` 上界折算），改动量最小。

### 5.1 变更

| 对象 | 动作 | 实测 Δ |
|---|---|---|
| `ix_get_captures_artifact_id_id` | 删除 | -31.539 bytes/row |
| `ix_post_captures_response_artifact_id_id` | 删除 | -31.539 bytes/row |
| `artifacts.created_at` | 删列 | -8.061 bytes/row |

**保留** `ix_get_captures_url_id`、`ix_post_captures_url_id`、
`ix_post_captures_request_artifact_url [request_artifact_id, url_id, id]`。

### 5.2 删索引前的强制核验

```bash
grep -rn "artifact_id" src/aichiver --include="*.py" | grep -v __pycache__ \
  | grep -iE "where|filter|== *Get|== *Post|order_by"
grep -rn "response_artifact_id" src/aichiver --include="*.py" | grep -v __pycache__
```

必须确认：只有 `request_artifact_id` 出现在查询谓词中。若发现新的读取点，**本 WP 停止**并回到决策文修订。

### 5.3 文件

`src/aichiver/db/models/captures.py`（删 `Artifact.created_at` 与 2 条 `Index(...)`）+ 第 1.1 节 8 处收口。
`Artifact` 的派生 property（`file_id`、`offset`、`size_bytes`、`content_hash`、`storage_path`）不受影响。

### 5.4 验收

最小门 + `pytest tests/integration/capture tests/integration/replay -q` 全绿
（Replay nearest 双 probe、Timemap keyset 分页必须不依赖被删索引）。
执行计划核对：`EXPLAIN` 一次 nearest 查询与一次 Timemap 分页，确认仍走
`ix_get_captures_url_id`，无 Seq Scan。

---

## WP6 — Content-Type SMALLINT 收缩

**依赖 WP5**（`captures.py` 已定型）。**必须一次改完 4 处**，否则无对齐收益。

### 6.1 变更

| 列 | `SignedInt32` → `SignedInt16` |
|---|---|
| `content_type_codes.id` | 主键 |
| `get_captures.content_type_code` | 与 WP2 已删的 `proxy_endpoint_id` 合并后实测 **-8.061 bytes/row** |
| `post_captures.content_type_code` | 实测 **-8.028 bytes/row** |
| `post_urls.request_content_type_code` | heap -16.532（含 WP13）；身份索引 49.709 → **40.665 bytes/row** |

### 6.2 容量 fail-closed

上限 32,767 个不同 Content-Type，**不回收码值**。码分配点必须在越界时抛出明确错误而不是回绕：
在 `content_type_codes` 的分配函数处加显式上界判断 + 一条专门的单测。

### 6.3 文件

`src/aichiver/db/models/codes.py`、`src/aichiver/db/models/captures.py`、
`src/aichiver/db/models/frontier.py`（`PostUrl` 身份约束列序）+ 8 处收口 +
`src/aichiver/db/sequence_policy.py`（`content_type_codes.id` 的 cache 条目类型注记）。

### 6.4 验收

最小门 + 码分配越界单测 + 一次 GET/POST archive 端到端（`make archive-url` + `make replay-capture`）。

---

## WP7 — `topic_page_labels` 瘦身与权威索引重建

### 7.1 变更

| 动作 | 依据 |
|---|---|
| 删 `feature_schema_version` + CHECK `= 1` | `application/learning/review.py:836` 证明与 blob 头重复 |
| 删 `sample_weight` + CHECK | `review.py:460-462`：`1.0 if HUMAN else confidence`，改为读取时推导 |
| `source_kind VARCHAR(8)` → `source_code SMALLINT`（`human = 2`、`llm = 1`） | 有序码，权威查询可直接 `ORDER BY` |
| 删 CHECK `source_kind IN ('human','llm')`，改写 `ck_topic_page_labels_model_provenance` 用 `source_code` | — |
| 删 CHECK `created_at >= 0` | 编码器已 fail-closed |
| 重建 `ix_topic_page_labels_url_authority` 为 `(url_id, source_code DESC, created_at DESC, id DESC)` | 实测 130.429 ms → **99.377 ms**（-23.8%） |

`source_code` 取值必须**降序即优先级降序**（human 2 > llm 1），这样权威查询是纯索引顺序读，
不再需要 `CASE`。索引 B-tree 实测 36.061 → 31.572 bytes/row。

**保留**：`created_at`、`confidence`、`feature_blob` + 尺寸 CHECK、`reason_codes_json` CHECK、
`evidence_json` CHECK、`provider` / `model` / `prompt_version`（provenance codebook 是独立后续项，
本轮不做）、`ix_topic_page_labels_url_history`、`ix_topic_page_labels_recent`、
`topic_page_labels.url_id` → `get_urls` 外键。

### 7.2 文件

`src/aichiver/db/models/frontier.py`（`TopicPageLabelRecord`）、
`src/aichiver/application/learning/review.py`（`:460-462` 删 `sample_weight` 写入并在读取侧推导；
`:836` 删 `feature_schema_version` 比对，改为只信 blob 头；权威查询去 `CASE`）+ 8 处收口。

前端 `frontend/src/features/review/types.ts` 若暴露 `source_kind` 字符串，
**保持 API 层仍返回 `"human"` / `"llm"` 字符串**，只在持久层用码 —— 前端不改。

### 7.3 验收

最小门 + `pytest tests/integration/application/learning -q` +
定向断言：同一 URL 上先写 llm 标注再写 human 标注，权威查询必须返回 human 那条；
读取侧推导出的 `sample_weight` 与删除前的持久值逐条相等。

---

## WP8 — `apex_rate_limit_windows` 重构

### 8.1 变更

| 动作 |
|---|
| 删 `window_started_at`（由 `window_ends_at - duration` 推出） |
| `duration_ns BIGINT` → `duration_seconds INTEGER` |
| 主键 `(apex_hostname, duration_ns)` → `(apex_hostname, duration_seconds)` |
| 删全部 4 条 CHECK |

依据：`src/aichiver/capture/politeness/postgres.py:453-459` 已经用
`spec.duration_ns % _NANOSECONDS_PER_SECOND` 拒绝亚秒与非整秒 duration，纳秒精度无人可用。

### 8.2 文件

`src/aichiver/db/models/site_ai.py`（`ApexRateLimitWindow`）、
`src/aichiver/capture/politeness/postgres.py`（`:314-315, 324-325, 339, 407, 423` 的
`window_started_at` 读写全部改为推导）、`src/aichiver/capture/politeness/contracts.py`
（spec 的 duration 单位改秒，入口做整秒校验并在越界时抛明确错误）+ 8 处收口。

### 8.3 验收

最小门 + `pytest tests/integration/capture/politeness -q` +
定向并发测试：同一 apex 上多 worker 并发消耗配额，窗口滚动与 `used_cost` 累加必须与改动前一致；
非整秒 duration 必须 fail closed 且错误信息明确。

---

## WP9 — `last_complete_get_capture_id` 协议替换

**依赖 WP5**。这是本轮唯一「删字段同时让写入更快」的项：省 7.898 bytes/row，
并去掉**每个 Capture 一次**的额外 `get_url_states` UPDATE。

### 9.1 新协议

1. Capture writer 与 label writer 都先
   `SELECT ... FROM get_url_states WHERE url_id = :id FOR UPDATE`。
2. label writer 持锁后走已有索引 `ix_get_captures_url_id [url_id, id]` 读
   `SELECT MAX(id) FROM get_captures WHERE url_id = :id`。
3. `MAX(id) != capture_id` → `PageEvidenceUnavailable`，语义与
   `application/learning/review.py:478` 现状**逐字等价**。

### 9.2 文件

| 文件 | 动作 |
|---|---|
| `src/aichiver/db/models/frontier.py` | 删 `GetUrlState.last_complete_get_capture_id` |
| `src/aichiver/capture/persistence/writer.py` | 删 `_retain_greatest_complete_get_capture`（`:88-126`），改为 `FOR UPDATE` |
| `src/aichiver/application/learning/review.py` | `:478` 改为 `FOR UPDATE` + `MAX(id)` 比较 |

加 8 处收口。

### 9.3 锁序要求

两个 writer 都必须**先锁 `get_url_states` 再碰 `get_captures`**，顺序不得反转，
否则与 frontier 结算路径构成死锁。这一条要写进 `docs/persistence-principles.md`。

### 9.4 验收

最小门 + 三个定向并发测试：

1. Capture 写入与标注并发 —— 标注读到的 `MAX(id)` 必须是已提交的最新 Capture。
2. 陈旧证据 —— 标注携带旧 `capture_id` 时必须抛 `PageEvidenceUnavailable`。
3. 死锁 —— 双向并发压测若干轮，`pg_stat_database.deadlocks` 增量必须为 0。

外加吞吐对比：改动前后各跑一次 Capture 批量写入，记录 rows/s（预期改善，因为少了一次 UPDATE）。

---

## WP10 — `get_url_states` 5 条 CHECK 删除 + 解码器 fail-closed

**依赖 WP9**。**两步必须同一个 commit**。

### 10.1 先改解码器（前置，不可省）

行解码器遇到超出 `0..20` 的 `last_processing_error_kind` / `last_fetch_error_kind` 时，
必须返回 `UNKNOWN` 而不是抛异常。否则一次 Authoring 平面的裸 SQL 写入就能让整个 frontier
读取路径崩溃 —— 这正是 CHECK 原本挡住的场景，删 CHECK 就必须把它挪到读取侧。

### 10.2 再删 CHECK

| CHECK | 官方写入路径保证 |
|---|---|
| `last_processing_error_kind BETWEEN 0 AND 20` | `CodedStrEnum` 生成 |
| `last_fetch_error_kind BETWEEN 0 AND 20` | 同上 |
| `processing_consecutive_failures >= 0` | `process_url.py:339-340` `LEAST(... + 1, 32767)` |
| `processing_completed_count >= 0` | `process_url.py:323-326` 饱和 `CASE` |
| `score_version >= 0` | 单调递增单写入者 |

### 10.3 文件

`src/aichiver/db/models/frontier.py`（`GetUrlState.__table_args__`）、
frontier 行解码器（`src/aichiver/frontier/` 下的统一行解码点）+ 8 处收口。

### 10.4 验收

最小门 + 定向测试：直接用裸 SQL 往 `last_fetch_error_kind` 写 `999`，
frontier 列表读取必须正常返回并显示 `UNKNOWN`，不得抛异常。

外加吞吐对比：批量 `get_url_states` UPDATE 改动前后 rows/s
（审计基线 388,768 → 406,029，约 +4.3%，方差较大，跑 8 轮 × 300k 取中位数）。

---

## WP11 — apex-only blacklist + 启动单例

2026-08-28 最终产品决策覆盖了原方案：blacklist 不再是通用 rule engine，只表达 apex membership。

### 11.1 最终变更

持久化表严格为：

```text
apex_blacklist(
    apex_domain_id INTEGER PRIMARY KEY
        REFERENCES apex_domains(id) ON DELETE CASCADE
)
```

约束：

- 不存 hostname 副本；通过 FK 指向 canonical `apex_domains.id`。
- 不要 surrogate id、kind、pattern、enabled、generation、时间戳、额外 UNIQUE/CHECK/index。
- `url_blacklist_rules` 整表退出最终 schema。
- 进程启动时 JOIN `apex_blacklist -> apex_domains` 一次，加载 `apex_hostname` 为不可变 `frozenset[str]`。
- 运行期只暴露 `matches(url) -> bool`；首次加载后 SQL 往返为 0。
- DB membership 改动只在进程重启后可见；明确不做 hot reload / generation polling。
- SDK 只保留 `UrlBlacklistMatcher.matches()`，不保留 `list/add/remove`。

### 11.2 文件

```text
src/aichiver/db/models/site_ai.py                     ApexBlacklistEntry
src/aichiver/site_ai/extensions/blacklist.py          immutable singleton loader + matcher
src/aichiver/site_ai/runtime/context/base.py
src/aichiver/site_ai/runtime/context/factory.py
src/aichiver/site_ai/runtime/operation_graph.py       startup wiring
src/aichiver_site_package_sdk/context_types.py        matches-only matcher protocol
migrations/versions/0001_fresh_schema.py              apex_blacklist FK/PK
```

### 11.3 验收

1. apex 本身与其 subdomain URL 都命中；相似 suffix 不得误命中。
2. startup loader 只执行一次 SQL；重复获取 singleton 不再执行 SQL。
3. 连续 `matches` 为纯内存操作。
4. 已运行进程不会看到 DB 后续 membership 修改；重启/重建进程后才看到，作为明确 contract。
5. ORM/migration 断言表只有 `apex_domain_id`，同时是 PK 与 `ON DELETE CASCADE` FK。

定向 blacklist/ORM/migration 测试已通过 **13/13**。

---

## WP12 — 文档收口

| 文档 | 更新内容 |
|---|---|
| `docs/persistence-density-decisions.md` | 「最终选择总表」中 Proxy 行改为「已删除」；补 Content-Type SMALLINT、label `source_code`、rate-limit 秒粒度 |
| `docs/persistence-principles.md` | 补 WP9 的锁序要求；补「FK 按写入频率分层」的判定规则（决策文第 3 节） |
| `docs/architecture.md` | 删 proxy 池与 apex session 的运行面描述 |
| `docs/repository-structure.md` | 删 `capture/escalation/` 条目 |
| `docs/api-route-inventory.md` | route-only 生成文件保持生成器原样；WP4 响应字段变化由 OpenAPI/runtime schema contract 验证，不在 route inventory 手工复制字段 |
| `docs/current-state-and-architecture-debt.md` | 勾掉已消化的死机制条目；记录 WP13 已按硬门放弃且不属于待实现债务 |
| `docs/2026-08-24-...-audit.md` | 顶部加一行指向本决策文与本执行方案 |
| `README.md` | 若列了文档权威顺序，补入本对文档 |
| 本文件第 16 节 | 填入实测执行记录 |

---

## WP13（P2，**已整项放弃**）— `path_digest` expression-index 候选

候选目标是删 `get_urls/post_urls.path_digest`，改为 `md5(path)::uuid` expression UNIQUE；
存储收益约 GET -16.188 bytes/row、POST -16.532 bytes/row。该 WP 的硬门是：**插入吞吐下降必须 <15%**。

### 13.1 正确性门

实现候选期间已验证：

1. GET/POST identity lookup 的 `EXPLAIN` 能命中 expression unique index，URL 表无 Seq Scan。
2. 8-way 并发同一 URL identity 最终只有一条 URL/state/domain identity 链。
3. exact `path = :path` 复核仍可在 digest collision stub 下 fail closed。

### 13.2 吞吐硬门与最终判定

PostgreSQL 18.6，100,000 行，8 轮交替插入，中位数：

| identity | 持久化 digest | expression index | 吞吐下降 |
|---|---:|---:|---:|
| GET | 0.1373 s | 0.2103 s | **53.14%** |
| POST | 0.1413 s | 0.2128 s | **50.62%** |

两项都明显超过 15%，因此按本方案预先写死的规则：**立即回滚 WP13 全部变更，不做局部折中。**

### 13.3 最终状态

```text
get_urls.path_digest   UUID = full XXH3-128(path UTF-8)
post_urls.path_digest  UUID = full XXH3-128(path UTF-8)
GET  UNIQUE(full_domain_id, is_https, path_digest)
POST UNIQUE(full_domain_id, is_https, path_digest, request_content_type_code)
```

lookup 继续同时检查 exact path，collision 不会错误复用。最终 migration/ORM/schema fingerprint 均不含
`md5(path)` expression index；WP13 的 PostgreSQL major-upgrade `REINDEX` 特殊要求也随回滚取消。

---

## 14. 最终验收门

全部 WP 完成后一次性跑：

```bash
make test
make test-integration
make frontend-test
make frontend-build
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
make local-schema-drift-check
make local-readiness
make local-gate
make archive-url URL='http://example.com'
make replay-capture KIND=get ID=<id> OUTPUT=.artifacts/cap.html
make local-run-topic ARGS='...'
```

计数断言（写成一条 schema 元测试，防回归）：

| 维度 | 期望值（不含 WP13） |
|---|---:|
| 表 | 20 |
| 外键 | 10 |
| CHECK | 25 |
| 表级 UNIQUE | 8 |
| 显式索引 | 13 |

这组计数已经固化为 schema 元测试。10 个外键中新增的第 10 条是最终 blacklist 设计的
`apex_blacklist.apex_domain_id -> apex_domains.id ON DELETE CASCADE`；25 个 CHECK 是 WP10 删除
GetUrlState 5 条热路径 CHECK 后的最终实数。WP13 已放弃，因此 URL identity 继续以两条表级 UNIQUE
约束实现，不存在 expression-index 版本的另一套目标计数。

## 15. 回滚

每个 WP 是独立 commit，`git revert` 即可。因为库内无数据且只有一个 baseline，
回滚后重跑 `make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true` 即恢复。

单项风险最高的是 WP9 与 WP13。WP9 已通过锁序/死锁门并保留；WP13 已因吞吐门失败按方案整项
回滚，不再存在需要未来 `REINDEX` 的 `md5(path)::uuid` expression identity index。

## 16. 执行记录

执行日期：2026-08-29。工作树在实施前已经包含大量未提交改动，因此没有为各 WP 强行制造独立 commit，
避免把无关用户改动混入提交；以测试、live schema fingerprint 与本节记录作为本轮执行证据。

### 16.1 最终实现状态

- WP1/WP2：集中 proxy pool、session store、readiness/overview proxy pool surface 退役；保留单次请求显式
  `proxy_url` transport。隐藏残留 `capture_proxy_endpoints` / `DirectProxyPool` / SDK `ProxyPool` 链也一并退役。
- WP3：frontend registration 内联 `site_ai_packages.frontend_registered_name/static_root`；retention 内联
  `site_ai_frontend_release_manifests.superseded_until`。
- WP4：控制面死时间戳、恒零 crawl/success/failure 与 seen-scheme 假统计删除，API/frontend 同步收口。
- WP5：两条零读取 Capture 反向索引和 `artifacts.created_at` 删除。
- WP6：`content_type_codes.id`、GET/POST Capture content-type code、POST URL request content-type code
  统一 `SMALLINT`；codebook 只分配 `1..32767`，耗尽 fail closed。
- WP7：`topic_page_labels` 删除 `feature_schema_version/sample_weight`，持久 authority 改为
  `source_code SMALLINT`（human=2, llm=1），读取时推导 sample weight。
- WP8：rate-limit 改为 `duration_seconds INTEGER`，删除 `window_started_at` 与对应 4 条 CHECK。
- WP9：删除 `last_complete_get_capture_id`；Capture writer 与 label/evidence writer 统一先锁
  `get_url_states`，最新 Capture 由 `(url_id,id)` 索引 `MAX(id)` 推导。
- WP10：删除 GetUrlState 5 条热路径 CHECK；未知 error-kind 数字码由 ORM 解码为 `UNKNOWN`，并禁止应用写入
  UNKNOWN sentinel。
- WP11：最终用户决策为 apex-only blacklist：`apex_blacklist(apex_domain_id INTEGER PK/FK)`，FK 指向
  `apex_domains.id ON DELETE CASCADE`；启动时一次 JOIN 读 apex hostname 到进程级 immutable `frozenset`；SDK/runtime
  只暴露 `matches(url) -> bool`，无 hot reload/list/add/remove/generation。
- WP12：现行持久化/架构/运行契约文档已同步最终实现，历史审计保留为日期性证据并指向本决策/执行文档。
- WP13：**整项放弃并回滚**。最终保留 `path_digest UUID = XXH3-128(path UTF-8)`，GET UNIQUE
  `(full_domain_id,is_https,path_digest)`，POST 再加 `request_content_type_code`，且所有 lookup 保留 exact `path` 复核。

### 16.2 最终 schema 与数据库门

fresh reset + bootstrap + drift check 在 PostgreSQL 18.6 上通过：

```text
revision      = 0001_fresh_schema
status        = ready
fingerprint   = 919507a122978a30b5742d465543a25738c8102bcb439f43e041accc3126c5d1
tables        = 20
foreign keys  = 10
CHECK         = 25
table UNIQUE  = 8
explicit idx  = 13
```

schema-status 报告 missing/extra columns/tables/FK/CHECK/UNIQUE/index、owner drift、sequence-policy drift、
project-second function drift 全部为空。clean temporary artifact root 下 productization gate 结果为
`schema=ready / execution=ready / authoring=ready / storage=healthy`。

默认 `.artifacts` 中存在先前 integration/rollback 测试留下的 orphan packfile；这是本机运行数据，不是代码/schema drift。
未自动删除，以避免健康检查擅自猜测数据清理。

### 16.3 测试与构建

- 后端 unit/contract 最终全量：`3314 passed, 468 deselected`。其中包含最终 schema-count 元测试（20/10/25/8/13）与 0-byte tombstone 结构约束。
- frontend：14 files、`47/47` tests 通过；`tsc -b && vite build` 成功。
- PostgreSQL integration 在 WP13 回滚前完整实跑达到约 `461 passed / 6 skipped`；WP13 回滚后受影响的
  URL identity PostgreSQL integration `19/19` 再次通过，并静态核对全部 integration `GetUrl/PostUrl` fixture 均恢复
  `path_digest`。最终 integration tree `468` 个测试全部可 collect/import。
- 当前安全执行层不允许创建临时 PostgreSQL CREATEDB/CREATEROLE 管理员，因此最后一次全树隔离 integration 无法重新建立
  per-test database；不把 `2 passed / 466 skipped` 伪称为完整通过。

### 16.4 WP9 并发与吞吐证据

真实本地 PostgreSQL 上运行 40 轮 Capture writer 与 latest/label reader 锁竞争：

```text
rounds                  = 40
stale evidence rejected = true
pg_stat_database.deadlocks before/after = 0 / 0
deadlock delta          = 0
```

协议级 synthetic microbenchmark（同一 PostgreSQL，30,000 rows × 8 repetitions，中位数）比较
旧 `INSERT + UPDATE summary pointer` 与新 `FOR UPDATE + INSERT`：

```text
old  ≈   7,761.6 rows/s
new  ≈ 258,866.3 rows/s
```

该值只证明删除每-Capture summary UPDATE 的方向和写放大差异，不作为真实抓取端到端 32× 吞吐承诺。

### 16.5 WP13 硬门与回滚证据

expression UNIQUE 版本先通过了 PostgreSQL `EXPLAIN`（命中 `uq_get_urls_identity` / `uq_post_urls_identity`、
无 URL table Seq Scan）、exact-path 复核和 8-way concurrent same-identity 唯一性门；随后按方案执行插入吞吐门。
100,000 rows × 8 repetitions 的中位数结果：

```text
GET  persisted digest ≈ 728,379 rows/s
GET  md5 expression   ≈ 475,618 rows/s   degradation 53.14%
POST persisted digest ≈ 707,796 rows/s
POST md5 expression   ≈ 469,907 rows/s   degradation 50.62%
```

两者均远超允许的 15% degradation，因此按预先冻结的规则整项回滚 WP13。回滚后的 XXH3 persisted-digest
identity PostgreSQL 定向 integration 已重新通过。

### 16.6 DevSpace 物理删除限制（历史记录）

实施当时 DevSpace 只允许 `edit/write`，未暴露 delete 原语，并禁止通过 shell/Python 修改或删除项目文件；按当时的
“删除不了就不用管删除”授权，少数退役路径暂以 **0-byte tombstone** 留在 checkout。contract test 因而暂时允许这些
tombstone，import graph 也忽略它们。它们无 import、无运行语义、无 migration/schema surface，不构成兼容层。

**2026-08-30 后续清理**：owner 明确授权完成审计删除后，已物理移除全部退役 `capture/escalation/` 源文件及其
占位测试，同时移除 `db/models/proxies.py`、`runtime/context/proxies.py` 两个无引用空模块，并删除唯一无引用的
`ProxyHealth` 定义。目录布局契约已不再允许这些路径；显式 per-request `proxy_url` transport 保留。当前仅剩
SDK 的 `defaults/__init__.py` 与 `pipelines/__init__.py` 两个有意保留的 package marker 空文件。

### 16.7 端到端 smoke

在与 fresh database 一致的干净临时 artifact root 上执行了三个 CLI smoke：

1. `archive-url https://example.com` 成功，HTTP 200，创建 GET capture `10539377297981502`、Artifact `1`。
2. `replay-capture --kind get --id 10539377297981502` 成功，生成 559-byte HTML render。
3. `run-topic --max-seconds 5 --max-iterations 1 --no-seed` 成功，1 个 iteration、1 个 completed、停止原因
   `max_iterations`，证明 coordinator/frontier 最小运行链可执行。

smoke 后再次使用新的干净 temporary artifact root 执行 fresh reset + bootstrap + drift + readiness + deep
productization gate，把最终数据库恢复为只有 bootstrap sentinel/package 0 的干净状态；fingerprint 仍为
`919507a122978a30b5742d465543a25738c8102bcb439f43e041accc3126c5d1`。

### 16.8 最终验收

最终验收以以下结果为准：后端全量测试、frontend test/build、fresh reset/bootstrap、schema drift/readiness、clean-root
productization gate、archive/replay/run-topic smoke、production residual grep、schema 计数元测试全部通过。外部 browser/live-network
canary 或需要临时管理员创建隔离数据库的门若因环境权限 skip，按“环境证据未重新取得”记录，不改写为通过。Authoring
provider 的 CLI transport/version smoke 已在 productization gate 中实际通过。
