# Site-AI Package 编写指南

Site-AI 的作者单位是一个完整、fully trusted Python package。平台固定 route/lifecycle 入口和 typed SDK，业务模块、
parser、template、SQL、测试、periodic task 和 frontend 由作者自行组织。

## 最小 Package

```text
my_package/
├── router.py
├── lifecycle.py
└── site.py
```

```python
# site.py
from site_package_sdk import DefaultSiteScript

SITE = DefaultSiteScript()
```

```python
# router.py
from .site import SITE

def route(ctx, url: str):
    del ctx, url
    return SITE
```

```python
# lifecycle.py
def prepare(ctx) -> None:
    del ctx

def trial(ctx) -> None:
    del ctx
```

三个函数必须同步。`route` 返回 handler；`prepare`、`trial` 必须返回 exact `None`。不要创建 manifest、package-level
limits mapping、编号 crawler、同号 codec 或旧入口 adapter。

## Authoring 目标与既有证据

真实生成流程只向 LLM 的通用 Prompt 追加 `apex_domain_id`、`apex_domain` 和从当前
`topic_profile_path` 文件加载的主题词；不会把入口 URL 列表复制到 Prompt，也不会把主题词临时塞进 apex notes。
入口 URL 必须先走正式 archive capture 路径，形成 ApexDomain、FullDomain、GetUrl/GetUrlState、GetCapture 和 Artifact
等真实持久事实，然后由 authoring 工具读取。

归档 Artifact 保存的是响应 body 的字节表示，Capture 行另外保存 URL、状态码、Content-Type、时间和 Artifact 关联。
它不是完整 HTTP packet/wire dump：不会把 headers、传输分块或压缩 framing 当作 body 一起保存；如果 package 在归档前
postprocess 了响应，保存的是被选中的后处理 body 字节。

目标 authoring 数据面不把 Artifact body 穿过 MCP 或 JSON。模型拥有全库 SQL 访问；一个 convenience view 可高效
返回 URL、Capture、Content-Type、状态码、时间以及 Artifact locator，但它不是权限边界，模型也可直接查询其他表：

```text
artifact_file
artifact_offset
artifact_size_bytes
```

模型 namespace 中的文件名固定为 `/evidence/packfiles/{file_id:020d}.pack`。LLM 可以自行用 `os.pread`、流式 Python、
`mmap`、`dd` 或其他程序读取任意区间，不创建逐 Artifact 副本，不把任意 bytes base64 编码进 transcript，也不假设
packfile 或 Artifact 能整体进入内存。fresh 与共享生产存储都直接只读暴露完整原 packfile；模型可读取其他 Apex、
POST request body、无引用 tail 和任意相邻区间。只读用于防误修改，不用于隐藏数据。

Authoring surface 收敛为少量 CLI、普通文件和阶段终态：

- `site-ai sql` 查询当前 apex 的只读证据视图并获得 locator；
- `site-ai fetch` 提供受代理池控制的非持久 live byte stream；
- 模型用普通本地程序处理 bytes，用普通文件工具编写 candidate；
- generation guide、SDK、hooks、示例、reference source 和 approved knowledge 通过阶段化只读文件按需披露；
- `generate/skip/submit/refuse` 优先由当前阶段的严格最终 JSON 表达，只有实验能证明价值时才保留单一 workflow MCP。

Prompt 只准确说明目标、契约、真实事实、工具能力和安全边界，不规定模型必须先用哪个工具、何时才能 live fetch，或最多
读取几个 guide、源码符号和知识主题。探索阶段不提前注入完整脚本契约；LLM 决定生成后，宿主在同一 conversation 中再
开放 `AUTHORING.md`、candidate、SDK、hooks、示例和净化生产源码。LLM 根据目标自行选择证据和调用顺序，并从证据
推断实体、稳定身份、关系、分页、更新时间、媒体保真度和是否值得配置主动 periodic discovery。

这里的净化只防止评测污染：不复制前轮 candidate、模型输出、评测报告、失败分析、历史日志、目标站点特异调试答案、
私有验收代码、Git 历史和 `local_experiments/`。当前生产候选版本的正式源码、通用文档、批准知识、完整数据库、完整
packfile、网络和系统工具都属于上线后真实能力，应正常向当轮模型开放。

