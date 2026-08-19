# 仓库结构说明

本文说明 fresh 架构的目录所有权和规范入口，不维护逐文件注册表。需求冲突时依次采用
`docs/requirements-and-framework.md`、`docs/architecture.md`、`docs/persistence-principles.md` 和本文。

## 顶层目录

| 路径 | 所有权 |
|---|---|
| `src/aichiver/` | Python 平台内核、HTTP、数据库、调度、发布和可信执行编排 |
| `src/aichiver_site_package_sdk/` | Site-AI SDK 实现与默认 pipeline |
| `src/site_package_sdk/` | package-facing public SDK facade |
| `frontend/` | React + TypeScript + Vite 运维控制台源码 |
| `scripts/site_packages/0/` | 默认 package `0`，属于主项目 deployment snapshot |
| `scripts/site_packages/_templates/` | minimal/standard/full package authoring 模板 |
| `migrations/` | 唯一 fresh Alembic baseline，当前 head 为 `0001_fresh_schema` |
| `tests/` | unit、contract、PostgreSQL integration、frontend 和文档测试 |
| `config/` | 版本化非秘密运行策略 |
| `docs/` | 当前需求、架构、authoring 指南和明确标为历史的研究记录 |

非零 package 的 bare Git、candidate 和 immutable release 根由部署设置决定，不是普通源码目录，也不进入主项目 Git。

## Composition、API 与 application

`src/aichiver/composition/` 是唯一依赖组装层：

- `contracts.py`、`status.py`、`lifecycle.py` 定义 execution、learning、governance、authoring 的窄 contract、独立状态和生命周期；
- `execution.py` 只组合 accepted-package execution；`governance.py` 组合 workflow/review/publication；
- `authoring.py` 组合 preflight 与 concrete generator；`learning.py` 当前只构造 `DisabledLearningRuntime`；
- `api.py` 原子管理四个 slot，`coordinator.py` 是唯一取得 leadership 的组合入口；
- `package_inputs.py` 只共享一次底层 layout/source graph，不对 HTTP handler 暴露 repository/session/worker。

`src/aichiver/api/app.py` 只定义接收已组合 `ApiRuntime` 的 HTTP adapter；`api/lifecycle.py` 管理注入 runtime 的
FastAPI lifespan。`src/aichiver/composition/api_application.py` 是规范 ASGI 入口，负责把 `composition/api.py` 的四个
runtime slot、frontend/render 与 background maintenance 原子绑定到 application。
`src/aichiver/api/` 其余模块只负责参数、依赖、service 调用、graph validation 和响应编码：

- `routes/archive/`、`site_ai/`、`tables/` 是有真实内部职责的 feature package；
- `routes/learning/topic_review.py` 与 `routes/review/human_labels.py` 分别拥有 topic 与通用人工标签 HTTP 面；
- captures、crawl plans、domains、executions、frontend、frontier、overview、package render、readiness、replay、search、settings
  保持单一窄 route 文件；
- `background.py`、`inventory.py`、`pagination.py` 分别拥有后台维护、mounted route inventory 和 keyset primitive。

静态 operator frontend 只读取构建产物；package frontend 只读取 immutable browser release。API route 不构造
repository、worker、source store、model 或 agent，也不取得 coordinator leadership。

`src/aichiver/application/` 保存跨领域编排：

- `execution/frontier/`：GET ID-watermark coordinator 与 worker pool；
- `execution/periodic/`：package-owned periodic selection/settlement；
- `execution/coordination/`：leadership 与运行协调；
- `archive/service.py`、`capture.py`：显式 archive capture；`archive/replay.py`：capture replay worker 编排；
- `archive/manifest.py`、`queries.py`、`replay_interpretation.py`：manifest、只读查询和解释；
- `artifact_storage/`：artifact cleanup、health 和 inventory；
- `platform/`：bootstrap、配置、readiness、failure、overview 和 table browser；
- `domains/`、`learning/`、`review/`：各自的窄用例服务。

HTTP handler 不承载 package 业务，ORM model 不复制 workflow 状态机。

## Database

`src/aichiver/db/` 聚合 ORM metadata、bootstrap、codebook、session、schema status 和 fresh models。`models/__init__.py` 是唯一 ORM 聚合入口，模型按职责拆在：

- `models/site_ai.py`：package ID/active、apex current/pending/waiting 和 frontend registration/release facts；
- `models/frontier.py`：canonical domains/URLs、URL state、sweep 和 package-owned `crawl_plans`；
- `models/captures.py`：显式 GET/POST capture 与 Artifact 关系；
- `models/console.py`：runtime settings、未完成 LLM jobs 和审核事实；
- `models/codes.py`、`models/base.py`：codebook model 与 ORM 基础类型；
- `schema_status/report.py`：聚合 revision、table、index、constraint、owner 和 sequence drift 报告；
- `schema_status/tables.py`、`sequences.py`、`indexes.py`、`constraints.py`、`ownership.py`、`fingerprint.py`：各自的只读检查与 metadata 指纹 leaf；
- `schema_status/reset.py`：显式 PostgreSQL fresh-schema reset；`db.schema_status` 只暴露 report/reset 的公共 facade；
- `bootstrap.py`：Package 0 与 storage sentinel 初始化。

