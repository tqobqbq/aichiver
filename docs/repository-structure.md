# 仓库结构说明

本文只说明目录所有权、规范入口和仍需防止回流的旧边界，不维护完整文件清单。判断“目标已经实现，还是仍属架构债务”时，同时阅读 `docs/current-state-and-architecture-debt.md`。

## 文档层级

需求或实现发生冲突时，按以下顺序解释；用户明确指定的需求高于仓库文档：

1. `docs/requirements-and-framework.md`
2. `docs/architecture.md`
3. `docs/persistence-principles.md`
4. `docs/repository-structure.md`（本文）

README 只提供入口。`docs/current-state-and-architecture-debt.md` 记录事实和差距，领域契约细化各自边界；二者都不能覆盖上述权威顺序。历史设计、研究和逐轮评测由 Git 保存，不具有规范效力。

代码与这些权威文档冲突时，先记录冲突并确认是实现债务还是文档过时，不用历史文档静默改变当前需求。

## 顶层目录

| 路径 | 所有权 |
|---|---|
| `src/webarchiver/` | Python 平台内核：API、编排、持久化、调度、治理和可复用运行时 |
| `frontend/` | React 19 + TypeScript + Vite 运维控制台源码 |
| `scripts/` | 动态加载的手写、生成和受治理站点脚本；不是平台源码 |
| `migrations/` | Alembic schema 历史；当前 head 为 `0106_unix_json_times` |
| `tests/` | 单元、集成、架构边界和文档契约测试 |
| `config/` | 版本化的运行策略配置 |
| `docs/` | 当前契约、领域说明、精简研究结论和可复现 benchmark |

## 平台内核

### `src/webarchiver/api/`

FastAPI 的 HTTP 边界，只负责参数/依赖、调用领域入口和响应整形。已挂载路由以 `src/webarchiver/api/app.py` 为准，不能由“存在某个 routes 文件”推断 API 已上线。

`src/webarchiver/api/runtime.py` 是组合根；领域 adapter 分在 `runtime_search.py`、`runtime_scripts.py`、`runtime_review.py`、`runtime_site_ai.py`，审核数据组装在 `review_dossier.py`。抓取策略、DDL gate 和 package 状态转移不应进入 API 层。

根路由还负责控制台静态资源：存在 `src/webarchiver/web/dist/index.html` 时提供构建产物，并从 `/assets` 提供资源；未构建时仅显示提示页，JSON API 仍可使用。

### `src/webarchiver/cli/`

命令行适配边界，负责 parser、输出脱敏、gate/smoke 和 operator/workflow 命令。`src/webarchiver/main.py` 只做薄分派；业务编排仍调用 `application/`，不在 CLI handler 中复制。

### `src/webarchiver/application/`

跨模块工作流和服务编排的规范位置。主要分组如下：

- 归档与回放证据：`archive_service.py`、`capture_manifest.py`、`capture_replay_interpretation.py`、`capture_revisit_profile.py`
- 脚本执行：`script_execution.py`、`script_execution_types.py`、`script_doctor.py`、`worker_preflight.py`
- frontier 与主动计划：`frontier.py`、`sweep_frontier.py`、`crawl_pool.py`、`frontier_feedback.py`、`crawl_plans.py`、`plan_scheduler.py`
- 存储运维：`artifact_storage_inventory.py`、`artifact_storage_health.py`、`artifact_storage_cleanup.py`、`src/webarchiver/application/storage_lifecycle.py`
- 主题和评测：`topic_active_learning.py`、`topic_review_payloads.py`、`generated_benchmark_payloads.py`、`generated_benchmark_examples.py`、`generated_benchmark_quality.py`、`generated_benchmarks.py`

新编排优先放这里；构件目录不应再形成第二套工作流入口。

### `src/webarchiver/db/`

SQLAlchemy metadata、session、codebook、bootstrap 和 schema 检查边界：

