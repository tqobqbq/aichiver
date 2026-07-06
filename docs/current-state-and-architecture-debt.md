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

## 6. Frontier 执行状态已收敛到 urls 单表 + 进程内队列

### 目标结构

Frontier 调度运行时从 `urls` 和 domain rows 投影候选 URL，并把可执行 URL id 放进进程内队列（fast-feedback lane 优先）。短期选择、等待、公平性和 worker 协调不落盘；执行结果直接写回 `urls` 行（state、抓取摘要、content signature），执行历史只有 capture 行和日志。

### 当前实现

- `FrontierRunner` 用 keyset projection 补进程内 URL id 堆；`run_next()` 先消费 fast lane、再弹堆顶，重新解析当前 session 的 item 并复查可执行性
- `topic_frontier_states` 与 `frontier_attempts` 表已删除；urls 增加 state/score/topic_score/uncertainty/content_signature/suppression_reason 列
- `TopicLearningService` / active-learning / review 全部直接读 urls 列与 topic labels
- robots/sitemaps/rate_limits 模块已删除（零调用方的虚构礼貌层）；安全边界由 URL 硬门与 apex 状态门承担
- 在线学习:每页至多 1 条 fast-feedback URL 的特征短暂驻留进程内 pending cache，抓回 HTML 后按页面主题分训练 FTRL，权重持久化为单个 WAFT 文件
- `application/frontier_records.py` 已删除；旧 fake-row 形状都不再保留
- frontier attempt cold-export / hot-row-delete / full-fidelity restore 的 public API、`FrontierRunner` 方法和 background maintenance ticks 已删除
- frontier 观测只保留当前投影、分页投影、进程内 runtime queue 状态、run-next 和 attempt evidence；学习证据从 attempts、labels、topic state metadata 与 scorer-version metadata 读取，内部持久执行控制面和 standalone learning-event 表不保留
- capture preservation-event-log public API 和 helper 已删除；旧 `preservation_event_log` 只作为已删除表名出现在 schema/test 词汇和历史文档中。Wayback-like 主线保留 capture list/execute/get/manifest/dependency-index/render 和 payload reuse candidate。用户已明确不要 WARC/WACZ 导出，因此不提供 export.warc、export.wacz 或 WACZ integrity route。
- search index alert notification、search worker fleet recommendation / target 和 AI payload-quality notification 的旧控制面已删除；当前运行面不维护内部 notification lifecycle。
- 站点级 AI crawler registry、payload store、LSH / similarity verification 和 selector repair / patch control surface 已删除；不再有 registry、due scan/cursor、payload writer、repair-request、candidate-trial、approval、proposal、materialization、patch artifact、promotion 或 rollback endpoints/service methods。AI 生成后的持久事实只使用 script registration、script trials、captures、route packages 和 artifacts。
- selector drift 的真实 AI 修复闭环保留在 generated workflow：`max_evaluation_repair_cycles` 调用 `build_evaluation_repair_feedback`，用 compact trial/evaluation evidence 驱动重新生成；不会维护站点 crawler 侧 standalone selector patch 控制面。
- 站点级 AI crawler schedule worker、通用 schedule/sensor/repair planner、recorder 和独立 request lifecycle 已删除。
- generated AI provider price / billing reconciliation 控制面已删除：脚本生成入口不维护内部成本审批或计费 reconciliation；成本控制放在 provider/API key 层。
- generated script benchmark dataset helpers / service / `benchmark_dataset_id` 控制面已删除；旧 `generated_script_benchmark_datasets`、`generated_script_benchmark_urls` 只作为已删除 schema/test 词汇保留。AI crawler 评估保留 inline `benchmark_cases`，用于字段级 expected values、useful-content quality 和 evaluation repair feedback。
- AI 生成运行摘要、benchmark / prompt 子表和内存摘要路径已删除；generated workflow 直接返回 profile / generation / evaluation / repair / registration evidence，不再有 run service、run route、run dataclass 或 fake persistence。
- generated learning sample label、learning snapshot export 和 artifact storage 的旧控制面已删除。当前 artifact storage 运行面保留 `audit_artifact_storage()`、`cleanup_orphan_artifacts()` 和 `repair_missing_artifact_storage_references()`。
- 用户已明确要求不追求旧数据兼容，过往数据可以删除；`webarchiver.db.models` 已不再 re-export 已删除表旧类名，`webarchiver.db.compat`、`application.removed_table_records`、`application.removed_records_base`、`application.generated_run_records`、`application.generated_site_crawler_records` 和 `application.storage_lifecycle_records` 都已删除。

### 偏差说明

旧表名不应继续出现在当前 code、tests 或 active docs 中；runtime source 不应返回已删除 schema 的兼容契约。

### 对后续实现的影响

- 新运行证据不要写回临时协调表；run-next 的选择证据是即时响应数据,持久事实是更新后的 urls 行与 capture 行
- 新迁移不要重新创建 frontier 执行控制表
- capacity plan / distribution plan 文档不要把 transient coordination 当成 durable hot table
- 后续清理必须避免新增已删除 schema 的 runtime response

### 建议收敛顺序

1. 新代码只使用进程内 runtime queue、runtime projection 和 attempts 嵌入审计
2. 把旧执行控制面测试迁到当前投影、attempt 和 route surface
3. 继续保持 frontier 公共面小而直接
