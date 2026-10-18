# 代码结构、冗余与流程精简审计（2026-09-19）

本次审计以 2026-09-19 工作区实际存在的文件为基线，结合需求、生产调用链、引用搜索、测试和局部复现，整理出 **26 组删除、合并、优化或补齐入口的建议**。主要收益来自清除旧执行机制、减少重复查询与源码重算、收拢维护流程。不能把 Learning、Template Tree、事务恢复和人工审核当作冗余。

**实施状态（2026-09-23）：** 26 组建议已按第 7 章的五个阶段处理；其中包含部分实施与经证据否决的候选，不能解释成每一条原建议均已照做。本文为历史审计，正文保留当时的证据与判断；新工作由[第二轮审计](2026-09-24-second-simplification-audit-and-decisions.md)跟踪。实施结果、部分实施或经证据否决的条目，以及仍缺的证据，统一登记在[当前状态与架构债务](current-state-and-architecture-debt.md)的“2026-09-19 精简审计的实施结果”一节。条目 08 保留 `llm_jobs` 部分唯一索引的意见已被 2026-09-23 序列与约束复核取代，见该条目下的注记。

审计当时只新增本文，没有实施生产代码重构。开始审计时 Git 已有大量修改、删除和未跟踪文件；这些既有改动保持原样。本文是有日期的审计快照，不增加一套长期需求合同；实施时仍以[需求与框架](requirements-and-framework.md)及其引用的现行规则为准。

## 1. 项目目的与实际结构

### 三条业务主线

1. **显式网页归档与离线重放。** Package 明确调用归档能力，保存 Capture、URL 身份及 Artifact；普通网络访问不会自动归档。离线重放不能通过联网补足缺失内容。
2. **主题 frontier。** 持久化 URL 与处理状态，协调器按 ID sweep 将候选放入单 deque；可选 Learning 提供评分、adaptive sweep 和 fast feedback。当前 Learning policy 为 disabled，这是上线评估状态，不是删除需求。
3. **Site-AI 编写、审核和发布。** 模型在候选工作区编写 package，冻结为 exact Git commit，验证后由人审核；activation 将 prepare 的效果与 current/package/apex/job/frontend 发布事实一并提交。

后续修订：2026-10-04 用户确认 fast feedback 在所有模式统一使用，不因 learning/training 开关关闭；
Learning 开启时以尽快取得 Y 匹配内存 X、减少驻留。上述第 2 点是当年架构说明，不能作为模式门控的依据；
本轮已分离 fast URL 与可选训练证据、移除模式限制，见[第二轮精简审计](2026-09-24-second-simplification-audit-and-decisions.md)。

### 运行链路

```mermaid
flowchart TD
    UI[控制台与在线 CLI] --> API[API / 单 worker serve]
    API --> APP[AppResources]
    APP --> COORD[驻留协调器：frontier / periodic / jobs]
    APP --> RT[唯一 PackageRuntime]
    COORD --> RT
    RT --> CELL[每个 package 一个驻留 Cell 与 FIFO]
    CELL --> TX[每次调用独立 Session / 根事务 / context]
    TX --> DB[(PostgreSQL：业务事实)]
    TX --> PACK[Artifact packfiles]
    APP --> AUTHOR[Authoring workflow]
    AUTHOR --> GIT[Git exact commit / 可重建源码导出]
    AUTHOR --> REVIEW[验证 → 人工审核 → activation]
    REVIEW --> DB
```

同 package 的 router/frontend/periodic 共用一个 Cell；不同 package 可并行。Cell 复用 Engine、HTTP client 和 lazy browser，每次操作重新建立事务和临时资源。普通 live 调用先提交 package 数据，宿主随后在另一事务结算调度状态，执行语义为至少一次。

| 目录或入口 | 当前职责 | 精简方向 |
|---|---|---|
| [app.py](../src/aichiver/app.py)、[main.py](../src/aichiver/main.py) | 单进程资源所有权、serve、在线与离线命令分流 | 保持唯一装配入口，维护命令复用现有互斥机制 |
| [packages](../src/aichiver/packages) | Cell、context、Git source、frontend、发布和资源生命周期 | 清除旧 context/overlay 分支，减少导出与解析重复 |
| [authoring](../src/aichiver/authoring) | 编写 job、LLM adapter、验证、审核、GLOBAL_NOTES | 删除孤立辅助函数和无人读取的内存指标 |
| [crawl](../src/aichiver/crawl) | frontier、periodic、Learning 接线与事务结算 | 统一身份校验，批量读写，保留调度 CAS |
| [archive](../src/aichiver/archive)、[capture](../src/aichiver/capture) | 归档图、Artifact、重放、网络传输 | 合并图加载与纯校验，保留提交结果查证 |
| [learning](../src/aichiver/learning) | 特征、模型、checkpoint、主题词 | 合并重复序列化，避免语义相同的重复解析 |
| [db](../src/aichiver/db)、[infra](../src/aichiver/infra) | PostgreSQL 模型、会话、锁、文件与进程基础设施 | 删除孤立控制器和 SQLite 参数，保留真实一致性边界 |
| [site_package_sdk](../src/site_package_sdk) | 稳定扩展接口、默认 hooks、Template Tree | 仅收拢重复实现，不按宿主引用数删除公共能力 |
| [frontend/src](../frontend/src) | 概览、归档、抓取、审核、Site-AI 控制台 | 区分动态状态、规模统计与不可变 commit 内容的刷新 |
| [benchmarks](../benchmarks)、[local_experiments](../local_experiments) | 离线效果证据和实验驱动 | 与生产入口保持分离，不把历史实验结果当本轮验证 |

