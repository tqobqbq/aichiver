# 当前状态与架构债务

本文记录当前已提交代码中的结构现实，避免把目标态或未提交工作树改动误读成已经落地的实现。

## 如何阅读本文

每个条目都按以下结构描述：

- 目标结构
- 当前实现
- 偏差说明
- 对后续实现的影响
- 建议收敛顺序

## 1. `application/` 已是规范边界，但根级兼容层仍然存在

### 目标结构

新的编排代码应集中在：

- `src/webarchiver/application/archive_service.py`
- `src/webarchiver/application/script_execution.py`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/application/generated_workflow.py`
- `src/webarchiver/application/script_generation.py`

根级同名模块应只保留导入兼容责任。

### 当前实现

- `src/webarchiver/service.py`、`src/webarchiver/frontier_runner.py`、`src/webarchiver/generated_workflow.py`、`src/webarchiver/script_service.py` 仍然作为兼容入口存在
- `src/webarchiver/script_generation.py` 仍然作为兼容入口存在，实际实现已迁到 `src/webarchiver/application/script_generation.py`
- 仓库内部主要行为测试已迁到 `src/webarchiver/application/` 入口，根级模块不再作为默认实现入口
- `src/webarchiver/api/runtime.py` 是 API route 共享 service 组装点，生成脚本 workflow 与 API runtime 的 `archive_service` 共用同一个实例

### 偏差说明

文档已经把 `application/` 作为主边界，但外部调用方仍可能通过旧根级导入路径使用这些服务。

### 对后续实现的影响

- 外部调用方仍可能继续使用旧导入路径
- 后续新增代码仍需要边界测试防止重新把编排逻辑放回根级

### 建议收敛顺序

1. 新代码只走 `application/`
2. 根级模块继续保持 thin compatibility facade
3. 新增行为测试默认导入 `webarchiver.application.*`

## 2. API 文件存在不等于 API 已挂载

### 目标结构

对外可用 API 必须以 `src/webarchiver/api/app.py` 的 mounted surface 为准。

### 当前实现

- `src/webarchiver/api/app.py` 仍然挂载多个过渡 API 面，但旧 `/api/extractors` 占位入口已经删除
- `routes_workspaces.py` 在当前已提交树中不存在
- `routes_extractors.py` 已删除，`/api/extractors` 不再挂载
- `routes_router.py` 只保留 router map 读取与 preview；旧 register 行为已移除，不能把历史文档误读成推荐路径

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

## 3. governed route package 主路径与旧 router 回退路径并存

### 目标结构

默认主路径应为：

- registry-backed route package selection
- trial package governance
- worker-based isolated trial execution

### 当前实现

- `src/webarchiver/route_packages/` 和 `src/webarchiver/worker/` 已经形成治理主线
- route package 目录已有轻量 `manifest.json` 元数据契约，声明 `router.py` entrypoint 与 `route_url` capability
- `scripts/router.py` 仍然作为外部 Python router 回退路径存在
- 历史 `src/webarchiver/routes/` DB-backed route runtime 已删除
- 历史 `script_routes` 表已通过迁移删除
- `router_admin.py`、`script_generation.py` 等根级历史模块仍存在，属于兼容或过渡面，不是新编排实现入口

### 偏差说明

当前仓库保留两类路由观念：

- route package 选择
- 外部 Python router 文件

### 对后续实现的影响

- 路由真相已经从三套收敛为两套：治理主路径与兼容回退路径
- 后续文档、实现和测试不应重新引入 DB-backed `script_routes`

### 建议收敛顺序

1. 明确 route package 是治理主路径
2. 把 `scripts/router.py` 讲清楚为兼容回退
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

仍然存在的根级兼容或过渡模块包括：

- `src/webarchiver/service.py`
- `src/webarchiver/frontier_runner.py`
- `src/webarchiver/generated_workflow.py`
- `src/webarchiver/script_service.py`
- `src/webarchiver/script_generation.py`

仍然存在的根级历史或过渡模块包括：

- `src/webarchiver/router_admin.py`

### 偏差说明

删除旧身份、配置、持久化入口和 `script_routes` runtime 后，剩余债务已经转为“哪些兼容 facade 应保留多久，以及轻量 route package manifest 是否需要升级为 reviewed route-rule artifact”。

### 对后续实现的影响

- 文档不能再指向已删除的兼容入口
- 外部调用方若仍依赖旧模块，需要迁到 `settings`、`application/`、`script_loader`、`route_packages` 等当前入口
- 后续清理应聚焦仍存在的兼容 facade，以及轻量 manifest 是否需要升级为更完整的 reviewed artifact

### 建议收敛顺序

1. 每次删除历史模块时，同步提交实现删除、导入修复和文档更新
2. 文档测试尽量验证文件存在或不存在，而不是只断言一句话出现
3. 剩余兼容 facade 保持 thin wrapper，不再承载新行为

## 5. 当前最值得记住的三条事实

- `application/` 是仓库内部默认编排入口。
- 根级 orchestration 模块仍保留为兼容入口，不能假设外部旧导入已经消失。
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
- `record_frontier_attempt_cold_export_manifest` 对所有 session 都只从 `frontier_attempts` 生成 bounded manifest evidence，返回 `removed_table=frontier_attempt_cold_export_manifests`、`ledger_status=not_persisted_removed_ledger` 和顶层 `removed_ledger_table_query=false`，不查询或写入旧 manifest ledger；依赖该 ledger 的 artifact / fixity / hot-row delete / restore helpers 对所有 session 都显式 skipped 或返回清晰错误，并同样带顶层 `removed_ledger_table_query=false` evidence
- frontier ready-queue lag / worker-lease liveness notification helpers 对所有 session 都不再查询或写入旧通知队列表；enqueue 在需要投递时返回 removed-queue evidence，queue profile / claim 返回顶层 `removed_queue_table_query=false` 和 `skipped_removed_queue`，reclaim 返回 `skipped_removed_queue`，delivery-result 返回清晰 removed-table 错误
- search index alert notification helpers 对所有 session 都不再查询或写入旧 `search_index_alert_notifications`；enqueue / deliver-next / queue-profile 返回顶层 `removed_queue_table_query=false` removed queue evidence，真实告警仍可用 stateless webhook payload / explicit send path；旧 fake-row 类名已从 `application.removed_table_records` 删除
- search worker fleet recommendation / target helpers 对所有 session 都不再查询或写入旧 `search_index_worker_fleet_recommendations`、`search_index_worker_fleet_targets`；fleet profile 仍从 work-item queue 和 worker lease liveness 推导，recommendation / target ledgers、claim、completion、reclaim 返回顶层 `removed_ledger_table_query=false` removed ledger evidence；旧 fake-row 类名已从 `application.removed_table_records` 删除
- generated site crawler payload-quality notification helpers 对所有 session 不再查询或写入旧 `generated_site_crawler_payload_quality_alert_notifications`；旧 fake-row 类名已从 `application.removed_table_records` 删除；payload quality trend / alert / runbook / webhook payload profiles 保持 stateless 可用，queue lifecycle 返回顶层 `removed_queue_table_query=false` removed queue evidence 或清晰错误
- generated site crawler LSH / similarity verification helpers 不再查询或写入旧 `generated_site_crawler_payload_lsh_bands`、`generated_site_crawler_payload_similarity_verifications`；旧 fake-row 类名也已从 `application.removed_table_records` 删除；payload writer 仍保存 compact content-signature evidence，但 `minhash_lsh_index_enabled`、`similarity_storage_skip_enabled` 和 `cross_crawler_similarity_storage_skip_enabled` policy flags fail fast，LSH candidate / verification / storage-gate preview 返回顶层 `removed_ledger_table_query=false` removed ledger evidence
- generated site crawler selector repair trial recorder 对真实 SQLAlchemy session 不再查询或写入旧 `generated_site_crawler_selector_repair_trials`，并在顶层返回 `removed_ledger_table_query=false` evidence；candidate selector trial profile 仍从 repair request、crawler schema、stored payload source captures 推导 compact evidence
- generated site crawler selector repair approval / proposal / materialization request helpers 对真实 SQLAlchemy session 不再查询或写入旧 `generated_site_crawler_selector_repair_approvals`、`generated_site_crawler_selector_update_proposals`、`generated_site_crawler_selector_materialization_requests`；这些下游 gate 在缺少旧 ledger 时 fail closed，返回顶层 `removed_ledger_table_query=false` removed ledger evidence 且不执行 selector update
- generated site crawler selector patch artifact materialize / record / verify / apply helpers 对真实 SQLAlchemy session 不再查询或写入旧 `generated_site_crawler_selector_patch_artifacts`；patch artifact body 不写入、不读取，crawler schema 不更新，返回顶层 `removed_ledger_table_query=false` removed ledger evidence
- generated site crawler selector patch post-apply trial / source trial / live payload trial / promotion review / rollback helpers 对真实 SQLAlchemy session 不再查询或写入旧 `generated_site_crawler_selector_patch_artifacts`；不会读取 patch body、不会写 payload、不会 promotion 或 rollback schema，返回顶层 `removed_ledger_table_query=false` removed ledger evidence
- generated site crawler selector patch holdout / auto-promotion / registry promotion / script activation / deployment / schedule / health rollback controllers 对真实 SQLAlchemy session 不再查询旧 `generated_site_crawler_selector_patch_artifacts`；controller fail closed，不改 crawler/script/request 状态，返回顶层 `removed_ledger_table_query=false` removed ledger evidence
- generated AI quota / budget / provider price / billing reconciliation helpers 对真实 SQLAlchemy session 不再查询或写入旧 `generated_ai_call_quota_ledgers`、`generated_ai_budget_approvals`、`generated_ai_provider_price_versions`、`generated_ai_provider_billing_reconciliations`；record / profile 只返回顶层 `removed_ledger_table_query=false` removed ledger evidence，相关旧类名已从 `webarchiver.application.removed_table_records` 删除，quota / budget enforcement 仍 fail closed
- generated script benchmark dataset helpers 不再查询或写入旧 `generated_script_benchmark_datasets`、`generated_script_benchmark_urls`；inline trial URL / benchmark case scoring 仍可用，持久 reusable dataset id lookup fail closed，`GeneratedScriptBenchmarkDataset` / `GeneratedScriptBenchmarkUrl` 旧类名不再从 `webarchiver.db.models` 暴露
- generated script run benchmark / prompt 子表 fake-row 路径已删除；`record_generated_script_run()` 只构造 `GeneratedScriptRun` 内存摘要，benchmark evidence 从 `evaluation_json.trial_results` 派生，prompt evidence 从 profile / generation / evaluation / registration / sample summary JSON 派生，旧 `GeneratedScriptRunBenchmark` / `GeneratedScriptRunPrompt` 类名已从 `application.removed_table_records` 删除
- generated learning sample label helpers 对真实 SQLAlchemy session 不再查询或写入旧 `generated_learning_sample_labels`；sample manifest 仍从 recent generated run evidence 生成，label record / profile 返回顶层 `removed_ledger_table_query=false` removed ledger evidence，holdout readiness / Label Studio task export / holdout package profile 把 label ledger 视为 unavailable 而不是查询兼容行，并同样返回顶层 `removed_ledger_table_query=false`
- generated learning snapshot manifest / export work item / export result helpers 对真实 SQLAlchemy session 不再查询或写入旧 `generated_learning_snapshot_manifests`、`generated_learning_snapshot_export_work_items`、`generated_learning_snapshot_export_results`；manifest record / profile、export enqueue / queue profile、claim / heartbeat / complete / reclaim / process / worker tick、result profile / result record / artifact fixity profile / fixity record 都返回顶层 `removed_ledger_table_query=false` removed ledger / removed queue evidence，不生成 claim token、不写 compact snapshot artifact、不读取 artifact storage
- artifact storage deletion approval helpers 对真实 SQLAlchemy session 不再查询或写入旧 `artifact_storage_deletion_approvals`，并在顶层返回 `removed_ledger_table_query=false` evidence；删除计划仍可生成 deterministic plan / digest，approval record / status 只返回 removed ledger evidence，实际删除 gate 不会因缺少旧 approval ledger 被打开
- artifact storage billing reconciliation helpers 对真实 SQLAlchemy session 不再查询或写入旧 `artifact_storage_billing_reconciliations`，也不触碰已删除 price / invoice summary 兼容表；record / profile 返回顶层 `removed_ledger_table_query=false` removed ledger evidence，保留输入校验和 provider summary metadata
- artifact storage cost allocation helpers 对真实 SQLAlchemy session 不再查询或写入旧 `artifact_storage_cost_allocation_rules`、`artifact_storage_cost_allocations`，也不通过旧 billing reconciliation ledger 做派生；rule / allocation record、profile、apply 返回顶层 `removed_ledger_table_query=false` removed ledger evidence，保留输入校验和 hash-only scope metadata
- artifact storage price / invoice summary helpers 对真实 SQLAlchemy session 不再查询或写入旧 `artifact_storage_price_versions`、`artifact_storage_invoice_line_summaries`；price 和 invoice record / profile 返回顶层 `removed_ledger_table_query=false` removed ledger evidence，provider invoice identifiers 仍只返回 hash prefix
- artifact storage cost observation 对真实 SQLAlchemy session 不再查询旧 `artifact_storage_fixity_work_items`、`artifact_storage_fixity_results`、`artifact_storage_inventory_manifest_runs`；仍从 active artifact references 和 generated payload metadata 推导 storage pressure，fixity / inventory cost evidence 返回顶层 `removed_ledger_table_query=false` removed ledger evidence
- artifact storage inventory manifest run record / reconciliation 对真实 SQLAlchemy session 不再查询或写入旧 `artifact_storage_inventory_manifest_runs`，并在顶层返回 `removed_ledger_table_query=false` evidence；manifest profile 仍可直接读取 bounded manifest 并和 active references 做 metadata-only join
- 用户已明确要求不追求旧数据兼容，过往数据可以删除；`webarchiver.db.models` 已不再 re-export 已删除表旧类名，`webarchiver.db.compat` 已删除。search alert / worker-fleet 与 generated script run benchmark / prompt 旧 fake-row 形状已清除；剩余 generated/storage 旧 ledger 行形状只保留在 `webarchiver.application.removed_table_records`，属于待删除过渡层，不应继续作为新增代码或测试的依赖

### 偏差说明

旧测试和少量 runtime helper 仍使用 generated/storage 应用层记录旧类名表达查询、序列化或 removed-ledger 契约，但这些类不代表数据库表，也不再是需要长期保护的兼容 API。

### 对后续实现的影响

- 新运行证据不要写回旧表；需要审计时读取 `frontier_attempts.result_json.frontier_decision_audit`
- 新迁移不要重新创建 `frontier_decision_audits` 或 `frontier_leases`
- capacity plan / distribution plan 文档不要再把 `frontier_leases` 列为 hot table；`claim_marker_id` 是 attempts / ready queue / result commit 的当前 claim marker identity
- 后续清理必须把剩余旧类名测试改成 attempts 嵌入证据、应用层 DTO 或 removed-ledger 响应测试，然后删除对应非 ORM 兼容行

### 建议收敛顺序

1. 新代码只使用 attempts 嵌入审计和 result commit ledger
2. 把旧类名测试迁到 `FrontierAttempt.result_json.frontier_decision_audit`
3. 继续清理 frontier 内部残留的旧 lease 命名方法，把公共面保持在 ready-queue claim marker 语义上
