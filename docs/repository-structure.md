# 仓库结构说明

本文只说明 fresh 架构的目录所有权和规范入口，不维护逐文件清单。需求冲突时依次采用
`requirements-and-framework.md`、`architecture.md`、`persistence-principles.md` 和本文；历史设计与
benchmark 记录不具有规范效力。

## 顶层目录

| 路径 | 所有权 |
|---|---|
| `src/webarchiver/` | Python 平台内核：HTTP、编排、数据库、调度、发布和受控执行 |
| `frontend/` | React + TypeScript + Vite 运维控制台源码 |
| `scripts/site_packages/0/` | 默认 package `0`；属于主项目 Git |
| `scripts/site_packages/` 的其余运行内容 | 非零 package 的可重建 runtime export；不是源码真相，不进入主项目 Git |
| `migrations/` | 唯一 fresh Alembic baseline；当前 head 是 `0001_fresh_schema` |
| `tests/` | 单元、PostgreSQL integration、边界、故障注入和文档契约测试 |
| `config/` | 版本化的非秘密运行策略 |
| `docs/` | 当前需求/架构、领域说明和非规范研究记录 |

非零 package 的 bare Git、candidate、publishing ref 和 immutable release 根由部署设置确定，不应作为
主仓库中的普通源码目录提交。

## `src/webarchiver/api/`

FastAPI 的 HTTP 边界，只负责参数、依赖、调用领域 service 和响应整形。只有
`src/webarchiver/api/app.py` 实际 `include_router` 或 mount 的路由属于运行面；存在某个 `routes_*.py`
文件不代表它已上线。

`runtime.py` 是共享 service 组合根。新 Site-AI HTTP 面位于 `routes_site_ai.py`，只提供 package、未完成
job、candidate diff/files、review/cancel/delete 等 fresh 资源；不得恢复 generated-script、script trial、
review-dashboard 或旧 package governance API。

控制台静态产物来自 `src/webarchiver/web/dist`。未构建时 JSON API 仍可用。

## `src/webarchiver/application/`

跨领域工作流和平台 service 的默认位置：

- `archive_capture.py`：显式 archive capture 的原子写入口；
- `routed_execution.py`：已完成准入的 package invocation 应用层协议；
- `frontier.py`、`sweep_frontier.py`、`crawl_pool.py`：GET sweep；
- `crawl_plans.py`、`plan_scheduler.py`：按 apex+logical entrypoint 调用 package；
- `runtime_settings.py`：有类型的可编辑全局默认，包括 validation/runtime LIMITS；
- `readiness.py`：schema、route、package/waiting/job 和运行环境探针。

归档回放、存储运维和主题学习的既有服务仍属于本目录。新编排不能放入 HTTP handler、ORM model 或
动态 package。

## `src/webarchiver/db/`

- `models.py` 聚合全部 SQLAlchemy metadata；
- `model_site_ai.py` 保存 apex current/pending/waiting、最小 package 行及既有 session/proxy/credential 事实；
- `model_frontier.py` 保存 domain、GET/POST URL、sweep 与 apex-owned crawl plan；
- `model_captures.py` 只保存显式 archive capture、request body 和 Artifact 关系；
- `model_console.py` 保存 runtime settings、未完成 `llm_jobs` 和当前仍在使用的 human-label 事实；
- `bootstrap.py` seed codebook、active package `0`，并与 storage backend 一起建立/验证 ArtifactFile 0、空 Artifact 0 和 1-byte NUL packfile 0；
- `schema_status.py` 比较唯一 baseline、metadata 与实际 PostgreSQL schema。

不存在 crawler/script registry、逐 trial event、统一 record view、package manifest/version 或旧 schema
兼容模型。业务状态机由 service 锁和 CAS 保证，不放在 ORM callback、trigger 或额外 status enum 中。

## `src/webarchiver/route_packages/`

这是 package-independent 路由并发边界，而不是 package 文件治理目录：

