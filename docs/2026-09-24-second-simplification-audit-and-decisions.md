# 第二轮代码与流程精简审计及决定（2026-09-24）

本文取代 [2026-09-19 精简审计](2026-09-19-code-and-workflow-simplification-audit.md)（其 26 组建议已处理，含部分实施与经证据否决的候选；该报告只作历史记录），是当前唯一有效的精简审计记录。
第 3 章是用户已确认的取舍，第 5 章登记执行状态；产品约束仍以[需求与框架](requirements-and-framework.md)为准，
本文不建立平行需求合同。

截至 2026-10-04，阶段 1–5 的实现已完成，含文档核对后新增确认的 fast feedback 与独立 fetch failure 要求。
本轮落地范围和测试见 5.5；真实模型质量、Learning Gate 与规模证据仍按领域合同单独验收。
`apex_blacklist` 合并决定已撤回，继续保留独立表。
第 4 章保留实施前发现，第 5 章及其后续修订才说明哪些改动已经落地；测试数字仅属于所列日期的工作树。

## 1. 范围、方法与基线

以 2026-09-24 dirty working tree（含当时未提交重构）为基线。方法：

- 逐段阅读生产代码、文档与测试；
- 从生产入口做 AST 模块级可达性分析，入口包括 `aichiver.main`/`aichiver.app`、Cell 工厂字符串
  `aichiver.packages.factory:build_production_environment`、`site_package_sdk` 懒加载导出表、migrations 和 Package 0；
- 符号级引用扫描（排除 `__all__` 字符串与装饰器注册）和 8 行窗口克隆扫描。

静态引用搜索不构成动态调用的数学证明；每项删除前逐一复核字符串引用、monkeypatch 与文档合同。

| 范围 | 文件 | 物理行数 |
|---|---:|---:|
| `src/aichiver` | 323 | 61,825 |
| `src/site_package_sdk` | 45 | 13,578 |
| `tests` | 314 | 73,611 |
| `benchmarks` | 25 | 17,052 |
| `frontend/src` | 73 | 5,731 |
| `docs` | 49 | 8,885 |

实施前验证基线：默认 unit/contract 门 **3,640 passed、486 deselected**（299.72 秒）；PostgreSQL integration
**486 passed**（141.76 秒，本地 PostgreSQL 18.6；原记为 16，2026-10-04 更正）。

## 2. 继续有效的保留边界

以下边界继承自 2026-09-19 审计并经用户确认，精简时不得突破：

- 概览与抓取页面的规模统计允许按需刷新或短时缓存；调度、归档、审核及发布所依据的事实实时读取与校验。
- Git GC、源码导出缓存清理等回收合并在一个显式维护入口。
- 项目未上线、没有存量数据，不为旧命名、旧 API、旧数据格式保留双轨兼容。
- 非零 package 的 current source 由数据库 current commit 决定；Git refs 只维护可达性。
- exact commit 验证与人工审核、review epoch/currentness 校验、drain 与并发发布保护。
- live 正常返回提交、validation 回滚、activation 原子发布，以及不确定 COMMIT 的具体业务 readback。
- Capture/Artifact/URL 身份、引用完整性、真实唯一约束、必要的锁和 CAS。
- URL admission、单 deque、known-COMMIT 后的 fast feedback；队列状态不写入展示缓存。
- Learning 与 Template Tree（含 `tool.py` 等 authoring 能力储备）；词级流式统计、根事务结算、SAVEPOINT 回滚、
  人工词库审核和既定衰减语义。
- 严格 Hash 禁令；PostgreSQL 与唯一 fresh schema；不新增迁移兼容层、通用 execution ledger 或新的后台维护系统。

## 3. 本轮用户决定

