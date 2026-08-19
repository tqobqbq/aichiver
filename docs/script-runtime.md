# Site-AI Trusted Package Runtime

本文描述 package Python 的唯一运行契约。package 是 fully trusted 应用代码；worker process 只是一次
operation 的状态清理和结算边界，不是权限隔离设施。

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

# frontend.py
def handle(ctx, request: FrontendActionRequest) -> FrontendActionResult:
    ...
```

periodic task 和 frontend action 不经过 router。不存在 package manifest、limits declaration、编号 crawler 或隐式文件扫描。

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
ctx.archive.capture(...)
ctx.archive.read(url=..., capture=CaptureRef(...))
ctx.urls.submit(...)
ctx.urls.submit_many(...)
ctx.urls.get_states(...)
ctx.urls.update_scores(...)
ctx.urls.suppress(...)
ctx.urls.unsuppress(...)
ctx.periodic.register(...)
ctx.packages.route_for_url(...)
ctx.store_artifact(...)
ctx.scratch
```

`ctx.db` 绑定 runner 的 root transaction，故意不提供 commit/rollback/close convenience；这不是权限限制。
package 可以读取 DSN 并绕过所有 adapter。direct helper 的 policy、canonicalization 和 CAS 只保护通过 helper 的标准路径。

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
与 current package snapshot，然后构造不可变：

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

- `ProcessUrlResult.completed()`：package effects 与 attempted/success CAS 一起 COMMIT；
- `ProcessUrlResult.skipped(reason_code)`：effects 与 attempted/skip CAS 一起 COMMIT；
- `ProcessUrlResult.deferred(reason_code, retry_after_seconds=...)`：root transaction ROLLBACK，不写 processing fact；
- exception：root rollback 后，用独立短事务对原 baseline 写 failure CAS。

`None` 不是成功。当前 URL 的 standard suppression 先写 operation-local overlay，最后与 processing facts 一次 CAS；其他 URL
立即在当前 transaction 更新。COMMIT acknowledgment 不确定时只依据 processing/suppression durable facts重读。

## Discovery 与 Target Admission

默认 discovery 从 postprocessed `FetchedResponse.final_url` 和有效 `<base>` 解析链接。`ctx.urls.submit_many` 先 canonicalize、
按首个输入去重，再冻结 batch 中每个 target apex/package binding。每个候选都在当前 worker 内执行：

```text
target package registry resolution
→ target.router.route(target_ctx, canonical_url)
→ target_handler.can_admit_url(canonical_url)
```

只有返回值的 exact type 是 `bool` 且值为 `True` 才能写 frontier。未知 apex 先用 Package 0 做 admission；明确允许后才创建
apex/domain/URL rows。现有 URL 也必须重新经过目标 package admission。batch 按稳定 identity 写入，再恢复输入顺序返回
`UrlSubmissionResult`。

## Archive 与 Render

`FetchedResponse` 是普通 direct object，不提供不可伪造 provenance。`ctx.archive.store_response(response)` 返回
`CaptureRef(kind, id)`。GET 与 POST namespace 不能从裸整数推断。

Web 层先验证 requested URL、capture kind+ID 和完整 graph 绑定，再启动 worker：

```text
router.route(render_ctx, canonical_url)
→ handler.render(render_ctx, canonical_url, capture_ref)
→ exact RenderResult
```

`RenderResult` 携带 bytes、HTTP-ready media type 和 non-redirect final status。标准 render transaction rollback-only，
`RenderContext` 只公开读取便利接口；这只是 API convention，fully trusted code 可以绕过。

## Lifecycle

Validation pin sealed candidate，在同一 worker/root transaction 内执行：

```text
lifecycle.prepare(ctx)
→ lifecycle.trial(ctx)
→ validate exact None returns
→ ROLLBACK
```

Activation pin frozen reviewed source，只调用 `prepare`。prepare effects、frontend registration/manifest settlement 与
package/apex/job activation CAS 同一 COMMIT。HTTP、文件、subprocess、sequence 和额外 connection 的 effects 不随 root
rollback 撤销；hook 必须容忍重派和至少一次外部效果。

## Periodic 与 Frontend Action

Periodic selection 直接用 `crawl_plans.site_ai_package_id` pin package snapshot，并加载 `periodic.TASKS[task_name]`。
task 是 `def task(ctx) -> None`。root effects 与 `schedule_version`/settlement-token CAS 同一 COMMIT；异常先 rollback，
再用独立 failure CAS 安排下一次。apex 只是可选 context，不决定 code owner。

task 内的 `ctx.periodic` mutation 只更新 operation-local overlay，并提供 read-your-writes；正常返回后才在短事务锁下按
plan ID 顺序 CAS。任何冲突都会回滚整个 root transaction，不会留下部分 plan 变更。

Frontend action 从 revision-addressed manifest pin exact package source，然后调用 `frontend.handle`。只允许 typed JSON
request/result；action effects 只有在 root COMMIT 明确成功后才返回。COMMIT outcome unknown 返回 indeterminate，平台不自动
重试。静态 frontend 文件由 Web 层从 immutable materialized release 读取，不执行 Python。

## 平台限制的含义

平台可以为避免失控 operation 设置 result/frame 大小、普通 deadline 和已知进程清理策略。这些是服务可用性措施，不是
package 权限、provenance 或 hostile-code 安全声明。不存在 package supplied `LIMITS`；设置变化由应用配置所有，不能让
package 声称获得或失去某种 capability。
