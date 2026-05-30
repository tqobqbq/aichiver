# 当前状态与架构债务

本文记录当前已提交代码中的结构现实，避免把目标态或未提交工作树改动误读成已经落地的实现。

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
- `src/webarchiver/application/generated_workflow.py`
- `src/webarchiver/application/script_generation.py`

根级同名 orchestration facade 不再保留；新增编排代码直接进入 `application/` 或具体领域模块。

### 当前实现

- `src/webarchiver/service.py`、`src/webarchiver/frontier_runner.py`、`src/webarchiver/generated_workflow.py`、`src/webarchiver/script_service.py`、`src/webarchiver/script_generation.py` 已删除
- `src/webarchiver/ai/extractor_generator.py` 和 `webarchiver.ai.script_generator.generate_extractor` 旧 Python alias 已删除；CLI `generate-extractor` 作为用户命令名保留
- `src/webarchiver/application/__init__.py` 不再懒加载 re-export 编排类；内部代码直接从具体 `application.*` 模块导入
- 仓库内部主要行为测试已迁到 `src/webarchiver/application/` 入口，根级模块不再作为默认实现入口
- `src/webarchiver/api/runtime.py` 是 API route 共享 service 组装点，生成脚本 workflow 与 API runtime 的 `archive_service` 共用同一个实例

### 偏差说明

根级支持模块已收敛到配置和 CLI 入口。域名预算 / cooldown helper 已迁入 `scheduler/domain_budget.py`，script-facing storage helper 已迁入 `storage/shared.py`，readiness snapshot 已迁入 `application/readiness.py`。

### 对后续实现的影响

- 后续新增代码仍需要边界测试防止重新把编排逻辑放回根级
- 不再为旧 Python import alias 或包级 re-export 添加测试或兼容 wrapper

### 建议收敛顺序

1. 新代码只走具体 `application.*` 模块或明确领域模块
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

## 3. governed route package 主路径与 baseline 默认路径并存

### 目标结构

默认主路径应为：

- registry-backed route package selection
- trial package governance
- worker-based isolated trial execution

### 当前实现

- `src/webarchiver/route_packages/` 和 `src/webarchiver/worker/` 已经形成治理主线
- route package 目录已有轻量 `manifest.json` 元数据契约，声明 `router.py` entrypoint 与 `route_url` capability
- 仓库不再提交示例 `scripts/<folder_id>/` package；测试按需创建临时 route package fixture，本机运行时由生成/治理流程创建 package 目录
- 没有 governed selection 的 URL 直接使用已注册的 `domain/requests_baseline.py`
- 历史 `src/webarchiver/routes/` DB-backed route runtime 已删除
- 历史 `script_routes` 表已通过迁移删除
- 顶层 `scripts/router.py`、`src/webarchiver/router_admin.py` 和 `/api/router` 已删除
- script-facing storage helper 已迁入 `src/webarchiver/storage/shared.py`，不再作为根级历史模块存在

### 偏差说明

当前仓库保留两类路由观念：

- route package 选择
- 无治理选择时的注册 requests baseline 默认执行

### 对后续实现的影响

- 路由真相已经从三套收敛为两套：治理主路径与 baseline 默认路径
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

## 6. Frontier 执行证据已收敛到 attempts，旧表名只作为已删除表名

### 目标结构

Frontier 调度运行证据优先落在 `frontier_attempts`、`frontier_result_commits`、`frontier_worker_leases` 和 `frontier_ready_queue`。不恢复旧的 `frontier_decision_audits`、`frontier_leases`、frontier 冷导出 manifest 表和通知表。

### 当前实现