| 议题 | 决定 |
|---|---|
| Schema 单一来源 | **以 ORM 为准。** `0001` 迁移改为 `metadata.create_all` 加 ORM 无法表达的少量 SQL；drift 检查改用 Alembic `compare_metadata` 加少量自定义检查；测试与生产使用同一建表路径 |
| LLM 页面标注 | **现在接线。** 通用 LLMAdapter 增加“提示 + JSON schema → 结构化结果”的一次性调用，先用 Codex CLI 实现，沿用 authoring 的 adapter/model/effort 配置，不新增密钥；由 Topic 审核页手动批量触发既有 `/llm-labels/batch`；沿用现有权威模型（人工标签优先，LLM 标签以 confidence 为样本权重参与训练） |
| 训练样本导出 | 删除没有调用方的 `training-examples/export` 与 `/snapshot` |
| LLM term 决策 | term 候选只由人工审核；删除未使用的 LLM term 决策路径 |
| 人工标注接口 | 只接收 label；confidence、reason codes、evidence 与 provenance 由服务端填写 |
| Frontend 发布 | **取消旧版本保留期。** 删除 release manifest 表、retention 状态与维护清理步骤；URL revision 直接使用 commit OID（Package 0 使用部署 revision）；非 current revision 的静态资源返回 410，action 返回 409；每个 package 只保留 current 的物化文件 |
| `benchmarks/g2/learning_frontier` | 保持现状，不删减 |
| `infra/durable_fs.py` | 降为普通的临时文件 + fsync + rename；package 与 LLM shell 同属可信边界 |
| `apex_blacklist` | **保留独立表，不合并到 `apex_domains.status`。** 2026-10-04 用户撤回此前合并决定；现有 `banned` 状态保留 |
| multipart boundary | 改为代码常量，删除配置项、生成命令和 Cell 透传 |
| `time_only` 生成预算档 | 删除 |
| SDK 未使用接口 | 删除 9 个组合 context Protocol 与 `ApexContextFactory`；编写指南已描述的 `Urls`、`HookChain` 能力保留 |
| Package 0 revision | 不再手工配置；固定为常量 `deployment`，不计算源码摘要，相关冗余校验删除（2026-10-04 修订） |
| 防御式校验 | 只在信任边界校验：HTTP/API 输入、数据库读回、Pipe、配置文件与外部进程输出 |
| Codex adapter | **直接运行本机 CLI**（2026-10-04 修订，取代 09-25 的“按可信模型收缩”）。每个 turn 构造一条 `codex exec` 命令直接运行，使用本机 auth 与 settings，只附加 model、effort、输出 schema、续接 session 与模型 shell 直连参数。不设工具调用与 token 上限（实验与正式运行都不设），只保留每 turn 墙钟超时与 cgroup 进程树清理；删除进度/空闲超时。主线三实验在保证生成质量的前提下以减少工具调用和 token 为优化目标 |
| LLM 配置 | adapter/model/effort 在启动时固定，修改后重启生效；删除“每 turn 读取配置、变化时换 session”的需求（2026-10-04） |
| fast feedback | **所有模式统一使用。** 不按 learning/training 开关增加判断；Learning 开启时用快速抓取取得的 Y 匹配内存 X，减少驻留。已移除 `policy.updates` 对快速抓取的门控，见 5.5（2026-10-04） |
| Learning Gate | **分阶段开放。** 通过对应及前序 Gate 后开放相应模式，不要求后续 Gate 全部完成：A→shadow、B→training、C→admission、D→active、E→expansion_active。当前未取得通过证据，配置继续 disabled（2026-10-04） |
| fetch failure | **独立保存失败记录。** selected canonical GET 的 transport failure 独立保存，使用 selection 冻结的四字段 baseline CAS；package 同时异常时与 processing failure 在独立短事务原子结算。已实施，见 5.5（2026-10-04） |

## 4. 实施前审计发现

### 4.1 可直接删除

