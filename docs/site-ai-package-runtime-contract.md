# Site-AI Package Runtime Contract

本文是 Site-AI package、trusted runtime 与 operation recovery 的细化现行合同。它不能覆盖上位权威：

1. `requirements-and-framework.md`：产品需求与不可改变边界；
2. `architecture.md`：当前 as-built 组合与依赖方向；
3. `persistence-principles.md`：持久化事实和事务边界；
4. `repository-structure.md`：代码 owner。

package 编写示例见 `script-authoring.md`，运行权限见 `script-runtime.md`，发布状态机见 `rollout.md`，浏览器与服务端信任边界见
`security.md`。带日期的实施过程见 `site-ai-package-runtime-history.md`，不具有规范效力。

## 当前能力边界

当前 runtime 已实现：

- `router.route(ctx, url) -> handler`；
- `handler.can_admit_url/process_url/render`；
- `lifecycle.prepare/trial`；
- `periodic.py:TASKS`；
- `frontend.py:handle`；
- public `site_package_sdk` facade 与 direct context；
- 一次 operation 一个 disposable trusted worker；
- pure-ID frontier、package-owned periodic、revision-addressed frontend；
- validation、activation、delete 与各 operation 的 durable readback。

主线二 runtime 机制也已实现：public `FeatureVector/LearningPrediction`、completed-only `page_reward`、nullable
`one_hop_score`、只读 `ctx.learning` bounded RPC、默认完整 discovery helper、host-private feedback codec、coordinator-owned
model/checkpoint、process-local fast lane 与 adaptive sweep。当前版本化 policy 为 `mode: disabled`，所以 coordinator 不构造
model/checkpoint/lane state，learning admission、online update、fast dispatch 与 adaptive ordinary gate 均不改变 production
行为；worker也不创建learning socket/RPC proxy或提取不会消费的page/link features。真实数据、F0 与 Gate A–E 尚未评估；机制
合同不能冒充 activation 证据。
页面/链接价值、反馈训练与 adaptive frontier 的详细语义由
`learning-link-value-and-adaptive-frontier-design.md` 定义；实施台账和未完成的数据门见
`learning-link-value-and-adaptive-frontier-execution-plan.md`。

自动 Authoring 使用 provider 的普通 CLI 会话，并把正式项目数据库的应用 DSN、原 packfile 根、当前源码/SDK/批准知识、普通
可写 candidate 目录、shell/Python、真实网络和代理直接交给模型。模型拥有应用级完整 SQL；平台不创建只读/SELECT-only role、
round-local database或disposable clone，也不通过自定义 Site-AI MCP、tool broker、JSON/base64 Artifact投影或 opaque route handle
转发这些能力。严格阶段终态 JSON 只负责 `generate/skip/submit/refuse` 结算，不构成数据面。

## Package 与信任模型

Site-AI package 是 fully trusted 应用代码。接受或执行 candidate 等同于允许其以应用服务账号执行 Python：

- worker 可读取应用 DSN、全部 package source、共享 SDK、内部 `aichiver`、环境变量和可达文件；
- 可直接访问公网、本机服务、archive storage、数据库和 subprocess；
- 可另开 connection、独立 commit、修改平台表或绕过 SDK；
- standard context 只提供正确默认组合，不是 capability、数据库或网络权限边界；
- disposable process 只减少 globals/module cache/thread/connection 的无意跨 operation 复用，不是 hostile-code sandbox；
- root rollback 不撤销 HTTP、文件、subprocess、sequence、对象存储或额外连接效果。

安全依赖发布信任、人工审核、最小化日志/prompt/review payload、浏览器 origin/CSP 和数据库事实 fail closed。不能把普通 timeout、
context shape、文件只读或 process group cleanup 描述成权限隔离。

## 固定 Package 入口

必须存在：

```python
# router.py
def route(ctx, url: str):
    ...

# lifecycle.py
def prepare(ctx) -> None:
    ...

def trial(ctx) -> None:
    ...
```

