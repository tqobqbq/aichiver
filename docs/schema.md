# 数据模型说明

## 如何使用本文

本文描述的是 WebArchiver 的目标数据模型，同时明确指出当前仓库里的三层现实：

- Alembic 迁移层已经声明了哪些表（见下方"迁移层完整表清单"）
- `src/webarchiver/db/models.py` 当前映射了哪些 ORM 模型（见下方"ORM 映射现状"表格）
- 主文档把哪些结构视为未来稳定契约

本文的核心价值在于：通过迁移层表清单和 ORM 映射现状表格，读者可以快速判断任何一张表属于"已存在且已映射"、"已存在但未映射"、还是"仅作为目标契约"。

因此，本文不是“ORM 已完全覆盖”的宣称。若要看当前偏差，请配合阅读 `docs/current-state-and-architecture-debt.md`。

## 当前对齐状态摘要

当前仓库里，至少存在以下几类差异：

- 初始 Alembic 迁移已经创建了多用户、工作区、令牌和审计相关表（已决策移除，见下方说明）
- `db/models.py` 当前更偏向抓取运行时、artifact、route package 和 trial staging 模型
- 历史 `script_routes` 表和 `src/webarchiver/routes/` 模块已经退休，主文档不再把它视为未来默认路由真相
- 迁移 0003 删除了旧 `crawl_jobs` 和 `crawl_frontier` 表；当前单 topic frontier 的调度状态由 `topic_frontier_states` 承载，`urls` 只保留 URL 身份与最新抓取摘要
- `db/enums.py` 中旧 `FrontierStatus`、`CrawlJobStatus` 枚举已清理

因此，后续实现若依赖某张表，需要先确认它属于：

- 已在迁移中存在并已被 ORM 映射
- 已在迁移中存在但尚未被 ORM 完整映射
- 仅作为目标契约存在，尚需补齐

## 身份与授权（已移除）

以下表在 Alembic 初始迁移中存在，但已决策不作为项目目标保留：

- `users`
- `workspaces`
- `workspace_members`
- `plan_limits`
- `access_tokens`
- `audit_logs`

这些表已由迁移 `0009_cleanup_identity_workspace_schema` 清理移除。项目不需要多用户多工作区模型。

## 代码表

### `scheme_codes`

协议整数码，例如 `http`、`https`。

### `request_method_codes`

请求方法整数码，例如 `get`、`post`。

### `content_type_codes`

内容类型整数码。

这些表已经稳定，是脚本和平台共享的基础字典。

## 域名与 URL

### `apex_domains`

按 apex hostname 聚合统计、冷却和未来域级策略。

### `full_domains`

指向 `apex_domains` 的完整域名表；apex 域名的 `subdomain` 为 `NULL`。

### `urls`

统一 URL 表。唯一性基于：

- `full_domain_id`
- `scheme_code`
- `method_code`
- `path`

其中 `path` 包含 query，不包含 fragment。

### 当前状态说明

- 目标模型继续保留这一组合。
- 迁移和 ORM 都已经围绕该模型工作。
- 身份与工作区模型已决策移除；迁移 `0009_cleanup_identity_workspace_schema` 已删除旧 `workspace_id` / `user_id` / reviewer 外键残留。

## 脚本登记与治理

### `crawler_scripts`

最小脚本登记表，记录：

- 脚本路径
- 状态
- 审核时间与审核说明
- 是否 active

### `script_trials`

脚本 trial 执行记录，记录：

- `capture_kind`
- `capture_id`
- `ddl_mode`
- `success`
- `self_validation_passed`
- `validation_report_json`

### `generated_script_runs`

AI 生成脚本流水线的审计记录。每次 `POST /api/generated-scripts` 收到至少一个带非空 `url` 的 sample，并完成可选 deterministic `site_structure` enrichment、sample summarization、profile、generate、register、evaluate 后，平台会写入一条 run 记录并在响应中返回 `run_id`。

该表记录：

- `script_id`
- provider / pipeline stage / status
- 模型 lineage：`model`、`provider_id`、`provider_name`、`base_url`、`wire_api`
- `acceptance_status` 与 `acceptance_reason`
- `samples_json`（保存送入 profile / generate 的增强 samples，可包含 `site_structure` 和 `ai_summary`）
- `sample_summaries_json`
- `profile_json`
- `generation_json`
- `evaluation_json`
- `registration_json`
- `lineage_json`

API key、token、password 等 secret 不进入 `lineage_json`。操作员可通过 `GET /api/generated-scripts/runs/{run_id}` 查询该次生成的公开审计证据；`GET /api/generated-scripts/runs` 的列表摘要会在存在有效 generation `extraction_schema` 时返回 `extraction_schema_summary`，在 samples 携带 HTML/text 结构化证据时返回 `site_structure_summary`，并在 evaluation 携带 benchmark scoring 时返回 `benchmark_score_summary`。

