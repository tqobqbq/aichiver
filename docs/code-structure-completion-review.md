# WebArchiver 代码结构框架、完成情况与改进建议

> 分析对象：`/root/python_project/webarchiver`  
> 分析日期：2026-06-23  
> 产出目的：按照树形结构梳理代码框架，逐项评估完成情况与改进方式，并给出总体功能框架改进路线。

## 0. 结论摘要

WebArchiver 已经不是简单爬虫脚本集合，而是一个以 **归档证据、topic frontier、AI 站点爬虫生成、route package 治理、trial 隔离、回放渲染** 为核心的 Python-first 平台。代码主边界已经比较清楚：`api/` 做 HTTP，`application/` 做编排，`db/` 做 schema，`capture/`/`storage/`/`replay/` 做可复用基础设施，`site_ai/` 承接 AI 站点包生命周期，`scripts/` 承接动态脚本。

当前代码层面的单元测试状态较好：`pytest --collect-only -q` 收集到 **138 个测试文件 / 1242 个测试**；`pytest -q` 运行到 100%，输出中出现 2 个 skipped 标记。`python3 -m webarchiver.main print-config` 能正常输出脱敏配置。

原始检查时本机产品化状态没有通过：`python3 -m webarchiver.main productization-gate` 返回 `status: not_ready`，核心原因是本机 PostgreSQL schema 与当前 ORM/迁移不一致，`readiness_snapshot_ready=false`，报错指向 `apex_domains.site_ai_generation_attempt_count` 列缺失。进一步执行 `alembic current` 失败，提示本机数据库仍记录旧 revision：`0099_add_capture_search_document_search_vector`，而当前仓库迁移已经收敛为 `0099_final_schema`。

本轮修正后已增加 `schema-drift-check`、`reset-local-schema --i-understand-data-loss`、gate 前置 schema 检查和 readiness schema 摘要；当前本机 `schema-drift-check` 返回 `status: ready` / `current_revision: 0099_final_schema`。`productization-gate` 仍是 `not_ready`，但剩余原因已经变成 `production secret key is not configured`，属于本机环境配置项。

## 0.1 处方修订说明（按简化主线对齐）

> 下文标注 `[已对齐]` 的改进建议,经过一次"第二实现/消费者"复核(rule of three):凡当前没有第二个实现或第二个消费者逼迫引入抽象层的处方,一律降档为更轻的切法,以免顶撞 2026-05 简化授权(routes 445→178、tables 45→41、src −45%)。复核结论:
>
> - **route package 通用治理(§2.17/§4/§6)**:唯一消费者是 `site_ai/*`(`package_governance`、`trial_governance`、`review_governance`、`execution` 等),无第二消费者。→ 不建 `service.py`/`repository.py`/`registry.py` 三件套;改用工作树已落地的 `route_packages/lifecycle.py`(纯 dataclass 决策函数 + 状态集合),`governance.py` 随之 815→22 行。
> - **storage interface contract(§2.13)**:`storage/factory.py` 只构造 `LocalArtifactStorage`,无第二后端。→ 推迟到真实第二后端出现再立接口。
> - **config schema 注册(§2.2)**:无多 profile 加载器,单 profile 是产品边界。→ 不建 schema 目录;最多一个轻量 `validate-config`,保持单文件。
> - **subprocess result 协议版本化(§2.16)**:单进程内单一生产者-消费者,两端同 repo 同步演进。→ 推迟,不预置版本协商。
> - **大文件拆包(§2.7/§2.8/§2.9)**:`api/runtime.py` 已收敛为 49 行、`frontier_*.py` 已按前缀平铺拆分、`models.py` 已 re-export `model_*.py`、`site_ai/execution.py` 已存在。→ 多为已完成的"按内聚分箱",非新增抽象层;`registry` 等更重选项删去。

## 1. 检查方法与证据

本次分析使用 devspace 对仓库做了以下检查：

- 阅读：`README.md`、`docs/architecture.md`、`docs/requirements-and-framework.md`、`docs/repository-structure.md`、`docs/current-state-and-architecture-debt.md`、`docs/implementation-plan.md`、`docs/productization-readiness.md`。
- 阅读关键实现：`api/app.py`、`api/runtime.py`、`application/archive_service.py`、`application/script_execution.py`、`application/frontier.py`、`db/models.py`、`db/bootstrap.py`、`capture/*`、`capture/escalation/*`、`site_ai/*`、`worker/service.py`、`route_packages/manifest.py`。
- 执行：
  - `pytest --collect-only -q`：138 files, 1242 tests collected。
  - `pytest -q`：执行到 100%，含 2 个 skipped 标记。
  - `python3 -m webarchiver.main print-config`：成功，敏感字段脱敏。
  - `python3 -m webarchiver.main productization-gate`：失败，`status: not_ready`。
  - `alembic current`：失败，旧 revision 找不到。
- 统计：源码目录中 `site_ai/` 最大，约 12.4k 行；`application/` 约 8.0k 行；`api/` 约 4.0k 行。当前 FastAPI app 挂载路由约 94 个。

## 2. 项目树形结构与逐项分析

状态说明：

- **完成度高**：代码、测试、文档边界基本一致，可继续在此基础上演进。
- **基本完成，需收敛**：核心能力存在，但边界、产品化、文档或运行环境仍有债务。
- **部分完成**：有实现或文档，但缺少关键闭环、真实环境验证或边界一致性。
- **历史残留/空壳**：目录或概念存在，但当前没有实际承载核心实现。
- **环境阻塞**：代码可能可用，但当前本机运行状态不满足 gate。

```text
/root/python_project/webarchiver
├── README.md / pyproject.toml / Makefile / alembic.ini
├── config/
│   ├── topic-profile.json
│   └── url-filter-policy.json
├── docs/
│   ├── architecture.md
│   ├── requirements-and-framework.md
│   ├── repository-structure.md
│   ├── current-state-and-architecture-debt.md
│   └── g1/g2/g3/g4/g5 方向文档
├── extension/
│   ├── manifest.json
│   ├── background.js / content.js
│   └── popup/options 页面
├── migrations/
│   └── versions/0099_final_schema.py
├── scripts/
│   ├── domain/
│   ├── generated/
│   └── system/
├── src/webarchiver/
│   ├── api/
│   ├── application/
│   ├── db/
│   ├── capture/
│   │   └── escalation/
│   ├── parsing/
│   ├── storage/
│   ├── replay/
│   ├── scheduler/
│   ├── scoring/
│   ├── candidate_discovery/
│   ├── ai/
│   ├── site_ai/
│   │   └── template_tree/
│   ├── script_runtime/
│   ├── worker/
│   ├── route_packages/
│   ├── search/
│   ├── extract/
│   ├── auth/ / ingest/
│   └── graph/ / routes/
└── tests/unit/
```