### 规模口径

按 Git 已跟踪和未忽略的未跟踪文件取并集，再过滤当前实际存在的文件。下表是物理行数，包含空行和注释，不是可删除行数；忽略的实验运行数据、依赖目录和构建产物不计入。

| 范围 | 文件数 | 物理行数 |
|---|---:|---:|
| 主应用 Python | 322 | 61,904 |
| SDK Python | 45 | 13,582 |
| 前端 src，含测试 | 68 | 5,199 |
| tests 下 Python | 301 | 69,672 |
| benchmarks 下 Python | 25 | 17,048 |
| scripts 下 Python | 11 | 1,400 |
| local_experiments 下 Python | 20 | 6,934 |
| docs 下 Markdown，本报告加入前 | 48 | 8,338 |

生产 Python 合计 75,486 行。主要复杂度集中在 packages（11,051）、authoring（10,397）、crawl（9,549）和 SDK。文件体积只能指示审查重点，不能据此认定功能冗余。

## 2. 已确认的取舍与保留边界

用户已经确认：

- 概览和抓取页面的规模统计允许**按需刷新或短时缓存**。调度、归档、审核及发布所依据的事实继续实时读取与校验。
- Git GC、源码导出缓存清理、旧 frontend release 清理**合并为一个显式维护入口**，保留必要回收。
- 项目尚未上线、没有存量数据，不为旧命名、旧 API、旧数据格式维持双轨兼容。

实施精简时必须保留：

- 非零 package 的 current source 由数据库 current commit 决定；Git refs 只维护可达性。
- exact commit 验证与人工审核、review epoch/currentness 校验、drain 与并发发布保护。
- live 正常返回提交、validation 回滚、activation 原子发布，以及不确定 COMMIT 的具体业务 readback。
- Capture/Artifact/URL 身份、引用完整性、真实唯一约束、必要的锁和 CAS；不能用“已有调用检查”替代所有持久边界。
- URL admission、单 deque、known-COMMIT 后的 fast feedback；不能将队列状态写入展示缓存。
- Learning 与 Template Tree；词级流式统计、根事务结算、SAVEPOINT 回滚、人工词库审核和既定衰减语义。
- 严格 Hash 禁令。缓存直接使用已有 OID、参数或结构化值，不重新引入 fingerprint。
- PostgreSQL 18 与唯一 fresh schema；不新增迁移兼容层、通用 execution ledger 或新的后台维护系统。

以下“当前”、源码行号与未使用判断均指 2026-09-19 基线，不能作为今天的删除清单；链接仅用于定位所属模块。后续 frontend retention 删除等新决定见第二轮审计，尚未实施的要求不得因本历史报告予以否定。

## 3. 可以直接清除的残留

### 01. 删除 periodic 的旧内存 mutation overlay

**证据：** [context/controls.py](../src/aichiver/packages/context/controls.py) 第 52、93、175 行仍定义 PeriodicPlanMutation、PeriodicMutationOverlay 和 staged_mutations，包含 staged plan、折叠 mutation 及一组 `_stage_*` 分支。[environment.py](../src/aichiver/packages/environment.py) 的生产装配只构造普通 DirectPeriodicControl，不传 periodic_selection；仅集成测试启用旧分支，没有生产 overlay 应用器。

**建议：** 删除 overlay 类型、参数、暂存分支及仅服务它的转换辅助函数；保留直接在根事务写入计划的 register/unregister/update 路径。清理“结算阶段统一应用 overlay”的过时说明。新建计划立即取得 ID 后，PeriodicPlanView.plan_id 可收紧为非可空整数。

**收益与验证：** 可去掉约三百行旧协议及其测试依赖，消除两种互相冲突的事务解释。保留 mutation lock、schedule version CAS，验证根回滚、任务自修改计划及宿主后续结算。

### 02. 删除没有消费者的 PostgreSQL 通知

**证据：** [context/urls.py](../src/aichiver/packages/context/urls.py) 的 `_persist_results`（第 565 行）在新增 URL 后调用 pg_notify；还有通知 channel 常量、参数和合法性校验。生产源码中没有对应 LISTEN/通知消费者。当前协调器通过已有循环工作，fast ingress 通过既有父子进程服务路径接线。

**建议：** 删除 pg_notify 查询、channel 配置及仅为通知累计的 inserted_any。保留实际 URL 写入、提交后回调和调度唤醒的现有有效路径。

**验证：** 新 URL 在普通 sweep 中可见；fast 提交仍只在已知 COMMIT 后生效。不要为了保留这条通知再增加监听服务。

### 03. 删除孤立的执行控制器及内部辅助函数

下列符号在当前生产调用链无消费者；引用核实覆盖 src、tests、scripts、benchmarks 和未忽略的实验源码。

