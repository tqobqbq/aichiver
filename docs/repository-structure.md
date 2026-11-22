# 仓库结构说明

本文提供当前代码归属和导航，不维护逐文件注册表。产品与运行原则见[需求](requirements-and-framework.md)、
[架构](architecture.md)和[持久化原则](persistence-principles.md)。

## 顶层目录

| 路径 | 职责 |
|---|---|
| `src/aichiver/` | 应用入口、HTTP、数据库、调度、存储、发布和 package 执行 |
| `src/site_package_sdk/` | 唯一公共 SDK，宿主能力模块函数、当前调用事实、稳定 values、默认 hooks 与按需导出 |
| `scripts/site_packages/0/` | 随应用 deployment 发布的 Package 0 |
| `scripts/site_packages/knowledge/` | 共享通用 notes 与索引 |
| `scripts/` | 本机运维、authoring 辅助和数据处理入口 |
| `frontend/` | React/TypeScript/Vite 运维控制台及其测试 |
| `migrations/` | 唯一 `0001_fresh_schema` Alembic baseline |
| `config/` | 版本化非秘密策略 |
| `tests/` | 后端 unit、contract 与显式启用的 PostgreSQL integration |
| `benchmarks/g2/` | 独立 benchmark 和历史 sealed evidence，实现不进入生产 wheel |
| `local_experiments/site_ai/` | 本机真实模型实验 HTTP driver、round 冻结与 notes 控制器（Git 忽略） |
| `docs/` | 当前合同、运行指南及压缩历史记录 |

`local_experiments/`、`work/`、`benchmarks/results/` 等实验、运维与结果目录由 `.gitignore` 整体忽略，不进入 Git 或 wheel。
非零 package 的 bare Git、candidate、resources、runtime source export 与 current frontend 物化文件使用部署数据根，不属于主项目源码。
source export 可重建；非零 package 的 frontend 请求不自动补建缺失文件，current 物化文件须与数据库和 Git 协调备份。
Python cache、frontend dist、build 和测试缓存都是可重建产物。

## 应用与调用链

[src/aichiver/app.py](../src/aichiver/app.py) 是常驻服务资源 owner：serve lifespan 构造 AppResources，先取得
leadership，再启动共享 Runtime 与 resident coordinator，负责统一关闭。组装函数随 owner 放在
`src/aichiver/packages/factory.py`、`src/aichiver/authoring/factory.py` 和 `src/aichiver/crawl/learning/runtime.py`，
常驻服务不另建资源所有者；候选工具 `--validate` 的短命资源例外见本文末尾。

| 路径 | 职责 |
|---|---|
| `src/aichiver/config.py` | 部署 settings 与配置读取 |
| `src/aichiver/api/app.py` | 组装 FastAPI routes 与静态资源，接受 lifespan |
| `src/aichiver/api/deps.py` | 读取 app resources，提供普通请求 Session |
| `src/aichiver/api/` | HTTP 参数、业务调用、graph/currentness 验证和响应 |
| `src/aichiver/api/crawl/` | Frontier 与 crawl plan HTTP 路由 |
| `src/aichiver/api/packages/` | Package/source 运维路由及 Site-AI 路由聚合 |
| `src/aichiver/api/authoring/` | Jobs、candidate review、GLOBAL_NOTES 与 authoring policy HTTP 路由 |
| `src/aichiver/cli/` | 在线 operator HTTP 客户端及独立离线/维护命令 |
| `src/aichiver/crawl/coordinator.py` | Resident 调度与 workflow 线程，以及共享 control lock |
| `src/aichiver/crawl/frontier/` | 分层首抓、按 ID 的复抓 sweep、派发份额与 URL 后续结算 |
| `src/aichiver/crawl/periodic/` | Plan 选择、进程内 reservation 与 schedule-version CAS |
| `src/aichiver/crawl/capture_requests.py` | 显式 GET/POST 请求、确认延期后的重试与请求状态结算；手动模式仍由同一 coordinator 推进 |
| `src/aichiver/crawl/processing.py` | 共用处理结果/异常解释与 processing/fetch/apex 事实写入；事务提交由调用方负责 |
| `src/aichiver/crawl/analysis/` | 固定线性的 `process_page`：网页判断、解码、页面价值、reference/feature 提取和链接提交 |
| `src/aichiver/infra/postgres_locks.py` | PostgreSQL coordinator leadership |
| `src/aichiver/archive/writer.py` | 唯一第一方 CaptureWriter |
| `src/aichiver/archive/` | 归档查询、persistence、Artifact storage 与 replay |
| `src/aichiver/crawl/learning/` | Learning owner 组装、page reward、review、keyword/model 读取与 term mining |
| `src/aichiver/application/platform/` | Readiness、overview、display counts 与离线维护 |