`route/prepare/trial` 都是同步函数；`prepare/trial` 必须返回 exact `None`。router 不提供旧式 `run` 入口，也不存在 dict
dispatcher、`LIMITS`、通用package manifest、编号crawler、逐文件registry或兼容入口。

handler 提供：

```python
def can_admit_url(self, url: str) -> bool: ...
def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult: ...
def render(self, ctx, url: str, capture: CaptureRef) -> RenderResult: ...
```

`can_admit_url` 只接受 canonical absolute URL 并返回 exact `bool`。`process_url` 的完整正常结果只有：

```text
completed
skipped(reason_code)
deferred(reason_code, retry_after_seconds)
```

`None`、普通 dict、hook state、bytes 或 truthy object 都不是成功。只有 completed 可携带 finite `page_reward in 0..1`；
skipped/deferred 不得携带 reward。host insertion list、探索聚合和自由 report 不进入 public result。

可选入口：

```text
periodic.py:TASKS
frontend.json  # optional strict {name, static_root} source descriptor
frontend.py:handle(ctx, FrontendActionRequest) -> FrontendActionResult
```

`frontend.json`缺失表示不注册frontend；存在时registration由exact source纯解析。periodic和frontend action不经过router。

## Operation Matrix

所有 package Python 由同一个 launcher 执行；每个 worker 只接收一个 frozen envelope：

| operation | package 调用 | 标准 root transaction | durable recovery owner |
|---|---|---|---|
| `process_url` | current `route().process_url` | completed/skipped COMMIT；deferred ROLLBACK；异常 rollback 后短事务 | URL processing/suppression 与 standard-fetch facts |
| `render` | current `route().render` | rollback-only/read-only convention | HTTP 请求失败，不自动重跑 package code |
| `periodic` | current `periodic.TASKS[name]` | task effects + schedule/token CAS COMMIT；异常后短事务 | plan version/token/row |
| `frontend_action` | exact manifest `frontend.handle` | action effects COMMIT | ACK unknown 返回 indeterminate，不自动重试 |
| `validation` | exact candidate commit export `prepare -> trial` | 始终 ROLLBACK | candidate identity、rollback outcome、workflow CAS |
| `activation_prepare` | frozen reviewed commit `prepare` | prepare + frozen frontend facts + activation CAS COMMIT | workflow claim、DB current commit 与 package/apex/job facts |

不存在通用 `operation_runs`、per-URL/per-plan lease 或通用 exactly-once 结果表。每类 operation 必须读取自己的最小 durable facts。

final result 在 worker、root connection 和已知 process group 被收尾/reap 前仍是 provisional；随后 supervisor 才交付 result 和释放
slot。fully trusted code 可以脱离已知 process tree，这仍是已接受风险。

## Source Resolver 与 Operation-local Pin

标准resolver按operation分流：

- `process_url/render/periodic`：读取package row并解析数据库`current_commit_oid`；Package 0直接解析应用deployment source；
- cross-apex target：在当前operation中首次读取target package的current source；
- `validation`：只解析envelope中的exact candidate commit并使用其导出目录；
- `activation_prepare`：只解析frozen reviewed commit和expected DB predecessor；
- `frontend_action`：只解析manifest-addressed exact source revision。

Package 0没有独立Git ref、digest-addressed deployment或runtime pointer。非零package的durable current source truth只有
`site_ai_packages.current_commit_oid`；单一bare`packages.git`保存commit object，immutable revision ref只保证对象可达。runtime
export按commit OID派生并可重建，不是source truth。

一个operation首次成功解析package后，按package ID + source revision固定到worker退出；并发activation不reload已pin namespace。
resolver不能把validation/activation/action退化为重新读取current，也不能从latest candidate、latest review或可写workspace猜目标。
物理source/browser cache只有在不再被DB current、job或frontend retention引用后才可清理。

## Process URL Binding

coordinator selection 冻结：

```text
url_id
sweep_started_at
last_processing_attempted_at
suppression_reason
```

