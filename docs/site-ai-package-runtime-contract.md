# Package Runtime 合同

本文定义当前 package 的执行、资源和事务边界。[架构](architecture.md) 描述应用组合，
[编写指南](script-authoring.md) 描述站点实现，
[重构执行方案](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md) 保存设计决定与验收要求，
[第二次精简审计](2026-09-24-second-simplification-audit-and-decisions.md) 记录历史修订。
本文与[常驻脚本进程与无 ctx SDK](2026-10-07-resident-cell-runtime-design.md) 保持一致；功能、完整测试门和性能证据单独记录。

## 唯一 Runtime 与固定入口

一个单 worker `serve` 进程的 `AppResources` 拥有唯一 `PackageRuntime`。resident coordinator、HTTP routes、
workflow 共用它，在线 CLI 只请求窄 operator HTTP API，不创建自己的 Runtime。

模型回合内的候选工具 `--validate` 按需运行，保留短命独立 Runtime/Engine/HostResources，真实执行 import、prepare、trial
并回滚根事务。它与提交后的 exact-commit validation、activation prepare 分别覆盖不同阶段，不互相替代。
工具不持有第二个 coordinator 或 learning model，资源统一属于需要比较方案并验证的架构调整。

| 源文件 | 入口 | 加载与执行 |
|---|---|---|
| `router.py`，必需 | `select(url, function_name, kwargs)` | Cell 启动时导入；选择 package 内对象并直接执行 |
| `lifecycle.py`，必需 | `prepare()`、`trial()` | exact commit 的一次性 Cell；两函数必须返回 `None` |
| `frontend.py`，可选 | 调用指定的公开模块函数 | 首次使用时在 Cell 内导入 |
| `periodic.py`，可选 | crawl plan 指定的公开模块函数 | 首次使用时在 Cell 内导入 |
| `frontend.json`，可选 | `name`、`static_root` 字符串 | 从 immutable source 解析 frontend registration |

普通调用形态为：

```python
result = runtime.call(
    package_id,
    "router",
    "process_url",
    {"request": request},
    url=request.url,
)
```

`entry` 允许 `router`、`frontend`、`periodic`，以及宿主内部用于批量 admission 的 `admission`；函数名必须是公开
Python identifier。router 的 `url` 用于选择内部实现；实际方法所需参数仍须放入 `kwargs`，入口参数一律按关键字传递。
frontend/periodic 直接执行 `getattr(module, function_name)(**kwargs)`；绑定 apex 的 periodic plan 传入 `apex_id`。
业务调用处检查并消费自己的返回值。

入口可为同步函数或协程；宿主等待协程结束。package 可以自行组织类和相对模块；`DefaultSiteScript` 是便利实现，不是强制基类。
[源码示例](examples/route-package-tree.md) 展示完整固定入口。

## Source identity 与验证

Package 0 从 `scripts/site_packages/0/` 加载，随 deployment 发布，首次原位修复发布前 revision 为 `deployment`；
Site-AI workflow 不修改该目录，也不创建或删除 Package 0。
非零 package 共用 bare `packages.git`，current source 只由数据库 `site_ai_packages.current_commit_oid` 决定。
`authoring_workflows.candidate_commit_oid`、验证 和 activation 绑定 exact commit。

job refs 与 immutable package revision refs 只维持 Git 对象可达性。commit-addressed source export 可从该 commit
重建；导出、验证和 Runtime 使用同一个 `RuntimeSnapshot` 值类型。Frontend bytes 在发布时物化，请求路径不会自动补建
缺失的 browser tree；只保留 current 文件，更新期间仍保留原 current。不存在另一份 current pointer 或 package digest。
一个 Cell 从启动到结束始终加载同一 revision。revision 只在启动 Cell 时解析：activation 与删除都在 drain 内进行并退役 Cell，
之后的调用才加载新 revision。

验证先检查 source root、必需固定文件和存在的可选固定文件为普通路径，
然后在一次性 Cell 真实 import router、lifecycle 及存在的 frontend/periodic，执行 `prepare → trial`，两个入口均返回 None。
Python 语法由实际导入路径检查；不递归编译未使用的 `.py` 文件。
`frontend.json` 存在时解析 `name` 和 `static_root`，并复用发布物化逻辑检查静态目录、index.html、保留路径和资源编码；
缺失表示不注册 frontend。结构检查不执行候选代码，也不写入发布目录。

平台表定义由当前代码创建，修改 schema 后重建。生成脚本和工具不得删除、重命名或修改主项目表结构
（包括列、约束、索引与所属序列）；当前表名由 metadata 自动注入 prompt。package 可管理自建业务表。

package 可以直接 import 标准库、第三方依赖和 `aichiver.*`。推荐通过 `site_package_sdk` 使用稳定接口；内部导入
由 package 自行承担变更成本。平台不建立 AST import 闭包、静态签名适配或逐文件注册表。

## 常驻 Cell 与共享资源

每个 package 至多一个常驻 Cell，加载 exact source revision 后运行一个事件循环。
`router.py` 的 `PROCESS_URL_CONCURRENCY` 为正整数，默认 1；宿主按 FIFO 启动至多该数量的 process_url，
其余保留在宿主队列；periodic 与 frontend action 独占执行。后到写调用不能越过已经等待的队列头；
即使 process_url 尚有空位，也不跳过前面的独占写调用。render、admission 与 frontend.read 是只读入口，不进入写队列，
可与该 package 的任何调用并行，约定只读取数据；lifecycle 使用一次性 Cell。调用取得执行位时读取一次路由状态，
只读入口在 waiting 状态仍可执行。
`timeout` 从取得执行权开始，可选 `deadline_monotonic` 包含排队时间。Cell 总数软目标默认 16，
只按 LRU 退役空闲且队列为空的 Cell。drain 阻止新写调用启动、释放排队调用并等待全部在运行调用退出；
等待写调用期间的只读入口例外见下文“Drain、更新和取消”。
协程优先协作取消；只有无响应、崩溃、drain 和关闭时结束 Cell。空闲 Cell 的监督线程不轮询；`current.scratch()`
首次使用时才创建目录。

