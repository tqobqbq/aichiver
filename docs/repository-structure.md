# 仓库结构说明

本文把目标架构映射到当前仓库目录上，回答两个问题：

1. 新代码应该放在哪里
2. 当前哪些目录已经是规范边界，哪些仍是过渡或兼容层

如果需要确认“当前仓库现实上还没收敛好的地方”，请配合阅读 `docs/current-state-and-architecture-debt.md`。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 平台内核、脚本包、治理层分清目录边界 | `application/`、`api/`、`cli/`、`site_ai/`、`route_packages/`、`scripts/` 已按职责收敛 | 需要继续用文档一致性测试防止旧路径和已删除 API 回流 |
| 不为单一消费者预置 service/repository/registry 三件套 | route package 通用层保持为 `lifecycle.py`，site-ai 专用治理留在 `site_ai/` | 未来出现第二消费者时再提升抽象层 |
| 文档描述当前代码，不把历史目标误作已挂载能力 | mounted API、metadata-only search、browser ingest 范围已校准 | 主文档仍需持续维护目标态 / 现实 / 缺口摘要 |

## 文档层级

当你需要决定仓库下一步应该做什么时，使用以下顺序：

1. `README.md`
2. `docs/requirements-and-framework.md`
3. `docs/architecture.md`
4. 本文
5. `docs/current-state-and-architecture-debt.md`
6. 领域文档，例如 `docs/security.md`、`docs/rollout.md`、`docs/graph-boundary.md`、`docs/script-authoring.md`、`docs/script-runtime-capabilities.md`、`docs/setup-local.md`、`docs/g3-external-ai-crawler-research.md`、`docs/template-tree-codec-contract-reference.md`、`docs/worker-isolation-matrix.md`
7. `docs/2026-05-28-three-mainline-simplification-log.md`（三主线简化决策与执行历史）

如果代码与前几项主文档冲突，优先视为实现债务。

## 项目意图与代码分层

WebArchiver 当前目标不是“把所有抓取逻辑收进平台”，而是维持两种明显不同的代码：

- 平台内核代码：负责 API、治理、持久化、调度、审计、隔离、可观测性
- 脚本或路由包代码：负责领域抓取、发现、持久化细节、渲染

仓库结构也应该反映这条边界。

## 当前目录层次

### `src/webarchiver/application/`

推荐的编排层入口。新的服务编排、跨模块工作流、frontier 执行和脚本执行调度优先放在这里。

它当前已经承接：

- `archive_service.py`
- `capture_manifest.py`
- `capture_replay_interpretation.py`
- `capture_revisit_profile.py`
- `script_execution.py`
- `script_execution_types.py`
- `frontier.py`
- `frontier_types.py`
- `frontier_projection_builder.py`
- `frontier_projection_service.py`
- `frontier_repository.py`
- `frontier_runtime_queue.py`
- `frontier_run_payloads.py`
- `frontier_run_state.py`
- `frontier_decision_audit.py`
- `frontier_feedback.py`
- `frontier_capture_result_evidence.py`
- `frontier_content_signature.py`
- `frontier_projection_policy.py`
- `frontier_projection_summary.py`
- `frontier_revisit_policy.py`
- `frontier_run_policy_evidence.py`
- `readiness.py`
- `script_doctor.py`
- `worker_preflight.py`
- `config_validation.py`
- `failure_payloads.py`
- `artifact_storage_inventory.py`
- `artifact_storage_health.py`
- `artifact_storage_cleanup.py`
- `artifact_storage_repair.py`
- `storage_lifecycle.py`
- `topic_active_learning.py`
- `topic_learning.py`
- `generated_benchmark_payloads.py`
- `generated_benchmark_examples.py`
- `generated_benchmark_quality.py`
- `generated_benchmarks.py` — historical facade for benchmark case scoring
- `topic_review_payloads.py`
- `topic_scorer_training.py`
- `topic_review.py`

### `src/webarchiver/api/`

FastAPI 的 HTTP 边界。这里负责：

- 请求解析
- auth / dependency wiring
- 调用 application 或治理层
- 响应整形

这里不应该吸收领域抓取策略或数据库治理规则。`api/runtime.py` 只作为组合根，具体 HTTP-facing service adapter 按领域拆在 `runtime_search.py`、`runtime_scripts.py`、`runtime_review.py`、`runtime_site_ai.py`；site-ai review payload 组装放在 `review_dossier.py`，避免 adapter 继续膨胀。

### `src/webarchiver/cli/`

