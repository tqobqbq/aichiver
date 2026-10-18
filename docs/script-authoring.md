# Site-AI Package 编写指南

Package 是完整、fully trusted 的 Python 包，业务模块、SQL、解析器和静态资源由作者组织。
先读 [quickstart](site-ai-authoring-quickstart.md)，再按具体问题查本文与 [Runtime 契约](site-ai-package-runtime-contract.md)。
设计偏好统一维护在[站点脚本设计原则](../scripts/site_packages/knowledge/script-design-principles.md)，
由程序原样注入生成和修复 prompt；本文仅解释接口与运行方式。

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

`select(url, function_name, kwargs)` 根据 URL 选择合适对象，并直接返回同步方法调用结果。入口参数一律按关键字传递。
业务可自写对象，也可扩展 `DefaultSiteScript`；签名以 [SDK 实现](../src/site_package_sdk/site.py) 为准：

| 方法 | 返回值 |
|---|---|
| `can_admit_url(url)` | exact `bool` |
| `process_url(request)` | `ProcessUrlResult` |
| `capture_url(url, *, method="GET", body=b"", ...)` | `CaptureRef`，或不抓取时返回 `None` |
| `render(url, capture)` | `RenderResult` |

`request` 是宿主构造的 `ProcessUrlRequest`，包含 URL、URL ID 和 apex identity。
处理结果使用 `completed()`、`skipped(reason_code)` 或 `deferred(reason_code, retry_after_seconds=...)`。
页面 reward 观察通过 `urls.stage_page_reward_observation(...)` 单独提交，不作为 `completed` 的参数。
`page_reward` 仅可用于 completed，省略或使用有限的 `0..1` 数值；`None` 不是 process_url 的成功结果。

`completed()` 表示处理成功，不要求抓取 selected URL 的 HTML 壳：脚本可以只请求业务 API、解析并存入业务表。
processing 与 selected GET 的 fetch observation 相互独立。`urls.stage_fetch_observation(response)`
只用于实际发出的 selected canonical GET，必须保留真实请求身份；不能改写另一 API 响应的 URL 来冒充。

默认 process hooks 依次执行构造请求、fetch、postprocess、decode/parse、page-value、discovery 和 archive。
每个脚本对象持有自己的 `HookChain`，可按证据替换、增删 hook。hook 签名为 `hook(script, state)`，
返回 `UrlProcessState` 继续，或 skipped/deferred 提前结束；
默认脚本在完整执行后返回 completed。替换 response 使用 `state.replace_response(...)`，同时使派生解析结果失效。

## 常驻进程、统一 SDK 与事务

每个 package 有一个常驻脚本进程（Cell），加载一个 exact source revision 后依次执行该 package 的 Router、Frontend、
Periodic 调用；同一 package 的调用按到达顺序排队，一次只执行一个。Cell 会被复用，直到宿主因 LRU、drain、
revision 变化、取消/超时或崩溃将其结束。共享资源在宿主，脚本通过 SDK 使用。运行期 package 代码确定性执行，不调用 LLM。
返回值使用 builtin 和 `site_package_sdk` 值；宿主无法导入 package 自定义类，返回这类对象或 handler、Session、文件等
活对象会使本次调用回滚。

没有 `ctx`。宿主能力全部是 SDK 模块函数，自动作用于当前调用：

| 模块 | 用途 |
|---|---|
| `db` | `execute`、`scalar`、`scalars`，使用本次根事务 |
| `http`、`browser` | 获得 `FetchedResponse` |
| `archive` | `store(response, if_changed=...)`、`read`、`store_artifact(data)` 字节归档与 `read_artifact(artifact_id)` 离线读回 |
| `urls`、`packages` | URL 提交、状态更新、fetch observation 和目标 package admission |
| `learning` | page/link prediction 与 lineage；模型更新由宿主拥有 |
| `periodic` | 定时注册 |
| `current` | 本次调用的 `scratch()`、`resources()`、`deadline()`、`remaining_seconds()`、`package_id()`，不经过 RPC |

站点身份来自参数：`ProcessUrlRequest` 带有 URL、URL ID 与 apex，admission 的 URL 自身包含 apex。