worker 在 root transaction 中重读 URL、apex、current package、hard eligibility 和上述 processing baseline。冲突、suppressed、
waiting、inactive/updating 或不可解析的 current commit/export 都在 package code 前 fail closed。

worker 同时冻结 standard-fetch baseline：

```text
last_fetch_attempted_at
last_fetch_success_at
last_http_status
last_fetch_error_kind
```

它只用于当前 selected URL 的默认 canonical GET observation CAS，不参与 frontier cursor recovery。

`ProcessUrlRequest` 只含：

```python
ProcessUrlRequest(
    url=canonical_url,
    url_id=url_id,
    apex_domain_id=apex_id,
    apex_hostname=hostname,
)
```

package 不能通过返回 payload 修改 operation identity。fully trusted direct SQL 仍可破坏 standard baseline；这种竞争使 terminal
CAS 失败并回滚，不做隐藏合并。

## Processing Settlement

当前 URL 的 standard `ctx.urls.suppress/unsuppress` 进入 operation-local overlay。completed/skipped terminal statement 同时以
`IS NOT DISTINCT FROM` 匹配旧 processing attempted 与 suppression，并写最终 suppression：

- completed：写 processing attempted/success，清 processing error，failure count 归零；
- skipped：写 processing attempted，清 processing error和 failure count，不写 processing success；
- deferred：root rollback，不写 processing fact；coordinator 只保留可丢失 not-before；
-异常：root rollback 后，独立短事务按旧 processing baseline 写 attempted/error 并递增 failure count。

settlement second 使用数据库时钟，并至少等于 selection 的 `sweep_started_at`。同一 terminal settlement 的 attempted/success
复用一个值，保证本 sweep readback 可判定。

terminal rowcount 为 0 代表 frozen baseline 已失效，标准 root effects 必须整体 rollback；不能 last-write-wins。

## Standard Fetch Facts

只有默认 `fetch-url` hook 对 selected frontier URL 发出的 canonical GET 自动形成 standard fetch fact。POST、其他 URL、
`ctx.http` 的自定义调用、browser、自建 client 和后续解析/业务异常都不会冒充该 observation。

### 成功 response

response 只在 completed/skipped root transaction 明确 COMMIT 时提交：

```text
last_fetch_attempted_at = settlement_second
last_fetch_success_at   = settlement_second
last_http_status        = response.status_code
last_fetch_error_kind   = NULL
```

HTTP 4xx/5xx 仍是成功取得的 response，因此保存 status 并清 transport error；这不等于页面处理 completed 或 capture 已保存。

### 默认 GET 失败

默认 hook 在网络调用抛异常时只暂存失败并继续抛出。错误映射到稳定 `GetUrlErrorKind`，例如 connection/proxy/protocol error 为
`network_error`，connect/read/pool timeout 为 `timeout`。

root rollback 后，短事务写：

```text
last_fetch_attempted_at = observed_at
last_fetch_success_at   = previous value
last_http_status        = NULL
last_fetch_error_kind   = normalized error
```

四个旧 fetch 字段全部通过 `IS NOT DISTINCT FROM` 做 baseline CAS：

- package 异常时，processing failure 与 fetch failure 在同一短事务原子提交；
- package 捕获失败并返回 completed/skipped 时，fetch failure 与 terminal processing 在 root transaction 同时提交；
- package 捕获失败并返回 deferred 时，root rollback 后只提交 fetch failure，processing 保持不变；
- stale fetch baseline 使整个对应 transaction 回滚，不能覆盖并发新 observation；
- COMMIT outcome unknown 时不能按异常重放或宣称 rollback。与 processing failure 同事务时由 processing readback分类；fetch-only
  deferred failure没有通用自动重试 key，保持 outcome 不确定并由后续真实 observation覆盖。

这些字段是 cooperative standard-hook observation，不是不可伪造 transport audit。package 可绕过 helper或直接改表。

## ID Frontier、Adaptive Gate 与 Recovery

