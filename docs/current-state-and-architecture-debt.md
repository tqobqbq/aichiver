# 当前状态与架构债务

本文以当前 dirty working tree 为基线，区分已经落地的 as-built 结构与仍未取得的运行证据。目标合同以
`docs/requirements-and-framework.md` 与 `docs/site-ai-package-runtime-contract.md` 为准；目录 owner 以
`docs/repository-structure.md` 为准。

## 已建立的运行边界

- `0001_fresh_schema` 是唯一 PostgreSQL 18 baseline；ProjectSecond、typed capture/Artifact identity、URL cold/hot split、
  package-owned `crawl_plans`、frontend registration/retention 的宿主表合并，以及 apex-only blacklist facts 已进入 fresh model/migration。
  最终 schema 为 20 表 / 10 FK / 25 CHECK / 8 表级 UNIQUE / 13 显式索引；WP13 expression-index 候选因插入吞吐下降 50%+ 已整项回滚，URL 继续持久化 XXH3-128 `path_digest UUID`。
- URL state 已拆分 processing 与 standard-fetch 字段。默认 selected canonical GET 的 success 随 terminal root transaction
  写 attempted/success/status 并清 error；transport failure 通过冻结四字段 fetch baseline 的独立短事务写 attempted/error、
  清 status 并保留历史 success。operation 同时异常时 processing/fetch failure 原子提交；caught failure 后 deferred 只写
  fetch fact。其他 URL、POST、自建 client 与后续解析异常不自动观察。
- public `site_package_sdk` 与实现包 `aichiver_site_package_sdk` 定义 typed request/result、`CaptureRef`、URL state CAS、
  default hooks 和 context protocol；facade 直接复用实现包的 canonical `__all__`，不维护第二份 export list，也不依赖平台
  runtime/application/db internals。
- `router.route(ctx, url) -> handler`、`lifecycle.prepare/trial`、`periodic.py:TASKS`和`frontend.py:handle`是固定代码入口；source根
  可选strict`frontend.json`是唯一frontend registration输入，缺失即不注册。旧dispatcher、通用manifest、动态frontend
  lifecycle mutation、编号crawler、兼容adapter和双入口不存在。
- `src/aichiver/site_ai/runtime/` 已拆为 protocol、dispatch/worker、execution/governance operation graph、context、settlement、
  recovery、render 和 frontend owner。dispatch 必须取得显式 services factory；默认 execution target 与显式 governance target
  是两个入口，execution child 不导入 candidate/activation graph。
- execution graph只读取数据库`current_commit_oid`并派生exact commit export；Package 0直接读取应用deployment source。candidate
  resolver、validation与activation只存在于governance graph；application frontier/periodic/workflow仍只依赖窄operation/recovery
  protocol，不构造concrete worker。
- API lifespan 由 execution、learning、governance、authoring 四个独立 runtime slot 组成。authoring preflight/provider 不可用
  不会拖垮 DB-current/Package 0 execution；governance 仍可提供事实查询、审核、删除和恢复，并让 generation 明确 unavailable。
- 正式authoring通过provider普通CLI会话运行。每次invocation直接取得正式项目数据库应用DSN与完整SQL、原packfile根、当前
  source/SDK/批准知识、普通candidate目录、shell/Python、网络和代理；阶段终态由严格JSON结算。它不创建
  read-only/round-local/disposable database，也不启动自定义Site-AI MCP、旧tool broker或Artifact JSON/base64投影。
- 主线二机制已经落地：public `FeatureVector/LearningPrediction`、completed-only `page_reward`、nullable `one_hop_score`、
  `processing_completed_count`、持久 sweep round facts、三族 weighted-FTRL ensemble/checkpoint、coordinator-only mutable singleton、
  bounded read-only worker RPC、页面/HTML/asset 分流、完整 discovery helper、normal admission/fast override 共用 persist、bounded
  fast-feedback direct/one-hop settlement、adaptive urgency gate、immutable page X/label authority、review UI 与 durable status API
  均有代码和聚焦测试。API 进程仍使用不持有 live model 的 disabled slot；coordinator 按 policy 构造 concrete runtime。
- `config/topic-learning-policy.json`当前为`mode: disabled`。coordinator不构造model/checkpoint/lane state；worker不创建learning
  socket或RPC proxy，SDK默认hooks也跳过不会消费的page/link feature提取。普通frontier使用持久round facts上的pure-ID
  high-recall fallback。不能把已经完成的disabled fast path继续列为未实施。