## Router 与 Handler

Router 只根据 canonical absolute URL 选择对象：

```python
from .handlers.article import ARTICLE
from .handlers.default import DEFAULT

def route(ctx, url: str):
    del ctx
    return ARTICLE if "/articles/" in url else DEFAULT
```

handler 必须提供：

```python
def can_admit_url(self, url: str) -> bool: ...
def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult: ...
def render(self, ctx, url: str, capture: CaptureRef) -> RenderResult: ...
```

`can_admit_url` 必须返回 exact `bool`。`process_url` 只能返回 `ProcessUrlResult.completed()`、
`skipped(reason_code)` 或 `deferred(reason_code, retry_after_seconds=...)`；`None` 不是成功。`render` 必须返回
`RenderResult`。

`DefaultSiteScript` 提供可复制的默认 admission、process hooks 和 render pipeline。每个实例持有自己的 hook chain，作者可以：

- 替换一个 stable hook；
- 添加或删除 hook；
- 替换默认 fetch/discovery/archive/render pipeline；
- 完全自写一个 duck-typed handler。

平台不要求继承。

## Process URL 与默认 Pipeline

worker 传入不可变 `ProcessUrlRequest`：

```python
ProcessUrlRequest(
    url="https://example.test/articles/1",
    url_id=42,
    apex_domain_id=7,
    apex_hostname="example.test",
)
```

identity 由平台重读数据库后构造，不要从 package 目录、全局变量或可写 payload 推断。默认 pipeline 依次 build fetch request、
fetch、postprocess、decode/parse、discover、archive 和 learn。`UrlProcessState.request` 与 `.url` 只读；替换 response 应调用
`state.replace_response(...)`，让派生 text/document 一起失效。

hook 返回 exact `UrlProcessState` 继续，或返回 `ProcessUrlResult.skipped/deferred` 提前结束。正常耗尽 hook chain 时由
`DefaultSiteScript` 返回 completed；单个 hook 不返回 completed。

## Direct Context 与事务

package 使用普通应用运行环境，可以 import 内部 `aichiver`、第三方库和其他 package source，也可以直接使用数据库 DSN、
网络、文件、线程和 subprocess。标准 helper 只是推荐路径：

```python
ctx.db.execute("INSERT INTO article_index(url, title) VALUES (:url, :title)", params)
ctx.http.get(url, headers=..., timeout_seconds=...)
ctx.http.post(url, body=b"...", content_type="application/json")
ctx.browser.fetch(url)
ctx.archive.store_response(response)
ctx.urls.submit(candidate)
ctx.urls.submit_many(candidates)
ctx.store_artifact(data, content_type=...)
```

`ctx.db` 绑定当前 root transaction，string SQL 由 SQLAlchemy `text()` 解释，因此 named parameter 使用 `:name`。它不暴露
commit/rollback convenience，但 package 可以另开 connection；这种额外 connection 不参与 root settlement。

completed/skipped 的标准 DB/helper effects 与 processing CAS 同一 COMMIT；deferred 和异常 rollback root transaction。
HTTP、文件、subprocess、sequence 和额外 connection effects 不会随 rollback 撤销。编写 hook 时按可能重派和至少一次外部
effect 设计。

## Fetch、发现与 URL State

`ctx.http/browser` 返回 typed `FetchedResponse`，包含 request identity、body、status、content type、final URL、headers 和
cookies。它是普通 Python object，不提供不可伪造 provenance。postprocess 可用 `response.with_content(...)` 产生修订对象。

默认 discovery 从 postprocessed `final_url` 和有效 HTML `<base>` 解析相对链接，构造：

```python
from site_package_sdk import UrlCandidate

UrlCandidate(
    url=absolute_url,
    score=0,
    topic_score=0,
    uncertainty=100,
)
```

`ctx.urls.submit_many` 会 canonicalize、first-item-wins 去重，并在同一 worker 中让每个 target apex 的 current package 执行
`route + can_admit_url`。未知 apex 先由 Package 0 决策，明确允许后才创建 identity。现有 URL 也经过 admission，且不会被
候选默认分数覆盖。

score 更新使用 typed state/version CAS：