### 2.1 根级工程入口

```text
webarchiver/
├── README.md
├── pyproject.toml
├── Makefile
├── alembic.ini
├── .env.example / .env.local
└── .gitignore
```

**完成情况：基本完成，需收敛。**

- `pyproject.toml` 已定义 Python 3.11+、FastAPI、SQLAlchemy、Alembic、Playwright optional extra、pytest 配置和 `webarchiver` CLI 入口。
- `Makefile` 覆盖测试、迁移、bootstrap、readiness、productization-gate、serve、archive-url、replay-capture 等常用本机流程。
- `README.md` 清楚说明三主线：网页保存、topic frontier、AI 站点爬虫生成，并明确当前仓库是目标态与过渡实现并存。
- `print-config` 可输出脱敏配置，说明基础配置解析和敏感信息脱敏链路可用。

**问题与风险：**

- 当前产品化 gate 因本机数据库 schema 漂移失败，说明 `Makefile` 的本机流程虽然齐全，但没有把“旧数据库 revision 与当前 final schema 不兼容”提前拦截成更友好的操作提示。
- `main.py` 约 1283 行，CLI parser、命令执行、配置脱敏、gate、storage 操作等都集中在一个文件中，长期维护压力较大。

**改进建议：**

1. **[已对齐]** `src/webarchiver/main.py` 已拆为 `cli/parser.py`、`cli/operator_commands.py`、`cli/workflow_commands.py`、`cli/output.py` 等，`main.py` 只做薄 dispatcher。
2. **[已对齐]** `productization-gate` 已增加 schema drift 前置检测：先检查 revision / ORM structure，再运行 readiness snapshot。
3. **[已对齐]** 已提供 `make local-reset-schema I_UNDERSTAND_DATA_LOSS=true` 与 `webarchiver reset-local-schema --i-understand-data-loss`。
4. **[已对齐]** `docs/setup-local.md` 已加入 final-schema 模式下旧库处理方式，避免 operator 卡在 Alembic 旧 revision。

### 2.2 `config/`

```text
config/
├── topic-profile.json
└── url-filter-policy.json
```

**完成情况：基本完成。**

- `topic-profile.json` 已有单 topic 的 canonical name、aliases、transliterations、negative terms、seed URLs、approved terms。
- `url-filter-policy.json` 覆盖 scheme、asset 后缀、auth/utility/trap path、search/tracking/session query key、URL 长度和 probe 参数。
- 与 `candidate_discovery/`、`scoring/`、`scheduler/` 的方向一致，能支撑当前 single-topic frontier。

**问题与风险：**

- 当前配置已经是单 profile、单 topic 形态，这不是临时缺陷，而是当前明确要求：**不要扩展为多主题、多 profile 并行模型**。
- 真正的风险不是“不支持多主题”，而是后续实现或文档误把它扩成多 profile / 多 topic，导致配置、frontier 状态、学习证据和审查面复杂化。
- 配置文件缺少显式 JSON schema 或 Pydantic schema 输出文档，operator 改错时只能从代码/测试推断。

**改进建议：**

1. **[已对齐]** 不引入 `config/schemas/*.schema.json` 注册(已确认无多 profile 加载器,单 profile 是产品边界);已提供轻量 CLI `validate-config`,只校验唯一 active profile 的必填字段,保持单文件。
2. **[已对齐]** 保留单文件、单 profile、单 topic 的配置模型；`validate-config` 明确拒绝多 profile registry。
3. **[已对齐]** `topic-profile.json` 的 `seed_urls` 已升级为 seed 对象列表，支持可选 `source`、`priority`、`language`、`site_type`；`validate-config`、加载器和 topic CLI 输出都会保留这些证据字段。
4. **[已对齐]** 测试和 `validate-config` 已加入约束：`topic-profile.json` 是唯一 active profile，拒绝 `profiles/topics` registry。

### 2.3 `docs/`

```text
docs/
├── architecture.md
├── requirements-and-framework.md
├── repository-structure.md
├── current-state-and-architecture-debt.md
├── implementation-plan.md
├── productization-readiness.md
├── security.md / rollout.md / setup-local.md
└── g1/g2/g3/g4/g5 专题文档
```

**完成情况：完成度高，但需继续校准现实差异。**

- 文档体系很完整，已经把产品目标、架构边界、当前债务、实现计划、产品化 gate、脚本契约、安全与发布拆开。
- `current-state-and-architecture-debt.md` 明确记录了目标态与当前实现偏差，这对于避免误读很有价值。
- `productization-readiness.md` 明确规定不要把项目标记为 productized，除非 gate 全绿。

**问题与风险：**

- 部分文档仍描述了目标或曾规划的文件，但当前代码不存在。例如 `repository-structure.md` 提到 `route_packages/service.py`、`repository.py`、`registry.py`，当前 `route_packages/` 实际只有 `manifest.py`、`trial_staging.py`；大量治理实现实际在 `site_ai/governance.py`。
- `repository-structure.md` 已明确浏览器 ingest 尚未落地，当前扩展只承载 human handoff。
- 前端搜索 placeholder 提到 page text，但 `search/service.py` 目前是 metadata-only，与主文档“只查 URL、状态和 capture 元数据”一致；前端文案需要同步。

**改进建议：**

1. **[已对齐]** 已增加自动化文档一致性测试：扫描主文档中的 `src/webarchiver/...py` 当前入口路径并验证文件存在。
2. **[已对齐]** `route package` 的现实治理边界已重新整理：通用 lifecycle 原语在 `route_packages/`，site-ai 专用治理仍在 `site_ai/`。
3. **[已对齐]** 已给主文档补充三列状态摘要：`目标态 / 当前已落地 / 未落地或仍需验证`，覆盖架构、需求、仓库结构、当前债务、实施计划、产品化、本地设置、安全、发布和 G1-G5 主线文档。
4. **[已对齐]** frontend/search 文案已修正，避免对外声称已支持正文索引。

### 2.4 `extension/`

```text
extension/
├── manifest.json
├── background.js
├── content.js
├── popup.html / popup.js
├── options.html / options.js
└── README.md
```

**完成情况：部分完成。**

- Chrome/Edge Manifest V3 扩展已存在，目标是 human handoff：轮询 `/api/handoff/next`，打开挑战页，由人完成验证码/登录后提交 cookies。
- 服务端也有 `/api/handoff/*` 路由，使用 bearer token 保护，能 claim pending challenge 并提交 cookies。

**问题与风险：**

- 扩展属于浏览器侧代码，目前测试主力集中在 Python 单元测试，缺少 JS/扩展端的自动化测试。
- `host_permissions: <all_urls>` 与 `cookies` 权限很大，虽然功能上合理，但产品化时需要更清楚的权限解释、审计日志和最小化选项。
- `src/webarchiver/ingest/` 已不再保留 Python 包边界，浏览器扩展“单页采集/时间窗口采集”已从当前承诺中移出。

