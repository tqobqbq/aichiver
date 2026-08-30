# 代码精简、重构与优化执行方案

> 状态：Historical / Superseded。本文只保留2026-08-23至24的执行事实；其中的PackageTree、candidate source、accepted ref、runtime pointer、Authoring MCP/DB和热路径描述已被`docs/2026-08-24-code-redundancy-audit-and-fresh-refactor-plan.md`取代，不得继续作为现行合同或后续执行基线。
>
> 遗留项对账见 [docs/2026-08-28-post-audit-orphan-cleanup-execution-plan.md](2026-08-28-post-audit-orphan-cleanup-execution-plan.md) §1.3。

本文记录 2026-08-23 对当前 dirty working tree 的只读审计结论、已确认的删除决定和后续执行状态。
产品需求仍以 `requirements-and-framework.md` 为最高仓库权威；运行时语义依次服从 `architecture.md`、
`persistence-principles.md` 和 `repository-structure.md`。本文不创造兼容要求，也不以历史测试数字替代当前验证。

## 目标

- 在满足归档、Frontier、Site-AI governance/authoring/execution 和 learning 合同的前提下，删除零行为、未接线、
  仅测试消费和被新实现取代的代码。
- 项目尚未投入运行，不保留旧 HTTP API、旧 import、旧 schema、旧实验 profile 或测试专用 production facade。
- 优先减少状态面、动态入口和重复事实；其次合并重复 parser/validator/codec；最后优化热路径。
- 不以删除一致性复验、事务边界或 capability boundary 换取表面行数下降。

## 已确认的产品决定

### 退役未实现控制面

以下垂直切片当前只有零字节 source、失效客户端、陈旧测试或过期文档，不属于最高权威产品目标，按端到端退役处理，
不恢复旧实现：

- `/api/executions/*` 与前端 Recent Activity / ExecutionState；
- `/api/settings/*` 与通用 runtime settings 编辑页；
- `/api/tables/*` 与通用数据库浏览页；
- `/api/human-labels/*` 与 GenericHumanReview；保留 Site-AI review 和 topic review；
- `/api/search` 与空 `aichiver.search` 包；归档查询统一使用 `/api/archive/urls`、`/api/archive/history`。

退役必须同时删除 source、client、types、CSS、非空旧测试、route inventory 行和现行文档声明，不允许只清空文件。

### 收缩发布边界

- G2 benchmark/evidence 属于顶层 `benchmarks/g2`，不进入生产 wheel；benchmark CLI 与 sealed evidence 继续保留。
- `site_package_sdk` 保留为 package 作者的稳定 import facade；`aichiver_site_package_sdk` 保留为实现包，但只维护一份 canonical export list。
- minimal/standard/full package 模板保持自包含；重复 lifecycle 和 handler 示例不是 runtime 双栈。
- `local_experiments/` 继续作为正式 CLI authoring 迁移来源；胜出能力迁入后删除一次性 probe、旧 profile 和被取代实现。

### Authoring 收敛顺序

正式 generation 当前仍依赖 MCP broker 数据面。只有在全库 SQL、原 packfile direct read、普通 candidate 文件和严格终态 JSON
迁入正式 CLI flow 后，才删除被取代的 MCP 数据面、Artifact JSON/base64、summary parser 和兼容路径。不能先删当前唯一生产链。

## 不可破坏的不变量

- execution 与 governance child entrypoint 的 capability 差异；
- accepted/current/candidate/release/repository 的只读、稳定 frame、workspace、immutable release 和 Git 写侧分工；
- root transaction settlement、COMMIT unknown readback、CAS、SAVEPOINT、latch、lease、quarantine 和 leadership；
- capture persistence 与 replay 两个入口的 fail-closed graph verification；共享 kernel 后仍需双边调用；
- Artifact packfile 的 fsync、inode/path identity 和 locator 校验；
- governance 执行前 pin 与 settlement 前重采样；
- public `CaptureRef(kind, id)`、browser decimal-string identity、URL digest 命中后的完整 path 比较；
- fully trusted package 模型以及 validation rollback、activation commit、periodic/frontend operation 的不同结算语义；
- learning feature/schema 版本和 sealed benchmark digest。改变字节语义必须显式升级 profile，不得静默重冻。