### `generated_script_run_benchmarks`

AI 生成脚本 run 的逐 URL benchmark evidence。`GeneratedScriptWorkflow` 评估 trial URLs 后，平台会把 `evaluation.trial_results` 拆成独立行，便于后续统计、筛选和 acceptance scoring。

该表记录：

- `run_id`
- `trial_index`
- `url`
- `success`
- `capture_kind`
- `capture_id`
- `error_kind`
- `error`
- `result_json`

### `generated_script_run_prompts`

AI 生成脚本 run 使用的 prompt/schema 版本证据。provider 返回 page-summary/profile/generate 阶段的 prompt metadata 后，平台会把它拆成独立行，避免只靠代码里的硬编码 prompt 推断历史 run 的行为。

该表记录：

- `run_id`
- `stage`
- `prompt_key`
- `prompt_version`
- `schema_name`
- `instructions`
- `response_schema_json`

### `generated_script_benchmark_datasets`

可复用的 generated-script benchmark URL 集。操作员或后续自动采样流程可以把一组代表性 URL 保存为 dataset，然后在 `POST /api/generated-scripts` 中通过 `benchmark_dataset_id` 复用它们作为 trial URLs。每个 dataset 必须包含至少一个非空 URL。带 `expected_capture_kind` 的 URL 会参与 benchmark scoring；URL metadata 也可以包含 `expected_fields`，用于比较 generated capture result 中的 structured fields；metadata 还可以包含 `extraction_schema`，使用 `ExtractionSchema` 的 key fields 或 required fields 检查 structured fields 是否填充；metadata 也可以包含 `site_structure_expectations`，用于检查 trial result 返回的 `site_structure` / `site_structure_summary` 是否满足 DOM 深度、链接数、重复块、分页、auth-wall 和内容线索阈值。评分结果会把 `benchmark_score`、逐 URL `benchmark_expectation` 和更新后的 `acceptance` 保存在 generated run evaluation JSON 中。

该表记录：

- `name`
- `description`
- `apex_domain`
- `source`
- `metadata_json`

### `generated_script_benchmark_urls`

benchmark dataset 的逐 URL 记录。

该表记录：

- `dataset_id`
- `url`
- `expected_capture_kind`
- `metadata_json`（可包含 `expected_fields`、`extraction_schema` 或 `site_structure_expectations`）

### `domain_route_packages`

受治理 route package 的注册与版本状态。

### `route_package_trial_runs`

route package 的 trial run 生命周期记录，包括：

- `schema_name`
- `artifact_namespace`
- `max_trial_urls`
- `executed_url_count`
- `successful_url_count`
- `failed_url_count`
- `acceptance_status`
- `acceptance_reason`
- `promotion_policy`
- promotion / rejection 时间

### `route_package_blocked_urls`

配额耗尽或延后释放的 URL 列表。

## 历史或过渡路由表

### `script_routes`

这张表和 `src/webarchiver/routes/` 目录来自更早的 DB-backed routing 方向。

当前对它的判定是：

- 表已由迁移 `0010_drop_script_routes` 删除
- ORM 映射已删除
- `src/webarchiver/routes/` runtime 已删除
- 它不再代表主文档的未来默认路由真相

后续实现不应继续使用它；新的路由能力应落在 governed route package selection 或未来显式 route package manifest 上。

## Artifact

### `get_artifacts`

保存响应 artifact，以 `(size_bytes, content_hash)` 为复用索引。

### `post_artifacts`

保存 POST 请求体 artifact，也以 `(size_bytes, content_hash)` 为复用索引。

## Capture

### `get_captures`

GET 抓取记录，指向：

- `url_id`
- `script_id`
- `artifact_id`
- `content_type_code`
- headers / final URL
- session reuse 上下文

### `post_captures`

POST 抓取记录，指向：

- `url_id`
- `script_id`
- `request_artifact_id`
- `response_artifact_id`
- `content_type_code`
- headers / final URL
- session reuse 上下文

### `capture_search_documents`

持久搜索文档表。`python3 -m webarchiver.main search-reindex` 会从最近的 GET / POST capture、关联 URL 和响应 artifact 预览生成或更新该表。

该表记录：

- `capture_kind`
- `capture_id`
- `url_id`
- `final_url`
- `original_url`
- `http_status`
- `captured_at`
- `document`
- `indexed_fields_json`
- `content_hash`