模板进程是全新解释器，预加载 runtime、SDK 与常用依赖后冻结 GC，只负责 fork，从不执行 package 代码。
Cell 把字节码写入宿主的 `runtime/pycache` 目录（`sys.pycache_prefix`），export 树保持与 Git commit 一致；
丢弃 export 时一并清理其缓存。

| 所有者 | 资源 |
|---|---|
| AppResources | leadership、Runtime、coordinator、Engine/session factory、HTTP transport/连接池、browser 管理器、LocalArtifactStorage、模型/checkpoint、workflow、authoring |
| 模板进程 | 预加载的 runtime/SDK 代码页，由所有 Cell 写时复制共享 |
| Cell | 一个 immutable source revision、模块与单例、纯计算、SDK RpcClient |
| 宿主每个并发任务 | 独立 Session 与阶段控制、cookie、browser context、operation context、deadline/cancellation；所属调用汇集 discovery 数据 |
| 一次入口调用 | 临时 scratch 目录，子任务共用，调用结束后删除 |
| package | source 之外的持久 `current.resources()` 目录 |

资源只由宿主持有；Cell 通过 RPC 使用，不复制或跨进程直接操作已打开的 Engine、HTTP client 或 browser。
连接池全局复用，Session、cookie 和 browser context/page 按任务隔离；Session 只在数据库操作需要时取得连接。
调用结束清理 scratch；`current.resources()` 不随调用结束或 validation 回滚删除，package 自行管理该目录的并发写入、原子替换和恢复。

没有 `ctx`。宿主能力全部是 SDK 模块函数：`db`、`auth`、`http`、`browser`、`archive`、`urls`、`learning`、`periodic`、
`packages`，自动作用于当前调用；`current` 在本地提供本次调用的 `scratch()`、`resources()`、
`deadline()`、`remaining_seconds()` 与 `package_id()`。主域黑名单由宿主路由、准入与调度统一处理，没有 SDK 匹配接口。
普通运行按 SDK 阶段提交；相关业务 SQL 用 `db.transaction()` 分组。
块内仅允许 SQL，不嵌套；HTTP/archive 等在块外调用，不发送原始事务控制 SQL，也不关闭宿主 Session。
所有 live 入口获得完整调用作用域，render 也不具有独立的只读事务。站点身份来自参数：`ProcessUrlRequest` 带有 apex，
admission 的 URL 自身包含 apex。`learning.status_lineage()` 只含 `decision_policy` 与不可变 `keyword_matcher`，
由宿主 `OperationLearning` 在本次 operation 首次读取时缓存，下一次 operation 重新取得快照；不附带各模型 family 的状态表。
同步和异步 SDK 每次请求均经过宿主，重复读取也不能绕过 `db.transaction()` 的 SQL-only 限制。

Cell 中的模块级对象在同一 Cell 的调用之间存活，只能作为删除后不影响结果的缓存：不能保存本次调用的数据、在单例上
保存本次状态、自建 client/连接/浏览器/线程池，或修改 cwd、环境变量、`sys.path`、全局 timeout、logging 和第三方库行为。
任何调用都可能落在新启动的 Cell 上，validation 也总在一次性 Cell 中运行。

宿主以 `@register("name")` 注册普通函数，统一 SDK 以 `f = expose("name")` 声明代理。`expose` 不向宿主重复注册，
SDK 导入不通信；Cell 启动时绑定该进程 RpcClient，每次调用开始时把调用令牌放入 ContextVar，结束时清除。
每个请求都带令牌，宿主只接受当前调用的令牌；调用结束后仍在运行的线程或任务再调用 SDK 会在本地直接报错。
宿主按方法名查表并传入 args/kwargs；learning、HTTP 配额和跨 package admission 等宿主内部服务直接调用，不按名字二次转发。
SDK 模块说明、宿主函数签名和 docstring 提供模型接口信息，不生成 `.pyi`。这是一套统一函数调用协议，不建立远程对象系统。
`db.execute` 返回已物化的 `{rows, rowcount}` 字典，`db.scalar` 返回单值、`db.scalars` 返回 list；
结果对象与数据库连接留在宿主，更多示例见[编写指南](script-authoring.md)。

`http.get_rate_limit(apex_hostname)` 返回按主域归一化的共享限速策略、计费单位及当前使用量；
`http.set_rate_limit(apex_hostname, windows)` 设置 `(duration_seconds, capacity)` 窗口，`None` 恢复部署默认。
所有窗口均须满足；document/无扩展请求成本为 10，已知静态扩展为 1。duration 为唯一正整数，capacity 至少 10。
普通运行中策略在本次 SDK 调用返回前提交；通常在 `lifecycle.prepare()` 幂等设置：validation 回滚，activation 提交。
`set` 内返回的 `get` 视图与原子 lifecycle 中的后续读取使用调用方 Session，可见本事务待提交的 override；
网络准入使用独立短事务，只在策略提交后采用新容量。配额视图与预约共用窗口过期规则：缺失或已到期的窗口显示
`used_cost=0`、`resets_in_seconds=0`，剩余额度取 `max(0, capacity-used_cost)`。
重复设置不重置已用额度。所有普通抓取和 SDK HTTP 共用此策略；不同主域各自计量。