一个数据库只允许一个 active coordinator；`frontier-loop`、`periodic-run` 和 `run-topic` 竞争同一 PostgreSQL session advisory
leadership lock。API runtime 不取得该锁，也没有 HTTP `run-next`。

每个 sweep：

1. 读取持久 `cursor/start/fixed_tail/threshold_round/urgency_policy_version`；
2. 新轮或不支持的 policy version 才把当前可见最大 URL ID 冻结为新 `fixed_tail`；同版本重启复用旧 round facts；
3. 按 `get_urls.id ASC` 分批扫描 hard-eligible URL；active 模式用 deterministic urgency 做软门，disabled fallback 全选；
4. queue、scan position、in-flight、defer-not-before、ordinary counters、fast ticket/frame 和完成前缀都留在 coordinator 内存；
5. 只有连续已结算/排除前缀才能以全部 round facts 做低频 cursor CAS；
6. scan 到 tail、ordinary queue/in-flight 与 fast live state 清空且 cursor flush 后，原子写下一轮全部 round facts。

score 不改变 ID 排序。系统有 bounded、process-local、lossable fast lane，但没有 persistent priority、generation、claim、sample
ledger、admission audit ledger 或 durable round completion row。当前 disabled policy 使用 threshold 0 的 pure-ID high-recall
fallback；`active`/`expansion_active` 才让 urgency threshold 产生软跳过。

COMMIT/crash readback：

- `last_processing_attempted_at >= selected_sweep_started_at`：本 sweep 已结算；
- suppression 新变为非空或 URL 已不再 hard eligible：本 sweep 排除；
- baseline 未变：可重派同一 selection；
- baseline 改变但 attempted 仍早于本 sweep且 URL eligible：刷新 baseline 后重派；
-数据库不可读或结果仍无法分类：阻塞该 URL 和 cursor prefix，继续查询。

crash 允许有界重复；cursor 绝不能越过真正 pending item。deferred not-before 可在 coordinator crash 后丢失并提前重试，这是已
接受语义。sequence cache gap 和迟交低 ID 由下一 sweep 从 0 重扫获得最终可见性，不声称严格 generation 分代。

## Cross-Apex URL Admission

`ctx.urls.submit/submit_many` 在来源 worker/root transaction 中：

1. canonicalize，batch 内 first-item-wins 去重；
2. 解析 target URL/apex；
3. 已存在 apex 读取 current binding，未知 apex 暂用 Package 0 + `apex_domain_id=None`；
4. operation-local pin target package binding与source revision；
5. 执行 target `route(target_ctx, url).can_admit_url(url)`；
6. exact `True` 才创建/读取 apex、full-domain、URL 和 state；exact `False` 返回 rejected；
7. 按输入顺序返回 inserted/existing/rejected/duplicate。

已有 URL 也执行 target admission，但 reject 不删除或 suppress 历史 row。未知 apex 的 Package 0 decision 完成后，如果并发事务
先创建并绑定 custom package，本次保留已经作出的 decision，只重读实际 apex ID；后续调用看到新 binding。

标准 helper 不持跨 transaction apex/package lock。唯一约束、稳定写入顺序和 `INSERT ... ON CONFLICT` 负责并发创建。
package direct SQL 可以绕过，这是信任合同而不是网络/数据库强制策略。

## Complete HTML Discovery 与 Learning RPC

默认 HTML discovery 把一页的 bounded `HtmlLinkReference(url, FeatureVector)` 一次性交给
`ctx.urls.submit_discovered_html(...)`。host 在 operation graph 构造时把同一只读 learning owner 绑定给 `ctx.learning` 与 URL
helper；package 无法为某次调用传入或替换 policy/model owner。一次 call 的顺序固定为：canonical first-item-wins 去重、target package admission、bulk history/read、batch
prediction、normal admission、至多一个 fast override、统一 `_persist`。资产引用不进入该 selector，而由独立 deterministic
asset scorer 后走普通 submit。

mode 逐级开放：

