# Aichiver 架构

本文描述 fresh dirty working tree 的 as-built 运行架构。产品约束以 `docs/requirements-and-framework.md` 为准，Site-AI 的
细化运行契约和 recovery matrix 以 `docs/site-ai-package-runtime-contract.md` 为准。

主线二机制代码已进入 fresh runtime：public X/Y、三族模型、bounded worker RPC、known-COMMIT update/checkpoint、完整
discovery helper、fast-feedback lane、learning admission 和 adaptive ID sweep 均已接线。版本化
`config/topic-learning-policy.json` 当前仍为 `mode: disabled`，因此 coordinator 不构造模型或 fast lane，ordinary frontier
注入 pure-ID high-recall policy，production 行为仍按 `get_urls.id ASC` 全量扫描。真实数据、F0 与 Gate A–E 尚未评估；
“代码已实现”不能写成“learning rollout 已通过”。

## 总体边界

平台只负责 HTTP/API、数据库事实、发布/workflow、frontier/plan coordinator、operation supervisor 和结果编码。
package 负责站点业务：抓取、解析、发现、业务表、显式归档、render、periodic task 和可选 frontend。

```text
HTTP/API
  ├─ URL/capture graph validation ──┐
  ├─ current package/revision read ──┤
  └─ scheduler selection             │
                                     v
                          TrustedPackageWorker
                                     │ one frozen operation
           ┌─────────────────────────┼─────────────────────────┐
           v                         v                         v
      route -> handler          periodic.TASKS          frontend.handle
           │                         │                         │
           └──────────── direct context / root transaction ─────┘
                                     │
                         typed result + settlement CAS
```

worker 拥有应用 DSN、网络、文件和 process 权限。它不是 broker、sandbox 或 capability boundary；一次 operation 一个
disposable process 只用于状态清理、超时和 result/reap 生命周期。

## 四平面组合与依赖方向

API 进程在 `src/aichiver/composition/api.py` 中组合四个独立 lifecycle slot。它们在同进程共享一次构造的 package
layout、source repository/export store和frontend cache；execution与governance各持一个指向其唯一入口的无状态worker
supervisor。facade 不暴露这些底层对象，也不允许 route handler 把 runtime 当 service locator 使用。

| 平面 | 所有能力 | 明确不拥有 |
|---|---|---|
| execution | 数据库current source revision、process/render/periodic/frontend、frontier runner、显式archive；coordinator形态可注入learning runtime | candidate、activation、review、provider |
| governance | candidate Git revision、runtime export、validation/activation、workflow/reconciler、review/delete/console | LLM transport、online frontier state、learning model |
| authoring | provider、agent、普通CLI/SQL/files/network、generation、visibility audit、host preflight | activation、online execution、learning |
| learning | API slot 只是 status-only disabled lifecycle；coordinator-only runtime 按 policy 独占 model/checkpoint、read-only RPC、feedback 与 lane | Site-AI workflow、candidate/activation、API live-coordinator 查询 |

依赖方向为 composition → 各平面；application 只依赖 operation executor、recovery probe、leadership 等窄 protocol。
execution operation graph只解析数据库指定的current source commit；candidate validation和activation由独立governance
operation graph注入。`dispatch.py`只解码并调用显式services factory；普通`TrustedPackageWorker`默认指向
`runtime/execution_entrypoint.py`，governance composition 显式创建指向 `runtime/governance_entrypoint.py` 的 worker。
execution child 因而不能通过统一入口导入candidate mutation或governance writer。

authoring preflight 不 ready 时 authoring slot 明确 unavailable，governance 仍以 unavailable generator 启动并保留事实查询、
审核、删除和 reconciler 能力。API learning slot 不持有 coordinator singleton；取得 leadership 的 coordinator composition
才构造 policy-driven learning runtime，并通过窄 execution port 注入 worker/frontier。当前 disabled policy 使该 runtime
不加载model/checkpoint或创建lane，worker也不创建learning socket/RPC proxy或提取不会消费的features；这不改变普通
`get_urls.id ASC` execution，也不让application/runtime child直接import FTRL/checkpoint owner。