**改进建议：**

1. **[已对齐]** 已增加扩展端最小 JS 单元测试：`extension/handoff_core.test.js` 用 Node 内置 test runner 覆盖 API base 规范化、cookie submit payload 和 tab tracking；`tests/unit/test_extension_js.py` 将其纳入默认 pytest。
2. **[已对齐]** 服务端已增加 handoff 审计记录，包括 parked、claim、submit、invalid token、expired token、cookie merge 数量等。
3. **[已对齐]** 已把 handoff 扩展与“主动单页归档扩展”拆成两个能力：当前扩展偏 anti-bot handoff，不再误读为完整浏览器采集插件。
4. **[已对齐]** 浏览器 ingest 已从一期范围移出，`repository-structure.md` 与 plugin status 均明确当前不支持 browser ingest / offline queue。

### 2.5 `migrations/`

```text
migrations/
├── env.py
├── script.py.mako
└── versions/
    └── 0099_final_schema.py
```

**完成情况：原始检查为环境阻塞，本轮已收敛 schema drift 检测与重建路径。**

- 当前迁移策略已极简化：`0099_final_schema.py` 直接用 `Base.metadata.create_all()` / `drop_all()` 作为最终 schema 真相。
- 这与文档中“ORM 模型即 schema 真相”的方向一致。

**问题与风险：**

- 原始检查时本机数据库仍记录旧 revision，`alembic current` 找不到 `0099_add_capture_search_document_search_vector`。
- 原始检查时 `productization-gate` 因数据库缺列失败，说明当时环境并非 final schema；本轮后 `schema-drift-check` 已返回 `0099_final_schema` ready。
- `Base.metadata.create_all()` 不会修复已存在旧表的缺列、删列或索引差异；对已经存在旧库的场景不够友好。

**改进建议：**

1. **[已对齐]** 已提供安全显式的 destructive reset 工具，必须传 `--i-understand-data-loss`。
2. **[已对齐]** 已增加 `schema-drift-check`：对比 `Base.metadata` 与当前 DB，输出缺列、多列、缺索引、旧 revision。
3. **[已对齐]** `productization-gate` 已把 Alembic revision 不匹配作为 schema reason，而不是等 readiness SQL 报错。
4. **[已对齐]** 文档已明确 final schema 模式下旧库需要备份后重建；未来若支持非破坏升级，再恢复增量 migration。

### 2.6 `scripts/`

```text
scripts/
├── domain/
│   ├── example_com.py
│   ├── requests_baseline.py
│   ├── playwright_baseline.py
│   └── post_baseline.py
├── generated/
│   └── __init__.py
└── system/
    ├── baseline_script_base.py
    ├── post_script_base.py
    ├── site_script_base.py
    └── script_contract.py
```

**完成情况：完成度高。**

- 动态脚本目录边界清楚：平台内核在 `src/`，领域抓取脚本留在 `scripts/`。
- domain baseline 覆盖 requests、Playwright、POST 基线。
- system 基类提供脚本契约，和 `script_runtime/`、worker、trial 等路径形成配合。
- `generated/*.py` 被 gitignore，只保留 `__init__.py`，符合 AI 生成脚本本机输出不入库的策略。

**问题与风险：**

- 动态脚本 hook 契约仍偏软，很多行为依赖命名约定和基类约定。
- route package 的 `scripts/<folder_id>/` 运行目录不在仓库中提交示例，阅读者不容易快速理解真实包结构。

**改进建议：**

1. **[已对齐]** 已增加 `docs/examples/route-package-tree.md`，展示非入库的真实运行目录结构。
2. **[已对齐]** 脚本加载器已生成机器可读 contract report，包括 required hooks、capabilities、transport、DDL intent、render hook。
3. **[已对齐]** 脚本加载时已统一输出 contract validation report，`script-doctor` 可直接读取同一份报告。

### 2.7 `src/webarchiver/api/`

```text
api/
├── app.py
├── runtime.py
├── deps.py
├── background_maintenance.py
└── routes_*.py
```

**完成情况：基本完成，需拆分收敛。**

- `app.py` 是当前 mounted API truth，挂载约 94 个路由，包括 captures、frontier、replay、site-ai、topic-review、handoff、readiness、search 等。
- `runtime.py` 作为 API 层共享 service 组装点，避免每个 route 重复实例化服务。
- `background_maintenance.py` 已有可选后台任务，包括 runtime frontier queue refill 和 site AI artifact GC，并支持 advisory lock。

**问题与风险：**

- API surface 已经比较大，容易出现“文件存在”和“已挂载接口”混淆。文档已提醒这一点，但需要持续测试保护。
- `api/runtime.py` 聚合过多职责：search、script template、script governance、review dashboard、site-ai review、autonomy 等都在一个文件中，长期会成为 service locator 巨石。
- `routes_plugin.py` 已降低承诺：只把 `human_handoff` 标为 stable capability，`offline_queue_supported` 和 `browser_ingest_supported` 均为 false。

**改进建议：**

1. **[已对齐]** `api/runtime.py` 工作树已收敛为 49 行装配壳,无需再拆成 `runtime/` 子包;保持单文件装配即可。
2. **[已对齐]** 已增加 `route-inventory --output docs/api-route-inventory.md`，以 `app.routes` 为真相生成 mounted route inventory 文档。
3. **[已对齐]** route inventory 已为每个 API route 输出 readiness 标记：`stable`、`operator`、`experimental`、`internal`。
4. **[已对齐]** plugin status 已降低承诺，不再声称 ingest/offline queue 服务端实现。

### 2.8 `src/webarchiver/application/`

```text
application/
├── archive_service.py
├── script_execution.py
├── frontier.py
├── topic_learning.py
├── topic_review.py
├── generated_benchmarks.py
├── storage_lifecycle.py
├── work_queue_lifecycle.py
└── frontier_* evidence/policy/helper modules
```

**完成情况：完成度高，但复杂度偏高。**

- `ArchiveService` 承接 capture、render、frontier run-next、site-ai generation attach 等编排。
- `ScriptExecutionService` 承接 baseline/script/site-ai package 选择、trial 包执行、record view 存储、codec assertion、render assertion。
- `FrontierRunner` 承接 runtime projection、进程内 queue、run-next、attempt evidence、decision audit、success/failure feedback。
- `topic_learning.py`、`topic_review.py`、frontier evidence/policy 模块形成了较完整的主题学习与审查路径。

**问题与风险：**

