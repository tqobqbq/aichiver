# Aichiver 架构

本文描述 fresh dirty working tree 的 as-built 运行架构。产品约束以 `docs/requirements-and-framework.md` 为准，Site-AI 的
逐项设计和 recovery matrix 以 `docs/site-ai-package-sdk-design-and-execution-plan.md` 为准。

实施状态：当前 fresh runtime 只有按 `get_urls.id ASC` 扫描的普通 frontier，没有 fast-feedback lane，也没有
production X/Y predict、training 或 checkpoint 接线。下文标为 WP-06/WP-07 的 learning activation 是另行批准后才实施的
可选未来方案，不是本次 package/目录改名或当前 baseline 已有能力。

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
layout、accepted source store 和 frontend repository；execution 与 governance 各持一个指向其唯一入口的无状态 worker
supervisor。facade 不暴露这些底层对象，也不允许 route handler 把 runtime 当 service locator 使用。

| 平面 | 所有能力 | 明确不拥有 |
|---|---|---|
| execution | accepted/current snapshot、process/render/periodic/frontend、frontier runner、显式 archive | candidate、publication、review、provider、model |
| governance | candidate/source/release 治理、validation/activation、workflow/reconciler、review/delete/console | LLM transport、online frontier state、learning model |
| authoring | provider、agent、MCP、tools、generation、visibility audit、host preflight | activation publication、accepted execution、learning |
| learning | 当前仅 disabled facade；`predict` 返回 neutral，`record` 是可观测 no-op | model/checkpoint、fast-feedback lane、Site-AI workflow |

依赖方向为 composition → 各平面；application 只依赖 operation executor、recovery probe、leadership 等窄 protocol。
execution operation graph 只能解析 accepted/current source；candidate validation 和 activation publication 由独立 governance
operation graph 注入。`dispatch.py` 只解码并调用显式 services factory；普通 `TrustedPackageWorker` 默认指向
`runtime/execution_entrypoint.py`，governance composition 显式创建指向 `runtime/governance_entrypoint.py` 的 worker。
execution child 因而不能通过统一入口导入 `CandidateStore` 或 governance writer。

authoring preflight 不 ready 时 authoring slot 明确 unavailable，governance 仍以 unavailable generator 启动并保留事实查询、
审核、删除和 reconciler 能力。WP-06、WP-07、WP-16B 未获批准，因此 learning slot 固定 disabled；这不会改变普通
`get_urls.id ASC` execution。

## Fresh 数据与身份

PostgreSQL 18、`0001_fresh_schema` 和 bootstrap sentinel 是唯一基线。平台时间使用 ProjectSecond；capture 与 Artifact
identity 可能超过 JavaScript safe integer，因此 browser-facing JSON 使用 canonical decimal strings。

GET/POST capture 是两个 namespace。所有 SDK、API、render 和 archive read 接口传递：

```python
CaptureRef(kind="get" | "post", id=int)
```

URL 只使用 canonical wire identity。`get_urls` 是冷身份，`get_url_states` 是一对一热状态；processing/suppression、
score/version 和 committed standard fetch observation 都在 state 中。graph verifier 在无 FK 的 capture/artifact 关系上
执行完整绑定检查，并在不一致时 fail closed。

## Package source 与发布

`site_ai_packages` 是唯一 package 注册表，package `0` 随应用 deployment snapshot；非零 package 的 source truth 是
独立 bare Git 的 `refs/packages/<id>/accepted`。candidate 位于 Git 外，按 job+tree digest sealed；accepted tree 导出为
immutable runtime release，Web/worker 不能从可写 candidate 旁路加载。

package 行只保存 ID、active 状态和时间。apex 保存 current/pending/waiting binding。workflow 以 state+digest+review epoch
CAS 串行化 modify/reject/accept；activation pin frozen reviewed source、predecessor 和 registration，不能在运行中改读
latest candidate。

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
2. worker 在 root transaction 中重读 URL、apex、current package 和 source snapshot。
3. `router.route(ctx, url).process_url(ctx, ProcessUrlRequest(...))` 执行；cross-apex discovery 在同一 worker 中再次 route target
   package 并调用 `can_admit_url`。
4. exact `ProcessUrlResult` 决定结算：completed/skipped 与 processing CAS COMMIT；deferred ROLLBACK；异常 rollback 后独立
   failure CAS。
5. coordinator 只按 durable facts 推进内存安全前缀并低频 CAS flush singleton sweep row。

