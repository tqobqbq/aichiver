# Site-AI Package 编写指南

Site-AI 的作者单位是一个完整、fully trusted Python package。平台固定 route/lifecycle 入口和 typed SDK，业务模块、
parser、template、SQL、测试、periodic task 和 frontend 由作者自行组织。

本文描述当前 package/SDK/runtime 与自动 Authoring 契约。正式 generation 使用 provider 的普通 CLI 会话，直接提供正式数据库
完整SQL、原packfile、当前源码/SDK/批准知识、普通candidate文件、shell/Python、真实网络/代理和阶段终态JSON；不启动自定义
Site-AI MCP或旧tool broker。逐轮实验历史不属于Authoring agent的生产参考输入。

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

三个函数必须同步。`route` 返回 handler；`prepare`、`trial` 必须返回 exact `None`。不要创建通用package manifest、package-level
limits mapping、编号crawler、同号codec或旧入口adapter；唯一可选source descriptor是frontend专用`frontend.json`。

## 自动 Authoring

生成流程只向 LLM 的通用 Prompt 追加 `apex_domain_id`、`apex_domain` 和从当前
`topic_profile_path` 文件加载的主题词；不会把入口 URL 列表复制到 Prompt，也不会把主题词临时塞进 apex notes。
入口 URL 必须先走正式 archive capture 路径，形成 ApexDomain、FullDomain、GetUrl/GetUrlState、GetCapture 和 Artifact
等真实持久事实，然后由 authoring 工具读取。

归档 Artifact 保存的是响应 body 的字节表示，Capture 行另外保存 URL、状态码、Content-Type、时间和 Artifact 关联。
它不是完整 HTTP packet/wire dump：不会把 headers、传输分块或压缩 framing 当作 body 一起保存；如果 package 在归档前
postprocess 了响应，保存的是被选中的后处理 body 字节。

Authoring数据面不把Artifact body穿过MCP或JSON。模型直接连接**正式项目数据库**并拥有应用级完整SQL：可以查询、
INSERT/UPDATE/DELETE、DDL、显式transaction及数据库客户端支持的其他操作。不得把该能力收窄为SELECT-only、read-only、
Apex-scoped、round-local clone或disposable database。普通SQL可同时查询URL、Capture、Content-Type、状态码、时间和Artifact
locator；模型也可直接访问其他表：

```text
artifact_file
artifact_offset
artifact_size_bytes
```

模型通过`AICHIVER_ARTIFACT_PACKFILE_ROOT`取得真实packfile根，并结合SQL返回的file ID、offset与size定位字节。LLM可以自行用
`os.pread`、流式Python、`mmap`、`dd`或其他程序读取任意区间，不创建逐Artifact副本，不把任意bytes base64编码进transcript，
也不假设packfile或Artifact能整体进入内存。packfile可由部署以只读方式提供以避免误修改归档字节；这只保护归档内容，不限制
数据可见性。

Authoring直接SQL没有跨调用的通用rollback。模型执行并提交的DDL/DML可能在代码review和activation之前永久进入正式数据库；
Reject、candidate validation rollback或删除package都不会自动撤销这些effect。Prompt应要求避免无必要破坏，但平台不通过权限层
禁止它。`prepare`必须对当前真实数据库幂等，并能在Authoring已经创建部分schema/data的情况下正确运行。

Authoring surface只有普通CLI、普通文件和阶段终态：

- 应用代码使用`AICHIVER_DATABASE_URL`，普通 libpq 客户端通过`DATABASE_URL`（例如
  `psql --dbname "$DATABASE_URL"`）直接使用同一完整应用数据库；
- 普通网络客户端提供非持久live byte stream；模型可以使用继承的真实代理配置；
- 模型用普通本地程序处理bytes，并在`AICHIVER_CANDIDATE_ROOT`指向的目录内编写candidate；
- `AICHIVER_SOURCE_PATHS_JSON`列出本轮可直接读取的当前源码、SDK、通用文档和批准知识输入；
- generation guide、SDK、hooks、示例、reference source和approved knowledge通过阶段化只读文件按需披露；
- `generate/skip/submit/refuse`由当前阶段的严格最终JSON表达，不保留workflow MCP。

若上游Codex执行环境物理上无法直接连接数据库或网络，只允许使用不改变权限、数据范围和SQL语义的最小relay/adapter；不得借此
恢复旧MCP tool broker、opaque Artifact投影或credential保密层。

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

