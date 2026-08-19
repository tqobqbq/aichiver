# Aichiver

面向论坛、博客和个人站点的 Python-first 归档爬虫平台。系统以 PostgreSQL 记录最小身份、调度和协调
事实，以受治理的 Site-AI package 承载站点特化逻辑；candidate经过rollback型`prepare + trial`和人工
审核后才发布。

README 只提供入口和导航，不是需求或架构的独立权威来源。

## 三条主线

1. **网页保存**：显式保存 archive capture 与 Artifact，并通过只依赖存储数据的路径回放。
2. **主题 frontier**：按 `get_urls.id` 做可恢复的轮转扫描，在发现阶段使用主题相关性准入；在线训练与 fast-feedback 仍保持未激活。
3. **Site-AI**：生成或修改完整package，在同一transaction中验证`prepare + trial`并rollback，人工接受后
   才commit、正式prepare和激活。

共同原则是“package 能力最大、平台主线最小”：领域抓取、持久化、渲染、周期任务和可选前端属于 package；
平台负责身份、调度、治理、trusted operation 生命周期和最小事实面。

运行时按四个独立平面组合，而不是一个可穿透的 Site-AI service graph：

- **execution** 只执行 accepted/current package，提供显式归档、frontier、periodic、render 和 frontend；
- **governance** 拥有 candidate、validation/activation、workflow、review、publication 和 deletion；
- **authoring** 拥有 provider、agent、MCP、tool broker、preflight 和 generation，可独立不可用；
- **learning** 当前固定使用 `DisabledLearningRuntime`，不加载模型、不 predict/update，也不创建 fast-feedback lane。

`/api/readiness` 和 Overview 分别报告四个平面。authoring/provider/preflight 失败不会把已接受 package 的 execution
判为不可用；learning disabled 是明确状态，不是“已经训练”或含混的 degraded execution。

## 当前实现摘要

- 当前事实基线是本地 dirty working tree，包括未提交和未跟踪的实现；不能只从 `HEAD` 推断现状。
- 项目数据库只支持 PostgreSQL，不维护 SQLite 方言兼容；本机 Python 3.11+ 是当前运行方式，Docker /
  Compose 不是运行前提。
- 对外 HTTP 面以 `src/aichiver/api/app.py` 实际挂载的 router 为准。
- Alembic唯一baseline/head是`0001_fresh_schema`；项目不提供旧库upgrade、backfill或兼容路径。
- `get_urls` 是 GET frontier 事实表；`post_urls` 是 fire-once POST 端点注册表。
- GET 调度保持 id-watermark sweep：按发现顺序扫描，不按 `topic_score` 重排；主题分只控制发现准入。
- G2主题特征只读取静态DOM文本和有限结构，不读取URL、host、path、query、title或aria，也不计算
  CSS/hidden/computed visibility。
- apex以current/pending/waiting协调package；current默认active package`0`且NOT NULL。package状态只有
  `updating/active`。
- 固定package入口是`router.py:route(ctx, url)`与`lifecycle.py:prepare/trial`；route返回带
  `can_admit_url/process_url/render` typed surface的handler。可选`periodic.py:TASKS`和`frontend.py:handle`
  不经过router；内部文件不要求编号、manifest或codec配对。
- package在fully trusted disposable worker中运行，可直接使用应用DSN、网络、文件、内部模块和subprocess；
  standard context是root transaction convenience，不是权限边界。
- 非零package共用独立bare Git，每包有accepted ref；只有人工accept产生commit。普通fetch默认零内容
  持久化，只有package显式调用才写frontier、Artifact、archive capture或业务表。
- 运维控制台源代码位于 `frontend/`，使用 React、TypeScript 和 Vite；构建结果写入 `src/aichiver/web/dist/` 并由 FastAPI 挂载。
- API route、application use case、数据库、capture/replay 和前端 feature 已按 owner 分组；所有真实 PostgreSQL fixture
  消费者已归入 integration，WP-17 的聚合测试拆分和 collection-rule 审计已完成。生产代码不存在旧 import shim、双目录入口或兼容 facade。
- 项目不提供 WARC / WACZ，不实施页面正文去重、`content_signature`、SimHash 或 duplicate reward，也不添加 GitHub Actions。

实现与明确需求之间的差距集中记录在 `docs/current-state-and-architecture-debt.md`，不能用当前代码反向改写需求。

## 文档权威与角色

发生冲突时按以下顺序解释：

1. `docs/requirements-and-framework.md`：产品需求和明确约束
2. `docs/architecture.md`：当前 as-built 运行时架构
3. `docs/persistence-principles.md`：持久化边界与数据语义
4. `docs/repository-structure.md`：代码归属和目录导航

辅助文档：

- `docs/review-decisions.md`：当前明确决定的精简登记，不另造一套架构
- `docs/current-state-and-architecture-debt.md`：dirty working tree 的实现事实与未落地需求
- `docs/persistence-density-decisions.md`：当前 PostgreSQL 密度、ID、Sweep、Replay 与 Artifact locator 决策
- `docs/persistence-density-execution-plan.md`：上述改造的实施清单、验证证据和剩余规模项
- `docs/open-questions.md`：真正未决或已接受但尚未实现的事项
- `docs/api-route-inventory.md`：当前 mounted API 清单
- `docs/setup-local.md`：本机安装、配置和启动
- `docs/operator-console.md`：七页控制台、回放、参数、Site-AI workflow 和人工审核操作
- `docs/security.md`、`docs/rollout.md`：安全边界与发布治理
- `docs/research-index.md`：研究与历史材料索引；历史材料不具有规范效力

明确 owner 决定优先保留。发现它与主文档冲突时，应先更新需求或决定登记并记录实现债务，不得静默删除或按代码现状覆盖。

## 代码入口

- `src/aichiver/composition/`：execution、learning、governance、authoring 生命周期和 API/coordinator 组合根
- `src/aichiver/application/`：archive、execution、learning、platform、review 等窄用例
- `src/aichiver/api/`：FastAPI adapter 与按 feature 分组的 routes
- `src/aichiver/db/`：ORM、codebook、session、bootstrap 与 schema-status leaf
- `src/aichiver/capture/`、`src/aichiver/replay/`：采集/持久化与只读回放
- `src/aichiver/execution_gates/`：global/package execution gate、准入和 transaction fence
- `src/aichiver/site_ai/`：package primitives、source/release、workflow、authoring 和 trusted operation runtime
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

完整配置、数据库初始化和数据清理警告见 `docs/setup-local.md`。
