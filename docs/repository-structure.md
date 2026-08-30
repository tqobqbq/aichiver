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
| `scripts/site_packages/0/` | 默认 package `0`，属于主项目 deployment source |
| `scripts/site_packages/_templates/` | minimal/standard/full package authoring 模板 |
| `migrations/` | 唯一 fresh Alembic baseline，当前 head 为 `0001_fresh_schema` |
| `tests/` | unit、contract、PostgreSQL integration、frontend 和文档测试 |
| `benchmarks/g2/` | 不进入 production wheel 的 G2 benchmark 与 sealed evidence 实现 |
| `config/` | 版本化非秘密运行策略 |
| `local_experiments/` | gitignored、host-only 的真实模型/站点实验；生产代码不得 import，胜出的通用能力才迁入 `src/` 或 `scripts/` |
| `docs/` | 当前需求、架构、authoring 指南和明确标为历史的研究记录 |

非零 package 的 bare Git、authoring workspace 和 commit-addressed runtime/frontend cache 根由部署设置决定，不是普通源码目录，
也不进入主项目 Git。
`benchmarks/g2/` 已物理迁出 `src/aichiver`，只由 benchmark scripts 和对应测试导入；production runtime 不得 import 它，
setuptools 只从 `src/` 发现 package，因此 benchmark 不进入 wheel。
Python/pytest cache、`*.tsbuildinfo`、frontend dist、`dist/`、`build/` 与 `*.egg-info/` 均为 ignored、可重建生成物。

`src/aichiver/` 根级只放真正跨平面、无状态所有权的窄 foundation leaf，例如 `strict_json.py`、`fixed_point.py`、
`monotonic_deadline.py`、`artifact_identity.py`、`capture_identity.py` 和 URL/request identity。调用层自己的 body/collection 上限、
错误 kind、事务与 capability 检查不得下沉为通用 helper；不新增含混的 `utils.py`。

## Composition、API 与 application

`src/aichiver/composition/` 是唯一依赖组装层：

- `status.py`、`lifecycle.py` 定义 execution、learning、governance、authoring 的独立状态和生命周期；
- `execution.py` 只组合 DB-current/Package 0 deployment execution；`governance.py` 组合 workflow/review/activation；
- `authoring.py` 组合 preflight 与 concrete generator；`learning.py` 只构造 API 进程 status-only 的 disabled slot；
- `coordinator_learning.py` 拥有 policy-driven model families、checkpoint、feedback 与只读 RPC handler；
- `api.py` 原子管理四个 API slot，`coordinator.py` 是唯一取得 leadership 并构造 mutable learning singleton 的组合入口；
- `package_inputs.py` 只共享一次底层 layout/source graph，不对 HTTP handler 暴露 repository/session/worker。

`src/aichiver/api/app.py` 只定义接收已组合 `ApiRuntime` 的 HTTP adapter；`api/lifecycle.py` 管理注入 runtime 的
FastAPI lifespan。`src/aichiver/composition/api_application.py` 是规范 ASGI 入口，负责把 `composition/api.py` 的四个
runtime slot、frontend/render 与 background maintenance 原子绑定到 application。
`src/aichiver/api/` 其余模块只负责参数、依赖、service 调用、graph validation 和响应编码：

- `routes/archive/`、`site_ai/` 与 `routes/learning/topic_review.py` 分别拥有 archive、Site-AI governance 和 topic review HTTP 面；
- captures、crawl plans、domains、frontend、frontier、overview、package render、readiness 与 replay 保持单一窄 route 文件；
- `inventory.py`、`pagination.py` 分别拥有 mounted route inventory 和 keyset primitive。

不存在 executions、settings、tables、generic human-label 或 generic search router。Archive 搜索只通过
`/api/archive/urls` 和 `/api/archive/history`；review 只通过 Site-AI job review 与 topic review 暴露。

静态 operator frontend 只读取构建产物；package frontend 只读取 commit-addressed immutable browser bytes。API route 不构造
repository、worker、source store、model 或 agent，也不取得 coordinator leadership。

`src/aichiver/application/` 保存跨领域编排：

- `execution/frontier/`：GET ID-watermark coordinator 与 worker pool；
- `execution/periodic/`：package-owned periodic selection/settlement；
- `execution/coordination/`：leadership 与运行协调；
- `archive/service.py`、`capture.py`：显式 archive capture；`archive/replay.py`：capture replay worker 编排；
- `archive/queries.py`：archive 只读查询；
- `artifact_storage/`：artifact cleanup、health 和 inventory；
- `platform/`：bootstrap、配置、readiness 和 overview；
- `domains/`、`learning/`、`review/`：各自的窄用例服务。

HTTP handler 不承载 package 业务，ORM model 不复制 workflow 状态机。