API 不构造 Runtime 或 source repository；入口执行、Runtime 状态和 Stop 都使用同一 `AppResources.package_runtime`。
Package 业务在 package 中执行，普通 SDK 操作按阶段提交，processing/schedule 等后续结算留在对应调用处。
Operator routes 只暴露 seed、bounded topic/periodic run；manual capture 复用 archive endpoint。

## Package、Runtime 与 Authoring

Package 执行与 source 归属 `src/aichiver/packages/`，生成和 jobs 归属 `src/aichiver/authoring/`：

| 路径 | 职责 |
|---|---|
| `src/aichiver/packages/runtime.py` | 每 package 写调用 FIFO 与队外只读调用、process_url 并发额度、Cell LRU 软目标、drain、取消及 lifecycle 一次性 Cell |
| `src/aichiver/packages/cell.py` | 常驻 Cell 的启动、调用会话、停止监督、进程树清理和 Cell 内调用循环 |
| `src/aichiver/packages/template.py` | 预导入 runtime/SDK 的模板进程，按需 fork Cell 并返回 pidfd |
| `src/aichiver/packages/loader.py` | 固定入口真实 import、router select、批量 admission 与可选模块函数调用 |
| `src/aichiver/packages/environment.py`、`src/aichiver/packages/context/` | 每次调用的 Session/context/清理、原子激活事实、learning 与跨 package admission |
| `src/aichiver/packages/rpc.py`、`src/site_package_sdk/rpc.py` | 宿主唯一 endpoint 表与调用 token 检查；脚本侧 expose、client 与当前调用 |
| `src/aichiver/packages/contracts.py`、`src/aichiver/packages/failures.py` | 小型调用合同、错误类型与 fetch error kind 映射 |
| `src/aichiver/packages/factory.py` | 宿主共享资源、生产 RunEnvironment 与 HTTP apex quota 预约 |
| `src/aichiver/packages/frontend/` | Current revision 检查、静态树物化与当前 browser bytes |
| `src/aichiver/packages/source/` | Bare Git、candidate workspace、reachability refs、commit export 和 current reader |
| `src/aichiver/packages/contract.py`、`src/aichiver/packages/layout.py` | 固定文件合同、部署数据路径与进程内 package lock |
| `src/aichiver/packages/deletion.py` | 同步删除的数据库事实 |
| `src/aichiver/packages/console/` | 运维界面的 package/job/source 查询与操作 |
| `src/aichiver/authoring/service.py`、`src/aichiver/authoring/llm.py` | AuthoringService 与 LLMAdapter |
| `src/aichiver/authoring/jobs.py`、`src/aichiver/authoring/store.py` | Workflow 状态机、review 与 AuthoringJobRepository |
| `src/aichiver/authoring/generation/`、`src/aichiver/authoring/preflight/` | Prompt、生成输入与 authoring 可用性检查 |
| `src/aichiver/authoring/global_notes.py` | 正式 GLOBAL_NOTES AUTO/MANUAL |
| `src/aichiver/authoring/adapters/` | Codex / Claude CLI adapter：每个 turn 直接运行本机 `codex exec` / `claude --print` |
| `src/site_package_sdk/template_tree/` | HTML template 归纳、抽取、render 和 drift 检查 |

公共 SDK 位于 `src/site_package_sdk/`，默认站点基类在 `site.py`，当前调用事实在 `current.py`。
宿主能力模块用 `f = expose("name")` 声明函数，`rpc.py` 统一调用并绑定当前调用，导入不连接；不生成 `.pyi`。
Package 可直接导入内部模块，但稳定 API 只由 SDK 明确提供。

Package 0 的 `router.py` 导出 `select(url, function_name, kwargs)`，`lifecycle.py` 导出 `prepare/trial`；
其余源码和可选 frontend/periodic 的示例见[package 目录](examples/route-package-tree.md)。不再维护 standard/minimal/full
模板，也不把 package 内部文件放入平台 registry。

## 数据、网络与文件

