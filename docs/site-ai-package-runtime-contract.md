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

Package 0 从 `scripts/site_packages/0/` 加载，随 deployment 发布，首次经审核的原位修复发布前 revision 为 `deployment`；
Site-AI workflow 不修改该目录，也不创建或删除 Package 0。
非零 package 共用 bare `packages.git`，current source 只由数据库 `site_ai_packages.current_commit_oid` 决定。
`llm_jobs.candidate_commit_oid`、人工 review 和 activation 绑定 exact commit。

job refs 与 immutable package revision refs 只维持 Git 对象可达性。commit-addressed source export 可从该 commit
重建；导出、验证和 Runtime 使用同一个 `RuntimeSnapshot` 值类型。Frontend bytes 在发布时物化，请求路径不会自动补建
缺失的 browser tree；只保留 current 文件，包括更新期间 inactive 的原 current。不存在另一份 current pointer 或 package digest。
一个 Cell 从启动到结束始终加载同一 revision。revision 只在启动 Cell 时解析：activation 与删除都在 drain 内进行并退役 Cell，
之后的调用才加载新 revision。

最小验证检查 source root、必需固定文件和存在的可选固定文件为普通路径，然后在一次性 Cell 真实 import router、
lifecycle 及存在的 frontend/periodic，执行 `prepare → trial`。未被这些入口 import 的文件不单独扫描。
`frontend.json` 存在时解析实际需要的 `name` 和 `static_root`；缺失表示不注册 frontend。

平台表定义由当前代码创建，修改 schema 后重建。生成脚本和工具不得删除、重命名或修改主项目表结构
（包括列、约束、索引与所属序列）；当前表名由 metadata 与迁移表自动注入 prompt。package 可管理自建业务表。

package 可以直接 import 标准库、第三方依赖和 `aichiver.*`。推荐通过 `site_package_sdk` 使用稳定接口；内部导入
由 package 自行承担变更成本。平台不建立 AST import 闭包、静态签名适配或逐文件注册表。

## 常驻 Cell 与共享资源

每个 package 至多一个常驻 Cell，加载 exact source revision 后运行一个事件循环。
`router.py` 的 `PROCESS_URL_CONCURRENCY` 为正整数，默认 1；宿主按 FIFO 启动至多该数量的 process_url，
其余保留在宿主队列；periodic 与 frontend action 独占执行。render、admission 与 frontend.read 是只读入口，不进入队列，
可与该 package 的任何调用并行，约定只读取数据；lifecycle 使用一次性 Cell。调用取得执行位时读取一次路由状态，
只读入口在 waiting 状态仍可执行。
`timeout` 从取得执行权开始，可选 `deadline_monotonic` 包含排队时间。Cell 总数软目标默认 16，
只按 LRU 退役空闲且队列为空的 Cell。drain 阻止新调用启动、释放排队调用并等待全部在运行调用退出。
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
`packages`、`url_blacklist`，自动作用于当前调用；`current` 在本地提供本次调用的 `scratch()`、`resources()`、
`deadline()`、`remaining_seconds()` 与 `package_id()`。普通运行按 SDK 阶段提交；相关业务 SQL 用 `db.transaction()` 分组。
块内仅允许 SQL，不嵌套；HTTP/archive 等在块外调用，不发送原始事务控制 SQL，也不关闭宿主 Session。
所有 live 入口获得完整调用作用域，render 也不具有独立的只读事务。站点身份来自参数：`ProcessUrlRequest` 带有 apex，
admission 的 URL 自身包含 apex。`learning.status_lineage()` 首次读取后在本次调用内缓存，下一次调用重新取得快照。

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
网络准入使用独立短事务读取已提交策略，因此同一次调用内 `get` 可见待提交值，但新策略在提交后的请求才生效。
重复设置不重置已用额度。所有普通抓取和 SDK HTTP 共用此策略；不同主域各自计量。

一条连接按 invocation/task/request 标识多路复用。独立读线程只分发消息；每个宿主任务在自己的线程中使用自己的 Session，
同步数据库和 HTTP 工作不阻塞 Cell 事件循环。脚本协程使用 `site_package_sdk.aio`，同步入口使用普通 SDK。
同包 admission 回调携带调用与任务标识，在原事务上下文中处理嵌套 SDK 请求；不把 package 模块导入宿主。
所有消息单次 pickle 编码，普通参数、SDK 值与 bytes 共用通道，不使用共享内存。
默认网页分析在宿主执行；站点自定义解析仍在脚本。Learning 调用宿主唯一的 CoordinatorLearningRuntime。
validation/prepare/admission 的 SDK 工作限定在入口任务，保留单一原子事务；日常采集子任务使用独立事务。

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