## 阶段 0：正确性与安全分叉

状态：已完成。

- 统一 execution worker profile，避免 API shared worker 回落到缺少 authoritative page-reward resolver 的默认入口。
- 合并 CLI topic seed/reset 内核，所有入口使用相同表锁、`score_version` 上限和 SQL。
- provider 选择统一使用规范化后的名称，修复带空白/大小写输入丢失 Codex model/effort 的问题。
- Replay POST 使用有界流式 body reader；上限由应用配置所有。
- 删除或重命名“`--delete` 但从不删除”的 Artifact cleanup 模式，避免虚假控制面。

## 阶段 1：零行为与死代码删除

状态：已完成。此前因并发修改暂缓的 `authoring/agents/supervisor.py:fail_validation` 已在复核后删除，不再有例外。

- 删除全部零字节 production/config 文件及对应零字节测试。
- 端到端退役 executions/settings/tables/generic-human-labels/search。
- 删除仓内零消费者的 worker/runtime/authoring/learning/persistence helper、wrapper、property 和 export。
- 将测试专用 backend、network policy、metrics/history、candidate publication facade 移入测试或直接删除。
- 删除未使用依赖：`pglast`、`Pillow`、`openai`、`python-multipart`、`pytest-cov`；`cryptography` 移入 dev。
- 清理 `__pycache__`、`.pyc`、`*.tsbuildinfo`、`.pytest_cache`、可重建 dist/egg-info；缓存规则写入 `.gitignore`。

## 阶段 2：结构收缩

状态：除 authoring CLI 数据面替换外已完成；该替换是独立产品迁移，不伪装成可先行删除的冗余。

- G2 benchmark/evidence 已物理迁出 `src/aichiver` 到顶层 `benchmarks/g2`，production package tree 不再包含实验代码。
- SDK facade 已复用实现包 canonical `__all__`，无消费者 barrel/deep-import 转发与 Package Zero pass-through subclass 已收缩。
- 未使用依赖、Makefile 重复安装路径、确定性 local experiment 和可重建生成物已清理。
- CLI authoring 胜出链迁移与被取代 MCP 数据面退役尚未实施。
- `learning.model` 根包已收缩为 marker；production、benchmark 和 tests 全部直接导入 checkpoint、families、ensemble、FTRL
  或 schema owner，不再在 import package 时 eager 加载整棵模型实现。
- ASGI builder 与模块级 `app` 分离，builder import 不再隐式构造一份无用 application。
- readiness 保留四平面 payload；API learning slot 只保留 disabled lifecycle/status/close，虚假的 predict、record、counter、
  observation snapshot 和 `require_learning()` 能力面已删除。
- 已删除 2177 行、已经漂移的逐文件流程说明；目录 ownership 只由 `repository-structure.md` 维护。

## 阶段 3：重复 primitive 合并

状态：已完成本次审计中有相同字节语义和异常边界的合并。proxy 聚合/min 查询、schema fingerprint cache、JavaScript join
路径、ensemble 单次 feature 校验和前端共享 API/type 收缩也已保留。没有为了追求同名 helper 数量而跨 capability 或事务边界合并。

每项只建立一个有明确 owner 的窄 leaf，不创建通用 `utils.py`：

- length-prefixed framing；
- strict JSON、duplicate-key、non-finite 解析；
- SHA-256 字符串 predicate，不新增摘要计算；
- positive limit、timeout、periodic interval validator；
- Artifact locator URI、canonical unsigned decimal、structured Content-Type；
- origin value object；
- versioned/scope-bound/filter-bound cursor；
- package/source path 与 stat identity primitive；
- template-tree literal/default/tag helper；
- capture/replay graph verifier kernel。