跨平面且没有状态所有权的基础语义放在 `src/aichiver/` 根级窄 leaf：`strict_json.py` 只拥有 duplicate-key/non-finite
拒绝，`fixed_point.py` 只拥有 exact number/unit/fixed-point 规则，`monotonic_deadline.py` 只拥有 monotonic deadline 与
lock acquisition，`artifact_identity.py` 只拥有 Artifact packed identity。调用方保留自己的长度上限、错误投影和事务语义。
`learning/model/__init__.py` 只是 package marker；checkpoint、families、ensemble、FTRL 和 schema 必须直接从职责 leaf 导入，
避免 package import 建立隐式能力面。

## Fresh 数据与身份

PostgreSQL 18、`0001_fresh_schema` 和 bootstrap sentinel 是唯一基线。平台时间使用 ProjectSecond；capture 与 Artifact
identity 可能超过 JavaScript safe integer，因此 browser-facing JSON 使用 canonical decimal strings。

GET/POST capture 是两个 namespace。所有 SDK、API、render 和 archive read 接口传递：

```python
CaptureRef(kind="get" | "post", id=int)
```

URL 只使用 canonical wire identity。`get_urls` 是冷身份，`get_url_states` 是一对一热状态；processing/suppression、
score/version 和 committed standard-fetch success/failure facts 都在 state 中。graph verifier 在无 FK 的 capture/artifact 关系上
执行完整绑定检查，并在不一致时 fail closed。

## Package source 与发布

`site_ai_packages`是唯一package注册表和非零package current source owner：

- Package 0直接使用应用deployment中的`scripts/site_packages/0/`，随主项目Git和应用发布；它不进入Site-AI source workflow。
- 非零package共用单一bare`packages.git`，但Git只保存immutable commit object和reachability ref。
- `site_ai_packages.current_commit_oid`是非零package当前运行revision的唯一业务真相；不存在moving accepted ref或runtime current pointer。
- `llm_jobs.candidate_commit_oid`是未完成job当前candidate revision；job refs按`job_id/claim_epoch`保持current/best commit可达。
- 人工接受时创建immutable package revision ref，随后activation transaction把`current_commit_oid`从expected predecessor切到reviewed commit。

candidate仍是Git外普通可写目录，但宿主直接用Git index/tree/commit提交。commit OID是业务revision identity；tree/blob OID只在Git内部
用于写入、读取和no-op判断。静态检查、dynamic validation、human diff和Accept都读取exact commit export，不构造`PackageTree`、
自定义tree digest、bytes snapshot或custom restore/export。

runtime source目录是`commit_oid`派生的可重建缓存。activation在DB transaction前保证目标commit和export可用；transaction中运行
frozen commit的`prepare`并原子提交prepare effects、`current_commit_oid`、纯解析frontend facts、periodic registration和package/apex/job CAS。
COMMIT response不确定时只重读数据库事实；Git ref和export只可能留下可清理垃圾，不参与current-state分类。

固定 source contract：

```python
# router.py
def route(ctx, url: str): ...

# lifecycle.py
def prepare(ctx) -> None: ...
def trial(ctx) -> None: ...
```

`route` 返回 handler；handler 的 `can_admit_url/process_url/render` 使用 SDK typed request/result。`periodic.py:TASKS` 和
`frontend.py:handle` 是可选 package-owned入口，不经过 router。package 内部任意文件、导入和业务表都不进入平台逐文件 registry。

## Operation 数据流

### 运行角色与 Leadership

API runtime 负责 HTTP 查询、管理 mutation、render/frontend action 和 workflow 请求，不取得 coordinator leadership，也不提供
`POST /api/frontier/run-next`。需要选择 frontier URL 或 due periodic plan 的进程必须以 coordinator runtime 启动。