| 编号 | 内容 | 依据 |
|---|---|---|
| A1 | `capture/requests_capture/`、`capture/network_policy.py`、`capture/proxy_context.py`（源码约 1,300 行，测试 1,255 行） | 生产不可达；Cell 实际使用 `infra/http.py` 的 `DirectHttpClient`。原契约测试把包自身 `__init__` 的导入算作消费者，未能发现 |
| A2 | frontier 结算层 `SuppressionChange`、`ProcessingSettlement*`、`FailureCountAction`、`build_*_processing_settlement` | 生产在 `FrontierRunner._record_outcome` 中直接结算，这些类型只被测试使用 |
| A3 | 约 30 个零引用符号（codex policy 常量、`validation_diagnostic_contract`、`WIRE_FORMAT`、`reservation_count`、`discard_claim`、`CellEnvironmentFactory` 等） | 引用扫描 |
| A4 | 约 40 个只被测试调用的生产符号 | 逐项判断：非公开能力删除并调整测试；编写指南已描述的 SDK 能力与 Template Tree 保留 |
| A5 | 迁移中无人使用的 `aichiver_control` schema 与过时注释 | 随 schema 单一来源改造一并删除 |
| A6 | `CoordinatorLearningRuntime` 的 9 个计数器与 `observation_snapshot()`；只有 learning 使用的通用 `RuntimeStatus` | 计数器只有测试读取；`RuntimeStatus` 的 4 种 plane、6 种状态只用到 1 种和 2 种 |
| A7 | 124 个只剩 `__pycache__` 的空目录；空包 `application/review/` | 误导目录结构 |
| A8 | 从未传入或立即丢弃的参数：`RuntimeServices.discovery_ingress`、`take_page_reward_observation(public_page_reward)` | 引用扫描 |
| A9 | `.env.example` 的“disposable workers”与空 Fetch proxy 段 | 与当前 Cell 模型不符 |

### 4.2 流程精简

- **B1 关键词匹配器。** 现以单行表 `topic_keyword_matcher_state.generation`、5 秒轮询线程与生命周期锁实现跨进程失效，
  但唯一写入者是同进程的 term 审核 API。改为审核提交后直接刷新，删除表、线程与 generation。
- **B2 fast ingress。** Cell 提交后先调用 `learning.discovery`，未处理时再逐个调用 `frontier.fast`；生产中 learning
  总是存在，第二条路径只在测试组合中触发，`DirectUrls._fast_url_ids` 只是 feedback URL ID 的副本。只保留一条路径。
- **B3 Learning checkpoint。** 每次 checkpoint 为每族写 3 个 member、1 个 calibration 与 1 个 manifest，旧 generation
  从不清理，启用 Learning 后持续累积文件。改为每族一个文件、临时文件后原子 rename；manifest、generation 与
  unavailable 标记不再需要，约 1,100 行手写序列化可大幅收缩。`app.py` 中第二个 `FamilyCheckpointStore` 一并去掉。
- **B4 term mining。** 每写一个新 GET Capture，都重新读取并解析 `config/topic-profile.json` 并查询全部已批准词。
  改为在 Cell 内缓存 profile 与词表；根事务结算与 SAVEPOINT 语义不变。提交时单行 `topic_term_mining_state`
  的 `FOR UPDATE` 使带正文的 Capture 提交串行，属保留语义，只记录为性能观察。
- **B5 诊断入口。** 存储健康有 CLI `storage-audit`、`storage-health`、`/api/readiness/storage` 与 deep readiness 四个入口；
  Agent 预检有 CLI 与 `/api/readiness/site-ai-agent` 两个入口，两个 API 均无调用方。收敛为在线 readiness 与一个离线检查
  命令；Makefile 删除与 `local-*` 重复的目标。
- **B6 配置单一来源。** 目前有 pydantic `Settings`、CLI 的 `_ClientSettings`（重复 `APP_ORIGIN`）与散落的
  `os.environ` 三套；`AICHIVER_SITE_AI_LLM_MODEL/EFFORT` 实际不生效；`multipart_boundary` 在 Cell 内同时来自
  config dict 与 `get_settings()`；`sweep.urgency_max` 只能等于代码常量。统一进 `Settings`，Learning policy 与
  topic profile 改用 pydantic 模型解析。

### 4.3 合并重复

- `URGENCY_MAX` 两处定义；`FrontierUrgencyFacts` 与 `UrlUrgencyState` 同字段同校验；`app.py` 约 45 行逐字段搬运，
  `FrontierSweepPolicy` 的两个 Protocol 只有一个实现。