统一 SDK 的远程函数采用 `f = expose("name")` 声明，宿主注册同名实现。导入 SDK 不连接或通信；Cell 启动时绑定本进程的
RpcClient，每次调用开始时绑定本次调用，真正调用时才通过 Pipe 发送方法名和参数。package 直接导入 SDK，不需要逐脚本注册
或编写通信代码。不生成 `.pyi`，模型根据 SDK 模块说明、对应宿主实现的签名/docstring 与本文使用能力。
接口返回普通数据，不返回数据库连接、Session 或 browser。默认 hooks、解析和 Template Tree 等纯计算仍在脚本本地执行；
批量能力优先一次提交，减少 RPC 往返。

```python
from site_package_sdk import db, http

response = http.get(url, timeout_seconds=20)
count = db.scalar(
    "SELECT count(*) FROM my_entries WHERE category = :category",
    {"category": category},
)
```

### 跨调用状态

常驻 Cell 中，模块级对象（常量、单例及其属性、`lru_cache`、类属性）在同一 Cell 的所有调用之间存活；它们不是宿主传入的，
只是还留在进程内存里。规则：模块全局只能放删除后不影响任何结果的东西，因为任何调用都可能落在新启动的 Cell 上，
validation 也总在一次性进程中运行。

- 可以：编译好的正则、常量表、包内静态配置、site 单例及其构造时建立的 hooks/pipeline、纯函数的有界缓存、
  从 `current.resources()` 读出且不会被改写的只读数据。
- 禁止：保存本次调用的数据（请求、响应、数据库结果副本、随调用增长的“已见 URL”集合等）、在单例上保存本次状态、
  自建 HTTP client、数据库连接、浏览器或线程池、修改 cwd、环境变量、`sys.path`、全局 socket timeout、logging 配置
  或给第三方库打补丁。

调用结束后仍在运行的线程或任务再调用 SDK 会直接报错，不会作用到下一个调用。在调用内另起线程使用 SDK 时，
用 `contextvars.copy_context().run(...)` 启动线程目标函数。

HTTP GET 接受 `headers`、`cookies`、`timeout_seconds`、`proxy_url`；POST 还必须传
`body: bytes`，可传 `content_type`。查询参数编码进 URL；接口不接受 requests 风格的
`params`、`json` 或 `timeout`。`FetchedResponse` 提供 `body: bytes`、`status_code`、
`content_type`、`headers`、`requested_url`、`final_url`，以及获取完成时间 `finished_at` 和耗时 `elapsed_ns`；解析 JSON 使用
`json.loads(response.body)`，不是 `response.json()`。完整实现见
[HTTP transport](../src/aichiver/infra/http.py)。

SDK HTTP 对宿主限速进行可取消等待；等待时长无法容纳在本次调用剩余 deadline 内时，抛出
`from site_package_sdk import RateLimitDeferred`，延迟在 `exc.retry_after_seconds`。
脚本应保留可续跑进度，并在适当的调用边界返回延期结果；不要把限速误记为源内容消失或抓取成功。
`http.get/post`、`browser.fetch`、`DefaultSiteScript.capture_url` 和默认 fetch hook 的 `FetchRequest`
均支持 `proxy_route="NAME"`，从宿主同一代理池解析名称；`proxy_route="direct"`
明确直连并忽略环境代理。不传代理参数也直连；`proxy_route` 与 `proxy_url` 不能同时传入。

SDK 模块内部就是显式声明，导入时不通信：

```python
# site_package_sdk/http.py
from .rpc import expose

get = expose("http.get")
post = expose("http.post")
```

package 也可 `from site_package_sdk import expose` 后声明 `fetch = expose("http.get")`，为已有宿主接口取本地名字；
它不会在宿主新建实现。通常直接导入现成模块即可。

每次调用在宿主建立独立数据库 Session 和 root transaction，`db` 使用它；字符串 SQL 使用 `:name` 参数，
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