- 原先超长的核心模块已大幅收敛：`main.py` 只保留薄入口，`frontier.py`、`topic_learning.py`、`script_execution.py`、`routes_replay.py` 和 `site_ai/site_packages.py` 都已拆到可读范围；API 失败响应构造也收敛到 `api/failures.py`，避免路由层重复铺开结构化错误细节。
- `application/` 与 `site_ai/` 的交叉依赖较多，例如 `ArchiveService` 自动触发 `SiteAiCrawlerGenerationService`，`ScriptExecutionService` 直接调用 `site_ai.governance`、`site_ai.records`、`site_ai.package_runtime`。
- 成功路径很强，但失败路径、重试策略、状态恢复和可观测性需要更多产品级验证。

**改进建议：**

1. **[已对齐]** `frontier` 已按前缀平铺拆分(`frontier_projection_service.py`、`frontier_runtime_queue.py`、`frontier_feedback.py`、`frontier_repository.py` 等),`frontier.py` 收敛到 478 行;沿用平铺前缀即可,不必再造 `frontier/` 子包。
2. **[已对齐]** site-ai 专用逻辑已下沉到 `site_ai/execution.py`;application 直接调用即可,不必额外引入抽象接口层。
3. **[已对齐]** 核心编排状态机图和失败转移表已补到 `docs/rollout.md`；`route_packages/lifecycle.py` 的纯转移测试与 site-ai autonomy 测试覆盖 trial、review、checkpoint、rewrite、autonomy 关键转移。
4. **[已对齐]** `ArchiveService` 已增加 `site_ai_generation_policy` 显式 hook，可关闭或替换自动 site-ai 生成触发，降低 archive 主路径的隐式副作用。

### 2.9 `src/webarchiver/db/`

```text
db/
├── models.py
├── session.py
├── bootstrap.py
├── enums.py
├── codebooks.py
├── identifiers.py
└── alembic_version.py
```

**完成情况：代码层基本完成，本机环境阻塞。**

- `models.py` 是当前 schema 真相，覆盖 domain、URL、script、capture、artifact、frontier、topic label/scorer、site-ai package/trial/record、anti-bot escalation 等模型。
- `bootstrap.py` 能 create tables、seed codebooks、注册 baseline scripts。
- `migrations/0099_final_schema.py` 直接使用 `Base.metadata`，减少 ORM/迁移双写差异。

**问题与风险：**

- 本机 DB 未对齐当前 ORM，导致 productization gate 失败。
- `create_tables()` 只适合空库或缺表，不适合修复旧表缺列。
- `models.py` 约 519 行，虽然还能接受，但表数量增长后需要更清晰的领域拆分。

**改进建议：**

1. **[已对齐]** 已增加 schema drift 检查与 reset 工具，这是当前最高优先级。
2. **[已对齐]** 已按领域拆成 `model_captures.py`/`model_codes.py`/`model_frontier.py`/`model_site_ai.py` 并在 `models.py` re-export;保持 re-export 壳即可,不引入 SQLAlchemy registry 聚合层。
3. **[已对齐]** readiness snapshot 已输出 DB revision、schema fingerprint、缺表/缺列/缺索引摘要。
4. **[已对齐]** setup 文档已把 migrate / drift check / reset / bootstrap 分开，避免 bootstrap 被误用为 migration。

### 2.10 `src/webarchiver/capture/` 与 `capture/escalation/`

```text
capture/
├── base.py
├── requests_capture.py
├── playwright_capture.py
├── network_policy.py
├── proxy_context.py
└── escalation/
    ├── orchestrator.py
    ├── detect.py
    ├── session.py
    ├── proxy_pool.py
    ├── credentials.py
    ├── login.py
    ├── captcha.py
    ├── adapters.py
    └── handoff.py
```

**完成情况：部分完成到基本完成。**

- requests/httpx 抓取、Playwright 抓取、network route policy、proxy/user-agent/cookie context 已存在。
- escalation orchestrator 已有状态机：requests → browser → solver/handoff/login/proxy learning，并把 learned state 写入 apex session。
- human handoff API 与 extension 配合，能把人工解决后的 cookies 回写。

**问题与风险：**

- 文档 `g5-fetch-escalation-antibot-design.md` 明确提示未验证 live targets，测试多为 mocks/stubs/fakes。
- `adapters.py` 中有 solver interface 的 `NotImplementedError`，这不是错误，但说明外部 solver 仍是 config-gated seam。
- Playwright 不可用时回退 `fetch_url(url)`，对 operator 来说可能需要更显式的告警，否则以为浏览器渲染已执行。

**改进建议：**

1. **[已对齐]** 已增加 opt-in live smoke tests：`tests/integration/test_fetch_live_smoke.py` 覆盖 requests、Playwright、本机静态站点、模拟 Cloudflare/captcha/login，并用 `WEBARCHIVER_LIVE_SMOKE=1` 显式启用。
2. **[已对齐]** Playwright fallback 已增加 metadata 标记：`requested_transport`、`transport_fallback_reason`、`transport_fallback_error_kind`。
3. **[已对齐]** solver adapter 已收敛为 registry + 状态快照，`solver_statuses()` 明确每个 solver 的 `enabled/configured/unavailable` 状态，并进入 readiness snapshot。
4. **[已对齐]** proxy pool 与 credential encryption 已进入 readiness 运维检查：输出启用状态、可用 proxy 计数、credential key 来源和缺失原因，不暴露代理 URL、密文或明文。

### 2.11 `src/webarchiver/parsing/`、`scheduler/`、`scoring/`、`candidate_discovery/`

```text
parsing/
├── html.py / links.py / metadata.py / text.py / comments.py / page_classifier.py
scheduler/
├── domain_identity.py / url_identity.py / frontier_strategy.py / path_heuristics.py
├── robots.py / sitemaps.py / rate_limits.py / orchestrator.py
scoring/
├── link_features.py / link_scorer.py / topic_link_scorer.py
├── topic_profile.py / topic_terms.py / topic_scorer_versions.py
candidate_discovery/
├── config.py / hard_filters.py / frontier_gate.py / rule_scorer.py
├── features.py / exploration.py / pending.py / pipeline.py / types.py
```

**完成情况：完成度高。**

- URL/domain identity、public suffix、robots、sitemaps、path heuristics、topic link scorer、hard filters、candidate admission pipeline 都有对应测试。
- 设计边界清楚：候选发现直接写入 `urls` / `topic_frontier_states`，不维护 source-target link graph。
- `config/url-filter-policy.json` 与 hard filters、exploration 参数已形成配合。

**问题与风险：**

- 当前是 single-profile / single-topic frontier；这应被视为明确产品边界，而不是待补齐的多 topic 缺陷。
- `graph/` 目录为空；如果未来需要链接图、站点结构图、引用关系，目前没有承载点。
- 学习 evidence 已内嵌在 attempts 和 metadata 中，可追溯性较强，但分析视图还需要进一步产品化。

**改进建议：**