| 位置 | 可清理内容 | 证据与边界 |
|---|---|---|
| `src/aichiver/db/direct_execution.py`（已删除） | 整个 57 行模块 | DirectExecutionController/Scope/Closed 无外部引用 |
| `src/aichiver/authoring/adapters/_codex/provider.py`（已删除），第 850 行 | `_isolated_codex_credential_values` | 126 行函数没有调用者；当前有效凭据流程另有实现 |
| [authoring/job_models.py](../src/aichiver/authoring/job_models.py)，第 44、67 行 | `_failure_type_names` 及其私有 `_visible_exception_link` | 后者只被前者使用，整组无外部调用 |
| `src/aichiver/authoring/preflight/paths.py`（已删除），第 25 行 | `_git_status` | 当前 preflight 不调用 |
| `src/aichiver/packages/path_safety.py`（已删除），第 29、49、61 行 | resolve_under、tree_size_bytes、copytree_no_symlinks | 无调用；保留实际使用的路径与符号链接保护 |
| [archive/artifacts/shared.py](../src/aichiver/archive/artifacts/shared.py)，第 282 行 | `_is_html_content_type` | 无调用，其他实际 Content-Type 判定不受影响 |

另有仅由测试调用的薄包装，可将测试转向现行入口后删除：

- [page_scorer.py](../src/aichiver/learning/topic/streaming_lexicon.py) 的 score_topic_page；生产使用 score_topic_text，保留真实主题评分算法。
- [frontier/state.py](../src/aichiver/crawl/frontier/state.py) 的 refresh_in_flight；只在单元测试调用。
- [template_tree/induce/anchors.py](../src/site_package_sdk/template_tree/induce/anchors.py) 的单数 `_anchor_envelope_template`；生产调用复数版本。这里只清理私有包装。
- `src/aichiver/packages/frontend/resolver.py`（已删除） 的 current_for_package；实际 endpoint 走其他解析方法。

公共 SDK hook 可能由站点 package 动态使用，不能套用“仓库内无人调用即可删除”的判断。

### 04. 删除已失去用途的归档图序列化

**证据：** `src/aichiver/archive/persistence/serialization.py`（已删除） 仍以 capture graph fingerprints 为职责说明。生产只有 [graph.py](../src/aichiver/archive/persistence/graph.py) 引用 `_references`；其余 `_capture_payload`、`_url_payload`、`_artifact`、`_row`、`_canonical`、`_datetime` 不参与运行。测试还在直接检查 `_artifact`。

**建议：** 将 `_references` 放到实际使用处，删除其余序列化及模块，修改对应结构断言。其他 API 中同名 payload 函数并非同一符号，不能按名字批量删除。

**保留：** 真正的归档图验证、Artifact 身份检查和不确定提交查证。删除的是旧 fingerprint 的准备层。

### 05. 删除未被 workflow 使用的 best candidate ref 分支

**证据：** `src/aichiver/packages/source/repository/commits.py`（已删除） 第 217 行 retain_best 与第 182 行 retain_candidate 高度重复；retain_best 仅由 fault matrix 测试调用。layout/refs 中还有 best kind 支持，当前 workflow 使用数据库 candidate OID 与 current candidate ref。

**建议：** 删除 best lane、kind 分支和对应空转测试，保留 current/revision 的可达性管理。将真正的 Git 提交、ref 更新和故障恢复测试放到实际使用的方法。

### 06. 将内部 context 实现收敛为一种完整 operation context

**证据：** `context/factory.py`（当时路径，现已合并到 [context/base.py](../src/aichiver/packages/context/base.py)） 的 operation 直接转调 frontend_action；生产环境统一经 operation 构造 context。旧 route/process/render/lifecycle factory 分支和空 lifecycle 子类主要由测试维持，[context/base.py](../src/aichiver/packages/context/base.py) 还有重复 for_apex 实现。

**建议：** 用一个明确命名的内部 operation context 承载现行能力和 RouteIdentity，复用 for_apex 的构造逻辑，删除旧操作类型各自的实例化路线。

**边界：** factory.periodic 目前仍被 for_apex 的内部回调使用，不能直接整段删除；应先改接统一构造器。保留 SDK 对外类型、资源所有权和每次调用的事务隔离，不以此限制已批准的完整 context 能力。

### 07. 删除只为读取一个字段而建立的 Settings 镜像

**证据：** [config.py](../src/aichiver/config.py) 第 197 行 AuthoringSettings 复制 14 个 Settings 字段，并提供 from_settings/authoring_settings。实际生产构造消费者是 [infra/process/resources.py](../src/aichiver/infra/process/resources.py) 的 authoring_run_root，只读取其中一个字段；AppResources 给编写服务传递的是原始 Settings。

**建议：** authoring_run_root 直接读取所需配置，删除无人需要的镜像和联合类型分支。若某个构造器确实需要窄依赖，直接传入具体值，不再复制整份配置模型。

### 08. 删除失效配置、SQLite 参数和无用导入

| 位置 | 当前问题 | 建议 |
|---|---|---|
| `src/aichiver/authoring/adapters/_codex/policy.py`（已删除），第 191 行；[.env.example](../.env.example)，第 74 行 | INCOMPLETE_RESUME_LIMIT 解析器没有调用，示例却像是有效开关 | 一并删除解析器、私有常量和示例项 |
| [Makefile](../Makefile)，第 50、75 行 | AICHIVER_LOCAL_READINESS_MODE 没有读取者 | 删除无效环境赋值 |
| [db/models/console.py](../src/aichiver/db/models/console.py)，第 41、50 行 | PostgreSQL-only 模型还带 sqlite_where | 删除 SQLite 方言参数，保留 PostgreSQL partial unique index |
| [db/models/captures.py](../src/aichiver/db/models/captures.py) | sqlalchemy.text 未使用 | 删除导入 |
| [cli/operator_commands.py](../src/aichiver/cli/operator_commands.py) | `_redact_secret_values` 导入未使用 | 删除导入，保留实际脱敏路径 |
| [frontier/runner.py](../src/aichiver/crawl/frontier/runner.py) | sqlalchemy.update 未使用 | 删除导入 |

