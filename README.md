# Aichiver

面向论坛、博客和个人站点的 Python-first 归档爬虫平台。系统以 PostgreSQL 记录最小身份、调度和协调
事实，以受治理的 Site-AI package 承载站点特化逻辑；candidate经过rollback型`prepare + trial`和人工
审核后才发布。

README 只提供入口和导航，不是需求或架构的独立权威来源。

## 三条主线

1. **网页保存**：显式保存 archive capture 与 Artifact，并通过只依赖存储数据的路径回放。
2. **主题 frontier**：target package 通过 `can_admit_url` 决定发现准入，已入表 URL 按 `get_urls.id` 做可恢复轮转扫描；
   learning/adaptive 机制已接线，但版本化 policy 当前为 `mode: disabled`，所以线上仍使用 pure-ID fallback。
3. **Site-AI**：生成或修改完整package，在同一transaction中验证`prepare + trial`并rollback，人工接受后
   才commit、正式prepare和激活。

共同原则是“package 能力最大、平台主线最小”：领域抓取、持久化、渲染、周期任务和可选前端属于 package；
平台负责身份、调度、治理、trusted operation 生命周期和最小事实面。

运行时按四个独立平面组合，而不是一个可穿透的 Site-AI service graph：

- **execution**只执行数据库指定的current package revision，提供显式归档、frontier、periodic、render和frontend；
- **governance**拥有candidate Git revision、validation/activation、workflow、review、commit export和deletion；
- **authoring**拥有provider、agent、普通CLI、正式数据库完整SQL、原packfile、文件、网络、preflight和generation，可独立不可用；
- **learning** 在 coordinator 进程中由 policy-driven singleton 拥有三族模型、只读 worker RPC、known-COMMIT 更新、checkpoint、
  fast-feedback 与 adaptive sweep 组合；API 进程仍使用不持有 live model 的 disabled lifecycle slot。当前 policy 为 disabled，
  coordinator 因而也不构造 model/checkpoint/lane state。

`/api/readiness` 和 Overview 分别报告四个 API 平面；`/api/topic-review/status` 只读取 policy、committed checkpoint manifest
和 durable sweep row，不查询 live coordinator。authoring/provider/preflight 失败不会把 current package execution 判为不可用；
learning disabled 是明确配置状态，不表示机制缺失、已经训练或含混的 degraded execution。

## 当前实现摘要

- 当前事实基线是本地 dirty working tree，包括未提交和未跟踪的实现；不能只从 `HEAD` 推断现状。
- 项目数据库只支持 PostgreSQL 18，不维护其他数据库方言；本机 Python 3.11+ 是当前运行方式，Docker /
  Compose 不是运行前提。
- 对外 HTTP 面以 `src/aichiver/api/app.py` 实际挂载的 router 为准。
- 未实现的通用控制面已经端到端退役：不存在 `/api/executions/*`、`/api/settings/*`、`/api/tables/*`、
  `/api/human-labels/*` 或 `/api/search`。归档查询使用 `/api/archive/urls` 与 `/api/archive/history`；审核只保留
  Site-AI job review 和 `/api/topic-review/*`。
- Alembic唯一baseline/head是`0001_fresh_schema`；项目不提供旧库upgrade、backfill或兼容路径。
- `get_urls` 是 GET frontier 事实表；`post_urls` 是 fire-once POST 端点注册表。
- GET 调度始终按 ID 升序扫描并持久化 `fixed_tail/threshold_round/urgency_policy_version`。当前 disabled policy 注入
  pure-ID high-recall policy，因此不按 `score/uncertainty` 软跳过；启用 `active` 后才使用 adaptive urgency gate。
- public `FeatureVector/LearningPrediction`、completed-only `page_reward`、三族 weighted-FTRL ensemble、独立 checkpoint、
  bounded worker RPC、完整 HTML discovery helper、fast-feedback ticket/frame、normal admission/fast override 和 adaptive sweep
  已进入 production composition。`config/topic-learning-policy.json` 仍为 disabled，所以模型预测、在线更新、learning admission、
  fast dispatch 与 adaptive ordinary gate 当前均不改变 production 行为。