`GET /api/search` 有索引命中时使用该表返回 `search_source: "index"`、`matched_fields`、`rank` 和 `snippet`；没有索引命中时保留运行时扫描 fallback。`rank` 基于命中字段权重，URL 和错误字段高于响应体预览，排序再按 capture 时间回退。

## 迭代抓取状态

当前不使用完整持久化 frontier 队列表。调度真相拆成三层：

- `urls`：URL 身份与最新抓取摘要
- `apex_domains`：域名健康、冷却和预算状态
- `topic_frontier_states`：单 topic frontier 的持久调度状态表

### `urls` 表保留的最新抓取摘要字段

- `last_attempted_at`
- `last_success_at`
- `last_capture_id`
- `last_http_status`
- `last_error_kind`
- `consecutive_failures`

这些字段描述 URL 的最近正式抓取结果，不表达“为什么当前被压制”“下一次 retry/revisit 何时释放”或 topic-specific score。

### `topic_frontier_states`

单 topic frontier 的持久调度状态表。它不是持久化队列表，而是每个 URL 的 current frontier-state surface；运行时仍根据它、`urls` 和 `apex_domains` 计算投影。

该表记录：

- `url_id`
- `discovered_at`
- `discovery_depth`
- `discovery_source_url_id`
- `discovery_source_capture_kind`
- `discovery_source_capture_id`
- `crawl_status`
- `priority_score`
- `topic_score`
- `uncertainty_score`
- `score_breakdown_json`
- `suppression_reason`
- `retry_after`
- `revisit_after`
- `last_selected_at`
- `selected_count`
- `success_count`
- `failure_count`
- `last_render_mode`
- `last_content_signature`
- `duplicate_cluster_key`
- `metadata_json`

`FrontierRunner` 查询 `urls`、`full_domains`、`apex_domains` 和 `topic_frontier_states`，结合域名 cooldown/quota、路径启发式与持久 topic frontier state 计算每个 URL 的 eligibility 状态。选中 URL 后会更新 `last_selected_at` / `selected_count`；正式抓取成功后转入 `revisit` 并设置 `revisit_after`；正式抓取失败后转入 `retry` 并设置 `retry_after`。

### `frontier_decision_audits`

`POST /api/frontier/run-next` 的持久决策审计表。它不是新的 frontier 队列表，也不是完整 lease/job 表；它保存每次 run-next 的投影摘要、选中 URL 和执行结果，为后续持久 job lease / recovery 设计提供证据接口。

该表记录：

- `decision_kind`
- `status`
- `reason`
- `selected_url_id`
- `selected_url`
- `selected_status`
- `decision_json`
- `counts_json`
- `result_json`
- `created_at`

### `frontier_leases`

迁移 0019 新增。`POST /api/frontier/run-next` 选中 URL 后写入该表，记录本次同步 lease claim、过期时间、完成状态和结果 payload。`POST /api/frontier/leases/expire-stale` 会把过期但仍处于 `claimed` 的记录标为 `expired`，并在 `result_json` 写入 `lease_expired` 证据。它是当前 run-next synchronous lease lifecycle 的持久证据，不是完整异步 job queue、reclaim scheduler 或 worker recovery 实现。

该表记录：

- `url_id`
- `url`
- `lease_token`
- `status`
- `expires_at`
- `finished_at`
- `result_json`
- `created_at`

### 历史说明

迁移 0001 曾创建 `crawl_frontier` 和 `crawl_jobs` 表，迁移 0003 有意删除了它们。当前重新引入的是更窄的 `topic_frontier_states`，只服务单 topic frontier，不恢复旧的通用队列/任务模型。`db/enums.py` 中的旧 `FrontierStatus`、`CrawlJobStatus` 枚举已经移除。

### `crawl_jobs`

已删除。旧 `GET /api/crawl-jobs` 空列表占位 API 也已删除。后续如需 crawl job 概念，应重新设计而非恢复旧表。

## 浏览器会话与导入

### `browser_sessions`

浏览器扩展记录会话。

### `browser_session_events`

时间窗口采集事件与幂等 client event ID。

### `session_credentials`

加密的会话材料，附带允许域名、过期、撤销和最近使用信息。

## 迁移层完整表清单

### 初始迁移 (0001)

身份与授权：`users`、`workspaces`、`workspace_members`、`plan_limits`、`access_tokens`、`audit_logs`

代码表：`scheme_codes`、`request_method_codes`、`content_type_codes`

域名与 URL：`apex_domains`、`full_domains`、`urls`

脚本与 trial：`crawler_scripts`、`script_trials`