### 已完成的精确合并

- Archive history/identity cursor 已统一到 versioned、scope/filter-bound、2048-byte bounded `api.pagination` kernel；fresh tree
  不保留无版本 cursor compatibility。
- Artifact binary digest 到 wire hex 统一由 `artifact_identity.py` 验证；archive query 与 replay 的 exact integer ID 复用
  replay validation owner，各层只保留自己的 HTTP/domain 异常投影。
- `strict_json.py` 是唯一 duplicate-key/non-finite parser；frontend action、trusted worker、learning RPC、checkpoint、policy、
  workflow feedback/delete 和 authoring MCP/broker 均复用它，各入口自己的 body/递归上限和错误 kind 不变。
- `fixed_point.py` 统一 exact-int、finite-number、closed-unit 和 fixed-point clamp；frontier、learning、feedback 和 SDK 不再复制
  同语义校验。`monotonic_deadline.py` 统一 coordinator 与 fast-feedback 的 monotonic deadline/lock acquisition。
- HTTP origin canonicalization/matching 统一到 `api/origin.py`；有界流式 request body 统一到 `api/request_body.py`。
- CLI 单消费者 wrapper 已内联，测试专用 composition facade、虚假的 `small-prompt` gate mode 和重复 preflight mode 已删除；
  direct database 命令只在真正需要 archive/replay/bootstrap service 的分支惰性构造依赖。
- frontend 使用单一 route config、共享 wire DTO/query/formatting 和 evidence predicate；Site-AI byte page 在消费点执行统一校验。

看似重复但暂不合并：execution/governance frontend forwarding、workflow/delete store 的 claim/lock、capture/replay 的
双入口 graph verification。它们分别保护 capability、fence 或 fail-closed 边界。

## 当前低风险冗余清单

2026-08-24 已完成：

- 删除 `api/deps.py` 中零消费者的 `DbSession = Session` compatibility alias 和 export；所有 route 继续直接使用 `Session`。
- `source/releases/materialization.py`、`pointers.py` 直接从 `release_integrity.py` 的 owner 导入常量/codec；删除
  `releases/files.py` 的间接 private re-export，以及完全无消费者的 `_read_plain_file`、`_require_read_only_tree`。
- 删除 frontend 无消费者 `StatusCard` 及其专属 `.label`、`.panel .detail`、`.status-value.*` CSS；删除
  `reviewKeys.topic`、`crawlKeys.frontier` alias、feature-local `CaptureId` re-export、`.text-link`、`compact-form`、
  重复 mobile `.package-file-browser` 声明和不存在 lint 配置时的 ESLint suppression comment。
- 保留 2026-08-23 已完成的三个零消费者常量删除：`GLOBAL_KNOWLEDGE_INDEX`、
  `CANDIDATE_KNOWLEDGE_BASELINE_ENV`、`CODEC_REGION_MAX_LIMIT`。

同轮完成的低风险项：

- 单消费者 HTTP/body/session/commit wrapper 已内联，commit 前 scope fence 保持不变。
- 只有测试消费的 `compose_package_inputs` production facade 已删除；测试改用真实 builder。`RuntimeSlots` 保留内部类型但不再 export。
- `small-prompt` 虚假 gate mode 已删除，authoring preflight 只保留独立 CLI command。
- database-only CLI 按 handler 惰性构造 bootstrap/archive/replay service；status/storage 命令不再付出无关初始化成本。
- disabled API learning runtime 已删除 prediction/record counter、`observation_snapshot` 和 API `require_learning()`，只保留四平面
  状态合同与幂等 close。

结构级状态：G2 benchmark 已整体迁到 `benchmarks/g2`，脚本、sealed source path、测试和文档同步使用新 owner，且不保留旧 import。
authoring MCP 仍是正式 generation 唯一数据链，不能在 CLI/direct SQL/packfile replacement 完成前删除。