## 已建立的 ownership

- `composition/` 是唯一 concrete wiring 层；`application/` 已按 archive、artifact storage、domains、execution、learning、
  platform 和 review 分组。显式 archive、replay worker 编排和 database bootstrap 是三个窄 service。
- API 只挂载 archive、captures、crawl plans、domains、frontier、overview、readiness、replay、Site-AI 与 topic review 等现行
  feature routes；executions、settings、tables、generic human-label 和 generic search 已端到端退役。Archive 查询使用
  `/api/archive/urls`、`/api/archive/history`，review 只保留 Site-AI job review 与 topic review。
- G2 benchmark/evidence 已迁到顶层 `benchmarks/g2`，不进入 production wheel；CLI authoring的direct SQL/packfile/files/network
  数据面位于正式authoring owner中，历史实验profile不进入production import或当轮模型输入。
- frontend 安装由 lockfile-aware `npm ci` stamp 管理；cache、dist、egg-info 与 tsbuildinfo 按可重建生成物处理，不作为源码事实。
- overview使用聚合SQL而不是逐package/frontier N+1；高频readiness使用light采样且不做storage deep probe，集中 proxy pool 已物理删除；显式deep audit与gate复用一次
  schema/storage采样。archive复用service-owned transport pool，browser在operation内lazy启动；frontend static按请求只打开并有界读取
  单个文件，不扫描整个revision目录。
- DB ORM 位于 `db/models/`，schema drift/reset 位于 `db/schema_status/`；migration、bootstrap 和 metadata 使用同一规范入口。
- capture persistence、requests transport、politeness contract/backend/factory，以及 replay lookup/rewriter 都已拆为职责 package；
  execution gate、admission 和 PostgreSQL fence 统一位于 `execution_gates/`。
- `site_ai/package/`、`source/`、`workflow/`、`authoring/`、`runtime/`已经拆出owner。source只保留单一Git repository、job/immutable
  revision reachability refs与commit-addressed export；数据库current commit是唯一运行revision事实。package contract直接读取普通
  source目录，不存在`PackageTree`、CandidateStore snapshot、candidate digest、accepted publication或runtime pointer；`site_ai`根目录
  继续没有业务实现池。
- `site_ai/template_tree/` 于 2026-08-28 经 owner 决定继续保留，作为 authoring 能力储备与可选 codec 格式参考；当前无生产消费者是已知且接受的状态，不属于死代码或证据缺口，后续接线另行决策。
- operator console 采用 `app/ + features/ + shared/`，feature API/types/tests co-locate；后端已建立 owner 目录和独立
  `tests/contract/`，所有 PostgreSQL fixture 消费者已归入 integration，WP-17 的大测试拆分和路径审计已完成。
- 旧 module path、re-export shim、兼容 alias 和 package-root 内部 import 由 contract test 拒绝；结构迁移不为 fresh 项目
  保留历史负担。

这些事实表示结构和聚焦合同已经存在，不等于 production readiness，也不替代 WP-18 最终验证记录。

### 已登记的可选优化

- `src/aichiver/learning/topic/features.py` 的 `_dom_evidence` 仍会对同一份 bounded document 再解析一次 DOM evidence；
  该路径仅在 learning policy 启用后进入生产热路径。当前 policy 为 disabled，因此这只是可选优化，不是当前生产问题或证据缺口。

## 仍需取得的证据

### PostgreSQL 与并发

本轮已经取得的结构/并发证据：

- 一次完整隔离 PostgreSQL integration 运行达到 **461 passed / 6 skipped**；后续 WP13 回滚后，受影响的 URL identity PostgreSQL 定向集再次 **19/19 passed**，并对全部 468 个 integration test 完成 collect/import 校验。
- fresh reset/bootstrap、schema drift、light readiness 均为 ready；最终 fingerprint 为 `919507a122978a30b5742d465543a25738c8102bcb439f43e041accc3126c5d1`。
- clean artifact root 下 productization gate 的 schema/execution/authoring/storage 全部 ready/healthy。
- WP9 的 capture writer vs latest/label reader 运行 40 轮并发竞争：每轮 reader 都在 writer commit 后看到新 `MAX(id)`，stale evidence 被拒绝，`pg_stat_database.deadlocks` 增量为 **0**。
- 同 canonical URL 的 PostgreSQL identity 并发与 exact-path collision fail-closed 已在定向 integration 中证明。

