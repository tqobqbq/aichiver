# Site-AI Package 编写指南

Site-AI 的作者单位是完整 package，不是单个 crawler script。平台只固定 `router.py` 和
`lifecycle.py`；crawler、codec、parser、template、fixture、SQL 和测试都只是可选内部实现。

## 最小 package

```text
my-package/
├── router.py
└── lifecycle.py
```

```python
# router.py
def run(ctx, request):
    return None
```

```python
# lifecycle.py
LIMITS = {
    "validation": {},
    "runtime": {},
}

def prepare(ctx) -> None:
    pass

def trial(ctx) -> None:
    pass
```

三个函数必须是同步函数并使用精确参数；正常返回表示成功，抛出异常表示失败。没有 code-supplied entry
URL 时，空 `trial` 是合法实现；存在入口时，候选 `trial` 必须至少通过 `ctx.http`、`ctx.browser` 或
`ctx.archive_capture` 成功请求一个真实入口，并基于该响应自行解析、显式持久化和验证一个有用结果。冻结宿主
只证明真实目标请求，语义结果仍须由 trial 断言并在人审时复核。fixture、mock、合成 URL 或吞掉错误都不满足；
无法可靠验证时应拒绝候选。

除这两个固定文件外，可以自由增加、修改、重命名、组合和删除文件。不要创建：

- package manifest 或逐文件 registry；
- 编号文件与同号 codec 配对；
- “只追加不修改”的文件规则；
- package ID、apex ID 或 hostname 的源码常量；
- 为旧 script/trial API 保留的 adapter。

## Router 设计

`request` 是有界 JSON object。调度计划会把 logical `entrypoint` 放入 request，但平台不会把它解释成
文件名或函数名。一个清楚的 package 可以在 router 内做普通分派：

```python
from handlers import archive_topic, refresh_index


def run(ctx, request):
    match request.get("entrypoint", "default"):
        case "refresh-index":
            return refresh_index(ctx, request)
        case _:
            return archive_topic(ctx, request)
```

返回值只能是 `None`、有效 JSON value 或 `bytes`，并受 `result_bytes` 约束。返回本身不会持久化。

## `prepare`

`prepare` 是每个 accepted candidate 的安装/变更 hook，适合：

- 创建、修改或删除表；
- 转换数据；
- 建立 package 运行前必须存在的数据库事实；
- 执行确实属于该次激活的外部准备。

validation 会运行它后 rollback；正式接受会再次运行它并尝试 commit；故障和 COMMIT 不确定还可能导致
重试。因此 `prepare` 应尽量可安全重入，不要假设“平台只会调用一次”。数据库 transaction 不能撤销
网络、外部服务、对象存储或 sequence 取号。

## `trial`

LLM/作者自己决定 trial 的价值。它可以：

- 检查 prepare 刚创建或转换的数据；
- 抓取零个、一个或多个页面；
- 直接调用 package 内部函数；
- 写表以验证逻辑（最终与 prepare 一起 rollback）；
- 什么也不做。

最后一项只适用于没有 code-supplied entry URL 的目标；有入口的目标必须遵守上面的真实目标验证规则。

不要把平台当成 fixed retry runner。一次 candidate 验证只调用一次 `prepare` 和一次 `trial`；若失败，
LLM 决定如何修改和何时再次提交新 digest。

## 数据库

通过 `ctx.db` 执行 SQL：

```python
def prepare(ctx) -> None:
    ctx.db.execute(
        """
        CREATE TABLE IF NOT EXISTS article_index (
            url TEXT PRIMARY KEY,
            title TEXT NOT NULL
        )
        """
    )


def trial(ctx) -> None:
    ctx.db.execute(
        "INSERT INTO article_index(url, title) VALUES (%(url)s, %(title)s) "
        "ON CONFLICT (url) DO UPDATE SET title = EXCLUDED.title",
        {"url": "https://example.test/", "title": "Example"},
    )
    assert ctx.db.scalar(
        "SELECT title FROM article_index WHERE url = %(url)s",
        {"url": "https://example.test/"},
    ) == "Example"
```

`ctx.db` 使用 psycopg 参数语法：sequence 对应 `%s`，mapping 对应 `%(name)s`。不要使用
SQLAlchemy 的 `:name` 占位符。