- `FrontierAttempt.result_json.frontier_decision_audit` 保存 bounded candidate snapshot、selected decision、logged feedback metadata 和 counts
- `TopicLearningService` 的 ranking / reward / candidate action profiles 从上述嵌入审计读取真实运行证据；不再查询旧 `FrontierDecisionAudit` 行或 fake-session 兼容行
- `routes_frontier.attempt-decision-evidence` 直接读取 `frontier_attempts.result_json.frontier_decision_audit`；`routes_frontier.ready-queue/claim-markers` 直接从 claimed `frontier_ready_queue.row_key_json.claim` 派生 claim marker 视图
- readiness 的 stale claimed lease count 已改为从 `frontier_ready_queue.row_key_json.claim.claim_expires_at` 的 bounded claimed-row sample 推导，不再查询旧 `FrontierLease` 行或 fake-session 兼容行
- `application/frontier_records.py` 已删除；`FrontierDecisionAudit`、`FrontierLease`、`FrontierAttemptColdExportManifest` 和 frontier notification 旧 fake-row 形状都不再保留
- frontier attempt cold-export / hot-row-delete / full-fidelity restore 的 public API、`FrontierRunner` 方法和 background maintenance ticks 已删除；旧 `frontier_attempt_cold_export_manifests` 名字只作为已删除表名出现在 schema/test 词汇和历史文档里，不再有运行时 helper 或 stub 控制面
- frontier ready-queue lag / worker-lease liveness notification helpers 对所有 session 都不再查询或写入旧通知队列表；当前 public surface 只保留调度需要的 ready-queue / worker-lease lifecycle 与 bounded profile 计算，不再暴露 lag/liveness Prometheus metrics、alert rules、runbook、webhook 或 notification queue lifecycle
- capture preservation-event-log public API 和 helper 已删除；旧 `preservation_event_log` 只作为已删除表名出现在 schema/test 词汇和历史文档中。Wayback-like 主线保留 capture list/execute/get/manifest/dependency-index/render 和 payload reuse candidate。用户已明确不要 WARC/WACZ 导出，因此不提供 export.warc、export.wacz 或 WACZ integrity route。
- search index alert notification、search worker fleet recommendation / target 和 generated site crawler payload-quality notification 的旧 durable queue / ledger 控制面已删除；旧 `search_index_alert_notifications`、`search_index_worker_fleet_recommendations`、`search_index_worker_fleet_targets`、`generated_site_crawler_payload_quality_alert_notifications` 只作为已删除 schema/test 词汇和历史记录保留。
- generated site crawler LSH / similarity verification 控制面已删除；旧 `generated_site_crawler_payload_lsh_bands`、`generated_site_crawler_payload_similarity_verifications` 只作为已删除 schema/test 词汇和历史记录保留。payload writer 仍保存 compact content-signature evidence，但 storage contract 不再保留 `minhash_lsh_index_enabled`、`similarity_storage_skip_enabled` 或 `cross_crawler_similarity_storage_skip_enabled` 旧策略字段。保留 exact signature skip、可选跨 crawler exact signature skip 和字段 digest gate。
- generated site crawler 的旧 selector repair / patch durable control surface 已删除：不再有 repair-request、candidate-trial、approval、proposal、materialization、patch artifact、promotion 或 rollback endpoints/service methods。site crawler 只保留 registry、schedule request/worker/cursor 与 `record_useful_payload` 直写路径。
- selector drift 的真实 AI 修复闭环保留在 generated workflow：`max_evaluation_repair_cycles` 调用 `build_evaluation_repair_feedback`，用 compact trial/evaluation evidence 驱动重新生成；不会维护站点 crawler 侧 standalone selector patch ledger。
- generated crawler automation request 已收敛为 schedule-only lifecycle queue：`POST /site-crawlers/schedule-requests` 写入，`GET /automation-requests` 与 claim/heartbeat/renew/complete/reclaim/retry/requeue 继续服务 schedule worker；通用 schedule/sensor/repair planner、recorder、deployment profile 和 `POST /automation-requests` 已删除。
- generated AI quota / budget / provider price / billing reconciliation 控制面已删除：`POST /api/generated-scripts` 不再读取 `WEBARCHIVER_AI_TOKEN_QUOTA_*` / `WEBARCHIVER_AI_BUDGET_APPROVAL_*` 环境 gate，workflow 不再记录 removed quota ledger，`GeneratedScriptRunService` 也不再暴露 quota / budget enforcement helper。旧 `generated_ai_call_quota_ledgers`、`generated_ai_budget_approvals`、`generated_ai_provider_price_versions`、`generated_ai_provider_billing_reconciliations` 只作为已删除 schema/test 词汇和历史记录保留。
- generated script benchmark dataset helpers / service / `benchmark_dataset_id` 控制面已删除；旧 `generated_script_benchmark_datasets`、`generated_script_benchmark_urls` 只作为已删除 schema/test 词汇保留。AI crawler 评估保留 inline `benchmark_cases`，用于字段级 expected values、useful-content quality 和 evaluation repair feedback。
- generated script run benchmark / prompt 子表 fake-row 路径已删除；`record_generated_script_run()` 只构造 `GeneratedScriptRun` 内存摘要，benchmark evidence 从 `evaluation_json.trial_results` 派生，prompt evidence 从 profile / generation / evaluation / registration / sample summary JSON 派生，旧 `GeneratedScriptRunBenchmark` / `GeneratedScriptRunPrompt` 类名和 removed-record 模块都不再保留。
- generated learning sample label、learning snapshot export 和 artifact storage 的旧 ledger / queue 控制面已删除；旧 `generated_learning_sample_labels`、`generated_learning_snapshot_manifests`、`generated_learning_snapshot_export_work_items`、`generated_learning_snapshot_export_results`、`artifact_storage_deletion_approvals`、`artifact_storage_price_versions`、`artifact_storage_billing_reconciliations`、`artifact_storage_invoice_line_summaries`、`artifact_storage_cost_allocations`、`artifact_storage_cost_allocation_rules`、`artifact_storage_fixity_results`、`artifact_storage_fixity_work_items`、`artifact_storage_inventory_manifest_runs` 只作为已删除 schema/test 词汇和历史记录保留。当前 artifact storage 运行面保留 `audit_artifact_storage()`、`cleanup_orphan_artifacts()` 和 `repair_missing_artifact_storage_references()`。
- 用户已明确要求不追求旧数据兼容，过往数据可以删除；`webarchiver.db.models` 已不再 re-export 已删除表旧类名，`webarchiver.db.compat`、`application.removed_table_records`、`application.removed_records_base`、`application.generated_run_records`、`application.generated_site_crawler_records` 和 `application.storage_lifecycle_records` 都已删除。

### 偏差说明

旧表名仍出现在 schema/test 断言和历史日志中，用来防止已删除表被重新引入；runtime source 不应继续返回 removed-ledger / removed-queue 契约。

### 对后续实现的影响

- 新运行证据不要写回旧表；需要审计时读取 `frontier_attempts.result_json.frontier_decision_audit`
- 新迁移不要重新创建 `frontier_decision_audits` 或 `frontier_leases`
- capacity plan / distribution plan 文档不要再把 `frontier_leases` 列为 hot table；`claim_marker_id` 是 attempts / ready queue / result commit 的当前 claim marker identity
- 后续清理必须避免新增旧表名 runtime response；需要历史说明时写入日志文档，不写回 API 或 service payload

### 建议收敛顺序

1. 新代码只使用 attempts 嵌入审计和 result commit ledger
2. 把旧类名测试迁到 `FrontierAttempt.result_json.frontier_decision_audit`
3. 继续清理 frontier 内部残留的旧 lease 命名方法，把公共面保持在 ready-queue claim marker 语义上
