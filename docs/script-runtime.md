# Site-AI Trusted Package Runtime

本文描述 package Python 的唯一运行契约。package 是 fully trusted 应用代码；worker process 只是一次
operation 的状态清理和结算边界，不是权限隔离设施。operation-specific durable recovery 细节见
`site-ai-package-runtime-contract.md`。

## 固定入口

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

三个入口都是同步函数。`route` 必须返回一个 handler；`prepare` 和 `trial` 必须返回 exact `None`。
handler 必须实现：

```python
def can_admit_url(self, url: str) -> bool: ...
def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult: ...
def render(self, ctx, url: str, capture: CaptureRef) -> RenderResult: ...
```

平台不固定 handler 基类。`DefaultSiteScript` 只是包含默认 admission、hook pipeline 和 render pipeline 的便利实现。
package 可以替换一个 hook、整条 pipeline 或整个 handler。

可选入口：

```python
# periodic.py
TASKS = {"refresh": refresh}

# frontend.json (optional strict source descriptor)
{"name":"example","static_root":"frontend/dist"}

# frontend.py
def handle(ctx, request: FrontendActionRequest) -> FrontendActionResult:
    ...
```

periodic task和frontend action不经过router。不存在通用package manifest、limits declaration、编号crawler或隐式文件扫描；
`frontend.json`是唯一可选source descriptor，缺失即不注册frontend。

## Direct Context

worker 取得应用 DSN 和普通运行环境。它可以直接 import 内部代码、使用 driver/client、访问网络和文件、创建额外
connection、线程与 subprocess。标准 context 只是易用 API：

```python
ctx.db.execute(...)
ctx.db.scalar(...)
ctx.db.scalars(...)
ctx.http.get(...)
ctx.http.post(...)
ctx.browser.fetch(...)
ctx.archive.store_response(...)
ctx.archive.store_response_if_changed(...)
ctx.archive.capture(...)
ctx.archive.read(url=..., capture=CaptureRef(...))
ctx.urls.submit(...)
ctx.urls.submit_many(...)
ctx.urls.submit_discovered_html(...)
ctx.urls.get_states(...)
ctx.urls.update_scores(...)
ctx.urls.suppress(...)
ctx.urls.unsuppress(...)
ctx.learning.predict_page(...)
ctx.learning.predict_links_batch(...)
ctx.learning.status_lineage()
ctx.periodic.register(...)
ctx.packages.route_for_url(...)
ctx.store_artifact(...)
ctx.scratch
ctx.resources
```

`ctx.db` 绑定 runner 的 root transaction，故意不提供 commit/rollback/close convenience；这不是权限限制。
package 可以读取 DSN 并绕过所有 adapter。direct helper 的 policy、canonicalization 和 CAS 只保护通过 helper 的标准路径。

`ctx.scratch` 是单 operation 临时目录。`ctx.resources` 是按 package identity 隔离的持久可写状态目录，位于 immutable source
之外；validation 使用随 operation cleanup 的临时 resource 目录。candidate `resources/` 可以含随 source 发布的静态资产，但不能当作
运行期可写挂载。package-local `.gitignore` 必须忽略 runtime-generated/mutable `resources/` 文件，只显式保留要发布的静态资产。
文件状态不参与 root transaction rollback；package 自行负责格式、原子写、durability、migration 和 recovery；fenced package deletion
才会清理持久资源，fenced failed-create cleanup 仅在已证明 package 不会存续时例外。

`ctx.learning` 是 operation-local、只读、有 frame/request/batch/deadline 上限的 worker RPC proxy。它没有 update、checkpoint、
lane 或 model reset surface；transport/policy/model 不可用时返回显式 unavailable prediction/status，并且不能使已经成功的 package
operation 失败。只有持有 coordinator leadership 的父进程可以拥有 mutable model state。

## Disposable Worker

`TrustedPackageWorker` 对六类 operation 使用同一个 launcher：

- `activation_prepare`
- `validation`
- `process_url`
- `render`
- `periodic`
- `frontend_action`

