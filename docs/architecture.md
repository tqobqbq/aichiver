# WebArchiver 架构

本文描述简化后的三主线架构（2026-05 全面精简后）。历史的超大自动生成版本已删除；当前文档以精简、准确、可维护为目标。schema 真相以 `src/webarchiver/db/models.py` 为准。

## 三条主线

1. **网页保存（类 Wayback）**：抓取并永久保存页面证据，提供只读回放。
2. **主题 frontier 调度（类搜索引擎）**：迭代发现高价值 URL，按主题命中优先级排序，爬取中持续机器学习改进主题判断。
3. **AI 站点爬虫生成**：AI 为站点生成爬虫脚本，只保存有用信息而非模板框架，运行中持续提升准确度，逐步演化为每站点专用爬虫。

## 平台内核与脚本包

WebArchiver 维持两类明显不同的代码边界：

- **平台内核**：API、治理、持久化、调度、审计、隔离、可观测性。位于 `src/webarchiver/{api,application,db,route_packages,worker,scheduler,scoring,search,storage,capture,parsing}`。
- **脚本包**：领域抓取、发现、持久化细节、渲染。位于 `scripts/`（domain / generated / 受治理 route package 目录）。

核心理念是**脚本优先、平台治理、试运行晋升**：领域抓取逻辑放在脚本/route package 中，平台只负责治理、隔离与晋升；AI 生成的包先以 trial 身份试运行，经审核后晋升为 trusted。

## 主线一：网页保存

`ArchiveService.capture_url()` 通过脚本或 route package 抓取，保存 `urls`、`artifact_files`/`artifacts`、`get_captures`/`post_captures`，唯一渲染面是 `render_view(capture_id)`。

- **能力策略**：生成脚本受 `capability_policy` 约束——template generation injects default capability_policy；运行时 capability_policy must be allowed，即仅 allowed generated-script transport（requests / playwright / post 基线）可用，越权传输被拒。
- **保存证据**：capture 写入后产生 `capture_completed` 事件证据；用户已明确决定不提供 WARC/WACZ 导出，平台不暴露 `.warc`、`.wacz` 或 WACZ 完整性视图，只保留内部 capture manifest、dependency index、render/replay 与 payload reuse 证据。
- **去重与搜索**：`duplicate-canonical-url` 只用已保存 artifact 的 digest/size 直接匹配，不再维护 payload digest 索引表；搜索只覆盖 URL、状态和 capture 元数据，不做内容正文索引或重建任务；`replay_qa` 通过只依赖存储数据的回放路径校验归档可回看。
- **网络资源原则**：Playwright 路由发现到的资源只进入 frontier/发现队列，不跨请求、跨 worker 暂存响应体；资源 capture 或 replay 需要时重新请求，避免维护短生命周期网络响应缓存。
- **回放查找原则**：`ReplayUrlkeyCaptureIndex` 保留，用于 Memento/Wayback 风格的 URL key + 时间戳查找；它是回放入口索引，不承载内容搜索、payload 去重或短生命周期响应复用。
- **存储生命周期**：`storage_lifecycle.py` 仅保留可执行运维（审计孤儿对象、删除、修复缺失引用）；历史的 fixity/billing/invoice/cost/object-lock/inventory 合规机制已删除（对单机本地部署超配）。

## 主线二：主题 frontier 调度

`FrontierRunner.run_next()` 使用 `topic_frontier_states` 计算候选投影，先同步到 `frontier_ready_queue`，再只从 ready queue claim 后执行。`frontier_attempts`、`frontier_result_commits`、`frontier_worker_leases`、`host_budget_states`、`branch_yield_metrics` 支撑优先级、host budget、attempt 证据和学习反馈。主题命中判断由 `application.topic_learning` / scorer 持续从标注与运行证据中改进。

调度审计与 claim 生命周期的当前语义：

- **决策审计**：每次 run-next decision audit 以 bounded candidate snapshot 形式**内嵌**在 `frontier_attempts.result_json.frontier_decision_audit`。历史独立表 `frontier_decision_audits` 已移除，不再重建。
- **claim 生命周期**：当前用 `frontier_ready_queue` 的 claim marker + `frontier_worker_leases`（worker lease generation）表达 claim。历史的 `frontier_leases` 表已移除；其旧语义（synchronous claim lifecycle、manual claim expiry、claim_expired 状态）现由 ready-queue claim marker 与 worker lease 的 `claim_expires_at`/`expires_at` 推导承担。
- **观测边界**：frontier 保留调度所需的 attempts、ready-queue、worker lease 和 bounded profile 证据；Prometheus metrics / alert-rule / webhook / runbook 观测端点已删除，避免把外部告警平台作为本机主流程的一部分。

## 主线三：AI 站点爬虫生成

generated workflow 分析站点、生成/注册/试跑脚本；`generated_site_crawlers`、`generated_site_crawler_payloads` 支撑站点级 crawler 与有用信息 payload（`record_useful_payload` 直写路径）。`generated_crawler_automation_requests` 只作为站点 crawler schedule request 的 lifecycle queue 存在，不再是通用 sensor/repair planner。

生成与评估证据（只保存有用信息、运行中变准）：

- `site_structure_summary` 与 `site_structure_expectations`：AI 对站点结构的分析与期望，驱动脚本生成与漂移判断。
- `benchmark_score_summary`：生成脚本在 inline trial / benchmark case 上的评分摘要，作为晋升与准确度跟踪依据。
- generated workflow 的 `max_evaluation_repair_cycles` / `build_evaluation_repair_feedback` 保留 AI 评估修复闭环；站点 crawler 不再有独立 selector patch ledger/control workflow。
- schedule worker 只消费 `automation_kind=schedule` 的站点 crawler schedule request；generic generated crawler automation planner/recorder 已删除。
- 历史的 AI 计费/配额/快照导出/离线重放分布式 work-queue、payload-extraction work-queue、LSH 相似度索引、prometheus/runbook 可观测性已删除（超配基础设施）。

## Trial 数据库与隔离

trial 包在受限子进程中执行，并可启用数据库角色隔离：

- 启用 `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION` 后，worker process receives the trial database URL as its project database URL（`WEBARCHIVER_TRIAL_DATABASE_URL`），并以 restricted trial role and trial schema search path 运行；trusted active packages keep the normal database role。
- restricted PostgreSQL role 仅授予必要的 USAGE / CREATE 与 sequence privileges；当前支持边界是本机 worker process + 数据库角色/搜索路径隔离。后续如需更强隔离，优先明确本机进程权限、网络出站策略和 OS-level resource boundary，不把 Docker / compose 作为项目运行前提。

## 规范入口

- HTTP：`src/webarchiver/api/app.py`、`api/runtime.py`、`api/deps.py`
- 编排：`src/webarchiver/application/{archive_service,script_execution,frontier,generated_workflow,script_generation,storage_lifecycle}.py`
- 治理与隔离：`src/webarchiver/route_packages/`、`src/webarchiver/worker/`
- 动态脚本契约：`src/webarchiver/script_runtime/`、`scripts/system/`

详细的简化决策与执行历史见 `docs/2026-05-28-three-mainline-simplification-log.md`；当前与目标态的偏差见 `docs/current-state-and-architecture-debt.md`。