不存在 crawler/script registry、trial event、统一 record view、通用 package source manifest/version row、通用软删除或旧 schema compatibility model。

## Site-AI runtime

`src/aichiver/site_ai/runtime/` 承载 trusted worker、operation codec、direct adapters 和 settlement 等主要运行时组件：

- `worker.py`：一个 operation 一个 fully trusted disposable worker；
- `protocol/operations.py`、`results.py`、`codec.py`、`contracts.py`、`failure_kinds.py`、`services.py`：每个 protocol
  symbol 的唯一 owner；package `__init__.py` 不做 re-export；
- `dispatch.py`：只解码并调用显式 services factory；
- `execution_entrypoint.py`：普通 worker 的默认 target，只组合 accepted/current execution graph；
- `governance_entrypoint.py`：governance worker 的显式 target，是 child process 中唯一可组合 candidate/publication graph 的入口；
- `production.py`：只接受 accepted/current snapshot 的 execution operation runtime；
- `governance.py`、`governance_snapshots.py`：candidate validation、activation publication 和冻结 source resolver；
- `operation_graph.py`：两种 operation runtime 共用的 operation-local direct context/settlement graph；
- `package_registry.py`、`snapshots.py`：route registry 与 accepted/current snapshot resolver；
- `context/`：database、HTTP、browser、archive、URL、package 和 control 的同进程 direct adapters；
- `settlement/`、`recovery.py`：operation-specific CAS 与 unknown/recovery；
- `render.py`、`frontend/`：package render 和 revision-addressed frontend action；
- `validation.py`：candidate `prepare -> trial -> rollback`。

`src/aichiver/composition/api.py` 组合 API 进程的四个独立 lifecycle slot；
`src/aichiver/composition/execution.py`、`learning.py`、`governance.py`、`authoring.py` 分别拥有各自的生产组合根。
`site_ai/runtime` 不再反向组合 authoring 或 API lifecycle。

`src/aichiver/site_ai/package/` 拥有 layout、tree/path safety、durability、asset lock、delete intent、lifecycle contract 和
package-local errors。`src/aichiver/site_ai/` 根目录只有 package marker；没有业务实现、旧入口 alias 或聚合 facade。

`src/aichiver/site_ai/source/` 是 package source truth：`repository/` 拆分 Git lock/ref/tree/publication/maintenance，
`candidates/` 拆分 sealed workspace/files/review/publication，`releases/` 拆分 immutable materialization/pointer/readback。
`src/aichiver/site_ai/workflow/` 拥有 durable state、store、runner/reconciler、review/feedback 和 package-wide delete；它只通过
generator、operation executor、backend probe 与 cleanup protocol 调用 authoring/runtime，不 import composition root。

`src/aichiver/site_ai/extensions/` 放置 frontier、periodic、frontend 和 blacklist 等 package 语义扩展；它们不属于
worker process/codec 内核。

`src/aichiver_site_package_sdk/` 提供 `ProcessUrlRequest/Result`、`FetchedResponse`、`CaptureRef`、`RenderResult`、
`FrontendActionRequest/Result`、typed URL state 和默认 hooks。package 只需要从 `site_package_sdk` 导入 public facade。

`src/aichiver/site_ai/authoring/` 保存 prompt、generation guide、clean-room reference、模板和生成流程；
`authoring/tools/catalog.py` 描述 authoring 工具，`authoring/preflight/` 只负责 host-owned 启动检查。
它们不参与在线 route/settlement。

`authoring/agents/supervisor.py` 只拥有 lease、turn 和 provider 调用边界；`session_driver.py` 拥有 validation/retry、deadline
与最终 session outcome；`failures.py` 拥有 supervisor error 和 host-sealed generation failure projection。三者使用直接叶子导入，
不从 `agents/__init__.py` 或旧 supervisor 路径 re-export。

`authoring/preflight/` 的规范 owner 是 `host.py`（cgroup、锁和进程 fixture）、`codex.py`（权限与 CLI canary）、
`filesystem.py`（外部能力面隔离）、`paths.py`（repo、Git 和 instruction ancestry）、`mcp.py`、`database.py`、
`providers.py` 与唯一聚合入口 `report.py`；execution startup 不导入这个 package。

`authoring/visibility/` 直接拥有 `models.py`（固定审计 schema）、`aggregate.py`（计数归一化与合并）、
`python_source.py`（AST/ContextVar provenance）、`credentials.py`（敏感赋值识别与 redaction）、`scan.py`
（值与源码树扫描）、`mcp.py`（host-proven MCP projection）和 `codex_rollout.py`（rollout/JSONL 边界审计）。
该目录没有二级 aggregate facade；内部消费者必须直接导入职责叶子。