`frontier-loop`、`periodic-run` 和 `run-topic` 共用唯一的 PostgreSQL session advisory lock；锁由一个专用 session 持有，
三个命令在同一数据库上互斥。Frontier 与 periodic 在每次选择及 recovery 前都重新确认该 session 仍持锁；连接或锁状态不确定
就停止新 dispatch。runtime shutdown 只释放并关闭这份 leadership 一次。

### Process URL

1. 持有共享 coordinator leadership 的 CLI runtime 按 `get_urls.id ASC` 选择 URL，并冻结
   sweep/processing/suppression baseline。
2. worker 在 root transaction 中重读 URL、apex、current package 和 source commit export。
3. `router.route(ctx, url).process_url(ctx, ProcessUrlRequest(...))` 执行；cross-apex discovery 在同一 worker 中再次 route target
   package 并调用 `can_admit_url`。
4. exact `ProcessUrlResult` 决定结算：completed/skipped 与 processing CAS COMMIT；deferred ROLLBACK；异常 rollback 后独立
   processing failure CAS。
5. 默认 `fetch-url` 对 selected canonical GET 的成功 observation 与 terminal root transaction 同时提交；失败在 root rollback
   后用冻结的 fetch baseline 通过独立短事务记录。若 operation 同时异常，processing/fetch failure 在同一短事务原子提交；
   caught failure 后 deferred 只写 fetch fact。其他网络调用不自动观察。
6. coordinator 只按 durable processing/suppression facts推进内存安全前缀并低频 CAS flush singleton sweep row；fetch facts
   不参与 cursor recovery。

每个 direct operation 显式拥有一个惰性的 `ArtifactStorageProvider`；`ctx.store_artifact` 与 `ctx.archive` 从该 provider 取得同一
byte-storage instance。普通 archive service 也只在自身 lifecycle 内复用实例。provider 不是全局 locator，Artifact fsync pending
state 继续绑定产生写入的 SQLAlchemy Session，因此没有把 durable-before-COMMIT 语义移到进程级缓存。

系统仍不建立 per-URL lease、generation、operation history、持久 priority queue、durable in-flight row、link sample ledger
或 admission audit ledger。普通 lane 始终按 ID 升序；`sweep_state` 已持久 `fixed_tail/threshold_round/urgency_policy_version`，
同版本重启复用完整 round facts。disabled policy 使用 threshold 0 的 pure-ID fallback；`active`/`expansion_active` 才按
score、uncertainty、完成次数与时间计算 deterministic urgency，低于 threshold 的 URL 只软跳过本轮。

coordinator 主进程拥有唯一可变三族模型与 checkpoint writer。disposable worker 只通过有界、只读 `ctx.learning`
请求 page/link batch prediction；默认完整 helper 将 target admission、预测、normal admission、至多一个 fast override 和最终
URL persist 合并为一次调用，HTML 与资产分流。worker 只返回公开 typed result 和有界 host-private feedback/summary；parent
仅在 root transaction known COMMIT 后更新模型或把 ticket 放入 process-local bounded lane。ticket、one-hop frame、lane capacity
lease 和 in-flight state 都可丢失且在 terminal/rollover/shutdown 路径释放，不成为持久调度事实。完整语义见正式 learning design。
page feature extraction 通过 `readable_text_and_signal()` 对同一有界 HTML 只 parse 一次，同时取得保持原语义的 readable preview
与结构 signal；这只是纯计算复用，不缓存跨 operation 的可变页面事实。

### Render

Web 先验证 canonical requested URL 与 `CaptureRef` 完整 graph/binding，再启动 worker。worker pin current source，调用
`route(ctx, url).render(render_ctx, url, capture)`，返回 `RenderResult`；标准 render context 是 rollback-only/read-only
convention，Web 负责 HTTP headers 和编码。render 默认 `Cache-Control: no-store`，未命中不回源。

### Validation 与 activation