当前没有 per-URL lease、generation、operation history、fast lane、priority queue 或 durable in-flight row，也没有
production learning。score/topic/uncertainty 不参与已入表 URL 的选择。

### 可选 Learning Activation（WP-06/WP-07，尚未实现）

WP-06 只增加 dormant typed contract：有界不可变的 `FeatureVector(indices=...)`、`UrlCandidate.feature_vector` 和仅允许
`completed` 携带的 finite `0..1` `ProcessUrlResult.page_reward`（Y）；默认 discovery 不生成 X，默认结果仍令 Y 为 `None`。
WP-07 获批后才接通下面的数据流。

source worker 在根事务中由 `DirectUrls` 私下收集本次真正 `inserted` 的 URL + `FeatureVector(X)`；existing、duplicate 和
rejected 不形成 fast-feedback 项，也不覆盖已有 X。dispatcher 在 source COMMIT 前完成有界编码校验，只有 known COMMIT
后才通过 runtime-private worker result 把 inserted URL + X 交给 parent。parent learning service 执行 predict，并按
`topic-learning-policy` 配置的 `0..1` 概率抽样；抽中的 `url_id + X` 进入独立、bounded、process-local fast-feedback lane。

fast-feedback lane 优先于普通 FIFO，但默认每连续 8 个 fast selection 后，只要普通 queue 非空就先选择一个普通 item，
防止普通 backlog 饥饿；它不改写普通 fixed tail、durable cursor 或 `get_urls.id ASC` 相对顺序。两条 lane 共用 hard gate、
URL 去重、in-flight、settlement/recovery 和 rollover barrier；失效、重复、已在途或队列已满的项只丢失快速反馈机会。
fast 项被选择时，`url_id + X` 一起转入共享 in-flight selection 并保留到结果判定结束，不另建 pending store。普通 DB scan
始终按 ID 升序，fast lane 丢失或 learning degraded 时仍能完成普通抓取。

fast-feedback 目标的 `process_url` 在页面评分有效时返回 `page_reward(Y)`。只有结果为 `completed`、目标根事务 known COMMIT
且该 fast selection 保留 X、结果有 Y 时，execution 才调用注入的 `learning.record(X, Y)`；`skipped`、`deferred`、异常、rollback、
COMMIT unknown 或缺 X/Y 都不训练。原始 DOM、X、lane membership 和 sample ledger 都不持久化，也不建立独立 pending
feature store。checkpoint 仍是两个文件分别原子 replace：先保存模型，再保存以 model digest/update count 绑定的
calibration；两次 replace 之间崩溃时保留有效模型并重置不匹配的 calibration，不声称 bundle-level atomicity。

### Render

Web 先验证 canonical requested URL 与 `CaptureRef` 完整 graph/binding，再启动 worker。worker pin current source，调用
`route(ctx, url).render(render_ctx, url, capture)`，返回 `RenderResult`；标准 render context 是 rollback-only/read-only
convention，Web 负责 HTTP headers 和编码。render 默认 `Cache-Control: no-store`，未命中不回源。

### Validation 与 activation

validation 在一个 worker/root transaction 中执行 `prepare → trial → ROLLBACK`。activation 从 frozen reviewed release 启动
worker，只执行 `prepare`；prepare effects、frontend manifest/registration、package/apex/job CAS 同一 COMMIT。
外部网络、文件、subprocess、额外 connection 和 sequence effect 不随 rollback 撤销。

workflow runner 只依赖 `PackageGenerator` 和 validation/activation operation executor protocol。concrete agent generator 由
authoring composition 提供；candidate resolver、publication lineage、activation admission 和 settlement 属于 governance
operation runtime，不进入 accepted execution runtime。

### Periodic

`crawl_plans` 是 package-owned durable fact，identity 为 `(site_ai_package_id, apex_domain_id-or-NULL, task_name)`。
持有同一 coordinator leadership 的调度器按 due plan ID 选择、在内存 reservation 中运行，并用 `schedule_version` + settlement token CAS 结算。它从
`periodic.TASKS[task_name]` 直接加载 code；apex 只是可选 context，不决定 owner。package inactive/updating 时不 dispatch，
但 plan 不被隐式删除。

periodic task 通过 `ctx.periodic` 发出的全部 mutation 在 operation-local overlay 中折叠。成功 settlement 才取得短事务级
package advisory lock，按 plan ID CAS 已有行并以稳定 identity 顺序插入新行；任一冲突回滚 task effects 和全部排期变更。