- 真实 train/validation/frozen-test 数据尚未建立或冻结；F0 与 Gate A–E 均未评估，不能从代码存在或 unit/contract test
  推断 learning rollout 已通过。
- apex以current/pending/waiting协调package；current默认active package`0`且NOT NULL。package状态只有
  `updating/active`。
- 固定package入口是`router.py:route(ctx, url)`与`lifecycle.py:prepare/trial`；route返回带
  `can_admit_url/process_url/render` typed surface的handler。可选`periodic.py:TASKS`和`frontend.py:handle`
  不经过router；内部文件不要求编号、manifest或codec配对。
- package在fully trusted disposable worker中运行，可直接使用应用DSN、网络、文件、内部模块和subprocess；
  standard context是root transaction convenience，不是权限边界。
- Package 0直接随主项目Git/deployment运行；非零package共用bare`packages.git`，数据库
  `site_ai_packages.current_commit_oid`是current revision唯一真相，Git ref只保持object reachable。candidate使用commit OID，
  不保留accepted ref、runtime pointer、PackageTree或tree digest。
- Authoring直接连接正式项目数据库并拥有应用级完整SQL；不使用只读、round-local、disposable database或自定义Site-AI MCP/tool
  broker。普通fetch默认零内容持久化，只有package或Authoring显式操作才写frontier、Artifact、archive capture或业务表。
- 运维控制台源代码位于 `frontend/`，使用 React、TypeScript 和 Vite；构建结果写入 `src/aichiver/web/dist/` 并由 FastAPI 挂载。
  `make frontend-build/dev/test` 共享由 lockfile 驱动的安装 stamp，只在依赖变化时执行 `npm ci`。
- API route、application use case、数据库、capture/replay 和前端 feature 已按 owner 分组；所有真实 PostgreSQL fixture
  消费者已归入 integration，WP-17 的聚合测试拆分和 collection-rule 审计已完成。生产代码不存在旧 import shim、双目录入口或兼容 facade。
- `site_package_sdk` 是 package 作者使用的稳定 facade，其 public surface 直接复用 `aichiver_site_package_sdk` 的 canonical
  `__all__`，不维护第二份导出清单。G2 benchmark/evidence 位于顶层 `benchmarks/g2`，不进入 production source 或 wheel。
- `dist/`、`build/`、`*.egg-info/`、Python/pytest cache、`*.tsbuildinfo` 和 frontend dist 都是可重建生成物，不属于源码事实；
  清理后按需由安装、构建或测试命令重新生成。
- 项目不提供 WARC / WACZ，不实施页面正文去重、`content_signature`、SimHash 或 duplicate reward，也不添加 GitHub Actions。

实现与明确需求之间的差距集中记录在 `docs/current-state-and-architecture-debt.md`，不能用当前代码反向改写需求。

## 文档权威与角色

发生冲突时按以下顺序解释：

1. `docs/requirements-and-framework.md`：产品需求和明确约束
2. `docs/architecture.md`：当前 as-built 运行时架构
3. `docs/persistence-principles.md`：持久化边界与数据语义
4. `docs/repository-structure.md`：代码归属和目录导航

现行说明按职责分组：

- `docs/review-decisions.md`：已确认决定的精简登记，不另造一套架构
- `docs/current-state-and-architecture-debt.md`：dirty working tree 的实现事实、已确认但尚未落地的差距和证据缺口
- `docs/open-questions.md`：尚未批准的研究方向；已确认但未实现的要求不能转移到这里
- `docs/site-ai-package-runtime-contract.md`：Site-AI package/runtime 细化契约与 operation recovery matrix
- `docs/script-runtime.md`、`docs/script-authoring.md`：运行权限边界与 package 编写指南
- `docs/security.md`、`docs/rollout.md`：安全边界与发布治理
- `docs/setup-local.md`、`docs/productization-readiness.md`、`docs/operator-console.md`：本机部署、发布检查和运维操作
- `docs/g1-single-url-archive.md`、`docs/g2-topic-frontier-loop.md`、`docs/g4-integrated-run-topic.md`：三条运行路径的领域说明
- `docs/learning-link-value-and-adaptive-frontier-design.md`：主线二已实现机制的产品语义与仍受 gate 控制的 activation 边界
- `docs/learning-link-value-and-adaptive-frontier-execution-plan.md`：机制实施状态、尚缺的数据/F0/rollout 证据与验收清单
- `docs/persistence-density-decisions.md`：当前 PostgreSQL 密度、ID、Sweep、Replay 与 Artifact locator 详细契约
- `docs/2026-08-27-maximal-schema-and-code-deletion-decisions.md`：本轮极限删减的最终取舍与用户覆盖决策；涉及 schema 删除/保留边界时优先于更早日期的审计候选

