# 当前状态与架构债务

本文专门记录“目标框架已经确定，但当前仓库还没有完全收敛”的现实问题。主文档仍然描述目标态；本文负责避免实现计划建立在错误的现状假设上。

## 如何阅读本文

每个条目都按以下结构描述：

- 目标结构
- 当前实现
- 偏差说明
- 对后续实现的影响
- 建议收敛顺序

## 1. `application/` 已是规范边界，但根级兼容层仍然很重

### 目标结构

新的编排代码应集中在：

- `src/webarchiver/application/archive_service.py`
- `src/webarchiver/application/script_execution.py`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/application/generated_workflow.py`

根级同名模块应只保留导入兼容责任。

### 当前实现

- `src/webarchiver/service.py`、`src/webarchiver/frontier_runner.py`、`src/webarchiver/generated_workflow.py`、`src/webarchiver/script_service.py` 仍然作为兼容入口存在
- 仓库内部主要行为测试已迁到 `src/webarchiver/application/` 入口，根级模块不再作为默认实现入口

### 偏差说明

文档已经把 `application/` 作为主边界，但仓库阅读体验仍被根级模块分散。

### 对后续实现的影响

- 外部调用方仍可能继续使用旧导入路径
- 后续新增代码仍需要边界测试防止重新把编排逻辑放回根级

### 建议收敛顺序

1. 新代码只走 `application/`
2. 逐步把旧模块压缩成 thin wrapper
3. 测试导入面逐步迁移到 application 层

## 2. governed route package 主路径与旧 router 回退路径并存

### 目标结构

默认主路径应为：

- registry-backed route package selection
- trial package governance
- worker-based isolated trial execution

### 当前实现

- `src/webarchiver/route_packages/` 和 `src/webarchiver/worker/` 已经形成治理主线
- `scripts/router.py` 仍然作为外部 Python router 回退路径存在
- `src/webarchiver/routes/` 与 `script_routes` 相关代码也仍然存在

### 偏差说明

当前仓库同时保留了三类路由观念：

- route package 选择
- 外部 Python router 文件
- 历史 DB-backed `script_routes`

### 对后续实现的影响

- 路由真相容易被误读
- 文档、实现和测试可能站在不同路由模型上

### 建议收敛顺序

1. 明确 route package 是治理主路径
2. 把 `scripts/router.py` 讲清楚为兼容回退
3. 明确 `script_routes` 是保留、桥接还是退休

## 3. Alembic 中的身份与工作区表已决策移除

### 已决策

项目不需要多用户多工作区模型。`users`、`workspaces`、`workspace_members`、`plan_limits`、`access_tokens`、`audit_logs` 表已通过迁移清理移除。

### 已清理项

- 迁移 `0009_cleanup_identity_workspace_schema` 删除身份与工作区表
- 迁移 `0009_cleanup_identity_workspace_schema` 删除核心运行表上的 `workspace_id`、`user_id`、`created_by`、`reviewed_by` 遗留列
- 迁移 `0009_cleanup_identity_workspace_schema` 将迁移层 `crawler_scripts.reviewer_at` 拼写遗留统一为 `reviewed_at`，并补齐 `review_note`
- `routes_workspaces.py` 已删除
- `auth/password_auth.py`、`auth/permissions.py`、`auth/tokens.py` 已删除

## 4. 令牌表方向已随身份模型移除

### 已决策

身份与工作区模型已决策移除，`access_tokens` 表已由迁移 `0009_cleanup_identity_workspace_schema` 删除。浏览器扩展认证将简化为 plugin token 配置项，不需要数据库令牌表。旧 `auth/password_auth.py`、`auth/permissions.py`、`auth/tokens.py` 辅助模块已删除。

## 5. API 文件存在不等于 API 已挂载

### 目标结构

对外可用 API 必须以 `src/webarchiver/api/app.py` 的 mounted surface 为准。

### 当前实现

实际已挂载的面（以 `app.py` 为准）包括：

- `auth`（`/api/auth`）— 只有 `GET /status`
- `sites`（`/api/sites`）— 占位，返回空列表
- `domains`（`/api/domains`）— 有 budget 和 captures 子路由
- `executions`（`/api/executions`）— recent、frontier-trace、trace
- `overview`（`/api/overview`）
- `crawl-jobs`（`/api/crawl-jobs`）— 占位，返回空列表
- `captures`（`/api/captures`）— 有 execute、get、render 子路由
- `frontier`（`/api/frontier`）— 有 diagnose、run-next、retry 子路由
- `review-dashboard`（`/api/review-dashboard`）— 脚本审查看板
- `scripts`（`/api/scripts`）— 有 trials、summary、review、enable-ddl、trial-batch 子路由
- `script-templates`（`/api/script-templates`）
- `generated-scripts`（`/api/generated-scripts`）— 有 preview、diff 子路由
- `router`（`/api/router`）— 有 preview 子路由；旧 register 子路由已移除
- `search`（`/api/search`）— 使用 `final_url`、`original_url`、`last_http_status`、`last_error_kind` 做轻量匹配
- `plugin`（`/api/plugin`）— 只有 `GET /status`
- `readiness`（`/api/readiness`）
- `sessions`（`/api/sessions`）— 占位，返回空列表
- `route-packages`（`/api/route-packages`）— 完整 CRUD + trial + promote/reject + blocked-urls + reload

同时存在这些过渡情况：

- `routes_workspaces.py` 已删除；旧 workspace bootstrap/list API 不再作为文件级兼容入口保留
- `routes_extractors.py` 已删除；旧 `/api/script-generation` 面不再作为文件级兼容 stub 保留
- `routes_sites.py`、`routes_sessions.py`、`routes_crawl_jobs.py` 已挂载，但当前返回轻量占位数据
- `routes_router.py` 的 `POST /register` 端点已删除；路由注册只能走 route package 治理路径

### 偏差说明

如果只靠目录扫描，很容易把“有文件”误读成“接口已经上线”。

### 对后续实现的影响

- 文档会高估产品面
- operator quickstart 会给出错误入口
- 前端或集成方会对接不存在的能力

### 建议收敛顺序

1. 文档一律以 `api/app.py` 为准
2. 测试验证 mounted 与 unmounted 差异
3. 再决定哪些轻量面要补成真实能力

## 6. bootstrap 已有正式 CLI 命令

### 目标结构

操作员应有明确、稳定的初始化路径，包括：

- 迁移
- seed script registration
- 基础 codebook 初始化

### 当前实现

- CLI 已支持 `serve`、`print-config` 和 `bootstrap`
- `ArchiveService.bootstrap()` 能做 `create_tables()`、codebook 初始化和 seed script 注册
- bootstrap 可通过 `python3 -m webarchiver.main bootstrap` 或安装后的 `webarchiver bootstrap` 运行

### 已清理项

- `main.py` 已新增 `bootstrap` 子命令
- `operator-quickstart.md` 已改用正式 CLI 入口

## 7. 动态脚本契约仍然偏软

### 目标结构

脚本包最好具有更显式的 manifest 或更强的运行时验证。

### 当前实现

当前主要依赖：

- `scripts/system/script_contract.py`
- `ScriptContext`
- 基线脚本基类
- hook 名称约定

### 偏差说明

文档已经能讲清主要 hook，但运行时约束仍不算强。

### 对后续实现的影响

- 新能力上线时容易漏改模板或文档
- 生成脚本和手写脚本的行为边界难统一

### 建议收敛顺序

1. 先统一文档、模板、helper 和测试
2. 再逐步提高运行时验证强度

## 8. 当前文档测试此前过于依赖旧措辞

### 目标结构

文档测试应验证稳定事实，而不是绑定某一版英文文案。

### 当前实现

已有多个测试直接断言旧英文短语是否存在。

### 偏差说明

只要重写文档，就会出现“语义正确但测试失败”的情况。

### 对后续实现的影响

- 文档维护成本高
- 小幅改写也会制造无意义失败

### 建议收敛顺序

1. 改成验证结构、入口、env var、挂载关系、债务点
2. 保留少量关键技术名词断言

## 当前最值得记住的三条事实

- 主文档描述目标态，不等于所有实现已完成。
- 当前 API 现实以 `src/webarchiver/api/app.py` 为准。
- 当前仓库最大的结构债务是编排边界、路由真相、历史残留模块三者尚未完全收敛。

## 9. `CrawlFrontier` 相关历史残留已清理

### 已决策

调度状态由 `urls` 表承载，不恢复独立 `crawl_frontier` 表。

### 已清理项

- `db/enums.py` 中旧 `FrontierStatus`、`CrawlJobStatus` 枚举已移除
- `script_persistence.py` 已删除，不再从 `db.models` 导入 `CrawlFrontier`
- 基线脚本的 URL 发现应改用 `ScriptContext.ingest_discovered_url()` 写入 `urls` 表

### 建议收敛顺序

1. 确认基线脚本的 URL 发现路径使用 `ScriptContext`

## 10. 状态命名已对齐 `validated` / `rolled_back`

### 目标结构

脚本和 route package 的状态命名应与文档对齐。

### 当前实现

- `ScriptStatus` 枚举：`DRAFT`、`TRIAL`、`VALIDATED`、`ACTIVE`、`DISABLED`
- `DomainRoutePackage.status` 使用自由字符串：`draft`、`validated`、`trial`、`active`、`disabled`、`rejected`、`rolled_back`
- `RoutePackageTrialStatus` 枚举：`RUNNING`、`PROMOTED`、`REJECTED`

### 已清理项

- route package 主路径已对齐文档：review gate 产出 `validated`，rollback 会将被替换的 active 包标为 `rolled_back`
- `RoutePackageService.review_package()` 已从 `reviewed` 改为 `validated`
- `RoutePackageService.activate_package()` 已要求 `validated`
- route package trial / claim 路径已接受 `validated`
- `RoutePackageRepository.rollback_to_package()` 已引入，并在 rollback 时写入 `rolled_back`
- 迁移 `0007_align_route_package_status_names` 会将既有 `domain_route_packages.status='reviewed'` 数据改为 `validated`
- `ScriptStatus.REVIEWED` 已更名为 `ScriptStatus.VALIDATED`
- overview / readiness 的脚本状态汇总已改为 `validated`
- 迁移 `0008_align_script_status_names` 会将既有 `script_status` 枚举值从 `reviewed` 改为 `validated`
- ORM 枚举列已统一按 enum `.value` 存储，避免 `Base.metadata.create_all()` 与 Alembic 迁移枚举字面值不一致

## 11. `scripts/system/shared_storage.py` 已删除

### 已决策

`scripts/system/shared_storage.py` 是旧版本死代码，已经删除。新版本 `src/webarchiver/shared_storage.py` 已正确移除了 `workspace_id`。身份与工作区模型已决策移除，`workspace_id` 列已由迁移 `0009_cleanup_identity_workspace_schema` 清理。

### 建议收敛顺序

1. 后续继续通过 `src/webarchiver/shared_storage.py` 承载共享 domain / URL / artifact helper

## 12. `search/service.py` 的不存在列引用已修复

### 目标结构

搜索服务应能基于实际存储的字段进行匹配。

### 当前实现

- `search/service.py` 不再引用不存在的 `row.error_message`
- 搜索会对 `final_url`、URL 原始地址、`last_http_status`、`last_error_kind` 等真实列做轻量匹配
- 没有全文索引，没有正文搜索

### 偏差说明

不存在列引用问题已清理，但搜索能力仍然是极简占位实现。

### 对后续实现的影响

- 搜索质量远低于文档描述的能力

### 建议收敛顺序

1. 后续按 `external-project-comparison.md` 中 P1 优先级补充全文搜索

## 13. `scripts_bridge.py` 的路径推导已对齐 `paths.py`

### 目标结构

所有路径应通过 `paths.py` + `settings.py` 获取。

### 当前实现

- `scripts_bridge.py` 通过 `paths.scripts_root()` 解析脚本根目录
- `baseline_script_base.py` 和 `post_script_base.py` 路径随配置的 `scripts_root` 变化

### 偏差说明

该债务已清理，路径解析已对齐项目路径管理规范。

### 对后续实现的影响

- 可配置脚本根目录在桥接层也能正确生效

### 建议收敛顺序

1. 继续避免在其他模块里回退到手工拼接项目根目录

## 14. `persistence.py` 已删除

### 目标结构

持久化逻辑应在脚本和平台之间有清晰的职责划分。

### 当前实现

- `persistence.py` 已删除
- 旧 snapshot/extractor-version 持久化流不再保留根级占位模块

### 偏差说明

该债务已清理，根级模块少了一个无行为占位入口。

### 建议收敛顺序

1. 后续持久化相关能力继续落在脚本 helper、storage、application 或 route package 边界内

## 15. `config.py` 已删除

### 目标结构

配置入口应统一走 `settings.py`。

### 当前实现

- `config.py` 已删除
- 配置入口统一走 `settings.py` 的 `get_settings()`

### 偏差说明

该债务已清理，根级配置入口不再有空别名。

### 建议收敛顺序

1. 后续不要重新引入 `webarchiver.config` 兼容入口

## 16. `POST /api/router/register` 已删除

### 目标结构

路由注册应通过 `POST /api/route-packages` 完成。

### 当前实现

- `routes_router.py` 不再挂载 `POST /api/router/register`
- `router_admin.py` 不再导出 `register_domain_script`
- `operator-quickstart.md` 不再把该端点列为可用或兼容入口

### 偏差说明

该债务已清理。旧 router 文件只保留预览和读取能力，不能再承担注册入口。

### 建议收敛顺序

1. 后续域名绑定和晋升继续走 `POST /api/route-packages`

## 17. `routes_extractors.py` 已删除

### 目标结构

extractors 的命名和端点应与当前脚本生成方向对齐。

### 当前实现

- `routes_extractors.py` 已删除
- 旧端点前缀 `/api/script-generation` 未挂载，也不再保留 stub 文件
- 生成脚本能力已由 `routes_generated_scripts.py`（`/api/generated-scripts`）和 `routes_script_templates.py`（`/api/script-templates`）覆盖

### 偏差说明

该债务已清理。命名和端点不再把旧 extractor 方向伪装成当前 API 面。

### 建议收敛顺序

1. 后续脚本生成入口继续使用 `/api/generated-scripts` 和 `/api/script-templates`

## 17b. `script_generation.py` 不再绑定旧 router

### 当前实现

- `script_generation.py` 只负责生成脚本文件和注册 `CrawlerScript`
- `register_generated_script_for_domain` 已删除
- `GeneratedScriptWorkflow` 收到 `apex_domain` 时仍会返回当前 router map 元数据，但不会创建旧 router 绑定

### 建议收敛顺序

1. 需要域名绑定时，通过 route package review / activate 路径建立受治理选择

## 20. `api/runtime.py` 共享组装已基本落地

### 目标结构

`docs/requirements-and-framework.md` 要求"FastAPI 共享组装优先走 `api/runtime.py`"。`api/runtime.py` 应成为所有 route handler 共享的 service 组装点。

### 当前实现

- `api/runtime.py` 已暴露 `archive_service`、`generated_script_workflow`、`generated_script_file_service`、`route_package_service`、`router_service`、`review_dashboard_service`、`search_service`、`script_governance_service`、`script_template_service`
- 主要 route handler 已通过 runtime 获取共享对象，而不是在 route 文件里直接拼装 helper/service

### 偏差说明

这一轮债务已大幅收敛。`api/runtime.py` 已经成为 API 层主要共享组装点。

### 建议收敛顺序

1. 后续如需继续收口，可把 runtime 内部重复调用的 router/script helper 进一步提炼成更细的 application/service 边界

## 21. `routes_workspaces.py` 已删除

### 已决策

身份与工作区模型已移除。`routes_workspaces.py` 已删除，workspace 相关逻辑不再保留为未挂载 API stub。bootstrap 功能已迁移到 CLI。

### 已清理项

- `python3 -m webarchiver.main bootstrap`
- `webarchiver bootstrap`

## 18. `render_interpretation.py` 中的 provenance label 已统一为 `render_view[get]`

### 目标结构

provenance label 应与当前文档和代码统一使用 `render_view` 命名。

### 当前实现

- `render_interpretation.py` 中 `_PROVENANCE_LABEL = "render_view[get]"`
- 相关 render context 和 baseline render 测试已更新为 `render_view[get]`
- 主文档已统一改为 `render_view(capture_id)`

### 偏差说明

该债务已清理，代码中的标签与文档命名一致。

### 建议收敛顺序

1. 后续新增 render provenance label 时继续使用 `render_view[...]` 命名族

## 19. superpowers 历史文档使用旧绝对路径 `/root/projects/webarchiver/`

### 目标结构

路径引用应使用相对路径或当前项目根路径。

### 当前实现

- `docs/superpowers/specs/2026-04-13-execution-rearchitecture-design.md` 中多处链接使用 `/root/projects/webarchiver/` 前缀
- 当前项目实际路径为 `/root/python_project/webarchiver/`

### 偏差说明

历史设计文档中的绝对路径链接无法在当前环境中解析。

### 建议收敛顺序

1. 这些属于历史执行记录，不需要修改内容
2. 但应在 `repository-structure.md` 中说明 superpowers 文档的定位：它们是设计历史和执行记录，不直接覆盖主文档，路径可能已过时