## Capture、replay 与 execution gates

`src/aichiver/capture/` 只拥有在线获取与持久化：

- `persistence/` 将 capture models、serialization、writer、readback 和 graph verification 分开；
- `requests_capture/` 将 facade、direct/proxy transport 与 response stream 分开；
- `politeness/contracts.py` 定义接口，`postgres.py` 实现后端，`factory.py` 负责选择；
- `escalation/`、Playwright 和 network policy 保持各自的 transport owner。

`src/aichiver/replay/` 是只读回放域。`capture_lookup/` 拆分 query、selection、graph 与 validation；`rewriter/` 拆分
HTML、CSS、JavaScript 和 runtime injection；Memento、dependency index 与 replay interpretation 保持独立 leaf。

`src/aichiver/execution_gates/` 是唯一准入/gate owner：hard URL policy 在 `url_policy.py`，route context/model 在根 leaf，
`admission/` 拆 scope/selection/controller，`gates/` 拆 contract/model/quarantine/memory，PostgreSQL connection、latch、lease、
backend 和 transaction fence 位于 `gates/postgres/`。不存在旧 gate 目录或 re-export 入口。

## Package source layout

```text
scripts/site_packages/0/
├── router.py          # route(ctx, url)
├── lifecycle.py       # prepare(ctx), trial(ctx)
├── default_site.py    # 默认 fetch/discovery/archive handler
└── no_fetch_site.py   # blacklist 命中的 no-fetch handler

scripts/site_packages/_templates/{minimal,standard,full}/
└── optional handlers/periodic/frontend resources
```

package 内部文件任意命名；不要求通用 source manifest、编号 crawler、codec 配对、逐文件状态或 compatibility alias。`periodic.py:TASKS`
和 `frontend.py:handle` 是可选固定入口，其他实现文件完全由 package 所有。

## Frontend 与 tests

`frontend/` 是唯一 operator console 源码，构建产物位于 `src/aichiver/web/dist`。package frontend browser release 不放进
主项目静态目录；它由 release service 从 immutable materialized tree 提供。前端测试与 feature co-locate，位于
`frontend/src/features/**/test/` 和 `frontend/src/shared/test/`。

后端测试已建立 production ownership 镜像目录，只有根 `tests/__init__.py` 作为显式 support-module
namespace 锚点；子目录不使用 package marker，统一依赖 pytest `--import-mode=importlib` 收集，测试模块保留
`test_` 前缀：

```text
tests/
├── contract/                         # import、文档、SDK 和目录护栏
├── helpers/process_targets.py        # subprocess target，唯一全局 helper
├── integration/
│   ├── conftest.py                    # 真实 PostgreSQL fixtures 的唯一 owner
│   ├── api/routes/                    # 需要 DB 的 HTTP resource integration
│   ├── application/{artifact_storage,execution,learning,platform,review}/
│   ├── capture/、db/、execution_gates/、foundations/、replay/、storage/
│   ├── runtime/                       # worker target/spawn
│   └── site_ai/{authoring,runtime,workflow}/
└── unit/
    ├── api/routes/                    # HTTP route adapters
    ├── application/{archive,artifact_storage,domains,execution,learning,platform,review}/
    ├── capture/                       # transport、escalation、persistence
    ├── cli/、composition/、db/、execution_gates/
    ├── extract/、foundations/、g2_benchmarks/、learning/、parsing/、replay/、scheduler/、search/、storage/
    ├── site_ai/{authoring,extensions,package,runtime,source,template_tree,workflow}/
    └── site_package_sdk/
```

所有真实 PostgreSQL fixture 消费者已物理归入 `tests/integration/`；WP-17 的大聚合测试拆分、文档路径和
collection-rule 审计已完成。最终严格收集统一使用 `pytest --strict-markers --import-mode=importlib`，从测试路径即可判断
ownership，不能依赖冗长的 `test_site_ai_*` 文件名前缀。文档测试只校验规范入口和当前路径存在，不把历史日志当作运行契约。

## 放置规则

1. HTTP adapter 放 `api/`，跨模块编排放 `application/` 或明确 domain service。
2. 所有 concrete wiring 放 `composition/`；application 和 API 只依赖窄 protocol/facade。
3. 协调状态/CAS、source/release、workflow、authoring 和 trusted runtime 分别留在其职责目录。
4. Package 0 随主项目；非零 source truth 只在 bare Git。
5. package 内部文件不进入平台逐文件 registry，也不新增统一 manifest。
6. 新入口同步更新 mounted route inventory、architecture 和 contract tests。
7. 不为旧 API、旧 schema、旧 import 或旧目录保留 alias。