这些属于可直接清理项，不需要增加兼容 alias 或 deprecated 配置。

> 2026-09-23 注：序列与约束复核删除了 `uq_llm_jobs_unfinished_apex/package`。所有创建或指向未完成 job 的路径都先锁 apex/package 行再检查未完成 job，状态也没有从终态回到未完成的转换；没有代码依赖这两个索引的 ON CONFLICT 或 IntegrityError。互斥由数据库行锁保证，不是用“已有调用检查”替代持久边界。

### 09. 删除编写服务中无人读取的累计指标

**证据：** [authoring/service.py](../src/aichiver/authoring/service.py) 第 163、167、227 行维护进程级 `_discovery_turns`，每轮追加；discovery_metrics 没有生产读者。last_generation_metrics 仅有一个单元测试读取。每次 session 已写 result.json，当前 [实验驱动](../local_experiments/site_ai/pixiv/run_round.py) 从运行目录读取这些文件。

**建议：** 删除跨 job 的内存累计列表、两个无用属性及其独占 `_metrics` 聚合函数，保留每次 session 的指标和结果文件。对应测试改为验证实际可消费的运行记录。

**收益：** 消除常驻服务中随 discovery 次数增长的重复状态，指标只有一个可观察来源。

## 4. 查询、计算和读取流程优化

### 10. 合并规模统计并按需或短时缓存

**证据：** [readiness.py](../src/aichiver/application/platform/readiness.py) 第 84 行 `_build_readiness_snapshot` 即使 light 模式仍对 GET/状态进行精确全表计数，另查 suppression 和治理计数。[api/overview.py](../src/aichiver/api/overview.py) 第 26 行先调用它，又调用 [frontier_queue_summary](../src/aichiver/application/platform/overview.py) 重复统计同一批表；抓取页 [frontier_summary](../src/aichiver/crawl/frontier/operator.py) 也独立计数。[App.tsx](../frontend/src/app/App.tsx) 第 28、55、61 行每 30 秒失效当前路由全部 query。

**建议，已获用户同意：**

- 将 display counts 从 readiness/调度事实中拆开，概览和抓取页共用一个聚合读取模型。
- 单 serve 下先采用简单进程内短缓存，例如 60 秒，并提供显式刷新；返回实际统计时刻，页面不能把“请求刚结束”当成“统计刚重算”。无需 Redis 或新的周期任务。
- 缓存只包含 total/eligible/failed 等展示值；current commit、job state、plan eligibility、归档结果和审核 epoch 继续使用实时事实。
- 原 readiness 中确实用于阻断错误状态的判断，应改用针对该事实的检查，例如有索引支持的存在性/缺失性检查；不能直接将 execution_readiness 整包缓存。
- 完整 schema/storage/归档图盘点继续走显式深度审计。现有 DB-free `/health` 保持轻量。

同时可删除 overview 中只有 deep storage payload 才能进入的投影分支：当前 endpoint 固定调用 light snapshot；旧 storage 字段兼容投影也无须保留。

**验收：** 同一个有效期内重复访问不重复执行全量聚合；手动刷新获得新统计；提交、调度和审核不使用缓存数据做决定。真实大表开销仍需 PostgreSQL EXPLAIN/负载测量。

### 11. 消除 frontier 列表的 latest capture N+1 查询

**证据：** [frontier/operator.py](../src/aichiver/crawl/frontier/operator.py) 第 18 行 `_serialize_url` 每行调用 [latest_get_capture_id](../src/aichiver/archive/persistence/latest.py)；第 105 行 frontier_page 在查询一页后逐行序列化。因此 50 行至少产生 1 次页面查询和 50 次 latest 查询，其他页面查询另计。

**建议：** 只针对本页 URL ID 批量查询 latest capture，或使用有索引支持的 lateral lookup，再一次映射进 payload。不要重新增加已被移除的持久 latest pointer。

**验收：** 查询往返次数不随页面行数线性增长；无 capture、多 capture、跨 URL 数据和排序结果保持正确。

### 12. 一次加载 Capture 图，复用纯校验

**证据：** `src/aichiver/archive/persistence/readback.py`（已删除） 的 `_reconcile_capture_write`、capture_is_persisted、`_complete_capture_graphs` 和请求 URL 查验会反复读取 capture、URL 和引用图。[persistence/graph.py](../src/aichiver/archive/persistence/graph.py) 与 [replay/capture_lookup/validation.py](../src/aichiver/archive/replay/capture_lookup/validation.py) 还维护重叠的身份/Artifact/Content-Type 校验。

**建议：** 明确一个已加载图结构和一组纯验证函数，同一次查证只读取必要图一次。普通 replay 与需要锁的 COMMIT readback 可以有不同加载策略，但共享同一事实解释。

**边界：** 不能将“正常写入时校验过”当成删除 readback 的理由。保留 COMMIT ACK 丢失、部分图缺失、错 URL、错 Artifact 和储存损坏时的判定；保留必要新事务读取，避免用过时 Session identity map 证明提交。

### 13. 合并 URL 创建，并让批量提交真正减少数据库往返

**证据：** [context/urls.py](../src/aichiver/packages/context/urls.py) 第 860 行 `_persist` 与 [archive/artifacts/shared.py](../src/aichiver/archive/artifacts/shared.py) 的 get_or_create_url 重复处理 domain→URL→state；第 565 行的“批量”提交仍逐项执行 SQL、flush 和 savepoint。归档入口还有重复规范化/域名拆解。