1. **[已对齐]** 已明确禁止把当前配置扩展成多 `topic_id/profile_id` registry；`validate-config` 拒绝 `profiles/topics` registry。
2. **[已对齐]** 已新增 `docs/graph-boundary.md`，明确链接图、模板图、站点结构图三者不要混在一起。
3. **[已对齐]** 当前唯一 topic 的 scorer version 已增加 offline evaluation report、deterministic holdout 和 activation gate，避免 scorer 自动演进不可解释。
4. **[已对齐]** discovery pipeline 已输出 stepwise diagnostics，`DiscoveredUrlIngestor` 返回每个候选的 normalize/filter/score/rank/probe/frontier admission 诊断，便于 operator 判断 URL 为什么被过滤或接受。

### 2.12 `src/webarchiver/replay/`、`search/`、`extract/`

```text
replay/
├── render_context.py
├── render_interpretation.py
├── rewriter.py
├── urlkey_index.py
├── memento.py
├── memento_formats.py
├── memento_http.py
├── memento_profiles.py
├── memento_service.py
├── dependency_index.py
├── capture_lookup.py
└── readiness_profiles.py
search/
├── service.py
└── query.py
extract/
├── readable_text.py
├── runtime.py
├── schemas.py
├── validator.py
└── page_type_classifier.py
```

**完成情况：基本完成。**

- Replay URL key index、Memento/TimeGate 风格 lookup、capture render/resource/readiness profile 等路由已挂载。
- `ArchiveService` 和 `ScriptExecutionService` 都会在正式 capture 后 upsert replay URL key index。
- Search 当前是 metadata-only，按 URL、HTTP/status、error 等字段搜索，并提供 facet/rank/snippet diagnostics。
- readable text extraction 可作为 archive/search fallback signal。

**问题与风险：**

- `replay/export.py` 已删除，避免把当前 replay/debug package 能力误读为 WARC/WACZ 导出。
- Search 前端 placeholder 与实际 metadata-only 有偏差。
- Extract 能力存在，但 product surface 与治理边界需要更清楚：哪些是正式归档证据，哪些只是派生诊断。

**改进建议：**

1. **[已对齐]** 删除 `replay/export.py`，debug package / dependency index 保留在 capture/replay 内部诊断路径，不使用 WARC/WACZ 语义。
2. **[已对齐]** 前端搜索文案已修正为 `Search captures by URL, status, or metadata`。
3. **[已对齐]** readable text/extract descriptor 已声明 `diagnostic_response_only`、`content_indexing: disabled`、`metadata_only_not_body_index`，避免悄悄变成正文索引。

### 2.13 `src/webarchiver/storage/`

```text
storage/
├── artifacts.py
├── factory.py
├── local_backend.py
└── shared.py
```

**完成情况：基本完成。**

- 支持对象存储风格 artifact，本地开发退回 `.artifacts`。
- `Artifact` 与 `ArtifactFile` 使用 size/hash、packfile offset 等方式表达内容地址与复用。
- `storage_lifecycle.py` 提供 audit、orphan cleanup、missing reference repair。

**问题与风险：**

- 本地 packfile 策略适合单机，但未来多进程/多机时需要文件锁、并发写一致性和对象存储后端。
- artifact root 在 `.artifacts`，长期运行需要配额、清理策略、备份/恢复说明。

**改进建议：**

1. **[已对齐]** `storage/factory.py` 目前只构造 `LocalArtifactStorage`(无第二后端),暂不定义正式 backend interface contract;待真实第二后端(对象存储)出现再按 rule of three 抽接口。
2. **[已对齐]** 已增加 storage health CLI/API，输出 packfile count、orphan count、missing reference count、referenced bytes 等摘要。
3. **[已对齐]** 本地 packfile health/capability profile 已明确写入模型：依赖 DB row lock 的 single-writer-per-file，不是多机对象存储后端。

### 2.14 `src/webarchiver/site_ai/` 与 `template_tree/`

```text
site_ai/
├── service.py
├── agent_generation.py
├── agent_supervisor.py / agent_run.py / agent_lease.py / agent_targets.py
├── agent_codex.py / agent_claude.py / agent_db_role.py
├── governance.py
├── site_packages.py
├── package_runtime.py
├── records.py
├── runtime_assertions.py
├── production_review.py
├── autonomy.py
├── review_assets.py
├── mcp_server.py / mcp_meta.py / tools.py
└── template_tree/
    ├── lex.py / canon.py / induce.py / model.py
    ├── codec.py / embedded.py / extract.py / render.py
    ├── plan.py / residual.py / derive.py / safety.py / tool.py
    └── hot_path_profile.py
```

**完成情况：代码量大、能力丰富，整体为“基本完成，需产品化收敛”。**

- Site AI 已形成完整主线：根据 apex 证据触发生成；agent 先 read-only 选择，再获得 draft lease 写 package；生成 numbered Python + codec HTML + router；materialize staging package；trial 执行；codec/assert/render/record view 校验；candidate 审核；approve 后挂到 apex route_script_id。
- `template_tree/` 已形成 token-diff HTML wrapper / codec / extract / render / drift contract 引擎，并有大量单元测试。
- governance 包含 staging、candidate、approved、frozen、refused 等状态，以及历史 acceptance gate、production review、rewrite failure 处理。

**问题与风险：**

- `site_ai/` 是最大模块区，约 12.4k 行；`site_packages.py`、`governance.py`、`service.py` 都承担较多职责。
- 当前通用 route package 概念和 site-ai package 概念耦合较重，`route_packages/` 目录反而较薄。
- AI agent 依赖 CLI、MCP、低权限 DB role、draft folder、lease、git snapshot，任何一环配置不当都会影响生成链路；需要更强的 readiness 和 operator UX。

**改进建议：**

1. **[已对齐]** site package 职责已分文件(`package_materialization.py`、`package_governance.py`、`trial_governance.py`、`review_governance.py` 等);沿用即可。
2. **[已对齐]** 通用 trial 决策已抽到 `route_packages/lifecycle.py`(纯 dataclass 决策函数);`site_ai/*` 调用它并附加站点 AI 特有的 codec/record/review。**不**再追加 `route_packages/service.py`+`repository.py`+`registry.py` 三件套(唯一消费者仍是 site_ai)。
3. **[已对齐]** agent 生成链路已增加 preflight：CLI provider、MCP server、low-privilege DB URL、draft root 不在 repo 内、git snapshot 可用、max draft quota。
4. **[已对齐]** 每个 package 已输出 human-readable review dossier：manifest、codec contracts、records、render preview、trial、git diff、autonomy resource plan、human instruction 等。
5. **[已对齐]** 已新增 `docs/template-tree-codec-contract-reference.md`，作为 `template_tree` codec contract 单页 reference。

