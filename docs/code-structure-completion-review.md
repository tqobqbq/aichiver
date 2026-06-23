# WebArchiver 代码结构框架、完成情况与改进建议

> 分析对象：`/root/python_project/webarchiver`  
> 分析日期：2026-06-23  
> 产出目的：按照树形结构梳理代码框架，逐项评估完成情况与改进方式，并给出总体功能框架改进路线。

## 0. 结论摘要

WebArchiver 已经不是简单爬虫脚本集合，而是一个以 **归档证据、topic frontier、AI 站点爬虫生成、route package 治理、trial 隔离、回放渲染** 为核心的 Python-first 平台。代码主边界已经比较清楚：`api/` 做 HTTP，`application/` 做编排，`db/` 做 schema，`capture/`/`storage/`/`replay/` 做可复用基础设施，`site_ai/` 承接 AI 站点包生命周期，`scripts/` 承接动态脚本。

当前代码层面的单元测试状态较好：`pytest --collect-only -q` 收集到 **138 个测试文件 / 1242 个测试**；`pytest -q` 运行到 100%，输出中出现 2 个 skipped 标记。`python3 -m webarchiver.main print-config` 能正常输出脱敏配置。

但当前本机产品化状态没有通过：`python3 -m webarchiver.main productization-gate` 返回 `status: not_ready`，核心原因是本机 PostgreSQL schema 与当前 ORM/迁移不一致，`readiness_snapshot_ready=false`，报错指向 `apex_domains.site_ai_generation_attempt_count` 列缺失。进一步执行 `alembic current` 失败，提示本机数据库仍记录旧 revision：`0099_add_capture_search_document_search_vector`，而当前仓库迁移已经收敛为 `0099_final_schema`。因此结论是：**代码单元契约完成度高，但本机数据库/迁移状态需要先修复，才能称为产品化 ready。**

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

1. 把 `src/webarchiver/main.py` 拆为 `cli/parser.py`、`cli/commands/*.py`、`cli/output.py`，保留 `main.py` 只做入口转发。
2. 在 `productization-gate` 中增加 schema drift 前置检测：先检查 `alembic_version` 是否属于当前仓库 revision，再运行 readiness snapshot。
3. 为“允许删除旧数据”的场景提供明确的本地修复命令，例如 `make local-reset-schema` 或 `webarchiver reset-local-schema --i-understand-data-loss`。
4. 在 README 的本机修复章节加入当前 final-schema 模式下的旧库处理方式，避免 operator 卡在 Alembic 旧 revision。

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

1. 增加 `config/schemas/topic-profile.schema.json` 和 `url-filter-policy.schema.json`，或提供 CLI `validate-config`。schema 应明确只接受一个 active topic profile，而不是 profile 列表。
2. 保留单文件、单 profile、单 topic 的配置模型；如需版本信息，只加入 `profile_version` / `updated_at` 这类审计字段，不引入多 profile registry。
3. 把 seed URL 的来源、优先级、语言、站点类型作为可选字段，为当前唯一 topic 的学习与审查提供更清楚的证据。
4. 在文档和测试中加入约束：`topic-profile.json` 是唯一 active profile，frontier 默认只服务这个 topic。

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
- `repository-structure.md` 提到 `ingest/extension_ingest.py`，当前 `ingest/` 只有 `__init__.py`。
- 前端搜索 placeholder 提到 page text，但 `search/service.py` 目前是 metadata-only，与主文档“只查 URL、状态和 capture 元数据”一致；前端文案需要同步。

**改进建议：**

1. 增加一个自动化文档一致性测试：扫描文档中的 `src/webarchiver/...py` 路径，验证文件是否存在，若是目标态路径则必须标注“目标/待建”。
2. 把 `route package` 的现实治理边界重新整理：要么把通用治理迁到 `route_packages/`，要么文档明确当前是 `site_ai` 专用治理。
3. 给每个主文档加入“目标态 / 当前已落地 / 未落地”三列摘要。
4. 修正 frontend/search 文案，避免对外声称已支持正文索引。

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
- `src/webarchiver/ingest/` 目前没有实际 ingest 实现，浏览器扩展“单页采集/时间窗口采集”的目标尚未完全闭环。

