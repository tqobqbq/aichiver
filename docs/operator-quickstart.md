# 操作员快速开始

本文是当前仓库最短的运维与验证路径。它同时说明目标系统怎么用，以及当前实现哪些地方仍处于过渡状态。

## 你现在操作的是什么系统

WebArchiver 当前是一个脚本优先的归档抓取系统：

- 平台负责路由选择、治理、队列和可观测性
- 脚本或路由包负责抓取、持久化、发现新 URL、渲染
- trial route package 可以在受限 worker 中执行
- 正式渲染统一通过 `render_view(capture_id)`

## 启动前准备

常用操作也可以通过 Makefile 执行：

- `make test`
- `make productize`
- `make postgres-up`
- `make app-up`
- `make compose-config`
- `make migrate`
- `make bootstrap`
- `make readiness`
- `make ai-status`
- `make ai-smoke`
- `make gate`
- `make secret`

### 1. 配置数据库

默认数据库 URL 来自 `WEBARCHIVER_DATABASE_URL`，本地默认值在 `src/webarchiver/settings.py` 中。

本地可以先启动仓库内提供的 PostgreSQL：

```bash
docker compose up -d postgres
```

如果要同时启动应用容器，可运行：

```bash
docker compose up --build app
```

`app` 服务会等待 PostgreSQL healthcheck 通过，启动前运行 `alembic upgrade head`，然后执行 `webarchiver serve`。当前 compose 主要是本地产品化验证入口；生产环境仍应替换默认数据库密码、密钥和 artifact storage 配置。
compose 会把 `${CODEX_HOME:-/root/.codex}` 只读挂载到容器内 `/root/.codex`，以便容器使用现有 Codex 配置和 `auth.json`。如果 Codex 配置不在默认位置，先在 `.env` 中设置 `CODEX_HOME`。
默认 host 端口是 8000；如果本机已占用，可设置 `WEBARCHIVER_HTTP_PORT=18000` 后再启动 compose。

环境变量可从 `.env.example` 复制后按环境修改。生产或共享环境必须替换默认数据库密码和 `WEBARCHIVER_SECRET_KEY`。
可用下面的命令生成 `WEBARCHIVER_SECRET_KEY`：

```bash
python3 -m webarchiver.main generate-secret-key
```

先应用迁移：

```bash
alembic upgrade head
```

### 2. 准备配置

常用环境变量：

- `WEBARCHIVER_DATABASE_URL`
- `WEBARCHIVER_TRIAL_DATABASE_URL`
- `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION`
- `WEBARCHIVER_TRIAL_DB_ROLE_NAME`
- `WEBARCHIVER_SECRET_KEY`
- `WEBARCHIVER_LOCAL_ARTIFACT_ROOT`
- `WEBARCHIVER_SCRIPTS_ROOT`
- `WEBARCHIVER_ROUTER_FILE_PATH`
- `WEBARCHIVER_WORKER_MEMORY_LIMIT_MB`

### AI specialization provider

Generated script specialization can use a Codex/OpenAI-compatible Responses API provider for site profiling, script-plan generation, and page-summary analysis.

Configuration:

- `WEBARCHIVER_CODEX_CONFIG_PATH` - optional path to a Codex-compatible `config.toml`; defaults to `/root/.codex/config.toml`
- `WEBARCHIVER_CODEX_PROVIDER_ID` - optional provider id from that Codex config; when unset, WebArchiver uses top-level `model_provider`
- `WEBARCHIVER_AI_API_KEY` - preferred API key for WebArchiver AI calls
- `OPENAI_API_KEY` - fallback API key if `WEBARCHIVER_AI_API_KEY` is not set

The active model, provider, base URL, and `wire_api = "responses"` are read from the Codex config. `WEBARCHIVER_CODEX_PROVIDER_ID` can select a different provider already present under `model_providers` without copying or editing the Codex config. API key lookup uses this order: `WEBARCHIVER_AI_API_KEY`, the selected provider `env_key`, the selected provider inline `api_key`, `auth.json` beside the Codex config, then global `OPENAI_API_KEY`. API keys are not returned in API payloads or lineage metadata.