### 2.15 `src/webarchiver/script_runtime/`

```text
script_runtime/
├── loader.py
├── context.py
├── helpers.py
├── templates.py
├── capabilities.py
└── custom_tables.py
```

**完成情况：基本完成。**

- 动态脚本加载、ScriptContext、helper、template rendering、capability vocabulary、custom table helper 都已存在。
- DDL gating、review、trial summary 与 script governance routes 配合。

**问题与风险：**

- 脚本作者面对的能力面比较散：`scripts/system/*`、`script_runtime/*`、docs/script-authoring.md 需要强一致。
- custom tables 是高风险能力，需要更清楚的 schema migration、权限和回滚约束。

**改进建议：**

1. **[已对齐]** 已提供 `webarchiver script-doctor <script.py>`，验证 imports、hooks、capabilities、render_view、DDL intent。
2. **[已对齐]** 已新增 `docs/script-runtime-capabilities.md`，记录 runtime capability vocabulary 和 runtime mode 边界。
3. **[已对齐]** custom table DDL 已增加 `sql_preview` 和 `migration_id`，非授权/非 Postgres 路径只返回 skipped 计划。

### 2.16 `src/webarchiver/worker/`

```text
worker/
├── contracts.py
├── runtime.py
├── service.py
├── trial_subprocess.py
└── resource_limits.py
```

**完成情况：完成度高。**

- worker 支持 ProcessPool 执行 capture/apply_schema，也支持 trial subprocess、timeout、stderr/stdout 限制、result file 限制、trial DB URL 脱敏。
- 对 restricted trial DB role isolation 有配置和日志边界。
- `test_worker_service.py` 测试数量较多，说明该部分契约被重点保护。

**问题与风险：**

- 当前隔离主要是本机进程 + DB role/search_path；不是 OS/container 级完整沙箱。
- trial subprocess 环境 allowlist 已有，但网络出站、文件系统读写边界还需要结合脚本目录和 agent draft 规则整体看。

**改进建议：**

1. **[已对齐]** 已新增 `docs/worker-isolation-matrix.md`：明确进程、DB role、schema、env、filesystem、network、CPU/memory 各自覆盖什么。
2. **[已对齐]** 已增加 worker preflight route/CLI，验证 trial DB URL、role grants、schema create/drop 权限。
3. **[已对齐]** subprocess result 当前是单进程内单一生产者-消费者、两端同 repo 同步演进,暂不做协议版本化;待出现真实跨版本错配再加。

### 2.17 `src/webarchiver/route_packages/`

```text
route_packages/
├── lifecycle.py
├── manifest.py
└── trial_staging.py
```

**完成情况：部分完成。**

- `lifecycle.py` 承接通用 trial 决策：成功/失败状态转移、acceptance/rejection、production review checkpoint。
- `manifest.py` 定义轻量 route package manifest：`manifest_version`、`package_kind`、`folder_id`、`entrypoints.router`、`capabilities.route_url`。
- `trial_staging.py` 承接 trial schema staging / promotion 类职责。

**问题与风险：**

- 文档里 route package 被定义为治理主路径，但当前目录本身没有 `service.py` / `repository.py` / `registry.py`；实际治理大多在 `site_ai/governance.py`。
- 如果未来 route package 不只服务 site-ai，那么当前边界需要重新梳理。

**改进建议：**

1. **[已对齐]** 通用 trial 决策(成功/失败状态转移、acceptance)已迁入 `route_packages/lifecycle.py`,采用**纯 dataclass 决策函数**而非 service/repository/registry 分层;`governance.py` 随之从 815 行缩到 22 行。
2. **[已对齐]** `site_ai/*` 调用 `lifecycle.py` 的决策结果并附加 site-ai 的 codec/record/review;唯一消费者是 site_ai,**不**为单一消费者预建通用 `route package service`。
3. **[已对齐]** 文档已标注当前现实：`route_packages/` 承载 manifest + trial staging + `lifecycle.py` 轻量决策,**刻意**不是完整 control plane。

### 2.18 `src/webarchiver/ai/`

```text
ai/
├── cli_runtime.py
├── online_model.py
├── prompts.py
├── generated_policy.py
├── response_cache.py
├── errors.py
└── providers/
```

**完成情况：基本完成。**

- `cli_runtime.py` 支持 Codex/Claude CLI structured invocation、sandbox provider validation、MCP config flags、process tree timeout/kill、agent DB env 降权。
- `online_model.py` 为 frontier 学习提供 expected reward / online model 能力。
- `response_cache.py` 提供 AI response cache maintenance。

**问题与风险：**

- 当前 productization gate 的 AI provider smoke 成功，但这只证明 CLI version path 可用，不等于真实复杂生成链路一定稳定。
- Outer sandbox provider 目前只支持 `none`，container/bubblewrap 是 known-but-unimplemented。

**改进建议：**

1. **[已对齐]** 已区分 AI provider smoke mode：`version`、`small-prompt`、`site-ai-agent-preflight`；其中 `small-prompt` 对当前本地 CLI transport 明确返回 unsupported。
2. **[已对齐]** sandbox provider 支持状态已暴露到 readiness snapshot。
3. **[已对齐]** response cache 已设置默认 TTL/size、maintenance/clear CLI，并在输出中明确不返回 prompt/raw completion/API key。

### 2.19 `auth/`、`ingest/`、`graph/`、`routes/`

```text
auth/
└── empty local directory only
ingest/
└── empty local directory only
graph/
└── empty
routes/
└── empty
```

**完成情况：历史残留/空壳。**

- `auth/` 不再保留 Python 包边界，符合文档“旧身份、多用户、多工作区、token 模型已移除”的方向。
- `routes/` 是历史 DB-backed route 方向删除后的空目录。
- `graph/` 为空，当前候选发现不维护 source-target link graph。
- `ingest/` 不再保留 Python 包边界；浏览器扩展 ingest 目标已降为后续能力，当前只承载 human handoff。

**改进建议：**

1. **[已对齐]** `auth/`、`ingest/` 的空 Python 包边界已删除；`graph/`、`routes/` 保持非包空目录，不再被 import。
2. **[已对齐]** 已新增 `docs/graph-boundary.md`，明确链接图、站点结构图、模板图边界。
3. **[已对齐]** 浏览器 ingest 已从一期范围移出，文档和 plugin status 改为 handoff extension only。

### 2.20 `tests/unit/`

```text
tests/unit/
├── API / CLI / docs contract tests
├── capture / escalation tests
├── frontier / topic review / topic learning tests
├── replay / search / extract tests
├── script runtime / worker tests
└── site_ai / template_tree / governance tests
```

**完成情况：完成度高。**

- 收集到 138 个测试文件 / 1242 个测试。
- 测试覆盖文档契约、route mounts、CLI、DB models、worker、site_ai governance、template_tree、replay、frontier、escalation 等。
- `pytest -q` 本次执行完成到 100%。