validation 在一个 worker/root transaction 中执行 `prepare → trial → ROLLBACK`。activation先从frozen reviewed commit根纯解析
可选strict`frontend.json`并物化browser bytes，再启动worker且只执行`prepare`；prepare effects、已冻结frontend
manifest/registration、package/apex/job CAS同一COMMIT。lifecycle没有frontend mutation surface。
外部网络、文件、subprocess、额外 connection 和 sequence effect 不随 rollback 撤销。

workflow runner 只依赖 `PackageGenerator` 和 validation/activation operation executor protocol。concrete agent generator 由
authoring composition 提供；candidate commit/ref lineage、activation admission 和 settlement 属于 governance
operation runtime，不进入 DB-current/Package 0 execution runtime。

concrete generator通过provider普通CLI会话运行。Authoring invocation直接获得正式项目数据库的应用级完整SQL、原packfile、
当前源码/SDK/批准知识、普通candidate文件、shell/Python、真实网络和代理；不创建read-only role、round-local database或
disposable clone，也不通过自定义Site-AI MCP、旧tool broker或JSON/base64 Artifact投影正文。SQL写入可能在review/activation前
永久生效，Authoring因此是受信任的数据库管理操作，不享有通用rollback或自动cleanup。

阶段严格终态JSON只结算`generate/skip/submit/refuse`。若上游CLI物理上无法直连某项能力，只允许保留不改变权限、数据范围或
结果语义的最小透明adapter；它不能恢复旧MCP tool semantics。历史真实模型实验见
`site-ai-authoring-cli-progressive-disclosure-plan.md`。

### Periodic

`crawl_plans` 是 package-owned durable fact，identity 为 `(site_ai_package_id, apex_domain_id-or-NULL, task_name)`。
持有同一 coordinator leadership 的调度器按 due plan ID 选择、在内存 reservation 中运行，并用 `schedule_version` + settlement token CAS 结算。它从
`periodic.TASKS[task_name]` 直接加载 code；apex 只是可选 context，不决定 owner。package inactive/updating 时不 dispatch，
但 plan 不被隐式删除。

periodic task 通过 `ctx.periodic` 发出的全部 mutation 在 operation-local overlay 中折叠。成功 settlement 才取得短事务级
package advisory lock，按 plan ID CAS 已有行并以稳定 identity 顺序插入新行；任一冲突回滚 task effects 和全部排期变更。

### Frontend

exact commit/deployment source根可选strict`frontend.json`，文件只能含`name/static_root`两个string字段；缺失表示不注册frontend。
registration由immutable source纯解析，不经`prepare`，也不占用额外`llm_jobs`列。浏览器文件必须已进入被审核的source commit；
activation只做确定性复制/placeholder物化，不运行非确定性build，也不计算额外materialized tree digest。非零revision由current
commit+registration推导，Package 0使用主应用deployment revision。普通URL重定向到revision URL；action用strict JSON
`FrontendActionRequest/Result` 在 trusted worker 中执行，不经过 router。stale revision 返回 409，已撤销/过期 manifest 返回
410；COMMIT unknown 返回 indeterminate，不自动重试。

## 准入与治理

运行准入直接读取 apex status/waiting、package active state、source/manifest currentness 和 scheduler facts；这些检查不是
package 权限边界。waiting/updating/inactive 会停止新的相关 dispatch 或 current admission；leadership、数据库读取或 COMMIT
结果不确定时停止取项或按 operation-specific durable facts 恢复，不能凭内存假设推进 cursor。已经 pin
source/capture/manifest 的 operation 可按各自规则完成。

URL blacklist 只表达 apex membership。worker/进程启动时从 `apex_blacklist` JOIN `apex_domains` 一次，构造 immutable
process-local apex set；operation context 只暴露 `matches(url)`。稳态准入不查询 blacklist 表，也没有 generation/hot reload；
数据库 membership 变更通过重启进程生效。

删除package先建立target fence、停止新admission、处理current/pending apex和package-owned plans/frontend reachability，再在数据库
transaction中删除job/package事实。它不自动迁移或删除package业务表；COMMIT后移除无DB reachability的job/revision refs和可重建
runtime/frontend cache，Git object按维护策略回收。

## 安全含义