## 阶段 4：热路径优化

状态：部分完成。schema fingerprint cache、proxy 聚合、ensemble 单次校验之外，本轮又完成 Artifact storage 生命周期复用、
target catalog 已验证 tree 复用和 readable-text 单次 HTML parse；2026-08-28 对账确认下列三项遗留待办已落地，其余未完成项继续明确保留，不能把局部优化写成整条链已缓存。

已完成：

- `ArtifactStorageProvider` 在显式 operation/service lifecycle 内惰性构造一次 byte storage；同一 operation 的
  `ctx.store_artifact` 与 `ctx.archive` 共享实例。provider 不是全局 service locator，fsync pending state 仍绑定 SQLAlchemy Session。
- release verifier 返回已经验证的 `PackageTree`；governance-owned target catalog 复用该 tree，不再为每个 current release 二次扫描。
  execution-facing `CurrentReleaseReader` 公共面仍只有 `current()`，没有扩大 capability。
- `readable_text_and_signal()` 一次 HTML parse 同时生成原有 readable preview 与 signal；page feature extraction 不再重复解析同一文档。
- frontend route/DTO/query/format/evidence primitive 已统一，删除重复 state/type 和失效组件。

2026-08-28 遗留项对账（已完成）：

- template plan cache 生命周期与容量上限：`src/aichiver/site_ai/template_tree/plan.py` 的有界 LRU（默认 256，`AICHIVER_CODEC_PLAN_CACHE_SIZE` 可调），并提供 `plan_cache_info` / `clear_plan_cache`。
- template induction 复杂度上界：`src/aichiver/site_ai/template_tree/induce/` 的 envelope、hybrid 与 LCS 限额（含 `_ENVELOPE_EVIDENCE_LIMIT`、`_HYBRID_KEYED_ROW_CANDIDATE_LIMIT`、`_HYBRID_LOCAL_ANCHOR_LIMIT`）。
- frontend Overview 聚合 DTO 与定向 polling：`frontend/src/features/overview/` 的单一 Overview DTO/query 与状态变化定向失效。

仍保留：

- schema readiness 使用批量 catalog 查询并按 revision/短 TTL 缓存静态 fingerprint；
- Overview、suppression、proxy readiness 使用条件聚合，消除 N+1 和全量 Python materialization；
- HTTP client 在 worker 生命周期内按安全参数复用；
- frontend asset 使用已有 revision/materialized digest 和认证 manifest，避免每个文件请求重扫整棵 release；
- authoring operation 持有一次验证后的 immutable reference snapshot，保留实际文件的 fd/stat/digest 复验；
- candidate baseline 必须有生命周期/容量上限；
- disabled learning 每个 operation 冻结一次 lineage/status，不构造不会消费的 page/link model features；

可选优化（不属于当前未完成项）：

- `src/aichiver/learning/topic/features.py:_dom_evidence` 的 DOM evidence 第二遍解析仅在 learning 启用后进入生产热路径；当前 learning disabled，登记为后续共享 parse tree 的可选优化，不是当前生产问题。

## 验收门

每个阶段完成后必须重新取得当前工作树证据，历史文档中的测试数字不得复用：

1. 严格 Python collection 与 non-integration tests；
2. contract tests，特别是 import boundary、route inventory、SDK public surface；
3. frontend TypeScript build 和 tests；
4. opt-in PostgreSQL integration，未配置时只能记录为未取得证据；
5. fresh migration/bootstrap/schema drift；
6. worker spawn、COMMIT unknown、frontend revision、provider 和 browser smoke；
7. learning 继续保持 disabled，直到真实数据、F0 和 Gate A-E 完成。

## 审计起点与当前状态

