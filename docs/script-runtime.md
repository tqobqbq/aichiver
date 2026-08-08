# Site-AI Package Runtime

Site-AI 不再运行 `ScriptBase` 子类、编号 crawler 或 `route_url` dispatcher。一个 package 只有三个
固定同步入口；所有站点特化逻辑由 package 自己在这些入口后组织。

## 固定入口

```python
# router.py
def run(ctx, request):
    ...

# lifecycle.py
LIMITS = {
    "validation": {...},
    "runtime": {...},
}

def prepare(ctx) -> None:
    ...

def trial(ctx) -> None:
    ...
```

- 参数名、数量和同步签名固定；协程函数不接受。
- 静态检查只 parse/compile/检查 AST 和 tree，不 import candidate。
- `trial` 可以为空，也不要求调用 `router.run`、联网或断言。
- 除 `router.py`、`lifecycle.py` 外，文件名、目录和内部 API 完全由 package 决定。
- 不存在 manifest、编号 crawler、codec 配对、append-only 文件或逐文件审核状态。

`crawl_plans.entrypoint` 和请求 action 都只是 `request` 中的逻辑数据。平台不根据它们选择 Python 文件
或函数；`router.run` 自己分派。

## `request` 与返回值

平台把已验证的 apex、URL、HTTP method、logical entrypoint 和调用来源等有限信息放入 JSON object
`request`。package 不应从目录名或全局变量推断 apex identity。

`router.run` 可以返回：

- `None`；
- 有效 JSON value；
- `bytes`。

返回值在 `result_bytes` 内完成序列化校验后才可提交 transaction。平台不自动把它保存为 capture、
Artifact、record、job payload 或 provenance。日志和异常也受各自 effective limits，不能作为内容存储
旁路。

## `ctx`

package 只能得到平台为当前 invocation 暴露的窄接口；不能得到 SQLAlchemy `Session`、engine、DSN、
宿主 path 或可继承数据库 fd。

核心能力是：

```python
ctx.db.execute(sql, params)
ctx.db.scalar(sql, params)
ctx.db.scalars(sql, params)

ctx.http.get(url, ...)
ctx.http.post(url, ...)
ctx.browser.fetch(url, ...)

ctx.submit_url(url)
ctx.store_artifact(data, content_type=None)
ctx.archive_capture(url, method="GET", body=None, content_type=None, headers=None)
ctx.scratch
```

具体 helper 只有在 platform context factory 已接入并通过同一 invocation ingress/settlement 边界时才算
可用；生产 readiness 必须验证这一点。无法证明 helper 已封闭和未结算 RPC 已清空时，事务不能提交。

### 数据库

`ctx.db` 的 SQL 可以读写、创建、修改或删除任意项目表，不按 package 来源隔离。所有语句绑定到平台
代持的当前 transaction。接口没有 commit/rollback/savepoint/connection 方法；broker 也拒绝：

- transaction 和 session control；
- role、database、tablespace、cluster 和 `ALTER SYSTEM` 管理；
- server file/program 与其他越出 transaction 边界的命令；
- PostgreSQL 不能在 transaction 内运行的操作。

参数和结果经有界 RPC 传输。spawned broker process 为每个 invocation 新建并独占一条 physical data
connection；settlement 后无论成功或失败都关闭，并确认对应 PostgreSQL backend 已消失，不归还连接池。

### 网络

`ctx.http` 和 `ctx.browser` 是平台 helper。它们的 fetch 本身默认只返回内存 response，不建立 URL、
capture 或 Artifact。helper 会使用平台 transport 安全检查和 apex rate limit。

package 也可以自建 requests/httpx client、raw socket 或子进程，并可在 `prepare`、`trial`、`run` 中联网。
这些请求不会自动消费 helper 的 per-request/apex policy；平台只能用 invocation 总 wall/memory/PID 等
边界约束。若 package 需要共享平台限速，应主动使用平台 helper。

### 显式 durable effects

- `submit_url`：写一个 GET frontier identity/discovery fact，不保存当前 response；
- `store_artifact`：保存传入 bytes，不创建 capture 或 record；
- `archive_capture`：明确进入 replayable GET/POST archive graph；
- `ctx.db`：执行明确 SQL。

普通 fetch 和 `router.run` 返回都不夹带这些副作用。

## Validation

每个候选 digest 只由平台执行一遍：

```text
exclusive global execution gate
→ revalidate job/digest/claim
→ BEGIN
→ import fixed candidate snapshot
→ prepare(ctx)
→ trial(ctx)
→ close ctx/helper/broker ingress
→ terminate and drain the whole invocation
→ prove no pending RPC/process
→ ROLLBACK
```

`prepare` 和 `trial` 共享 transaction 与 scratch，因此 trial 能看见 prepare 的事务内变化。成功也始终
rollback。网络、外部数据库、对象存储和 PostgreSQL sequence 效果不随 rollback 撤销，hook 必须按
可能重试设计。

数据库不可达时不运行 hook。人工审核发生在 rollback 和 gate release 之后，不占用数据库 transaction。

## 正式激活

人工接受冻结的 digest 后，publisher 先建立 accepted Git/source 和 immutable release；Git/ref/export 失败
时不进入数据库阶段。正式数据库阶段只调用 `prepare`，不再调用 `trial`：

```text
exclusive global + package gates
→ BEGIN
→ prepare(ctx)
→ close ingress and drain invocation
→ package/binding/job CAS
→ COMMIT
```

COMMIT 前失败会 rollback并保留 updating/pending/waiting recovery state。COMMIT 回包不确定时不得随后
声称 rollback；reconciler 必须重读 durable state判定。

## 正常 `router.run`

route admission 先取得 global shared lease，再可靠读取 apex current/waiting 与 package status/snapshot，
然后取得 package shared lease并重读。只有 active、非 waiting、snapshot 有效才运行。

每次 invocation 有独立 transaction、scratch、effective runtime limits 和 immutable snapshot。正常返回、
结果校验、ingress 关闭、进程/RPC 清空都成功后才 COMMIT；此前任何异常/超时/越界都 rollback。COMMIT
不确定返回 indeterminate，停止后续 DB-dependent 结算。

Scheduler 的 waiting/updating 取消推进本轮 cursor，但不记录 attempt/result；global maintenance 或数据库
状态不确定不取项、不运行、不推进。同步 API/render 取消只返回取消结果，没有可推进的 scheduler cursor。

## Effective limits

validation/runtime 各有可由前端修改的全局默认；package `LIMITS` 可以逐项覆盖。最终值必须有限、为正，
未知 key fail closed；没有隐藏全局硬上限。

当前契约键为：

- `wall_seconds`
- `memory_bytes`
- `pids`
- `scratch_bytes`
- `result_bytes`
- `log_bytes`
- `rpc_bytes`

frame 准入时冻结 effective limits，运行中设置变化不影响已有 frame。

## Production boundary 说明

目标 Linux supervisor 需要 delegated cgroup v2、bubblewrap、与平台不同的 UID/GID、只读 package mount、
独立 scratch 和干净 environment/fd。无法建立或验证任一边界时必须 fail closed。本文不把存在相关代码
等同于部署环境已经具备 production isolation；以 readiness 和真实 integration test 结果为准。