- `model_base.py` 定义共享 Base/session 原语，`models.py` 聚合全部 ORM metadata
- `model_codes.py` 保存 codebook、crawler script 和 trial
- `model_captures.py` 保存 Artifact、GET/POST capture 和 request body 事实；回放直接查询这些关系，不定义派生 URL-key projection
- `model_frontier.py` 保存 domain、GET/POST URL、topic/sweep 和 crawl plan 事实
- `model_site_ai.py` 保存站点 package、record view、session/proxy/credential 事实
- `model_console.py` 定义 `runtime_settings`、`llm_jobs`、`human_labels`

业务编排不放在数据库层。迁移真相由 `migrations/versions/`、当前 ORM metadata 和 `schema_status.py` 共同约束。

### 抓取、发现与存储构件

- `src/webarchiver/capture/`：HTTP/Playwright 抓取、网络策略、升级链和 per-apex 礼貌限速
- `src/webarchiver/parsing/`：HTML、链接、metadata 等解析
- `src/webarchiver/storage/`：内容寻址 Artifact 与本地 packfile backend
- `src/webarchiver/candidate_discovery/`：候选抽取、硬门、评分、概率准入、fast feedback；不维护 source-target graph
- `src/webarchiver/scheduler/`：domain/URL identity 共享原语；sweep 与 plan 编排仍在 `application/`
- `src/webarchiver/scoring/`：主题与链接/页面评分构件
- `src/webarchiver/g2_benchmarks/`：WebKB、WPT URL 和 readable-text 数据集评测；生产运行时不依赖它

### `src/webarchiver/replay/`

只依赖持久证据的 replay/Memento 构件。入口按职责分为 `capture_lookup.py`、`dependency_index.py`、`memento.py`、`memento_formats.py`、`memento_http.py`、`memento_service.py`、`readiness_profiles.py`，以及 render context/rewriter。存储写入与回放读取共用顶层 `webarchiver/url_identity.py` 的 wire-URL 规则。`capture_lookup.py` 直接从 URL 与 GET/POST capture/Artifact 关系选择归档，不维护派生 replay projection；HTTP 查询参数仍由 `api/routes_replay.py` 处理。

### `src/webarchiver/route_packages/` 与 `src/webarchiver/worker/`

`src/webarchiver/route_packages/` 只承载通用的 `manifest.py`、`trial_staging.py` 和 `lifecycle.py`；站点特有生成、codec 和 review 规则仍属于 `site_ai/`。

`src/webarchiver/worker/` 是 trial package 的受限子进程边界，负责 contract serialization、timeout、resource limit 和 trial schema binding。它提供数据库角色/进程隔离，不等于完整 hostile-code sandbox。

### `src/webarchiver/script_runtime/` 与 `src/webarchiver/script_api/`

`script_runtime/` 是动态脚本契约的实现位置：`loader.py`、`context.py`、`helpers.py`、`templates.py`、`capabilities.py`、gateway、routing 和自定义表 helper。`script_api/__init__.py` 是脚本可导入的稳定薄封装，不承载独立业务逻辑。

动态脚本本身继续放在 `scripts/`。新增 capability 或 hook 必须同时更新 runtime、模板、文档与测试；兼容入口应明确标注范围。

### `src/webarchiver/site_ai/`

主线三的站点 AI 生命周期都归此目录：仓库外 run draft、生成/重写、package 物化、trial、codec、record view、review、晋升和 MCP 工具。为了便于定位，保留以下稳定所有权锚点；这不是完整清单：

- 生成与包：`generation_inputs.py`、`generation_payloads.py`、`generation_workflow.py`、`package_paths.py`、`package_lineage.py`、`package_io.py`、`package_materialization.py`、`round_trip_samples.py`、`agent_run_config.py`、`package_promotion.py`、`package_crawlers.py`、`package_migration.py`
- 治理与 codec：`trial_governance.py`、`package_governance.py`、`review_governance.py`、`codec_governance.py`、`codec_governance_meta.py`、`codec_governance_validation.py`、`codec_loader.py`、`historical_acceptance.py`
- 执行与工具：`execution.py`、`execution_assertions.py`、`tool_queries_support.py`、`tool_queries_apex.py`、`tool_queries_sql.py`、`tool_catalog.py`、`tool_codec.py`、`tools.py`