**建议：** 以规范化 URL 身份作为公共内部输入，集中 domain/URL/state 建立逻辑；明确传入初始评分等真实差异。按域名及 URL 身份批量预取、批量插入，再映射回输入顺序。

**必须保留：** admission 先于持久化、已有状态不被初始值覆盖、稳定锁顺序、唯一冲突/哈希碰撞后的原文检查、局部失败的 SAVEPOINT 语义。当前目标 apex binding 已有批量读取，不应重复改造这一部分。

**验收：** 重复 URL、混合 apex、拒绝准入、并发创建和回滚正确；记录数据库 statement 数量，不能仅以函数名带 batch 为完成标准。

### 14. 将历史读取对齐已有 URL 身份索引

**证据：** [context/urls.py](../src/aichiver/packages/context/urls.py) 第 715 行 `_read_histories` 以 apex 和 path 的集合筛选，再在应用层匹配。实际 URL 身份索引使用 full_domain_id/is_https/path_digest；多个集合组合会扩大候选范围。

**建议：** 预先解析具体 domain，以已有身份三元组执行批量匹配，再比对完整 path；查询只涉及当前批次。复用现有 URL digest，不添加新摘要。

**优先级：** 当前 Learning disabled，此路径优化排在普通统计、列表和持久化之后。用多域名相同 path、大量近似 path 的 PostgreSQL 查询计划验证收益。

### 15. Git 导出改为批量读取 blob

**证据：** `src/aichiver/packages/source/repository/exports.py`（已删除） 第 54 行取得 tree entries 后，每个文件调用一次 `git cat-file blob`。N 个文件对应 N 次 blob 子进程。candidate commit 的 ensure 路径还重复校验仓库配置。

**建议：** 用 `git cat-file --batch` 流式读取已检查的 blob 列表，保持路径、mode 和对象类型验证；初始化配置由 repository owner 在明确边界建立，避免每次正常候选提交重复全部设置。

**边界：** 原子发布、fsync、不可变权限、symlink/gitlink 拒绝、导出失败清理仍保留。进程数减少是代码可推导的收益，实际耗时不能在未测量时宣称倍数。

### 16. 审核分页应限制实际工作量

**证据：** [console/payloads.py](../src/aichiver/packages/console/payloads.py) 第 212 行 `_file_payload` 调用 `_read_source_file` 整文件 read；第 235 行 candidate_diff_payload 每次请求重新计算整个 source diff 再切片；第 313 行 `_utf8_page` 每页都解码全部前缀。文件列表也在每页重新扫描/排序目录。前端按路由整体刷新，会重复请求本来已绑定 OID 的内容。

**建议：**

- 单文件使用实际 byte range 读取，UTF-8 offset 只做必要的局部边界检查。完整 text/binary 判定如需全文件扫描，可对不可变 OID/path 只执行一次。
- 文件清单和 diff 按 exact OID 或 `(base_oid, candidate_oid)` 复用；diff 生成一次，再读取其分页内容。
- 将不可变源码 query 与实时 job/currentness query 分开，定时刷新只更新后者。
- 若改用 Git diff，明确验证二进制、权限位、新增/删除和特殊路径的现有展示语义。

**保留：** 完整审核证据、继续加载能力、candidate OID 与 review epoch 防陈旧校验。不能靠截断 diff 或隐藏文件来“优化”。

### 17. 收拢 frontend currentness 的重复解析

**证据：** `src/aichiver/packages/frontend/resolver.py`（已删除） 的 `_resolve` 在一次尝试中重复读状态、manifest 和解析同一 exact source，最多重试三次；source resolve 会进入导出 materialize 和 Git/文件锁流程。

**建议：** 先以清晰的一次数据库快照读取关联事实，再按该不可变 OID 解析一次 source；仅在必须重新检查当前版本的边界执行第二次事实校验。保留 action 对 expected_revision 的验证和静态资源保留期。

**较大候选重构：** [frontend/models.py](../src/aichiver/packages/frontend/models.py) 同时保存/校验可由 package_id、source revision、registration 编码的 package_revision 及这些组成字段，可评估收敛到已有 package+OID 身份。superseded_until 等保留期是独立事实，不能据此直接删除整张 manifest 表。该部分应单独审查 API 与并发语义后实施。

**验收：** 并发 activation、inactive/drain、过期版本、409/410 和 Package 0 deployment 行为不变。

### 18. 缩短 Runtime 全局锁中执行慢操作的范围

**证据：** [runtime.py](../src/aichiver/packages/runtime.py) 第 231 行 `_admit` 持全局 RLock 解析 source 并构造 Cell；[cell.py](../src/aichiver/packages/cell.py) 构造器同步等待子进程启动。`_trim_locked` 也在全局锁内关闭空闲 Cell。因此冷启动或回收期间，其他 package 的新调用入队会等待这把锁；已进入 Cell 的操作仍可运行。

**建议：** 作为后续性能候选，将 map/所有权变更与慢启动/关闭分开，尽量由 Cell 自身管理启动同步；继续保持唯一 Runtime 和每包一个 Cell。避免仅为此再加一套全局缓存、future map 或 worker pool。

**优先级与验证：** 这项可能增加并发状态复杂度，排在 SQL/分页优化后。先测冷启动对其他已驻留包的入队延迟，再覆盖同包并发首调、drain、close、hard cancel 和 LRU 交错；本次未测端到端延迟。

### 19. 合并三份 schema JSON 往返