```python
state = ctx.urls.get_states([url_id])[0]
try:
    state = ctx.urls.update_scores(
        url_id,
        expected_score_version=state.score_version,
        score=10,
        topic_score=8,
        uncertainty=20,
    )
except UrlScoreConflict as conflict:
    state = conflict.current
```

当前 process URL 的 suppress/unsuppress 会随 terminal settlement 一起提交；其他 URL 直接在当前 root transaction 更新。

## Archive 与 Render

只有显式调用才保存 capture：

```python
capture = ctx.archive.store_response(response)  # CaptureRef(kind, id)
saved = ctx.archive.read(url=request.url, capture=capture)
```

GET 与 POST capture ID 可以数值相同，必须始终携带 `kind`。浏览器 JSON 使用：

```json
{"kind":"get","id":"9007199254740993"}
```

不要把 capture ID 转成 JavaScript number，也不要从裸整数猜 kind。

render 读取已经由 Web 层验证与 URL 绑定的 capture：

```python
from site_package_sdk import RenderResult

def render(self, ctx, url, capture):
    archived = ctx.archive.read(url=url, capture=capture)
    return RenderResult(
        body=archived.body,
        media_type=archived.content_type,
        status_code=200,
    )
```

标准 `RenderContext` 是只读/rollback-only convention。render code 仍处在 fully trusted worker 中；不要把这个 API shape
描述为权限保证。

## Lifecycle

`prepare` 用于幂等安装/更新 package-owned 数据、periodic schedule 和 frontend registration。validation 与 activation 都可能
重派它，因此不能假设只运行一次。

`trial` 自主检查当前 candidate，可以调用 handler、fetch、archive、DB 或普通内部函数。validation 在同一 worker/root
transaction 中执行 `prepare -> trial -> rollback`；外部 effect 仍真实发生。静态检查和 dynamic validation 都不是安全审核。

## Periodic Task

任务是 package-owned，可选 apex 只是 execution context：

```python
# jobs/refresh.py
def refresh(ctx) -> None:
    response = ctx.http.get("https://example.test/feed")
    # parse, submit URLs, persist business state...

# periodic.py
from .jobs.refresh import refresh
TASKS = {"refresh": refresh}

# lifecycle.py
def prepare(ctx) -> None:
    ctx.periodic.register("refresh", 3600)
```

一个 package 可有任意合理数量的 task。`ctx.periodic.register(..., apex_id=...)` 可显式绑定一个 apex context；不传表示
package-wide。apex rebind 不改变 task owner。task 不经过 router，返回 exact `None`，并应容忍外部 effects 至少一次。

## Package Frontend

`prepare` 最多注册一个 frontend root：

```python
def prepare(ctx) -> None:
    ctx.frontend.register(name="example", static_root="frontend/dist")
```

build 必须在 authoring 阶段完成，产物进入 candidate diff/review。Vite/SPA asset base 使用
`__SITE_AI_FRONTEND_BASE__/`，activation 会为 exact revision 替换并物化 immutable browser tree。不要写 unrevisioned
`/assets/...` 或 `/frontend/{name}/...` 绝对 asset path。顶层 `_rev`、`_action` 是保留路径。

可选 action：

```python
from site_package_sdk import FrontendActionRequest, FrontendActionResult

def handle(ctx, request: FrontendActionRequest) -> FrontendActionResult:
    return FrontendActionResult(
        payload={"action": request.action, "received": request.payload},
        status_code=200,
    )
```

action 不经过 router，payload/result 都是严格 JSON。package frontend 与 operator console 同源，因而拥有同源 browser 权限；
只能为可信运维页面提供 accepted code。

## 文件、审核与更新

- package tree 不接受逃逸 symlink、嵌入 `.git` 或运行 cache；
- 所有 relative import 和资源必须位于 candidate tree；
- source 任意变化都会改变 digest，使旧 validation/review proof 失效；
- 只有 accept 写 accepted Git history；runtime 从 immutable release 加载；
- 多个 apex 共享同一 package ID 时，更新会影响全部共享 apex；只想分开演进时创建新 package；
- 不创建未使用的 periodic/frontend feature，保持最小但完整的 tree。

可直接从 `scripts/site_packages/_templates/{minimal,standard,full}/` 选择起点。模板是示例，不增加平台文件约束。