`completed`、`skipped`、`deferred` 都是正常返回，均提交 package 数据。`deferred` 由调用方安排重试：frontier 延后调度，显式请求保存下次执行时间并返回 pending。

默认 package 的 `process_url` 获取并保存原始响应，返回 `ProcessUrlResult.completed(..., page=response)`。
宿主消费可选的 `page: FetchedResponse`，完成解压/解析、页面特征与价值评估、网页及资源链接提交；
调用 Capture/URL 接口原本的宿主实现，沿用阶段事务与 admission。处理后清除 page，再向主流程返回最终结果。
fast-feedback 直接复用本次提取的特征，保留 Capture 身份及当前版本校验；无返回特征时沿用归档证据读取。
没有 page 的专用脚本结果不触发通用分析，脚本自行完成所需业务与 SDK 提交。页面分析失败保留已归档原始字节。

周期函数使用独立的 `PeriodicResult`：`None`/`completed()` 按固定 interval 结算，
`deferred(reason_code, retry_after_seconds=...)` 提交业务并把下一次运行设为完成时间加延期，保留原 interval，
不增加失败且清除旧失败信息。只有 `None` 或 exact `PeriodicResult` 是合法周期返回值，最终确认前校验；
异常只回滚未完成阶段。计划只用 schedule version CAS；结算失败只释放 reservation，任务在下次到期时再运行（至少一次）。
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
| frontier 后续结算 | 释放 selection；下轮扫描按 `last_processing_attempted_at` 决定是否重做 | 任意 package SQL 或外部效果是否只执行一次 |
| periodic 后续结算 | 释放 reservation；plan 未推进则下次到期再运行 | package task 未产生效果 |
| activation | 读取 exact current commit 与 job state | 仅凭 Git ref 或缓存存在即发布成功 |
| package 删除 | 读取 package 行是否仍存在 | 清理失败意味着数据库删除未发生 |
| frontend action | 只能按该 action 已有业务事实查验 | 响应失败意味着可以安全自动重发 |

frontier/periodic 由唯一 leader 写入调度事实，不做多字段 CAS 读回；不自动重发 frontend 写操作。

## Drain、更新和取消

`runtime.drain(package_id)` 将尚未开始的排队调用退回调用端，只等待已经开始的调用完成并清理，然后退役该
package 的 Cell，并持续保留 blocked 状态。等待期间仍有写调用在运行时，render、admission 与 frontend.read 可使用旧 Cell；
进入修改后不再调用旧脚本。
已有 package 的 authoring、activation、delete 复用此边界。

已有 package 的 change/reuse/repair 先持久化 writer 和 draining，旧调用结束后才进入 generating；持续持有 drain 到 review 结束。
路由由数据库中的 job 阶段和 package 故障状态派生，重启不丢失。普通更新的 reject/cancel 释放 writer；运行错误暂停不因此解除。
activation 提交新 current 并解除故障暂停；退出 drain 后
下一次运行才按数据库事实加载 source。activation 不在旧解释器内 reload，也不混跑 revision。

activation 预先物化 exact reviewed source 的 frontend bytes；一次性 Cell 只运行 `prepare`，其宿主根事务内的 SQL 效果、
current commit、package/apex/job 状态和 frontend 发布事实同一 COMMIT。prepare 中注册的 periodic plan 同属该事务。
同一事务在 prepare 之后应用 job 的附加主域绑定（`llm_jobs.apex_bindings`，提交时按当时归属规划）：归属未变的主域绑定到本包，
并结束其排队或等待中的 Discovery；迁出的包停用该主域的定时任务，不再绑定任何主域时一并停用包级定时任务；归属已变的项跳过并写入
resolution。prepare 因此不能依赖新建主域的行。从其他生成包迁移主域的候选只能经人工审核。
validation 运行全部固定入口的真实 import 和 `prepare → trial`，最终只保证根事务回滚；成功时返回整个生命周期耗时与
prepare/trial 合计的 SDK 请求计数。计数不区分两阶段，不能单凭计数证明 trial 覆盖；失败反馈当前只含错误类型、消息和包内 traceback。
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

生产 Runtime 在最外层任务事务退出、释放 FIFO 执行位置之前，将未处理异常及调用的 entry/function、URL/URL ID、
错误类型、消息、traceback 和 source revision 保存到 `LlmJob.runtime_error`，立即排队或合并到已有未完成 workflow。
保留首次错误证据，不受成功/失败次数阈值限制，也不消耗阈值自动生成次数。跨包调用错误若未被处理，随外层任务
进入诊断，避免另开诊断事务等待尚未结束的父事务；validation/prepare 的错误仍走候选验证和发布错误流程。
主动取消、drain、不可用或 revision 改变不触发新的运行错误诊断。