**证据：** [calibration.py](../src/aichiver/learning/model/calibration.py) 第 447 行、[checkpoint.py](../src/aichiver/learning/model/checkpoint.py) 第 532 行、[ftrl.py](../src/aichiver/learning/model/ftrl.py) 第 432 行，各自定义同样的 `_schema_payload`：schema.payload→json.dumps→json.loads。[schemas.py](../src/aichiver/learning/model/schemas.py) 已提供结构化 payload。

**建议：** 把规范投影与 JSON 合法性验证集中到 schema 边界，三个调用处使用同一实现。可以消除重复往返，但必须保留当前 allow_nan=False 的有限浮点检查；现有 payload 的 `_json_value` 本身尚不能替代这一点。

**验收：** 有效 payload 的结构完全一致，非有限数和非法类型仍被拒绝，checkpoint 的模型/schema 精确匹配继续生效。

### 20. 复用 HTML 解析，但保留不同文本算法的语义

**证据：** SDK [defaults/discovery.py](../src/site_package_sdk/defaults/discovery.py) 的 decode_or_parse_hook 已产生 decoded_text 和 document；[defaults/page_value.py](../src/site_package_sdk/defaults/page_value.py) 又把字符串交给 [extract_page_features](../src/aichiver/learning/topic/features.py)，后续文本/DOM 特征会重新解析。

**建议：** 对输入范围和语义一致的解析，提供可复用的解析结果或明确的内部 extraction 入口。页面特征有 PAGE_MAX_DOCUMENT_CHARS 截断规则，不能直接把完整 DOM 替换进去并悄悄改变特征。

词挖掘使用不同的硬边界、规范化和完整词库规则，不能与 readable preview 简单合并。当前 Learning disabled，先保证默认路径与启用路径的输出等价，再决定这项优化的投入。

### 21. 用组合减少 periodic baseline 的重复字段映射

**证据：** `src/aichiver/crawl/periodic/state.py`（已删除） 的 PeriodicSelection 重复声明 PeriodicPlanSnapshot 的十个 baseline 字段，from_snapshot/baseline/post_init 来回复制和验证。

**建议：** PeriodicSelection 直接包含一个冻结的 baseline snapshot 加 settlement_token，调用处显式访问 baseline。项目没有兼容负担，无需为每个旧扁平字段再补 alias property。

**保留：** 完整冻结 baseline、唯一 settlement token、恢复及 CAS 比较。精简数据表达，不删协议中的事实。

### 22. 统一实体 ID 校验，修复已复现的分歧

**证据：** [持久化原则](persistence-principles.md) 第 58 行明确普通 URL/Domain/Job/Plan/Label 接受 signed 类型完整范围。PeriodicPlanSnapshot 使用 signed int32，而 `src/aichiver/crawl/periodic/scheduler.py`（已删除） 第 355 行 `_identifiers` 要求排除计划 ID 大于 0。纯函数复现结果：

```text
plan_id=-1: snapshot accepted; scheduler exclusions=ValueError
plan_id=0:  snapshot accepted; scheduler exclusions=ValueError
plan_id=1:  snapshot accepted; scheduler exclusions={1}
```

类似普通 URL 正数限制仍见 [frontier/state.py](../src/aichiver/crawl/frontier/state.py)、[fast_feedback.py](../src/aichiver/crawl/frontier/fast_feedback.py)、[learning/runtime.py](../src/aichiver/crawl/learning/runtime.py)、[discovery_feedback.py](../src/aichiver/crawl/learning/discovery_feedback.py) 和 `packages/services.py`（2026-10-07 已删除）。

**建议：** 普通实体 ID 统一复用 [integer_limits.py](../src/aichiver/integer_limits.py) 的现有 codec；capacity、epoch、interval、feature version 和特殊 packed ID 继续保留各自范围。对 frontier 还需同时审查非负 cursor/初始哨兵与负 ID 的扫描关系，不能仅替换 validator 后就宣布完成。

**优先级：** 这是重复校验已经造成的契约分歧，应先于纯性能改动处理。默认序列从正数生成降低了日常触发概率，但不能据此声称合同已满足。尚未做完整负 ID PostgreSQL 调度集成复现。

## 5. 补齐必要流程

### 23. 一个显式维护入口，复用现有回收能力

**证据：** 下列实现存在，但没有正式维护命令/生产协调入口消费：

| 位置 | 已有能力 |
|---|---|
| `src/aichiver/packages/source/repository/maintenance.py`（已删除），第 271 行 | maybe_maintain：互斥、grace、cruft GC、前后 fsck、成功标记 |
| [source/exports.py](../src/aichiver/packages/source/exports.py)，第 141 行 | cleanup_transients：识别并清理崩溃留下的 staging/discard 垃圾；不是完整的不可达 revision GC |
| `src/aichiver/packages/frontend/repository.py`（已删除），第 173、223 行 | prune_expired 与 cache_reachability |
| [source/workspaces.py](../src/aichiver/packages/source/workspaces.py)，第 69、83 行 | 旧 claim workspace 清理；正常终态 discard_job 已接线 |

仓库初始化关闭自动 Git GC，并将 pruneExpire 配置为 never。部分失败日志提示“等待维护”，但目前缺少能完成这件事的正式流程。

**建议，已获用户同意：** 增加一个显式维护命令，例如 `aichiver maintain`。首版建议在 serve 停止时运行，复用既有 PostgreSQL leadership/文件锁，避免另建线上回收协调协议。建议流程为：