`src/aichiver/db/` 拥有 ORM models、codebooks、Session factory、bootstrap、角色、建库与显式重建。
`src/aichiver/db/models/` 保留内聚子包，`models/__init__.py` 聚合 metadata；`db/schema.py` 是迁移与测试共用的建表入口，
`db/reset.py` 负责显式重建；生产不扫描 schema 漂移，修改定义后按当前代码重建。数据库维护互斥位于 `src/aichiver/infra/database_maintenance.py`，
通用持久文件原语位于 `src/aichiver/infra/durable_fs.py`：可信文件树使用临时文件、fsync、rename 与父目录 fsync，
不使用文件锁、ready marker，也不逐层验证发布树的 inode/fingerprint。

`src/aichiver/infra/process/` 拥有进程树/cgroup 生命周期；`src/aichiver/infra/http.py` 与 `src/aichiver/infra/browser.py`
拥有宿主共享 HTTP/browser 资源及每次调用的视图。`src/aichiver/capture/` 保留请求/响应类型、request cost 与 apex politeness；
request identity 位于 `src/aichiver/request_identity.py`。URL 规范化、PSL 与完整 identity 投影统一在 `src/aichiver/url_identity.py`；
批量 URL/domain/state 持久化和单条 GET/POST 查找创建统一在 `src/aichiver/db/url_persistence.py`，不由 artifact 或 run context 层拥有。
Capture 写入与 graph 验证位于 `src/aichiver/archive/persistence/`；写入后不再整图读回自证。

`src/aichiver/archive/artifacts/` 拥有唯一 `LocalArtifactStorage`、packfile durability 和 storage health；context 调用唯一 CaptureWriter。
内部 byte API 直接使用 packed Artifact ID 与长度，不经过字符串 locator 或通用 storage Provider/Protocol。
`src/aichiver/archive/replay/` 拥有离线 replay 编排及 HTML/CSS/JavaScript 重写。

`src/aichiver/learning/` 保留特征、模型、checkpoint、discovery policy 与 adaptive scheduling 等纯算法；
`src/aichiver/crawl/learning/` 持有应用编排和 Runtime 组装，可变模型仍由 AppResources 唯一拥有。
跨领域且无状态 owner 的 identity、JSON、数值和 deadline 原语放在 `src/aichiver/` 的明确命名 leaf 中。

## 实验、前端与测试

`local_experiments/site_ai/server.py` 复用正式 serve lifespan，resource factory 在 coordinator 启动前冻结 round 输入。
实验 driver 只请求 HTTP，跨轮 notes 控制器读取完整证据后原子替换下一轮 baseline；生产 `src/` 不导入实验控制器。
`local_experiments/site_ai/pixiv/` 顶层保留参数化运行、复核和报告入口；一次性 `rNN` 脚本集中在
`historical_scripts/`，仅保留当轮复现线索及原验收判断，不作为当前工具入口或回归测试。

运维前端源码位于 `frontend/`，构建到 `src/aichiver/web/dist`。package frontend 的 immutable bytes 放在部署数据根中，
不进入运维前端产物。前端测试与 feature/source colocate，由 `make frontend-test` 运行。

后端使用 `tests/unit/`、`tests/contract/`、`tests/integration/`，依照被测职责组织。默认 pytest 排除 integration；
真实数据库测试显式启用并创建隔离测试库。候选审核快照与脚本作者沙盒的产品回归位于 `tests/integration/authoring/preview/`，物理快照用例需配置专用 Btrfs 测试卷。SDK 帮助、HTML 诊断和编写示例在 `tests/unit/authoring/` 中验证。实验控制器测试随各自驱动保留。测试 helper 留在 tests，文档测试核对稳定入口和路径，不保护旧行文、内部类名或数量。

## 职责图与实际文件组织

Runtime 重构已在行为完成门通过后独立迁移路径、import 和导航，记录见
[Runtime 历史](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md)。CLI、`db.models`、package `context/`
与 `source/` 保留内聚子包；组装函数进入对应 owner，不创建转发模块。第二轮合并已落实到当前路径，
实施与验证记录见[第二轮精简审计](2026-09-24-second-simplification-audit-and-decisions.md#5-执行阶段与状态)。

候选工具 `scripts/site_ai_authoring_candidate_tool.py --validate` 通过
`src/aichiver/authoring/candidate_validation.py` 创建短命独立 Runtime/HostResources，保留模型回合内真实预验证。
它不创建第二个 coordinator 或 learning owner；统一资源需要另行比较方案并验证。