当前环境没有配置可直接使用的 admin test DSN；最后一次尝试创建临时管理员角色又被执行环境安全层拦截，因此**最终工作树上的整套 468 PostgreSQL integration tests 没有再次完整实跑**。这项属于 PostgreSQL integration test 环境证据缺口，不能把 `2 passed / 466 skipped` 的无 admin 运行冒充全量通过。

### Source 与 Authoring 证据

- fresh schema、ORM与bootstrap必须共同证明`current_commit_oid`/`candidate_commit_oid`约束、claim epoch CAS和Package 0 NULL规则；
- Git路径必须证明same-tree commit复用、job current/best ref、immutable revision reachability、exact export重建、失联object cleanup与
  DB/ref更新故障；
- activation必须证明runtime export准备失败、root rollback、COMMIT ACK unknown、concurrent delete/update fence与in-flight old
  revision完成时都只以DB current/package/apex/job事实分类；
- 真实Authoring smoke必须证明正式数据库DDL/DML、原packfile range读取、普通candidate写入、真实network/proxy、严格终态JSON、
  same-session Repair和跨轮污染为零；
- Authoring直接SQL产生的真实数据库写入不可由validation/Reject自动撤销；smoke必须观察这一语义，而不能用read-only或临时数据库
  代替后宣称通过；
- `site-ai-authoring-cli-progressive-disclosure-plan.md`只记录历史实验，不能替代当前production path的真实provider证据。

### Worker、provider 与 browser

- 真实 spawn 下的 partial frame、timeout、失联、process-group reap、callback/root cleanup 和 recovery；
- 真实 Codex provider 的 preflight、generation、validation feedback、人工审核、activation 与 current revision execution；
- current-commit frontend revision、deterministic placeholder materialization、traversal、SPA fallback、Origin/CSRF、409/410/503与
  package render/replay的desktop/mobile browser flow；当前不保存aggregate materialized tree digest。Chromium与Firefox的replay
  network-isolation integration已通过，但这不替代完整browser flow。

provider、browser 或 live-network smoke 未配置产生的 skip 同样只是未取得证据。disposable process 是清理与结算边界，
不是 hostile-code protection。

### Learning 数据与 rollout

- 尚无已冻结的真实 train/validation/frozen-test windows、slice 最小样本量、置信区间规则或 gate policy receipt；
- F0 未评估，实施顺序实际偏离了“先 F0、后 production 改造”的计划，但 policy 保持 disabled，未把偏离扩大为线上 rollout；
- Gate A–E、sealed test replay、direct/one-hop/admission/scheduler 收益、真实吞吐/校准/成本均未评估；
- unit/contract test 只证明机制和边界，不是项目数据效果证据；`/api/topic-review/status` 的 missing/unconfigured checkpoint 与
  unavailable feedback count 也不得伪装成 0 或通过。

### 代码重排验证检查点

以下数字只记录 `docs/code-file-relayout-execution-log.md` 在 2026-08-19 的最终重排检查点，不是随 dirty working tree
自动更新的当前测试总数。后续改动必须重新运行对应命令，不能继续引用这些数字声称当前通过。

- WP-17/18 的结构门已完成：严格收集规则统一为 `--strict-markers --import-mode=importlib`，PG fixture 只由
  `tests/integration/conftest.py` 拥有，混合 PG/non-PG 测试文件为零；
- 最终执行证据记录在 `docs/code-file-relayout-execution-log.md`：strict collect 共 `4615` 项，其中 `4038` 个 non-integration；
  `4038` 个 non-integration 和 `91` 个 contract 全部通过，
  frontend 40 个测试和 production build 通过；
- integration 的 Chromium/Firefox replay network-isolation 2 个用例通过；其余 575 个因隔离 PostgreSQL test database
  不可用、fresh-schema URL 未配置、provider/cgroup 或 live opt-in 缺失而 skip，均只记为“未取得证据”；
- fresh PostgreSQL migration/bootstrap/drift/owner、真实 provider/browser/live flow 仍是环境证据缺口，不伪装成通过；
- production learning policy 仍为 disabled；机制实现已有聚焦测试，但主线二尚未取得真实 PostgreSQL、known-COMMIT 并发、
  fast-lane 全 terminal release、threshold restart/rollover、time-split replay、F0 与 Gate A–E 的发布证据。