非零 package 设置 `runtime_paused=true`，故障只交给同目标包的 writer；没有 writer 时创建包级 repair。
apex 可作为诊断上下文，但不决定包级暂停或修复资格。所有绑定域名及无 apex 的定时任务都读取同一包状态。
package 0 的已知网络/解压错误不送 LLM；未知错误完整保存在 `runtime_failure_events`，按一小时窗口批量创建原位修复任务。
诊断证据按错误签名（异常类型与最内层帧）聚合，每组限两条、每条 traceback 限长，全部事件可用证据中的 `evidence_query` 读取。
批次排队时由 writer 进入 waiting，drain 完成后进入 modifying；没有可用 apex 也能诊断。

暂停和诊断在独立短事务保存；已提交阶段保留，失败仅回滚当前未提交阶段，外部效果不回滚。
`timeout` 只预算取得 FIFO 执行权后的执行；`deadline_monotonic` 单独限制包含排队的整个调用，嵌套调用继承父取消。
排队时到期只释放/保留待办，不建立 Capture、失败计数或诊断记录。已开始脚本的执行超时会结算失败：
已有本次 Capture 标错并保留原始 Artifact；未归档则建失败 Capture（有正文则保留）；复用的历史成功 Capture 不改写。
主域 failure_count 由 receipt 结算一次，调用方不重复累计。整个运行时期限耗尽仍属于未知诊断，不等同于已知 HTTP 网络超时。

LLM 获得实际错误后可以：

- `submit`：修复候选，沿 exact-commit validation、人工审核、activation 生效后解除暂停。
- `resume`：仅限尚未提交候选的运行错误诊断，说明原发布版无需改代码的依据，恢复同一个 current；候选修改丢弃，
  理由保存到 `LlmJob.resolution`。这不是跳过候选验证的发布入口。
- `refuse`：无法证明可修复或继续时保持暂停。provider 失败、Reject 和 Cancel 同样不解除故障暂停。

修复失败可经现有显式重试继续；重启、释放 drain 或一次 LLM 调用结束都不代表原错误已解决。

## URL、discovery、Learning 与 frontier

URL 使用唯一 `canonical_wire_url` identity。GET 的冷身份存入 `get_urls`，processing、fetch、suppression 和 score
保存在对应 state。默认 `process_url` 返回 `ProcessUrlResult`；completed 增加 apex success，失败增加 failure，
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
普通 package 只回滚未完成阶段；不确定 COMMIT 仍须读取 durable facts，不能凭内存重放。