### Frontend

`prepare` 最多注册一个 frontend root/name/static root。authoring/build 产物进入 candidate/review，activation 物化为
immutable browser release + manifest/tombstone。普通 URL 重定向到 revision URL；action 用 strict JSON
`FrontendActionRequest/Result` 在 trusted worker 中执行，不经过 router。stale revision 返回 409，已撤销/过期 manifest 返回
410；COMMIT unknown 返回 indeterminate，不自动重试。

## 准入与治理

运行准入直接读取 apex status/waiting、package active state、source/manifest currentness 和 scheduler facts；这些检查不是
package 权限边界。waiting/updating/inactive 会停止新的相关 dispatch 或 current admission；leadership、数据库读取或 COMMIT
结果不确定时停止取项或按 operation-specific durable facts 恢复，不能凭内存假设推进 cursor。已经 pin
source/capture/manifest 的 operation 可按各自规则完成。

删除 package 先建立 target fence、停止新 admission、处理 current/pending apex 和 package-owned plans/frontend reachability，
再完成 durable cleanup。它不自动迁移或删除 package 业务表；source/browser bytes 只在离线全局 barrier 后 GC。

## 安全含义

worker 的 process boundary 不是安全 sandbox。package 可以读取 application service data、另开连接、访问公网、写平台表和
创建脱离已知 process tree 的子进程。安全措施集中在：可信发布流程、operator review、日志/模型最小化、浏览器 origin/CSP、
graph/type/CAS 正确性和数据库未知状态 fail closed。

## Readiness 与降级

`/health` 是进程 liveness；`/api/readiness` 同时返回平台 execution readiness、四个 runtime slot 和 authoring preflight。
四个 slot 各有 `new/building/ready/stopping/stopped/unavailable` lifecycle 事实，并通过 `available/ready/degraded/disabled`
表达能力状态：

- 数据库 schema、storage、frontier/package facts 组成 execution readiness，不运行 provider preflight；
- execution slot 可在没有 Codex/Claude、MCP 或可用 authoring cgroup 时保持 ready；
- governance reconciler 的错误只让 governance degraded，不把成功的 execution transaction 改判失败；
- authoring 只有 preflight ready 才暴露 generator；不可用时 generation 请求明确失败；
- learning 始终报告 disabled，直到单独批准并实现 activation，不以“degraded”暗示模型已接线。

Overview 使用相同 payload 分四区展示 Execution、Learning、Governance、Authoring，不再合并成一个 Site-AI ready。

## 代码归属与剩余证明

核心组合位于：

- `src/aichiver/composition/api.py`：API 进程的四平面 lifecycle root；
- `src/aichiver/composition/execution.py`、`learning.py`、`governance.py`、`authoring.py`：彼此独立的 runtime composition roots；
- `src/aichiver/composition/coordinator.py`：唯一取得 execution leadership 的 CLI composition；
- `src/aichiver/site_ai/runtime/protocol/`：operation、result、codec、failure kind 和 services contract 的唯一 owner；
- `src/aichiver/site_ai/runtime/worker.py`、`dispatch.py`：process supervisor 与纯 dispatch；
- `src/aichiver/site_ai/runtime/execution_entrypoint.py`、`governance_entrypoint.py`：accepted execution 默认 target 与显式治理 target；
- `src/aichiver/site_ai/runtime/production.py`、`governance.py`、`operation_graph.py`：accepted execution、治理 operation 和共享 direct graph；
- `src/aichiver/site_ai/runtime/context/`：base/factory、HTTP/browser 与 transaction-bound adapters；
- `src/aichiver/site_ai/runtime/settlement/`、`recovery.py`、`frontend/`、`render.py`；
- `src/aichiver/site_ai/source/`、`workflow/`、`authoring/`：source truth、治理状态机和 LLM transport；
- `src/aichiver/application/execution/frontier/runner.py`、`pool.py` 和 `src/aichiver/application/execution/periodic/`；
- `src/aichiver/application/archive/`、`platform/`：显式 archive/replay use case 与 bootstrap/readiness/overview；
- `src/aichiver/api/routes/package_render.py`、`routes/frontend.py` 和 Site-AI workflow routes。

仍需真实 PostgreSQL、多进程并发、worker crash、COMMIT ack loss、frontend stale revision 和目标部署长期运行证明；文档不把
聚焦 unit test 或本地模拟升级为 production guarantee。
