# Site-AI Package 编写指南

Package 是完整、fully trusted 的 Python 包，业务模块、SQL、解析器和静态资源由作者组织。
本文面向维护者解释接口与运行方式；生成模型不读取本文与 [Runtime 契约](site-ai-package-runtime-contract.md)，只使用 prompt、
[quickstart](site-ai-authoring-quickstart.md) 与 `--api`，接口语义以宿主函数和 SDK 模块的 docstring 为准。
设计偏好统一维护在[站点脚本设计原则](../scripts/site_packages/knowledge/script-design-principles.md)，
由程序原样注入生成和修复 prompt。

## 最小源码与 Router

源码根必须有 `router.py`、`lifecycle.py`；动态前端读写使用 `frontend.py`，定时任务使用 `periodic.py`。固定入口必须是普通文件。
设计原则要求交付前端；前端是否需要 Python 动态接口取决于实现方式。
最小包可由以下三个文件组成：

```python
# site.py
from site_package_sdk import DefaultSiteScript

SITE = DefaultSiteScript()
```

```python
# router.py
from .site import SITE

def select(url, function_name, kwargs):
    return getattr(SITE, function_name)(**kwargs)
```

```python
# lifecycle.py
def prepare() -> None:
    return None

def trial() -> None:
    return None
```

`select(url, function_name, kwargs)` 根据 URL 选择合适对象，并直接返回方法调用结果或协程，宿主等待协程完成。入口参数一律按关键字传递。
业务可自写对象，也可扩展 `DefaultSiteScript`；签名以 [SDK 实现](../src/site_package_sdk/site.py) 为准：

| 方法 | 返回值 |
|---|---|
| `can_admit_url(url)` | exact `bool` |
| `process_url(request)` | `ProcessUrlResult`：处理状态与 `captures` |
| `render(url, capture)` | `RenderResult` |