worker 的 process boundary 不是安全 sandbox。package 可以读取 application service data、另开连接、访问公网、写平台表和
创建脱离已知 process tree 的子进程。安全措施集中在：可信发布流程、operator review、日志/模型最小化、浏览器 origin/CSP、
graph/type/CAS 正确性和数据库未知状态 fail closed。

## Readiness 与降级

`/health` 是进程 liveness；`/api/readiness` 同时返回平台 execution readiness、四个 runtime slot 和 authoring preflight。
四个 slot 各有 `new/building/ready/stopping/stopped/unavailable` lifecycle 事实，并通过 `available/ready/degraded/disabled`
表达能力状态：

- 高频execution readiness只做数据库revision/bootstrap、URL/frontier、Package 0/current commit基本可用性与runtime slot等light检查，
  不运行storage deep probe或完整schema catalog扫描；集中 proxy pool 已不存在；显式deep audit与productization gate复用一次deep schema/storage采样；
- execution slot 可在没有 Codex、可用 authoring process fixture或provider凭据时保持 ready；
- governance reconciler 的错误只让 governance degraded，不把成功的 execution transaction 改判失败；
- authoring 只有 preflight ready 才暴露 generator；不可用时 generation 请求明确失败；
- API learning lifecycle slot 当前报告 disabled；这是 API 不持有 live coordinator model 的组合边界，也与版本化 policy 的
  当前 disabled mode 一致。启用 `shadow/training/admission/active/expansion_active` 必须先满足对应 rollout gate，不能只改状态文案。
- `/api/topic-review/status` 只读取 policy 文件、三个 family 经 member/calibration 完整性验证的 committed generation 与数据库 `SweepState`；它不访问 live
  coordinator，不暴露 RPC latency、lane size、未 checkpoint update 或 process-local counter。

Overview 使用相同 payload 分四区展示 Execution、Learning、Governance、Authoring，不再合并成一个 Site-AI ready。

## 代码归属与剩余证明

核心组合位于：

- `src/aichiver/composition/api.py`：API 进程的四平面 lifecycle root；
- `src/aichiver/composition/execution.py`、`learning.py`、`governance.py`、`authoring.py`：彼此独立的 runtime composition roots；
- `src/aichiver/composition/coordinator.py`：唯一取得 execution leadership 的 CLI composition；
- `src/aichiver/site_ai/runtime/protocol/`：operation、result、codec、failure kind 和 services contract 的唯一 owner；
- `src/aichiver/site_ai/runtime/worker.py`、`dispatch.py`：process supervisor 与纯 dispatch；
- `src/aichiver/site_ai/runtime/execution_entrypoint.py`、`governance_entrypoint.py`：DB-current/Package 0 execution 默认 target 与显式治理 target；
- `src/aichiver/site_ai/runtime/production.py`、`governance.py`、`operation_graph.py`：current revision execution、治理 operation 和共享 direct graph；
- `src/aichiver/site_ai/runtime/context/`：base/factory、HTTP/browser 与 transaction-bound adapters；
- `src/aichiver/site_ai/runtime/settlement/`、`recovery.py`、`frontend/`、`render.py`；
- `src/aichiver/site_ai/source/`、`workflow/`、`authoring/`：source truth、治理状态机和 LLM transport；
- `src/aichiver/application/execution/frontier/runner.py`、`pool.py` 和 `src/aichiver/application/execution/periodic/`；
- `src/aichiver/application/archive/`、`platform/`：显式 archive/replay use case 与 bootstrap/readiness/overview；
- `src/aichiver/api/routes/package_render.py`、`routes/frontend.py` 和 Site-AI workflow routes。

仍需真实 PostgreSQL、多进程并发、worker crash、COMMIT ack loss、frontend stale revision 和目标部署长期运行证明。主线二还
缺真实 train/validation/frozen-test 数据、预冻结数值门、F0、sealed replay 与 Gate A–E dossier；文档不把聚焦 unit/contract test
或本地模拟升级为 production guarantee。