生成或参考材料不独立定义产品：

- `docs/api-route-inventory.md`：由当前 `app.routes` 生成的 mounted API 清单
- `docs/examples/route-package-tree.md`：非强制 package tree 示例
- `docs/worker-isolation-matrix.md`：运行契约的检查矩阵
- `docs/template-tree-codec-contract-reference.md`：可选 codec 格式参考

带日期的执行记录、迁移方案和实验日志不具有规范效力：

- `docs/persistence-density-execution-plan.md`：2026-08-14～15 持久化改造、备份、benchmark 与发布门证据
- `docs/2026-08-27-maximal-schema-and-code-deletion-execution-plan.md`：2026-08-29 极限删减实施记录、最终 fingerprint、WP9 并发证据与 WP13 回滚证据
- `docs/2026-08-28-post-audit-orphan-cleanup-execution-plan.md`：孤儿代码/空文件审计收尾、保留决定登记与物理删除验收记录
- `docs/code-file-relayout-execution-log.md`：2026-08-18～19 代码重排的唯一历史摘要与检查点
- `docs/site-ai-package-runtime-history.md`：原 Site-AI SDK/runtime 混合方案的日期性实施摘要
- `docs/site-ai-authoring-cli-progressive-disclosure-plan.md`：已被 fresh Authoring 合同取代的候选架构与真实模型实验日志
- `docs/research-index.md`：其余研究与历史材料索引

`docs/site-ai-package-sdk-design-and-execution-plan.md`、`docs/code-file-relayout-plan.md` 和
`docs/code-file-relayout-execution-plan.md` 只保留兼容旧链接的导航，不再维护正文。

明确 owner 决定优先保留。发现它与主文档冲突时，应先更新需求或决定登记并记录实现债务，不得静默删除或按代码现状覆盖。

## 代码入口

- `src/aichiver/composition/`：execution、learning、governance、authoring 生命周期和 API/coordinator 组合根
- `src/aichiver/application/`：archive、execution、learning、platform、review 等窄用例
- `src/aichiver/api/`：FastAPI adapter 与按 feature 分组的 routes
- `src/aichiver/db/`：ORM、codebook、session、bootstrap 与 schema-status leaf
- `src/aichiver/capture/`、`src/aichiver/replay/`：采集/持久化与只读回放
- `src/aichiver/execution_gates/`：global/package execution gate、准入和 transaction fence
- `src/aichiver/site_ai/`：package primitives、source/cache、workflow、authoring 和 trusted operation runtime
- `src/aichiver_site_package_sdk/`、`src/site_package_sdk/`：SDK实现与package-facing facade
- `scripts/site_packages/0/`：跟随主项目Git的默认package
- 非零package bare Git/runtime roots：由部署配置管理，不是主项目源码目录
- `frontend/`：运维控制台源代码
- `tests/`：按 production ownership 分组的 unit、contract 和 opt-in integration tests；外部环境证据缺口见 current-state 文档

## 本机运行

前置条件：Python 3.11+、PostgreSQL；构建控制台时另需 Node.js/npm。

常用入口：

```bash
make local-install
make local-migrate
make local-bootstrap
make local-readiness
make local-serve
```

主题爬取与检查：

```bash
make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"
make local-schema-drift-check
make local-gate
```

控制台开发与验证：

```bash
make frontend-build
make frontend-dev
make frontend-test
```

以上目标会在 `frontend/package.json` 或 lockfile 变化时自动运行一次 `npm ci`，无需先手工执行安装目标。

完整配置、数据库初始化和数据清理警告见 `docs/setup-local.md`。