`src/aichiver/learning/model/` 按 checkpoint、families、ensemble、FTRL、calibration 和 schemas 分 leaf 所有；根
`__init__.py` 只是 marker，不提供 eager barrel。production、benchmark 和 tests 都直接导入真实 owner。
`src/aichiver/storage/factory.py:ArtifactStorageProvider` 只为显式 operation/service lifecycle 惰性持有一个 byte storage；它不是
全局 service locator。Artifact fsync pending state 仍由 `storage/local_backend.py` 绑定 SQLAlchemy Session。

## Database

`src/aichiver/db/` 聚合 ORM metadata、bootstrap、codebook、session、schema status 和 fresh models。`models/__init__.py` 是唯一 ORM 聚合入口，模型按职责拆在：

- `models/site_ai.py`：package ID/active/current commit、apex current/pending/waiting 和 frontend registration/release facts；
- `models/frontier.py`：canonical domains/URLs、URL state、sweep 和 package-owned `crawl_plans`；
- `models/captures.py`：显式 GET/POST capture 与 Artifact 关系；
- `models/console.py`：当前 Site-AI job 与 review 所需事实；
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
- `execution_entrypoint.py`：普通 worker 的默认 target，只组合DB-current/Package 0 deployment execution graph；
- `governance_entrypoint.py`：governance worker 的显式 target，是 child process 中唯一可组合 candidate validation/activation graph 的入口；
- `production.py`：只接受DB-current commit或Package 0 deployment revision的execution operation runtime；
- `governance.py`及其窄resolver：candidate validation、activation与冻结commit resolver；
- `operation_graph.py`：两种 operation runtime 共用的 operation-local direct context/settlement graph；
- package registry/current resolver：route registry、DB current commit与operation-local revision pin；
- `context/`：database、HTTP、browser、archive、URL、package 和 control 的同进程 direct adapters；
- `settlement/`、`recovery.py`：operation-specific CAS 与 unknown/recovery；
- `render.py`、`frontend/`：package render 和 revision-addressed frontend action；
- `validation.py`：candidate `prepare -> trial -> rollback`。

`runtime/context/`、`runtime/settlement/` 与 `workflow/store/` 的 `__init__.py` 仅为 package marker；production 和 tests
都直接导入职责 leaf，不维护 tests-only re-export barrel。

`src/aichiver/composition/api.py` 组合 API 进程的四个独立 lifecycle slot；
`src/aichiver/composition/execution.py`、`learning.py`、`governance.py`、`authoring.py` 分别拥有各自的生产组合根。
`site_ai/runtime` 不再反向组合 authoring 或 API lifecycle。

`src/aichiver/site_ai/package/`只拥有package contract、少量layout、durability、asset lock、delete intent和package-local errors。
`package/tree.py`以及所有`PackageTree`、tree digest、stable tree capture和snapshot职责全部删除；静态contract直接读取Git commit
export目录。`src/aichiver/site_ai/`根目录只有package marker，不保留旧入口alias或聚合facade。

`src/aichiver/site_ai/source/`只拥有单一`packages.git` repository、job/revision reachability refs和commit-addressed runtime export：

- `repository/`：Git process、job refs、immutable revision refs和maintenance；
- `exports/`或等价leaf：按commit OID创建/读取可重建runtime目录；
- 不再保留`candidates/`自定义snapshot store、accepted ref publication、release pointer、tree digest或三方recovery。

数据库`site_ai_packages.current_commit_oid`是非零package current source owner。Package 0直接属于主项目deployment，不进入该source
store；不存在第二套candidate snapshot、accepted publication、release pointer或tree integrity owner。
`src/aichiver/site_ai/workflow/` 拥有 durable state、store、runner/reconciler、review/feedback 和 package-wide delete；它只通过
generator、operation executor、backend probe 与 cleanup protocol 调用 authoring/runtime，不 import composition root。

`src/aichiver/site_ai/extensions/` 放置 frontier、periodic、frontend 和 blacklist 等 package 语义扩展；它们不属于
worker process/codec 内核。

`src/aichiver_site_package_sdk/` 提供 `ProcessUrlRequest/Result`、`FetchedResponse`、`CaptureRef`、`RenderResult`、
`FrontendActionRequest/Result`、typed URL state 和默认 hooks。package 只需要从 `site_package_sdk` 导入 public facade。

`src/aichiver/site_ai/authoring/`保存prompt、generation guide、clean-room输入选择、provider/session状态机和普通CLI invocation。
模型直接使用正式数据库完整SQL、原packfile、普通candidate文件、shell/Python、网络和代理；目录中不存在`authoring/mcp/`、旧tool
broker、Artifact/Apex投影、draft-file MCP或giant catalog。仅当上游CLI物理上不能直连时才允许不改变权限的最小adapter。
`authoring/preflight/`只检查真实provider/CLI/process可用性，不构造权限收窄或数据保密层。authoring不参与在线route/settlement。