CLI 边界，只承载 parser、输出脱敏、gate/smoke 与通知 webhook 配置检查等命令行适配；`main.py` 保留为薄 dispatcher，不再继续吸收命令实现。

- `parser.py` — argparse 命令结构
- `gate.py` — productization gate、AI provider smoke、secret key 生成
- `background.py` — background maintenance daemon CLI adapter
- `output.py` — JSON 输出脱敏和 session close/commit/rollback helpers
- `notifications.py` — webhook readiness/profile helpers
- `operator_commands.py` — productization gate、storage audit 等 operator 命令实现
- `workflow_commands.py` — `run-topic` 等三阶段工作流命令实现

### `src/webarchiver/db/`

数据库边界，负责 ORM metadata、枚举、session、schema status 和 seed/bootstrap：

- `model_base.py` — 唯一 SQLAlchemy `Base` / `TrialAwareSession` 和共享 mixin
- `models.py` — ORM 聚合入口，确保所有领域模型一次性注册进 `Base.metadata`
- `model_codes.py` — codebook、crawler script 和 script trial 表
- `model_captures.py` — artifact、GET/POST capture 和 replay URL key index 表
- `model_frontier.py` — URL/domain 与 topic review/scorer 表（frontier 状态列直接在 `urls` 上）
- `model_site_ai.py` — apex、site-ai package/record、proxy/session/credential/handoff 表
- `enums.py`、`codebooks.py`、`session.py`、`schema_status.py`、`bootstrap.py`

这里不承载业务编排；schema reset/drift 检查属于 `schema_status.py`，迁移真相仍由当前 final schema 与 ORM metadata 共同约束。

### `src/webarchiver/route_packages/`

受治理 route package 的通用原语层，负责：

- `manifest.py`：轻量 package manifest 读写与校验
- `trial_staging.py`：trial schema staging 原语
- `lifecycle.py`：package / trial 状态转移规则、生产 review checkpoint 规则

站点 AI 特有的 codec、record view、review dossier、生成策略仍留在 `site_ai/`；新治理规则若能脱离站点 AI 语义，应优先落在这里。

### `src/webarchiver/worker/`

trial 包的 restricted subprocess runtime，负责：

- contract serialization
- timeout
- worker execution
- trial schema binding

### `src/webarchiver/scheduler/`

共享 crawl policy 原语，负责：

- `path_heuristics.py` — frontier path heuristics
- `frontier_strategy.py` — frontier strategy descriptors
- `domain_identity.py` — domain identity helpers
- `url_identity.py` — URL identity helpers

retry / revisit 投影策略位于 `application/frontier_revisit_policy.py`，不在本目录。

平台共享调度属于这里，领域特有抓取策略仍属于 trusted package。

### `src/webarchiver/scoring/`

链接与页面价值评分构件：

- `link_features.py` — 链接特征提取
- `topic_profile.py` — topic profile config model / loader
- `topic_terms.py` — topic term normalization / matching
- `topic_link_scorer.py`、`topic_page_scorer.py` — 链接/页面主题评分
- `topic_scorer_versions.py` — scorer 参数版本
- `scale.py` — 0-100 分数钳制

后续 frontier 增强时，这一目录的评分信号可能扩展为 frontier decision scorer。

### `src/webarchiver/candidate_discovery/`

Topic frontier 的候选发现、过滤、评分和在线学习接入热路径：

- `config.py` — URL filter/admission policy loader，配置落在 `config/url-filter-policy.json`
- `hard_filters.py` — URL normalize、安全硬门（本地地址/凭据/控制字符）与软惩罚标注
- `frontier_gate.py` — domain status（banned/paused）admission
- `rule_scorer.py` — 主题相关分、发现分和惩罚扣分
- `features.py` — hashed sparse feature vector
- `fast_feedback.py` — k=1 加权蓄水池选样 + 进程内 fast lane
- `pending.py` — 进程内 pending training feature cache
- `pipeline.py` — 抽链 → 过滤 → 打分 → 概率准入 → fast-feedback 选样的 admission pipeline，直接写 `urls` 行

这里不维护 source-target link graph；候选 URL 是否进入 frontier 由 admission pipeline 直接决定。

### `src/webarchiver/ai/`

跨主线复用的 LLM / ML 接口和模型边界：

- `cli_runtime.py` — CLI agent 运行环境（fail-closed 的 sandbox provider / DSN / env 管控）
- `prompts.py` — 保留的 production review prompt
- `generated_policy.py` — AI 生成能力策略
- `response_cache.py`、`errors.py` — provider 响应缓存与错误类型
- `online_model.py` — 主线二候选发现使用的 Hashed logistic/FTRL expected-reward model