审计起点曾存在至少 42 个零字节 production/config 文件、约 21 个零字节测试、14 条 inventory 旧路由、进入 wheel 的
`aichiver.g2_benchmarks` 和大量缓存；这些是历史起点，不再描述当前树。

当前状态：

- 五类未实现控制面及对应前端、测试和 inventory 已退役；archive search 与两个保留 review 边界已明确；
- G2 benchmark 已迁出 production source tree，setuptools 只从 `src/` 发现 package；
- SDK 只维护 canonical export list；frontend 依赖安装使用 `npm ci` stamp；可重建生成物已清理并纳入 ignore 规则；
- CLI 虚假入口、测试 facade、API disabled-learning 假执行面、`learning.model` eager barrel 和本轮确认的重复 primitive 已删除；
- 单次 readable-text HTML parse、target catalog verified-tree 复用与 operation-local Artifact storage 已落地；schema 全批量化、
  disabled-learning feature fast path、HTTP client reuse、frontend release tree cache 等更大优化仍未实施；
- CLI authoring/direct SQL/packfile replacement 尚未完成，因此 MCP 仍是正式 generation 唯一完整数据链；
- 当前 production Python 静态扫描无未使用 import；`site_package_sdk/__init__.py` 的 star import 是有意的 public facade，
  不能按 pyflakes 的局部判断删除；
- 2026-08-24 当前树验收为：Python `4786 passed, 566 deselected`，独立 contract 94 项通过；frontend TypeScript/Vite build
  通过，13 个 test files / 45 tests 通过；primitive/codec/storage/learning 定向回归 287 项通过；
- `pyflakes src/aichiver src/aichiver_site_package_sdk tests benchmarks`、全树 compileall 和 `git diff --check` 通过；
  `src/site_package_sdk/__init__.py` 的 canonical star import 是有意 public facade，也是 standalone pyflakes 唯一无法静态解析的例外；
- 566 个 opt-in integration 项未在默认 suite 执行；也未取得 live provider、真实 browser、fresh deployment、真实 PostgreSQL
  并发或 production worker smoke 证据，不能由单元/契约通过替代。

## 执行记录

- 2026-08-23：完成全仓只读审计；确认退役旧控制面、收缩 benchmark/SDK/authoring 边界并建立本执行方案。
- 2026-08-23：完成正确性分叉和零行为清理；当日因并发修改暂缓 `supervisor.py:fail_validation`。
- 2026-08-23：完成 SDK facade、G2 wheel exclude、依赖/Makefile、生成物、确定性 local experiment 与低风险热点收敛；
  G2 物理迁移、CLI authoring/MCP retirement 和高风险热路径继续保留为未完成项。
- 2026-08-23：以实际 router 挂载重写 route inventory，收口 README、repository ownership 与 current-state 说明。
- 2026-08-23：作者 review 知识流删除未接线的 `write_global_knowledge` 与
  `promote_candidate_knowledge` facade；测试和布局契约统一使用 reviewed snapshot/CAS API，另删除三个无读取点常量。
  作者 review/layout 及知识作用域测试通过。
- 2026-08-24：复核需求、四平面 composition、archive/replay、release durability、authoring、learning、CLI 和 frontend；
  完成上述低风险 dead export/private forwarding/frontend 清理。一次并发执行两套 fsync-heavy release tests 时触发 2 秒
  等待超时；停止并行后该用例单独通过，最终全量 suite 无失败。
- 2026-08-24：继续完成 cursor/hash/ID/origin/strict JSON/fixed-point/deadline primitive，删除 CLI/API 假入口、
  `supervisor.fail_validation` 与 `learning.model` eager barrel；落地单次 HTML parse、verified release tree 复用和 lifecycle-owned
  Artifact storage，并更新 frontend 共享 route/DTO/query/format/evidence 边界。
- 2026-08-24：清理 authoring/MCP 测试拆分时遗留的 35 份宽 import header 和一处无效测试对象构造；测试代码与 production
  一样保持无未使用 import。