`request` 是宿主构造的 `ProcessUrlRequest`，继承 `FetchRequest` 的 URL、GET/POST、body、content_type、
headers、cookies、timeout_seconds 和代理选项，并包含 URL ID 与 apex identity。构造时使用关键字参数。
GET 的 url_id 指向 GetUrl，POST 的 url_id 指向 PostUrl，不能混用两者的 ID 操作 GET 状态。
自动调度与“添加即抓取”API 都调用此入口。
这些参数描述宿主传入形式；专用脚本的采集方式和支持范围遵循
[设计原则 §2](../scripts/site_packages/knowledge/script-design-principles.md#2-外部命令与内部任务)。
处理结果使用 `completed(*capture_refs)`、`skipped(reason_code)`、`failed(error_kind)`
或 `deferred(reason_code, retry_after_seconds=...)`；`captures` 可携带已保存的归档引用，延期时也可保留部分结果。
页面价值估计通过 `urls.stage_page_prediction(...)` 单独提交，不作为 `completed` 的参数。
预测通过 `learning.predict_page(document)` 取得，链接通过 `urls.submit_discovered` 或 `urls.submit_many` 提交。
把评分或链接放进最终返回值不会触发这些操作；`None` 不是 process_url 的成功结果。

`completed()` 表示处理成功，不要求抓取 selected URL 的 HTML 壳：脚本可以只请求业务 API、解析并存入业务表。
processing 与 selected GET 的 fetch observation 相互独立。`urls.stage_fetch_observation(response)`
只用于实际发出的 selected canonical GET，必须保留真实请求身份；不能改写另一 API 响应的 URL 来冒充。

`DefaultSiteScript` 构造请求、fetch、archive 后执行 response postprocess；
`archive.store(..., if_changed=True)` 复用未变化的成功 Capture，失败尝试仍独立记录。
默认流程把响应交给宿主的线性 `process_page`：网页种类判断、解码、读取 learning lineage、按需观察页面价值，
再提取 references 并一次提交发现。价值观察的状态/challenge/证据检查不替代链接发现；宿主不再提供另一套可变 hook/state 流程。
专用脚本自行完成业务步骤和所需 SDK 提交；不返回待分析网页时，宿主不会补抓或补做 HTML 分析。
特化处理需要哪些解析、价值评估和链接发现，以注入的 [脚本设计原则](../scripts/site_packages/knowledge/script-design-principles.md) 为准。
每个脚本对象持有自己的 `HookChain`，可按证据替换、增删 hook。hook 签名为 `hook(script, state)`，
返回 `UrlProcessState` 继续，或 skipped/deferred/failed 提前结束；
默认脚本将 `state.capture_refs` 带入返回结果。替换 response 使用 `state.replace_response(...)`，同时使派生解析结果失效。

## 常驻进程、统一 SDK 与事务

每个 package 至多一个常驻 Cell 和事件循环。`router.py` 可声明正整数 `PROCESS_URL_CONCURRENCY`（默认 1），
宿主按 FIFO 启动最多该数量的 `process_url`；periodic 与 frontend action 独占写执行位，后来的写调用不能越过队首等待者。
render、admission 与 frontend.read 是只读入口，不进入写 FIFO、不占用写并发额度，可与读写调用并行，约定只能读取数据。
只读入口仍经过 Cell 启动协调、路由检查、取消和清理，不是另一个 Runtime，也不新增数据库只读权限或 rollback-only 规则。
每个并发 asyncio 任务拥有独立的宿主 Session、事务与取消信号；连接池共享，子任务共用本次入口的临时目录。
调用上限不限制脚本内部的子任务数，内部并发按需另外限制，使用 TaskGroup 等等待全部子任务结束。
异步入口使用 `from site_package_sdk.aio import http, db, archive`，以 `await http.get(...)`、
`await db.execute(...)` 和 `async with db.transaction():` 调用；同步入口仍可使用普通 SDK。
validation/prepare/admission 的 SDK 工作在入口任务中顺序执行，保留 validation 业务事务整体回滚和 prepare 业务事务原子提交。
运行期 package 代码确定性执行，不调用 LLM。

没有 `ctx`。宿主能力全部是 SDK 模块函数，自动作用于当前调用：

| 模块 | 用途 |
|---|---|
| `db` | `execute`、`scalar`、`scalars`；`transaction()` 将相关 SQL 组成一个阶段 |
| `http`、`browser` | 发送请求，取得原始响应 `FetchedResponse` 或含处理结果的 `HttpResult` |
| `archive` | `store(response, if_changed=...)`、`read`、`store_artifact(data)` 字节归档与 `read_artifact(artifact_id)` 离线读回 |
| `urls`、`packages` | URL 提交、状态更新、fetch observation 和目标 package admission |
| `learning` | page/link prediction 与 lineage；模型更新由宿主拥有 |
| `periodic` | 定时注册 |
| `current` | 本次调用的 `scratch()`、`resources()`、`deadline()`、`remaining_seconds()`、`package_id()`，不经过 RPC |

站点身份来自参数：`ProcessUrlRequest` 带有 URL、URL ID 与 apex，admission 的 URL 自身包含 apex。

统一 SDK 的远程函数采用 `f = expose("name")` 声明，宿主注册同名实现。导入 SDK 不连接或通信；Cell 启动时绑定本进程的
RpcClient，每次调用开始时绑定本次调用，真正调用时才通过 Pipe 发送方法名和参数。package 直接导入 SDK，不需要逐脚本注册
或编写通信代码。不生成 `.pyi`，模型根据 SDK 模块说明、对应宿主实现的签名/docstring 与本文使用能力。
接口返回普通数据，不返回数据库连接、Session 或 browser。站点自定义解析等纯计算仍在脚本本地执行；
批量能力优先一次提交，减少 RPC 往返。

```python
from site_package_sdk import db, http

response = http.get(url, timeout_seconds=20)
count = db.scalar(
    "SELECT count(*) FROM my_entries WHERE category = :category",
    {"category": category},
)
```

### 在包内扩展 HTTP 响应处理

`http.request(method, url, **kwargs)` 是宿主统一入口。已有 `FetchRequest` 时直接调用 `http.request(request)`。
例如 `http.request(request, timeout=30, headers={"Accept": "application/json"})` 只覆盖这次调用的超时和同名请求头。
`http.get` 和 `http.post` 是快捷方式。其他方法可选 HEAD、OPTIONS、PUT、PATCH、DELETE，供包内使用。
只有 GET 和 POST 能写入平台归档。GET、HEAD 不带请求体。

```python
from site_package_sdk import http

page = http.get(url, params={"page": 2}, timeout=20)
search = http.post(url, json={"query": "example"}, headers={"Accept": "application/json"})
form = http.post(url, data={"page": 3})
info = http.request("HEAD", url, follow_redirects=False)
```

宿主用 HTTPX 构建和发送请求。查询参数用 `params`，请求体可用 `json`、`data`、`files` 或 `content`。
跨进程传递可序列化的值，文件用 `files={"file": ("sample.txt", b"sample")}`。也支持 `body=bytes`、
`content_type` 和 `timeout_seconds`。代理用 `proxy_route` 或 `proxy_url` 二选一。默认请求头包含
`Aichiver/版本` 标识、接受的媒体类型、语言和压缩编码，包可覆盖同名字段。

每次显式请求默认独立等待 3–15 秒，再按目标主域预约 PG 配额。首次和跨域请求也适用。
`delay_seconds` 接受非负秒数或返回秒数的无参函数。覆盖延迟后仍执行 PG 限额检查。

省略 `solver` 时只识别整页验证，不启动浏览器或自动重发。需要自定义检测与处理时，传入包内构造的
`aisolver.Solver`。下面的规则在响应头标明索引版本时读取对应的 JSON。

```python
from urllib.parse import urljoin

from aisolver import Solver
from site_package_sdk import http

def read_listing(url):
    def has_index(reply):
        return reply.status_code == 200 and reply.url == url and reply.headers.get("X-Index") == "v2"

    def read_index(reply):
        return http.request("GET", urljoin(reply.url, "/index.json")).response

    solver = Solver({has_index: [read_index]}, max_rounds=1)
    return http.get(url, solver=solver, delay_seconds=10)
```

异步入口从 `site_package_sdk.aio` 导入 `http`，对 `http.request` 使用 `await`。可传异步检测函数和执行函数。
规则只在包进程内执行。执行函数按顺序尝试，返回 `None` 交给下一个动作，返回 `requests.Response` 交由
`aisolver` 重新检测。额外请求也要走 SDK，以便共享 PG 配额和当前任务的 Cookie。

`http.request` 始终返回 `HttpResult`。`http.get/post` 在省略 `solver` 时直接返回 `FetchedResponse`，传入时返回 `HttpResult`。
`HttpResult.original` 是首个请求的 `FetchedResponse`，保留原始字节和 `challenge_provider`。
`HttpResult.response` 是供包内处理的解压后 `requests.Response`，可能已经由规则替换。
归档使用对应请求自己的 `original`。如果还要保存第二页，在动作内保留第二次调用的 `original`。
禁止将解压或替换后的响应冒充首个请求的原始响应。

### 跨调用状态

多账号凭据与 Cookie 使用 `site_package_sdk.auth`（协程使用 `site_package_sdk.aio.auth`）。
账号由 `(apex_domain_id, account_id)` 标识；`account_id` 是脚本选择的 `0..32767` 整数，默认 0，与登录用户名无关。
优先使用本次 request 的主域 ID；没有现成 ID 时先调用 `urls.resolve_apex(url)`，auth 不接受域名字符串或文本账号别名。
`--api auth` 说明账户标识、存储和验证事务语义。`--api auth.ensure_login` 提供回调合同和示例。
平台只提供 SDK 与存储，账号管理界面和站点登录规则由 package 实现。

常驻 Cell 中，模块级对象（常量、单例及其属性、`lru_cache`、类属性）在同一 Cell 的所有调用之间存活；它们不是宿主传入的，
只是还留在进程内存里。规则：模块全局只能放删除后不影响任何结果的东西，因为任何调用都可能落在新启动的 Cell 上，
validation 也总在一次性进程中运行。

- 可以：编译好的正则、常量表、包内静态配置、site 单例及其构造时建立的 hooks/pipeline、纯函数的有界缓存、
  从 `current.resources()` 读出且不会被改写的只读数据。
- 禁止：保存本次调用的数据（请求、响应、数据库结果副本、随调用增长的“已见 URL”集合等）、在单例上保存本次状态、
  自建 HTTP client、数据库连接、浏览器或线程池、修改 cwd、环境变量、`sys.path`、全局 socket timeout、logging 配置
  或给第三方库打补丁。

调用结束后再调用 SDK 会直接报错。SDK 并发使用 asyncio 子任务；同一任务中的辅助线程继承该任务的事务，
不能让多个线程交错执行独立的事务块。阻塞的本地工作可用 `asyncio.to_thread`，调用返回前等待它完成。

HTTP GET 接受 `headers`、`cookies`、`timeout_seconds`、`proxy_url`；POST 还必须传
`body: bytes`，可传 `content_type`。查询参数编码进 URL；接口不接受 requests 风格的
`params`、`json` 或 `timeout`。`FetchedResponse` 提供 `body: bytes`、`status_code`、
`content_type`、`headers`、`requested_url`、`final_url`，以及获取完成时间 `finished_at` 和耗时 `elapsed_ns`；解析 JSON 使用
`json.loads(response.body)`，不是 `response.json()`。完整实现见
[HTTP transport](../src/aichiver/infra/http.py)。

自动和显式 process_url、periodic 的 SDK HTTP 遇到配额不足时不在调用内等待，抛出
`from site_package_sdk import RateLimitDeferred`，延迟在 `exc.retry_after_seconds`。
其他入口仍可在 deadline 内进行可取消等待；限流不能继续时也使用这个异常。
脚本应保留可续跑进度，并在适当的调用边界返回延期结果，释放本次执行位，由调用方安排下次运行；
不要把限速误记为源内容消失或抓取成功。
`http.get/post`、`browser.fetch`、`ProcessUrlRequest` 和默认 fetch hook 的 `FetchRequest`
均支持 `proxy_route="NAME"`，从宿主同一代理池解析名称；`proxy_route="direct"`
明确直连并忽略环境代理。不传代理参数也直连；`proxy_route` 与 `proxy_url` 不能同时传入。
显式请求持久保存 POST 正文和下次尝试时间，等待或限流期间返回 HTTP 202。
确认延期才自动重试；异常或进程中断后的 POST 不自动重放。特化脚本必须持久保存续跑进度，防止重复副作用。
显式请求与自动调度都执行 `process_url(request)`，共用处理结果解释、主域计数和自动生成判断；只有 GET 写入 GET processing 状态。
后续结算失败返回 `settlement_failed`，显式请求的持久 state 仍为 `failed`；这不表示此前已提交的归档或业务阶段被撤销。
关闭后台 frontier/periodic 调度不停止显式请求的到期重试，也不放宽 POST 在结果不确定时不得自动重放的规则。

SDK 模块内部就是显式声明，导入时不通信：

```python
# site_package_sdk/http.py
from .rpc import expose

get = expose("http.get")
post = expose("http.post")
```

package 也可 `from site_package_sdk import expose` 后声明 `fetch = expose("http.get")`，为已有宿主接口取本地名字；
它不会在宿主新建实现。通常直接导入现成模块即可。

每次调用在宿主建立独立数据库 Session，按 SDK 操作提交短事务；字符串 SQL 使用 `:name` 参数，
也支持可序列化的 SQLAlchemy statement。SQL 返回值已经在宿主读取并关闭结果对象：

| 调用 | 返回值 |
|---|---|
| `db.execute(statement, parameters=None)` | `{"rows": list[dict], "rowcount": int}`；无返回行时 rows 为 []，rowcount 沿用数据库驱动语义，可为 -1 |
| `db.scalar(statement, parameters=None)` | 第一行第一列，没有行时为 None |
| `db.scalars(statement, parameters=None)` | 每行第一列组成的 list |

```python
result = db.execute(
    "SELECT entry_id, title FROM my_entries WHERE category = :category LIMIT 100",
    {"category": category},
)
for row in result["rows"]:
    process_entry(row["entry_id"], row["title"])

ids = db.scalars("SELECT entry_id FROM my_entries ORDER BY entry_id LIMIT 100")
```

`execute` 返回普通字典，不是 SQLAlchemy Result，不能再调用 `.mappings()`、`.fetchall()` 或 `.scalar()`。
大查询应在 SQL 中分页，结果会一次性物化；同构写入可给 `execute` 一次传入参数字典列表。

普通运行中，每个数据库型 SDK 调用（归档、URL、计划、SQL 等）在返回前提交。相关业务 SQL 用以下方式组成一个原子阶段：

```python
with db.transaction():
    db.execute("UPDATE my_items SET title=:title WHERE id=:id", {"id": item_id, "title": title})
    db.execute("UPDATE my_progress SET cursor=:id WHERE name='items'", {"id": item_id})
```

块内仅允许 `db` 调用，不可嵌套；HTTP、归档等放在块外。SQL 错误必须先退出块完成回滚，再继续其他操作。
异常、取消或返回值序列化失败只回滚当前未完成阶段，不能撤销此前成功的 SDK 调用。
宿主接收完整返回值后确认本次调用结束；completed、skipped、deferred、render 都保留已提交进度。
重试需要读回进度并使用幂等写入；不能把调用失败当作此前无效果。validation 的业务事务整体回滚，prepare 与 activation 的业务及发布事实仍原子提交。
主域身份解析独立提交，回滚后可能留下默认 Package 0 的中性域名行；它不创建 frontier URL、不触发生成，也不提前绑定候选包。
HTTP 配额仍独立预约，账号、限速策略和业务数据仍随原有阶段或 validation 根事务提交/回滚。
未处理的线上任务错误随后触发[整站暂停与 LLM 诊断](site-ai-package-runtime-contract.md#运行错误处置)，
LLM 可提交修复，或在诊断 schema 允许时以 `resume` 和依据明确恢复未修改的原发布版；普通生成和候选验证修复不接受 `resume`。
Discovery / Authoring 的未处理异常将类型与原因摘要保存到任务 `resolution`，列表和详情直接可见。
失败且尚未选择目标包的 Discovery 可在控制台点击“重新排队”，或调用
`POST /api/site-ai/jobs/{job_id}/resume`，复用原任务重新进入 Discovery，无需候选工作区。
重新排队清空上次结果说明；原会话事件仍保留。黑名单或已有另一未结束任务的主域拒绝重排。
已进入 Authoring 的失败任务可以显式重启。保留了可恢复工作区时继续原编辑，否则从候选版本或原版重新准备。
重启时复核基线，提交后仍需通过验证和发布。取消或被新任务接管后无法恢复，历次失败记录仍可查。

选包前可通过 `GET /api/domains/search?q=关键词&limit=20` 或 evidence tool 的
`apexes --query 关键词 --limit 20` 搜索业务相关域名（字面子串、不区分大小写，最多 32 条）。
返回当前 package 与状态、最新/未结束的域名建包任务及当前包的 writer；package 0 表示当前尚未绑定生成包，
仍可能存在在建任务。Discovery 先查目标主域、品牌和观察到的业务、API、媒体域名。宿主保存本轮目录快照，
提示中不展开目录。命中包当前可用且发布版本仍匹配快照时，工具才返回可复用的 `source` 相对路径。
同包首次出现时附 `snapshot_binding_count` 和最多八个 `snapshot_apexes`，加 `--detail` 展开全部关联域和任务处置。
初始证据从最近 32 条 GET 中按成功正文、空响应、失败、状态及内容类型、入口路径选取至多五条。
`captures --kind get --before-id ID` 严格向前翻页，GET 与 POST 分别查询。`--detail` 展开请求信息和错误全文。
Discovery 输出 `action`、`package_id`、`apex_id` 和理由；`{"action":"wait","package_id":null,"apex_id":<id>,"reason":"..."}`
把依赖原子写入当前任务的
`wait_for_apex_id` 与 `waiting_dependency` 状态，不另建关系表、不占 LLM 名额、不抢占目标包。
协调器在正常推进与重启后检查目标：发布、失败、拒绝、取消、删除或停用/拉黑后重新进入 Discovery；
仍须经过正式复用、验证和发布流程才能绑定。自依赖及循环依赖被拒绝，并发登记使用短事务 advisory lock
避免同时 A→B / B→A。控制台可见等待目标并可取消。此列与状态属于 schema 变更，按项目规则备份后重建，
不对旧平台结构在线补列。

事务由宿主管理，通过 `db.transaction()` 分组，不发送原始 BEGIN/COMMIT/ROLLBACK。
中性主域身份登记、网络配额、文件、sequence、subprocess 和额外数据库连接的效果不随业务数据库回滚撤销。

`current.scratch()` 是本次调用的临时目录，调用结束即删除；`current.resources()` 是按 package 持久化的可写目录。
提交源码中的 `resources/` 是不可变发布资产；可变文件写入 `current.resources()`。包自行处理这些文件的并发写入、原子替换、迁移和恢复。
通过 prompt 约定使用 SDK，不新增权限或安全校验。包仍可以使用内部库、数据库、网络和普通 Python 能力；
SDK、静态文件检查和 validation rollback 都不是安全边界，绕过 SDK 的额外效果不纳入受管理资源的清理保证。

外部停止排队中的调用时直接将其移出队列；停止运行中的调用会拒绝它的新 SDK 操作，并取消对应协程。
0.5 秒后仍未退出则终止整个 Cell，必要时升级到 SIGKILL，同时中断其其他运行任务；排队任务由新 Cell 接续。不要依赖脚本的 finally 完成宿主资源清理。
宿主同时负责取消本次数据库和 browser 操作，其他 package 的调用继续执行。
同步 HTTP 已经阻塞的 I/O 需要先返回或达到其有界阶段 timeout；进程退出不等于 HTTP 操作已结束。
宿主等受管理操作退出、回滚未提交事务并清理资源后才报告停止完成；清理失败返回错误。
已提交效果保留，已发送请求无法撤回；失败响应不证明上次操作没有发生。

## 发现、存储与 Render

先使用当前 Capture 和有代表性的现场证据，再补齐不同内容族、分页、实体关系、更新语义与停止条件。
`http`/`browser` 返回 typed `FetchedResponse`；HTTP status 是否有业务价值由 package 决定。
默认 HTML discovery 解析 final URL 与有效 `<base>`，把整页 `DiscoveredLinkReference` 一次交给 `urls.submit_discovered`。
该路径按出现顺序覆盖最新发现，统一执行目标 package admission、类型判定、主题准入、抓取分层和持久化。
`DiscoveredLinkReference` 的 `kind` 为 page/resource/attachment，`source` 为来源页的 `learning.predict_page` 结果
（页面无法评分时为 `LearningPrediction.unavailable()`），`anchor_text` 为链接文字，`presentation_dependency` 仅用于明确展示依赖的资源。
来源页既不可信、参照分位也未过准入线的网页链接只在锚文本或 URL 命中主题词、来源页自身由可信页链接而来（免费一跳）、
或被小比例随机探索选中时保留；资源/附件要求来源参照分位过线，附件门槛更高。
不要把自动发现的链接改走 `urls.submit/submit_many` 绕过准入；后者用于显式业务提交。
`FetchedResponse.url_kind` 与 `effective_mime_type` 是响应判定事实，原 `content_type` 和正文仍保留服务器响应。
默认 HTTP hook 将 `skip_reason` 转为 skipped；自定义 HTTP 流程同样应检查它，不得把未获准的部分正文当作成功归档。
资源/附件不进入页面标注与词表学习。
浏览器 helper 返回渲染 DOM，可信脚本自建网络请求仍属于显式业务能力；本文的响应正文准入闸门作用于宿主 HTTP helper 的 selected GET。
页面模型由宿主从解码正文编码，脚本不构造特征向量。
URL score 更新使用 `get_states` 与 `update_scores(expected_score_version=...)`；遇到 `UrlScoreConflict` 使用其 current state。

稳定、可查询的实体和关系优先放紧凑 SQL 表。文件存储优先采用契合站点的高效自建方案，适合时复用 Artifact/Capture，同一内容只保存一次，
关系引用内容身份，避免在多个 payload 中复制正文或媒体。远程 URL 只是 locator，不等于已经保存媒体 bytes；
应从持久化数据离线读回正文和媒体，确认归档无需再次依赖网站可用性。
UTC observation time 与源 publication/update time 分开；实体或规范化内容未变时避免制造新版本，
但仍应保留最近成功检查的时间。完整正文与最佳源媒体优先保留，重复 payload 和可重建展示结构应去除。

```python
from site_package_sdk import archive, http

stored = archive.store(http.get(request.url), if_changed=True)
capture, created = stored.capture, stored.created
saved = archive.read(url=request.url, capture=capture)
```

`archive.store(response, *, if_changed=False)` 将原始 `FetchedResponse` 交给宿主唯一 writer，正文保持未解压字节。
默认在 fetch 后、postprocess 与解析前归档。后续可用 `response.with_content(...)` 转换工作副本，派生内容另存，不能替换源正文。
调用始终返回 `ArchiveStoreResult(capture, created)`。默认无条件创建 Capture；`if_changed=True` 比较同一请求的
规范化 bytes、Content-Type、status 和 final URL，完全相同时复用已有 Capture，不生成新 capture time。
默认 archive hook 使用条件写入；网站的语义去重仍由包负责。
整个归档 helper 内的锁、Artifact 与 Capture 写入属于同一事务，成功返回时已提交；后续分析失败不撤销它。
`archive.stage_failure(...)` 在返回前保存真实失败事实及已收到正文，仅累计相应 apex 的 failure_count。
本次获取已新建的 Capture 会被标记失败；复用的历史 Capture 不改写，另建本次失败事实。每次失败只报告一次。
validation 与 lifecycle 的失败回执不独立落库。

SDK HTTP 在取得限速配额后，从实际发送请求计时到完整响应 body 读完；browser 从导航开始计时到页面内容快照完成。
响应携带这次获取的 `finished_at` 和 `elapsed_ns`，Capture ID 使用这两个值，排队、限速等待、解析、转换与入库不计入耗时。
自写获取函数或 postprocess hook 应使用 `with_content()` 保留原响应的获取时间。
合成 `FetchedResponse` 默认记录构造时刻和零耗时；第三方网络库的耗时不会自动测量。
Capture 必须保留 `kind` 与 `id`；浏览器 JSON 的 ID 是十进制字符串，不能转换成 JavaScript number。

```python
from site_package_sdk import RenderResult, archive

def render(self, url, capture):
    saved = archive.read(url=url, capture=capture)
    return RenderResult(body=saved.body, media_type=saved.content_type, status_code=200)
```

Render 是只读入口约定，但事务机制仍与普通 live 调用一样按 SDK 阶段处理；宿主不另加只读权限检查或强制 rollback-only。
脚本应只读取已存数据，不依赖绕过约定的写入，也不在未命中时回源。

## Lifecycle 与 Periodic

`prepare()` 幂等安装或更新包的数据、自建业务表 schema、schedule；`trial()` 检查当前候选。两者顺序执行，可为协程，必须返回 exact `None`。
宿主对精确源码启动独立 validation 进程，真实导入全部存在的固定模块，在同一 root transaction 中执行 `prepare → trial → ROLLBACK`。
activation 另起进程运行 `prepare`，成功后连同发布状态提交。两阶段都可能重新运行 prepare，外部效果仍需按可能重派设计。
activation 不为验证而额外导入 frontend/periodic；`prepare` 需要的代码由 lifecycle 显式 import。

`trial` 应用代表性输入执行实际解析、PostgreSQL 写入、读回和重复观察断言，覆盖关键内容、关系与幂等性；
表存在性检查不能替代这条路径。直接使用宿主管理的 PostgreSQL 事务，无需另造 SQLite 适配层或测试专用存储。
作者通过独立连接自测时可显式开启事务并在结束时回滚；宿主 SDK 的业务分组只使用 `db.transaction()`。

有实际定时工作时，直接在可选 `periodic.py` 导出任务名，并在 prepare 注册：

```python
# periodic.py
def refresh() -> None:
    # 在这里提交发现的 URL 或更新站点业务数据。
    return None

# lifecycle.py 中的 prepare
from site_package_sdk import periodic

def prepare() -> None:
    periodic.register("refresh", 3600)
```

任务按 package 归属，宿主直接调用 `periodic.refresh()`，不经过 Router，也不读取任务字典。
`register` 可传 `apex_id`；绑定 apex 的 plan 以 `refresh(apex_id=...)` 调用。只注册有消费者和实际工作的任务。
`get(name, apex_id=...)` 返回本包的计划或 None；`list()` 返回本包全部计划（含禁用计划）。
`register` 更新已有计划的间隔，不改变启用状态或 next_run_at；`enable(run_now=False)` 按新间隔从现在重排，
`enable(run_now=True)` 请求立即运行；`disable` 保留计划。设置页据此读回并验证设置；恢复默认值由脚本提供的默认配置决定。

周期函数返回 `None` 或 `PeriodicResult.completed()` 表示完成，正常提交业务事务，下次按完成时间加固定间隔运行。
返回 `PeriodicResult.deferred(reason_code, retry_after_seconds=...)` 也提交已完成业务，但只将本次下一运行时间设为
完成时间加延期秒数，保留原 `interval_seconds`；延期不计失败，并清除旧失败计数和错误。延期必须为正整数秒。
宿主验证返回类型；异常或无效返回值回滚未完成阶段，保留此前阶段，再按原间隔结算失败。
运行故障暂停会阻止后续计划执行；结算出的 next_run_at 不解除暂停。
结算重试保留延期结果，只重试计划写入，不重复执行已经返回的周期函数。

周期任务应保存游标/待办，捕获 `RateLimitDeferred`，或检查子 `process_url` 的 `deferred` 后返回自己的周期延期。
例如把浮点限速时间向上取整：

```python
from math import ceil
from site_package_sdk import PeriodicResult, RateLimitDeferred

def refresh():
    try:
        # 执行可续跑的一步；成功进度写入 db。
        result = refresh_one()
    except RateLimitDeferred as exc:
        return PeriodicResult.deferred(
            "rate_limited", retry_after_seconds=max(1, ceil(exc.retry_after_seconds)),
        )
    if result.outcome == "deferred":
        return PeriodicResult.deferred(result.reason_code, retry_after_seconds=result.retry_after_seconds)
    return PeriodicResult.completed()
```

## Package Frontend

页面建议、本地数据约束和设置生效统一见
[设计原则 §6](../scripts/site_packages/knowledge/script-design-principles.md#6-前端)，此处不维护第二份规则。

在源码根写 `frontend.json`，只配置 `name`、`static_root` 两个字符串：

```json
{"name":"workspace","static_root":"frontend/dist"}
```

宿主从精确源码解析 registration；缺少该文件表示没有 frontend。名称与静态目录必须符合安全路径规则，不在 prepare 中动态注册。
构建在 Authoring 阶段完成，产物进入 candidate。通过构建配置、相对路径或 `__SITE_AI_FRONTEND_BASE__/` 占位符，
将包内资源指向本次 revision 的目录；activation 按精确 revision 替换占位符并物化浏览器目录。
宿主不对 HTML、JS、CSS、JSON 等文本做 URL 正则扫描；发布仍检查路径边界、普通文件及保留路径，顶层 `_rev`、`_action`、`_read` 不可占用。

`--api frontend` 提供精简契约。GET/HEAD `/frontend/{name}/_rev/{revision}/_read/{path}` 调用
`frontend.read(path=path, query=dict[str,str])`，重复查询参数保留末值。返回 `RenderResult.html/json(...)`
或 `RenderResult(body=bytes, media_type=...)`，可直接读业务表和 `archive.read_artifact(id)`，不需要伪造 Capture。
该入口仅执行本地读取，不修改数据或发起网络；返回 404 表示缺失，错误状态不能用占位内容冒充成功。
业务操作使用下述 POST action。两种入口均在 package 当前 revision 中按 SDK 阶段提交。
前端 CSP 允许本地脚本、同源连接、data/blob 图片和本地/blob 媒体；JavaScript 放入独立 `.js`，不使用内联脚本。

```python
# frontend.py
from site_package_sdk import FrontendActionResult

def refresh(payload) -> FrontendActionResult:
    return FrontendActionResult(payload={"received": payload}, status_code=200)
```

浏览器 POST `/frontend/{name}/_rev/{revision}/_action`，body 为 `{"action":"refresh","payload":{}}`。
宿主直接调用 `frontend.refresh(payload=...)`，不经过 Router；payload 与示例结果都必须是严格 JSON。
完整的同源调用示例（占位符包含末尾 `/`，响应正文就是 action 的 JSON payload）：

```javascript
const base = '__SITE_AI_FRONTEND_BASE__/';
async function action(name, payload = {}) {
  const response = await fetch(base + '_action', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action: name, payload}),
  });
  if (!response.ok) throw new Error(`Action failed: ${response.status}`);
  return response.json();
}
```

入口校验当前 revision，旧页面不能驱动新代码；package frontend 与 operator console 同源，只适合可信运维页面。

## 查阅源码和业务观察

`python3 "$AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL"` 支持以下子命令。

| 子命令 | 用法 |
|---|---|
| `source FILE` | Python 定义和行号。`--symbol Class.method` 定位方法，`--lines` 看原文件行，`--diff` 对比工作区和已发布基线。各视图支持 `--start` 和 `--limit`，长行回原文件核对 |
| `sample --sql 'SELECT ...'` | 只读查询默认显示五行，适合按主键查样本、查分组计数。长值截短，完整结果用 psql 查看 |
| `changes --sql 'SELECT ...'` | 已积累多次观察后，按实体比较连续两次实测值。默认分析 1,000 行，最多 10,000 行。`has_more` 表明还有未分析行 |

首次生成用隔离 sandbox 检验受控样本和重入。历史工具提示仅在已有发布版的专用包复用或修复时，放在共同提示之后、任务 JSON 之前。
同一绑定的扩展会按当前发布 OID 定位成功工作流。`release_workflow.later_get_sample` 从最近五条 GET 中选取完成时间晚于该工作流更新时间的 ID。
这组线索不代表全部新增覆盖，空列表也不能排除新证据。

例如业务表保存每次复查时，可按以下方式提供身份、真实观测时间、可选的版本键和本次要比较的字段。

```sh
python3 "$AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL" changes --sql '
  SELECT item_id AS entity, checked_at AS observed_at, revision AS version,
         price, body_hash
  FROM item_checks ORDER BY item_id, checked_at'
```

使用稳定、非空的标量键，每个实体的观测时间必须严格递增。`pairs` 是可比较的相邻观测对数，`unchanged` 只看选中字段。
字段的 `changed` 统计全部变化，`only` 统计只有该字段变化的次数。指定版本键后还会统计回到历史版本和所选字段全相同却换版的次数。
这些计数只能提示复核，未选字段也可能解释版本切换。JSON 按数据库返回文本比较，长正文宜选内容摘要。
若表只记录变更、覆盖旧值或只保留最新时间，就无法据此计算真实复查中的不变比例。没有可比较的观测对时返回 `insufficient_history`。

## Authoring、Notes 与自动发布

Authoring 使用正式数据库 SQL、原 packfile、只读源码/SDK/知识、可写 candidate 及真实网络能力。
其直接 SQL 提交和外部效果可早于脚本发布。验证失败不会撤销这些效果。已有 URL/Capture 是观察证据，不是完整站点范围清单。
先完成小而完整的路径，再按证据扩展；每次结构性修改运行 `python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL"`。
目标 package 由宿主通过 `AICHIVER_TARGET_PACKAGE_ID` 提供，不需另传参数。工具检查普通固定文件、
frontend descriptor 与实际静态资源、非零 package 的 `SITE_NOTES.md`，不导入或执行包。
无参数或 `--check` 还按实际 SDK 签名绑定可静态识别的直接调用，错误附文件、行号和预期签名。
回滚和快照验证共用此预检。动态展开、同名遮蔽、参数值与运行分支仍需实测，语法错误按实际导入路径报告。
`--api site lifecycle db` 合并模块语义、签名和关联记录。按符号查询或加 `--detail` 查看细节。
`--validate` 与提交验证共用报告，成功与失败均保留阶段、耗时、SDK 总计及 prepare/trial 各阶段计数，
失败另有错误与包内 traceback。SQL 回滚生命周期检查不能证明真实提交后的持久性和调度重入；计数也不能证明业务覆盖。
作者可用 shell/Python 自测解析、存储和幂等性，
宿主负责真实导入、lifecycle validation 和 Repair。非 Package 0 候选根目录必须有 `SITE_NOTES.md`
（实体与身份、存储图、发现与复查、假设与断言、已验证与未验证、设计原则逐节审查）；截图与探测输出写入
`$AICHIVER_EVIDENCE_DIR`，不进入 package。创建或复用 package 的 submit 可用 `bind_apexes` 声明同一业务的其他注册域，
宿主规划为仅含 `apex_domain_id/from_package_id` 的 `authoring_workflows.apex_bindings`，缺失主域先独立登记为默认 Package 0 身份；
activation 再逐项核对后绑定，API 展示的域名由当前主域表关联取得，详见[运行合同](site-ai-package-runtime-contract.md#drain更新和取消)。

adapter/model/effort 来自每次调用前读取的已保存场景策略；repair turn 续接同一 provider session 时只收到场景说明、终止合同与包含当前验证反馈的
TARGET CONTEXT。反馈是脱敏、限长后的错误类型和消息，脚本失败另附只含包内帧、路径相对候选根的 traceback（约 4 KB）。
生成和提交证据共用主题、主域、操作、原始运行错误等任务事实。宿主在提交时将任务上下文、提交理由和本轮证据目录
保存为 `submission-COMMIT.json`；证据目录是本轮会话目录的引用，不是另建的内容快照。
任务详情按 job 与精确 commit 读取提交上下文和 `validation-NN.json`，服务重启后仍可恢复，不借用其他任务或实验轮次的证据。
宿主提供完整 UTF-8 工作文件 `$AICHIVER_GLOBAL_NOTES_PATH`，并管理共享 baseline 的审核和持久化。
只写可跨站或同类站复用的经验；具体 URL、ID、selector、字段答案和本次过程留在候选或调用证据中。
修改工作文件不授权未经审核的跨轮继承；只保留超出已有 prompt/docs 的经验，没有新经验时保持原文。
正式 AUTO/MANUAL 与实验控制器各自的持久化规则见[运维指南](operator-console.md#authoring-policy-与-global_notes)。
Notes 与 validation 和 activation 独立，`GLOBAL_NOTES.md` 不进入 package source。
只有工作副本变动时才在该 run 生成 `artifacts/global-notes-change.json`。其中保留提案前后原文、SHA-256、diff、可选的
`evidence/global-notes.md` 反例证据引用和哈希，以及自动写入、待审、冲突、审批或写入失败时的共享版本和处置历史。
人工待审队列仍在进程内，重启后可查存档。跨轮继承仍依赖轮末对整份笔记和证据的审核。

Candidate 是 Git 外普通工作目录，源码及发布资源由宿主提交为 Git commit。验证和发布固定到 candidate OID，修改 OID 后需要重新验证。
验证通过后自动发布， `site_ai_packages.current_commit_oid` 在 activation transaction 中切换；Git ref 只保留可达性，Runtime 从精确 commit export 加载。
Package 0 首次修复发布前使用应用部署源码，随后可沿同一流程原位修复。共享同一 package ID 的 apex 一起升级；需要独立演进时使用新 package。

当前入口示例见 [Package 0 router](../scripts/site_packages/0/router.py) 与 [lifecycle](../scripts/site_packages/0/lifecycle.py)。
类型与能力见 [SDK exports](../src/site_package_sdk/__init__.py)、[当前调用](../src/site_package_sdk/current.py)、[results](../src/site_package_sdk/results.py)。

平台数据库由当前代码创建，修改 schema 后重建，创建后不随意修改平台定义。生成脚本及生成过程中的工具调用
不得删除、重命名或修改主项目创建的表、列、约束、索引及所属序列；package 可管理自己的业务表。受保护的平台表名
由代码根据 ORM metadata 生成，注入现有 prompt，不维护手写清单，也不新增 SQL 权限拦截。
