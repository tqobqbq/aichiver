# Site-AI Package Runtime、SDK、Frontier 与 Authoring 破坏性重构决策及执行方案

> 状态：历史决策与实施证据；后续变更不得从本文旧方案反推当前合同。
> 决策与验证日期：2026-09-03～07
> 文档整理：2026-10-04
> 适用仓库：`/root/python_project/aichiver`
> 实现状态：代码方案与 Phase 12B 机械迁移已完成；已执行的静态/行为验证、尚缺的实验产物和验证见第 34 节。

本文统一记录本轮已经确认的产品决策，并在同一文档中给出可以直接实施的破坏性重构方案。项目尚未开始正式运行，
没有需要保留的生产数据、旧 schema、旧 HTTP API、旧 package source、旧 import path、旧 operation codec 或旧行为兼容层。
实施时直接修改唯一 fresh migration 和当前源码，不做双写、兼容读取、旧协议适配、历史 backfill、deprecation wrapper 或滚动升级。

用户最新明确指示始终高于仓库既有文档。以下当前合同和指南已经按本轮实现同步：

- `docs/requirements-and-framework.md`；
- `docs/architecture.md`；
- `docs/site-ai-package-runtime-contract.md`；
- `docs/current-state-and-architecture-debt.md`；
- `docs/script-authoring.md`；
- `docs/g4-integrated-run-topic.md`；
- `docs/site-ai-authoring-cli-progressive-disclosure-plan.md`。

稳定合同由 `requirements-and-framework.md`、`architecture.md`、`site-ai-package-runtime-contract.md` 和
`script-authoring.md` 维护；本文保留本次设计决策、原定执行顺序及实际记录，不形成第二套永久并行合同。
当前目录以[仓库结构](repository-structure.md)和第 34 节为准。重复的逐阶段操作手册已收为第 18 节的执行顺序，
第 32 节保留验收范围，第 34～36 节保留实际测量、日志路径与证据缺口。本文没有已提交的完整历史版本，不能声称原文可从 Git history 恢复。

已明确被后续决定取代的内容：