宿主 RunScope 暂存已确认的 transport failure，以私有 `CallObservations` 随结果或异常交给调用处；
[FrontierRunner](../src/aichiver/crawl/frontier/runner.py) 负责上述短事务。
processing/fetch 共同结算的 COMMIT 回执丢失时读取 processing 等业务事实；deferred 的 fetch-only 结算读取预期的
四字段结果，确认持久化后保持 deferred，不重复调用 package。主动取消、drain、不可用及未开始执行的期限不新增 processing 结果，
宿主已记录确认的 transport failure 时仅结算 fetch；已开始执行后的期限耗尽按处理失败结算，并同时结算已确认的 fetch failure。
只有宿主明确确认 COMMIT 的成功事实才能推进本次成功 baseline。
请求参数验证、配额/RPC 失败、单纯取消或无响应的 hard kill 不成为 transport observation。无法确认时沿用恢复边界，
也不承诺任意 package SQL 只执行一次。详见
[持久化决定](persistence-density-decisions.md#113-processingfetch-error-kind)。

默认 HTML discovery 一次提交整页链接，完成 canonical 去重、target admission、批量预测、普通准入和至多一次 fast
选择，再统一持久化 URL。assets 使用独立评分路径。admission 按目标 package 分组：同 package 的整批 URL 一次回调到本 Cell，
由 router 逐个 URL 执行 `can_admit_url`；跨 package 每个目标 package 一次只读 `admission` 调用，不进入写调用的 FIFO，
目标调用有自己的事务。两者都要求每个 URL 返回 exact `bool`。

嵌套跨 package 调用只有 admission；它不等待目标 package 的写调用，因此不会在 FIFO 中互相等待，只在目标 Cell 尚未启动时
等待其启动。宿主不把黑名单主域的调用交给任何 package：路由把黑名单主域视为 unavailable，frontier 与 periodic 在选择时排除它们，
显式请求直接以 skipped 结束，admission 返回 false，package render 返回 404。

frontier 只有一个 deque：ID scan 右入，fast 左入，统一左出；同 URL 不同时排队和执行。ID scanner 继续遍历 URL 表，
adaptive sweep 持久化 fixed tail、threshold、结构化 `urgency_policy_state` 和 cursor，低于阈值只跳过当前轮。

fast 概率要求 `0 <= p < 1`，先独立抽样决定是否 fast，再使用 history priority
`existing_unfetched > new > existing_fetched` 或均匀探索。独立抽样假设下只能说明已有队列项以概率 1 最终获得机会，
不承诺确定性的有限等待上界。fast URL 在正常结束且 URL 阶段提交后前插；后续异常或内存入口丢失不丢持久 URL。

fast feedback 是所有 Learning 模式共用的抓取调度，不因 disabled、shadow、training
等模式另加启停判断。启用训练时，再把快速抓取所得 Y 与内存中的 X 匹配，缩短 X 等待回报的驻留时间；训练开关
控制模型更新，不控制 fast 调度。[Discovery helper](../src/aichiver/packages/context/urls.py) 独立暂存 fast URL ID；
预测不可用或未开启训练时仍可选择、持久化及前插，仅不附加对应的训练证据。

SDK `learning` 使用同一 Pipe 的只读预测与 lineage 请求；唯一可变模型和 checkpoint writer 位于应用进程。
`FeatureVector` 只接受正式编码的整数键：每个键包含 family、channel 和有界 UTF-8 特征值，不接受 `7` 一类任意编号。
向量仍须排序、去重并满足数量/字节上限；空向量合法。页面模型使用 page family，链接模型使用 HTML-link family，
模型入口拒绝跨 family 输入。默认提取器直接生成该格式，自定义特征应使用 `aichiver.learning.feature_keys.encode_feature_key`。
三族模型、page reward 和有界 one-hop evidence 仍保留。学习/fast 提示在正常调用结束后发布，阶段回滚丢弃暂存提示；
提示可丢失，已提交的 URL 仍可由扫描器处理。发布失败不撤销已提交数据；
completed 的学习标签与 skipped/deferred 区分处理，不能把一次正常提交本身当成成功标签。

当前 [policy](../config/topic-learning-policy.json) 为 `mode: disabled`：按 ID 高召回扫描并共用 fast 抓取，不启用模型准入或训练。
Learning rollout 的 F0 与 Gate A–E 尚未评估；算法和实验约束见
[Learning 设计](learning-link-value-and-adaptive-frontier-design.md)，进程、通信和队列所有权以本文为准。

## Capture、render 与 frontend

Capture 内容由 package 显式调用 SDK `archive`（含 `archive.store_artifact`）写入。manual GET/POST 通过 router 的
API、CLI、seed 不直接构造正文持久化流程。

`archive.store(response, *, if_changed=False)` 接受 `FetchedResponse`，
由宿主唯一第一方 `CaptureWriter` 保存。它始终返回 `ArchiveStoreResult(capture, created)`，默认无条件新增 Capture；
`if_changed=True` 在相同 URL/request identity 下加锁，比较规范化后的 request/response bytes、content type、status
和 final URL，相同则返回原 `CaptureRef` 与 `created=False`。默认 process 的 fetch 和 archive hooks 分开执行，
archive hook 在 fetch 后、后处理/解码/发现前调用同一保存入口；移除 archive hook 即不创建成功 Capture。
整个 archive SDK 操作完成后提交，锁保持到提交；Artifact bytes 按内容身份去重并在数据库提交前满足存储持久化要求。
`archive.stage_failure` 在 SDK 返回前独立落库并累计 apex 错误计数；本次已新建 Capture 就标记该行，
否则另建失败 Capture，不改写去重复用的历史成功。子请求回执不覆盖根请求的失败结算，validation/lifecycle 不保存失败回执。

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
不要求 Capture；业务表与 Artifact 可直接服务前端。read 与 action 共用 revision/FIFO/事务生命周期，read 约定不修改数据、不回源；
非 current read 返回 409。动态结果使用 no-store，资源保留路径包含 `_read`。
Package 0 使用 `deployment`，应用取得 leadership 后在启动时重新物化文件；静态响应使用 `no-store` 且不发送 ETag，避免跨部署复用旧内容。

SDK 的 HTML、JSON、text 默认管线和
[Template Tree](template-tree-codec-contract-reference.md) 仍可按需使用。Template Tree 提供 HTML template
归纳、抽取、render 与 drift 检查；它既不替代 Capture，也不定义 package source revision。