- `disabled`：target-admitted high-recall baseline；不请求 prediction、不改变 learning admission、不产生 private sidecar；
- `shadow`：读取 prediction 并可形成新 URL operational projection，但不改变 admission、不训练、不产生 fast sidecar；
- `training`：在 baseline admission 上开放 known-COMMIT update 与 bounded fast feedback；
- `admission`：再开放 probabilistic normal admission 与 selected fast override；
- `active`：再开放 ordinary urgency gate；
- `expansion_active`：总价值才纳入 one-hop expansion head。

selector 对整批只做一次 uniform-vs-history 分支；history 分支只从
`EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 的最高非空类等概率选一项。只要 lane capacity reservation 成功，一次 call
最多选择一个；fully trusted package 多次调用时平台不建立 operation-global one-per-page 强制状态机。fast-selected 低分 URL
与 normal-admitted URL 共用同一个 persist/identity/target-admission transaction，不存在第二套 insertion path。

`ctx.learning` 只有 `predict_page`、bounded `predict_links_batch` 和 `status_lineage`。strict framed RPC 限制总 request 数、batch
items、FeatureVector、frame bytes 并共享 operation deadline；proxy/handler/codec 失败稳定降级为 unavailable，不把 package
operation 改判失败。update、checkpoint、lane mutation 和 reset 始终留在 coordinator parent。

worker 的 feedback、page observation 与 complete-child summary 是 host-private、strict、有界的一次性 receipt，不进入 public
`ProcessUrlResult`。只有明确 root COMMIT 后 parent 才可消费；deferred/rollback/COMMIT-unknown 不发布训练事实。lane ticket、
capacity lease、parent frame 和 receipt 都不持久化，不能被 UI/status 冒充 durable audit。

## Default Handler 与 Hooks

`DefaultSiteScript` 只是可选 ergonomics layer。每个实例持有独立 `HookChain`；首次执行冻结，之后不允许修改。规范默认顺序：

```text
build-request
fetch-url
response-postprocess
decode-parse
page-value
discover-links
archive-response
```

`page-value` 只对 substantive non-challenge 2xx HTML 形成 bounded page X；page prediction 可作为带 trust 的 private soft observation，
只有 human/LLM authoritative observation 才写入公开 `page_reward`。disabled mode 返回 unavailable prediction且不产生训练 sidecar。

hook 返回 exact `UrlProcessState` 继续，或返回 `ProcessUrlResult.skipped/deferred` 短路；hook 返回 completed、`None` 或其他对象
是 contract error。整个 chain 正常耗尽时父类返回 completed。

`UrlProcessState.request` 与 `.url` 只读。替换 response 必须调用 `replace_response()`，同步失效旧 decoded text/document。
fetch request 可以改到其他 URL 或 POST，但这不会改变 operation identity，也不会形成 selected-URL standard fetch fact。

## Direct Context

标准 process/lifecycle/periodic/action context 可提供：

```text
ctx.db
ctx.http
ctx.browser
ctx.archive
ctx.urls
ctx.learning
ctx.periodic
ctx.packages
ctx.store_artifact
ctx.scratch
ctx.resources
ctx.url_blacklist
```

direct browser adapter属于单个operation：第一次`fetch`才启动Playwright/Chromium，后续fetch复用browser但各自创建并关闭独立
context/page，operation cleanup关闭browser与driver；启动中途失败也执行partial cleanup。HTTP request的header/cookie状态同样不写入
跨request共享状态。

Lifecycle context没有`ctx.frontend.register/unregister`；registration只来自source根的`frontend.json`。`ctx.scratch` 是单 operation 临时目录；`ctx.resources`
是按 package identity 隔离、跨 ordinary operation/release revision 持久的可写目录，位于不可变 package source 之外，文件副作用不受
数据库 rollback 保护。validation 改用随 operation cleanup 的 scratch resource root；它不会借由 read-only candidate checkout 写入持久
state。candidate `resources/` 若存在，只包含随 source 发布的静态资产，必须以 package-local `.gitignore` 忽略生成/可变文件，并只显式
保留要发布的静态内容。package 自行负责资源格式、原子写、durability、migration 和 recovery；永久删除在 fenced package deletion 时
清理持久 state，fenced failed-create cleanup 仅在已证明 package 不会存续时可清理。render context可读取同一 package resources。其余 shape 都是防误用 convention，package 可通过内部 import、DSN 或直接 SQL 绕过。

`ctx.urls.update_scores` 使用 `score_version` exact CAS；成功精确赋值并 checked increment，stale version 抛
`UrlScoreConflict`，版本耗尽或非法访问抛 `UrlStateAccessError`。submit existing URL 不用候选默认 score覆盖历史值。

public `page_reward` 本身不是不可伪造训练 authority。默认 host path 只从内容有效性、append-only human/LLM label authority 或
带显式 trust 的 page prediction 构造 private `PageRewardObservation`；parent update 使用该 observation，而不信任 package
可任意构造的 scalar。learning failure 发生在 root settlement 之后时只降级 learning，不能回滚成功 operation。

## Archive、Capture 与 Render

普通 fetch 不自动创建 capture或 Artifact。只有显式 `ctx.archive.capture/store_response/store_response_if_changed` 或
`ctx.store_artifact` 保存内容。

`store_response` 保存 package postprocess 后选定的 `FetchedResponse` 表示，不再次联网。Capture 持久化 URL/request identity、
archive-normalized body、Content-Type、status和 final URL override；headers/cookies 只在当前 operation内使用。fully trusted package
可以手工构造 response，因此平台不声称 host-verified provenance。

`store_response_if_changed` 在 URL/request identity 行锁内查找最新完整 Capture。规范化 request/response content key、response
Content-Type、status 和 final URL 全同则返回旧 ref 和 `created=False`，不会创建新的 Capture 或 capture time；否则创建一个新
Capture 并返回 `created=True`。它解决 byte-identical 版本去重，不替 package 判断哪些网站字段是语义内容。脚本应先形成稳定
源原生投影，剔除 transport、观测时间和无价值易变计数，再调用条件写入。URL fetch/processing attempt summary仍可原位更新，
不构成逐实体版本历史。

所有跨层 capture identity 使用：

```python
CaptureRef(kind="get" | "post", id=int)
```

GET/POST 是不同 namespace；browser-facing JSON 同时携带 kind，并把 ID 编码为 canonical nonnegative decimal string。
GET URL state 不持久化 latest-capture pointer；需要“当前最新完整 GET Capture”时，在锁住对应
`get_url_states` 行后通过 `(url_id, id)` 索引读取 `MAX(get_captures.id)`，公开边界再转为 typed GET ref。

Web 在启动 render worker 前验证 canonical requested URL、capture kind+ID和完整 graph binding。handler返回 exact
`RenderResult(body, media_type, status_code)`。default render读取 archive-normalized body、使用 HTTP-ready Content-Type并固定
返回 200；capture status/final URL由独立 platform replay解释。

platform replay使用 `REPLAY_ORIGIN`；package capture render使用不同的 `PACKAGE_RENDER_ORIGIN`。两者都不挂载 operator API，
未命中不回源，并由 Web设置 CSP、`nosniff`、referrer与 cache policy。

## Periodic Contract 与 Recovery

`crawl_plans` owner是 package，逻辑 identity：

```text
(site_ai_package_id, apex_domain_id-or-NULL, task_name)
```

apex只是可选 context，不决定 code owner；apex rebind不转移或删除 plan。package inactive/updating时 plan保留但不 dispatch。

`ctx.periodic.register/unregister/enable/disable` 在 operation-local overlay中折叠。task通过 `periodic.TASKS[name]` 加载，签名为
`def task(ctx) -> None`，不经过 router。

selection冻结 plan ID、version、enabled/due、package/task/interval/apex和随机 settlement token：

- normal return：task effects、所有 staged mutation、current plan schedule/version/token在 root transaction提交；
- task异常：root rollback后，独立短事务按 selection version写 failure、next run、version+1和 token；其他 staged mutation不重放；
- COMMIT unknown：token命中表示本次已提交；row未变可重派；row删除或 version改变且 token不同表示旧 selection失效；数据库
  不可读则保留 reservation并继续查询。

没有 per-plan lease。外部 effect可能重复，task必须可重入。

## Frontend Contract

exact commit/deployment source根可选strict`frontend.json`：object必须恰好包含string `name`与安全的相对`static_root`，
duplicate/unknown/missing key均拒绝；文件缺失表示不注册frontend。因此一个package最多有一个frontend registration。浏览器文件必须
在Authoring阶段生成并进入candidate commit/review；请求期只读取immutable revision directory，activation不运行非确定性build。

registration由immutable source纯解析，不经`prepare`，也不增加`llm_jobs`列。非零package以
`current_commit_oid + frozen registration identity`推导URL-safe revision；Package 0使用主应用deployment revision+registration。
持久化immutable manifest或no-frontend tombstone；不保存aggregate materialized tree digest。mutable retention另表记录superseded grace。

current URL只做combined resolver，并307到：

```text
/frontend/{name}/_rev/{revision}/...
```

revision URL只读取exact immutable revision directory中的目标文件；顶层`_rev`/`_action`为保留路径。traversal或revision/registration
不匹配fail closed，不做request-time整树扫描或tree digest复验。superseded static在retention内可读，过期或撤销返回410。

Action只接受严格 JSON：

```text
POST /frontend/{name}/_rev/{revision}/_action
```

Web从 path/manifest绑定 identity，worker在调用 code前重复 currentness resolver。stale但仍 retained返回409，gone返回410，
updating/不自洽返回503。通过 currentness admission后可按 pinned source完成；并发 activation不切换到新 code。

frontend action COMMIT acknowledgment unknown返回 indeterminate，HTTP/supervisor不得自动重试。需要 exactly-once的业务必须自行
设计 idempotency key和 durable result。

package-owned static/action frontend目前与 operator console同处 `APP_ORIGIN`，因此拥有同源 cookie/localStorage/API权限；部署
必须使用可信网络或外部认证，并为 action提供 Origin、strict JSON和 CSRF防护。

## Validation

validation envelope pin exact candidate Git commit。宿主从该commit导出普通目录，一个worker/root transaction固定执行：

```text
prepare
→ candidate frontend validation
→ trial
→ ROLLBACK
```

只有两个lifecycle函数正常返回且rollback明确成功，validation才成功。candidate commit OID变化使旧结果失效。worker/result丢失时
从`prepare`对同一exact commit重跑，不从`trial`续跑。HTTP、文件、subprocess、sequence、Authoring直接SQL和额外connection effect
可能重复或已经永久提交。静态/dynamic validation只证明当前commit在当前环境中的contract和一次运行结果，不是安全审核，也不证明
Authoring之前的数据库写入可回滚。

## Activation Recovery Matrix（DB-authoritative）

Accept冻结：

```text
job_id
claim_epoch
package_id
candidate_commit_oid
expected_current_commit_oid
expected DB current package binding
registration identity纯解析自candidate commit根的frontend.json（缺失为none）
```

package在activation前进入updating；新process/render/periodic/current static/action admission停止，但已pin predecessor/source/manifest
的operation可完成。`prepare`必须与在途predecessor online-compatible；破坏性migration只走离线全局barrier。

宿主在DB transaction前完成可重复的外部准备：

1. 确认candidate commit存在；
2. 创建或确认immutable package revision ref，使commit保持reachable；
3. 创建或确认`runtime/releases/<package_id>/<commit_oid>`导出；
4. 从该export纯解析strict`frontend.json`，并创建或确认对应frontend revision bytes。

这些步骤失败时不运行正式prepare；成功后留下的未引用ref/cache只是垃圾。正式activation root transaction读取并锁定package/job/apex
事实，运行frozen commit的`prepare`，然后一次提交prepare effects、periodic registration、已冻结frontend facts与manifest/tombstone/retention、
`site_ai_packages.current_commit_oid`和package/apex/job CAS。

COMMIT ACK unknown时只重读数据库：

| DB current/job facts | 动作 |
|---|---|
| current仍是expected predecessor，job仍publishing/updating且同一claim/candidate | 前一transaction未提交或未知但无durable target事实；确认旧backend结束后可对同一commit从`prepare`重试 |
| current是target，package active，pending/waiting已结算，job已terminal/删除 | activation已提交；禁止重跑`prepare`，只做幂等ref/cache清理 |
| current/job/apex出现其他组合或claim/candidate不匹配 | fail closed，报告indeterminate，停止自动推进 |

no-op source activation允许`candidate_commit_oid == expected_current_commit_oid`；此时仍只依赖DB job/apex/package事实分类，不从Git或
cache存在性猜测COMMIT结果。不存在accepted ref/runtime pointer三方recovery matrix。

## Delete Boundary

删除非零package是可恢复DB saga：

1. 建target fence并置inactive/updating，停止新writer/binding/admission；
2. 取消仅pending引用，给current引用选择active replacement（默认0）；
3. 写replacement pending/waiting并等待drain阶段；
4. 最终transaction原子切current、清pending/waiting、删除package-owned plan/frontend reachability、job和package row；
5. COMMIT后删除该package不再需要的job refs、immutable revision reachability refs和可重建runtime/frontend cache；Git object由maintenance
   在失去引用后回收。

删除不自动drop、迁移或猜测package业务表。delete COMMIT前已pin source/target/static或通过action admission的operation可结束；
terminal owner/job CAS失效时其标准root transaction必须rollback。强撤销只能显式stop-new + 全节点drain/terminate。

## Readiness 与证据

execution、learning、governance、authoring四个 API runtime slot独立报告。authoring unavailable不拖垮 DB-current/Package 0 execution；
API learning slot 当前报告 disabled，coordinator-only singleton 不被 API lifecycle 或 status endpoint穿透查询。版本化 policy
当前也为 disabled；未来切换模式必须遵守 F0/Gate A–E，而不是仅修改状态文案。

高频readiness只检查数据库revision/bootstrap、URL/frontier基本一致性、Package 0/current commit可用性与runtime slot，不执行
storage/proxy probe或schema/index/constraint/owner/sequence全量扫描。完整catalog和storage inventory只在显式deep audit或
productization gate中采样一次并复用。

`/api/topic-review/status` 只读取 policy、committed family manifests 与数据库 `SweepState`。RPC latency、fast-lane live size、
未 checkpoint update 和 coordinator local counters 不进入该 API；没有 durable receipt 的 feedback count 必须显示 unavailable。

当前合同不能由文档自证。至少需要：

- fresh PostgreSQL migration/bootstrap/schema drift和角色权限；
- URL processing/fetch baseline CAS、COMMIT unknown和 concurrent worker；
- coordinator leadership、cursor flush/rollover和乱序完成；
- policy-driven model composition、bounded RPC、known-COMMIT feedback、fast lane全 terminal release和adaptive threshold recovery；
- periodic version/token recovery；
- candidate commit/ref/DB CAS、DB-authoritative activation COMMIT unknown和export重建；
- frontend revision、409/410/503、Origin/CSRF和 browser flow；
- worker partial frame、timeout、reap和 root connection cleanup；
-真实 provider/LLM、candidate review/activation和 current revision execution。

主线二还必须取得真实 train/validation/frozen-test 数据、预冻结门槛、F0、sealed replay 与 Gate A–E dossier；聚焦机制测试
不能替代效果、吞吐、校准或成本证据。

测试因数据库、browser、provider或 live network未配置而 skip，只能记录为未取得证据，不能写成通过。日期性命令结果统一放在
历史/执行记录，不在本文维护滚动测试总数。