宿主的 `http.request` 统一处理 GET、POST、HEAD、OPTIONS、PUT、PATCH、DELETE。
`http.get`、`http.post` 和默认抓取流程共用这条路径。HTTPX 编码查询参数和请求体，保留编码后的请求事实与原始响应字节。
只有 GET 和 POST 支持平台归档。其他方法可在包内使用，沿用相同的主域配额、Cookie 隔离和调用期限。

宿主在每次显式 HTTP 请求前默认独立等待 3–15 秒，采用截断幂律分布（密度与 `t^-1.2` 成正比）。
包可用 `delay_seconds` 指定非负秒数或提供无参采样函数。采样函数和自定义 aisolver 规则在包进程内执行。
宿主接收等待秒数，执行等待、PG 预约、发送和整页验证识别。自定义延迟不会跳过 PG 预约。
首次请求、跨域请求和包内动作通过 SDK 追加的请求都适用。并发任务各自等待，没有全局排队或最小发出间隔保证。
等待计入任务期限，尚未预约时取消不扣点。剩余时间不足以完成等待时抛出 `RateLimitDeferred`。

持久策略与窗口都引用 `apex_domain_id`。等待结束后按目标 URL 的主域预约 PG 配额，不能把入口页面的 ID 用于另一次 CDN 请求。
同一次请求的配额重查不重复抽取延迟，重定向沿用本次预约。随机等待和配额等待都不计入传输时长。
主域文本只在 `apex_domains` 保存。缺失身份通过独立短事务登记，随后业务和配额连接都能引用同一个已提交 ID，
不会相互等待未提交的同名主域。登记不准入 URL、不触发 authoring，默认 Package 0 身份可在 validation 回滚后保留；
限速策略仍随业务事务回滚，已经发生的配额预约仍独立提交。

账号使用 `auth.get_credentials(apex_domain_id, account_id=0)` 等整数接口，主键为主域 ID 和 `0..32767` 的账号槽；
槽位由脚本选择，与用户名无关，不另建账号别名码表。可使用 request 的既有 ID，或先调用 `urls.resolve_apex(url)`。
auth 自身不登记主域；账号与 Cookie 写入继续遵守普通 SDK 阶段或 validation/activation 的业务事务边界。

一条连接按 invocation/task/request 标识多路复用。独立读线程只分发消息；每个宿主任务在自己的线程中使用自己的 Session，
同步数据库和 HTTP 工作不阻塞 Cell 事件循环。脚本协程使用 `site_package_sdk.aio`，同步入口使用普通 SDK。
同包 admission 回调携带调用与任务标识，在原事务上下文中处理嵌套 SDK 请求；不把 package 模块导入宿主。
所有消息单次 pickle 编码，普通参数、SDK 值与 bytes 共用通道，不使用共享内存。
默认网页分析在宿主执行；站点自定义解析仍在脚本。Learning 调用宿主唯一的 CoordinatorLearningRuntime。
validation/prepare/admission 的 SDK 业务工作限定在入口任务，保留单一原子事务；中性主域登记及 HTTP 配额的独立事务如上。
日常采集子任务使用独立事务。

## 值边界与提交顺序

允许跨 Pipe 传递的 package 参数/返回值为 `None`、exact builtin `bool/int/float/str/bytes`，递归的
`list/tuple/dict`，以及 SDK 明确登记的稳定 value 类型，例如 `CaptureRef`、`ProcessUrlRequest/Result` 和
`RenderResult`。package 自定义实例、ORM object、client、文件、generator 等不能直接返回。

调用顺序固定为：

```text
宿主新建 RunScope / Session / context / 调用令牌
→ Cell 执行 package
  → 每个数据库型 SDK 调用返回前提交完整阶段（显式 db.transaction 块整体提交）
→ Cell 完整编码结果并通过 Pipe 传回宿主
→ 若 ProcessUrlResult 带 page，宿主执行通用分析并提交对应阶段
→ 宿主确认结束；异常只回滚尚未完成阶段
→ 清理本次运行并向调用方返回结果
```

不支持的值使调用失败，不能撤销此前已提交的阶段。wire 大小、深度和条目数有统一上限；它不为每个业务函数建立独立协议。
父进程不导入 package 的动态 namespace。

| 调用 | 正常返回 | 异常 |
|---|---|---|
| router 的 process_url/render、frontend / periodic | SDK 阶段提交；保留进度 | 只回滚未完成阶段 |
| admission | COMMIT | ROLLBACK |
| validation：`prepare + trial` | ROLLBACK | ROLLBACK |
| activation：`prepare` 与发布事实 | COMMIT | ROLLBACK |

表中描述调用方业务事务。中性主域身份登记和已预约 HTTP 配额不随该事务回滚，账号、限速策略、业务数据和发布事实仍由表中边界控制。

`completed`、`skipped`、`deferred` 都是正常返回，均提交 package 数据。`deferred` 由调用方安排重试：frontier 延后调度，显式请求保存下次执行时间并返回 pending。
HTTP 配额不足时，`process_url` 与 periodic 立即抛出 `RateLimitDeferred`，不占用 worker 等待。未捕获的限流在 Cell 往返中保留类型和重试时间，宿主转为对应的 deferred 结果；periodic 据此延期且保留原间隔，不暂停包或触发脚本修复。此前已提交阶段保留，未完成事务回滚。