- package source 的 `CommitExport`、`PackageExport`、`RuntimeSnapshot` 表达同一事实。
- Cell context 的 `DirectContextDependencies`、`DirectContextFactory`、`DirectOperationContext` 三层同字段。
- 重复 helper：template_tree 的 `_default_value`、`_literal_html` 与四个 `append`，以及散落的 `_nonnegative_int`、
  `_number`、`_require_open` 等校验函数。
- 克隆块：`api/archive/history.py` 与 `identities.py`、`api/authoring/candidates.py` 与 `api/packages/routes.py`、
  GET/POST Capture 模型对。
- forkserver 初始化、单 worker 检查、`index` 与 `spa_fallback`、两个 savepoint helper 各重复一次。

### 4.4 去除过度抽象

- Artifact 存储只有本地 packfile 一种实现，却保留 `ArtifactStorageProvider` 双层包装、存储 Protocol 与 capability
  分支、恒为 `None` 的 `StoredArtifact.version_id`，以及先拼字符串再解析的 locator。
- `PackageRepository` 由 5 个 mixin 组成门面并再次转导出。
- `RuntimeServices` 使用字符串分发和手写参数个数检查，并对具体 learning 对象做 getattr/callable 探测。
- URL 身份代码分散在 7 个模块；URL 创建函数位于 `archive/artifacts/shared.py`，层次倒置。
- 防御式检查规模：`raise TypeError` 447 处、`isinstance` 988 处、`type(x) is` 301 处；内部 dataclass 普遍在
  `__post_init__` 中自我规范化。按第 3 章原则逐模块收缩。

### 4.5 测试与文档

- 删除随 A 组代码失效的测试；用“从生产入口可达”替换“模块有导入者”的契约检查；删除旧模块名黑名单测试。
- 删除只为兼容旧链接存在的指针文档；已执行完的日期方案在把仍有效的决定并入现行文档后删除。只删除已纳入 Git 的文件；
  未跟踪的日期文档（如 2026-09-03、2026-09-07、2026-09-19 三篇）没有 Git 历史，删除前须先提交或另行确认。

## 5. 执行阶段与状态

以下状态截至 2026-10-04。

每个阶段完成后运行默认 unit/contract 门与 PostgreSQL integration；涉及前端时运行前端测试与构建。
完整测试运行期间不修改受快照保护的源码目录。

| 阶段 | 内容 | 状态 |
|---|---|---|
| 1 纯删除 | A1–A4、A6–A9；训练样本导出端点；`time_only`；SDK 组合 Protocol；LLM term 决策路径；可达性契约测试；指针文档 | 完成（见 5.1） |
| 2 流程精简 | B1–B6 | 完成；原阶段见 5.2、5.3，10-04 后续见 5.5 |
| 3 结构决定 | schema 以 ORM 为准（含 A5）；取消 frontend 保留期；`durable_fs` 简化 | 完成（见 5.5） |
| 4 合并与去抽象 | 4.3、4.4 与边界校验原则（Codex adapter 已提前完成，见 5.3） | 完成（见 5.5） |
| 5 LLM 标注接线 | LLMAdapter 结构化调用、AppResources provider、审核页批量按钮、人工标注接口简化 | 完成（见 5.5） |

### 5.1 阶段 1 执行记录

验证：默认 unit/contract 门 **3,529 passed、485 deselected**（减少部分为随删除代码失效的测试）；PostgreSQL integration
**485 passed**（172.73 秒）；前端 `tsc -b`、vitest 63 passed，已重新构建 `web/dist`。

与第 4 章的差异及新发现：

- **A3 保留 `reconcile_terminated_attempt`。** 它是 Codex stream budget 账本在超时、停滞、预算耗尽与取消路径上的结算入口，
  但自 stream budget 重构后已无调用方：被终止尝试的用量不会结算进账本，属回归而非冗余。用户随后决定完全不设
  工具调用与 token 上限（见第 3 章），账本与该方法一并删除（见 5.3）。
- **A4 保留清单。** 编写指南已描述的 SDK 能力（含运行时 `ctx.for_apex`）、Template Tree、Learning 入口，以及测试对
  生产状态的薄探针不删除。