函数正常返回且结果可序列化时，宿主先取得冻结返回值，再裁决 COMMIT，然后返回结果；completed、skipped、deferred、render 都遵守此规则。
调用或返回值序列化异常使 root transaction ROLLBACK。业务结果和 HTTP status 不决定事务是否提交。
未处理的线上任务错误随后触发[整站暂停与 LLM 诊断](site-ai-package-runtime-contract.md#运行错误处置)，
LLM 可提交修复，或在诊断 schema 允许时以 `resume` 和依据明确恢复未修改的原发布版；普通生成和候选验证修复不接受 `resume`。
宿主负责 root transaction，`db` 不提供 commit/rollback 方法。网络、文件、sequence、subprocess 和额外数据库连接的效果不随回滚撤销。

`current.scratch()` 是本次调用的临时目录，调用结束即删除；`current.resources()` 是按 package 持久化的可写目录。
提交源码中的 `resources/` 是不可变发布资产；可变文件写入 `current.resources()`。包自行处理这些文件的并发写入、原子替换、迁移和恢复。
通过 prompt 约定使用 SDK，不新增权限或安全校验。包仍可以使用内部库、数据库、网络和普通 Python 能力；
SDK、静态文件检查和 validation rollback 都不是安全边界，绕过 SDK 的额外效果不纳入受管理资源的清理保证。

外部停止排队中的调用时直接将其移出队列；停止运行中的调用会拒绝它的新 SDK 操作，并立即向该 Cell 的进程组发送 SIGTERM，
必要时升级到 SIGKILL，同 package 后续调用由新 Cell 执行。不要依赖脚本的 finally 完成宿主资源清理。
宿主同时负责取消本次数据库和 browser 操作，其他 package 的调用继续执行。
同步 HTTP 已经阻塞的 I/O 需要先返回或达到其有界阶段 timeout；进程退出不等于 HTTP 操作已结束。
宿主等受管理操作退出、回滚未提交事务并清理资源后才报告停止完成；清理失败返回错误。
已提交效果保留，已发送请求无法撤回；失败响应不证明上次操作没有发生。

## 发现、存储与 Render

先使用当前 Capture 和有代表性的现场证据，再补齐不同内容族、分页、实体关系、更新语义与停止条件。
`http`/`browser` 返回 typed `FetchedResponse`；HTTP status 是否有业务价值由 package 决定。
默认 HTML discovery 解析 final URL 与有效 `<base>`，把整页 `HtmlLinkReference` 一次交给 `urls.submit_discovered_html`。
该路径统一执行去重、按目标 package 批量 admission、learning 和持久化；需要自定义提交时使用 `urls.submit/submit_many`。
Learning 特征使用默认提取器或正式 family/channel 编码，`FeatureVector` 不接受任意整数编号；页面与链接特征不能混用。
URL score 更新使用 `get_states` 与 `update_scores(expected_score_version=...)`；遇到 `UrlScoreConflict` 使用其 current state。

稳定、可查询的实体和关系优先放紧凑 SQL 表。源原生 bytes 使用 Artifact/Capture，同一内容只保存一次，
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

`archive.store(response, *, if_changed=False)` 将 `FetchedResponse` 交给宿主唯一 writer。在获取后可使用
`response.with_content(body=..., content_type=...)` 转换保存表示，无需手工构造 Capture ID 或时间。
调用始终返回 `ArchiveStoreResult(capture, created)`。默认无条件创建 Capture；`if_changed=True` 比较同一请求的
规范化 bytes、Content-Type、status 和 final URL，完全相同时复用已有 Capture，不生成新 capture time。
默认 archive hook 使用条件写入；网站的语义去重仍由包负责。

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

Render 同样是普通调用，正常返回时提交其数据库事务；不要假定 GET/render 自动只读或 rollback-only。

## Lifecycle 与 Periodic

`prepare()` 幂等安装或更新包的数据、自建业务表 schema、schedule；`trial()` 检查当前候选。两者同步执行，必须返回 exact `None`。
宿主对精确源码启动独立 validation 进程，真实导入全部存在的固定模块，在同一 root transaction 中执行 `prepare → trial → ROLLBACK`。
activation 另起进程运行 `prepare`，成功后连同发布状态提交。两阶段都可能重新运行 prepare，外部效果仍需按可能重派设计。
activation 不为验证而额外导入 frontend/periodic；`prepare` 需要的代码由 lifecycle 显式 import。

`trial` 应用代表性输入执行实际解析、PostgreSQL 写入、读回和重复观察断言，覆盖关键内容、关系与幂等性；
表存在性检查不能替代这条路径。直接使用宿主管理的 PostgreSQL 事务，无需另造 SQLite 适配层或测试专用存储。
作者通过独立连接自测时可显式开启事务并在结束时回滚；这与禁止提交或回滚宿主 `db` 根事务不同。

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
宿主在提交前验证返回类型；异常或无效返回值回滚本次业务，再按原间隔结算失败。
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
业务操作使用下述 POST action。两种入口均在 package 当前 revision 的普通事务中执行，正常返回提交。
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

检查前端时使用实际物化后的路径和浏览器可见结果；语法检查或直接调用 Python 函数只验证各自的局部。
`--api frontend.materialize_frontend` 给出实际物化函数的签名、导入路径和临时目录用法，无需读取实现。
该函数只转换静态文件；若 read/action 使用替身，明确尚未验证的宿主连接。
入口校验当前 revision，旧页面不能驱动新代码；package frontend 与 operator console 同源，只适合可信运维页面。

## Authoring、Notes 与审核

Authoring 使用正式数据库 SQL、原 packfile、只读源码/SDK/知识、可写 candidate 及真实网络能力。
其直接 SQL 提交和外部效果可早于 package review；Reject 不撤销这些效果。已有 URL/Capture 是观察证据，不是完整站点范围清单。
先完成小而完整的路径，再按证据扩展；每次结构性修改运行 `python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL"`。
该工具检查普通固定文件、frontend descriptor 和 Python 语法，不导入或执行包；
作者可用 shell/Python 自测解析、存储和幂等性，宿主负责真实导入、lifecycle validation 和 Repair。

adapter/model/effort 在服务启动时固定；repair turn 续接同一 provider session，并使用当前验证反馈。
反馈只包含脱敏、限长后的错误类型和消息，由 prompt 统一序列化；不提供未采集的 stage、frames 或多诊断协议。
宿主提供完整 UTF-8 工作文件 `$AICHIVER_GLOBAL_NOTES_PATH`，并管理共享 baseline 的审核和持久化。
只写可跨站或同类站复用的经验；具体 URL、ID、selector、字段答案和本次过程留在候选或调用证据中。
修改工作文件不授权未经审核的跨轮继承；只保留超出已有 prompt/docs 的经验，没有新经验时保持原文。
正式 AUTO/MANUAL 与实验控制器各自的持久化规则见[运维指南](operator-console.md#authoring-policy-与-global_notes)。
Notes 与 validation、package Accept/Reject、activation 独立；`GLOBAL_NOTES.md` 不进入 package source，不建立 notes manifest、hash 或版本表。

Candidate 是 Git 外普通工作目录，源码及发布资源由宿主提交为 Git commit。验证与审核固定到 candidate OID；修改 OID 后需要新的验证/审核。
Accept 后 `site_ai_packages.current_commit_oid` 在 activation transaction 中切换；Git ref 只保留可达性，Runtime 从精确 commit export 加载。
Package 0 随应用 deployment 更新。共享同一 package ID 的 apex 一起升级；需要独立演进时使用新 package。

当前入口示例见 [Package 0 router](../scripts/site_packages/0/router.py) 与 [lifecycle](../scripts/site_packages/0/lifecycle.py)。
类型与能力见 [SDK exports](../src/site_package_sdk/__init__.py)、[当前调用](../src/site_package_sdk/current.py)、[results](../src/site_package_sdk/results.py)。

平台数据库由当前代码创建，修改 schema 后重建，创建后不随意修改平台定义。生成脚本及生成过程中的工具调用
不得删除、重命名或修改主项目创建的表、列、约束、索引及所属序列；package 可管理自己的业务表。受保护的平台表名
由代码根据 ORM metadata 和迁移表生成，注入现有 prompt，不维护手写清单，也不新增 SQL 权限拦截。
