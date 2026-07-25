# 当前状态与架构债务

本文记录当前已提交代码中的结构现实，避免把目标态或未提交工作树改动误读成已经落地的实现。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 用债务清单约束后续实现，不保留兼容壳 | 根级 orchestration facade、旧 extractor/router API、空包边界和多余 re-export 已删除 | 仍需继续审计新增代码是否重新引入旧入口 |
| 所有偏差都有明确收敛顺序 | 文中按目标结构、当前实现、偏差、影响、建议顺序记录 | 状态机图、失败转移表和相应测试已补齐；后续继续收敛剩余结构债务 |
| 产品化 blocker 区分代码缺口和本机环境缺口 | schema drift 已被 gate 检查；剩余 gate blocker 主要是环境 secret | live smoke 和本机端到端 smoke 已分离为 opt-in integration tests |

## 如何阅读本文

每个条目都按以下结构描述：

- 目标结构
- 当前实现
- 偏差说明
- 对后续实现的影响
- 建议收敛顺序

## 1. `application/` 已是规范编排边界，根级 orchestration facade 已删除

### 目标结构

新的编排代码应集中在：

- `src/webarchiver/application/archive_service.py`
- `src/webarchiver/application/script_execution.py`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/site_ai/generation_workflow.py`
- `src/webarchiver/site_ai/script_generation.py`

根级同名 orchestration facade 不再保留；新增编排代码直接进入 `application/` 或具体领域模块。

### 当前实现

- `src/webarchiver/service.py`、`src/webarchiver/frontier_runner.py`、`src/webarchiver/generated_workflow.py`、`src/webarchiver/script_service.py`、`src/webarchiver/script_generation.py` 已删除
- `src/webarchiver/ai/` 是跨主线 LLM / ML 接口边界；主线三生命周期实现集中在 `src/webarchiver/site_ai/`
- `src/webarchiver/ai/extractor_generator.py` 和 `webarchiver.ai.script_generator.generate_extractor` 旧 Python alias 已删除；CLI `generate-extractor` 作为用户命令名保留
- `src/webarchiver/application/__init__.py` 不再懒加载 re-export 编排类；内部代码直接从具体 `application.*` 模块导入
- 仓库内部主要行为测试已迁到 `src/webarchiver/application/` 入口，根级模块不再作为默认实现入口
- `src/webarchiver/api/runtime.py` 是 API route 共享 service 组装点，生成脚本 workflow 与 API runtime 的 `archive_service` 共用同一个实例

### 偏差说明

根级支持模块已收敛到配置和 CLI 入口。script-facing storage helper 已迁入 `storage/shared.py`，readiness snapshot 已迁入 `application/readiness.py`。调度短期控制不再作为根级 helper 或持久表存在。

### 对后续实现的影响

- 后续新增代码仍需要边界测试防止重新把编排逻辑放回根级
- 不再为旧 Python import alias 或包级 re-export 添加测试或兼容 wrapper

### 建议收敛顺序

1. 新代码只走具体 `application.*` 模块或明确领域模块；主线三新增代码进入 `site_ai`
2. 删除继续只做转发的 Python alias / wrapper
3. 新增行为测试默认导入具体实现模块，例如 `webarchiver.application.frontier`

## 2. API 文件存在不等于 API 已挂载

### 目标结构

对外可用 API 必须以 `src/webarchiver/api/app.py` 的 mounted surface 为准。

### 当前实现

- `src/webarchiver/api/app.py` 仍然挂载多个 API 面，但旧 `/api/extractors` 占位入口已经删除
- `routes_workspaces.py` 在当前已提交树中不存在
- `routes_extractors.py` 已删除，`/api/extractors` 不再挂载
- `routes_router.py` 已删除，`/api/router` 不再挂载；路由治理统一走 route package API

### 偏差说明

如果只靠目录扫描，很容易把“有文件”误读成“接口已经上线”，也容易把历史文档里的旧接口误读成当前事实。

### 对后续实现的影响

- 文档会高估或低估产品面
- operator quickstart 可能给出错误入口
- 前端或集成方可能对接占位能力

### 建议收敛顺序

1. 文档一律以 `api/app.py` 为准
2. 测试验证 mounted 与 unmounted 差异
3. 对保留的轻量面继续补真实能力；对已删除入口避免重新引入兼容 stub

## 3. governed route package 与 `script_id=0` 默认包

### 目标结构

默认主路径应为：

- registry-backed route package selection
- trial package governance
- worker-based isolated trial execution

### 当前实现

- `src/webarchiver/route_packages/` 和 `src/webarchiver/worker/` 已经形成治理主线
- route package 目录已有轻量 `manifest.json` 元数据契约，声明 `router.py` entrypoint 与 `route_url` capability
- 可执行默认包 `scripts/site_packages/0/` 由 bootstrap 在本机物化并注册（`db/bootstrap.py`），不随仓库提交；其他数值 package 由生成/治理流程创建，测试按需创建临时 fixture
- 没有专用 governed selection 的 URL 执行有效默认包 `site_packages/0/router.py → 0.py`
- 历史 `src/webarchiver/routes/` DB-backed route runtime 已删除
- 历史 `script_routes` 表已通过迁移删除
- 顶层 `scripts/router.py`、`src/webarchiver/router_admin.py` 和 `/api/router` 已删除
- script-facing storage helper 已迁入 `src/webarchiver/storage/shared.py`，不再作为根级历史模块存在

### 偏差说明

当前仓库保留两类路由观念：

- route package 选择
- `route_script_id=0` 的可执行默认包

### 对后续实现的影响

- 路由真相已经收敛为同一套数值 `script_id` package 模型，`0` 是默认值
- 后续文档、实现和测试不应重新引入 DB-backed `script_routes`

### 建议收敛顺序

1. 明确 route package 是治理主路径
2. 继续防止顶层 router map / `/api/router` 回流
3. 不再以 `script_routes` 作为未来默认路由真相

## 4. 历史模块已经清理一批，仍需继续分类

### 目标结构

根级历史模块和旧身份、持久化、脚本桥接代码应被明确分类：保留、兼容、迁移或删除。

### 当前实现

这些旧入口已在当前已提交树中删除：

- `src/webarchiver/auth/password_auth.py`
- `src/webarchiver/auth/permissions.py`
- `src/webarchiver/auth/tokens.py`
- `src/webarchiver/config.py`
- `src/webarchiver/persistence.py`
- `src/webarchiver/script_persistence.py`
- `scripts/system/shared_storage.py`
- `src/webarchiver/scripts_bridge.py`

原根级 `src/webarchiver/shared_storage.py` 已迁入 `src/webarchiver/storage/shared.py`，不再作为根级历史或过渡模块存在。

### 偏差说明

删除旧身份、配置、持久化入口、根级 orchestration facade 和 `script_routes` runtime 后，剩余债务已经转为“哪些根级领域模块仍应迁入更清晰边界，以及轻量 route package manifest 是否需要升级为 reviewed route-rule artifact”。

### 对后续实现的影响

- 文档不能再指向已删除的兼容入口
- 后续清理应聚焦仍存在的根级领域模块，以及轻量 manifest 是否需要升级为更完整的 reviewed artifact

### 建议收敛顺序

1. 每次删除历史模块时，同步提交实现删除、导入修复和文档更新
2. 文档测试关注当前入口和仍存在的债务；已删除模块不再为每个历史文件保留一条 tombstone 测试
3. 不再新增兼容 facade；确需保留的根级模块必须有明确领域职责

## 5. 当前最值得记住的三条事实

- `application/` 是仓库内部默认编排入口。
- 根级 orchestration facade 已删除；旧 Python import alias 不再作为兼容目标。
- 当前 API 现实以 `src/webarchiver/api/app.py` 为准。

## 6. Frontier 执行已收敛到 get_urls + 轮转扫描 + 线程池

### 目标结构

Frontier 调度按发现序轮转扫描 `get_urls`(sweep):补批查询在 `id > scan_id` 读到期行(`last_attempted_at` 为 NULL 或早于本轮 `sweep_started_at`),把可执行项(fast-feedback lane 优先)放进进程内队列。互斥不落盘,由"单爬取进程 + 进程内锁"承担,没有 `state` 状态机、没有 claim 租约。执行结果作为事实攒批回写 `get_urls` 行(`last_attempted_at`/`last_error_kind`/抓取摘要/content signature),并与持久化 `cursor`(连续完成水位)在同一事务推进;执行历史只有 capture 行和日志。轮次切换有屏障:排空队列 + 刷库后才翻转 `sweep_started_at` 开新轮。

### 当前实现

- `SweepFrontier`(`application/sweep_frontier.py`)维护内存 `scan_id` 前沿与单行 `sweep_state`(`cursor` 完成水位 + `sweep_started_at` + `round_number`);`FrontierRunner.run_next()` 先消费 fast lane(`_fast_lane_item` 对同一 `get_urls` 行与 apex 状态门重新校验),再弹 sweep 下一项
- `urls` 单表已拆为 `get_urls` / `post_urls`(`db/model_frontier.py`);`get_urls` 带 score/topic_score/uncertainty/suppression_reason 与 attempt/success 时间戳,无 state、claim 或页面内容签名列;所有 id 列为 BIGINT
- `CrawlPool` 本身是单进程 + 线程池(`application/crawl_pool.py`):选取在协调线程串行进行,执行 fan-out 到 worker(各持独立 Session);被动 capture 按 apex id 使用进程内多 fixed-window LRU。policy 是一组 `(duration_seconds, capacity)` windows；document/未知意图 cost=10，已知非 document cost=1。实际 routed script 的 transport 前 reserve 是权威判断，协调器不做全局 policy peek；拒绝 URL 回进程内 FIFO 队尾，同一 admission cycle 每 URL 最多派发一次，等待全部在飞结果后只有整圈全拒才等最早 retry。淘汰/重启/新 plan 子进程会重置状态，主动 gateway 仅在脚本显式调用时消费
- `topic_frontier_states` / `frontier_attempts` / `topic_scorer_versions` 表与 `TopicLearningService`、`topic_scorer_training.py`、`frontier_projection_service.py`、`frontier_revisit_policy.py`、`RuntimeFrontierQueue` 均已删除;topic review / active-learning 直接读 `get_urls` 列与 topic labels(`application/topic_review.py`、`topic_active_learning.py`)
- scorer 版本机制删除:规则打分权重/阈值回归代码常量,FTRL 权重持久化为单个 WAFT 文件,没有 scorer-version 元数据表或盖章查询;`/api/topic-review/scorer-versions*` 路由已下线
- POST fire-once:`retry_safe`/`idempotency_key`/`pending_human` 状态、`claim_url`、`park_expired_unsafe_post_claims`、人工兜底 dashboard/API 与 `request_method_codes` 码表均已删除
- robots/sitemaps/rate_limits 旧模块已删除；当前真实礼貌层是 `capture/politeness.py` 的进程内 per-apex fixed-window LRU，安全边界仍由 URL 硬门与 apex 状态门承担
- 在线学习:每页至多 1 条 fast-feedback URL 的特征短暂驻留进程内 pending cache,抓回 HTML 后按页面主题分训练 FTRL,权重持久化为单个 WAFT 文件
- Wayback-like 主线保留 capture list/execute/get/manifest/dependency-index/render 和 payload reuse candidate;用户已明确不要 WARC/WACZ 导出,因此不提供 export.warc、export.wacz 或 WACZ integrity route
- 历史超配控制面已成批删除且不应回流:preservation event log、search/AI notification lifecycle、站点级 AI crawler registry / payload store / LSH 相似度 / selector patch 控制面、schedule worker / planner / recorder、AI billing reconciliation、benchmark dataset 表族(`generated_script_benchmark_datasets` 等)。已删除表名只作为 schema/test 词汇出现,runtime 不返回其兼容契约;AI 生成后的持久事实只使用 script registration、script trials、captures、route packages 和 artifacts
- selector drift 的真实修复闭环走 production_review:包累计 10 次成功试跑触发 finalize 审查(`PRODUCTION_FINALIZE_THRESHOLD`),决策为 continue / freeze_and_rewrite / request_human_review / update_notes,由此驱动冻结重写;不会维护站点 crawler 侧 standalone selector patch 控制面
- AI crawler 评估保留 inline `benchmark_cases`,用于字段级 expected values 和 useful-content quality;生成入口(CLI agent loop)把生成与评估证据作为即时结果返回,不再有 run service、run route、run dataclass 或 fake persistence
- 当前 artifact storage 运行面保留 `audit_artifact_storage()`、`build_artifact_storage_health()` 和 `cleanup_orphan_artifacts()`；local-pack 的数据库元数据、物理 pack 与 live byte ranges 一致性由 inventory/health 联合检查，cleanup 只报告候选并 fail-closed，不提供不可工作的 duplicate-object repair 命令
- 用户已明确要求不追求旧数据兼容,过往数据可以删除;`webarchiver.db.models` 不再 re-export 已删除表旧类名,`webarchiver.db.compat` 等兼容模块已删除

### 偏差说明

旧表名(`urls`/`topic_frontier_states`/`frontier_attempts`/`topic_scorer_versions`/`request_method_codes`)与旧调度概念(state 状态机、claim 租约、runtime projection、runtime-frontier-queue 投影)不应继续出现在当前 code、tests 或 active docs 中;runtime source 不应返回已删除 schema 的兼容契约。

### 对后续实现的影响

- 新运行证据不要写回临时协调表;run-next 的选择证据是即时响应数据,持久事实是更新后的 `get_urls` 行与 capture 行,以及 `sweep_state` 水位
- 新迁移不要重新创建 frontier 执行控制表,也不要重新引入 url state / claim 列
- capacity plan / distribution plan 文档不要把 transient coordination 当成 durable hot table
- 后续清理必须避免新增已删除 schema 的 runtime response

### 建议收敛顺序

1. 新代码只使用进程内 sweep 队列 + fast lane;选择/执行证据是即时响应数据与 capture 行,不新增审计表
2. 把旧执行控制面测试迁到当前 sweep 与 route surface
3. 继续保持 frontier 公共面小而直接