AI 生成审计：`generated_script_runs`（迁移 0011 新增）、`generated_script_run_benchmarks`（迁移 0012 新增）、`generated_script_run_prompts`（迁移 0013 新增）、`generated_script_benchmark_datasets` / `generated_script_benchmark_urls`（迁移 0014 新增）、`sample_summaries_json`（迁移 0016 新增）

Frontier 决策审计：`frontier_decision_audits`（迁移 0018 新增）

Frontier lease 生命周期：`frontier_leases`（迁移 0019 新增）

单 topic frontier 状态：`topic_frontier_states`（迁移 0024 新增）

Artifact：`get_artifacts`、`post_artifacts`

Capture：`get_captures`、`post_captures`

会话与导入：`browser_sessions`、`browser_session_events`、`session_credentials`

调度占位：`crawl_jobs`、`crawl_frontier`（已被迁移 0003 删除）

### 后续迁移

0002：`script_routes`（历史 DB-backed route 方向）

0003：删除旧 `crawl_jobs`、`crawl_frontier`

0005：`domain_route_packages`

0006：`route_package_trial_runs`、`route_package_blocked_urls`

0007：将 `domain_route_packages.status='reviewed'` 数据迁移为 `validated`

0008：将 `script_status` 枚举值 `reviewed` 迁移为 `validated`

0009：删除身份/工作区表，清理核心运行表上的 `workspace_id` / `user_id` / reviewer 遗留列

0010：删除历史 `script_routes` 表

0011：新增 `generated_script_runs`，持久化 generated-script AI 流水线的 samples、模型输出、acceptance 和模型 lineage

0012：新增 `generated_script_run_benchmarks`，持久化 generated-script run 的逐 URL benchmark evidence

0013：新增 `generated_script_run_prompts`，持久化 generated-script run 使用的 prompt/schema version evidence

0014：新增 `generated_script_benchmark_datasets` 和 `generated_script_benchmark_urls`，持久化可复用 benchmark URL 集

0015：为 `route_package_trial_runs` 新增 successful / failed URL counts 与 acceptance 状态字段，支撑 route package trial promotion 门禁

0016：为 `generated_script_runs` 新增 `sample_summaries_json`，持久化可选 page-summary 前置阶段的逐 sample 审计证据

0017：新增 `capture_search_documents`，持久化 capture 搜索索引文档

0018：新增 `frontier_decision_audits`，持久化 run-next decision audit

0019：新增 `frontier_leases`，记录同步 run-next lease 生命周期

0024：新增 `topic_frontier_states`，记录当前单 topic frontier 的持久调度状态

### ORM 映射现状

| 迁移中的表 | ORM 映射 | 说明 |
|-----------|---------|------|
| `users` | 否 | 已删除 |
| `workspaces` | 否 | 已删除 |
| `workspace_members` | 否 | 已删除 |
| `plan_limits` | 否 | 已删除 |
| `access_tokens` | 否 | 已删除 |
| `audit_logs` | 否 | 已删除 |
| `scheme_codes` | 是 | |
| `request_method_codes` | 是 | |
| `content_type_codes` | 是 | |
| `apex_domains` | 是 | |
| `full_domains` | 是 | |
| `urls` | 是 | |
| `crawler_scripts` | 是 | |
| `script_trials` | 是 | |
| `generated_script_runs` | 是 | |
| `generated_script_run_benchmarks` | 是 | |
| `generated_script_run_prompts` | 是 | |
| `generated_script_benchmark_datasets` | 是 | |
| `generated_script_benchmark_urls` | 是 | |
| `capture_search_documents` | 是 | |
| `frontier_decision_audits` | 是 | |
| `frontier_leases` | 是 | |
| `topic_frontier_states` | 是 | 单 topic frontier 的持久调度状态表 |
| `get_artifacts` | 是 | |
| `post_artifacts` | 是 | |
| `get_captures` | 是 | |
| `post_captures` | 是 | |
| `browser_sessions` | 是 | |
| `browser_session_events` | 是 | |
| `session_credentials` | 是 | |
| `crawl_jobs` | 否 | 已删除，枚举为历史残留 |
| `crawl_frontier` | 否 | 已删除，当前不恢复旧通用 frontier 队列表 |
| `script_routes` | 否 | 历史方向，已删除 |
| `domain_route_packages` | 是 | |
| `route_package_trial_runs` | 是 | |
| `route_package_blocked_urls` | 是 | |

## 后续实现时的 schema 判断规则

1. 先确认这张表属于目标契约、迁移事实还是 ORM 事实。
2. 不要把“迁移里存在”误写成“业务层已经可用”。
3. 不要把历史 `script_routes` 方向重新包装成默认未来方向。
4. 新增表或改表时，必须同步更新迁移、ORM、主文档和相关 API/测试。