| 原决定或机制 | 后续决定与状态 |
|---|---|
| 生产每 turn 重读 adapter/model/effort | 2026-10-04 用户确认启动时固定、修改后重启；第 14.2 节保留变更由来 |
| 私有 Codex 配置/权限 profile、native sandbox canary、token/工具预算账本 | 2026-10-04 改为直接运行本机 CLI；仅保留 turn 墙钟超时与 cgroup 清理。第 35 节测试是旧实现的历史证据 |
| term 审核推进 matcher generation | 09-24 第二轮精简已改为提交后刷新进程内 matcher；旧 generation 表与轮询删除 |
| fast feedback 依赖 learning 更新模式 | 2026-10-04 用户确认所有模式统一使用；本轮已分离 fast URL 与可选训练证据，移除模式限制。开启训练时以快速抓取取得的 Y 匹配内存 X，减少驻留 |
| fetch failure 的独立持久化/CAS | 2026-10-04 用户确认旧要求继续有效；本轮已实现确认失败观察的宿主独立结算及四字段 CAS，见[密度决策](persistence-density-decisions.md#113-processingfetch-error-kind) |
| frontend retention | 后续第二轮第 3 阶段已删除，现行流程见 rollout.md |

独立 `apex_blacklist` 的旧要求继续有效：2026-10-04 用户撤回此前合并到 `apex_domains.status` 的决定，保留独立表与现有 `banned` 状态。

后续决定及执行进度见[第二轮精简审计](2026-09-24-second-simplification-audit-and-decisions.md)。

---

## 1. 目标与总原则

Aichiver 的核心目标保持不变：

1. 由 Site-AI package 拥有站点相关抓取、解析、发现、持久化、render、periodic 和可选 frontend 行为；
2. 平台只拥有调度、数据库事实、package source/review/activation、运行资源和最小故障恢复；
3. 普通网络响应、页面解析结果和函数返回值默认不持久化；只有 package 显式调用 SDK、直接 SQL 或文件接口才产生持久效果；
4. GET frontier 通过 ID 扫描遍历 URL 表，并允许 learning 的 fast-feedback 项直接前插同一内存队列；
5. package 是 fully trusted 应用代码，不是敌对插件，不以复杂静态分析或 import 限制模拟安全沙箱；
6. 正确性需要的事务边界、Git commit identity、数据库唯一约束和事实 readback 保留，其余防御性包装应删除；
7. 每一个业务事实只有一个 owner，每一种执行入口只有一个实现，每一种持久写入算法只有一份；
8. 优先使用 Python、PostgreSQL 和操作系统现成语义，不自建第二套 import system、RPC framework、workflow framework 或文件系统协议；
9. 代码应按实际职责聚合，避免为了“分层”产生一系列只有转发作用的 adapter、facade、manager、registry 和 wrapper；
10. 本次允许大幅重构和删除测试；测试必须保护产品行为与不变量，不保护旧目录、旧类名、旧调用层或旧内部协议。

明确保留、但允许重新整理集成边界的能力：

- Template Tree；
- Learning；
- adaptive frontier；
- fast-feedback；
- package frontend；
- Package 0；
- exact Git commit source identity；
- candidate validation 与人工 package review；
- 离线 archive replay。

明确不保留的历史负担：

- 每个 operation 一个 disposable worker 的统一模型；
- 每函数一个 operation class、result class、codec 分支和 dispatch 分支；
- `router.route() -> handler` 的中间对象返回协议；
- package import closure、module binding index 和复杂 AST capability 分析；
- SDK import allowlist 或禁止直接 `import aichiver.*` 的技术门；
- standard/minimal/full package 模板；
- 通用 Knowledge Proposal manifest/digest/seal/adopt/reopen 体系；
- package delete fencing/draining/replacement saga；
- 全局 execution poison gate；
- 多个 composition runtime slot 和运行平面套运行平面；
- 为旧调用签名保留的 `inspect.signature` 反射兼容层；
- 旧 schema、旧 API、旧 package contract 和旧文档行为兼容。

---

## 2. 最终系统轮廓

整个 deployment 只有一个长期 `serve` 应用进程和一个 `PackageRuntime` owner。FastAPI、resident coordinator、authoring workflow、
frontend action 与所有需要 live Runtime 的运维命令都使用该进程中的同一个 `AppResources`。外部 CLI 复用 operator HTTP API，
不能导入 Runtime builder、创建第二个 `PackageRuntime`、启动第二个 forkserver 或维护第二套驻留 Cell。

```text
external CLI
    │ operator HTTP API
    ▼
FastAPI serve process ── ordinary API / package frontend
    │
    ├─ AppResources
    │  ├─ PackageRuntime
    │  │  ├─ cells: OrderedDict[package_id, Cell | BLOCKED]
    │  │  └─ forkserver
    │  ├─ resident frontier/periodic coordinator
    │  ├─ learning runtime
    │  ├─ authoring workflow
    │  └─ repositories
    │
    └─ one package Cell
       router.py required and resident
       frontend.py / periodic.py optional and lazy
```

`PackageRuntime` 只负责：

- 按 `package_id` 找到、创建和复用一个 Cell；
- 把固定入口名、函数名和参数发送给 Cell；
- 返回最简 Python/SDK value 或异常；
- 串行排队同一 package 的调用；
- drain、hard cancel、LRU 回收和统一 shutdown。

它不负责 process URL、periodic、frontend、render 或其他业务结果的解释，不建立通用 dispatch、settlement、operation registry、
result registry 或 workflow。调用代码在它原本所在的位置直接使用返回值完成自己的后续逻辑。

核心持久内存结构只有一个：

```python
cells: OrderedDict[int, Cell | BLOCKED]
```

LRU key 只有 `package_id`。源码 commit OID 只在创建 Cell 时解析当前 immutable export，不进入 key，不引入 generation。一个 package
的 Router、Frontend 和 Periodic 共用同一个进程、同一个普通 Python module namespace 和同一组 Cell 级资源。

生产部署不支持“API 一套 Runtime、coordinator 一套 Runtime”或“CLI 临时创建 Runtime”。`serve` 启动时取得现有 PostgreSQL
coordinator leadership，随后创建唯一 `AppResources`、`PackageRuntime` 和 resident coordinator；正式运行固定为一个 Uvicorn worker。
取得 leadership 失败时启动失败，不创建 Runtime。

需要 package、frontier、periodic、learning 或 authoring live state 的 CLI 命令全部是 operator HTTP API 客户端。纯本地配置检查、
offline 读取和停机维护命令可以保留本地实现，但它们不得构造 Runtime；破坏性维护要求 `serve` 已停止。Operator API 不暴露通用
`PackageRuntime.call()` 或任意函数名 RPC，只提供少量产品级操作端点，由应用进程中的原调用位置使用唯一 Runtime。

---

## 3. Package 入口与生命周期

### 3.1 固定入口文件

保留多文件 package 入口：

```text
router.py       required for current package calls
lifecycle.py    required for validation and activation
periodic.py     optional
frontend.py     optional
frontend.json   optional browser frontend descriptor
```

package 内其他文件完全属于 package，可以任意命名、组织、导入、修改和删除。平台不建立逐文件 registry、script registry、
crawler/codec 配对、编号文件或通用 manifest。

### 3.2 一个 package 只有一个驻留 Cell

| 入口 | 典型函数 | 运行方式 |
|---|---|---|
| `router.py` | `process_url`、`render`、`can_admit_url`、`capture_url`、其他 URL 相关函数 | Cell 启动时真实导入，单例长期驻留 |
| `frontend.py` | 任意 frontend action 函数 | 文件存在且第一次调用时真实导入，之后与 Router 共用同一 Cell |
| `periodic.py` | 任意 task 函数 | 文件存在且第一次调用时真实导入，之后与 Router 共用同一 Cell |
| `lifecycle.py` validation | `prepare`、`trial` | exact candidate commit 一次性进程；最终始终回滚并退出 |
| `lifecycle.py` activation | `prepare` | exact reviewed commit 一次性进程；正常返回后提交并退出 |

`frontend.py` 或 `periodic.py` 不存在是正常状态。只有实际请求对应入口时才返回清晰的 entry-unavailable 错误，不为缺失的可选入口
创建模块、占位对象或单独 LRU 池。

Cell 启动时只强制导入 `router.py`。可选入口使用普通 Python import 按需加载；加载后一直保留到整个 Cell 被 LRU、drain、升级、
删除或 hard cancel 销毁。一个 package 的所有入口可以自然共享 package global、只读 parser、缓存和客户端；这些状态都只是可丢失
运行缓存，不能代替数据库或文件中的可靠事实。

### 3.3 生命周期边界

- 同一个 `package_id` 永远不同时存在 Router Cell、Frontend Cell 或 Periodic Cell；只有一个 Cell；
- 同一 Cell 内一次只执行一个 package 调用，其他调用在父进程 FIFO 中等待；
- hard cancel 销毁整个 package Cell，因而同时清除 Router、Frontend、Periodic module 与全部 Cell 资源；
- validation 与 activation 必须加载 exact candidate/reviewed commit，不复用 current Cell；
- 对已有 package 的 authoring、activation 和删除都先复用同一个 drain 边界，确保旧 Cell 已退出；
- 创建新 package 时没有旧 Cell，无需 drain。

---

## 4. 统一反射调用协议

### 4.1 单一 Runtime 调用

删除 `ProcessUrlOperation`、`RenderOperation`、`PeriodicOperation`、`FrontendActionOperation` 等每函数 envelope，也不再维护每函数
JSON codec、结果 codec、字段白名单和 dispatch 分支。

`PackageRuntime` 只有一个通用调用入口，概念形态为：

```python
result = runtime.call(
    package_id,
    entry,
    function_name,
    kwargs,
    url=url,
)
```

其中：

- `entry` 只能是宿主固定的 `"router"`、`"frontend"` 或 `"periodic"`，不是任意模块路径；
- `url` 只在 Router 调用中用于 `router.select()` 选择 package 内单例；
- `function_name` 是 package 要执行的方法或模块函数名；
- `kwargs` 是本次调用的普通关键字参数；
- `ctx` 在 Cell 内按本次调用创建，不经过进程通信；
- 调用处直接使用最简返回值完成自己的后续代码，不经过集中式业务 dispatch/settlement 函数。

Cell 内部消息可以直接是一个很小的 tuple：

```python
(entry, url, function_name, kwargs)
```

### 4.2 `router.py` 只有一个 `select`

`router.py` 在模块顶层正常导入 package 内部实现并建立长期单例。动态加载单位是整个 package，不是 URL 对应的 script。

规范形态：

```python
# router.py

from .default_site import DefaultSite
from .no_fetch_site import NoFetchSite

_DEFAULT = DefaultSite()
_NO_FETCH = NoFetchSite()


def select(
    url: str,
    function_name: str,
    kwargs: dict[str, object],
    ctx: object,
) -> object:
    site = _NO_FETCH if ctx.url_blacklist.matches(url) else _DEFAULT
    return getattr(site, function_name)(ctx, **kwargs)
```

关键合同：

- `router.py` 不向宿主返回 script/handler 实例；
- `router.py` 自己选择单例并直接执行目标方法；
- package 内不按 URL 动态 import script；
- script 单例随 Cell 创建一次，直到整个 Cell 被销毁；
- 宿主不规定 script 类名、继承层级、方法全集或返回类型全集；
- `DefaultSiteScript` 是推荐基类，不是运行时强制基类。

### 4.3 可选入口直接 `getattr`

Frontend：

```python
result = getattr(frontend_module, function_name)(ctx, **kwargs)
```

Periodic：

```python
result = getattr(periodic_module, function_name)(ctx, **kwargs)
```

删除 `periodic.TASKS` mapping 和强制 `frontend.handle()` 单入口。函数名由 crawl plan 或 frontend request 的受控业务事实提供，不为
每个函数建立平台 registry。

Lifecycle 仍由一次性进程固定调用：

```python
lifecycle.prepare(ctx)
lifecycle.trial(ctx)   # validation only
```

### 4.4 一条长期 Pipe 与父进程 FIFO

每个 Cell 创建时建立一条长期双向 `multiprocessing.Pipe`。Cell 子进程始终串行处理：

```text
父进程把调用加入该Cell的FIFO
→ 队首调用获得执行权
→ 通过长期Pipe发送一个请求
→ Cell执行一个调用
→ 可选宿主service request仍走同一Pipe
→ Cell返回一个结果或异常
→ 下一项开始
```

因此不需要：

- `ThreadPoolExecutor`；
- 每调用创建 Listener、Client 或 socketpair；
- operation ID；
- `OperationRegistry`；
- pending response dict；
- 多路复用 frame protocol；
- operation generation。

Runtime 全局锁只保护 `OrderedDict` 与 Cell 冷启动；每个 Cell 的 condition/FIFO 保证同 package 调用严格按进入顺序执行。

### 4.5 返回值边界

父进程不会加载动态 package namespace。允许跨进程返回的值统一为：

- `None`、`bool`、`int`、`float`、`str`、`bytes`；
- 以上值递归组成的 `list`、`tuple`、`dict`；
- `site_package_sdk` 明确公开、父子进程都可稳定导入的 value/result 类型。

package 自己定义的 class 实例、module、generator、closure、文件、socket、HTTP response、SQLAlchemy object 等不得直接返回。package
需要传递自定义结构时使用 builtin 容器或稳定 SDK value。

Cell 在 COMMIT 前先把返回值完整序列化为待发送 bytes；不支持的对象在事务提交前失败并回滚。COMMIT 成功后直接发送已经冻结的
bytes，父进程不再重新执行 package 代码或重新解释 package 类型。

### 4.6 同一 Pipe 承载当前调用所需宿主能力

Cell 内的 `ctx.learning`、跨 package admission 和 fast-feedback ingress 可以通过当前长期 Pipe 发送少量 service message。因为一个 Cell
同一时间只有一个调用，连接和当前调用天然一一对应，不需要 request ID 或额外路由表。

跨 package URL admission：

1. source Cell 的 `ctx.urls` 解析目标 apex/package；
2. 目标仍属于当前 package 时，在当前 Cell 直接再次调用 `router.select()`；
3. 目标属于其他 package 时，通过 Pipe 请求父进程的唯一 `PackageRuntime` 调用目标 Cell 的 `can_admit_url`；
4. admission 返回后，source operation 使用自己的 Session 持久化 URL；
5. 两个 package 调用不共享数据库事务。

这只是 Context capability 的最小回调通道，不形成第二套通用 RPC framework。

---

## 5. 事务语义

### 5.1 Cell 内 package transaction

| 执行类型 | 正常返回 | 抛出异常 |
|---|---|---|
| Router 任意函数 | COMMIT | ROLLBACK |
| Frontend 任意函数 | COMMIT | ROLLBACK |
| Periodic 任意函数 | COMMIT | ROLLBACK |
| Lifecycle validation `prepare + trial` | 始终 ROLLBACK | ROLLBACK |
| Lifecycle activation `prepare` | COMMIT | ROLLBACK |

`completed`、`skipped` 和 `deferred` 都是普通返回，因此都提交 package transaction。`deferred` 只由调用代码在收到返回值后决定后续
等待或重试，不触发 Cell rollback。

执行顺序固定为：

```text
创建Session/ctx
→ 调用package
→ 把返回值序列化为稳定wire bytes
→ 正常返回则COMMIT；异常则ROLLBACK
→ COMMIT成功后发送已冻结结果
```

HTTP、文件、额外数据库连接、sequence、子进程和 package resource 效果仍不受标准 root rollback 自动保护。

### 5.2 调用位置直接使用返回值

`PackageRuntime` 不知道 `process_url`、`render`、`periodic` 或 frontend 的业务含义。调用代码在其空间上原本所在的位置直接消费返回值，
例如读取一个最小 `ProcessUrlResult` 的 `completed/skipped/deferred`，然后继续该处已有的数据库更新、调度或响应代码。

不建立：

- 统一业务 dispatch；
- 统一 settlement service；
- operation class/result codec；
- 为多个调用位置再包装一层相同业务函数；
- 通用 operation history。

### 5.3 两事务与至少一次语义

package transaction 在 Cell 中先提交；调用代码收到返回值后需要写入的主流程事实使用调用方自己的后续事务。两者不是一个跨进程
数据库事务：

```text
Cell package COMMIT
→ 返回最简结果
→ 调用处继续自己的主流程事务
```

因此在两步之间进程崩溃时，允许 package effect 已存在而主流程后续事实尚未写入；系统接受至少一次 package 执行语义，不为此增加
通用去重表、operation ledger 或恢复状态机。package 自定义持久化应优先依赖 source-native identity、数据库唯一约束和幂等写法。

数据库 COMMIT acknowledgement 不确定时，本次调用失败；需要确认的具体业务事实由对应调用处按其现有数据库事实读取，不增加通用
Runtime readback 协议。

---

## 6. 多进程、导入和资源复用

### 6.1 使用 `forkserver` 创建 Cell

目标部署为 Linux/Python 3.11+，使用显式 multiprocessing context：

```python
mp = multiprocessing.get_context("forkserver")
```

forkserver 只预加载无副作用、稳定且大量 Cell 共同使用的模块，例如：

```python
multiprocessing.set_forkserver_preload(
    [
        "site_package_sdk",
        "aichiver.url_identity",
        "aichiver.request_identity",
    ]
)
```

不要在 forkserver 中创建或继承：

- SQLAlchemy Engine 或数据库连接；
- HTTP/TLS 连接池；
- browser；
- package script 单例；
- 后台线程；
- 文件锁；
- 当前 package source。

forkserver 预加载只用于减少公共代码重复 import，并通过 copy-on-write 共享未修改代码页。具体 package 仍由对应 Cell 自己导入。

### 6.2 动态加载整个 package

创建 Cell 时，宿主从数据库确定 `package_id` 当前 commit，并取得 commit-addressed immutable export。Cell 把整个 export root 安装成
一个固定合成 Python package namespace：

```text
Cell startup                  → import <namespace>.router
first frontend invocation     → import <namespace>.frontend if file exists
first periodic invocation     → import <namespace>.periodic if file exists
validation/activation one-shot→ import actual existing fixed entries
```

一个 Cell 只服务一个 package，因此 namespace 不需要包含 generation、candidate ID 或复杂 revision segment。Cell 退出后解释器和全部
`sys.modules` 一起释放，不做逐模块卸载或 `importlib.reload()`。

### 6.3 串行 Cell

每个 Cell 同一时间只执行一个 package 调用。父进程 FIFO 保存等待顺序，Cell 子进程不创建 `ThreadPoolExecutor`，也不要求 package
singleton、第三方客户端或 package global 支持并发访问。

package 仍应遵守：

- operation 可变状态放在局部变量或本次 state；
- 不在 operation 返回后继续使用旧 `ctx`、Session、response 或 browser page；
- package global 只是可丢失缓存；
- package 不能假设 Cell 永不被 LRU、drain 或 hard cancel 回收。

不同 package 的不同 Cell 可以并行；同一 package 严格串行。

### 6.4 资源分层

#### Forkserver 级

只包含公共无副作用代码和稳定 value 类型。

#### Cell 级

Cell 启动后创建一次并复用：

- package namespace、router module 与 script singleton；
- 按需导入的 frontend/periodic module；
- SQLAlchemy Engine 和 session factory；
- 单连接数据库池；
- HTTP client/transport；
- lazy browser manager；
- Artifact storage backend；
- 只读 parser/Template Tree 编译缓存；
- package 自有内存缓存；
- package resources 根目录句柄或路径。

数据库 Engine 必须在 Cell fork 完成后创建。因为 Cell 串行执行，标准配置使用：

```text
pool_size = 1
max_overflow = 0
```

#### Operation 级

每个调用独立创建和关闭：

- SQLAlchemy Session；
- root transaction；
- `ctx`；
- operation scratch；
- deadline/cancellation state；
- browser context/page；
- 当前 request/response/解析 state；
- 本次 URL submission 与 post-commit fast-feedback callback。

#### AppResources/coordinator 级

全局唯一：

- 一个 `PackageRuntime` 和一个 Cell `OrderedDict`；
- frontier 主 `deque`；
- adaptive sweep state；
- learning model 和 checkpoint owner；
- fast-feedback ingress；
- authoring policy；
- package current binding 与 source export cache。

### 6.5 不跨进程共享 live client

不强求父进程中的 SQLAlchemy Engine、HTTP client 或 Playwright browser Python object 直接由全部 Cell 共用。这些对象含进程绑定的 socket、
锁、driver connection 和内部状态；若放到父进程就需要额外数据库/HTTP/browser RPC，反而增加协议和大对象传输。

最小边界是：

- 主进程共享调度和可靠业务事实；
- 每个 Cell 持有自己的进程绑定客户端；
- 公共纯代码由 forkserver/COW 共享；
- 大型 immutable 文件通过文件系统、`mmap` 和 OS page cache 共享。

Router、Frontend、Periodic 已合并在同一 Cell，因此每个 package 只有一份 Engine、HTTP client 和 lazy browser manager。每个 operation
使用独立 browser context/page，调用结束即关闭；整个 browser 只在 Cell 销毁时关闭。

---

## 7. Cell LRU、升级、Authoring、删除、取消和故障

### 7.1 一个软上限 LRU

Runtime 只配置一个最大驻留 package 数量：

```python
entry = cells.get(package_id)
if entry is BLOCKED:
    raise PackageUnavailable(package_id)
if entry is None:
    entry = start_cell(package_id)
    cells[package_id] = entry
cells.move_to_end(package_id)
cell = entry
```

`max_cells` 是空闲驻留 Cell 的回收目标，不是繁忙进程的硬上限。超过目标时只从 `OrderedDict` 前端回收最久未使用且满足以下条件的
Cell：

```text
当前不执行调用
FIFO没有等待项
未被authoring/activation/delete阻塞
```

如果所有超额 Cell 都在执行或排队，Runtime 暂时不杀它们，Cell 数量和 RSS 可以超过目标并继续增长。每次调用结束、队列清空或
新 Cell 启动后再次 trim；Cell 空闲后按 LRU 回收到目标数量。不宣称 RSS 始终受 `max_cells` 硬界限制。

最小并发保护：

1. 一个 Runtime lock 保护 `OrderedDict`、冷启动和 trim；
2. 同一 `package_id` 冷启动期间只能创建一个 Cell；
3. 每个 Cell 有一个 FIFO、condition、`accepting` 和 `busy`；
4. Cell 启动必须返回一次 ready/import failure；
5. pipe EOF、进程异常或协议损坏时删除该 Cell；
6. trim 不杀 busy 或有等待项的 Cell；
7. 嵌套跨 package 调用只维护当前调用栈中的 package ID；若 `A → B → A` 重新进入仍在执行的 Cell，立即失败而不是排入 FIFO 死锁。该调用栈是局部变量，不是 OperationRegistry。

### 7.2 统一 `drain(package_id)` 边界

Authoring、activation 和 package 删除都复用同一个 drain 机制，不建立独立 ResidentManager、delete drain manager 或 generation。
概念接口为一个上下文边界：

```python
with runtime.drain(package_id):
    perform_authoring_activation_or_delete()
```

进入 drain：

```text
在唯一OrderedDict中把该package标为不再接收新调用
→ 已经进入FIFO的调用按原顺序完成
→ 等待当前调用和FIFO归零
→ 向Cell发送close并join
→ 删除旧Cell进程和全部资源
→ 在同一个OrderedDict条目中保留短暂blocked标记
```

blocked 期间任何新调用都不能冷启动该 package。离开边界后移除 blocked 标记：

- authoring/review取消或失败：下一次调用可按数据库中仍然 current 的旧 source lazy 重建；
- activation成功：下一次调用按新的 current commit lazy 重建；
- package删除成功：下一次 source lookup 找不到 package，不能重建。

对已有 package 发起 change/reuse/repair authoring 前，先进入该 drain 边界并确保旧 Cell 已删除；随后在 authoring 真正开始前把 package 的
持久状态置为 inactive/updating。这样即使全局应用进程在长时间 authoring 中重启，新的 Runtime 也不会仅因内存 blocked sentinel 丢失而
重新加载旧代码。该边界覆盖整个已有 package authoring/update 期间，直到：

- reject/cancel：恢复旧 current package 为 active，下一次调用重建旧 Cell；
- activation：提交新 current commit 并恢复 active，下一次调用重建新 Cell；
- delete：删除 package 数据库事实，之后不能重建。

新建 package 没有旧 Cell，无需 drain，但在 activation 前仍保持 inactive。

### 7.3 package activation

不做 rolling mixed-revision，不需要 generation：

```text
已有package authoring继续持有其唯一drain边界；独立activation则先进入runtime.drain(package_id)
→ 旧Cell及其FIFO按graceful规则完成并退出
→ one-shot activation进程导入reviewed commit的lifecycle.py
→ prepare正常返回后在同一事务切换current commit和治理事实
→ COMMIT
→ 退出这一个drain边界
→ 下一次调用按同一package_id lazy创建新Cell并导入新commit
```

同一个 package 不嵌套进入两次 drain；authoring workflow 把已经持有的 drain 边界直接延续到 activation。

旧 Cell 不 reload，不在同一解释器中替换源码。

### 7.4 package 删除

删除同样先进入 `runtime.drain(package_id)`：

```text
阻止新调用
→ 等待当前调用及已接受FIFO完成
→ 关闭并删除Cell
→ 在短事务中再次确认Package 0、apex、plan、unfinished job等引用条件
→ 删除数据库事实并COMMIT
→ 删除可重建cache和无reachability Git ref
→ 离开drain边界
```

数据库删除失败时，旧数据库事实仍在；离开 drain 后下一次调用可以重新加载旧 current source。数据库删除成功但文件清理失败时，
数据库删除仍是唯一业务事实，残留文件只是以后可清理的垃圾，不恢复 delete saga。

### 7.5 hard cancel 与超时

不能可靠协作取消或明确要求 hard cancel 时，销毁对应 package 的整个 Cell：

- 当前 Router、Frontend 或 Periodic 调用被中止；
- 同一 Cell 的等待 FIFO 调用一并失败；
- 不使用 `PyThreadState_SetAsyncExc`；
- 下一次调用重新创建 Cell。

Cell 启动为独立 process group，并在可用时放入简单 cgroup，以回收已知子进程树。package 是 fully trusted，主动逃逸的进程不在安全
保证内。

超时：

```text
deadline到达
→ 设置本次协作cancellation
→ 关闭runtime-owned的本次browser context/response等资源
→ 短grace period
→ 仍未结束则hard cancel整个Cell
```

同一 package 本来就是串行执行，因此 hard cancel 的影响是当前调用和其后 FIFO，而不存在杀死其他并行线程的问题。

---

## 8. Package Source、导入与最小验证

### 8.1 Source identity

继续保留：

- Package 0 随主项目 deployment；
- 非零 package source 使用 Git commit；
- `site_ai_packages.current_commit_oid` 是 current revision 唯一业务事实；
- candidate/review/activation 都绑定 exact Git commit；
- commit-addressed export 是可重建缓存；
- activation 的数据库 COMMIT 是 current source 线性化点。

不建立第二个 package digest、tree digest、runtime digest、source fingerprint 或 generation。

### 8.2 最小验证

只保留真实运行所需的最小检查：

1. exact commit 存在且可导出；
2. `router.py` 和 `lifecycle.py` 存在且是普通文件；
3. 一次性 validation 进程真实 import `router.py` 与 `lifecycle.py`；
4. `frontend.py` 存在时真实 import；不存在时正常跳过；
5. `periodic.py` 存在时真实 import；不存在时正常跳过；
6. optional `frontend.json` 存在时只解析实际需要的 `name` 和 `static_root` string；
7. 实际运行 `lifecycle.prepare(ctx) + lifecycle.trial(ctx)` 并确认 root rollback；
8. package source 不能通过 source root 外的路径替代固定入口文件。

可选入口是否启用只由文件是否存在决定；不增加 enable manifest、PackageSpec、入口 registry 或静态调用图。如果作者暂时不启用 frontend 或
periodic，就不在 package 中提供对应固定入口文件。

删除：

- 全 package compile-all；未被固定入口普通 import 的文件不单独检查；
- 自定义 import closure；
- AST module binding index；
- import target 数量预算；
- 函数签名静态分析；
- `inspect.signature` 兼容适配；
- 直接/间接 import allowlist；
- 禁止 `import aichiver.*`；
- 禁止第三方模块；
- 对复杂动态 import 绕过的检测；
- 每函数参数 schema 和 exact result type 检查；
- Python import system 的二次实现。

### 8.3 Import 政策

package 可以直接导入：

- 自身相对模块；
- Python 标准库；
- `site_package_sdk.*`；
- 已安装第三方模块；
- 任意 `aichiver.*` 模块。

平台不以代码阻止这些 import。Authoring Prompt 简短说明：

> 优先使用 `site_package_sdk` 中明确公开的稳定接口。第三方模块和 `aichiver.*` 可以直接导入，但内部模块不承诺稳定，
> package 自行承担未来修改成本。

这是代码组织和兼容建议，不是权限边界。

---

## 9. SDK 与 DefaultSiteScript

### 9.1 单一 SDK namespace

删除当前 `site_package_sdk` 与 `aichiver_site_package_sdk` 双 namespace，只保留：

```text
src/site_package_sdk/
```

它不是只有 Protocol 的空壳，也不是任意 `aichiver` 模块的自动重导出。它是一套明确列出、文档化、功能丰富的第一方稳定接口。

### 9.2 丰富公共接口

SDK 可以直接提供高层能力：

- `DefaultSiteScript`；
- 默认 fetch/parse/discover/archive/render pipeline；
- HTML、JSON、链接和正文解析；
- Template Tree；
- URL identity；
- `ctx.http`、`ctx.browser`；
- `ctx.archive`、`ctx.artifacts`；
- `ctx.urls`；
- `ctx.learning`；
- `ctx.periodic`；
- `ctx.packages`；
- `ctx.db`；
- scratch/resources；
- 公共 request/result/value 类型；
- 常用组合器和可复用纯函数工具。

涉及主流程的接口必须直接完成能力，而不是返回主流程计划。例如：

```python
ctx.urls.submit_discovered_html(...)
```

内部直接执行：

```text
canonicalize
→ target package admission
→ learning prediction
→ ordinary admission
→ fast_feedback_probability gate
→ existing history-priority selection
→ URL persistence
→ known-COMMIT 后 fast ingress
→ 返回普通提交结果
```

package 不需要接收一个“请主流程以后前插”的对象。

同理：

```python
ctx.archive.store_response(...)
```

直接调用唯一 CaptureWriter 完成持久化。

### 9.3 DefaultSiteScript

`DefaultSiteScript` 是完整、可继承的默认实现。package 直接继承，不再生成 standard/minimal/full 模板：

```python
from site_package_sdk import DefaultSiteScript


class MySite(DefaultSiteScript):
    ...
```

删除全部 package 模板目录。Package 0 和真实 package 源码是唯一示例。

`DefaultSiteScript` 应适合长期单例和串行复用：

- 每次调用创建独立 state；
- hook chain 构造后冻结；
- 不保存 operation ctx；
- 可跨调用保留的组件只保存明确的缓存或客户端状态；
- 默认 pipeline 可由子类覆盖或替换。

因为同一 package Cell 严格串行，平台不要求 package singleton 为多线程调用额外加锁。

### 9.4 SDK 按需导入

顶层 `site_package_sdk.__init__` 不应 eager 导入全部能力。使用精确模块 import 或模块级 lazy `__getattr__`：

```python
from site_package_sdk import DefaultSiteScript
```

不应自动加载 Template Tree、browser、完整 learning、frontend 和全部 parser。

按需导入含义是：

- package 未使用某 SDK 能力时，该能力模块不进入 Cell；
- package 内 script 不是按 URL 动态 import；
- `router.py` 仍在 Cell 启动时创建所需单例；
- package 可以直接 import 第三方或 `aichiver.*`，但 SDK 文档只承诺明确列出的公共接口。

---

## 10. Frontier 与 fast-feedback

后续决定：2026-10-04 已确认 fast feedback 在所有模式统一使用，不能用 learning/training 开关额外禁用。
Learning 开启时，快速抓取取得 Y 并匹配内存 X，以减少 X 的驻留。本轮已分离 fast URL 与可选训练证据、移除模式限制；
实施及新验证见[第二轮精简审计](2026-09-24-second-simplification-audit-and-decisions.md)，下文测试数字仍只属于历史实现。

### 10.1 只有一条 URL 队列

Frontier 只有一个进程内 `deque`：

```python
queue: deque[UrlItem]
```

ID 扫描从 URL 表补充：

```python
queue.append(item)
```

fast-feedback 前插：

```python
queue.appendleft(item)
```

保留 `queued_ids` 和 `in_flight_ids` 防止同一 URL 同时重复执行。不存在：

- `FrontierArbiter`；
- ordinary lane/fast lane 两套队列；
- fast lane capacity lease；
- reservation token；
- committed lease；
- provisional dispatch；
- ticket release recovery；
- `ordinary_backlog`；
- `max_burst`；
- consecutive-fast counter；
- 公平轮换。

### 10.2 概率语义

在现有历史优先选择逻辑外层增加真正的：

```text
fast_feedback_probability
```

配置范围固定为：

```text
0 <= fast_feedback_probability < 1
```

初始默认值为 `0.8`，由 topic learning policy 配置。

流程：

```python
if rng.random() < fast_feedback_probability:
    choice = select_using_existing_history_priority(...)
else:
    choice = None
```

保留现有内部：

```text
uniform_exploration_probability
```

它只决定已经选择做 fast-feedback 后：

- 从全部候选均匀探索；或
- 使用 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 历史优先级。

两者不能混淆。

不增加公平、max burst、第二条 lane 或确定性等待上界。在每次选择使用独立随机抽样、系统持续获得调度机会且概率严格小于 1 的条件下，
普通队列在概率 1 的意义上最终会获得机会；这不是有限次数内的硬保证，配置越接近 1，普通项可能等待越久。

### 10.3 known-COMMIT 前插

`ctx.urls.submit_discovered_html()` 在本次 root transaction 中持久化 URL，并把最多一个选中项登记为 operation-local post-commit callback。
数据库 COMMIT 已知成功后，SDK/Context 实现通过当前双向连接或一个极小的 `SimpleQueue` 把 `url_id` 送入 coordinator：

```python
queue.appendleft(url_item)
```

如果 Cell 在数据库提交后、发送 fast ingress 前崩溃，只损失一次易失 fast-feedback 机会；URL 已在表中，ID 扫描最终仍会补入，
因此不建立 recovery 状态机。

### 10.4 ID 扫描与 adaptive frontier

保留 ID 扫描、fixed tail、cursor 和 adaptive ordinary eligibility。ID scanner 的职责只有：

- 按 ID 遍历 URL 表；
- 应用当前 suppression、round 与 adaptive eligibility；
- 排除已 queued/in-flight URL；
- 在主队列需要补充时 append 到右侧；
- 按可靠结算事实推进 cursor/round。

Learning、三族模型、checkpoint 和 adaptive threshold 继续保留，但应通过窄接口接入，不再侵入 package process protocol 的每一个类型。

---

## 11. Capture、Artifact 与 package-only 持久化

### 11.1 唯一 CaptureWriter

删除 `application/archive/capture.py` 与 `runtime/context/archive.py` 中两份并行写入算法，建立唯一：

```python
class CaptureWriter:
    def write(
        self,
        session,
        response,
        *,
        if_changed: bool = False,
    ) -> CaptureRef:
        ...
```

它唯一拥有：

- request/response normalization；
- GET/POST URL identity；
- request Artifact；
- response Artifact；
- Content-Type；
- Capture identity；
- Capture insert；
- optional unchanged reuse；
- graph readback。

### 11.2 只能由 package 接口发起内容写入

`CaptureWriter` 只被 `ctx.archive` 调用。API、CLI、seed、frontier 和 application service 不直接调用它。

当前：

```text
API/CLI
→ ArchiveService.capture_url
→ request_url
→ URL/Artifact/Capture writer
```

目标：

```text
API/CLI/seed/run-topic
→ PackageRuntime.call(package_id, "router", "capture_url", kwargs, url=url)
→ router.select(...)
→ DefaultSiteScript或子类.capture_url(...)
→ ctx.http
→ ctx.archive
→ CaptureWriter.write(...)
```

删除 `ArchiveCaptureService`。调用位置直接使用 `PackageRuntime.call(...)` 的最简返回值，不再保留只做转发的 `ArchiveService.capture_url()` facade。

同一原则适用于：

- Artifact 写入：package 通过 `ctx.artifacts`/`ctx.store_artifact` 或直接 SQL/文件显式发起；
- URL 提交：package 通过 `ctx.urls` 显式发起；
- 自定义业务表：package 通过 `ctx.db` 或额外连接显式发起。

平台可以直接读取 Capture/Artifact 做 replay、graph verification、运维和展示；这些是读取/协调，不违反 package-only 内容决策。

### 11.3 Default capture 行为

`DefaultSiteScript.capture_url()` 提供完整默认行为：

```text
构造请求
→ ctx.http发送
→ ctx.archive.write
→ 可选解析与URL发现
→ 返回结果
```

具体 package 可以覆盖。普通 `process_url` 是否归档仍由 package 决定，平台不隐式保存 response。

---

## 12. GLOBAL_NOTES 与 Knowledge Proposal

### 12.1 单一共享文件与独立性

共享文件只有：

```text
scripts/site_packages/knowledge/global-notes.md
```

`GLOBAL_NOTES` 与 package source、candidate validation、package review 和 activation 相互独立：

- 不进入 package Git commit 或 runtime export；
- package 可以失败、拒绝或取消，而 notes 已经更新；
- package 可以接受，而 notes 在 manual 模式被拒绝；
- notes 更新不以 validation 成功为前提；
- 不建立 notes SHA、manifest、topic list、bind/seal/reopen/adopt、review epoch、promotion receipt 或版本表。

每个正式 authoring turn 从当前共享文件建立可写的工作副本：

```text
shared global-notes.md
→ authoring workspace/GLOBAL_NOTES.md
→ LLM可自由修改
```

生产代码不设置 GLOBAL_NOTES 应用层大小上限，不截断文件；只要求完整普通 UTF-8 文件。

### 12.2 正式上线流程：auto 与 manual

前端只有一个简单模式设置：

```text
AUTO
MANUAL
```

项目正式上线后的默认值是 `AUTO`。

#### AUTO

```text
一个LLM turn结束
→ 若工作副本发生变化，立即原子覆盖共享global-notes.md
```

AUTO 不等待 candidate validation、package review 或 activation。Host 可以把工作副本在 turn 结束时直接原子覆盖到共享文件；该语义等价于
允许 LLM agent 直接修改共享 GLOBAL_NOTES，只是由 Host 使用统一原子文件原语避免半写文件。

#### MANUAL

```text
一个LLM turn结束
→ 显示普通文本diff
→ 人工approve：原子覆盖共享文件
→ 人工reject：丢弃本次notes修改
```

正式生产的 MANUAL 只有简单 approve/reject，不调用第二个 LLM 重写内容，也不把 package Accept 当作 notes approval。

生产实现只需：

- 读取完整 UTF-8 文本；
- 稳定 lock file 上的普通 `flock`；
- 临时文件写入、file fsync、`os.replace()` 和 directory fsync；
- AUTO 的直接替换；
- MANUAL 的 diff、approve、reject。

不计算 SHA，不保存历史版本，不做 merge/rebase；并发写采用最后一次原子替换获胜的简单语义。

### 12.3 主线三实验：只在 `local_experiments/` 中复杂迭代

主线三实验不修改上述正式 AUTO/MANUAL 流程代码，也不把实验控制逻辑放入 `src/`。额外实现只存在于：

```text
local_experiments/site_ai/
```

实验中的 `GLOBAL_NOTES` 处理不是生产 MANUAL 的简单 approve/reject，而是一个独立实验控制循环：

```text
冻结本轮model/effort、Prompt、工具、代码和GLOBAL_NOTES baseline
→ 真实Authoring LLM运行并修改round-local GLOBAL_NOTES.md
→ 运行真实validation/evaluator并收集完整过程与结果
→ 实验控制LLM同时阅读：
     旧notes与新notes差异
     LLM真实执行过程和结果
     candidate代码与整体项目代码
     workflow、工具、Prompt和正式文档
→ 判断问题应由GLOBAL_NOTES、Prompt、工具、流程或代码中的哪一层解决
→ 去噪、泛化并直接重写下一轮完整GLOBAL_NOTES baseline
→ 下一轮从该新baseline重新开始
```

实验控制 LLM 不是简单决定放行或拒绝 Generator 原文；它可以删除、合并、改写、补充 GLOBAL_NOTES，也可以判断某项经验不应进入 notes，
而应修改 Prompt、工具、代码或流程。实验 wrapper 调用 `src/` 中同一个原子替换原语，但不复刻正式 notes policy。

经过多轮实验最终得到的共享 baseline，作为项目正式上线时的初版 `global-notes.md`。正式上线后才按生产 AUTO/MANUAL 设置运行，不携带
`local_experiments/` 的控制流程。

---

## 13. 自动 Authoring

### 13.1 Apex 统计

恢复并实际使用：

```text
apex_domains.success_count                BIGINT NOT NULL DEFAULT 0
apex_domains.failure_count                BIGINT NOT NULL DEFAULT 0
apex_domains.automatic_authoring_count    SMALLINT NOT NULL DEFAULT 0
```

`automatic_authoring_count` 只记录由阈值自动创建的 authoring job 数量。人工手动发起：

- 不增加该字段；
- 不受自动次数限制。

自动 job 后来失败、取消、拒绝或未发布，也不返还次数，避免失败 apex 无限调用 LLM。

### 13.2 单行策略表

只增加一个简单策略表：

```text
site_ai_authoring_policy
    id                  SMALLINT PRIMARY KEY   -- 固定1
    success_weight      INTEGER NOT NULL
    failure_weight      INTEGER NOT NULL
    thresholds          TEXT NOT NULL
    global_notes_auto   BOOLEAN NOT NULL
```

默认：

```text
success_weight = 5
failure_weight = 1
thresholds = "50,200,500"
global_notes_auto = true
```

不保存多个 threshold 列、JSON、policy revision、SHA、审批状态或历史版本。

### 13.3 解析

应用层只有一个 parser：

```python
def parse_thresholds(value: str) -> tuple[int, ...]:
    parts = [part.strip() for part in value.split(",")]
    values = tuple(int(part) for part in parts if part)
    if any(value <= 0 for value in values):
        raise ValueError("thresholds must be positive")
    if any(left >= right for left, right in zip(values, values[1:])):
        raise ValueError("thresholds must be strictly increasing")
    return values
```

空字符串表示关闭自动 authoring。该最小校验只在读取/修改策略的一个共享函数中执行；数据库不增加复杂 CHECK。

### 13.4 计数语义

只对实际 `process_url` 处理结果计数：

```text
正常完成有用处理                  → success_count += 1
package/transport/processing终结失败 → failure_count += 1
skipped/deferred/rate-limited/waiting/stale/cancelled/hard-cancelled → 不计数
```

HTTP status 是否表示成功由 package 决定，不由平台按 2xx/4xx 猜测。

由于统一事务规则是正常返回 COMMIT、异常 ROLLBACK，`process_url` 可以继续返回一个很小的 SDK outcome，让原调用位置直接区分
`completed/skipped/deferred`；这只是函数业务返回值，不再是一整套 operation protocol。

### 13.5 触发公式

```python
score = (
    apex.success_count * policy.success_weight
    + apex.failure_count * policy.failure_weight
)
```

公共函数：

```python
maybe_start_automatic_authoring(apex_id)
```

执行：

```text
锁apex行
→ 读取policy并解析thresholds
→ index = automatic_authoring_count
→ 若index已达到len(thresholds)，结束
→ 若score低于thresholds[index]，结束
→ 若已有unfinished authoring job，结束
→ 创建一个authoring job
→ automatic_authoring_count += 1
→ COMMIT
```

每次最多创建一个 job。该函数在两个位置调用：

1. success/failure 计数提交所在事务；
2. 一个自动 authoring job 进入终态后。

第二个调用保证分数在第一个 job 期间已经越过后续阈值时，不需要等待新的 URL 结算才能启动下一次；仍然一次只存在一个 unfinished job。

默认纯成功对应：

```text
10次成功  → 50  → 第一次自动authoring
40次成功  → 200 → 第二次自动authoring
100次成功 → 500 → 第三次自动authoring
```

### 13.6 前端配置

专用 API：

```text
GET   /api/site-ai/authoring-policy
PATCH /api/site-ai/authoring-policy
```

前端显示三个数值/文本输入和一个模式开关：

```text
Success weight
Failure weight
Thresholds (comma-separated)
GLOBAL_NOTES: Auto / Manual
```

修改立即保存；不需要重启、revision、pending 配置或审核。计数策略在下一次计数更新或 job 终态检查时生效，不在 PATCH 时全表扫描 apex；GLOBAL_NOTES 模式从下一个 LLM turn 起生效。

---

## 14. LLM Authoring 与 Workflow

### 14.1 LLMAdapter

将 Codex 特定层收敛为通用：

```text
src/aichiver/site_ai/authoring/llm.py
src/aichiver/site_ai/authoring/adapters/codex_cli.py
```

公共 `LLMAdapter` 只表达：

- workspace；
- prompt；
- phase；
- model；
- effort；
- deadline；
- continuation/session identity；
- structured event/result。

当前只实现 Codex CLI；未来可增加 Claude Code CLI 或其他 adapter。Codex 的 `CODEX_HOME`、CLI flags、JSONL 和配置覆盖只留在
`codex_cli.py`。

### 14.2 LLM 配置决定的后续修订

09-03 原决定是每个生产 turn 重读 adapter/model/effort，变化后在同一 job/workspace 建新 session。
2026-10-04 用户已明确撤销这一需求，采用启动时固定的 `LLMConfig`，修改后重启生效；不得恢复动态切换实现。
主线三每个实验 round 冻结 model、effort、Prompt、代码、数据与 GLOBAL_NOTES baseline 的要求仍保留，
它用于实验可比性，不是生产热更新机制。

### 14.3 Discovery

普通 select/create/reuse/change workflow 始终先运行真实 Discovery，包括空 catalog；显式 repair 已经知道目标 package，跳过 target-selection Discovery。

### 14.4 简化调用链

目标只保留四个核心组件：

```text
AuthoringService
LLMAdapter
CandidateValidator
AuthoringJobRepository
```

删除或合并当前多层：

```text
WorkflowRunner
→ AgentWorkflowGenerator
→ WorkflowGenerationInvocationHost
→ AgentGenerationConversation
→ SiteAiAgentSupervisor
→ session driver
→ provider turn
```

只保留一次清晰调用：

```text
AuthoringService
→ LLMAdapter.run
→ CandidateValidator.validate
→ AuthoringJobRepository.transition
```

### 14.5 Workflow 状态

收敛为：

```text
QUEUED
GENERATING
VALIDATING
AWAITING_REVIEW
PUBLISHING
SUCCEEDED
FAILED
CANCELLED
REJECTED
```

规则：

- modify 回到 `GENERATING`；
- validation 失败可带反馈继续 `GENERATING`，或最终 `FAILED`；
- 不为 cancel/reject/abort/fence/drain 建独立过渡状态；
- activation 结果不确定时按数据库事实 reconcile；
- delete 不进入 authoring 状态机；
- package review 与 notes review 独立。

### 14.6 审计输出

每次 authoring 只保留：

```text
events.jsonl
result.json
prompt-*.md
```

一份 `TurnMetrics` 记录模型、effort、时间、token 和工具计数。不再在 supervisor、conversation、workflow 和 report 中多次投影、seal、
重命名同一指标。

---

## 15. `run-topic`、resident coordinator 与 operator HTTP API

`serve` 启动 resident frontier/periodic coordinator；不再由外部 `frontier-loop` CLI 创建另一个常驻 coordinator 或 Runtime。
需要主动运行的 bounded workflow 由 operator HTTP API 在同一应用进程内执行：

| CLI 行为 | Operator HTTP API |
|---|---|
| `archive-url` | 复用现有 `POST /api/archive/captures` |
| `seed-topic` | `POST /api/operator/topic/seed` |
| `periodic-run` | `POST /api/operator/periodic/run` |
| `run-topic` | `POST /api/operator/topic/run` |
| readiness/frontier status | 复用现有 `GET /api/readiness`、`GET /api/frontier/summary` 等读取端点 |

这些都是窄的产品操作，不提供通用 command name、module path、function name 或 `PackageRuntime.call` HTTP 代理。CLI 只把已验证参数编码为
JSON，调用配置的 `AICHIVER_APP_ORIGIN`，打印 HTTP 结果并映射退出码；认证沿用 operator API 的统一认证，不建立 CLI 特权旁路。

移除 `archive-url --save-render`；已有 Capture 的本地正文导出使用独立的 `replay-capture --output`。

`run-topic` endpoint 在应用进程中同步运行一个有 `max_seconds`、`max_iterations` 和既有 LLM deadline 的 bounded workflow。它不会创建
第二个 coordinator loop；resident coordinator 和 operator bounded action 复用同一个进程内 control lock，operator action 持锁期间 resident
loop 暂停新一轮调度，完成或失败后恢复：

```text
operator POST /api/operator/topic/run
→ seed
→ 唯一PackageRuntime调用router capture_url
→ 使用resident coordinator拥有的frontier/learning状态运行bounded slice
→ apex success/failure计数与阈值检查
→ 对本轮自动创建的authoring job运行Discovery/Generation/Validation
→ GLOBAL_NOTES按正式AUTO/MANUAL处理
→ 返回最终JSON摘要
```

HTTP 客户端 read timeout 由服务器 operation deadline 加固定清理余量得到；CLI 不对连接中断或结果未知的写操作自动重试，也不为此新增
通用 command job 表。`run-topic` 不自动接受或激活 package。GLOBAL_NOTES 与 package 状态独立：AUTO 可在 LLM turn 后立即覆盖；
MANUAL 可等待简单人工 approve/reject；两者都不等待 package validation 或 Accept。

自动 authoring 的目标 apex 不再由 crawl 结束后的“top N apex”批量猜测，而是由每个 apex 自己的单调统计和阈值触发。人工仍可在
前端对任意 apex 启动 authoring，不受自动次数限制。

---

## 16. 其他已批准的简化

### 16.1 Package 删除

删除异步 delete saga。同步删除直接复用第 7 节唯一的 `runtime.drain(package_id)`：

```python
with runtime.drain(package_id):
    delete_package_facts_and_caches(package_id)
```

进入数据库删除前，旧 Cell 已经停止接收新调用，当前调用和既有 FIFO 已按 graceful 规则完成，Cell 进程及资源已经关闭；drain 边界中的
blocked 标记防止删除期间重新冷启动。

新规则：

- Package 0 不可删除；
- 被 current/pending apex 引用、有 enabled plan 或 unfinished authoring job 的 package 不可删除；
- 操作员先显式 rebind/disable/结束相关 job；
- 无引用 package 使用短同步事务删除数据库事实；
- COMMIT 后删除可重建 cache、package resources 和无 reachability Git ref；
- 文件清理失败只留下可维护垃圾，不恢复数据库事实；
- 不自动 drop package 业务表；
- 不保留 replacement mapping、claim epoch、FENCING/DRAINING 状态或 delete ticket。

### 16.2 测试辅助代码

只被测试使用的 metadata/schema contract helper 移到 `tests/helpers/`，不留在 `src/aichiver/`。

### 16.3 文件系统原语

文件系统威胁模型只覆盖进程崩溃、掉电、误用和普通符号链接错误；不把同 UID 恶意本机进程作为需要防御的攻击者。

所有 `O_NOFOLLOW`、atomic replace、directory fsync、plain-file/plain-directory 检查和 tree removal 集中到：

```text
src/aichiver/infra/durable_fs.py
```

业务模块不重复组合低层 syscall。

### 16.4 全局 execution gate

删除每个事务上的全局 shared gate、poison latch 和全系统 quarantine。保留：

- migration/bootstrap exclusive advisory lock；
- coordinator leadership lock；
- job lease/CAS；
- package update stop-new/drain；
- operation-specific commit-unknown readback；
- PostgreSQL transaction 与约束。

### 16.5 Authoring 进程树

保留 package lock、cgroup、timeout、kill 和进程树回收；删除 guardian 两阶段 FIFO、永久持锁和过度 readback。Authoring agent 仍是独立
长调用，不在 package Cell 内执行；但其 workflow 由全局应用进程调度，CLI 本身不能创建 `PackageRuntime`。对已有 package 的 change/reuse/repair
authoring，workflow 先进入 `runtime.drain(package_id)`；服务存活期间持续持有至工作流终态（包括失败）。
关停释放进程内 drain，持久 inactive 状态继续阻止未完成更新的旧代码冷启动。

### 16.6 HTTP 与 URL 写入

- HTTP client 在 Cell 内长期复用；
- URL discovery 使用批量 `INSERT ... ON CONFLICT`；
- 不逐 URL 建 Session；
- exact commit export 按 commit OID 缓存；
- immutable export 无需每次调用重新物化；
- frontend static release 同样按 immutable source identity 缓存。

### 16.7 Composition 与应用生命周期

一个长期 `serve` 进程中的 `AppResources`/composition root 拥有：

```text
engine/session factory
coordinator leadership
唯一PackageRuntime
resident Frontier/Periodic coordinator
Learning runtime
AuthoringService
Repositories
```

CaptureWriter 是唯一内容写入算法，由每次调用的 `ctx.archive` 绑定本次 Session 创建，不作为跨事务的共享 writer。

唯一启动顺序：

```text
解析配置
→ 取得coordinator leadership
→ 创建AppResources与PackageRuntime
→ 启动resident coordinator
→ FastAPI开始接收ordinary/operator HTTP请求
```

唯一关闭顺序：

```text
停止接收新的operator写命令
→ coordinator与workflow停止接受新任务并发出停止信号
→ 关闭PackageRuntime及全部Cell
→ 等待coordinator与workflow完成清理
→ 关闭其余AppResources
→ 释放coordinator leadership
```

先发出停止信号，再关闭 Runtime 以结束仍在等待的调用，最后 join 调度线程，避免关停互相等待。

FastAPI route、coordinator、authoring workflow 和 frontend 都注入这一份 typed resource graph。外部 CLI 只有 `OperatorHttpClient`，通过
operator HTTP API 调用应用，不构造 composition root、forkserver、Cell 或 `PackageRuntime`。纯本地/停机命令也不得导入 Runtime builder。
不再通过多个 lifecycle slot、`SimpleNamespace` 或隐藏 service locator 组装运行平面。

### 16.8 Frontend origin

保留当前选择：package frontend 与 operator console 同源。因为 package 是 fully trusted，应在安全文档明确：

- package frontend 可获得同源 cookie/localStorage/API 权限；
- 不声称浏览器 origin 隔离；
- 外部认证、Origin/CSRF 和可信发布流程是边界。

---

## 17. 目标职责与目录迁移

原图是职责示意，不要求把内聚子包强行合并为同名 `.py` 文件。实际迁移在行为验证之后单独执行：

| 职责 | 迁移结果 |
|---|---|
| 唯一 lifespan、AppResources | `src/aichiver/app.py` |
| CLI parser、HTTP client、在线/离线命令 | `src/aichiver/cli/` |
| Cell、Context、source、frontend、activation | `src/aichiver/packages/` |
| 编写、验证、审核、GLOBAL_NOTES | `src/aichiver/authoring/` |
| frontier、periodic、coordinator、Learning 接线 | `src/aichiver/crawl/` |
| CaptureWriter、Artifact、离线 replay | `src/aichiver/archive/` |
| 文件、进程、HTTP/browser、数据库锁 | `src/aichiver/infra/` |
| 稳定 SDK 与 Template Tree | `src/site_package_sdk/` |
| 独立站点实验控制器 | `local_experiments/site_ai/` |

不为目录整齐创建转发模块。目录、import 与 factory 字符串变更不得夹带算法变化；实际路径映射和独立比较见第 34 节。

## 18. 原执行阶段摘要

原第 19～31 节逐项重复了第 1～16 节的行为要求，现合并为以下阶段表；验收范围仍在第 32 节。
阶段“实现”与真实模型、规模和性能证据分开判断；后者未取得的部分见第 34～36 节及[当前状态](current-state-and-architecture-debt.md)。

| Phase | 原定范围与依赖 | 结果或保留边界 |
|---|---|---|
| 0 | 冻结合同、修复 compile/collection 基线 | 不让旧测试重新引入 disposable worker/typed codec；差异须可归因 |
| 1 | fresh schema、apex 统计与单行 authoring policy | ORM/migration/bootstrap 一致；默认权重 5/1、thresholds 50/200/500、notes AUTO；不增加兼容迁移 |
| 2 | 唯一 Runtime、forkserver Cell、长期 Pipe/FIFO、operator HTTP | 第二个 serve 在 leadership 前置检查失败；CLI 不构造 Runtime；ready/import failure 明确回传 |
| 3 | Package 0 与所有调用处切换固定入口反射 | 删除 handler/operation codec/旧 dispatch；调用处直接消费返回值 |
| 4 | Cell 资源复用与每调用 Context/事务 | Engine 在 fork 后创建；HTTP/browser 不跨进程共享；验证跨 package admission 与清理 |
| 5 | 合并 SDK，lazy exports，DefaultSiteScript | 保留 Template Tree/扩展能力；删除双 namespace 与 standard/minimal/full 模板 |
| 6 | 唯一 CaptureWriter、package-only 内容写入 | API/CLI/seed 经过 package；GET/POST、unchanged reuse 与离线 replay 保留 |
| 7 | 单 deque、ID sweep、known-COMMIT fast ingress | `0 <= p < 1`、默认 0.8；不恢复双 lane/lease/fairness 状态机 |
| 8 | apex success/failure 与阈值触发 | apex 锁保证每次最多一个未完成 job；manual 不计次，自动失败不返还次数 |
| 9 | AuthoringService/LLMAdapter、九状态 workflow、独立 notes | 原每 turn 动态配置后被撤销；实验 round 冻结仍保留；真实实验最终 notes baseline 未由本次重构产出 |
| 10 | 同步 delete/drain，删除全局 gate 与多平面组合 | 保留 leadership、job fencing/CAS 和具体业务 COMMIT readback；一次关闭全部资源 |
| 11 | operator API、HTTP CLI、前端 policy/notes/domain 视图 | 只暴露产品操作；不提供任意函数 RPC；保留 package frontend 同源信任边界 |
| 12A | 删除旧实现、孤立测试与旧入口 | 按实际引用图删除，不保留 shim；测试保护事务、并发和公开行为 |
| 12B | 行为门通过后机械迁移 | 路径映射、OpenAPI 与算法等价比较见第 34 节；不把预期目录树当实际结果 |
| 13 | 文档与最终门 | 历史通过数字只证明对应冻结树；skip、未运行模型和实验不能记为通过 |

执行中遇到未决产品取舍须先记录决定，不能用兼容层掩盖。正式 notes AUTO/MANUAL 的简单替换与实验控制 LLM
跨层优化继续分离；生产 `src/` 不承接独立实验控制流程。

## 32. Phase 13：最终文档和完成门

### 文档

重写并压缩：

```text
PRODUCT / requirements-and-framework.md
ARCHITECTURE / architecture.md
PACKAGE RUNTIME CONTRACT
PACKAGE AUTHORING GUIDE
OPERATIONS / setup-local.md
DECISIONS / 本文
```

过时带日期计划压缩为历史摘要或仅从 Git history 查询，不继续维护平行合同。

### 静态完成门

```text
python compile/import baseline
git diff --check
无旧symbol grep
fresh migration/ORM一致
frontend typecheck/build
```

建议 grep：

```text
route_for_url
OperationKind
ProcessUrlOperation
RenderOperation
BoundedFastFeedbackLane
max_burst
KnowledgeProposalStore
PackageDeleteStore
bind_learning_proxy
build_operation_service_graph
ArchiveCaptureService
router_cells
frontend_cells
ThreadPoolExecutor  # package Cell路径中
```

### 行为完成门

1. 一个单-worker `serve` 应用进程中只有一个 `PackageRuntime`，resident coordinator 与 API 同进程，CLI 只走 operator HTTP API；
2. Package 0 从零启动；
3. 同一 package 连续 100 次 Router 调用只 import 一次；
4. 同 package 调用按 FIFO 串行，不同 package 可并行；
5. frontend/periodic 缺失正常、存在时首次调用按需导入且只导入一次；
6. builtin 与稳定 SDK value 往返，package 自定义实例在 COMMIT 前拒绝；
7. soft LRU 在全部繁忙时允许超额，空闲后回收到目标；
8. authoring/activation/delete 的 drain 等待既有 FIFO、删除旧 Cell并阻止重建；
9. activation 后下一次调用加载新 commit，reject/cancel 后可重建旧 current，delete 后不可重建；
10. hard cancel 杀整个 Cell并可重建；
11. completed/skipped/deferred 正常 COMMIT，异常 ROLLBACK；
12. package transaction 与调用处后续事务按已接受的两事务语义运行；
13. manual GET/POST 经过 package并按package决定归档；
14. replay 完全离线；
15. fast probability拒绝1、内部history priority正确；
16. ID scan完整；
17. 默认三阈值自动authoring正确，manual authoring不受限制；
18. GLOBAL_NOTES AUTO无需validation直接覆盖，MANUAL简单approve/reject；
19. 主线三控制器只在local_experiments中复杂重写下一轮notes；
20. 当轮要求每 turn 动态配置与实验 round 冻结；前者已于 2026-10-04 撤销，后者继续保留；
21. PostgreSQL并发、必要commit ack loss和进程崩溃测试通过。

### 性能完成门

与 disposable-worker 基线比较：

- 热 package 调用不再重复进程启动和 package import；
- 同 package 一条长期 Pipe，无 per-call socket/connection 创建；
- HTTP/TLS 连接复用；
- 每 package 标准数据库池最多一个连接；
- optional frontend/periodic 未使用时不导入；
- 不同 package Cell 可并行；
- URL discovery 批量写入。

`max_cells` 是软回收目标，不把 RSS 有界写成完成门。不预设虚构性能数字；在最终实现上测量并记录。

---

## 33. 不变量与当前合同入口

当轮不变量已经在第 1～16 节逐项说明，不再复制第三份清单。当前产品约束见
[需求与框架](requirements-and-framework.md)，调用、资源、事务和 source 边界见
[Runtime 合同](site-ai-package-runtime-contract.md)，持久格式见[持久化原则](persistence-principles.md)。
旧实现与当前代码不一致时，必须先核对后续明确决定；不能单凭代码不同删去未完成要求。

## 34. 2026-09-06 实施与验证记录

### 行为重构

Phase 0–12A 的代码已经接线：唯一 serve/AppResources、驻留 Cell 与长期 Pipe、固定入口反射调用、每调用事务、
唯一 SDK/CaptureWriter、单队列 frontier、apex 自动 authoring、九状态 workflow、独立 GLOBAL_NOTES AUTO/MANUAL、
operator HTTP CLI 和实验 round 冻结。旧 worker/codec/settlement、多 runtime composition、全局 gate、proposal、delete saga、
重复 SDK 和 package 模板已删除。fresh migration 与 ORM 同步，不保留旧 schema 或 import 适配层。

收尾发现并修复了 fast-feedback 仍以旧 `2**22` 上限拒绝真实可逆特征键的问题；它现在复用 canonical feature-key 边界。
回归用真实 HTML extractor 产生的特征经过 ticket、one-hop frame 和 learning update，保留数量、顺序和数值合法性校验。
readiness 的未完成任务数量也已排除保留的四种终态。

迁移前完成门（实际工作树，2026-09-06）：

| 检查 | 结果 |
|---|---|
| `python3 -m pytest -q tests/unit tests/contract` | 2611 passed，0 failed，0 skipped |
| `python3 -m pytest -q -m integration tests/integration` | 371 passed，0 failed，4 skipped |
| frontend `npm test -- --reporter=default` | 14 个文件、51 passed |
| frontend `npm run build` | TypeScript 与 Vite production build 通过 |
| `python3 -m compileall -q src tests`、`git diff --check`、旧 symbol 搜索 | 通过；旧实现 symbol 和 Cell 内 ThreadPoolExecutor 零命中 |

测试通过 `rtk proxy` 执行；PostgreSQL URL 只从 `.env.local` 载入，不写入报告。集成 fixture 创建并清理独立
`wa_test_<uuid>` 数据库。unit 和 integration 使用不同的 `/dev/shm` 临时根，真实 PostgreSQL 持久化路径未替换。
四个 skip 均为固定要求 Codex CLI 0.148 的 native sandbox canary，与本机 CLI 版本不匹配；不计为通过。
日志和 JUnit 分别位于 `/tmp/aichiver-refactor-behavior-{unit,integration}.{log,xml}`。

### Phase 12B 机械迁移

迁移前快照与实际路径映射保存在
`/tmp/aichiver-phase12b-review-a38f26ab65ea4acb974937377383dfe2/`。
`path-map.json` 列出 219 个源码文件和 174 个测试文件的移动；目标路径无冲突，所有局部 conftest 的测试覆盖集合保持一致。
主仓库 index、提交和现有用户改动均保持原状。

| 职责 | 最终位置 |
|---|---|
| Runtime、Cell、Context、source、frontend、activation、同步删除 | `src/aichiver/packages/` |
| AuthoringService、LLMAdapter、jobs、review、GLOBAL_NOTES | `src/aichiver/authoring/` |
| Frontier、periodic、coordinator、应用 learning | `src/aichiver/crawl/` |
| CaptureWriter、artifact、capture persistence、离线 replay | `src/aichiver/archive/` |
| 共享文件原语、进程树、HTTP/browser、PostgreSQL leadership | `src/aichiver/infra/` |
| 公共 SDK 与 Template Tree | `src/site_package_sdk/` |
| 路由及请求/响应处理 | `src/aichiver/api/` |

第 17 节是职责图。CLI、Context、Source、db.models 等继续使用内聚子包，避免为贴合示意图把文件强行合并。
迁移只改变路径、导入、动态工厂名、文档和结构检查；API 路径、payload、配置键、磁盘状态目录、算法与事务边界不变。
新 Cell 的真实冷启动测试发现 frontend 聚合导入形成环，已把该 `__init__.py` 收为普通 marker，11 个调用方直接导入定义模块。
两个随测试目录移动的项目根路径也同步修正。没有新增 lazy wrapper 或旧 import 适配层。

独立核验比较了迁移前后的 362 个生产模块：归一化路径后，执行语句无算法变化；frontend 聚合导出的 `__all__` 移除单独登记。
64 条 route inventory 和完整原始 OpenAPI 完全相同，仅 62 个 endpoint 的 Python 模块归属变化，G2 conformance 的既有基线无需修改。
`statement-comparison.json`、`path-map.json` 与独立 `phase12b.patch` 保存在上述 review 目录。

迁移后的最终门：

| 检查 | 结果 |
|---|---|
| `python3 -m pytest -q tests/unit tests/contract local_experiments/site_ai` | 2694 passed，0 failed，0 skipped（包含 83 项实验驱动测试） |
| `python3 -m pytest -q -m integration tests/integration` | 371 passed，0 failed，4 个相同的 Codex 版本 skip |
| 独立真实 TCP API → Package 0 → Cell → PostgreSQL/packfile | 1 passed；GET/POST 各持久化一个 Capture，POST 原文逐字节一致 |
| 关闭源站后的普通 replay 与 package render | GET/POST 内容均一致；package 操作复用同一 Cell，关闭后进程/cgroup/测试库清理完成 |
| Python compile、旧模块/实现搜索、文档与 `git diff --check` | 通过 |

单元/集成日志与 JUnit：`/tmp/aichiver-refactor-completed-{unit,integration}.{log,xml}`。
真实 TCP 验证脚本：`/tmp/ac-e2e.7f1hj70e/run.py`，本次结果在
`/tmp/ac-e2e.7f1hj70e/run-70f99a4dacd64846a447bf0c7ffe2630/result.json`。
测试只替换 authoring preflight/provider factory，真实 Runtime、Cell、writer、数据库与 HTTP 均参与执行，provider 调用次数为零。
前端沿用同一份未改动源码的 51 项测试和 production build 结果；完整 API 契约对比已覆盖本次后端路径迁移。

### 测量和验证边界

迁移后在最终源码上重新运行真实 forkserver 微测量：一次冷调用 71.164 ms；同一 Cell 的 100 次热调用
mean/p50/p95 为 **0.119/0.111/0.159 ms**，router 只 import 一次，PID、Cell 和父侧 Pipe 始终相同。
20 次每次重建当前 Runtime/Cell 的对照 mean/p50/p95 为 **37.701/36.931/48.553 ms**，产生 20 个 PID 和 20 次 import。

这是 2026-09-06 冻结树的冷/热启动对照，不是旧版本基线；测试 Context 不包含数据库、HTTP、browser、模型或真实归档负载。
它证明驻留复用，不能当作生产吞吐、TLS 性能或 RSS 上限证据。完整样本当时位于
`/tmp/aichiver-runtime-measurement-final.json`；以下是当时的复跑命令，临时脚本不保证仍存在：

```bash
rtk proxy python3 /tmp/aichiver-runtime-measurement-final.py \
  --project-root /root/python_project/aichiver \
  --output /tmp/aichiver-runtime-measurement-final.json
```

迁移前样本另存为 `/tmp/aichiver-runtime-measurement.json`；不把不同工作树或不同负载下的微小时延差异解释成性能改善。

本轮未调用付费真实 LLM，也未执行真实站点实验或 Learning rollout，因此 Phase 9 所需的实验最终 baseline（上线初版
GLOBAL_NOTES）尚未产出。历史 disposable-worker 的可比性能基线、provider 质量/成本、F0/Gate A–E、长期负载与容量
验证仍未取得。当时登记的 term-mining/benchmark Hash 收尾见第 35 节及
`current-state-and-architecture-debt.md`，未因本次重构新增例外。

2026-09-06 用户确认 `fast_feedback_probability` 的初始默认值为 `0.8`，并确认移除 `archive-url --save-render`。
默认配置已同步；离线 `replay-capture --output` 保留。

确认项收尾验证：正式 policy loader 实际读取的默认概率为 `0.8`；policy、fast selector、配置校验、CLI 和 SDK contract
的既有单元测试通过，其中 CLI 回归明确验证拒绝 `archive-url --save-render`；`git diff --check` 通过。

## 35. 2026-09-06 CLI 能力验证与代码债务清理

本节保留流式挖词改动前的历史实施与验证记录。native sandbox canary 与私有 adapter 账本后来已删除，不能把这些通过数字当作当前实现验证。2026-09-07 的新词统计改动及本轮完成门见第 36 节，
不能将本节 2766/375 的结果计入新实现验证。

用户确认不再限定 CLI 版本。native sandbox canary 已删除版本判断和版本相关测试名，直接验证当前 CLI 所提供的能力。
本机实测版本 `codex-cli 0.153.4` 仅作环境记录，不是最低版本、白名单或依赖约束。

加载 `.env.local` 中的测试数据库配置后执行：

```bash
rtk proxy python3 -m pytest -q -ra --tb=short -o addopts= tests/integration/authoring/agents/codex/test_permission_profile.py
```

结果为 **4 passed，0 failed，0 skipped，3.43 秒**。覆盖真实 cgroup preflight、完整 DDL/DML 与 packfile range、
Unix socket SQL、localhost/私网/proxy transport。Unix socket 项使用隔离临时 PostgreSQL、随机 SCRAM 口令和独立普通角色；
没有修改宿主数据库认证、角色或生产权限配置。测试结束后临时 PostgreSQL、目录和 cgroup 均清理完成。
日志：`/tmp/aichiver-codex-canary-current-fourth.log`。这些 no-model canary 不替代真实模型或站点实验。
其中 cgroup 探针验证真实组的创建与回收，不代表运行中子孙进程的收容或强制终止测试。

额外审计已清理 tool-call 去重的重复 SHA：私有账本直接保存 session 假名与原 call ID 的二元组，保留跨 resume 的精确去重。
只有真正用于恢复的 session capability 保留原有批准的假名化；对外状态仍只返回计数。对应 12 项回归通过。
Learning Status UI 已删除无后端生产者的 `family_model_digest`，相关 7 项前端测试与 production build 通过。

G2 已把 dataset、experiment、sealed、trace、report 与抽样摘要改为原始输入、完整结构化状态和已有 ID：

- Freeze 在私有 `<receipt>.inputs/` 保存输入及实际源码副本；F0 只核对 train/validation，不打开 frozen-test 原文件或副本。
- Experiment bindings 保存完整 config/schema/model/train 原值和去 gold 的 validation 输入；结果另存 validation 原值供重放。
- Sealed authority 单独保存 input/gold/source/output 字节副本，gold 不进入 runner manifest、report 或参数。
- Typed trace 直接核对 ID、group、oracle 和 scenario；rollout dossier 绑定原值并返回 `dossier_path`。
- Dragnet/WPT 保留原始输入及实际选取顺序；PRNG 只接受整数 seed，不引入隐式摘要。

API app factory 支持显式注入 `Settings`，使离线 source snapshot 能读取真实 route/OpenAPI；默认启动仍按原配置流程执行。
对应 inventory、origin、console 与 Runtime isolation 的 19 项测试通过。G2 Learning 整组 281 项通过；随后修复默认目录
错误地指向仓库上级的问题，新增真实 CLI parser 默认路径回归通过。输出默认落在仓库内 `.artifacts/g2-learning-frontier/`。
独立审查确认原值绑定、gold 隔离、规范 JSON 类型比较和单次持久化语义。

完整 PostgreSQL integration 已通过 **375 项，0 failed，0 skipped，137.32 秒**，日志与 JUnit 为
`/tmp/aichiver-debt-integration.{log,xml}`。全量单元门首轮发现静态测试依赖检查漏掉 Unix socket fixture 的
`request.getfixturevalue("postgres_engine")`；现已补全字面量依赖解析，保留全部测试组织约束，对应 2 项合同测试通过。

最终完整门：

| 检查 | 结果 |
|---|---|
| `rtk proxy python3 -m pytest -ra --tb=short tests/unit tests/contract local_experiments/site_ai` | **2766 passed，0 failed，0 skipped，200.28 秒** |
| `rtk proxy python3 -m pytest -ra --tb=short -m integration tests/integration` | **375 passed，0 failed，0 skipped，137.32 秒** |
| 本轮相关 frontend 测试与 production build | 7 passed；TypeScript/Vite build 通过 |
| Python compile、活动文档路径与 `git diff --check` | 通过；40 份变更 Markdown 的 144 个本地路径链接有效 |

2766 项完整门包含 282 项 Learning Frontier、14 项 Dragnet、15 项 WPT 和 83 项独立实验驱动测试；不与分组结果重复相加。
最终单元日志与 JUnit：`/tmp/aichiver-debt-final-unit.{log,xml}`。PostgreSQL URL 只从 `.env.local` 载入测试进程，
fixture 继续创建并清理独立 `wa_test_<uuid>` 数据库。本次完整门使用的 `/dev/shm` scratch 已清理，保留日志和 JUnit。

当时 term mining 仅完成结构化 contract 和精确窗口重合计算，尚未改表或接入持久化。
当时提出的共享 run 事实表/候选观察表、最近 8 轮建议已被第 36 节的 2026-09-07 方案取代，没有建立这些表。
当时保留 Artifact、URL request-target、Git identity 和受限 session 假名化；最后一项随后随旧 adapter 账本删除，不是要求恢复的能力。
本轮未执行真实 F0、Learning rollout、付费模型或站点实验。

## 36. 2026-09-07 流式词统计实施与剩余完成门

用户要求挖词仅保留词语/词频相关统计，不保存页面信息、URL/Capture 清单、按页数截断的窗口或跨轮历史，
并明确接受历史标签修改时不逐页回扣旧贡献。旧共享 run 与候选观察表方案作废，不再等待这一选择。
归档 Capture/Artifact 继续履行归档职责；挖词没有建立另一份页面历史。

### 已采纳方案与实现

已比较固定 byte-BPE（tiktoken、Qwen/Tekken）、SentencePiece Unigram＋byte fallback、Sudachi 词级分词和
Unicode 原文候选发现。公开 tokenizer 的四条编码对照及 Sudachi 的 12 条日文/混合文本小样例均已完成，
未下载 LLM 权重、未调用模型，Sudachi 仅装在 `/tmp` 隔离环境。
结果说明子词/OOV 标志不能直接充当完整主题词判据，不证明整体准确率或性能优劣。

用户已采纳固定 Unicode 边界、开放原文短语发现和按有效文本量指数衰减，实际删除低支持词项；
不新增尚未证明收益的生产 tokenizer/词典依赖。完整分析、词表有界条件和人工词库边界见
[挖词分词与纯词统计方案](2026-09-07-term-mining-tokenization-and-streaming-statistics.md)。

2026-09-07 工作树已实现：

- `term_tokens.py` 以 NFKC/casefold、固定字素与原文跨度产生开放候选；字母/数字字素推进有效输入时钟。
  当前发现范围最多 32 字素、5 个空格分隔部分，纯无空格文字跨度 2–12 字素；同一跨度不重复计数，重叠位置分别贡献。
- `TopicTermCandidate` 保存正例/背景非负权重、入池总量基线、刻度和最新审核；`TopicTermMiningState` 单例保存全局有效输入、
  两类总量与结构化参数。旧页面窗口、fold、run/history 与挖词 SHA 已删除，fresh schema 直接更新，不建立兼容层。
- 支持与观察量按有效输入指数衰减；冷启动只使用入池后的两侧观察期，曝光不足不输出 rate/lift/score。
  平滑频率比只表示描述性关联，不是主题概率、显著性或完整短语判断。
- 新建有效 GET Capture 从当前正文及当次权威标签/profile 规则产生正例或背景贡献；复用 Capture、POST、挑战/失败/空正文跳过。
  不用可变 URL score projection 充当 gold，不声称跨页面去重或撤销历史贡献。
- `GET /api/topic-review/term-candidates` 返回当前统计与最新审核；候选 ID 以十进制字符串传输。
  `approve/reject` 可纠正，`abstain` 不写入；自动资格不限制人工审核。当时批准状态变化推进 matcher generation；该机制后来已改为提交后直接刷新，见篇首后续决定。
- 旧 `POST /api/topic-review/term-candidates/mine`、CLI `mine-topic-terms-content` 与 `--per-corpus-limit` 已删除，
  没有 refresh/mine 替代入口；UI 不再展示窗口/fold/跨轮报告。
- 所有词项共享 255 codepoint/512 UTF-8 字节上限。Matcher/page features 接受总计 4096 个规范化输入词项，
  完整匹配后每类按词项字典序保留至多 256 个命中证据并标记截断；SDK 不先截去词库后部。

### 已完成的运行与统计修复

- **提交前词级暂存已完成。** Capture 的 SAVEPOINT 内只暂存词项权重、有效单位量和类别；成功释放时归入父事务，
  rollback、失败 flush 或 Session 关闭时丢弃。根 `before_commit` 先 flush 归档写入，再锁定统计时钟并顺序应用增量，
  与 Capture 同时提交或回滚。失败后必须回滚，Session 复用不重放旧增量；暂存没有正文、URL、Capture 身份或页面边界。
  普通 `Session.commit()` 支持逐层结算 SAVEPOINT；直接提交仍有未关闭子 SAVEPOINT 的祖先事务对象会拒绝。
- **过期精确边界已完成。** 用同一浮点衰减函数核对最后仍达到阈值的整数刻度，必要时有界二分定位；
  总非负支持等于阈值保留，低于阈值实际删除未审核词。读取时过期、删后重新入池和仅有审核但尚未观察的词已处理；
  人工决定不随自动候选淘汰而失效。
- **批准词独立计数已完成。** 当前 profile 的主名、别名、音译、批准词与负词通过共享原文 span 匹配器计数，
  长名称、`C++` 等不受自动发现长度、短语或内部标点预算限制，自动与显式分支的同一次出现不重复累计。
  字节/码点上限、完整字素与自然词边界、换行硬边界仍适用；纯符号/emoji 不推进有效字素统计。
- **Artifact 复用的多余锁已移除。** `store_artifact` 先查询不可变已有 Artifact，命中直接返回；
  缺失才取得内容事务锁并二次查询，保留新建去重与 packfile 分配保护。PostgreSQL 回归验证另一事务持有相同内容锁时，
  已存 Artifact 仍可直接复用且不会重复追加字节。
- **Capture 候选 ID 改为非阻塞仲裁。** 每个候选使用 `INSERT … SELECT … ON CONFLICT … RETURNING`，
  可见已有行通过 `CASE` 跳过锁；其余用 `pg_try_advisory_xact_lock` 争取候选归属，竞争时只递增 duration tick，
  不改变完成秒或 generator slot，主键继续保证唯一性。避免持有 URL 锁时等待另一事务的同秒候选 ID。
  真实交错 PostgreSQL 回归同时覆盖同/不同 Artifact、同/不同完成秒，并以 `pg_blocking_pids` 确认预期的 URL 等待后正常提交。
- **共享词法处理移除多余临时对象。** 自然词内按顺序迭代字素，替代整词匹配对象 tuple；全文字素边界用 bytearray
  替代整数 set。语义回归与复测的出现次数、暂存、SQL 及过期结果一致；该调整减少临时内存，不建立固定 RSS 承诺。

### 已确认的词统计合同

用户已确认并采用：

1. 默认半衰期 `H = 100000` 个有效字素。
2. 首版只做关联排序与人工审核，不做自动短语完整性筛选，不自动隐藏短词。
   当前 scorer 没有组成/扩展片段比较或边界熵；不同词的观察期也可能不同，不能直接拼成可靠的包含率或 PMI。
3. 首次晚到标签不重新提交旧正文；历史标签 correction 也不追溯回扣旧贡献。

“重送”指从归档读取旧正文，再交给词统计累计，不是重新抓取网页。
抓取时按当时规则计数或跳过；稍后首次出现人工/LLM 页面标签时不补送，后续新建有效 GET Capture 使用届时的权威标签。
先抓取、后审核是正常流程；若页面只抓一次，首次审核的新标签不会为旧正文补充正例/背景词频。
这使词统计仅由新建有效 GET Capture 驱动、无需逐页消费状态；代价是不能用首次审核纠正规则误分或补记原本跳过的正文。
输入示例见挖词文档第 5.2 节。

### 测量与最终验证状态

已按提交前暂存及共享词法内存优化后的实现复测原来的两个输入，各使用独立进程与 PostgreSQL 测试库，真实传入完整 24 词 profile：

| 输入 | 有效字素 / 合并出现数 | stage / 根提交 / 合计 | SQL：stage / 提交 | 最大 SQL 批行 / bind | RSS 采样峰值增量 |
|---|---:|---:|---:|---:|---:|
| 日文/名称混合 | 10000 / 50024 | 0.149774 / 0.176294 / 0.326121 秒 | 0 / 14 | 521 / 4171 | 7.25 MiB |
| 互异 CJK | 2048 / 22462 | 0.062851 / 2.231325 / 2.294239 秒 | 0 / 50 | 1000 / 8003 | 16.11 MiB |

混合输入暂存 3×521=1563 个条目，提交后为 521 个持久候选；CJK 输入暂存 22462 个条目，持久候选同为 22462。
随后零候选输入推进时钟，实际删除全部 521/22462 个 pending 候选，只保留统计时钟；两库均已安全删除并再次核对。
853526 字素的超长完整拉丁词在优化前的采样 RSS 增量为 135.83 MiB，改为字素顺序迭代与 bytearray 边界后为 2.22 MiB。
规范化文本、word/atom 列表、边界与事务暂存仍可随输入 O(n) 增长，SQL 每批 1000 行和 4096 字素块
都不代表整段文本或根事务的内存硬上限。
这些是一次本地采样，包含 stage 与真实根提交，不包括 fixture/核验开销，不测数据库内存，也不证明生产吞吐。
旧 observe-only 测量不能替代本次结果。报告为 `/tmp/aichiver-term-stream-final-measurement.md` 与同名 JSON，
优化前报告/JSON/脚本保留在 `/tmp/aichiver-term-stream-before-measurement` 前缀下，对应词法源码为
`/tmp/aichiver-lexical-before-memoryopt.py`；前后输入、出现、SQL、expiry 和清理一致的对照记录为
`/tmp/aichiver-term-stream-measurement-comparison.json`。详细口径、清理阶段计时及限制见挖词文档第 8 节。

本轮取得的完整门结果：

| 检查 | 结果 | 日志与 JUnit |
|---|---|---|
| unit/contract/experiment | **3145 passed，0 failed，0 skipped，193.87 秒** | `/tmp/aichiver-term-stream-final-unit.log`、同名 `.xml` |
| PostgreSQL integration | **431 passed，0 failed，0 skipped，94.85 秒**，含 4 项 native 能力 canary | `/tmp/aichiver-term-stream-final-integration.log`、同名 `.xml` |
| 相关 frontend | **11 tests passed，production build 通过**；此后 frontend 未修改 | 沿用本轮已完成验证，不重复计数 |

完整门通过带 `__main__` 入口保护的本机脚本执行，以支持真实 forkserver 子进程；集成配置仅载入测试进程，不输出凭据：

```bash
rtk proxy python3 /tmp/aichiver-term-stream-check.py unit
rtk proxy python3 /tmp/aichiver-term-stream-check.py integration
```

PostgreSQL 使用真实隔离 `wa_test_<uuid>` fixture，包含 fresh schema、并发、SAVEPOINT/根事务、过期和审核路径。
文档链接与 `git diff --check` 随本次文档收口检查。第 35 节的 2766/375 及各分组历史结果不与本轮全量结果相加。
代表性语料上的完整名称/短语召回、噪声、背景计数质量和成本仍未验证；production policy 保持 `disabled`，
真实 F0、sealed replay、Gate A–E 与付费模型/站点实验没有执行。
