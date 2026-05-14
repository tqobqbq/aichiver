# 架构说明

## 高层形态

WebArchiver 的目标架构是一套“脚本优先、平台治理、试运行晋升”的归档抓取系统。

主要运行面：

- FastAPI 应用
- PostgreSQL
- artifact storage
- 浏览器扩展客户端

平台默认执行方向是：

- 主程序先决定 URL 进入哪个受信任脚本或路由包
- 被选中的执行单元负责抓取、持久化、发现新 URL、离线渲染
- 主程序只接收受控输出，例如 `capture_id + capture_kind`
- 页面渲染统一通过 `render_view(capture_id)`

唯一的硬隔离例外是 trial 路由包：未审核包可以在受限 worker 中执行，主程序只接收父进程可验证的 trial 证据。

当 `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true` 时，trial 路由包的执行进一步通过独立 worker 子进程和受限数据库角色实现硬隔离（简称 "hard-isolated trial"）：router 和 capture 代码在子进程中运行，数据库写入通过受限角色和 trial schema 隔离，主进程只接收 `TrialCapturedResult` 或 `TrialBlockedResult` 等结构化结果。

## 平台内核与脚本包

### 平台内核

平台内核负责：

- HTTP 入口和操作面
- 包注册、选择、试运行治理和激活
- 共享数据库、artifact、session、审计和配置
- Frontier 调度与域名冷却
- trial quota、acceptance scoring、promotion、rollback 和可观测性

平台内核应保持克制。它负责选路和治理，不应把领域抓取逻辑吸收进去。

### 脚本包

脚本包或路由包是领域执行单元。受信任包可以拥有：

- 域名或 URL 级路由逻辑
- 抓取逻辑
- Playwright 行为
- 域特定 schema 与持久化
- 发现新链接的策略
- 渲染逻辑
- 包内测试

trial 包在审核前仍可执行真实抓取逻辑，但它们的数据库写入和正式状态更新必须经过隔离治理。

## 运行平面

### Control Plane

control plane 是平台拥有的稳定运行时。当前仓库中主要集中在：

- `src/webarchiver/api/app.py`
- `src/webarchiver/api/runtime.py`
- `src/webarchiver/application/`
- `src/webarchiver/route_packages/`
- `src/webarchiver/db/`

它负责：

- 请求处理
- route package 选择
- trial quota claim
- 正式持久化和审计
- 操作员 API
- readiness / observability

### Trusted Package Runtime

受信任包的运行时仍然是动态 Python 加载：

- `scripts/router.py`：外部 router 回退路径
- `scripts/domain/`：手写和基线脚本
- `scripts/<folder_id>/`：受治理 route package 目录
- `src/webarchiver/script_loader.py`：动态加载入口

一旦平台选中了 trusted package，领域行为就交给包本身负责。

### Trial Worker Runtime

trial 路由包可以在受限 worker 子进程中执行：

- `src/webarchiver/worker/service.py`
- `src/webarchiver/worker/runtime.py`
- `src/webarchiver/worker/contracts.py`

这个运行平面存在的目的是：在启用 trial DB role isolation 时，把未审核路由包的 router 和 capture 代码隔离出 control plane 主进程。

#### Worker 通信机制

系统有两种 worker 执行模式：

**ProcessPoolExecutor 模式**（trusted capture 和 apply_schema）：

- `WorkerExecutionService` 使用 `multiprocessing.ProcessPoolExecutor`（spawn 上下文）
- 请求通过 `CaptureRequest` / `ApplySchemaRequest` dataclass 传递
- 子进程内创建独立 `SessionLocal()`，执行后返回 `WorkerResult`
- `WorkerResult.logs` 返回结构化执行证据，包括提交、完成、超时和取消请求
- 子进程会按 `worker_memory_limit_mb` 应用 OS 级地址空间限制，并记录是否成功生效
- 超时由 `worker_capture_timeout_seconds` 和 `worker_apply_schema_timeout_seconds` 控制

**subprocess 隔离模式**（trial capture，当启用 DB role isolation 时）：