默认 package 的 `process_url` 获取并保存原始响应，返回 `ProcessUrlResult.completed(..., page=response)`。
宿主消费可选的 `page: FetchedResponse`，完成解压/解析、页面特征与价值评估、网页及资源链接提交；
调用 Capture/URL 接口原本的宿主实现，沿用阶段事务与 admission。处理后清除 page，再向主流程返回最终结果。
已提交网页的标注抽样直接复用本次提取的正文与预测，保留 Capture 身份及当前版本校验。
没有 page 的专用脚本结果不触发通用分析，脚本自行完成所需业务与 SDK 提交。页面分析失败保留已归档原始字节。
宿主通用分析为固定顺序，与脚本侧保留的 HookChain 分开；状态码、空白/challenge 与标注证据门约束页面价值，
不自动关闭链接发现。页面类型判断以显式 `url_kind` 为准，仅缺失时回退 MIME。
宿主 discovery 的 DOM 解析与有界 learning 特征解析是不同步骤；后者在可识别的有界 HTML 内复用解析和词法工作，
不能把局部复用表述成全管线只解析一次。discovery 计数与标注抽样仍在调用正常结束且相关提交已确认后发布，不在每个中间阶段发布。

周期函数使用独立的 `PeriodicResult`：`None`/`completed()` 按固定 interval 结算，
`deferred(reason_code, retry_after_seconds=...)` 提交业务并把下一次运行设为完成时间加延期，保留原 interval，
不增加失败且清除旧失败信息。只有 `None` 或 exact `PeriodicResult` 是合法周期返回值，最终确认前校验；
异常只回滚未完成阶段。计划保留 schedule version CAS；写入或 COMMIT 失败返回 `settlement_failed` 并释放 reservation，
不在同次调用读回分类。是否仍到期由实际落库的 plan 决定，下一次到期时仍可能运行（至少一次）。
普通 rollback 不撤销网络、文件、sequence、子进程、额外数据库连接或 package resources 的效果。

## 阶段提交、至少一次与不确定提交

宿主按 SDK 操作提交 package 阶段，调用返回后再由调用处的独立事务更新 processing/schedule 等主流程事实。
阶段之间可能发生崩溃：package 数据已存在，后续处理或结算仍未完成。因此执行语义是至少一次，不能把重试视为
“上次没有发生”。package 自建表应使用站点原生 identity、唯一约束和幂等写法。
关联业务写入和进度放在同一个 `db.transaction()` 中；完整归档 helper 内的锁和写入不拆分。
validation 与 lifecycle 保持外层原子事务，内部 `db.transaction()` 只使用保存点，不提前提交。

COMMIT acknowledgement 丢失或进程在返回前退出时，调用失败不证明 package rollback。Runtime 不提供通用执行账本、
去重票据或专门的读回状态机；恢复复用各调用处下一次对自身业务事实的正常读取：

| 不确定位置 | 恢复方式 | 不能推断的事实 |
|---|---|---|
| frontier 后续结算 | 返回 `settlement_failed`、释放 selection；下轮正常扫描按实际落库的 `last_processing_attempted_at` 等事实判定资格，不在同次调用读回 | 任意 package SQL 或外部效果是否只执行一次 |
| periodic 后续结算 | 返回 `settlement_failed`、释放 reservation；按实际 plan 的下次到期时间调度，不读回分类 | package task 未产生效果 |
| 显式 Capture 请求 | 以已提交的请求状态为准；遗留 running 在启动恢复时改为 indeterminate，不自动重新执行 | 最终请求回执丢失意味着源站请求未发出或 package 数据未保存 |
| activation | 读取 exact current commit 与 job state | 仅凭 Git ref 或缓存存在即发布成功 |
| package 删除 | 读取 package 行是否仍存在 | 清理失败意味着数据库删除未发生 |
| frontend action | 只能按该 action 已有业务事实查验 | 响应失败意味着可以安全自动重发 |

frontier/periodic 由唯一 leader 写入调度事实，轮次 rollover 不做旧 round 的多字段 CAS 读回；
selected GET 的 fetch failure 仍保留四字段 CAS，不能与轮次状态的简化混同。不自动重发 frontend 写操作。

## Drain、更新和取消

`runtime.drain(package_id)` 将尚未开始的排队调用退回调用端，只等待已经开始的调用完成并清理，然后退役该
package 的 Cell，并持续保留 blocked 状态。等待期间仍有写调用在运行时，render、admission 与 frontend.read 可使用旧 Cell；
进入修改后不再调用旧脚本。
已有 package 的 authoring、activation、delete 复用此边界。

已有 package 的 change/reuse/repair 先持久化 writer 和 draining，旧调用结束后才进入 generating；持续持有 drain 到工作流结束。
路由由数据库中的 job 阶段和 package 故障状态派生，重启不丢失。普通更新的 失败或取消 释放 writer；运行错误暂停不因此解除。
activation 提交新 current 并解除故障暂停；退出 drain 后
下一次运行才按数据库事实加载 source。activation 不在旧解释器内 reload，也不混跑 revision。