`can_admit_url` 必须返回 exact `bool`。`process_url` 只能返回 `ProcessUrlResult.completed(page_reward=...)`、
`skipped(reason_code)` 或 `deferred(reason_code, retry_after_seconds=...)`；`None` 不是成功。`render` 必须返回
`RenderResult`。`page_reward` 可省略；只有 completed 可携带 finite `0..1`。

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
fetch、postprocess、decode/parse、`page-value`、discover 和 archive。`page-value` 只接受非 challenge 的 substantive 2xx HTML，
提取有界 immutable `FeatureVector`，请求 page prediction，并由 host stage 带 authority/trust 的 observation；只有权威 observation
进入公开 `page_reward`。当前 policy disabled 时 prediction 显式 unavailable，也不产生训练 sidecar。`UrlProcessState.request` 与
`.url` 只读；替换 response 应调用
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
ctx.archive.store_response_if_changed(response)
ctx.urls.submit(candidate)
ctx.urls.submit_many(candidates)
ctx.urls.submit_discovered_html(links)
ctx.learning.predict_page(features)
ctx.learning.predict_links_batch(feature_batch)
ctx.learning.status_lineage()
ctx.store_artifact(data, content_type=...)
ctx.resources / "index.json"
```

`ctx.db` 绑定当前 root transaction，string SQL 由 SQLAlchemy `text()` 解释，因此 named parameter 使用 `:name`。它不暴露
commit/rollback convenience，但 package 可以另开 connection；这种额外 connection 不参与 root settlement。

completed/skipped 的标准 DB/helper effects 与 processing CAS 同一 COMMIT；deferred 和异常 rollback root transaction。
`ctx.scratch` 是单 operation 临时目录；`ctx.resources` 是按 package 隔离、跨 operation 持久的可写目录，位于不可变 package
source 之外。HTTP、resource 文件、subprocess、sequence 和额外 connection effects 不会随 rollback 撤销。编写 hook 时按可能
重派和至少一次外部 effect 设计。

候选中的 `resources/` 只适合需要随 source 发布的静态资产；其 release 副本和 package code 一样不可写。运行期的可变状态应写入
`ctx.resources`，它按 package identity 持久化而不是绑定某次 candidate commit，且不与数据库 transaction 一起 rollback。若 candidate
需要 `resources/`，在 package-local `.gitignore` 中默认忽略可变生成物；只显式取消忽略那些确实要随 package 发布的静态文件或目录。
资源格式、原子写入、fsync、迁移和恢复由 package 负责；永久删除仅随 fenced package deletion 清理，或在 fenced failed-create
cleanup 已证明 package 不会存续时清理。

`ctx.learning` 是只读且有 request/batch/frame/deadline 上限的 operation-local RPC proxy，没有 update/checkpoint/reset surface。
RPC 或模型不可用返回 explicit unavailable，不应由 package 猜成 `0`。custom package 可构造 public `page_reward`，但该 scalar
本身不是 host training authority；parent 只消费 host-private、带 trust 且 known-COMMIT 的 observation。

## Fetch、发现与 URL State

`ctx.http/browser` 返回 typed `FetchedResponse`，包含 request identity、body、status、content type、final URL、headers 和
cookies。它是普通 Python object，不提供不可伪造 provenance。postprocess 可用 `response.with_content(...)` 产生修订对象。

只有默认 `fetch-url` hook 对当前 selected canonical GET 自动维护 standard-fetch facts：成功 response 随
completed/skipped root COMMIT 写 attempted/success/status；transport exception 即使使 root rollback，也会通过冻结 baseline 的
独立短事务写 attempted/error、清 status并保留历史 success。异常同时产生 processing failure 时两者原子提交；package 捕获
失败后返回 deferred 时只写 fetch failure。其他 URL、POST、browser、自建 client和后续解析异常不自动记录。这些字段不是
body归档或不可伪造transport audit；不需要该默认行为时可替换 `fetch-url` hook。

默认 discovery 从 postprocessed `final_url` 和有效 HTML `<base>` 解析相对链接。HTML 与 asset 分流；HTML 构造：

```python
from site_package_sdk import FeatureVector, HtmlLinkReference