历史 HTTP provider 栈（`base.py`、`codex_config.py`、`generated_spec.py`、`domain_analysis.py`、`script_generator.py`、`site_structure.py`、`providers/claude.py`）已随 CLI-agent 重构删除；生成一律走 `site_ai/agent_generation.py` 的 CLI agent loop。

这里不写 apex 路由、脚本包物化、trial/staging、数据库注册等主线三生命周期逻辑；这些由 `site_ai` 承接。

### `src/webarchiver/capture/`、`src/webarchiver/parsing/`、`src/webarchiver/storage/`

共享抓取与证据处理构件：

- transport 和 normalize
- HTML / links / metadata / comments 等解析
- local packfile artifact backend
- `storage/shared.py` — script-facing URL/domain upsert and content-addressed artifact storage

这些目录应保持为可复用构件层，而不是新编排层。

### `src/webarchiver/replay/`

Replay 与 Memento/TimeGate 相关的可复用构件层：

- `capture_lookup.py` — capture/resource/artifact lookup 和 fallback TimeMap capture scan
- `dependency_index.py` — capture debug package 的 replay dependency index / rewrite decision helper
- `memento.py` — Memento header、TimeMap entry、CDXJ urlkey/timestamp 语义
- `memento_formats.py` — TimeMap format negotiation、link-format、CDXJ、NDJSON 和 cursor formatting
- `memento_http.py` — TimeMap/TimeGate HTTP payload、媒体类型与游标解析
- `memento_profiles.py` — TimeGate selection、lookup profile 和 temporal coverage profile 组装
- `memento_service.py` — persisted URL key index 与 fallback capture scan 的 TimeMap/TimeGate 编排
- `readiness_profiles.py` — replay readiness profile、rewrite/dependency/memento 摘要
- `render_context.py`、`render_interpretation.py` — render/replay 解释与上下文摘要
- `rewriter.py` — replay HTML/CSS URL rewriting
- `urlkey_index.py` — persisted replay URL key index profile / lookup / timemap entry materialization

HTTP 参数校验和数据库查询留在 `api/routes_replay.py`；可测试、无 FastAPI 依赖的 replay 规则应优先放在这里。

### `src/webarchiver/site_ai/`

主线三的站点级 AI 爬虫生命周期目录：

- `generation_workflow.py` — 分析样本、生成/重写、注册、试跑、写回与 note 记录
- `script_generation.py` — 生成脚本文件与注册 helper
- `service.py`、`policy.py`、`routing.py` — apex 触发和路由，service 只保留轻量编排
- `contracts.py`、`site_packages.py`、`generation_inputs.py`、`generation_payloads.py`、`generation_workflow.py`、`package_governance.py`、`review_governance.py`、`autonomy.py`、`package_paths.py`、`package_lineage.py`、`package_io.py`、`package_materialization.py`、`round_trip_samples.py`、`agent_run_config.py`、`package_promotion.py`、`package_crawlers.py`、`package_migration.py`、`trial_governance.py`、`codec_governance.py`、`codec_governance_meta.py`、`codec_governance_validation.py`、`codec_loader.py`、`codec_source_cache.py`、`historical_acceptance.py`、`execution.py`、`package_runtime.py`、`runtime_assertions.py`、`execution_assertions.py`、`tool_catalog.py`、`tool_queries_support.py`、`tool_queries_apex.py`、`tool_queries_sql.py`、`tool_codec.py`、`tools.py` — apex 包契约、薄 API 汇总、生成输入解析/生成 payload 原语、生成/重写闭环、生成拒绝与 package 级治理、review 与 autonomy 规则、路径/lineage/io/物化/历史样本分配/agent 运行边界/promote/crawler/migration 原语、trial package 查询/运行状态、codec governance 门面、codec meta 推导、codec 合约校验、codec 加载与热路径缓存、历史 record 重放验收、站点 AI 执行编排、渲染入口、运行时断言、执行期 codec/artifact 断言和 MCP 工具面

- `agent_generation.py`、`agent_supervisor.py`、`agent_lease.py`、`agent_run.py`、`agent_targets.py`、`agent_db_role.py`、`agent_codex.py`、`agent_claude.py` — CLI agent 生成闭环：租约/控制信封、supervisor 状态机、仓库外运行边界、受限 DB 角色与 codex/claude 传输
- `mcp_server.py`、`mcp_meta.py` — stdio MCP 服务器与工具元数据（只读证据 + codec 计算工具面）
- `production_review.py`、`records.py`、`review_assets.py`、`governance.py`、`gitops.py`、`kadoa_gate.py`、`discovery.py`、`preflight.py`、`path_safety.py`、`script_identity.py`、`errors.py` — 上线后 finalize 审查、staging record 晋升、审查资产、治理门面、git 快照/对比、历史验收门、生成目标发现、预检、路径安全与脚本编号约束
- `template_tree/` — codec.html 模板引擎（归纳/断言/抽取/渲染/派生）；规格见 `docs/g3-codec-html-template-design.md` 与速查 `docs/template-tree-codec-contract-reference.md`