- **term 人工审核接口** 收窄为 `{"decision": "approve" | "reject"}`；`review_json` 改为 `reviewed_at` 列并入阶段 3 schema。
- **codebook** 的通用化（注册表、默认 normalizer、`_names_by_id`）并入阶段 4。
- Codex 的控制与 discovery envelope schema 统一收在 `authoring/generation/terminal.py`。
- **A6 追加删除：** durable learning status 中恒为 `null` 的 `feedback` 计数块及前端对应的 3 个 “Unavailable” 字段；
  `_settle_source_summaries` 中只为计数而构造 lower-bound 决策的循环。`OneHopSettlementKind.LOWER_BOUND_TELEMETRY`
  作为设计文档 4.1 的决策类型保留，在运行时等同于不更新。
- Learning 运行时状态改为 `{state, mode, error_kind}` 普通字典，与 package runtime、coordinator 一致。
- 已执行完的 08-24、08-27、08-28 日期文档与现行文档的整合放在阶段 5 之后：阶段 3 会改变其中的事实（如 frontend retention）。

### 5.2 阶段 2 执行记录

验证：默认 unit/contract 门 **3,423 passed、486 deselected**；PostgreSQL integration **486 passed**；前端 `tsc -b`、
vitest 63 passed（B3 修改前端后已重新构建 `web/dist`）。

与第 4 章的差异及新发现：

- **B2 当轮实现：** fast ingress 只在 learning 处于更新模式时发生；`frontier.fast` 兜底在生产中从未触发，随参数一并删除。
  2026-10-04 用户确认各模式统一 fast feedback，原更新模式限制不得继续作为目标要求；当时差距见 5.4，修复见 5.5。
- **B3 checkpoint。**
  - 每族一个文件（header 行加 body 行），临时文件后原子 rename；generation、manifest、unavailable 标记与
    `app.py` 中第二个 `FamilyCheckpointStore` 均删除。checkpoint、FTRL、calibration 的手写序列化合计减少约 1,000 行。
  - 配置由文件前缀 `AICHIVER_LEARNING_CHECKPOINT_PATH` 改为目录 `AICHIVER_LEARNING_CHECKPOINT_DIR`；
    `model_schema_contract` 升为 v3。
  - 审核页的页面预测改由 live runtime 的 `review_page_prediction` 给出，删除与 live 模型重复的 durable predictor；
    预测不再携带没有依据的 confidence。status 只读每族文件的 header 行，此前每次都完整加载 generation。
  - benchmark 只做一行适配（删除的 `checkpoint_generation`）。
  - 新发现：page family 在线上从不更新，只由人工标签重建；policy 文件无效时 `app.py` 读取 `learning.policy.mode`
    会崩溃，已修复。
- **B4 term mining。**
  - 未按字面做“Cell 内缓存”：Cell 内缓存无法感知新批准的词。改为 Cell 读取父进程的 `KeywordMatcherSnapshot`，
    与页面特征同一来源；每个 Capture 不再解析 profile 文件，也不再查询全部已批准词。根事务结算与 SAVEPOINT 语义不变。
  - 修复潜在缺陷：profile 缺失时，每个带正文的 GET Capture 都会失败；现在跳过挖掘，照常归档。
  - 修复校验与发布的不一致（校验读当前文件，发布用启动时的 profile）：term 审核与决策统一使用 runtime matcher，
    没有 matcher 时返回 503。
  - 性能观察（保留语义）：提交时单行 `topic_term_mining_state` 的 `FOR UPDATE` 使所有带正文的 Capture 提交串行。
  - 当时留给阶段 4：`ParentLearning.status_lineage` 没有按 operation 缓存，与 SDK 文档所说的 operation-frozen 不符；现已按 operation 缓存，见 5.5。
- **B5 诊断入口。**
  - 删除的 CLI 命令多于审计列举：`ai-provider-status`、`ai-provider-smoke`、`schema-drift-check`、`database-status`
    一并删除。
  - 离线 `productization-gate`（profile v4）包括 deep schema、deep execution readiness（含 packfile 完整性）、
    no-model authoring preflight（一次性 cgroup，可与 serve 并行）与 topic 配置文件解析。只有 execution 决定退出码，
    其余只置 `degraded`。存储健康只保留 packfile 路径，与阶段 4 的存储去抽象重叠。
  - 本地验证发现开发库 schema 已过期，需要 `make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true`；
    属破坏性操作，未执行。