**问题与风险：**

- 当前测试主要是单元/契约测试；本机 PostgreSQL schema 漂移没有被 `pytest` 发现，而是在 productization gate 才暴露。
- extension JS、真实 Playwright、真实 Postgres migration reset、真实 AI agent 端到端需要更多 opt-in integration tests。

**改进建议：**

1. **[已对齐]** 已增加 `tests/integration/`，使用 `WEBARCHIVER_TEST_DATABASE_URL` 明确 opt-in 运行 Postgres/schema/readiness 测试。
2. **[已对齐]** 已增加 schema drift integration test：连接 DB 时验证当前 revision、缺表/缺列和 ORM fingerprint。
3. **[已对齐]** 已对 handoff extension 增加最小 JS test，并通过 pytest 桥接执行；browser smoke 仍保留给后续模拟 challenge 页链路。
4. **[已对齐]** live-network 测试已迁到 `tests/integration/` 并用 `integration` + `WEBARCHIVER_LIVE_SMOKE` 显式 opt-in，默认单元测试不再依赖外网。

## 3. 主要功能框架梳理

### 3.1 网页保存主线

```text
CLI/API
  └── ArchiveService.capture_url()
        └── ScriptExecutionService.execute_url()
              ├── site-ai package route / staging / production
              ├── apex route_script_id
              └── domain/requests_baseline.py fallback
                    └── capture transport: requests / playwright / post / escalation
                          └── storage.shared + Artifact backend + DB capture rows
                                └── replay_urlkey_capture_index + render_view
```

**完成情况：基本完成。**

- 单 URL 保存、baseline fallback、artifact 存储、capture rows、replay index、render route 均已存在。
- 需要改进的是：减少 ArchiveService 自动触发 site-ai generation 的隐式副作用；强化真实网络、编码、重定向、错误重试的 integration coverage。

### 3.2 Topic frontier 主线

```text
config/topic-profile.json
  └── candidate_discovery pipeline
        └── urls + topic_frontier_states
              └── FrontierRunner runtime projection
                    └── process-local runtime queue
                          └── run_next() execute_url()
                                └── frontier_attempts.result_json.frontier_decision_audit
                                      └── TopicLearningService / TopicReviewService
```

**完成情况：基本完成，需保持单 topic 边界并增强观测。**

- 当前设计避免了持久执行队列表，运行队列在进程内，事实落在 attempts，这一点与文档一致。
- 改进重点不是多 topic，而是围绕当前唯一 topic 补强 attempt evidence 视图、operator diagnostics、runtime pacing 和 scorer activation gate。

### 3.3 AI 站点爬虫生成主线

```text
capture evidence / manual request
  └── SiteAiCrawlerGenerationService
        └── agent_generation.run_agent_generation()
              ├── SiteAiAgentSupervisor.select(read-only)
              ├── grant draft lease
              ├── write numbered scripts + codec.html + router.py
              └── register primary script
                    └── materialize_site_package()
                          └── staging package + trial run
                                └── ScriptExecutionService executes package
                                      ├── codec assert
                                      ├── record_view staging rows
                                      ├── render assert
                                      └── candidate / approve / production route
```

**完成情况：能力丰富，但产品化复杂。**

- 核心链路已搭建，并且测试很多。
- 改进重点是减少跨模块耦合、强化 preflight、明确 package review dossier、把通用 route package 治理抽出来。

### 3.4 Anti-bot / human handoff 主线

```text
requests capture
  └── detect cloudflare/captcha/login/browser-needed
        ├── proxy pool / sticky proxy
        ├── credential login
        ├── external solver seam
        ├── playwright browser tier
        └── pending_human_challenges
              └── extension claims challenge
                    └── user solves
                          └── submit cookies
                                └── apex session updated + frontier retry
```

**完成情况：部分完成。**

- 设计与代码都有，但真实目标站点验证不足，外部 solver 是 seam/stub 状态。
- 改进重点现在转向第三方 live smoke、清晰 fallback metadata、extension 测试和权限/审计。

### 3.5 回放、搜索、提取主线

```text
capture rows + artifacts
  ├── replay render/resource/readiness/urlkey index/timegate/timemap
  ├── search metadata-only query/facets/snippet diagnostics
  └── extract readable text / validator / schemas
```

**完成情况：基本完成。**

- 回放与 metadata search 已能支撑归档结果查看。
- 改进重点是统一对外承诺：不要声称支持正文全文搜索，除非后续明确启用正文索引和 retention policy。

## 4. 当前最重要的问题清单

### P0：本机数据库 schema 与当前代码不一致（本轮已收敛）

**原始现象：** productization gate 失败，缺少 `apex_domains.site_ai_generation_attempt_count`；`alembic current` 找不到旧 revision。

**影响：** 代码测试通过不代表本机系统可运行；readiness、frontier projection、site-ai trigger 都可能因 schema 漂移失败。

**改进：** **[已对齐]** 已提供 `schema-drift-check`、`reset-local-schema --i-understand-data-loss`、`make local-schema-drift-check`、`make local-reset-schema I_UNDERSTAND_DATA_LOSS=true`，并把 schema revision/fingerprint/缺失列摘要加入 readiness 与 productization gate。当前本机 schema ready，gate 剩余 blocker 是 production secret key 未配置。

### P1：route package 边界文档与代码位置不完全一致

**现象：** 文档强调 `route_packages/` 是治理主路径，但实际治理集中在 `site_ai/governance.py`。

**影响：** 新贡献者容易把通用 route package、site-ai package、script route 混在一起。

**改进：** **[已对齐]** 不抽 `route_packages/service.py`(唯一消费者是 site_ai);改用工作树已落地的 `route_packages/lifecycle.py` 轻量决策模块,并在文档中明确当前是 site-ai specific package governance。

### P1：核心模块过大（已收敛）

**原始现象：** `main.py`、`application/frontier.py`、`application/topic_learning.py`、`site_ai/site_packages.py`、`api/routes_replay.py` 等文件较长。

**影响：** 修改风险增大，单元测试虽多但阅读成本高。

**改进：** **[已对齐]** 已按职责拆分入口、frontier、DB model、site-ai package、route package lifecycle 等模块；本轮补充 `api/failures.py`，把结构化 HTTP failure detail 构造从各路由抽出，保持路由层紧致。

### P1：浏览器扩展 ingest 未闭环（本轮已降低承诺）

**原始现象：** extension handoff 实现存在，但 `src/webarchiver/ingest/` 为空，plugin status 有过度承诺风险。

**影响：** “浏览器扩展单页采集/时间窗口采集”容易被误读为已经实现。