查看当前解析后的配置：

```bash
python3 -m webarchiver.main print-config
```

该命令只输出 sanitized 配置；`database_url`、`trial_database_url`、`secret_key` 和 S3 凭证字段会显示为 `[REDACTED]`。

生产环境必须设置非默认 `WEBARCHIVER_SECRET_KEY`。如果仍使用默认 `change-me-in-production`，`GET /api/readiness` 会在 `readiness_summary.checks.production_secret_configured=false` 时返回 `not_ready`，原因包含 `production secret key is not configured`；不会在响应或 `print-config` 输出中暴露密钥值。

查看 AI provider 是否已通过 Codex 配置接好，且不输出 API key：

```bash
python3 -m webarchiver.main ai-provider-status
```

输出会包含 `api_key_source`，用于确认当前使用的是 `WEBARCHIVER_AI_API_KEY`、provider `env_key`、provider inline `api_key`、Codex `auth.json` 还是全局 `OPENAI_API_KEY`，但不会返回 API key 值。

要做一次最小真实 LLM 调用 smoke test，可运行：

```bash
python3 -m webarchiver.main ai-provider-smoke
```

该命令会通过 page-summary provider path 发送一个很小的静态 snapshot，并只输出 sanitized lineage、prompt identity、summary 是否存在和长度；它会消耗一次真实 provider 调用。输出会包含 sanitized `provider_status`，便于在 smoke 失败时直接确认 provider、model、base URL、`wire_api` 和 `api_key_source`。若 provider 调用失败，或 provider 响应中没有非空 summary，命令仍会打印结构化 JSON 错误，并以退出码 1 结束；无效 provider 输出的 `error_kind` 为 `InvalidProviderOutput`，适合作为部署或运维 smoke gate。

发布或切换真实 AI provider 前，可运行产品化 gate：

```bash
python3 -m webarchiver.main productization-gate
```

该命令会同时检查 sanitized provider 配置、一次 live AI smoke，以及与 `readiness-snapshot` 相同的运行面 readiness 聚合。只有 provider 已配置、API key 可解析、smoke 返回非空 summary，且 readiness summary 为 `ready` 时才输出 `status: "ready"` 并以退出码 0 结束；配置缺失、token/额度不可用、provider 返回错误或空 summary、数据库不可连接、生产密钥未配置或其他 readiness check 未通过，都会输出 `status: "not_ready"` 并以退出码 1 结束。输出中保留 `api_key_configured` / `api_key_source` 这类布尔或来源证据，但不会暴露 API key、token、password 或 secret 值。AI provider 请求默认 20 秒超时，可用 `WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS` 覆盖。

不启动 HTTP 服务时，也可以直接输出与 `GET /api/readiness` 相同的 readiness JSON：

```bash
python3 -m webarchiver.main readiness-snapshot
```

该命令会连接配置数据库、运行同一套 readiness 聚合逻辑并关闭 session，适合放进本机 preflight 或部署脚本。`readiness-snapshot` 失败时会打印结构化 JSON 错误并以退出码 1 结束，而不是输出 Python traceback。

`POST /api/generated-scripts` 必须提供至少一个 sample，且每个 sample 需要非空 `url`；可选 `trial_urls` 必须是非空 URL 字符串列表。当 sample 带有 `html` / `raw_html` / `body_html` / `content_html` 或 `text` / `body_text` / `content` 时，工作流会先生成确定性的 `site_structure` evidence，概括 DOM tag counts、重复 class/id block、分页链接、表单、auth-wall 信号和 heading/time 内容线索，再把增强后的 samples 送入 profile / generate 并写入 run evidence。可设置 `"summarize_samples": true`，让工作流先对每个 sample 调用 page-summary prompt，再用精简摘要增强 profile / generate 输入。该开关会增加一次或多次 LLM 调用，默认关闭。
AI summarize、profile 和 generate 阶段会拒绝缺失或类型错误的关键字段，例如空的 summary / `suggested_script_name` / `script_name`，非数组的 `topics` / `page_types` / `url_patterns` / `risk_flags` / `script_tables`，非对象的 `template_hints`，非法的可选 `extraction_schema`，以及非数字的 `confidence`。当 generate 阶段返回有效 `extraction_schema` 时，平台会把它保存到生成证据并写入模板脚本元数据，供 trial scoring 和人工 review 使用。
生成阶段还要求模型返回 `requested_capabilities`，并生成 `capability_policy` 写入 run evidence 和模板脚本元数据。直接生成脚本文件时会注入 default capability_policy；如果调用方显式传入 policy，则 `capability_policy must be allowed` 才会写入模板。当前只允许 requests GET transport 及其配套能力；不安全脚本名、表名、未允许 transport 或未支持 capability 会在写文件前被拒绝。
如果 provider 返回无效 JSON 或不符合契约的 JSON，`POST /api/generated-scripts` 会返回 `502`，`detail.error` 为 `ai_provider_invalid_output`。