- **B6 配置单一来源。**
  - multipart boundary 改为代码常量 `MULTIPART_BOUNDARY`，删除生成命令与 Cell 透传。Package 0 revision 取其发布
    源码字节的 `sha256:`，删除 `AICHIVER_APPLICATION_DEPLOYMENT_REVISION`。（这违反了严格 Hash 禁令，5.3 改为常量。）
  - 每个 `AICHIVER_*` 都是 `Settings` 字段并在启动时校验；只有 Codex CLI 自身的 `CODEX_HOME`、
    `CODEX_MANAGED_PACKAGE_ROOT` 保留为进程环境。CLI 的 `_ClientSettings` 删除，`print-config` 屏蔽 SecretStr 字段。
    model/effort 组合表移入 `config.py`，`_codex/policy.py` 删除。
  - 新发现的死开关与重复：
    - `AICHIVER_CODEX_CONFIG_OVERRIDES_JSON` 任意非空值都会使每个 turn 失败；`AICHIVER_LLM_CLI_SANDBOX_PROVIDER`
      只接受 `none`。两者删除。
    - 两个每 turn 超时（`AICHIVER_LLM_CLI_TIMEOUT_SECONDS`、`AICHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS`）
      合并为 `AICHIVER_SITE_AI_TURN_TIMEOUT_SECONDS`，每个 turn 必有 deadline。
    - `AICHIVER_SITE_AI_LLM_ADAPTER/MODEL/EFFORT` 不生效，每 turn 重读配置与随之切换会话在生产中不可达，均删除；
      服务持有固定的 `LLMConfig`。（当时未同步需求；用户 2026-10-04 确认固定配置，需求见 5.3。）
    - `AICHIVER_LLM_CLI_ROOT` 改用项目根；`AICHIVER_CODEC_PLAN_CACHE_SIZE` 与 exec 尝试上限改为常量；此前未写入文档的
      proxy pool 环境变量成为 SecretStr 配置项。
  - Learning policy 与 topic profile 改用 pydantic dataclass 严格解析，错误逐字段给出。`sweep.urgency_max` 从配置删除，
    `urgency_policy_state` 仍包含 `URGENCY_MAX`，持久化内容不变。区间改为开区间写法（如 `adapt_rate ∈ (0, 1)`），
    不再用 `1e-9`、`0.999999` 近似；`version` 限为不含空格的可打印 ASCII。
  - `validate-config` 删除，检查并入 gate 的 `configuration` 段。`/api/topic-review/status` 报告 coordinator 启动时
    实际加载的 policy，不再每次重读文件。
  - 本地 `.env.local` 另有 3 个已无读取者的键（`APPLICATION_DEPLOYMENT_REVISION`、`LOCAL_READINESS_MODE`、
    `SECRET_KEY`），会被忽略，未改动该文件。

### 5.3 2026-10-04 修订与执行记录

验证：默认 unit/contract 门 **3,349 passed**（减少部分为随 adapter 内部机制删除的测试）；PostgreSQL 18.6 integration
**484 passed**（删除 4 项 sandbox 权限 profile 测试，新增 2 项不确定 COMMIT 读回测试）；前端未改动。

起因是对本文的一次评审：B1 未处理不确定 COMMIT；B6 的 Package 0 `sha256:` 违反 Hash 禁令；固定 `LLMConfig`
与需求冲突；“删账本即消除结算回归”缺少论证；在线 CLI 构造完整 `Settings`。用户据此作出第 3 章的修订决定。