**改进建议：**

1. 为扩展增加最小 JS 单元测试或 Playwright extension smoke test。
2. 在服务端增加 handoff 审计记录，包括 claim、submit、invalid token、expired token、cookie merge 结果。
3. 把 handoff 扩展与“主动单页归档扩展”拆成两个能力：当前扩展偏 anti-bot handoff，不要误读为完整浏览器采集插件。
4. 若继续支持浏览器 ingest，补齐 `ingest/extension_ingest.py` 或修改文档，把 ingest 从一期范围移出。

### 2.5 `migrations/`

```text
migrations/
├── env.py
├── script.py.mako
└── versions/
    └── 0099_final_schema.py
```

**完成情况：环境阻塞。**

- 当前迁移策略已极简化：`0099_final_schema.py` 直接用 `Base.metadata.create_all()` / `drop_all()` 作为最终 schema 真相。
- 这与文档中“ORM 模型即 schema 真相”的方向一致。

**问题与风险：**

- 当前本机数据库仍记录旧 revision，`alembic current` 找不到 `0099_add_capture_search_document_search_vector`。
- `productization-gate` 因数据库缺列失败，说明当前环境并非 final schema。
- `Base.metadata.create_all()` 不会修复已存在旧表的缺列、删列或索引差异；对已经存在旧库的场景不够友好。

**改进建议：**

1. 既然项目已明确“不追求旧数据兼容”，就提供一个安全显式的 destructive reset 工具。
2. 增加 `schema-drift-check`：对比 `Base.metadata` 与当前 DB，输出缺列、多列、缺索引、旧 revision。
3. 在 `productization-gate` 中把 Alembic revision 不匹配作为单独 reason，而不是等 readiness SQL 报错。
4. 如果未来要支持非破坏升级，再恢复增量 migration；否则文档中明确“final schema 模式需要重建旧库”。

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

1. 增加一个 `docs/examples/route-package-tree.md`，展示非入库的真实运行目录结构。
2. 为脚本契约生成机器可读 manifest，例如 required hooks、capabilities、transport、DDL intent、render hook。
3. 在脚本加载时统一输出 contract validation report，减少运行时才发现 hook 缺失。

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
- `routes_plugin.py` 目前只返回 `plugin: ready` 和 `offline_queue_supported: true`，但对应 ingest 能力未完整落地，容易给集成方造成过度承诺。

**改进建议：**

1. 按领域拆分 `api/runtime.py`：`runtime/search.py`、`runtime/scripts.py`、`runtime/site_ai.py`、`runtime/review.py`。
2. 自动生成 mounted route inventory 文档，以 `app.routes` 为真相，写入 docs。
3. 给每个 API route 增加 readiness 标记：`stable`、`operator`、`experimental`、`internal`。
4. 对 plugin status 降低承诺或补齐 ingest/offline queue 的服务端实现。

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

- `frontier.py` 约 1152 行，`topic_learning.py` 约 1554 行，`script_execution.py` 约 803 行，已经进入“核心复杂模块”区间。
- `application/` 与 `site_ai/` 的交叉依赖较多，例如 `ArchiveService` 自动触发 `SiteAiCrawlerGenerationService`，`ScriptExecutionService` 直接调用 `site_ai.governance`、`site_ai.records`、`site_ai.package_runtime`。
- 成功路径很强，但失败路径、重试策略、状态恢复和可观测性需要更多产品级验证。

**改进建议：**

1. 把 `application/frontier.py` 拆成包：`frontier/runner.py`、`frontier/projection.py`、`frontier/queue.py`、`frontier/attempts.py`、`frontier/feedback.py`。
2. 把 `ScriptExecutionService` 的 site-ai 专用逻辑下沉到 `site_ai/execution.py`，让 application 只调用抽象接口。
3. 对核心编排增加“状态机图 + 失败转移表”，并让测试覆盖每个状态转移。
4. 在 `ArchiveService` 中把自动 site-ai 生成变成明确 policy hook，降低 archive 主路径的隐式副作用。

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

