# WebArchiver 架构

本文描述简化后的三主线架构（2026-05 全面精简后）。历史的超大自动生成版本已删除；当前文档以精简、准确、可维护为目标。schema 真相以 `src/webarchiver/db/models.py` 为准。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 三主线共享同一平台内核，脚本或 route package 承载站点逻辑 | `application/`、`api/runtime*.py`、`site_ai/`、`route_packages/lifecycle.py` 已按边界拆分；capture/replay/search、frontier、run-topic 和 site-ai dry-run 均有本机 opt-in smoke | 真实浏览器扩展环境和第三方 live targets 仍需 operator 验证 |
| 只保存归档证据和可审查事实，不恢复超配持久队列 | capture、artifact、replay URL key、`get_urls` 的 frontier 事实列、topic state、route package governance 已是主要事实源；discovery pipeline 已输出 stepwise diagnostics | 更丰富的 operator 分析视图仍可继续补强 |
| trial 包先隔离试跑，再审查晋升为 trusted | worker subprocess、trial schema、role isolation preflight、lifecycle 决策层已存在；外层 sandbox 选择器已 fail-closed，当前只支持 `none` | 更强 OS/container sandbox 仍是未来独立 runtime boundary，不是当前运行前提 |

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

`ArchiveService.capture_url()` 通过脚本或 route package 抓取，保存 `get_urls`/`post_urls`、`request_bodies`、`artifact_files`/`artifacts`、`get_captures`/`post_captures`；唯一、无歧义的 capture 回放面是 `render_capture(capture_kind, capture_id)`，`render_view(capture_id)` 仅作为旧 GET 脚本兼容入口。

- **能力策略**：生成脚本受 `capability_policy` 约束——template generation injects default capability_policy；运行时 capability_policy must be allowed。生成模板固定继承平台的 typed HTTP request transport，不再注入或选择 transport module；策略只声明并校验脚本实际需要的普通 capability，缺失或越权 capability 会被拒。
- **保存证据**：capture 写入后产生 `capture_completed` 事件证据；用户已明确决定不提供 WARC/WACZ 导出，平台不暴露 `.warc`、`.wacz` 或 WACZ 完整性视图，只保留内部 capture manifest、dependency index、render/replay 与 payload reuse 证据。
- **去重与搜索**：`duplicate-canonical-url` 只用已保存 artifact 的 digest/size 直接匹配，不再维护 payload digest 索引表；搜索只覆盖 URL、状态和 capture 元数据，不做内容正文索引或重建任务；`replay_qa` 通过只依赖存储数据的回放路径校验归档可回看。
- **网络资源原则**：Playwright 路由发现到的资源只进入 frontier/发现队列，不跨请求、跨 worker 暂存响应体；资源 capture 或 replay 需要时重新请求，避免维护短生命周期网络响应缓存。
- **回放查找原则**：`ReplayUrlkeyCaptureIndex` 保留，用于 Memento/Wayback 风格的 URL key + 时间戳查找；它是回放入口索引，不承载内容搜索、payload 去重或短生命周期响应复用。
- **存储生命周期**：`storage_lifecycle.py` 仅保留可执行运维（审计孤儿对象、删除、修复缺失引用）；历史的 fixity/billing/invoice/cost/object-lock/inventory 合规机制已删除（对单机本地部署超配）。

## 主线二：主题 frontier 调度

`FrontierRunner.run_next()` 消费轮转扫描（sweep）调度器 `SweepFrontier`（`application/sweep_frontier.py`）：`get_urls` 是 frontier 持久化表，第一阶段按 id 升序游标扫描补批（`id > scan_id`，轮次判据 `last_attempted_at IS NULL OR last_attempted_at < sweep_started_at`）进入进程内 FIFO `deque`，不做优先级排序——topic_score 只在发现时的概率准入过滤入口。fast-feedback lane 里刚准入的 URL 在普通 deque 前优先出队（等价前插，出队时按相同门槛重新校验）；生产事务尚未提交导致的短暂无行会在有界 TTL 内重试，明确无效行或超时 ghost 丢弃。第二阶段从队首派给 worker，限速拒绝原子回普通队尾。执行结果不再逐条写回：完成事实（last_attempted_at、last_error_kind 等）进内存攒批缓冲，按条数/时间上限用 executemany 批量 UPDATE 刷库（postgres 上该会话 `synchronous_commit=off`）。没有 state 状态机、没有 claim 租约；互斥由进程内锁承担，运行契约是同一数据库同时只跑一个爬取进程。