`site_ai` 可以调用 `src/webarchiver/ai/` 的 LLM/ML 接口，但 `ai` 不应反向依赖 `site_ai`。

### `src/webarchiver/search/`、`src/webarchiver/extract/`

更高层的产品能力目录：

- search（metadata-only：只查 URL、状态和 capture 元数据，不维护内容正文索引表或重建 worker）
- extract / validate / rollback
- `extract/readable_text.py` — archive/search fallback readable text extraction, readability signal, useful-text signature and template-noise metadata

它们是特性包，不应演化成第二套编排层。

### `src/webarchiver/routes/`

历史 DB-backed route 方向已经退休；`src/webarchiver/routes/` 包已删除。不要在这里重新引入 `script_routes` 仓储、缓存或导出逻辑。

### `src/webarchiver/auth/`

认证包已删除，不再保留空包边界。历史认证辅助模块已经删除：

- `password_auth.py`
- `permissions.py`
- `tokens.py`

当前项目已决策移除多用户、多工作区和令牌模型；不要在这里重新扩展旧身份体系。

### `src/webarchiver/ingest/`

浏览器扩展 ingest 尚未落地，空包边界已删除。当前浏览器扩展只承载 human handoff；不要把它描述为完整单页采集/离线队列 ingest。

- `extension_ingest.py` 仍未实现

### `src/webarchiver/script_runtime/`

动态脚本运行契约的源代码边界：

- `loader.py` — script root resolution and Python module loading
- `context.py` — `ScriptContext` platform helper surface exposed to trusted scripts
- `helpers.py` — script trial metadata, review, DDL gate and codebook helpers
- `templates.py` — generated script template rendering/writing
- `capabilities.py` — runtime capability vocabulary and browser escalation policy for generated/trusted script execution

动态脚本文件本身仍位于仓库根部 `scripts/`，不要把 domain/generated package 代码回迁到 `src/`。

### `src/webarchiver/web/`

轻量 Web 静态资源目录，包含模板和 CSS/JS，用于根路由的简单 HTML 页面。不是当前架构的核心边界。

### 根级 `src/webarchiver/*.py`

根级模块里仍存在几类内容：

- 仍然合理的公共模块，例如 `settings.py`、`paths.py`

新代码应尽量避免继续扩大这一层。`application/` 已经是规范编排边界；根级 orchestration facade 已删除，剩余根级模块必须有明确领域职责。调度预算 helper 与 domain identity 位于 `src/webarchiver/scheduler/`，render context / interpretation 位于 `src/webarchiver/replay/`，script loader/context/helper/template/capability policy 位于 `src/webarchiver/script_runtime/`，readiness snapshot 位于 `src/webarchiver/application/`，都不是根级模块。

### `scripts/`

动态脚本运行目录。当前子目录包括：

- `scripts/domain/`：基线和手写脚本
- `scripts/generated/`：AI 生成脚本的本机输出目录（仓库只保留 `__init__.py`，生成的 `.py` 不入库）
- `scripts/system/`：脚本共享基类和契约
- `scripts/site_packages/<script_id>/`：本机生成/创建的受治理 route package 目录，包含轻量 `manifest.json` 与 `router.py`；仓库不再提交示例 package

动态加载脚本应继续留在这里，而不是回迁到 `src/`。

### `tests/unit/`

这里不仅有实现测试，也有大量文档、边界和架构契约测试。修改文档时，应该同步更新这些测试，让它们验证稳定事实，而不是写死旧文案。

## 规范入口

### CLI 入口

- `src/webarchiver/main.py`
- `src/webarchiver/cli/parser.py`
- `src/webarchiver/cli/gate.py`
- `src/webarchiver/cli/background.py`
- `src/webarchiver/cli/output.py`
- `src/webarchiver/cli/notifications.py`

### HTTP 启动与 API 组合

- `src/webarchiver/api/app.py`
- `src/webarchiver/api/runtime.py`
- `src/webarchiver/api/deps.py`

### 推荐的编排入口