activation 预先物化 已验证版本 的 frontend bytes；一次性 Cell 只运行 `prepare`，其宿主根事务内的 SQL 效果、
current commit、package/apex/job 状态和 frontend 发布事实同一 COMMIT。prepare 中注册的 periodic plan 同属该事务。
同一事务在 prepare 之后应用 job 的附加主域绑定（`authoring_workflows.apex_bindings`，提交时按当时归属规划）：归属未变的主域绑定到本包，
并结束其排队或等待中的 Discovery；迁出的包停用该主域的定时任务，不再绑定任何主域时一并停用包级定时任务；归属已变的项跳过并写入
resolution。计划只保存 `apex_domain_id/from_package_id`；缺失主域在提交规划时已经独立登记为默认 Package 0，
prepare 可以引用该身份，但不能假定尚未提交的目标包绑定已生效。从其他生成包迁移主域同样使用上述规则。
validation 运行全部固定入口的真实 import 和 `prepare → trial`。最终提交验证写入独立快照，作者工具的检查回滚根事务。统一报告包含 status、phase、
validation_scope、seconds、sdk_calls、各阶段计数 stages 和 error；失败仍保留已执行阶段，错误含限长包内 traceback。
应用数据库上的 trial 只使用真实在线或留存来源证据，不替换 SDK/传输或注入人工响应、故障和计数探针。
SQL 回滚不撤销中性主域登记、文件、网络与配额影响；夹具回放、故障注入和跨调用提交验证使用 `--api testing` 的独立可丢弃环境。
计数不能单独证明业务覆盖；rollback_lifecycle 不证明真实调用间的提交持久性与调度重入。
activation 只加载执行 prepare 所需的固定模块，不重复验证可选 frontend/periodic 入口；所需依赖由 lifecycle 显式导入。
frontend registration 从宿主解析的 exact snapshot 取得，发布事实也在宿主根事务内提交。

同步删除在 drain 后检查非 Package 0、无 current/pending apex 引用、无 enabled plan、无 unfinished job。
数据库删除提交后再清理 refs、可重建缓存和 resources。清理失败可留下残余文件，数据库仍是删除事实的唯一依据；
package 自建业务表不会被平台猜测性删除。

停止排队调用时直接移出队列。运行中取消先拒绝新 SDK 工作及提交，取消相应协程和宿主操作；
0.5 秒仍未响应则向 Cell 进程组发送 SIGTERM，按 shutdown timeout 收尾并在必要时 SIGKILL。
重启会中断同 Cell 的其他运行任务，保留排队调用；其他 package 不受影响。嵌套调用继承上层取消信号。
Pipe EOF、异常退出或无效消息同样进入本次调用的清理路径，并使该 Cell 退役。普通脚本异常不强制退役 Cell；
未处理的任务错误进入下述持久暂停与诊断流程，不能仅因 Cell 仍存活就继续任务。

宿主必须等受管理操作退出，再回滚未提交事务、关闭本次 browser context、归还连接和删除 scratch；清理完成才报告停止。
不能在操作仍使用 Session 时由另一线程强行关闭它。同步 HTTP 在发送、重定向、读取正文时检查取消，并约束各阶段 timeout；
已阻塞的 I/O 要先返回或超时，清理期间保持 stopping。它不提供整个请求严格墙钟截止或系统 DNS 的瞬时终止保证。
清理失败会传播错误，取消接口不能返回停止成功。
每次阶段提交与取消以同一运行状态裁决先后：取消先获准则禁止提交；阶段先提交则保留，后续仍可取消。
仅本次调用最终完成后，迟到的取消不再改变已确认结果。
提交回执不确定沿用已有业务事实恢复，不能推断 rollback。已发送的外部请求也可能在本地停止后才由对方处理。

每个 Cell 启动时建立独立 process group，可用时一并建立 cgroup，Cell 结束时回收整个已知进程树；调用期间启动的子进程
可能存活到 Cell 结束。这是可信代码的生命周期管理，不是权限边界。
不新增沙箱或权限校验；prompt 约定使用 SDK，绕过 SDK 的额外效果不纳入受管理清理保证。

## 运行错误处置

生产 Runtime 在最外层任务事务退出、释放 FIFO 执行位置之前，对未知脚本异常和进程崩溃发起诊断。
非零包将故障分类、调用的 entry/function、URL/URL ID、错误类型、消息、traceback、source revision 和可用的进程退出信息
保存到 `AuthoringWorkflow.runtime_error`，立即排队或合并到已有未完成 workflow。
保留首次错误证据，不受成功/失败次数阈值限制，也不消耗阈值自动生成次数。跨包调用错误若未被处理，随外层任务
进入诊断，避免另开诊断事务等待尚未结束的父事务；validation/prepare 的错误仍走候选验证和发布错误流程。
主动取消、drain、不可用或 revision 改变不触发新的运行错误诊断。

非零 package 设置 `runtime_paused=true`，故障只交给同目标包的 writer；没有 writer 时创建包级 repair。
apex 可作为诊断上下文，但不决定包级暂停或修复资格。所有绑定域名及无 apex 的定时任务都读取同一包状态。
所有包的已知网络错误（含 HTTP 读超时）和正文解压错误只结算本次失败。package 0 的未知脚本异常和进程崩溃
保存在 `runtime_failure_events`，按一小时窗口批量创建原位修复任务。
该表只服务默认包，不保存恒为 0 的 package_id。诊断证据流式按错误签名（异常类型与最内层帧）聚合，
每组保留计数、起止时间和两条限长 traceback 样本，全部事件可用证据中的 `evidence_query` 读取。
批次排队时由 writer 进入 waiting，drain 完成后进入 modifying；没有可用 apex 也能诊断。

暂停和诊断在独立短事务保存；已提交阶段保留，失败仅回滚当前未提交阶段，外部效果不回滚。
`timeout` 只预算取得 FIFO 执行权后的执行；`deadline_monotonic` 单独限制包含排队的整个调用，嵌套调用继承父取消。
排队时到期只释放/保留待办，不建立 Capture、失败计数或诊断记录。已开始脚本的执行超时会结算失败：
已有本次 Capture 标错并保留原始 Artifact；未归档则建失败 Capture（有正文则保留）；复用的历史成功 Capture 不改写。
主域 failure_count 由 receipt 结算一次，调用方不重复累计。运行时将执行超时作为 `timeout` 写入调用退出诊断日志。

