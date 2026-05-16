# 外部项目对照后的阶段成果与决策记录

日期：2026-05-16

本文记录本轮阅读 `docs/external-project-research/`、对照项目历史文档和代码后的阶段成果。它不是最终实现计划，而是下一轮实现前的架构决策基线。

## 1. 本轮分析范围

本轮重点对照了三类外部项目：

- 网页归档与回放：ArchiveBox、Browsertrix Crawler、Heritrix3、pywb
- 搜索引擎式 frontier 与调度：Scrapy、Apache Nutch、Apache StormCrawler、Crawlee、Apify
- AI 生成爬虫与结构化抽取：Crawl4AI、Firecrawl、Stagehand、ScrapeGraphAI、Airbyte、Zyte API

同时对照了本项目已有文档与代码，包括：

- `docs/requirements-and-framework.md`
- `docs/architecture.md`
- `docs/current-state-and-architecture-debt.md`
- `docs/implementation-plan.md`
- `docs/external-project-research/webarchiver-evolution-roadmap.md`
- `docs/competitive-benchmark-and-improvement-roadmap.md`
- `docs/crawl-prioritization-research.md`
- `docs/schema.md`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/db/models.py`
- `src/webarchiver/application/generated_workflow.py`
- `src/webarchiver/application/capture_manifest.py`
- `src/webarchiver/search/`
- `src/webarchiver/replay/`
- `src/webarchiver/route_packages/`
- `src/webarchiver/worker/`

## 2. 项目三条主线

本项目可以拆成三条主线，但不能把它们做成三个互不相干的系统。

### 主线 1：类似 Wayback Machine 的网页保存系统

目标不是简单保存一个 HTML 文件，而是建立可查询、可迁移、可解释的网页保存能力。

外部参照：

- ArchiveBox 强调多产物保存、可操作性和个人/团队归档工作流。
- Browsertrix Crawler 强调浏览器级采集、WARC/WACZ、可复现采集和质量报告。
- pywb 强调回放、重写和归档格式兼容。
- Heritrix3 强调大规模网页归档中的 frontier、scope、politeness 和可恢复运行。

对本项目的启发：

- 保存层要能支持未来重新解释，而不是只服务当次抽取。
- 回放、搜索、结构化抽取应当是保存结果上的不同解释层。
- 归档证据不等于必须保存所有页面模板。是否保存完整原始响应、截图、WARC、结构化表，应该由策略和脚本决定。

### 主线 2：搜索引擎式自动迭代爬取与优先级调度

目标是建立持续扩展 URL 集合的 frontier，而不是一次性队列。

外部参照：

- Scrapy 提供 request fingerprint、scheduler、dupefilter、middleware 和扩展点。
- Apache Nutch 提供 crawl db、generate/fetch/parse/update 的批处理式 frontier 模型。
- StormCrawler 提供流式 URL 状态、拓扑和实时调度。
- Crawlee 和 Apify 提供生产化队列、host 限速、session、retry、proxy 和 actor 运行模型。

对本项目的启发：

- URL 身份、topic frontier 状态、尝试记录、crawl job 必须分层。
- frontier 不能只是“下一条 URL”的选择函数，而应成为可恢复、可审计、可暂停、可重试、可回放决策的调度系统。
- 主题命中判断、链接优先级、recrawl、trap suppression、host budget 都应进入 frontier 调度模型。

### 主线 3：AI 生成站点爬虫脚本与结构化保存

目标不是让 AI 做一次抽取，而是让 AI 生成、试跑、改进站点特化逻辑。

外部参照：

- Crawl4AI 和 Firecrawl 强调面向 LLM 的抓取、清洗和结构化输出。
- Stagehand 强调用自然语言和受控浏览器动作结合完成网页操作。
- ScrapeGraphAI 强调用图式/任务式结构组织抽取。
- Airbyte 强调 connector spec、schema、运行协议和治理。
- Zyte API 强调托管式提取、反封锁和浏览器升级能力。

对本项目的启发：

- AI 输出不应长期以一段任意 Python 作为唯一真相。
- 更稳的方向是：AI 先生成站点画像、路由规则、抽取 schema、动作计划和能力需求，再由平台编译或执行。
- 但本项目仍然保留脚本优先的现实路径：当声明式 spec 无法覆盖复杂站点时，脚本仍是执行单元。

## 3. 本轮已确认的用户决策

### 决策 1：下一阶段先做 Frontier 调度成熟化

下一轮实现优先级确定为 Frontier，而不是先做 AI Generated Spec v1 或 Replay/WACZ。

原因：

- 没有成熟 frontier，网页保存会退化成低质量囤积。
- 没有成熟 frontier，主题命中学习没有稳定的反馈入口。
- 没有成熟 frontier，AI 生成脚本的效果也难以被统一评估，因为系统缺少统一的 URL 选择、尝试记录和收益衡量。

因此下一阶段的核心不是“多爬一些 URL”，而是把调度状态、尝试、预算、恢复和学习闭环做成平台能力。

### 决策 2：落盘保存的信息由 AI 生成脚本决定

此前分析中曾提出“原始证据默认保留，模板噪声 suppression 放在抽取层”。该假设已被修正。

新的项目决策是：

- 落盘保存什么，由 AI 决定生成的脚本或路由包负责。
- 脚本可以只保存对目标有用的信息，而不是强制保存完整网页模板。
- AI 可以根据需要为结构化信息建立新表。
- 平台职责是提供受控持久化、DDL 门控、审计、试跑隔离和可追踪元数据，而不是强制所有站点都进入同一种 capture artifact 形态。

这意味着主线 1 的“保存系统”在本项目中不是传统 Wayback 的完整网页镜像优先，而是“由站点特化脚本决定保存证据和结构化信息”的保存系统。对重要页面，脚本仍可选择保存完整响应、截图、WARC 或 replay 产物；对模板噪声极重但结构化字段明确的站点，脚本可以选择只保存结构化记录和必要证明材料。

### 决策 3：运行中学习可以自动生效，但必须保留可审查记录

此前建议是“new spec -> trial -> review -> promote”作为统一链路。该建议需要放宽。

新的项目决策是：

- 低风险的 scorer 参数、链接优先级、主题判断阈值、host/branch 质量分等运行中学习结果可以自动生效。
- 自动生效不等于不记录。
- 未审查的信息必须保留记录，后续可以追加审查。
- 已经审查过的信息也必须保留记录，并且允许再次审查。
- 审查不是一次性覆盖，而是追加式事件流。

因此学习闭环要区分两类对象：

- 可自动生效的调度/评分参数。
- 必须经过 trial、review 和 release 治理。

## 4. 当前代码与目标的差距

### 4.1 Frontier 已有基础，但还不是成熟调度系统

当前已有基础：

- `topic_frontier_states` 已承载 topic priority、topic score、uncertainty、retry/revisit、suppression 等字段。
- `FrontierRunner` 已能从 URL、域名和 frontier state 投影出下一批候选。
- domain budget、cooldown、lease、decision audit 已有雏形。

主要差距：

- 缺少明确的 `crawl_job` 概念。
- 缺少 durable `frontier_attempt` 作为一次调度尝试的核心事实。
- host budget 仍偏简单，尚未形成可学习、可快照、可恢复的预算对象。
- pause/resume/recovery 仍不够完整。
- frontier strategy 还没有成为可版本化、可比较的策略对象。
- topic review label 尚未形成 scorer version、training dataset、evaluation report。

### 4.2 AI 生成已有治理框架，但生成物仍偏脚本

当前已有基础：

- AI provider JSON 校验已经存在。
- generated workflow、trial、benchmark、capability policy 已经形成链路。
- route package 和 worker 隔离已经成为治理主路径。

主要差距：

- AI 主输出仍是模板化 Python。
- site profile、route spec、extraction spec、action plan 尚未成为一等生成物。
- capability policy 目前偏窄，还不能表达浏览器动作、结构化写入、新表创建等真实需求。
- DDL 与结构化持久化虽然有治理方向，但需要和 AI 生成脚本的保存决策更明确地接起来。

### 4.3 保存与回放已有能力，但不应主导下一阶段

当前已有基础：

- capture manifest、artifact、replay rewrite、search service 已有实现。
- 文档中已经有 WARC/WACZ、export、replay QA 等方向。

主要差距：

- replay QA 仍轻。
- full-text search、readable text、structured fields ranking 还不成熟。
- WACZ/export 还不是完整产品能力。

这些能力重要，但下一阶段应让位于 Frontier 成熟化。原因是保存和回放的质量高度依赖调度选择质量。

## 5. 八个已识别的改进方向

本轮外部项目对照后，当前已识别的优化方向应按以下八项追踪。下一阶段优先实现第 1 项和第 2 项中与 Frontier 调度成熟化直接相关的部分，其余方向保留为后续路线。

### 5.1 Frontier 状态模型与调度事实分层

把 URL 身份、topic frontier state、frontier attempt、crawl job 分开，避免把“URL 是什么”“当前 topic 下如何调度”“某次为什么被选中”“某个 crawl 批次采用什么策略”混在一起。

关键对象：

- `crawl_job`
- `frontier_attempt`
- `topic_frontier_states`
- `frontier_decision_audits`
- `frontier_leases`

### 5.2 Host budget、politeness、恢复与运行控制

把 host/domain 级预算从简单冷却升级为可学习、可恢复、可暂停/恢复的运行控制面。

关键能力：

- host/domain budget state
- adaptive cooldown
- in-flight concurrency
- stale lease reclaim
- pause / resume crawl job
- retry / revisit / retire
- trap suppression

本轮确认并实现的 5.2 运行控制范围：

- `host_budget_states.in_flight_count` 和 `allowed_concurrency` 参与 `FrontierRunner.run_next()` 调度，而不是只作为诊断字段存在。
- host capacity 是 host 级阻塞：如果最高优先级候选 host 已满，runner 会继续选择后续仍有 capacity 的 host，而不是让单个 host 阻塞整个 frontier。
- 选中 URL 并 claim lease 后增加 host in-flight；成功、失败、trial terminal outcome 后归还 in-flight。
- stale lease reclaim 不只标记 `frontier_leases` 过期，还会把关联的 selected `frontier_attempts` 标成 expired，并根据 attempt 的 host budget snapshot 归还 in-flight。
- `POST /api/frontier/host-budgets/{budget_id}/policy` 提供 operator policy 更新入口，可调整 `allowed_concurrency`、`status` 和 `cooldown_until`，用于人工 politeness / pause / recovery 控制。
- `POST /api/frontier/{frontier_id}/retry`、`/revisit`、`/retire`、`/suppress` 提供 URL/frontier state 级运行控制入口，用于恢复、立即复访、退休和 trap/manual suppression。
- adaptive cooldown 的最小实现仍由 `record_domain_success()` / `record_domain_failure()` 根据 domain success/failure budget score 计算，并同步镜像到 host budget state；更复杂的学习型 cooldown 算法保留给后续学习策略层。

### 5.3 Topic relevance learning loop

把 topic review label、运行收益、链接上下文和失败样本变成可版本化的学习数据，而不是只做一次性状态修改。

关键能力：

- topic review label ingestion
- uncertainty sampling
- scorer version
- training dataset snapshot
- evaluation report
- branch yield metrics
- 自动生效但可复审的 learning event

本轮 5.3 启动记录：

- 现有代码已经具备 5.3 的事件账本基线：`frontier_learning_events` 记录自动 frontier attempt success/failure，以及人工 topic review label 对 `topic_frontier_states` 的 before/after 修改。
- 现有 topic review 训练样本导出仍偏“一次性列表”：`POST /api/topic-review/training-examples/export` 会返回 label、URL 和 frontier score features，但导出动作本身没有形成可版本化快照。
- 本轮先把 5.3 收窄为无 schema 变更的最小闭环：新增 `POST /api/topic-review/training-examples/snapshot`，用默认 `topic-link-rule-v1` 或调用方传入的 `scorer_version` 生成训练集快照、轻量 evaluation report，并追加一条未审查的 `frontier_learning_events` 事件。
- 快照事件类型为 `topic_training_dataset_snapshot`，`source` 为 `evaluation`，`reviewed=false`，`scorer_version` 记录生效的 scorer 版本；`after_json.evaluation_report` 记录样本数、label 分布、按 label 聚合的平均 topic hit / uncertainty score；`evidence_json.examples` 保留本次快照样本。
- `scripts/system/baseline_script_base.py` 记录的 topic link observation score 现在带 `scorer_version`，便于后续把链接上下文、topic score 和训练样本关联到具体评分规则版本。
- 尚未实现真正的模型训练、评估集拆分、branch yield 学习、失败样本自动重权重和 scorer 参数自动发布；这些仍保留为 5.3 后续子目标。

本轮扩大后的 5.3 v1 决策：

- 允许新增 schema，把 `topic_scorer_versions`、`topic_learning_runs`、`branch_yield_metrics` 作为一等对象，而不是继续把所有学习结果塞进 JSON 事件。
- 第一版仍采用确定性的规则学习，不引入外部 ML 框架；学习对象是 topic link scorer 的权重、阈值、source page bonus、trap/low-yield penalty 等低风险参数。
- `topic_learning_runs` 负责保存训练快照、baseline/candidate 对比评估、自动发布决策和失败原因。
- `topic_scorer_versions` 负责保存 candidate/active/rejected 等 scorer 版本状态，active scorer 应能复现并替代当前 `topic-link-rule-v1` 常量。
- `branch_yield_metrics` 先按 source URL、host 和 path signature 聚合 selected/success/failure、人工 label 命中和平均 topic score，用作后续 frontier priority 的有界加权项。
- 自动生效边界仅限低风险 scorer 参数和 branch yield priority 调整；新脚本、新 DDL、capability policy 扩权和 browser-first 默认策略仍必须走 trial、review 和 release 治理。
- 正式设计文档记录在 `docs/superpowers/specs/2026-05-16-topic-relevance-learning-loop-v1-design.md`。
- 本轮扩大后的实现计划记录在 `docs/superpowers/plans/2026-05-16-topic-relevance-learning-loop-v1.md`。

本轮扩大后的 5.3 v1 已实现范围：

- 新增迁移 `0028_add_topic_learning_loop_tables.py` 和 ORM 模型 `TopicScorerVersion`、`TopicLearningRun`、`BranchYieldMetric`，把 scorer 版本、学习运行和 branch yield 聚合从事件 JSON 提升为可查询的一等对象。
- topic link scorer 增加参数化入口，默认 `topic-link-rule-v1` 行为保持兼容；candidate 参数当前由确定性规则从人工 label 样本中推导，不引入外部 ML 依赖。
- `TopicLearningService.create_learning_run()` 会生成训练快照、candidate scorer、evaluation report、activation decision 和 learning events。自动激活 gate 要求最小样本数、存在 irrelevant 样本、存在正样本、存在正向通过信号，并且 candidate false positive 不比 baseline 回退。
- `POST /api/topic-review/learning-runs`、`GET /api/topic-review/learning-runs`、`GET /api/topic-review/scorer-versions`、`POST /api/topic-review/scorer-versions/{scorer_version_id}/activate` 和 `GET /api/topic-review/branch-yield-metrics` 已挂载到 topic review 控制面。
- `POST /api/topic-review/branch-yield-metrics/recompute` 已挂载到 topic review 控制面，用于手动刷新 branch yield 指标。
- branch yield 聚合会从同 scorer version 的 topic link observations 和最新人工 label 计算 source URL、host、path signature 三类 scope，记录 selected/success/failure、strong/weak/irrelevant label count、平均 topic score、`yield_score` 和 scorer version；重复重算会按 `(scope_type, scope_key, scorer_version)` 更新已有指标。
- frontier 排名已消费默认 `topic-link-rule-v1` 的 host 级 branch yield，对 `priority_score` 做有界调整；其它 scorer version 的同 host 指标不会混入当前排名。
- 每次学习运行、candidate 创建、自动激活、人工激活和 branch yield 更新都会追加 `frontier_learning_events`，保留未审查自动生效和人工复审证据。

本轮 5.3 仍未实现的边界：

- 尚未把 active `TopicScorerVersion` 动态接入所有 topic scoring call site；当前 frontier branch yield 仍以默认 scorer version 读取。
- 尚未实现训练/验证集拆分、离线模型训练、在线 A/B、漂移检测或人工审核 UI。
- branch yield 的重新计算目前是 service/API 层能力，尚未接入周期性 scheduler。

### 5.4 Generated Spec v1

把 AI 输出从“直接生成 Python 脚本”逐步升级为可审查、可比较、可编译的声明式 spec。

关键对象：

- site profile
- route spec
- extraction spec
- action plan
- capability policy
- Python fallback script

本轮 5.4 Generated Spec v1 MVP 启动记录：

- 新增 `src/webarchiver/ai/generated_spec.py`，把 Generated Spec v1 作为网络无关、可审查、可比较的 Pydantic schema，而不是立即接入 provider、DB、route package 或 runtime。
- `GeneratedSpecV1` 目前包含 `site_profile`、`route_spec`、`extraction_spec`、`action_plan`、`capability_policy` 和可选 `python_fallback_script` 六个顶层对象。
- site profile 会规范化 domain；capability policy 会去重 requested/allowed capabilities，并在 requested capability 超出 allowed capability 时标记 blocked。
- 交叉校验要求 route 的 `extraction_target` 指向 extraction record type，action step 使用的 capability 必须已声明在 capability policy 中，`python_fallback` 策略必须附带 fallback script 元数据。
- `review_summary()` 提供面向人工审查的紧凑摘要；`comparable_dict()` 提供稳定比较 payload，并故意排除 fallback reason 这类自由文本噪声。
- 本轮没有修改 DB 模型、迁移、搜索、replay 或 DDL runtime；Generated Spec 仍不是默认主路径，但已接入一个显式 trial 切片。
- 用户已确认后续 route spec 应对齐现有 route-package matcher 形态，而不是长期保留独立 URL glob 语义。
- 本轮继续推进了一个小切片：`RouteSpecRule` 现在支持 `matcher_style: route_package` 和结构化 `matcher` payload。payload 以当前 route package 的 `route_url(url)` 约定为中心，只表达 `entrypoint: route_url`、`exact_paths` 和 `path_prefixes`，对应现有 `scripts/1/router.py` 中基于 `urlparse(url).path` 的 exact/prefix 路由判断。
- 旧 `url_patterns` 路由仍可通过默认 `matcher_style: url_patterns` 校验，用于迁移兼容；新 review summary 会列出 `route_matcher_styles`，`comparable_dict()` 会稳定保留 route-package matcher 形态并去掉空的 path rule 列表。
- 已新增 provider/prompt/validator 切片：Claude provider 可请求 `GeneratedSpecV1` JSON、校验 schema，并把 route/extraction/action 子集编译成 legacy script trial plan。
- `GeneratedScriptWorkflow.create_and_optionally_trial(use_generated_spec=True)` 已能走 Generated Spec -> compiled script plan -> 现有 trial 脚本路径；该切片用于试跑兼容，不改变 runtime route package 执行链路。
- route-package-native predicate 当前仍收敛为 exact/prefix path；是否扩展为更丰富但仍非 glob 的 matcher 词汇保留为后续 compiler 设计问题。
- 详细计划和后续步骤记录在 `docs/superpowers/plans/2026-05-16-generated-spec-v1-mvp.md`。

### 5.5 受控 runtime capability 与 browser escalation

把脚本和 AI spec 能使用的能力显式化，尤其是 requests-only、selective render、browser-first 之间的升级条件。

关键能力：

- `requests_fetch`
- `browser_navigate`
- `browser_click`
- `browser_wait`
- `browser_scroll`
- `extract_structured`
- `collect_links`
- `emit_capture`
- `emit_discovered_url`
- browser escalation policy

本轮 5.5 MVP 已实现范围：

- 新增 `src/webarchiver/runtime_capabilities.py`，把 runtime capability 显式化为枚举：`requests_fetch`、`browser_navigate`、`browser_click`、`browser_wait`、`browser_scroll`、`extract_structured`、`collect_links`、`emit_capture`、`emit_discovered_url`。
- 新增 runtime mode：`requests_only`、`selective_render`、`browser_first`。
- 新增审计友好的 `RuntimeCapabilityDecision`，统一返回 `decision`、`allowed`、`runtime_mode`、`recommended_mode`、`requested_capabilities`、`allowed_capabilities`、`blocked_capabilities` 和 `reasons`。
- `requests_only` 允许纯 requests 抓取、结构化抽取、链接收集和 emit；遇到浏览器能力时阻断并建议 `selective_render`。
- `selective_render` 允许受控浏览器导航、等待、点击、滚动以及 requests 能力，用于按需渲染页面。
- `browser_first` 作为默认高风险模式，必须带 `reviewed_browser_first=True` 才允许；该决策与 5.3 中“browser-first 默认策略仍必须走 trial、review 和 release 治理”的边界一致。
- 新增 `decide_browser_escalation()`：根据 `empty_response`、`js_required_marker`、`rendered_content_required` 建议从 requests-only 升级到 selective render；根据 `interaction_required`、`session_required` 或交互类 browser capability 建议升级到 browser-first。
- 新增 `tests/unit/test_runtime_capabilities.py` 覆盖能力枚举、requests-only 阻断、selective render 允许、browser-first grant、未知能力阻断和升级理由。
- Generated-script `capability_policy` 现在保持旧字段兼容，同时附加 `runtime_policy_version`、`runtime_capabilities`、`runtime_capability_mapping` 和 `runtime_capability_decision` evidence；默认生成脚本和 Claude provider 生成链路可直接继承该 runtime 映射。
- 用户已确认 `schema_declaration` 不算 runtime action；它现在作为 generated policy 的 `non_runtime_capabilities` evidence 保留，不进入 `runtime_capabilities` 或 runtime policy decision。

本轮关键决策：

- 本次只实现 capability policy core，不接入 DB、迁移、Generated Spec、搜索、replay 或 DDL helper。
- 新 capability 名称与 5.5 目标保持一致；用户已确认旧 `generated_policy.py` 中的 generated capability 后续应映射/迁移到新 runtime capability 词表。
- 已新增 `normalize_legacy_generated_capabilities()`，把 `http_get`、`html_parse`、`link_discovery`、`structured_extraction` 等旧能力映射到新 runtime capability，作为渐进迁移入口。
- 本轮接入生成脚本 policy evidence 时只做 additive enrichment，不改变 legacy `requested_capabilities`、`status`、`checks` 或 template metadata contract。
- 升级判定返回“建议/阻断/允许”的审计决策，不直接启动浏览器或改写 frontier 调度。

未决问题：

- browser-first 的 reviewed grant 最终应由 route package review、generated workflow release，还是单独 capability review event 提供。
- `browser_click` 在 selective render 中是否应长期允许，还是后续拆成更细的“非状态改变点击”和“状态改变交互”。

下一步：

- generated workflow 已把 generation 内的 runtime capability decision 汇总为 run-level `runtime_capability_evidence`，并随 generated run evidence 一起记录。
- 为 AI spec v1 增加 capability policy 字段时复用该模块，而不是复制 capability 字符串表。
- 把 browser escalation signal 的来源接入 requests capture / page classifier / trial benchmark，而不是由调用方手工传入。

### 5.6 AI 脚本决定保存形态与结构化 DDL 治理

落盘保存什么由 AI 生成脚本或受治理路由包决定。平台要支持脚本建立站点专用结构化表，但必须保留 DDL 门控、trial 隔离、审计和 lineage。

关键能力：

- script-owned structured tables
- DDL simulate / trial / gate
- schema 与脚本版本绑定
- row-level source metadata
- table lineage
- review / re-review event

本轮 5.6 启动记录：

- 新增 `src/webarchiver/structured_tables.py` 作为纯逻辑治理核心；本轮不执行 DDL、不新增迁移、不修改 ORM 模型。
- 结构化表声明由 `StructuredTableSpec` / `StructuredColumnSpec` 表达，绑定 `owner_script_id`、`owner_script_version` 和 `schema_version`。
- `validate_structured_table_spec()` 校验 SQL identifier、脚本归属、版本字段、重复列、平台保留 metadata 列和允许的结构化字段类型。
- `simulate_structured_table_ddl()` 只返回模拟 SQL 和 owner metadata，明确 `executes_ddl=false`；DDL 真实执行仍留给后续受治理 runtime/helper。
- 行级 lineage 的最小规范包括 source URL、capture kind/id、script id/version、table schema version、run id、ingested time 和 lineage JSON。
- `decide_ddl_gate()` 区分 simulate / trial / public：trial 只允许写入显式 trial schema；public 需要既有脚本 DDL gate 通过，并且带 `review` 或 `re_review` 事件。
- 用户已确认 public script-owned 表命名空间采用 `public` 与 promoted package schema 两条路径：active/兼容查询表可进入 `public`，package/version 绑定表优先进入 promoted package schema；不采用独立 governed schema 作为当前默认方向。
- `GovernanceService.decide_structured_table_ddl()` 已作为应用层入口接入真实 `can_enable_ddl()` 结果、placement context 和 review event evidence。
- 详细实现记录和未决问题见 `docs/superpowers/plans/2026-05-16-script-owned-structured-ddl-governance-mvp.md`。

### 5.7 Replay Interpretation / Export v2

在脚本决定保存形态的前提下，继续强化已保存证据的解释、回放、导出和质量验证能力。

关键能力：

- replay interpretation layer
- dependency index
- replay QA
- export package
- WARC / WACZ compatibility path
- content-type-aware rewrite

本轮 5.7 启动记录：

- 在不改变脚本保存形态、不新增 schema、也不修改 Generated Spec / capability / DDL / search 的前提下，先实现 replay/export v2 的最小解释核心。
- 新增 `src/webarchiver/replay/export.py`，提供 `decide_replay_rewrite()` 和 `build_dependency_index()`。
- `decide_replay_rewrite()` 以 normalized content type 为主决策 HTML / CSS / pass-through；缺失 content type 时允许从 HTML-like decoded text 做保守判断。
- `build_dependency_index()` 对已保存的 HTML/CSS 文本构建非持久 dependency index，记录 `dependency_index_version`、`base_url`、content-type-aware rewrite decision，以及 fetchable dependency 的 source、original、resolved URL。
- HTML dependency index 目前覆盖 `href`、`src`、`action`、`poster`、`srcset` 和 inline CSS `url(...)`；CSS dependency index 覆盖 stylesheet 中的 `url(...)`。
- 非 fetchable URL 例如 fragment、`data:`、`mailto:`、`tel:`、`javascript:`、`blob:` 和已重写的 `/api/replay/` URL 会被排除。
- 该 index 只解释已经保存的证据，不声明依赖一定已归档；后续 replay QA / export package 可以用它和 capture/artifact 清单比对 missing dependency。
- 本轮下一小步已把 dependency index 接入 `build_capture_export_package()`：调用方可从 `replay_interpretation.dependency_indexes` 获取 response HTML/CSS artifact 的非持久 index。
- 当前 export package 集成优先通过 artifact/capture 的 `content_type_code` 解析 `content_type_codes.name`，其次读取 capture response headers，最后才用 storage path 的 `.html` / `.htm` / `.css` 后缀做 fallback；读取失败会记录到 `dependency_index_failures`，不阻断 manifest、file inventory、WARC descriptor 或 replay QA。
- export package 现在同时输出 `replay_interpretation.dependency_qa`，把 dependency index 中的 resolved URL 与已归档 GET/POST capture `final_url` 精确比对，报告 checked、archived、missing 计数和缺失依赖明细。
- 未决问题：是否增加独立 dependency-index endpoint，以及是否把 dependency index 纳入 WACZ compatibility descriptor 输入。
- 实现计划和 TDD 记录见 `docs/superpowers/plans/2026-05-16-replay-interpretation-export-v2-mvp.md`。

### 5.8 Search / Indexing v2

把当前基础搜索升级为能利用正文、结构化字段、topic 信息和脚本保存结果的检索层。

关键能力：

- full-text index
- readable text index
- structured field index
- capture / URL / script-version filters
- topic-aware ranking
- result snippets
- deduplication by content signature

本轮 5.8 启动记录：

- 已新增 `docs/superpowers/plans/2026-05-16-search-indexing-v2-mvp.md` 记录 Search / Indexing v2 MVP 的范围、决策、限制和下一步。
- 当前实现不改 DDL，继续复用 `capture_search_documents.indexed_fields_json` 承载 readable text、structured fields、topics 和 script version。
- `build_capture_search_document()` 已支持 readable text、结构化字段、topic 分数和 script version，`document` 仍作为兼容 full-text surface。
- `SearchFilters` 已扩展 capture kind、URL contains、URL id、script version；service 层已支持 indexed search 的 topic-aware ranking、snippet、按 `content_hash` 去重。
- 用户已确认 HTTP search route 应暴露 v2 参数；`/api/search` 现在接受 `capture_kind`、`url_contains`、`url_id`、`script_version`、`topic` 和 `deduplicate` 并传给 search service。
- 搜索结果现在输出 `rank_diagnostics`，解释 matched field 权重、field score、topic bonus 和 total rank；按 content hash 去重时，保留结果会记录 dropped duplicate capture 的最小明细。
- 未决问题：真正的数据库 full-text/indexed predicate、script-owned structured table ingestion，以及 content signature 与 artifact hash 是否需要分离。

## 6. 下一阶段 Frontier 调度成熟化目标

下一阶段建议命名为：

> Frontier 调度成熟化

目标一句话：

> 把当前单 topic frontier 从“可选下一条 URL 的运行逻辑”升级为“可恢复、可审计、可学习、可自动生效但可复审的调度控制面”。

### 6.1 必须建立的核心对象

#### `crawl_job`

表示一次爬取运行、一个主题任务、一个策略批次或一次持续 crawl 会话。

应记录：

- job id
- topic / objective
- seed set
- frontier strategy version
- scorer version
- policy snapshot
- start / pause / resume / finish 时间
- stop reason
- crawl budget
- operator supplied constraints

#### `frontier_attempt`

表示一次 URL 被调度、执行和反馈的事实。

应记录：

- crawl job id
- url id
- topic frontier state id
- selected priority
- selected score
- decision reason
- host budget snapshot
- lease id
- execution result
- discovered link count
- topic yield
- saved information summary
- error / retry / suppression result

#### `host_budget_state`

表示 host/domain 级别的预算、冷却、健康和公平性。

应记录：

- host key
- current status
- cooldown until
- recent success/failure
- rolling latency
- rolling yield
- in-flight count
- allowed concurrency
- backoff reason
- last policy update source

#### `frontier_learning_event`

表示自动学习、人工审查、再次审查、参数变更和评分版本变化。

应记录：

- event type
- source：auto / human / script / evaluation
- reviewed flag
- supersedes / relates-to
- before / after value
- affected scorer version or policy version
- evidence references
- effective time
- review time

### 6.2 调度策略要显式化

下一阶段不应把策略继续写散在 selection 逻辑里。至少应让下列策略成为可命名、可记录、可测试对象：

- best-first by topic score
- breadth-first within depth bound
- host fairness
- revisit by freshness
- retry with backoff
- uncertainty sampling
- trap suppression
- branch yield exploitation
- exploration/exploitation balance

每一次 URL 被选中，都应能回答：

- 为什么选它？
- 为什么不是另一个候选？
- 当时使用的 scorer 和 policy 是哪个版本？
- 这次选择最后带来了多少有效信息？

### 6.3 自动生效与复审机制

Frontier 学习结果允许自动生效，但需要满足记录要求。

自动生效对象：

- link priority score
- topic score adjustment
- uncertainty score
- host quality score
- branch yield score
- retry/revisit interval
- trap penalty
- crawl budget weight

需要强审查对象：

- 新脚本
- 新 route package
- 新 DDL
- capability policy 扩权
- browser-first 默认策略
- 对外部系统产生副作用的动作

记录规则：

- 自动生效前后都要保留事件。
- 未审查事件不阻塞低风险参数使用。
- 后续人工审查可以接受、驳回、修正或标记为过期。
- 已审查事件可以再次审查，形成新的 review event。
- 不覆盖历史，只追加事件。

## 7. AI 生成脚本与保存策略的后续方向

虽然下一阶段优先 Frontier，但本轮已明确 AI 生成脚本的保存职责。

### 7.1 脚本决定保存形态

AI 生成脚本可以选择：

- 保存完整 response artifact。
- 保存正文清洗结果。
- 保存截图或 PDF。
- 保存结构化字段。
- 建立站点专用表。
- 只保存必要证明材料和结构化结果。
- 同时保存多个层次的产物。

平台需要提供：

- 受控 schema / table creation helper。
- DDL simulate / trial / gate。
- 表结构和脚本版本绑定。
- 每次写入的来源脚本版本。
- 可追踪的数据 lineage。
- 回滚或弃用脚本版本后的数据解释方式。

### 7.2 保存系统不再假设统一 artifact 优先

后续文档和实现需要避免一个误区：

- 不是所有页面都必须先完整保存再抽取。
- 也不是所有站点都必须进入统一通用表。
- 有用信息的定义由目标主题、站点类型、脚本策略和审查反馈共同决定。

但平台仍应鼓励脚本在必要时保存足够证据，原因是：

- 方便审计。
- 方便重新抽取。
- 方便解释结构化结果来源。
- 方便验证 AI 脚本是否误删了关键信息。

## 8. 文档需要随之修正的旧假设

以下旧假设应视为已过期或需要改写：

- “原始响应默认要保留”应改为“平台支持原始响应保存，但是否保存由脚本策略决定”。
- “提取失败不能污染原始证据”应改为“脚本保存的证据和结构化结果都必须有版本、来源和审计记录；如果脚本选择保存原始证据，则结构化抽取失败不能改写原始证据”。
- “学习始终经过 regenerate spec -> trial -> review -> promote”应改为“低风险调度学习可以自动生效，高风险执行逻辑仍需 trial/review/promotion”。
- “主线 1 优先补齐 WACZ/export”应推后到 Frontier 调度成熟化之后。

## 9. 建议的近期文档/实现顺序

1. 更新 `docs/requirements-and-framework.md` 中 artifact、AI 脚本保存、Frontier 与学习闭环的目标描述。
2. 更新 `docs/open-questions.md`，把本轮三个问题标记为已决策。
3. 为 Frontier 调度成熟化写正式 implementation plan。
4. 实现 crawl job / frontier attempt / host budget state / learning event 的最小数据库模型和迁移。
5. 给 `FrontierRunner` 增加 job-aware selection 和 attempt recording。
6. 把 topic review、自动 scorer 更新、人工复审统一落到 append-only learning event。
7. 再回头设计 Generated Spec v1，让 AI 生成脚本的保存决策、DDL 和结构化表建立进入治理链路。

## 10. 当前结论

WebArchiver 的竞争力不在于单独复制 Wayback、Google crawler 或 LLM scraper，而在于把三件事接起来：

- 可治理的站点特化保存。
- 主题感知、可学习、可恢复的 Frontier。
- AI 生成并持续改进脚本，但所有自动行为都有记录，所有高风险行为有治理。

下一阶段应明确聚焦 Frontier 调度成熟化。它是三条主线中最先需要补硬的中层能力，也是后续保存质量和 AI 学习质量的共同基础。