### 3. 启动服务

```bash
python3 -m webarchiver.main serve
```

也可以使用安装后的入口：

```bash
webarchiver serve
```

服务启动后，根路径 `/` 是轻量运营控制台，会读取 `/api/readiness`、`/api/overview`、`/api/frontier/summary` 和 `/api/generated-scripts` 展示运行状态、AI provider 状态、frontier 摘要和 generated script 文件列表。`GET /api/overview` 会在 `recent.route_package_trial_runs` 暴露最近 route package trial run，控制台 Review Surface 会优先显示这条治理主路径；`GET /api/readiness` 的 scheduler 区块会暴露 `stale_claimed_lease_count`，用于判断是否需要运行 `frontier-expire-leases` 或调用 `POST /api/frontier/leases/expire-stale`；search 区块会暴露 `index_document_count` 和 `unindexed_capture_count`，用于判断是否需要运行 `search-reindex` 建立或刷新搜索索引；governance 区块会暴露 `route_package_status_counts` 和 `active_route_package_count`，用于确认 governed route package 主路径是否已有 active selection。

### 4. 初始化种子脚本

首次启动后，运行 bootstrap 注册基线脚本：

```bash
python3 -m webarchiver.main bootstrap
```

bootstrap 会注册以下种子脚本：

- `scripts/domain/example_com.py` — 示例域特定 GET 脚本
- `scripts/domain/requests_baseline.py` — requests GET 基线脚本
- `scripts/domain/playwright_baseline.py` — Playwright 基线脚本
- `scripts/domain/post_baseline.py` — POST 基线脚本

### 5. 审计 artifact storage

默认只审计，不删除对象：

```bash
python3 -m webarchiver.main storage-audit
```

可以用 prefix 缩小扫描范围，并限制返回的 orphan artifact keys：

```bash
python3 -m webarchiver.main storage-audit --prefix get-artifacts/ --limit 50
```

`storage-audit` 会把当前 storage backend 中列出的 key 与未删除的 `get_artifacts` / `post_artifacts` 数据库记录对比，返回未被 DB 继续引用的 orphan artifact keys。只有显式加 `--delete` 时才会删除返回范围内的孤儿对象：

```bash
python3 -m webarchiver.main storage-audit --prefix get-artifacts/ --limit 50 --delete
```

该命令是手动审计/清理入口，不是自动保留期策略；S3 bucket versioning、object lifecycle policy 和长期归档分层仍应在对象存储侧配置。

## 当前实现边界

在做操作前，先知道这些现实：

- 已挂载 API 以 `src/webarchiver/api/app.py` 为准
- 旧 `routes_workspaces.py` 已删除，bootstrap 走 `python3 -m webarchiver.main bootstrap`
- 旧 `routes_extractors.py` stub 已删除，`/api/script-generation` 不再作为兼容入口
- `routes_sites.py`、`routes_sessions.py`、`routes_crawl_jobs.py` 空占位面已删除
- 身份与工作区表已由迁移清理移除

## Trial DB Role Isolation

如果要启用未审核 route package 的数据库写隔离，先在 PostgreSQL 中创建受限角色：