主动计划的规范实现是 `application/crawl_plans.py`；不要在 `site_ai/` 中恢复一套平行 scheduler。

### `src/webarchiver/ai/`

跨主线的 LLM/ML 构件，包括 CLI agent runtime、生成能力策略、prompt、错误/缓存和 frontier 在线模型。站点 package 生命周期属于 `site_ai/`，`ai/` 不反向依赖它。历史 HTTP provider 栈已经删除；当前生成后端是 CLI agent loop。

### `src/webarchiver/search/` 与 `src/webarchiver/extract/`

search 是 metadata-only：只查询 URL、状态和 capture 元数据，不维护内容正文索引表或正文索引 worker。extract 提供 readable text、schema 和 validation 构件。二者都是产品能力包，不是编排层。

### 根级模块

根级 `src/webarchiver/*.py` 只保留 `main.py`、`settings.py`、`paths.py`、`http_content_type.py`、`runtime_safety.py` 和包初始化。新 orchestration 不应回到根级。

## 前端与静态产物

`frontend/` 是控制台唯一源码目录。`frontend/vite.config.ts` 把生产构建输出到 `src/webarchiver/web/dist`；后者是生成产物目录，不是模板、CSS 或 JavaScript 源目录。

常用入口为 `make frontend-install`、`make frontend-build`、`make frontend-dev`、`make frontend-test`。前端测试没有并入默认 `make test`。

## 动态脚本

`scripts/domain/` 保存手写/基线脚本，`scripts/system/` 保存共享基类与契约，`scripts/generated/` 是本机生成输出，`scripts/site_packages/<script_id>/` 是受治理 route package 运行目录。生成产物默认不作为平台源码提交。

脚本契约的规范入口是 `src/webarchiver/script_runtime/loader.py`、`src/webarchiver/script_runtime/context.py`、`src/webarchiver/script_runtime/helpers.py`、`src/webarchiver/script_runtime/templates.py`、`src/webarchiver/script_runtime/capabilities.py` 及 `scripts/system/script_contract.py`。

## 已删除边界

以下仅用于阻止旧设计回流，不再保留详细墓碑：

- DB-backed `script_routes`、`src/webarchiver/routes/` 和 `/api/router` 已删除
- `routes_workspaces.py` 已删除；多用户/多工作区不是当前能力
- `routes_extractors.py` stub 已删除；不能把文件名或旧文档当作已挂载 API
- `src/webarchiver/auth/` 已删除，历史认证辅助模块已经删除
- `src/webarchiver/ingest/` 与浏览器扩展已删除；`routes_plugin.py` 当前也不宣称 browser ingest 支持

API 真相以 `src/webarchiver/api/app.py` 的挂载列表为准。图能力的空边界和准入条件见 `docs/graph-boundary.md`。

## 放置规则

1. 跨模块编排放 `application/`，HTTP adapter 放 `api/`。
2. 可复用抓取、解析、回放、存储逻辑放对应构件目录。
3. 通用 package 生命周期放 `route_packages/`；站点 AI 策略放 `site_ai/`。
4. 动态脚本放 `scripts/`，不要回迁到 `src/`。
5. 新持久事实先明确所属 ORM 模型与迁移，不在脚本中绕过治理创建平台表。
6. 兼容别名必须有明确消费者和删除条件。
7. 新增入口时同步更新本文、相关领域文档和边界测试。

## 最短阅读路径

`README.md` -> `docs/requirements-and-framework.md` -> `docs/architecture.md` -> `docs/persistence-principles.md` -> 本文 -> `docs/current-state-and-architecture-debt.md` -> `src/webarchiver/api/app.py` -> `src/webarchiver/application/` -> `src/webarchiver/route_packages/` -> `src/webarchiver/worker/` -> `scripts/`。