1. 增加 schema drift 检查与 reset 工具，这是当前最高优先级。
2. 把 ORM 模型按领域拆成 `models_core.py`、`models_frontier.py`、`models_site_ai.py`、`models_escalation.py`，再在 `models.py` re-export，或用 SQLAlchemy registry 聚合。
3. 在 readiness snapshot 中输出 DB revision、schema fingerprint、缺失列摘要。
4. 避免 bootstrap 被误用为 migration；文档中明确 bootstrap 只做 seed，不负责 schema 升级。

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

1. 增加 opt-in live smoke tests：requests、Playwright、本机静态站点、模拟 Cloudflare/captcha/login。
2. 对 Playwright fallback 增加 metadata 标记：`transport_fallback_reason`。
3. 把 solver adapter 做成 plugin registry，明确每个 solver 的 enabled/configured/unavailable 状态。
4. 为 proxy pool 与 credential encryption 增加运维检查，避免配置缺失时行为不透明。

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

1. 明确禁止把当前配置扩展成多 `topic_id/profile_id` registry；如需标识，只使用固定的单 profile 标识或版本字段服务审计。
2. 如果确实需要图能力，明确 `graph/` 的目标：链接图、模板图、站点结构图三者不要混在一起。
3. 为当前唯一 topic 的 scorer version 增加 offline evaluation report 和 activation gate，避免 scorer 自动演进不可解释。
4. 将 discovery pipeline 的每一步输出诊断化，方便 operator 判断 URL 为什么被过滤或接受。

### 2.12 `src/webarchiver/replay/`、`search/`、`extract/`