1. 取得互斥并读取权威数据库事实，列出 current commits、未结束 jobs/candidates、保留中的 frontend revisions。
2. 按既有保留期撤销到期 frontend 可达性，提交后重新得到保留集合。
3. 清理失效 claim workspace、已识别 transient、确认不可达的源码导出及 frontend 缓存；保留可重建与不可重建资源的区别。
4. 核实必要 Git refs 仍保留上述 OID，再执行带 grace 的 Git GC。
5. 输出实际清理/跳过/失败明细；中途失败可重跑，不能把数据库已提交的删除解释成未发生。

不为此引入通用维护账本或常驻 daemon。若以后要求在线维护，活跃 Cell 持有的导出和并发 activation 必须纳入所有权协议，再扩大入口能力。

**验收：** 未完成审核的 candidate、current、保留期内前端和所需 Git 对象不被误删；崩溃中断后可再次完成；运行中 serve 与维护互斥。维护能力应接线保留，不能只因今天没有调用者就删除。

## 6. 测试与文档自身的冗余

### 24. 修复依赖空目录的前端结构测试

**证据：** `test_frontend_layout.py`（2026-10-04 已删除） 强制 features 包含 data、settings；这两个目录没有有效受版本管理的文件。仅将当前有效源码文件复制到临时目录并调用该测试，已复现：

```text
Fresh-file projection: test_frontend_has_one_feature_first_layout FAILED
Missing required empty directories: ['data', 'settings']
```

**建议：** 删除不存在业务功能的目录要求，按当前实际入口验证结构。不增加空 placeholder 文件来维持旧预期。因为当前大量重构尚未提交，这次是“当前文件投影”复现，并非声称已经测试某个未来提交的全新 clone。

### 25. 让测试保护行为和边界，停止固定过时文件布局

**证据与建议：**

- `test_capture_replay_layout.py`（2026-10-04 已删除） 固定文件列表，间接阻止删除已无用的 serialization.py。改为验证 import 边界/职责，必要的目录所有权约束可以保留。
- [test_artifact_consumers.py](../tests/contract/test_artifact_consumers.py) 直接测试孤立 `_artifact` 序列化。应删除该断言，保留实际写入、读取和身份验证覆盖。
- [test_settings_views.py](../tests/contract/test_settings_views.py) 仅检查示例 env 名是否作为子串出现在源码，无法发现无人调用的 INCOMPLETE_RESUME 配置。应覆盖实际 Settings 或有效读取入口，不建立更复杂的字符串扫描框架。
- [test_docs_paths.py](../tests/contract/test_docs_paths.py) 与 [test_repository_structure_doc.py](../tests/contract/test_repository_structure_doc.py) 的路径存在性检查有重叠，可合并共享实现，保留相对链接检查。
- overlay、best ref 和孤立 context 的专属测试随机制删除；真实的 root COMMIT/ROLLBACK、并发、fault matrix 和 exact commit 审核测试迁移到保留入口。

[test_runtime_ownership.py](../tests/contract/test_runtime_ownership.py) 这类保护单一资源所有权的合同仍有价值。不能把所有结构测试或故障测试一并去掉来追求数量下降。

### 26. 收拢现行规则，校正文档与注释残留

**证据：** 当前规则散落在 README、需求、架构、review decisions、runtime contract 和长执行记录中；[Runtime 执行记录](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md) 已有 2,651 行。重复文字增加同步成本，并已有明确滞后：

- [review-decisions.md](review-decisions.md) 第 19 行和 [research-index.md](research-index.md) 第 45 行仍称 term mining/benchmark 摘要清理是未完成债务；[current-state-and-architecture-debt.md](current-state-and-architecture-debt.md) 已记录其完成。
- [persistence-principles.md](persistence-principles.md) 的类型用途与 sequence 说明没有完整列出当前词统计的 int64 字段和 TopicTermCandidate 的高吞吐 BIGINT Identity；应对齐当前 [frontier models](../src/aichiver/db/models/frontier.py)，不要将旧用途列表视为完整 schema。
- [config.py](../src/aichiver/config.py) 第 93 行还说 trusted package 操作在 disposable worker 运行，与当前 resident Cell 相悖。
- 第 01 项 DirectPeriodicControl 的 docstring 描述的是旧 overlay 协议。

**建议：** 需求负责产品承诺，runtime/persistence 文档各自说明具体边界，current-state 只记录当前状态与未完成证据；详细历史参数/测量留在明确标记的执行记录。历史短指针文档的收益很小，最后再清理。无需复制一份新的“最终架构合同”。

本报告实施后也应归为审计记录，其待办状态归并到一个当前入口，避免再增加一份永远需要同步的清单。

## 7. 建议实施顺序与完成标准

| 阶段 | 范围 | 完成标准 |
|---|---|---|
| 第一阶段：纠正事实与清理残留 | 22、24，随后 01–09、25–26 | 身份合同一致；有效文件投影可测试；孤立机制及专属测试一起移除；无兼容壳 |
| 第二阶段：高收益读取优化 | 10、11、15、16 | 展示统计可复用；页面无 latest N+1；blob 批量读取；分页工作量有界；审核时效校验仍实时 |
| 第三阶段：统一数据访问 | 12–14、19、21 | 图与 URL 事实只有一套解释；批量查询有 statement/计划证据；事务与冲突恢复回归通过 |
| 第四阶段：正式维护 | 23 | 一个可运行入口完成必要回收；可重跑；保护 current/candidate/retained frontend；与 serve 互斥 |
| 第五阶段：需额外证据的改造 | 17、18、20 | 先证明重复代价，再以并发测试或特征等价证明精简未改变业务语义 |