`authoring/agents/supervisor.py` 只拥有 lease、turn 和 provider 调用边界；`session_driver.py` 拥有 validation/retry、deadline
与最终 session outcome；`failures.py` 拥有 supervisor error 和 host-sealed generation failure projection。三者使用直接叶子导入，
不从 `agents/__init__.py` 或旧 supervisor 路径 re-export。

`authoring/preflight/` 的规范 owner 是 `host.py`（cgroup、锁和进程 fixture）、`codex.py`（权限与 CLI canary）、
`filesystem.py`（外部输入/跨轮污染审计）、`paths.py`（repo、Git 和 instruction ancestry）、`database.py`、`providers.py` 与唯一聚合入口
`report.py`；execution startup 不导入这个 package，preflight不注册自定义MCP server。

`authoring/visibility/`只保留跨轮评测污染和普通日志/review最小化真正需要的审计；内部消费者直接导入职责leaf，不为旧MCP投影、
credential hiding或tests-only facade保留wrapper。

`authoring/review/`只有package marker和唯一owner `proposals.py`。该leaf拥有claim-epoch共享draft、validation后四元绑定seal、
transaction-bound显式inspect/promote、approved digest CAS以及跨轮/terminal discard；不保留按asset、budget、knowledge、path或snapshot
拆出的旧review helper。

## Capture、replay 与 execution gates

`src/aichiver/capture/` 只拥有在线获取与持久化：

- `persistence/` 将 capture models、serialization、writer、readback 和 graph verification 分开；
- `requests_capture/` 将 facade、direct/proxy transport 与 response stream 分开；显式 per-request `proxy_url` 也只属于这一 transport 路径；
- `politeness/contracts.py` 定义接口，`postgres.py` 实现后端，`factory.py` 负责选择；
- Playwright/browser 与 network policy 保持各自 owner；集中 proxy-pool/session 运行面已物理删除。

`src/aichiver/replay/` 是只读回放域。`capture_lookup/` 拆分 query、selection、graph 与 validation；`rewriter/` 拆分
HTML、CSS、JavaScript、rewrite decision 和 runtime injection。项目不维护无 consumer 的 dependency index。

`src/aichiver/execution_gates/` 是唯一准入/gate owner：route context/model 在根 leaf，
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
└── optional handlers/periodic/frontend.json/frontend.py/frontend resources
```

package 内部文件任意命名；不要求通用source manifest、编号crawler、codec配对、逐文件状态或compatibility alias。
`periodic.py:TASKS`和`frontend.py:handle`是可选固定入口；source根可选strict`frontend.json`只声明`name/static_root`，缺失即不注册。
registration纯解析自exact source，不由lifecycle mutation或额外job字段提供。其他实现文件完全由package所有。

## Frontend 与 tests

`frontend/` 是唯一 operator console 源码，构建产物位于 `src/aichiver/web/dist`。package frontend browser bytes 不放进
主项目静态目录；它由frontend cache从commit-addressed source确定性物化到immutable revision directory。前端测试与 feature co-locate，位于
`frontend/src/features/**/test/` 和 `frontend/src/shared/test/`。
`make frontend-build/dev/test` 依赖 lockfile-aware install stamp：仅在 `package.json` 或 lockfile 变化时执行 `npm ci`，
不会在每次目标调用时重复安装。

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
    ├── capture/                       # transport、persistence
    ├── cli/、composition/、db/、execution_gates/
    ├── extract/、foundations/、learning/、parsing/、replay/、scheduler/、storage/
    ├── site_ai/{authoring,extensions,package,runtime,source,template_tree,workflow}/
    └── site_package_sdk/
```

所有真实 PostgreSQL fixture 消费者已物理归入 `tests/integration/`；WP-17 的大聚合测试拆分、文档路径和
collection-rule 审计已完成。最终严格收集统一使用 `pytest --strict-markers --import-mode=importlib`，从测试路径即可判断
ownership，不能依赖冗长的 `test_site_ai_*` 文件名前缀。文档测试只校验规范入口和当前路径存在，不把历史日志当作运行契约。

## 放置规则

1. HTTP adapter 放 `api/`，跨模块编排放 `application/` 或明确 domain service。
2. 所有 concrete wiring 放 `composition/`；application 和 API 只依赖窄 protocol/facade。
3. 协调状态/CAS、source/cache、workflow、authoring 和 trusted runtime 分别留在其职责目录。
4. Package 0 随主项目；非零 source object只在bare Git，current revision选择只在数据库。
5. package 内部文件不进入平台逐文件registry，也不新增统一manifest；`frontend.json`只承担可选frontend descriptor。
6. 新入口同步更新 mounted route inventory、architecture 和 contract tests。
7. 不为旧 API、旧 schema、旧 import 或旧目录保留 alias。