- **Codex adapter 直接运行本机 CLI。**
  - `authoring/adapters/codex_cli.py`（706 → 216 行）只构造并运行
    `codex exec [resume <session>] --json --skip-git-repo-check --output-schema … --output-last-message … --model …
    --config model_reasoning_effort=… --config shell_environment_policy.exclude=["*_PROXY"] -`，
    在 workspace 目录、cgroup 进程树内执行。
  - 删除私有 `_codex/` 包（约 3,950 行：独立 CODEX_HOME、凭据复制、native helper 校验、权限 profile 与 PreToolUse hook、
    provider/transport 解析、预算账本与进度/空闲超时、telemetry），以及 preflight 的 sandbox canary、provider、路径与指令祖先检查。
  - preflight 只检查 `codex` 在 PATH 上、cgroup 可创建并清理、run root 在仓库外。
  - `DirectAuthoringAccess`/`DiscoveryAuthoringAccess` 收缩为 `DirectAuthoringCapabilities.environment()` 返回的环境字典，
    只保留模型可见的输入（`capabilities.py` 492 → 213 行）。
  - 删除配置：5 个 `AICHIVER_SITE_AI_CODEX_STREAM_*`，以及 `.env.example` 中的 `CODEX_HOME`、`CODEX_MANAGED_PACKAGE_ROOT`。
  - `TurnMetrics` 照旧记录 token、工具次数、耗时和 provider 故障类别，只作为实验优化与基础设施失败区分的依据，不限制运行。
    故障类别现在只在失败的 turn 上判定。
  - 已在本机 Codex 0.160 上验证（均无模型调用）：
    - Codex 自行从 `~/.codex/.env` 加载代理并传给模型 shell，一个 `*_PROXY` 排除模式即可保持“模型 shell 默认直连”；
    - Codex 不接受 `.env` 中的 `CODEX_*` 变量，`CODEX_CA_CERTIFICATE` 须由 serve 环境提供；
    - 新建与续接两种命令形态都能通过本机 CLI 的参数解析。
- **Package 0 revision** 改为常量 `deployment`。删除源码 SHA-256、`require_source_revision`，以及 Package 0 路径上
  对 commit 与源码目录的冗余检查（`current.py`、console）。
- **B1 读回。** 提交抛出异常后，用新连接取同一 advisory lock（`lock_timeout` 5 秒）读回实际词表并发布，再抛出原错误。
  advisory lock 会等待仍在进行的提交结束；读回失败时保留旧快照，重试该审核即可重新发布。PostgreSQL 集成测试覆盖了
  “实际已提交”和“实际已回滚”两种结果。
- **在线 CLI** 只构造 `ClientSettings`（`app_origin`、`operator_authorization`），`Settings` 继承它。
  无关配置错误（例如 Codex model 无效）不再阻止 `archive-url` 等在线命令。
- **每 turn 配置**：需求与 architecture、current-state、operator-console、review-decisions、research-index、script-authoring、
  主线三计划改为启动时固定。
- 实验控制器（`local_experiments/site_ai/`）同步：删除失效的环境变量；provider 探针按 Codex 的规则读取 transport
  （`.env` 赋值优先，`CODEX_*` 只取进程环境）。
- 更正：本文各基线中的 PostgreSQL integration 运行在本地 PostgreSQL 18.6（测试库 5432 端口），并非 16。

### 5.4 2026-10-04 文档核对时确认的代码差距

本节保留文档核对当时的发现；随后用户要求按文档修改代码，实现结果见 5.5。当时仅修正文档，不能用此前测试数字证明新要求。

- **fast feedback 各模式统一。** 核对时 `packages/context/urls.py` 仍以 `policy.updates` 决定快速候选选择，
  disabled/shadow 路径不会执行同一 fast 流程。按最新确认，应统一 fast feedback，不以 learning/training 开关额外禁用；
  Learning 开启时再用快速获得的 Y 匹配内存 X，以减少 X 驻留。单 deque、概率门、known-COMMIT 与去重边界保留。