```text
replay/
├── render_context.py
├── render_interpretation.py
├── rewriter.py
├── urlkey_index.py
├── memento.py
└── export.py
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

- `replay/export.py` 存在，但主文档明确用户不要 WARC/WACZ 导出；需要确认 export 的命名和能力是否会让人误解。
- Search 前端 placeholder 与实际 metadata-only 有偏差。
- Extract 能力存在，但 product surface 与治理边界需要更清楚：哪些是正式归档证据，哪些只是派生诊断。

**改进建议：**

1. 把 replay export 明确限定为 internal package/debug export，不使用 WARC/WACZ 语义。
2. 修正前端搜索文案：`Search captures by URL, status, metadata`。
3. 为 readable text/extract 结果建立明确 retention policy，避免悄悄变成正文索引。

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

1. 为 artifact backend 定义 interface contract：put/get/list/delete/checksum/atomicity。
2. 增加 storage health endpoint，输出 packfile count、orphan count、missing reference count、total bytes。
3. 明确本地 packfile 并发写模型；若不支持多进程写，gate 中应提示。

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

1. 拆分 `site_ai/site_packages.py`：manifest、materialize、promote、codec load、artifact GC 分文件。
2. 将通用治理状态机抽到 `route_packages/`，`site_ai/` 只保留站点 AI 特有策略。
3. 为 agent 生成链路增加 preflight：CLI provider、MCP server、low-privilege DB URL、draft root 不在 repo 内、git snapshot 可用、max draft quota。
4. 给每个 package 输出 human-readable review dossier：样本 URL、codec quality、record diff、render screenshot/HTML、历史 acceptance 结果、risk flags。
5. 把 `template_tree` 的 codec contract 生成单页 reference，降低新贡献者理解成本。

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

1. 为脚本作者提供 `webarchiver script doctor <script.py>`，验证 imports、hooks、capabilities、render_view、DDL intent。
2. 将 runtime capabilities 生成文档，避免文档和代码分叉。
3. 对 custom table DDL 增加 dry-run SQL preview 和 migration id。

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

1. 明确 worker isolation matrix：进程、DB role、schema、env、filesystem、network、CPU/memory 各自覆盖什么。
2. 增加 worker preflight route/CLI，验证 trial DB URL、role grants、schema create/drop 权限。
3. 对 subprocess result 协议版本化，便于未来兼容。

### 2.17 `src/webarchiver/route_packages/`

```text
route_packages/
├── manifest.py
└── trial_staging.py
```

**完成情况：部分完成。**

- `manifest.py` 定义轻量 route package manifest：`manifest_version`、`package_kind`、`folder_id`、`entrypoints.router`、`capabilities.route_url`。
- `trial_staging.py` 承接 trial schema staging / promotion 类职责。

**问题与风险：**

- 文档里 route package 被定义为治理主路径，但当前目录本身没有 `service.py` / `repository.py` / `registry.py`；实际治理大多在 `site_ai/governance.py`。
- 如果未来 route package 不只服务 site-ai，那么当前边界需要重新梳理。

**改进建议：**

1. 将通用 package 状态机、selection、trial lifecycle、promotion、rollback 迁入 `route_packages/`。
2. `site_ai/governance.py` 改为调用通用 route package service，再附加 site-ai 的 codec/record/review 逻辑。
3. 文档立即标注当前现实：`route_packages/` 目前只承载 manifest 和 trial staging，不是完整 control plane。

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

1. 区分 AI provider “version smoke”、“small prompt smoke”、“site-ai agent dry-run smoke”。
2. 将 sandbox provider 不支持的状态暴露到 readiness snapshot。
3. 为 response cache 设置默认 TTL/size/operator clear 命令，并把隐私/敏感信息策略写清楚。

### 2.19 `auth/`、`ingest/`、`graph/`、`routes/`

```text
auth/
└── __init__.py
ingest/
└── __init__.py
graph/
└── empty
routes/
└── empty
```

**完成情况：历史残留/空壳。**

- `auth/` 当前只保留包边界，符合文档“旧身份、多用户、多工作区、token 模型已移除”的方向。
- `routes/` 是历史 DB-backed route 方向删除后的空目录。
- `graph/` 为空，当前候选发现不维护 source-target link graph。
- `ingest/` 为空，与文档中浏览器扩展 ingest 目标存在偏差。

**改进建议：**

1. 若不再使用，删除空目录，减少认知噪声。
2. 若未来要用 `graph/`，先写 `docs/graph-boundary.md`，明确链接图、站点结构图、模板图边界。
3. 若浏览器 ingest 是一期范围，补齐 `ingest/extension_ingest.py` 和 API；否则文档改为“handoff extension only”。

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

1. 增加 `tests/integration/`，使用明确 opt-in 环境变量运行 Postgres/schema/readiness/gate 测试。
2. 增加 schema drift test：连接 DB 时必须验证当前 revision 与 ORM fingerprint。
3. 对 extension 增加最小 JS test 或 browser smoke test。
4. 将 live-network 测试与常规单元测试分离，避免 CI/本地默认依赖外网。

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
- 改进重点是 live smoke、清晰 fallback metadata、extension 测试和权限/审计。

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

### P0：本机数据库 schema 与当前代码不一致

**现象：** productization gate 失败，缺少 `apex_domains.site_ai_generation_attempt_count`；`alembic current` 找不到旧 revision。

**影响：** 代码测试通过不代表本机系统可运行；readiness、frontier projection、site-ai trigger 都可能因 schema 漂移失败。

**改进：** 提供 destructive reset 或 schema drift repair。优先级最高。

### P1：route package 边界文档与代码位置不完全一致

**现象：** 文档强调 `route_packages/` 是治理主路径，但实际治理集中在 `site_ai/governance.py`。

**影响：** 新贡献者容易把通用 route package、site-ai package、script route 混在一起。

**改进：** 抽出通用 `route_packages/service.py` 或修正文档明确当前是 site-ai specific package governance。

### P1：核心模块过大

**现象：** `main.py`、`application/frontier.py`、`application/topic_learning.py`、`site_ai/site_packages.py`、`api/routes_replay.py` 等文件较长。

**影响：** 修改风险增大，单元测试虽多但阅读成本高。

**改进：** 按状态机、policy、persistence、presentation 拆包。

### P1：浏览器扩展 ingest 未闭环

**现象：** extension handoff 实现存在，但 `src/webarchiver/ingest/` 为空，plugin status 有过度承诺风险。

**影响：** “浏览器扩展单页采集/时间窗口采集”容易被误读为已经实现。

**改进：** 要么补齐 ingest API，要么把文档/前端改成 human handoff-only。

### P2：真实环境验证不足

**现象：** anti-bot、Playwright、AI agent、extension 主要依赖单元测试和 mock。

**影响：** 产品化时最容易在外部依赖、浏览器环境、DB 权限、AI CLI 配置上失败。

**改进：** 建立 opt-in integration suite，默认不跑外网，使用本机模拟站点和临时 Postgres。

## 5. 总体功能框架改进路线

### 阶段 A：先恢复可运行产品化基线

1. 清理或重建本机 PostgreSQL schema，使 `alembic current` 能识别 `0099_final_schema`。
2. 运行 `alembic upgrade head`、`bootstrap`、`readiness-snapshot`、`productization-gate`，直到 gate 输出 `ready`。
3. 在 gate 中加入 schema revision/fingerprint 检查，避免未来再次被 readiness SQL 才发现。

### 阶段 B：收敛边界，减少认知负担

1. 明确 `route_packages/` 与 `site_ai/` 的关系：通用治理放前者，站点 AI 策略放后者。
2. 删除或解释空目录：`graph/`、`routes/`、`ingest/`。
3. 拆分 `api/runtime.py` 与长编排模块，形成更清晰的 service graph。

### 阶段 C：强化运行闭环

1. 为 capture → storage → replay → search 增加一套本机端到端 smoke。
2. 为 frontier 增加 small local crawl fixture：seed → candidate → run-next → attempt → learning evidence。
3. 为 site-ai 增加 agent dry-run fixture：不用真实 LLM，验证 draft lease、materialize、trial、approval 全链路。
4. 为 handoff extension 增加模拟 challenge 页和 cookie submit smoke。

### 阶段 D：提升可观测性与 operator UX

1. route inventory、schema fingerprint、artifact health、worker isolation、AI provider smoke 都进入 `/api/readiness`。
2. 前端 dashboard 显示：DB schema 状态、frontier queue、latest attempts、site-ai package 状态、handoff pending。
3. 失败结果统一输出 low-cardinality `error_kind`、`reason`、`next_action`。

### 阶段 E：再扩展产品能力

1. 单 topic frontier 固化：唯一 active profile、明确 scorer version、review queue 与配置 schema。
2. 可选 graph 能力：只有在明确链接图/站点结构图用途后再填充 `graph/`。
3. 更强隔离：如未来需要，增加 OS/container sandbox，但不要破坏当前本机直装路线。
4. 可选正文索引：只有在明确 retention、安全、存储成本后再启用；否则保持 metadata-only。

## 6. 建议的近期任务清单

按优先级排序：

1. **修复本机 DB schema/gate：** 解决旧 Alembic revision 和缺列问题。
2. **新增 schema drift checker：** 让 gate 直接报告 revision 与 ORM 差异。
3. **修正文档现实差异：** `route_packages/`、`ingest/`、search 文案。
4. **拆 `api/runtime.py` 与 `main.py`：** 降低服务组装和 CLI 维护成本。
5. **抽 route package 通用治理：** 将 site-ai 专用治理与通用 package lifecycle 分层。
6. **增加 integration smoke：** Postgres、capture/replay、frontier、site-ai dry-run、handoff extension。
7. **补 operator dashboard：** schema status、gate reasons、frontier queue、package review、handoff pending。

## 7. 总评

WebArchiver 的架构方向已经比较成熟，尤其是三主线拆分、脚本优先、trial 晋升、artifact-first、runtime frontier queue、codec/template-tree 这些决策具有一致性。当前最大短板不是“没有功能”，而是 **功能已经很多，需要把现实边界、产品化环境、长模块复杂度和 operator 体验收敛起来**。

在下一阶段，建议不要继续大幅增加新能力，而是先把 P0/P1 的工程债务清掉：数据库 schema/gate、route package 边界、空目录/文档差异、核心模块拆分、integration smoke。完成这些之后，系统会更适合在单 profile、单 topic 边界内继续强化真实站点 AI crawler 和更强 anti-bot 能力。