调度审计与学习的当前语义：

- **轮转扫描与完成水位**：位置状态分两层——内存 `scan_id` 是扫描前沿，领先推进不持久化；持久化 cursor（`sweep_state` 单行 meta 表：cursor、sweep_started_at、round_number）是**完成水位**，仅当其之下所有已选取项的结果都已刷库时才推进，且与完成攒批在同一事务中更新。崩溃重启从水位重扫，已刷库的完成项被轮次判据自然过滤；语义 = 每轮对每 URL 至少尝试一次，重复上限一个攒批窗口。
- **轮次屏障**：扫描到表尾不立即开新轮——先排空队列、等待全部在飞选取结束、最终刷库，才单事务写入 `cursor=0, sweep_started_at=now()` 翻转轮次（轮次快于 `sweep_min_round_interval_seconds` 时在边界空转，防小表紧循环重爬）。失败即完成：失败同样写 `last_attempted_at`（+error kind），本轮不重试，下轮自然再试。
- **状态边界**：`get_urls` 只记事实，无 state 列——身份三元组（full_domain_id, scheme_code, path）唯一，加评分（score/topic_score/uncertainty）、suppression_reason、seen/attempt/success 时间戳与最新抓取摘要（last_capture_id/last_http_status/last_error_kind/consecutive_failures）。页面正文不计算或持久化去重签名；唯一字节内容身份是 Artifact `(size_bytes, content_hash)`。`post_urls` 是端点注册表（身份多一列 request_content_type_code），无任何调度语义：POST 由站点脚本在 capture 会话中显式发起（fire-once，框架永不自动重试），请求体记录在 `post_captures.request_body_id` 上。
- **并发与礼貌**：`CrawlPool`（`application/crawl_pool.py`）是单进程线程池；被动 capture 在每个 ladder transport attempt 前按 `apex_domain.id` 消费进程内 fixed-window AND 策略。policy 是一组 `(duration_seconds, capacity)` windows，一次正整数 cost 只有在所有窗口均满足 `count + cost <= capacity` 时才原子加入全部窗口；cost 大于任一 capacity 会立即报配置错误。默认 policy 为 `((30,30),(3600,500),(86400,1500))`；发送前判定为 document/HTML 或未知的请求 cost=10，明确非 HTML 静态资源、数据或压缩包 cost=1，响应类型不会事后追补。状态是 `RLock + OrderedDict` 有界 LRU，淘汰/重启即重置，不建表、不承诺跨进程共享。policy 由实际 routed script 决定，协调线程不做平台默认 peek；worker 权威拒绝后 URL 回 FIFO 队尾，同一 admission cycle 每 URL 最多派发一次，等待全部在飞结果后只有整圈全拒才睡到最早 retry。拒绝只阻止下一次 attempt：GET 的前一 tier 可能已发出，回尾后可能重复首个 GET；POST fire-once，不进入第二次发送。主动 gateway 默认不消费；脚本显式调用 `reserve_rate_limit(...)` 时，省略 cost 会使用同一 URL 预分类，也可显式覆盖。
- **执行事实**：执行历史只有日志与 capture 行；成功 capture 经攒批更新 URL 摘要，并为非 trial capture 写入 `replay_urlkey_capture_index`。发现链接经 `script_runtime/url_pool.py` 攒批后批量 `INSERT ... ON CONFLICT DO NOTHING` 入 `get_urls`。
- **进程内缓存**：编码本 name↔id 双 dict 缓存提交后发布（`db/codebooks.py`，按 trial schema 分桶，rollback 不留幽灵 id）；apex 域名解析短 TTL 缓存（`candidate_discovery/frontier_gate.py`）；proxy endpoint 列表短 TTL 缓存（`capture/escalation/proxy_pool.py`）。只缓存普通值，绝不缓存 ORM 实例。
- **在线学习**：每页至多一条 fast-feedback URL 进入进程内 pending cache；抓取回来确实是 HTML 时按页面主题分训练 FTRL，模型持久化为单个 WAFT 权重文件。
- **观测边界**：后台维护只做进程内 sweep 状态探针快照（另有可选的 site-ai crawler artifact GC）；主动计划由 `crawl_plans` 持久化，`ActivePlanScheduler` 在单 scheduler 进程内按 id 轮转到有界 ready pool，并可等待最早 `next_run_at`。每个 slice 由 `PlanProcessExecutor` 监督可终止子进程；同 script ID 发布/冻结有共享 gate + drain 屏障，但只覆盖主动 plan，不覆盖已在飞的被动 capture/render/API frame。跨 scheduler plan claim/lease 和内部告警状态机仍未实现。