每个 worker 只处理一个 frozen envelope，产生一个有界最终 result 后退出。supervisor 在 result 交付和 slot 释放前关闭
root connection、等待 worker 退出并 reap 已知 process group。若 worker 失联、提前退出、输出无效或无法 reap，调用方按
对应 operation 的 recovery 规则处理。

这一生命周期用于阻止普通 module cache、globals 和后台线程自然流入下一次 operation。fully trusted code 仍能自行
访问秘密、另开连接、独立提交、修改文件或让进程逃离已知 tree；平台明确接受这一边界。

## URL Process

coordinator 只选择 URL identity 和 settlement baseline。worker 在 root transaction 内重读 URL、apex、processing facts
与 current package commit/export，然后构造不可变：

```python
ProcessUrlRequest(
    url=canonical_url,
    url_id=url_id,
    apex_domain_id=apex_id,
    apex_hostname=apex_hostname,
)
```

调用顺序固定为：

```text
router.route(ctx, request.url)
→ handler.process_url(ctx, request)
→ validate exact ProcessUrlResult
→ settle against the selected processing/suppression baseline
```

结果只有：

- `ProcessUrlResult.completed(page_reward=...)`：package effects 与 attempted/success CAS 一起 COMMIT；reward 可省略，提供时必须是
  finite `0..1`，并且只表示当前页面直接价值；
- `ProcessUrlResult.skipped(reason_code)`：effects 与 attempted/skip CAS 一起 COMMIT；
- `ProcessUrlResult.deferred(reason_code, retry_after_seconds=...)`：root transaction ROLLBACK，不写 processing fact；
- exception：root rollback 后，用独立短事务对原 baseline 写 failure CAS。

skipped/deferred 不得携带 reward；host insertion list、探索 aggregate 和自由 report 不进入 public result。`None` 不是成功。
当前 URL 的 standard suppression 先写 operation-local overlay，最后与 processing facts 一次 CAS；其他 URL
立即在当前 transaction 更新。COMMIT acknowledgment 不确定时只依据 processing/suppression durable facts重读。

默认 `fetch-url` hook 另冻结当前 URL 的四字段 standard-fetch baseline。selected canonical GET 成功时，attempted/success/status
随 completed/skipped root COMMIT；transport exception 在 root rollback 后通过独立短事务写 attempted/error、清 status并保留
历史 success。package 异常时 processing/fetch failure 同一短事务原子提交；caught failure 后 deferred 只写 fetch fact。
fetch facts 不参与 cursor recovery，其他 URL、POST、browser和自建client不自动观察。

## Discovery 与 Target Admission

默认 discovery 从 postprocessed `FetchedResponse.final_url` 和有效 `<base>` 解析链接。HTML references 应按整页一次交给
`ctx.urls.submit_discovered_html`；该 helper 完成 target admission、batch prediction、normal admission、至多一个 fast override
和统一 persist。当前 disabled policy 保持 target-admitted high-recall baseline，不调用模型或创建 ticket。assets 使用独立
deterministic scorer 后走普通提交。

低层 `ctx.urls.submit_many` 先 canonicalize、
按首个输入去重，再冻结 batch 中每个 target apex/package binding。每个候选都在当前 worker 内执行：

```text
target package registry resolution
→ target.router.route(target_ctx, canonical_url)
→ target_handler.can_admit_url(canonical_url)
```

只有返回值的 exact type 是 `bool` 且值为 `True` 才能写 frontier。未知 apex 先用 Package 0 做 admission；明确允许后才创建
apex/domain/URL rows。现有 URL 也必须重新经过目标 package admission。batch 按稳定 identity 写入，再恢复输入顺序返回
`UrlSubmissionResult`。

完整 helper 的 fast choice 只在当前 call 内唯一；fully trusted package 多次调用可产生多次 choice，平台不建立 operation-global
状态机。最终 private feedback/summary 有硬上限且只在 root known COMMIT 后交给 parent；rollback/deferred 不训练，score 与
`one_hop_score` projection 也不反向冒充 gold。