- `gates.py`：global/package shared/exclusive lease 协议和测试 backend；
- `postgres_gates.py`：跨进程 PostgreSQL gate backend；
- `execution_context.py`：execution fence/scope 绑定，证明项目 Session 创建仍持有 execution gate；
- `routing.py`：RUN、CANCELLED、MAINTENANCE、INDETERMINATE 准入结果，以及 current/waiting/package
  status/snapshot 可靠读取协议（`RouteStateReader`）。

这里不得恢复 manifest、候选隔离数据库、编号 crawler 路由或旧多状态 lifecycle。残留旧模块属于删除债务，
不是 fresh 扩展点。

## `src/webarchiver/site_ai/`

Site-AI 的 fresh 所有权按职责拆分：

- 文件契约与 limits：`lifecycle_contract.py`、`limits.py`；
- Git/tree/release：`package_layout.py`、`package_tree.py`、`package_repository.py`、`package_releases.py`；
- candidate：`candidate_store.py`；
- 当前 workflow：`workflow_state.py`、`workflow_store.py`、`workflow_runner.py`；
- 人工审核与删除：`review_workflow.py`、`delete_workflow.py`；
- lifecycle/runtime 编排：`lifecycle_executor.py`、`router_runtime.py`；
- package child 与 DB 边界：`invocation_supervisor.py`、`invocation_child.py`、`db_broker.py`；
- operator 查询：`console_service.py`；
- CLI agent/MCP：`agent_generation.py`、`agent_supervisor.py`、`mcp_server.py` 及其最小工具。

template-tree/codec 可以保留为 package 作者或 benchmark 可选的纯算法库，但不参与平台固定 package
身份、文件配对、审核状态或发布门。

旧 worker/script-runtime 模块（numbered script、逐 trial 状态、child-owned DB session、trial schema、
自动 capture、统一 record）已从工作树清除；fresh package 执行只经过 `site_ai` 的 supervisor、broker
和固定入口，新代码不得引用旧语义，也不得通过兼容壳让它们重新进入运行面。

## 其他平台构件

- `capture/`：HTTP/Playwright helper、反爬升级和 helper-only apex 限速；
- `parsing/`、`candidate_discovery/`、`scoring/`：HTML 解析、候选准入和主题学习；
- `extract/`：readable-text 提取；
- `scheduler/`：URL/domain 身份规范化构件；
- `storage/`：显式 Artifact bytes；
- `replay/`：只从显式 archive capture 离线回放；
- `search/`：metadata-only 搜索；
- `ai/`：跨领域 LLM/ML 构件（CLI runtime、在线模型、校准），不拥有 package 生命周期；
- `cli/`：本机 operator/workflow 命令组装；
- `g2_benchmarks/`：`scripts/benchmark_g2_*` 调用的离线基准实现。

## 前端

`frontend/` 是唯一控制台源码。稳定主导航为 `/overview`、`/archive`、`/crawl`、`/site-ai`、`/data`、
`/review`、`/settings`。`/site-ai` 显示 apex current/pending/waiting、unfinished jobs、candidate diff/files、
review actions 和 accepted package files。不得恢复 `/scripts` 作为旧文件/试跑治理面。

当前 SPA 导航使用 `frontend/src/lib/navigation.tsx` 的 History API，小型导航不依赖 React Router。

## 放置规则

1. HTTP adapter 放 `api/`；跨模块编排放 `application/` 或明确的领域 service。
2. ORM 只表达持久事实；不在数据库层复制 workflow 状态机。
3. 路由共享/独占准入放 `route_packages/`；candidate、Git、审核和执行放 `site_ai/`。
4. package `0` 跟随主项目；非零 source truth 只在独立 bare Git。
5. package 内部文件不进入平台数据库注册，也不新增 manifest 或逐文件治理。
6. 不为旧 API、旧 schema、旧 import 或旧目录保留兼容 alias。
7. 新入口必须同步更新 mounted route inventory、当前架构和边界测试。

## 最短阅读路径

`README.md` → `requirements-and-framework.md` → `architecture.md` →
`site-ai-package-storage-simplification-plan.md` → `persistence-principles.md` → 本文 →
`current-state-and-architecture-debt.md` → `api/app.py` → fresh `route_packages/` 与 `site_ai/` 模块。