HtmlLinkReference(
    absolute_url,
    FeatureVector(link_feature_indices),
)
```

默认应把一页解析出的全部 HTML links 一次性交给 `ctx.urls.submit_discovered_html`。它会依次完成 canonical 去重、target
package admission、批量 learning prediction、普通 admission、至多一个 fast-feedback 选择，并让最终接纳的 URL 全部经过同一
持久化路径。不要把一页拆成多次调用：平台不增加跨调用状态机，每次调用都可能各自选出一个 fast-feedback URL。资产不进入
这个 selector，而是由默认 asset scorer 处理后走普通提交路径。

mode 从 disabled → shadow → training → admission → active → expansion_active 逐级开放 prediction、update/fast、learning
admission、ordinary urgency gate 与 expansion-in-value。disabled mode 在 target admission 后保持 high-recall baseline，不请求模型、
不概率抽样、不产生 private feedback；不要把 disabled 误写成 helper/RPC 尚未实现。

`ctx.urls.submit_many` 是 fully trusted package 的低层接口，适合明确需要自定义 discovery/admission 的场景，不是默认 HTML
发现建议。两个 helper 都会在同一 worker/root transaction 中让每个 target apex 的 current package 执行
`route + can_admit_url`；未知 apex 只有在 Package 0 明确允许后才创建 identity。现有 URL 同样经过 admission，候选默认分数
不会覆盖已有状态。持久化的 `topic_score`/`one_hop_score` 是当前估计，不是页面或链接训练 gold。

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

只有显式调用才保存 capture。无条件历史和内容去重应区分：

```python
capture = ctx.archive.store_response(response)  # always a new Capture
stored = ctx.archive.store_response_if_changed(response)
capture = stored.capture     # existing or new CaptureRef(kind, id)
created = stored.created     # exact bool
saved = ctx.archive.read(url=request.url, capture=capture)
```

条件写入比较同一 URL/request identity 的最新规范化 bytes、Content-Type、status 和 final URL。完全相同则不创建 Capture，
也不产生新的 capture time。它不理解网站字段：先构造稳定的源原生投影，删除 transport、观测时间和无价值易变计数；否则
计数器变化仍会制造版本。archive-backed 版本的观测时间已由 Capture ID 表达，不在语义 JSON 中重复写 `observed_at`；
只有 DB-only version 才保存一个 transition time。默认 `archive-response` hook 已采用条件写入。抓取 attempt time由 URL state
原位维护，不应复制到每个未变化实体版本。该 helper 不是 whole-package storage validator；正式 validation 不对相同输入做重放
或零写 acceptance 检查。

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

`prepare` 用于幂等安装/更新 package-owned 数据和periodic schedule。validation 与 activation 都可能重派它，因此不能假设只运行
一次。Frontend registration不经过lifecycle；context没有`ctx.frontend.register/unregister`。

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

需要package frontend时，在source根创建可选strict`frontend.json`：

```json
{"name":"example","static_root":"frontend/dist"}
```

object必须恰好包含这两个string字段；duplicate/unknown/missing key、不安全相对路径或无效name都会使contract validation失败。
文件缺失表示该revision不注册frontend。registration由宿主从exact commit/deployment source纯解析，不写入额外job字段，也不能在
`prepare`中动态改变。

build 必须在 authoring 阶段完成，产物进入 candidate diff/review。Vite/SPA asset base 使用
`__SITE_AI_FRONTEND_BASE__/`，activation 会为 exact revision 替换并物化 immutable browser directory。不要写 unrevisioned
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
只能为可信运维页面提供 activated current code。

## 文件、审核与更新

- candidate是Git外普通可写目录；宿主直接提交Git commit，不构造`PackageTree`、自定义tree digest或bytes snapshot；
- 所有relative import和需要随revision发布的资源必须进入candidate Git commit；
- candidate commit OID变化使旧validation/review proof失效；相同Git tree可复用current commit，不创建no-op revision；
- `llm_jobs.candidate_commit_oid`保存review对象；Accept后DB `site_ai_packages.current_commit_oid`在activation transaction中切换；
- Git ref只保持commit reachable，不存在moving accepted ref或runtime pointer；runtime从commit-addressed export加载；
- Package 0直接随主项目Git和应用deployment更新，不进入candidate/review source workflow；
- 多个apex共享同一package ID时，更新会影响全部共享apex；只想分开演进时创建新package；
- 不创建未使用的periodic/frontend feature，保持最小但完整的revision。

可直接从 `scripts/site_packages/_templates/{minimal,standard,full}/` 选择起点。模板是示例，不增加平台文件约束。