LLM 获得实际错误后可以：

- `submit`：修复候选，沿 精确版本验证和自动发布流程 生效后解除暂停。
- `resume`：仅限尚未提交候选的运行错误诊断，说明原发布版无需改代码的依据，恢复同一个 current；候选修改丢弃，
  理由保存到 `LlmJob.resolution`。这不是跳过候选验证的发布入口。
- `refuse`：无法证明可修复或继续时保持暂停。provider 失败和取消 同样不解除故障暂停。

修复失败可经现有显式重试继续；重启、释放 drain 或一次 LLM 调用结束都不代表原错误已解决。

## URL、discovery、Learning 与 frontier

URL 使用唯一 `canonical_wire_url` identity。GET 的冷身份存入 `get_urls`，processing、fetch、suppression 和 score
保存在对应 state。默认 `process_url` 返回 `ProcessUrlResult`。completed 增加 URL 的处理完成次数，
同时观察到 HTTP 2xx 时才增加 apex success。站点处理失败增加 failure，
skipped/deferred/cancel 不增加这两个计数。计数与自动 authoring 判断在调用方同一短事务内、apex 行锁下完成。

自动策略默认使用 `5 * success + 1 * failure` 和阈值 `50,200,500`。只有自动创建增加 automatic count；人工 job
不消耗次数。已有未完成 job 或等待 package 更新时不重复创建。该阈值策略与上述立即运行错误诊断分开。

标准 fetch hook 只观察 selected frontier URL 的 canonical GET。成功观察在其 SDK 阶段保存；其他 URL、POST、
自建 client、browser 和后续解析异常不自动成为该 GET 的标准 fetch 事实。`urls.suppress/unsuppress` 各自按阶段提交。

selected GET 的 transport failure 独立保存，不随 package 异常回滚而丢失。Frontier 在选中 URL 实际调用前冻结
`last_fetch_attempted_at`、`last_fetch_success_at`、`last_http_status`、`last_fetch_error_kind`
四字段 baseline，用 `IS NOT DISTINCT FROM` 做 CAS：写新的 attempted/error、清 status、保留历史 success。
同次调用若先成功、后失败，且成功观察阶段的 COMMIT 已明确成功，baseline 推进到实际写入的成功四字段；
这样保留本次 success 并记录最后的失败，后续阶段回滚不撤销它。未经确认的 COMMIT 不推进 baseline，不能接受任意当前值。
process 同时失败时，fetch failure 与 processing failure 在同一独立短事务原子提交；caught failure 后返回 deferred
时，宿主只结算 fetch failure，不记 processing failure。baseline 已变则回滚该结算事务，不能覆盖并发新 observation。
普通 package 只回滚未完成阶段；四字段 CAS 只防止覆盖其他 fetch 写入，不负责确认 COMMIT 回执。