- `src/webarchiver/application/archive_service.py`
- `src/webarchiver/application/script_execution.py`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/application/frontier_runtime_queue.py`
- `src/webarchiver/application/frontier_run_state.py`
- `src/webarchiver/site_ai/generation_workflow.py`
- `src/webarchiver/site_ai/script_generation.py`
- `src/webarchiver/application/storage_lifecycle.py`

### route package 治理入口

- `src/webarchiver/route_packages/manifest.py`
- `src/webarchiver/route_packages/trial_staging.py`
- `src/webarchiver/route_packages/lifecycle.py`

通用治理只保留已经落地的 manifest、trial staging 与 lifecycle 原语；站点 AI 审核、codec、record view 和 agent 生成仍以 `site_ai/` 为入口。

### worker 与信任边界入口

- `src/webarchiver/worker/service.py`
- `src/webarchiver/worker/runtime.py`
- `src/webarchiver/worker/contracts.py`

### 动态脚本契约入口

- `src/webarchiver/script_runtime/loader.py`
- `src/webarchiver/script_runtime/context.py`
- `src/webarchiver/script_runtime/helpers.py`
- `src/webarchiver/script_runtime/templates.py`
- `src/webarchiver/script_runtime/capabilities.py`
- `scripts/system/script_contract.py`
- `scripts/system/baseline_script_base.py`
- `scripts/system/post_script_base.py`

## 当前结构短板

### 1. 根级模块边界需持续守住

根级 `src/webarchiver/*.py` 已收敛到 `settings.py`、`paths.py`、`http_content_type.py`、`request_replay.py`、`main.py`；这不再是债务，但新代码不应重新扩大该层，`application/` 是规范编排边界。

### 2. 路由真相已收敛，防止旧路径回流

DB-backed `script_routes`、顶层 router map 与 `/api/router` 均已删除；新路由投资只放在 route package 控制面（apex `route_script_id` + 默认包 `0`）。兼容层不再保留。

### 3. API “存在文件”与“已挂载”仍需明确区分

例如：

- 旧 `routes_workspaces.py` 已删除，bootstrap 后续应走 CLI 或独立 API
- `routes_extractors.py` stub 已删除，`/api/extractors` 不再挂载
- `routes_sites.py`、`routes_sessions.py` 以及持久 crawl job API 空占位面已删除

因此文档和实现计划都必须以 `api/app.py` 的 mounted surface 为准。

### 4. 动态脚本契约仍然偏软

route package 目录已有轻量 `manifest.json` 元数据契约，用于声明 `router.py` entrypoint 与 `route_url` capability。它还不是完整 reviewed route-rule 对象，常规 crawler script 的 hook 契约也仍然主要依赖名称约定。任何新 hook 或新能力都应同步更新文档、模板、runtime helper 和测试。

## 非协商约束

以下约束由既有实现计划沉淀而来，后续实现前必须遵守：

### 文档优先级

- 顶层主文档描述目标态和架构契约
- `docs/current-state-and-architecture-debt.md` 描述现实偏差
- 代码与主文档冲突时，默认记为实现债务

### 编排边界

- 新服务编排优先走 `src/webarchiver/application/`
- API 层通过 `src/webarchiver/api/runtime.py` 共享组装
- 不再新增新的根级 orchestration 模块

### 治理边界

- route package review / trial / activate / rollback 继续集中在 `route_packages/`
- trial isolation 继续以 worker + restricted DB role 为主线
- 不把 trial 包直接纳入 trusted 主进程路径

### 脚本边界

- 动态脚本继续留在 `scripts/`
- 脚本运行契约经 `ScriptContext`、script base class、runtime helper 暴露
- 新能力不能只改运行时，不改文档与模板

## 未来清理规则

新增或移动代码时，优先遵守这些规则：

1. 新编排逻辑优先放 `application/`
2. API 只做 HTTP 边界，不吸收抓取策略
3. 路由包治理优先放 `route_packages/`
4. 路径默认值优先放 `webarchiver.paths`
5. 动态脚本继续放 `scripts/`
6. 兼容别名必须收窄并在文档中说明
7. 文档必须区分目标态、当前实现和过渡债务

## 推荐阅读路径

对新贡献者，最短有效路径是：

1. `README.md`
2. `docs/requirements-and-framework.md`
3. `docs/architecture.md`
4. 本文
5. `docs/current-state-and-architecture-debt.md`
6. `src/webarchiver/api/app.py`
7. `src/webarchiver/application/`
8. `src/webarchiver/route_packages/`
9. `src/webarchiver/worker/`
10. `scripts/`