package 可以访问任意项目表；平台不区分公共表、当前 package 表或其他 package 表。这是 trusted-code
模型，不是租户隔离。仍必须遵守平台 transaction 边界：package 不得到 DSN/connection，不可自行
commit/rollback，也不可执行 role/cluster/server-file 等管理命令。

SQL 语义由 PostgreSQL 决定。需要 transaction 外操作的 `VACUUM`、`CREATE DATABASE`、
`CREATE INDEX CONCURRENTLY` 等不会由平台另开连接迁就，应失败并由作者改写设计。

## 抓取与显式持久化

平台 helper fetch 默认只返回内存 response：

```python
response = ctx.http.get("https://example.test/")
rendered = ctx.browser.fetch("https://example.test/app")
```

package 和它启动的子进程都位于无宿主/公网 egress 的独立 network namespace。自建网络库使用的普通
INET socket 没有 route，raw socket 因零 capability 不可用；`prepare`、`trial` 和 `router.run` 需要出站时
只能调用 `ctx.http`、`ctx.browser` 或 `ctx.archive_capture`，实际连接由宿主 helper 执行。

宿主 transport 可配置 `direct`、`pool:auto` 或 opaque route；`direct` 表示宿主 helper 直连，不是 package
直连。当前 runtime API 不提供逐调用 route 选择，也不会暴露代理坐标。authoring 阶段 live-fetch 工具的
opaque route 选择属于生成工具边界，不能复制成 package 内的 proxy 配置。

只有明确调用才产生 durable effect：

```python
ctx.submit_url(discovered_url)
artifact_id = ctx.store_artifact(response.body, response.content_type)
capture = ctx.archive_capture(url, method="GET")
ctx.db.execute("INSERT INTO my_table ...", params)
```

普通 fetch 不自动创建 domain/URL、capture、request body、Artifact、record 或 package provenance。
package 可以保存完整 response、少量字段或什么都不保存。

计划请求中的 `request["budget"]` 是宿主预算的只读视图；package 必须把它视为 immutable ceiling，复制或
修改本地 mapping 也不能改变宿主计数。宿主在 dispatch 每个
`ctx.http.get/post`、`ctx.browser.fetch` 或 `ctx.archive_capture` 前预扣一个 `max_fetches` attempt，失败也
消费；捕获预算异常不能形成普通成功。`max_seconds` 是宿主 monotonic deadline，不只是作者代码里的计时器。
实现增量 checkpoint 和公平调度时，应把这两项视为不可突破的 ceiling。

公开回放只适用于 `archive_capture` 明确保存的对象。package 自建业务表不会自动获得平台通用 replay、
按 URL 查询、历史重提取或统一 review。

## LIMITS

`LIMITS` 必须是可静态解析的字面 mapping，只有 `validation` 和 `runtime` 两个 phase；每个 phase 可覆盖：

```python
LIMITS = {
    "validation": {
        "wall_seconds": 180.0,
        "memory_bytes": 536_870_912,
        "pids": 32,
        "scratch_bytes": 268_435_456,
        "result_bytes": 1_048_576,
        "log_bytes": 1_048_576,
        "rpc_bytes": 8_388_608,
    },
    "runtime": {
        "wall_seconds": 60.0,
    },
}
```

省略项继承可由前端修改的全局默认。值必须类型正确、有限且大于零，未知 key fail closed。平台没有
隐藏全局硬上限；作者也应避免无意义的极大值，并在审核时解释真正需要的资源。

## 文件与依赖

- package snapshot 不接受越出目录的 symlink、嵌入 `.git` 或运行缓存；
- runtime package tree 只读；需要临时文件使用 `ctx.scratch`；
- 不依赖宿主可写文件、主项目 source tree、bare Git、其他 package source 或宿主凭据；
- Python import 必须能从 package snapshot 与被明确提供的 runtime 环境解析；
- package source 任何变化都会改变 digest并使旧 validation 失效。

## 审核与更新

package ID 原地更新。若多个 apex 共享同一 ID，改变其 runtime 代码会影响全部共享 apex；只想改变一部分
apex 时应创建新 package 并只切换这些 apex。

生成和人工 modify 不 commit。validation 成功后，人工可以 request changes、reject 或 accept；只有 accept
才写 accepted Git history并进入正式 `prepare`。即使复用已有 package 且 runtime tree 不变，也仍运行完整
validation、人工审核和正式 prepare。