## 主线三：AI 站点爬虫生成

生成主线只有一条后端：CLI agent loop（`site_ai/agent_generation.py`）。agent 在仓库外租约草稿目录中直接编写编号 `N.py`（SiteScript 子类）、`N.codec.html` 与 `router.py`，经 AST 契约检查与 codec round-trip 校验后物化为 route package。持久事实只落在 `crawler_scripts`、script trials、captures、route package governance 与 artifacts；不再为 AI 生成过程的运行日志、站点级注册表或 payload store 建表。

生成与评估证据（只保存有用信息、运行中变准）：

- `site_structure_summary` 与 `site_structure_expectations`：benchmark 结果里对站点结构的分析与期望，驱动脚本质量评分与漂移判断。
- `benchmark_score`：生成脚本在 inline trial / benchmark case 上的评分摘要（`application/generated_benchmark_payloads.py`），作为晋升与准确度跟踪依据。
- 运行中提升准确度走 production_review 闭环：包累计 10 次成功试跑触发 finalize 审查（`PRODUCTION_FINALIZE_THRESHOLD`，`site_ai/package_governance.py`），决策为 continue / freeze_and_rewrite / request_human_review / update_notes；站点 crawler 不再有独立 selector patch 控制面。
- site-level AI 脚本 schedule worker、payload writer 和 generic automation planner/recorder 已删除；后续自动化应从 route package / frontier / artifact 等真实持久事实出发。
- 历史的 AI 计费/配额/快照导出/离线重放分布式 work-queue、payload-extraction work-queue、LSH 相似度索引、prometheus/runbook 可观测性已删除（超配基础设施）。

## Trial 数据库与隔离

trial 包在受限子进程中执行，并可启用数据库角色隔离：

- 启用 `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION` 后，worker process receives the trial database URL as its project database URL（`WEBARCHIVER_TRIAL_DATABASE_URL`），并以 restricted trial role and trial schema search path 运行；trusted active packages keep the normal database role。
- restricted PostgreSQL role 仅授予必要的 USAGE / CREATE 与 sequence privileges；当前支持边界是本机 worker process + 数据库角色/搜索路径隔离。后续如需更强隔离，优先明确本机进程权限、网络出站策略和 OS-level resource boundary，不把 Docker / compose 作为项目运行前提。

## 规范入口

- HTTP：`src/webarchiver/api/app.py`、`api/runtime.py`、`api/deps.py`
- 编排：`src/webarchiver/application/{archive_service,script_execution,frontier,storage_lifecycle}.py`、`src/webarchiver/site_ai/{generation_workflow,script_generation}.py`
- 治理与隔离：`src/webarchiver/route_packages/`、`src/webarchiver/worker/`
- 动态脚本契约：`src/webarchiver/script_runtime/`、`scripts/system/`

详细的简化决策与执行历史见 `docs/2026-05-28-three-mainline-simplification-log.md`；当前与目标态的偏差见 `docs/current-state-and-architecture-debt.md`。