- `WorkerExecutionService.execute_trial_capture()` 通过 `subprocess.Popen` 启动独立 Python 子进程
- 子进程入口为 `webarchiver.worker.trial_subprocess`（stdin 输入，临时结果文件输出）
- 请求序列化为 JSON 通过 stdin 传入，子进程通过临时文件返回 JSON 结果
- 子进程环境变量白名单严格限制（`PYTHONPATH`、`PATH`、`SSL_CERT_FILE` 等），不继承父进程全部环境
- `WEBARCHIVER_DATABASE_URL` 在 worker 环境中被替换为 trial database URL
- `WEBARCHIVER_WORKER_MEMORY_LIMIT_MB` 被传入 worker，并由子进程入口应用
- 输出限制 65536 字符，trial database URL 在错误消息中自动脱敏
- 超时后使用 `SIGKILL` 杀进程组，并在 `WorkerResult.logs` 记录 kill 请求

generated script 试跑通过 worker 执行时，`ScriptExecutionResult.worker_logs` 会被 `ArchiveService.capture_url_with_script()` 透传为 `worker_logs`，因此 AI evaluator 的 `trial_results` 和 generated run benchmark JSON 可以保留 worker 边界证据。

## 主要组件

### API 与组装层

- `src/webarchiver/api/app.py` 决定实际挂载的 HTTP surface
- `src/webarchiver/api/runtime.py` 提供共享 service / workflow 组装
- `src/webarchiver/api/deps.py` 提供数据库等请求级依赖

### 应用编排层