- **fetch failure 独立保存与 CAS。** 核对时 `packages/environment.py` 把失败 observation 写在 package 根事务，
  随未捕获异常回滚，也未做四字段 CAS；`crawl/frontier/runner.py` 另行结算的只有 processing failure。
  用户确认旧合同继续有效，完整事务与陈旧证据边界见[密度决策](persistence-density-decisions.md#113-processingfetch-error-kind)。


### 5.5 2026-10-04 按文档实施

- **结构来源：** `db/schema.py:create_schema` 由 ORM 建表并安装 PostgreSQL 版本门/ProjectSecond 函数，
  migration 与隔离测试共用此入口。drift 使用 Alembic `compare_metadata`，补充 PK/物理列顺序、默认值文本、
  函数/索引/约束有效性、owner、持久性和 identity sequence 检查；默认值比较不执行任意 SQL 表达式。
  回归覆盖改变默认值含义的复合 cast，以及会使 `ON CONFLICT` 失效的可延迟 PK/UNIQUE；
  直接同类整数字面量/布尔 cast 的显示差异不误报，引号内文本保持原样。
  删除手写 DDL、重复 metadata 签名和未使用的 `aichiver_control` schema；允许 package 自建表及其序列。
- **Frontend：** 删除 manifest ORM/table、retention 和 revision 编码。URL 直接使用 current Git OID；
  Package 0 使用 `deployment`，启动重新物化并返回 no-store。旧 static 410、旧 action 409。
  保留 activation 原子发布和 drain，只有确定发布/回滚事实后才清理非 current 文件。
- **文件与 Artifact：** 可信边界使用普通临时文件、fsync、原子 rename，保留锁及 no-replace。
  删除逐层 inode/fingerprint 防御、Provider/Protocol/能力分支、StoredArtifact/version_id 和字符串 locator 往返；
  byte API 直接使用 packed Artifact ID 与长度，保留 packfile 根事务/SAVEPOINT、短写与持久性检查。
- **合并与所有权：** source 统一 RuntimeSnapshot；具体 PackageRepository 取代五 mixin；一个 operation context
  取代三层同字段对象；RPC 白名单直接调用方法；urgency facts/常量/sweep callable 统一。
  合并 Template Tree 等价 helper、候选文件 API、Capture 页面验证与公共列、SAVEPOINT、forkserver、worker 检查。
  URL 规范化/PSL/identity 投影归顶层 `url_identity.py`，查找创建归 `db/url_persistence.py`；
  codebook 收为 Content-Type 单向 LRU，删除 registry/默认 normalizer/反向缓存。
  HTTP、DB 读回、Pipe、配置和子进程输出校验仍在边界；语义不同的数值函数和各 owner 的关闭检查不强行合并。
- **Learning/fetch：** 所有模式共用 fast 选择与 known-COMMIT 后队列前插，训练开启时才消费 X/Y；
  lineage 按 operation 缓存。已确认 selected GET transport failure 随 Cell 完整回应传出，父进程以四字段 CAS
  独立结算，异常时与 processing 原子提交，deferred 仅保存 fetch；不从失联进程推断抓取事实。
  同 operation 的成功抓取仅在 known-COMMIT 后把 baseline 推进至该次成功的确切四字段事实；后续失败不清除成功记录。
  deadline 宽限期内收到的完整回应保留已确认失败；参数校验、quota、RPC 和取消不冒充 transport failure。
- **页面标注：** LLMAdapter 增加一次性结构化调用，Codex CLI 实现严格 JSON/schema 校验。
  AppResources provider 复用固定 authoring model/effort/auth；审核页手动批次及显式游标续扫已接线。
  人工 payload 只提交 URL/capture 并发身份和 label，元数据由服务端填写；term 使用 `reviewed_at`。

最终验证（源码冻结后）：默认 unit/contract **3,377 passed、508 deselected**（212.70 秒）；
PostgreSQL 18.6 integration **508 passed、3,377 deselected**（131.89 秒）；
前端 vitest **65 passed**（18 个文件），`npm run build` 通过。Markdown 相对路径与标题 anchor、`git diff --check` 通过。
各次定向测试不与全量数字累加。本轮未启用 Learning、调用付费模型或重置应用数据库。

验证过程曾有一次 `test_partition_failure_burns_the_prepare_claim_and_cannot_be_retried` 返回
`f0_report_invalid`，原日志未保留具体 reason；单项及所在 CLI 文件随后分别通过 1 项和 42 项，最终全量也未复现。
已增强断言保留完整错误对象，未修改 F0 生产校验或门槛；这条历史失败尚无确证原因，不登记为已修复缺陷。