## Archive 与 Render

`FetchedResponse` 是普通 direct object，不提供不可伪造 provenance。`ctx.archive.store_response(response)` 无条件
创建 Capture，并返回 `CaptureRef(kind, id)`；GET 与 POST namespace 不能从裸整数推断。

`ctx.archive.store_response_if_changed(response)` 返回
`ArchiveStoreResult(capture, created)`。它在同一 URL/request identity 上锁定最新 Capture，并比较规范化后的 request/response
bytes、response content type、status 和 final URL；全部相同则复用原 `CaptureRef`，`created=False`，不新增 Capture、Artifact
引用或 capture time。发生任一变化时只创建一个新 Capture，`created=True`。Artifact bytes 本身仍按 content key 去重。
默认 `archive-response` hook 优先使用这一条件写入。

这一 helper 只判定最终 bytes 是否相同，不知道网站的语义。package 仍须先把 HTML/API envelope、易变计数和可重建字段
投影成确定性的源原生表示；否则一个无价值计数变化仍会被视为新版本。抓取尝试时间属于 URL 的可变 attempt summary；
archive-backed 语义版本时间由 Capture ID 表达，不在 JSON 中重复保存 `observed_at`。DB-only version 才保存一个 transition time。
它不比较 package 的其他持久状态；production validation 也不会重放相同输入或把 whole-package 零写当作 acceptance gate。

Web 层先验证 requested URL、capture kind+ID 和完整 graph 绑定，再启动 worker：

```text
router.route(render_ctx, canonical_url)
→ handler.render(render_ctx, canonical_url, capture_ref)
→ exact RenderResult
```

`RenderResult` 携带 bytes、HTTP-ready media type 和 non-redirect final status。标准 render transaction rollback-only，
`RenderContext` 只公开读取便利接口；这只是 API convention，fully trusted code 可以绕过。

## Lifecycle

Validation pin exact candidate commit export，在同一 worker/root transaction 内执行：

```text
lifecycle.prepare(ctx)
→ lifecycle.trial(ctx)
→ validate exact None returns
→ ROLLBACK
```

Activation先从frozen reviewed source根纯解析可选strict`frontend.json`并物化对应browser bytes，再只调用`prepare`。prepare
effects、已冻结frontend facts/manifest settlement与package/apex/job activation CAS同一COMMIT；lifecycle context没有
`ctx.frontend.register/unregister`。HTTP、文件、subprocess、sequence和额外connection的effects不随root rollback撤销；hook必须
容忍重派和至少一次外部效果。

## Periodic 与 Frontend Action

Periodic selection 直接用 `crawl_plans.site_ai_package_id` pin DB current commit/export，并加载 `periodic.TASKS[task_name]`。
task 是 `def task(ctx) -> None`。root effects 与 `schedule_version`/settlement-token CAS 同一 COMMIT；异常先 rollback，
再用独立 failure CAS 安排下一次。apex 只是可选 context，不决定 code owner。

task 内的 `ctx.periodic` mutation 只更新 operation-local overlay，并提供 read-your-writes；正常返回后才在短事务锁下按
plan ID 顺序 CAS。任何冲突都会回滚整个 root transaction，不会留下部分 plan 变更。

Frontend action 从 revision-addressed manifest pin exact package source，然后调用 `frontend.handle`。registration只来自该source
revision根的`frontend.json`；文件缺失即没有frontend。action只允许 typed JSON
request/result；action effects 只有在 root COMMIT 明确成功后才返回。COMMIT outcome unknown 返回 indeterminate，平台不自动
重试。静态 frontend 文件由 Web 层从 immutable materialized release 读取，不执行 Python。

## 平台限制的含义

平台可以为避免失控 operation 设置 result/frame 大小、普通 deadline 和已知进程清理策略。这些是服务可用性措施，不是
package 权限、provenance 或 hostile-code 安全声明。不存在 package supplied `LIMITS`；设置变化由应用配置所有，不能让
package 声称获得或失去某种 capability。