各阶段可以形成独立、可审查的变更。无需保留旧 overlay、新旧 context 双实现或两套 API 来兼容当前未上线版本。也不建议一次性搬动全部目录：当前主要目录职责已经清晰，收益集中在内部残留和流程重复。

实施后的测试按改动边界选择：

- 删除项：相关 unit/contract、真实 import 与生产装配检查；删除过时测试，不增加仅镜像实现的新测试。
- 统计/N+1/批量 URL：PostgreSQL 查询数量、执行计划、并发唯一冲突和事务回滚；前端刷新行为验证。
- source/frontend/维护：临时 Git 仓库、导出故障恢复、可达性、保留期、并发 activation/drain 与维护互斥。
- Capture/periodic：现有 COMMIT ACK 丢失、图缺失、CAS、自修改计划、restart/recovery 集成门。
- Learning：checkpoint 格式、非有限数拒绝、特征等价、SAVEPOINT 与根回滚；本次不顺带改变学习算法或上线开关。

## 8. 本轮验证与证据限制

| 检查 | 本轮结果 |
|---|---|
| 默认 Python unit/contract 门 | **3,062 passed，431 deselected**；209.35 秒 |
| 前端测试 | **14 个文件、53 项通过** |
| 前端 production build | TypeScript 与 Vite 通过 |
| 文档路径与相对链接检查 | **5 项通过**，包含本报告的链接 |
| 当前有效文件投影 | 复现 frontend layout 对 data/settings 空目录的错误依赖 |
| periodic ID 纯函数复现 | -1/0 的 snapshot 被接受，但 scheduler exclusions 拒绝 |
| 静态 pyflakes 检查 | 三处无用导入；另有基准变量遮蔽和一个需结合控制流解读的告警 |

主要命令：

```bash
rtk proxy env -u AICHIVER_CODEX_PROVIDER_ID python3 -m pytest
# 以下两条在 frontend 目录运行
rtk proxy npm run test
rtk proxy npm run build
rtk proxy python3 -m pyflakes src scripts benchmarks
```

本地日志位于 /tmp/aichiver-audit-unit-20260919.log、/tmp/aichiver-audit-frontend-20260919.log、/tmp/aichiver-audit-build-20260919.log 和 /tmp/aichiver-audit-pyflakes-20260919.log，属于本次环境的临时证据。

pyflakes 对 [authoring/jobs.py](../src/aichiver/authoring/jobs.py) 的 except 变量 failure 给出 undefined-name 告警；这里 lambda 在 except 块内被 `_write` 同步执行，本次没有将它当成已确认运行时缺陷。基准中循环变量 field 的遮蔽也不能直接证明 dataclass 故障。

**本轮没有执行 PostgreSQL integration、真实 LLM 任务、实时网络实验、生产规模负载或学习效果 benchmark。** 431 deselected 不是通过；历史文档的 3,145 等计数还包含独立实验测试，不能与本次默认门混为一谈。本报告的性能结论以查询/进程/重复工作路径为依据，不承诺尚未测出的加速比例；静态引用搜索也不构成全部动态调用的数学证明。

## 9. 2026-09-23 实施后的历史证据补录

以下摘自原[当前状态](current-state-and-architecture-debt.md)中的 09-23 记录，现归入本历史报告。
数值只证明当时冻结树和本机负载；本次文档整理未重跑，不代表生产规模性能，也不与其他日期测试相加。

| 条目 | 当轮结果与取舍 |
|---|---|
| 17：frontend currentness | 部分实施：同一 immutable OID 不再重复解析，每次成功解析少一个 Git 子进程和两次文件锁；本机 warm 中位数约 1.9 ms。`package_revision` 当时保留，因为它承担 manifest 主键、写入幂等、发布前驱查找、过期删除及公开 `/_rev/` URL 段；不能仅按重复字段删除。后续第二轮审计已取消 retention；本行只保留当时的取舍与测量 |
| 18：Runtime 全局锁 | 部分实施：Cell 启动握手移出全局锁。另一包冷启动期间，已驻留包的一次调用由 1825.8 ms 降至 0.4–1.5 ms。空闲 Cell 关闭仍持锁约 0.7 ms，source 解析也仍在锁内；继续移出需增加关闭中状态或改变 Cell 构造边界 |
| 20：复用 HTML 解析 | 未实施：SDK 的 selectolax/lexbor DOM 与特征提取的标准库 html.parser 流式扫描产物不可互换；大文档测量中 SDK 那次解析仅占特征提取耗时约 0.58%，不足以支持改变语义与接口 |

| 2026-09-23 验证阶段 | 默认 unit/contract/experiment | PostgreSQL integration | 前端 |
|---|---:|---:|---|
| 精简审计实施后 | 3,602 通过 | 480 通过 | 62 项测试与 production build 通过 |
| 序列起点与约束精简后 | 3,640 通过 | 486 通过 | 64 项测试与 production build 通过 |

两轮 pyflakes 均只剩审计前已登记的三条告警。G2 冻结门会对源码做逐字节复核，运行期间修改源码产生的
`rollout_source_mismatch` 不能当作算法回归。后一次 integration 以 `NO_PROXY=127.0.0.1,localhost` 运行，
避免 shell 中的本地代理干扰 HTTP 连接复用断言；没有执行付费真实模型调用。