**改进：** **[已对齐]** 不补一期 ingest API；当前文档、plugin status 和结构说明均改成 human handoff-only。

### P2：真实环境验证不足（本机 opt-in 基线已建立）

**现象：** anti-bot、Playwright、AI agent、extension 主要依赖单元测试和 mock。

**影响：** 产品化时最容易在外部依赖、浏览器环境、DB 权限、AI CLI 配置上失败。

**改进：** **[已对齐]** 已建立 opt-in integration suite，默认不跑外网：Postgres/schema/readiness 使用 `WEBARCHIVER_TEST_DATABASE_URL`，本机静态站点覆盖 capture/replay/search 与 frontier，site-ai dry-run 不依赖真实 LLM，live-network smoke 由 `WEBARCHIVER_LIVE_SMOKE=1` 显式启用。

## 5. 总体功能框架改进路线

### 阶段 A：先恢复可运行产品化基线

1. **[已对齐]** 清理/重建路径已由 `reset-local-schema --i-understand-data-loss` 和 `make local-reset-schema I_UNDERSTAND_DATA_LOSS=true` 承接；当前本机 schema 已识别 `0099_final_schema`。
2. **[已对齐]** 已运行 `bootstrap`、`readiness-snapshot`、`productization-gate`；未设置 `WEBARCHIVER_SECRET_KEY` 时 gate 明确停在 production secret blocker，临时提供非占位 secret 时 gate 输出 `ready`。
3. **[已对齐]** gate 已加入 schema revision/fingerprint 检查，避免未来再次被 readiness SQL 才发现。

### 阶段 B：收敛边界，减少认知负担

1. **[已对齐]** 明确 `route_packages/` 与 `site_ai/` 的关系：通用 trial 决策放前者(`lifecycle.py` 纯函数),站点 AI 策略放后者;不引入中间 service 层。
2. **[已对齐]** 删除或解释空目录：`auth/ingest` 空包已删除，`graph/`、`routes/` 保持空目录但不是 Python 包。
3. **[已对齐]** 拆分 `api/runtime.py` 与长编排模块，形成更清晰的 service graph。

### 阶段 C：强化运行闭环

1. **[已对齐]** 已增加 `tests/integration/test_capture_replay_search_smoke.py`：本机静态 HTTP 源站 → `ArchiveService.capture_url` → local artifact packfile → replay urlkey index → `/api/replay/{kind}/{id}/render` → metadata-only search，默认仍随 integration 标记隔离。
2. **[已对齐]** 已增加 `tests/integration/test_frontier_local_crawl_smoke.py`：本机 seed 页面 → discovery candidate/frontier state → `run_next_frontier` runtime queue → `FrontierAttempt` decision audit → topic frontier learning profile。
3. **[已对齐]** 已增加 site-ai agent dry-run fixture：`tests/integration/test_site_ai_dry_run_smoke.py` 不用真实 LLM，验证 draft lease、materialize、trial、approval、freeze/rewrite 完整闭环。
4. **[已对齐]** 已在 `extension/handoff_core.test.js` 增加 background smoke：模拟 `/api/handoff/next` claim、打开 challenge tab、从 solved URL 读取 cookie、提交 `/api/handoff/{id}/cookies` 并清理 tab。

### 阶段 D：提升可观测性与 operator UX

1. **[已对齐]** route inventory surface、schema fingerprint、artifact health、worker isolation、AI provider smoke surface 都已进入 `/api/readiness` snapshot。
2. **[已对齐]** 前端 dashboard 已增加 Operator Dashboard：`/api/overview/operator` 聚合 DB schema/gate reasons、runtime/security 摘要、frontier queue/runtime queue/latest attempts、site-ai package 状态、handoff pending，首页用紧凑列表展示。
3. **[已对齐]** 失败结果已统一输出 low-cardinality `error_kind`、`reason`、`next_action`：capture/frontier/site-ai/handoff 的用户可见失败 payload 与 HTTP detail 均使用统一结构，内部原始异常文本不进入公开失败结果。

### 阶段 E：再扩展产品能力

1. **[已对齐]** 单 topic frontier 固化：唯一 active profile、明确 scorer version、review queue 与配置校验。
2. **[已对齐]** 可选 graph 能力：已新增 `docs/graph-boundary.md`，只有在明确链接图/站点结构图用途后再填充 `graph/`。
3. **[已对齐]** 更强隔离边界已收敛为显式 contract：`WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER` 当前只支持 `none`，`container`/`bubblewrap`/未知值 fail-closed；readiness 输出 `outer_sandbox_enabled=false`、`fail_closed=true` 和 limitations，OS/container sandbox 作为未来独立 runtime boundary，不破坏当前本机直装路线。
4. **[已对齐]** 可选正文索引：readable text descriptor 和搜索文档均明确保持 metadata-only，只有在明确 retention、安全、存储成本后再启用。

## 6. 建议的近期任务清单

按优先级排序：

1. **[已对齐] 修复本机 DB schema/gate：** 旧 Alembic revision 和缺列问题已由 schema drift checker / destructive reset 路径收敛。
2. **[已对齐] 新增 schema drift checker：** gate 直接报告 revision 与 ORM 差异。
3. **[已对齐] 修正文档现实差异：** `route_packages/`、`ingest/`、search 文案已同步。
4. **[已对齐] 拆 `api/runtime.py` 与 `main.py`：** `api/runtime.py` 已收敛为组合根，CLI 已拆入 `src/webarchiver/cli/`。
5. **[已对齐] route package 治理分层(轻量版)：** 通用 trial 决策放 `route_packages/lifecycle.py`(纯函数),site-ai 特有策略留在 `site_ai/*`;不建 service/repository/registry。
6. **[已对齐] 增加 integration smoke：** Postgres、capture/replay、frontier、site-ai dry-run 已有本机闭环 smoke；handoff extension 已有本机 JS smoke，后续只剩真实浏览器扩展环境可选 smoke。
7. **[已对齐] 补 operator dashboard：** 首页 Operator Dashboard 已显示 schema status、gate reasons、runtime/security 摘要、frontier queue/latest attempts、package review 状态与 handoff pending。

## 7. 总评

WebArchiver 的架构方向已经比较成熟，尤其是三主线拆分、脚本优先、trial 晋升、artifact-first、runtime frontier queue、codec/template-tree 这些决策具有一致性。当前最大短板不是“没有功能”，而是 **功能已经很多，需要把现实边界、产品化环境、长模块复杂度和 operator 体验收敛起来**。

在下一阶段，建议不要继续大幅增加新能力，而是先把 P0/P1 的工程债务清掉：数据库 schema/gate、route package 边界、空目录/文档差异、核心模块拆分、integration smoke。完成这些之后，系统会更适合在单 profile、单 topic 边界内继续强化真实站点 AI crawler 和更强 anti-bot 能力。