```sql
CREATE ROLE webarchiver_trial LOGIN PASSWORD 'replace-with-a-secret';
GRANT CONNECT ON DATABASE webarchiver TO webarchiver_trial;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

应用配置：

```bash
WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true
WEBARCHIVER_TRIAL_DATABASE_URL=postgresql+psycopg://webarchiver_trial:replace-with-a-secret@localhost:5432/webarchiver
WEBARCHIVER_TRIAL_DB_ROLE_NAME=webarchiver_trial
WEBARCHIVER_WORKER_MEMORY_LIMIT_MB=2048
```

控制面会为 `WEBARCHIVER_TRIAL_DB_ROLE_NAME` 所在 trial schema 授权。不要给这个角色 `public` schema 的写权限，并在启用前确认它不能在 `public` 创建或写对象。
worker 子进程会按 `WEBARCHIVER_WORKER_MEMORY_LIMIT_MB` 设置 OS 级地址空间限制，并把是否成功应用写入 `worker_logs`。

## 当前已挂载的主要 API

### Topic frontier controls

- Pause or ban a domain:
  - `POST /api/domains/{apex_domain_id}/status`
- Review uncertain pages:
  - `GET /api/topic-review/queue`
- Persist page labels:
  - `POST /api/topic-review/labels`
- Export labeled examples:
  - `POST /api/topic-review/training-examples/export`
- Snapshot labeled examples with a scorer version and evaluation report:
  - `POST /api/topic-review/training-examples/snapshot`
- Run the topic relevance learning loop:
  - `POST /api/topic-review/learning-runs`
  - `GET /api/topic-review/learning-runs`
- Inspect and activate scorer versions:
  - `GET /api/topic-review/scorer-versions`
  - `POST /api/topic-review/scorer-versions/{scorer_version_id}/activate`
- Inspect learned branch yield metrics:
  - `GET /api/topic-review/branch-yield-metrics`
  - `POST /api/topic-review/branch-yield-metrics/recompute`

`POST /api/topic-review/learning-runs` 从最近人工 label 生成训练快照，比较 base scorer 与 candidate scorer，写入 `topic_learning_runs`、`topic_scorer_versions` 和 `frontier_learning_events`。请求体可传 `limit`、`base_scorer_version` 和布尔 `auto_activate`；`auto_activate` 必须是真布尔值，字符串 `"false"` 会被拒绝。自动激活只在样本数、正负样本、正向信号和 false positive regression gate 都通过时发生；否则 candidate scorer 会以 rejected 状态保留，供后续审查。`POST /api/topic-review/scorer-versions/{scorer_version_id}/activate` 是人工激活入口，会把同类 active scorer 置为 inactive 并追加 reviewed learning event。`POST /api/topic-review/branch-yield-metrics/recompute` 会按请求的 `scorer_version` 只聚合同版本 topic link observations；`GET /api/topic-review/branch-yield-metrics` 返回 `branch_yield_metrics` 中按 source URL、host 和 path signature 聚合的 selected/success/failure、人工 label 命中、平均 topic score 和 `yield_score`。当前 frontier 排名消费默认 `topic-link-rule-v1` 的 host 级 yield，并使用有界加权。

### 系统与状态

- `GET /health`
- `GET /api/readiness`
- `GET /api/overview`
- `GET /api/auth/status`
- `GET /api/plugin/status`

### 归档与执行

- `GET /api/captures`
- `POST /api/captures/execute`
- `GET /api/captures/{capture_kind}/{capture_id}`
- `GET /api/captures/{capture_kind}/{capture_id}/manifest`
- `GET /api/captures/{capture_kind}/{capture_id}/export-package`
- `GET /api/captures/{capture_kind}/{capture_id}/export.warc`
- `GET /api/captures/{capture_kind}/{capture_id}/render`
- `GET /api/executions/recent`
- `GET /api/executions/frontier-trace`
- `GET /api/executions/trace/{capture_kind}/{capture_id}`

`export-package` 当前返回 capture manifest、artifact file inventory、manifest/render entrypoints、`replay_ready`、`replay_qa` 和 `portable_formats`，用于审计和外部打包前置步骤。`export.warc` 会从当前 capture 的 artifact storage 生成 WARC 1.1 payload；`portable_formats.warc` 描述可映射为 WARC request / response record 的 artifact；`portable_formats.wacz.reason=wacz_zip_not_generated` 表示当前没有生成 WACZ zip。
`replay_qa` 是确定性的轻量检查摘要，会标记 response artifact、required artifacts、`artifact_hashes_present`、artifact size、render URL 和 capture completed 状态；任一必要检查失败时 `replay_ready=false`。

### Frontier 与域名观察

- `GET /api/frontier`
- `GET /api/frontier/summary`
- `GET /api/frontier/next-decision`
- `GET /api/frontier/decision-audits`
- `GET /api/frontier/leases`
- `POST /api/frontier/leases/expire-stale`
- `GET /api/frontier/attempts`
- `GET /api/frontier/host-budgets`
- `POST /api/frontier/host-budgets/{budget_id}/policy`
- `GET /api/frontier/{frontier_id}/diagnose`
- `POST /api/frontier/run-next`
- `POST /api/frontier/{frontier_id}/retry`
- `POST /api/frontier/{frontier_id}/revisit`
- `POST /api/frontier/{frontier_id}/retire`
- `POST /api/frontier/{frontier_id}/suppress`
- `GET /api/domains`
- `GET /api/domains/{apex_domain_id}/budget`
- `GET /api/domains/{apex_domain_id}/captures`

`GET /api/frontier/next-decision` 暴露下一次 `run-next` 将选择的候选、blocked / suppressed 计数和最近释放时间，用于审计调度决策；它仍基于当前运行时投影，不是完整持久 job 表。`POST /api/frontier/run-next` 会把执行前的选择和执行结果写入 `frontier_decision_audits`，并在选中 URL 后写入同步 `frontier_leases` 生命周期记录；`GET /api/frontier/decision-audits`、`GET /api/frontier/leases`、`GET /api/frontier/attempts` 和 `GET /api/frontier/host-budgets` 返回最近的持久 run-next decision audit、lease、attempt 与 host budget 状态。`POST /api/frontier/host-budgets/{budget_id}/policy` 可调整 host 级 `allowed_concurrency`、`status` 和 `cooldown_until`，用于人工 politeness、pause 和恢复控制。`POST /api/frontier/leases/expire-stale` 是手动收敛入口，会把已过期但仍处于 `claimed` 的 lease 标为 `expired`，写入 `lease_expired` 结果证据，同步过期关联 selected attempt，并按 attempt snapshot 归还 host in-flight；它不是后台 reclaim scheduler。重复 canonical URL 会在诊断视图里保留为 `duplicate-canonical-url` 抑制项，帮助你确认为什么某些看起来相似的 URL 没被再次执行。`POST /api/frontier/{frontier_id}/retry` 会清理失败状态并重新排队；`/revisit` 会标记立即复访；`/retire` 会退休该 frontier state；`/suppress` 会用给定原因写入人工或 trap suppression。

不经过 HTTP API 时，可以用 CLI 做同一件事，适合放进 cron 或 runbook：

```bash
python3 -m webarchiver.main frontier-expire-leases --limit 100
```

该命令会把已过期但仍处于 `claimed` 的 `frontier_leases` 标为 `expired`，输出 `expired_count` 和被标记的 lease 列表。

### 脚本与生成

- `GET /api/scripts`
- `GET /api/scripts/{script_id}/trials`
- `GET /api/scripts/{script_id}/summary`
- `POST /api/scripts/{script_id}/review`
- `POST /api/scripts/{script_id}/enable-ddl`
- `POST /api/scripts/{script_id}/trial-batch`
- `POST /api/script-templates`
- `POST /api/generated-scripts`
- `POST /api/generated-scripts/benchmark-datasets`
- `GET /api/generated-scripts`
- `GET /api/generated-scripts/runs?limit=20`
- `GET /api/generated-scripts/runs/{run_id}`
- `GET /api/generated-scripts/{name}/preview`
- `GET /api/generated-scripts/{name}/diff/{other}`

`GET /api/generated-scripts/runs?limit=20` 返回最近 run 的审计摘要，`limit` 必须在 1 到 100 之间；如果 generation evidence 中包含有效 `extraction_schema`，摘要会带上 `extraction_schema_summary`，用于快速查看 record type、字段数量、key fields 和 required fields。若 run 的 samples 含有 HTML/text 证据，摘要还会带上 `site_structure_summary`，用于快速查看 DOM 深度、链接/表单计数、重复块、分页和 auth-wall 信号。带 benchmark scoring 的 run 会带上 `benchmark_score_summary`，用于快速查看 total / passed / failed / status / reason。benchmark dataset URL 必须是非空字符串，或包含字符串 `url` 的对象；URL metadata 还可以设置 `site_structure_expectations`，让 trial acceptance 按结构化 DOM 指标、分页和 auth-wall 信号一起评分。

### 路由与路由包治理

- `GET /api/router`
- `GET /api/router/preview/{apex_domain}`
- `GET /api/route-packages`
- `POST /api/route-packages`
- `POST /api/route-packages/{package_id}/review`
- `POST /api/route-packages/{package_id}/activate`
- `POST /api/route-packages/{package_id}/rollback`
- `GET /api/route-packages/{package_id}/trial-runs`
- `POST /api/route-packages/{package_id}/trial-runs`
- `POST /api/route-packages/{package_id}/trial-runs/{trial_run_id}/promote`
- `POST /api/route-packages/{package_id}/trial-runs/{trial_run_id}/reject`
- `GET /api/route-packages/{package_id}/blocked-urls`
- `POST /api/route-packages/reload`

route package 写接口遇到业务规则失败时返回结构化 `400`，`detail.error=route_package_service_error`，`detail.message` 会保留 service 层给出的可操作原因，例如状态不匹配、manifest 缺失或已有 running trial run。

### 搜索

- `GET /api/search`

可以按最近 capture 重建持久搜索文档：

```bash
python3 -m webarchiver.main search-reindex --limit 500
```

该命令会从 `get_captures` / `post_captures`、关联 URL 和响应 artifact 预览生成 `capture_search_documents`。`GET /api/search` 在有索引命中时返回 indexed result，并带 `search_source: "index"`；没有索引命中时仍保留当前运行时扫描 fallback。搜索结果会返回 `matched_fields`、`rank` 和 `snippet`，用于快速判断命中来自 URL、执行状态、错误字段还是响应体预览；排序优先使用字段相关性，再按 capture 时间回退。`GET /api/readiness` 的 `search.index_document_count` 会显示当前持久搜索文档数量，`search.unindexed_capture_count` 会显示还有多少 capture 尚未进入持久搜索索引。

### 已移除的旧占位面

- `GET /api/sites`
- `GET /api/sessions`
- `GET /api/crawl-jobs`

## 推荐操作路径

### 1. 先确认运行面

- 检查 `print-config`
- 检查 `ai-provider-status`
- 发布或切换 provider 前运行 `productization-gate`
- 调试真实 LLM 通路时单独运行 `ai-provider-smoke`
- 检查 `GET /health`
- 检查 `GET /api/readiness`

### 2. 查看脚本与路由现状

- 查看 `GET /api/scripts`
- 查看 `GET /api/router`
- 查看 `GET /api/route-packages`

### 3. 生成或准备脚本

- 使用 `POST /api/generated-scripts`
- 或准备 `scripts/domain/` / `scripts/<folder_id>/` 中的手写包

### 4. 试运行与审查

- 使用 `POST /api/scripts/{id}/trial-batch`
- 或使用 route package 的 `trial-runs` 接口
- 查看 trial 摘要、blocked URL、review dashboard

### 5. 激活与回滚

- 对通过审查的 package 执行 activate / promote
- 观察 frontier、domain cooldown、recent executions
- 出现质量问题时 rollback 或 reject

## 当前最重要的操作提醒

- 不能把 trial 成功误当作正式 capture 成功
- 不要用“文件存在”判断 API 已可用
- `render_view` 是唯一正式渲染路径
- 主文档描述目标框架；若遇到现实偏差，请回看 `docs/current-state-and-architecture-debt.md`