- `src/webarchiver/application/archive_service.py`
- `src/webarchiver/application/script_execution.py`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/application/generated_runs.py`
- `src/webarchiver/application/generated_workflow.py`

这个层是后续新编排代码的首选落点。

### 路由包治理层

- `src/webarchiver/route_packages/repository.py`
- `src/webarchiver/route_packages/registry.py`
- `src/webarchiver/route_packages/service.py`
- `src/webarchiver/route_packages/trial_staging.py`

它负责 review、activate、rollback、trial run、trial acceptance scoring、blocked URL、registry reload、trial schema staging。

### 调度层

- `src/webarchiver/scheduler/frontier.py`
- `src/webarchiver/scheduler/orchestrator.py`
- `src/webarchiver/scheduler/path_heuristics.py`
- `src/webarchiver/scheduler/rate_limits.py`
- `src/webarchiver/scheduler/recrawl.py`
- `src/webarchiver/scheduler/robots.py`

共享 crawl policy 原语：frontier heuristics、cooldown / retry / revisit、robots 处理、速率限制。领域特有抓取策略仍属于 trusted package，不属于调度层。

### 评分层

- `src/webarchiver/scoring/link_features.py`
- `src/webarchiver/scoring/link_scorer.py`
- `src/webarchiver/scoring/page_value.py`

链接与页面价值评分构件。当前评分信号较薄，后续 frontier 增强时可能扩展为 frontier decision scorer。

### 共享抓取与持久化构件

- `src/webarchiver/capture/`
- `src/webarchiver/parsing/`
- `src/webarchiver/storage/`
- `src/webarchiver/application/storage_lifecycle.py`
- `src/webarchiver/script_context.py`
- `src/webarchiver/script_helpers.py`

它们是脚本和平台可以复用的构件，不是新的产品编排层。
`application/storage_lifecycle.py` 提供 artifact storage 审计/清理服务：通过当前 storage backend 的 key 列表与未删除的 `get_artifacts` / `post_artifacts` 记录对比，识别 orphan artifact keys；默认 operator CLI 只审计，显式 `--delete` 才执行删除。这是项目内手动生命周期控制面，S3 bucket versioning 与 object lifecycle policy 仍属于对象存储侧配置。

### 渲染与证据解释层

- `src/webarchiver/render_context.py`
- `src/webarchiver/render_interpretation.py`
- `src/webarchiver/application/capture_manifest.py`

`render_context.py` 提供 `RenderContext` dataclass，统一从 capture + artifact 构建 `render_view(capture_id)` 所需的上下文。`render_interpretation.py` 提供证据解释中间层，将存储数据转为渲染可用的结构化输出。`capture_manifest.py` 提供 `/api/captures/{kind}/{id}/manifest` 使用的 page manifest，将 capture metadata、artifact storage keys、content hashes、render URL 和 `replay_qa` 组合成可审计证据；`/api/captures/{kind}/{id}/export-package` 在 manifest 之外增加 package metadata、artifact file inventory、replay entrypoints、同一份 `replay_qa` 和 `portable_formats`。`/api/captures/{kind}/{id}/export.warc` 根据 manifest 的 WARC/WACZ readiness descriptor 和 artifact storage 生成实际 WARC 1.1 payload。`portable_formats.warc` 继续使用 `warc-1.1-record-descriptor` 描述可映射为 WARC request / response record 的 artifact；`portable_formats.wacz` 明确 `wacz_zip_not_generated`，保留外部打包输入而不伪装成完整 WACZ。
当前 `replay_qa` 是轻量确定性 QA 附件，检查 response artifact、required artifacts、hash、size、render URL 和 `capture_completed`，不是通用 replay rewriting 或浏览器回放对比系统。这一层位于原始 artifact 和最终 render/export 之间。

### 脚本治理与信任层

- `src/webarchiver/governance.py`

`GovernanceService` 封装脚本 trial 记录、trial summary、review、DDL gate、rollback-to-trial 等治理操作，是对 `script_helpers` 的更高层封装。

### 代码字典

- `src/webarchiver/codebooks.py`

`BidirectionalCodebook` 提供 `scheme_codes`、`request_method_codes`、`content_type_codes` 的 get-or-create 访问。这些整数码是脚本和平台共享的基础字典。

### AI 分析与脚本生成

- `src/webarchiver/ai/`

AI 分析与脚本生成支持代码：
- `domain_analysis.py` — 域名分析
- `script_generator.py` — 脚本生成
- `extractor_generator.py` — 旧命名，保留兼容含义
- `prompts.py` — profile/generate/page-summary prompt and response-schema versions
- `providers/claude.py` — Codex/OpenAI-compatible Responses API provider
- `site_structure.py` — 从 HTML/text samples 生成确定性的 DOM、重复块、分页、表单、auth-wall 和内容线索

`application/generated_workflow.py` 负责串联可选 summarize_page、profile、generate、register、evaluate，并要求输入 samples 至少包含一个非空 URL；带 HTML/text 的 samples 会先被增强为包含 `site_structure` 的模型输入，保留确定性的 DOM tag counts、重复 class/id block、分页链接、表单、auth-wall 和 heading/time 内容线索。summarize_page、profile 和 generate 阶段会对关键 LLM 输出做运行时契约检查，拒绝字段缺失、空摘要/脚本名、非数组主题/分类/模式/脚本表字段、非对象 template hints、非法的可选 `extraction_schema` 和非数字 confidence。generate prompt 会要求模型在样本结构稳定时返回 typed `extraction_schema`；provider 使用 `ExtractionSchema` 校验并标准化后，将它保存在 generation evidence 并传入模板脚本元数据。`POST /api/generated-scripts` 将 LLM 输出契约错误映射为结构化 `502 ai_provider_invalid_output`，将 workflow 输入错误映射为 `400`。`application/generated_runs.py` 将每次生成的增强 samples、可选 sample summaries、模型输出、acceptance 和公开 lineage 持久化到 `generated_script_runs`，将逐 URL trial evidence 持久化到 `generated_script_run_benchmarks`，并将 prompt/schema version evidence 持久化到 `generated_script_run_prompts`。run 列表摘要会从 generation evidence 提取 `extraction_schema_summary`、`site_structure_summary` 和 `benchmark_score_summary`，便于运营快速筛选有 typed schema、DOM 结构证据或 benchmark 评分结果的生成结果。`application/generated_benchmarks.py` 管理可复用 benchmark URL datasets，`POST /api/generated-scripts/benchmark-datasets` 可创建 dataset，`POST /api/generated-scripts` 可通过 `benchmark_dataset_id` 复用 dataset cases。dataset 中的 `expected_capture_kind`、`metadata.expected_fields`、`metadata.extraction_schema` 和 `metadata.site_structure_expectations` 会参与 benchmark scoring，结果写回 `evaluation.benchmark_score`、逐 URL `benchmark_expectation` 和最终 `acceptance`。`GET /api/generated-scripts/runs` 提供最近生成运行的审计摘要列表，`GET /api/generated-scripts/runs/{run_id}` 提供单次运行的完整证据查询。
生成脚本还会产生 `capability_policy`：prompt 要求模型声明 `requested_capabilities`，provider 校验它们只包含当前允许能力，并要求 transport 是 allowed generated-script transport。当前 allowed generated-script transport 只有 `webarchiver.capture.requests_capture.fetch_url`，对应 requests GET 抓取；脚本名、脚本表名、transport 和 capability 会在模板写入前统一检查，policy 进入 generation evidence 与生成脚本元数据。template generation injects default capability_policy for direct generated-script file creation, and any explicit `capability_policy must be allowed` before a template is written.

generated-script trial evaluation 通过 `ArchiveService.capture_url_with_script(..., use_worker=True)` 进入 `ScriptExecutionService` 的 worker capture boundary。默认 trusted execution 仍可走直接加载路径；AI 生成脚本的 trial URL 验证不在 workflow 主进程中直接加载 generated capture code。

### 搜索与抽取

- `src/webarchiver/search/` — 搜索 / indexing，当前搜索结果包含 matched fields、rank 与 snippet 证据；`search-reindex` 会把最近 capture 写入 `capture_search_documents`，`GET /api/search` 有索引命中时返回 `search_source: "index"`，否则保留运行时扫描 fallback
- `src/webarchiver/extract/` — extract / validate / rollback

`src/webarchiver/extract/schemas.py` 提供轻量 `ExtractionField` / `ExtractionSchema` typed contract primitive。当前 runtime 不直接执行完整抽取 DSL，但 `ScriptContract` 可以携带 extraction schema；当未显式提供 `key_fields` 时，验证 runtime 会用 schema 的 key fields 或 required fields 计算 sample fill rate。

它们是特性包，不应演化成第二套编排层。

## 关键执行流

### 1. 受信任抓取

1. API 或 frontier runner 提交 URL。
2. 平台先查看 governed route package registry。
3. 如果存在 active package selection，则由包内 router 选择具体脚本。
4. 如果不存在 governed selection，则回退到外部 `scripts/router.py`。
5. 被选中的 trusted script 执行抓取、持久化和 URL 发现。
6. 平台记录 `capture_id` 和 `capture_kind`。

### 2. Trial 路由包抓取

1. control plane 解析出 trial package selection。
2. 平台 claim quota，并创建或复用 trial run。
3. trial staging 准备 trial schema 和 artifact namespace 元数据。
4. 启用 trial DB role isolation 时，worker process receives the trial database URL。
5. worker subprocess resolves the package router and capture script inside that restricted process。
6. 成功结果只作为 `trial_captured` 证据返回；失败包装为 `trial_execution_failed`；配额耗尽返回 `blocked_trial_quota`。
7. control plane 将 successful / failed URL counts 和 `acceptance_status` 写回当前 trial run；有失败的 run 进入 `needs_review`，至少一个成功且无失败的 run 进入 `accepted`。
8. promotion 只允许 `accepted` running trial run；正式 URL 成功字段、正式 capture 指针、正式 domain 成功失败计数不会在 promotion 前更新。

### 3. Frontier 消费

1. `FrontierRunner` 从 `urls`、`full_domains`、`apex_domains` 和 `topic_frontier_states` 投影候选 URL。
2. 共享调度策略决定 eligibility、cooldown、retry / revisit，并使用单 topic frontier state 的 priority、topic score、suppression 和 retry/revisit 时间。
3. 被选中的 URL 重新进入同一条 routed execution path。

#### 调度算法

`FrontierRunner.project_frontier()` 的调度决策流程：

1. **候选投影**：从 `urls` 表查询所有未删除的 URL，关联 `FullDomain`、`ApexDomain` 和 `TopicFrontierState`。`urls` 表保留 URL 身份与最新抓取摘要；单 topic frontier 的调度评分、抑制、retry/revisit 和 selection counters 保存在 `topic_frontier_states`。
2. **路径启发式**：对每个 URL 调用 `evaluate_path_heuristics()`，得到 `PathHeuristicHints`（路径分类、优先级、抑制提示、渲染提示）。
3. **持久 frontier state**：如果存在 `topic_frontier_states` 行，优先使用其中的 `priority_score`、`topic_score`、`uncertainty_score`、`suppression_reason` 和 `crawl_status`；域名 banned/paused 与 quota 仍然覆盖单 URL 状态。
4. **域名配额**：5 分钟窗口内同一 apex domain 最多执行 2 次（`_DOMAIN_QUOTA_WINDOW = 5min`，`_DOMAIN_QUOTA_LIMIT = 2`）。超出配额的 URL 标记为 `blocked`。
5. **域名冷却**：`ApexDomain.cooldown_until` 未到期的域名，其下 URL 标记为 `blocked`。
6. **状态分类**：每个 URL 投影为以下状态之一：
   - `queued`：新 URL，未被抑制，域名可用
   - `retry`：之前失败，需要重试
   - `revisit`：之前成功，需要重访
   - `blocked`：域名配额或冷却限制
   - `suppressed`：路径启发式判定为低价值（如搜索结果、认证页面）或 canonical duplicate
7. **排序**：按 `(域名可用, 无抑制, 优先级降序, 渲染提示降序, URL ID 升序)` 排序。
8. **canonical 去重**：忽略 fragment、常见 tracking query、大小写主机和尾部 slash 后相同的 URL 只保留一个代表；诊断模式保留重复项并标记 `duplicate-canonical-url`。
9. **执行**：`run_next()` 从投影中选择第一个 `eligible_by_domain` 的 URL 执行，选中时更新 `topic_frontier_states.last_selected_at` / `selected_count`；正式抓取成功后转入 `revisit`，正式抓取失败后转入 `retry`。

`GET /api/frontier/summary` 将同一套运行时投影聚合为操作员控制面摘要：总候选数、可执行数、blocked / suppressed 分布、domain quota blocked 数量，以及最近的 `next_eligible_at` 释放时间。`GET /api/frontier/next-decision` 暴露当前投影下下一次可执行候选、blocked / suppressed 计数和最早释放时间，便于审计调度选择。`GET /api/frontier/{id}/diagnose` 会返回 topic score、uncertainty、retry/revisit 时间和 selection counters。`POST /api/frontier/run-next` 会写入 `frontier_decision_audits`，作为当前轻量 run-next decision audit：记录 selected URL、投影计数、结果 payload 和拒绝原因；选中 URL 后还会写入 `frontier_leases`，记录本次同步 claim、过期时间、完成状态和结果 payload。`POST /api/frontier/leases/expire-stale` 提供 manual stale lease expiry，并把过期 claim 写为 `lease_expired` 结果。frontier_leases 和 frontier_decision_audits 是执行证据，不是队列真相。当前 `frontier_leases` 是 run-next 的 synchronous lease lifecycle 证据表，不是完整异步 job queue、后台 reclaim scheduler 或 worker recovery 实现；canonical duplicate 抑制仍是运行时投影策略，不会新建队列表。

### 4. 渲染

1. control plane 根据 `capture_kind` 和 `capture_id` 取回 capture。
2. 加载 capture 所属脚本模块。
3. `render_view(capture_id)` 只根据存储数据重建页面。

## 路由模型

当前目标路由模型是：

- 优先使用受治理的 route package selection
- 对未进入治理路径的域名，允许使用外部 Python router 文件
- 历史 `script_routes` 表与 `src/webarchiver/routes/` runtime 已退休

也就是说，路由真相属于“治理选择 + 外部 router 回退”这一运行时组合，而不是单一数据库表。

## 渲染模型

渲染模型保持单一路径：

- `render_view(capture_id)`

约束：

- 只能读取存储数据
- 不访问线上实时网络
- 尽可能还原原页面

## DDL 安全模型

脚本的 DDL 权限必须受平台治理：

- 新脚本从 simulate 模式开始
- 至少需要 10 次成功且自验证通过的 trial
- 同时必须存在人工审核元数据
- 达标后才允许真实 DDL

## Trial DB Role Isolation

当 `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true` 时：

- control plane claims quota, prepares the trial schema
- worker process receives the trial database URL as its project database URL
- trial router / capture 在 restricted worker 中执行
- script-internal `SessionLocal()` 使用 restricted trial role and trial schema search path
- trusted active packages keep the normal database role and broader trusted execution path

这个模式提供的是项目数据库写隔离，不是完整的 hostile-code sandbox。它不是容器隔离，不是网络出口策略，也不是独立 OS 资源沙箱。

## 与仓库现状的关系

本文描述的是目标运行时拆分。当前仓库中仍然存在：

- 根级兼容模块仍承载部分实现关注点
- 旧 router 流和 governed route package 流并存
- 部分 API 文件存在但未挂载
- 迁移层、ORM 和文档存在未收敛差异

这些问题统一记录在 `docs/current-state-and-architecture-debt.md`。