宿主 RunScope 暂存已确认的 transport failure，以私有 `CallObservations` 随结果或异常交给调用处；
[FrontierRunner](../src/aichiver/crawl/frontier/runner.py) 负责上述短事务。
processing/fetch 共同结算与 deferred 的 fetch-only 结算都直接写事实并 COMMIT；写入或提交异常时尝试 rollback，
返回 `settlement_failed` 并释放 selection，不附加 retry_after、不在同次调用读回确认，也不保证原 deferred 结果仍成立。
之后的正常扫描使用实际落库的 URL 事实判定资格，不建立 readback/recovery-blocked 状态机。COMMIT 回执丢失不证明没有写入，
不能据此按内存重放回执批次，也不承诺任意 package 效果只发生一次。
主动取消、drain、不可用及未开始执行的期限不新增 processing 结果，宿主已记录确认的 transport failure 时仅结算 fetch；
已开始执行后的期限耗尽按处理失败结算，并同时结算已确认的 fetch failure。
只有宿主明确确认 COMMIT 的成功事实才能推进本次成功 baseline。
请求参数验证、配额/RPC 失败、单纯取消或无响应的 hard kill 不成为 transport observation。
不确定结算按调用处上述规则释放，不借用 authoring 的 exact-job 读回分类或恢复阻塞。详见
[持久化决定](persistence-density-decisions.md#113-processingfetch-error-kind)。

默认 HTML discovery 一次提交整页链接，完成 canonical 去重、target admission、主题准入与抓取分层，
再统一持久化 URL。admission 按目标 package 分组：同 package 的整批 URL 一次回调到本 Cell，
由 router 逐个 URL 执行 `can_admit_url`；跨 package 每个目标 package 一次只读 `admission` 调用，不进入写调用的 FIFO，
目标调用有自己的事务。两者都要求每个 URL 返回 exact `bool`。

嵌套跨 package 调用只有 admission；它不等待目标 package 的写调用，因此不会在 FIFO 中互相等待，只在目标 Cell 尚未启动时
等待其启动。宿主不把黑名单主域的调用交给任何 package：路由把黑名单主域视为 unavailable，frontier 与 periodic 在选择时排除它们，
显式请求直接以 skipped 结束，admission 返回 false，package render 返回 404。

frontier 有两条 lane，同 URL 不同时排队和执行。new lane 只含从未处理过的已准入 URL，按 `(frontier_rank, url_id)`
取批，并每隔 `new_lane_restart_seconds` 从最佳 rank 重新扫描，使新发现的高层 URL 超过旧的低层 URL。
`frontier_rank` 在 URL 被发现时由准入理由决定并只取最小：0 为可信来源页（相关概率 ≥ `trust_value`）的链接，
1 为来源页参照分位 ≥ `admit_pct` 或关键词命中的链接，2 为显式提交及免费一跳，3 为随机探索。recrawl lane 是对已处理 URL 的
升序 ID 轮次，adaptive sweep 持久化 fixed tail、threshold、结构化 `urgency_policy_state` 和 cursor，低于阈值只跳过当前轮。
两条 lane 都有工作时约 `recrawl_share` 的派发来自 recrawl，空闲的 lane 不累积额度。
唯一 leader 在 dispatch 前 upsert/覆盖轮次；重启不扩大当前 fixed tail，policy 变化按新 round 处理。
轮次持久化不保留旧多字段 CAS/readback 状态机，selected GET 的 fetch CAS 则保持上述独立职责。

主题准入：来源页可信（相关概率 ≥ `trust_value`）或其参照分位 ≥ `admit_pct` 的网页链接直接准入；否则锚文本或 URL
命中主题词时准入；否则当前页自身是可信页的链接（rank 0）时，其链接获得一次免费一跳，该跳不再传递；
否则以 `exploration` 概率随机准入并记录 `admission_propensity`，其余链接不持久化。
已有 URL 再次被发现时准入只放宽、最佳来源分位只取最大、rank 只取最小。资源/附件要求来源参照分位分别过
`resource_pct`/`attachment_pct`，展示依赖不能授权附件。显式 `submit/submit_many` 不经过主题准入。

SDK `learning` 使用同一 Pipe 的只读预测与 lineage 请求；唯一可变模型和 checkpoint writer 位于应用进程。
宿主在 CPU 上计算多语种正文向量、词法哈希、六项标量以及标题与摘要、正文、锚文本、导航的单页特征。
三个 L2 正则逻辑回归共用这些特征，训练权重按主域页数平方根的倒数归一化。
D 学 strong 或 weak，C 只在相关页学习 strong，U 独立学习 discovery 是否 useful。每项分别跳过未知值。

| 预测字段 | 含义 | 用途 |
| --- | --- | --- |
| `value` | D | 可信度、采样、未标注页面的相关分 |
| `percentile` | 以同一个 D 计算的参照分位 | 链接准入和首抓分层 |
| `verify` | D ≥ 0.5 | 高分审计 |
| `strong`、`weak` | D × C、D × (1 − C) | 复核强弱 |
| `expected_value` | 0.4 × D + 0.6 × D × C | 复核时按业务分值解释 |
| `discovery` | U | 发现价值复核 |

配置 `config/topic-reference-sample.npz` 时按固定参照样本排名，未配置时使用在线蓄水池。
稠密后验与词法辅助视图计算定向选样的信息量和分歧。标注按 warm-up、value、random、audit 四个渠道异步派发。
`learning.model.target_counts` 含初始训练数据，`learning.model.census` 仅统计在线反馈前的直接预测，
每 200 条为一个区块。随机臂按入选概率倒数加权计算 log loss，同时展示各臂预期与实际正例数、复核精度、漏报与误报。
每条标注保存 arm 与入选概率，供离线重加权评估。决策与标注抽样写入 checkpoint 目录的
`frontier-decisions.jsonl`、`label-decisions.jsonl` 对比日志。
自动关键词只由正例标注验证：词项在其后正例中的命中率 Wilson 下界除以它在参照样本正文中命中率的 Wilson 上界，
达到 `min_lift`（100）且后续正例命中不少于 2 次时发布；参照命中数只统计到判定所需为止。
参照样本与模型、词项证据一一对应：更换样本后旧的模型 checkpoint 不再被接受（学习关闭并在状态中给出原因），
旧 `lexicon.json` 被改名为 `.rejected` 后从 profile 词表重新开始。
提示在正常调用结束后发布，阶段回滚丢弃暂存提示；
提示可丢失，已提交的 URL 仍可由扫描器处理。发布失败不撤销已提交数据；
completed 的学习标签与 skipped/deferred 区分处理，不能把一次正常提交本身当成成功标签。

默认参数由 [policy](../config/topic-learning-policy.json) 定义，实际加载状态以服务 API 为准。编码器文件缺失或模型无法加载时学习关闭，
所有网页链接直接准入（rank 2），资源与附件链接不准入。进程、通信和队列所有权以本文为准。

## Capture、render 与 frontend

Capture 内容由 package 显式调用 SDK `archive`（含 `archive.store_artifact`）写入。manual GET/POST 先保存显式 Capture
请求，再由 `CaptureRequestRunner` 经 router 的 `process_url(request)` 执行；API、CLI、seed 不直接构造正文持久化流程。
显式请求、seed 与 frontier 不使用另一套分析开关或独立归档入口；返回 page 时均由宿主完成通用分析。
显式 GET 共用处理事实、apex 计数和自动生成判断，POST 不进入普通 GET sweep。

关闭后台 crawl 的 manual mode 仍运行显式 Capture 的到期重试和 workflow；它关闭的是普通 frontier/periodic 后台驱动，
不是停止全部 coordinator 工作。deferred 请求保存下次运行时间并以 pending 回执返回，不能将 pending 当成已归档成功。
显式请求结算失败只有在最终请求状态提交成功后，才形成 `result.status=settlement_failed`、请求 state=failed 的终态，
不新增 `GetUrlErrorKind`，也不虚构 processing 事实。若最终提交也失败，以实际落库状态为准；启动恢复把遗留 running 改为
indeterminate，不自动重新执行。已 failed 或 indeterminate 的实时 POST 不自动重发；这不禁止读取已归档 POST 的离线回放。
非 2xx 的预期执行失败仍返回已有请求回执，见 [G1](g1-single-url-archive.md)。

`archive.store(response, *, if_changed=False)` 接受 `FetchedResponse`，
由宿主唯一第一方 `CaptureWriter` 保存。它始终返回 `ArchiveStoreResult(capture, created)`，默认无条件新增 Capture；
`if_changed=True` 在相同 URL/request identity 下加锁，比较规范化后的 request/response bytes、content type、status、url_kind
和 final URL，相同则返回原 `CaptureRef` 与 `created=False`。默认 process 的 fetch 和 archive hooks 分开执行，
archive hook 在 fetch 后、后处理/解码/发现前调用同一保存入口；移除 archive hook 即不创建成功 Capture。
整个 archive SDK 操作完成后提交，锁保持到提交；Artifact bytes 按内容身份去重并在数据库提交前满足存储持久化要求。
`archive.stage_failure` 在 SDK 返回前独立落库并累计 apex 错误计数；本次已新建 Capture 就标记该行，
否则另建失败 Capture，不改写去重复用的历史成功。子请求回执不覆盖根请求的失败结算，validation/lifecycle 不保存失败回执。

SDK HTTP 达到重定向上限时抛出 `RedirectLimitError`（`httpx.TooManyRedirects` 子类，不是传输错误），
其 `partial_response` 携带原获取请求身份、最后收到的响应元信息及实际已读字节；`request` 是尚未发送的下一跳。
中间重定向正文不读取，因此空字节不证明服务端实体为空。默认获取 hook 用这份响应登记独立失败，
对选中的 GET 记录获取失败，返回 `failed(runtime_error, reason_code="too_many_redirects")`，
不进入后续页面分析或该错误的未知故障诊断。自定义脚本处理异常时也应传入真实 `partial_response`，
不能用 `None` 或历史 Capture 代替；其他未识别的请求/程序异常仍向宿主传播。

`FetchedResponse.finished_at/elapsed_ns` 由 SDK HTTP 的实际请求至完整 body 读取、或 browser 的导航至页面快照完成测得，
不包含配额等待、解析、转换和入库。获取后的处理或 postprocess hook 使用 `with_content()` 转换内容并保留获取时的时间，writer 由此编码 Capture ID。
合成响应默认使用构造时刻和零耗时；第三方网络库不会自动提供测量结果。统一 `process_url` 返回 `ProcessUrlResult`，其 captures 保存归档引用；默认复用未变化的成功 Capture。

Capture 去重比较原始正文及元数据；派生内容的语义去重由站点业务表表达。站点原生对象/版本 identity 和 Capture identity
各有职责；不为每条业务记录另造 source digest。GET/POST 始终使用 `CaptureRef(kind="get" | "post", id=...)`，
浏览器侧大整数使用 canonical decimal string。

package render 前，Web 层验证 requested URL、Capture kind/id 与 Artifact graph 绑定，再调用 router 的 `render`。
默认实现只读取归档，返回 `RenderResult`，未命中不回源；按普通 live 调用的阶段规则执行。离线 replay 只使用已存 Capture
和 Artifact，不启动网络抓取。

Frontend registration 来自 exact source 的 `frontend.json`，与 current 保存在同一 package 行，browser bytes 随 source 发布，
activation 不运行构建。没有 release manifest 表、旧版本保留期或编码 revision token；URL revision 直接使用 current commit OID。
包内资源 base 由 authoring 的构建配置、相对路径或 `__SITE_AI_FRONTEND_BASE__/` 占位符约定；activation 按精确 revision
替换占位符并物化文件。宿主保留版本绑定、路径边界、普通文件与保留路径检查，不对 HTML、JS、CSS、JSON 等文本做 URL 正则扫描。
页面保持同源，普通地址重定向到 revision 地址。action 的受控名称对应 frontend 模块公开函数（`read` 保留给读取入口），以 `payload` 传入
JSON 参数，可返回普通 JSON 值或 `FrontendActionResult`，action 在该 package 的 Cell 中按 FIFO 执行。非 current 静态请求返回 410，
action 返回 409；失败或 action outcome indeterminate 不触发自动重试。激活结果明确后清理非 current 文件，失败遗留由显式维护回收。
GET/HEAD `/_read/{path}` 直接调用 `frontend.read(path=..., query=...)`，返回 `RenderResult` 的本地 HTML/JSON/媒体字节。
不要求 Capture；业务表与 Artifact 可直接服务前端。read 与 action 共用 revision 和调用清理，read 不进入写调用 FIFO，约定不修改数据、不回源；
非 current read 返回 409。动态结果使用 no-store，资源保留路径包含 `_read`。
脚本/返回值合同错误为 502，执行超时为 504，Cell/宿主处理/结算失败为 503；真实 revision 冲突和不可用原因仍分别处理。
action 的超时保留 504 + `action_outcome_indeterminate`，Cell/宿主/结算失败保留 503 + 同一 detail，不能据此自动重试写操作。
Package 0 首次修复发布前使用 `deployment`，应用取得 leadership 后在启动时重新物化文件；该 revision 的静态响应使用 `no-store` 且不发送 ETag。
修复发布后使用数据库记录的 Git OID，与其他 package 共用 revision 与缓存规则。

SDK 的 HTML、JSON、text 默认管线仍可按需使用。
