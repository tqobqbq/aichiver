# 主线三：常驻脚本进程与无 ctx SDK

本文记录 2026-10-07 用户确认的设计。它替代[并行脚本与统一 RPC](2026-10-04-parallel-script-rpc-design.md)中
“每次运行一个独立进程、不保留驻留 Cell/FIFO/LRU”的执行模型；宿主唯一持有资源、统一 SDK/RPC、事务与提交语义保留。
实施状态记录在本文末尾。

## 实测依据

2026-10-07 在本机（Python 3.12、Linux 6.8）用顺序小样本测量，宿主环境为桩，只反映 runtime 自身开销，未做负载压测。

| 场景 | 每 call 进程开销 |
|---|---|
| 原模型，按 `python -m aichiver.main serve` 启动 | 空 router 129 ms，Package 0 142 ms，生成包（约 3 千行）153 ms |
| 专用模板进程 fork 一次性进程 | 3.6–4.8 ms |
| 常驻 Cell 热调用 | 63–75 µs |
| 两种模型都有的宿主事务与 scratch（本机 PostgreSQL） | 0.18 ms |

原模型的成本来自：forkserver 子进程按 spawn 语义重跑 `__main__`（约 87 ms，CLI 链带进 fastapi 等 131 个模块）、
runtime 未预加载（约 23 ms）、默认 pipeline 导入（约 28 ms）、package export 没有字节码且每次重新编译（生成包约 13 ms），
以及每 run 迁移 cgroup（run 稀疏时 6–15 ms）。子进程在执行 package 代码前要消耗 107–129 ms CPU。

常驻 Cell 私有内存约 4–5 MB（模板进程约 48 MB 由所有 Cell 共享）。SDK RPC 全路径一次往返 16.7 µs。
共享内存在大 body 上比现在快约 10 倍，但在抓取耗时中占比低于 1%，本轮不做。

## 已确认的决定

1. 常驻的目的：降低每 call 开销；原则上不为每个 call 新建进程。
2. 每个 package 至多一个常驻 Cell，绑定 exact revision。宿主按 apex 路由到 package，Cell 内的 `router.py` 再路由；
   Cell 一直存活，直到被退役。
3. 暂不考虑同 package 并行：每个 package 一个 FIFO，Cell 一次只执行一个 call。
4. LRU 使用软目标：Cell 总数超过目标时，按 LRU 顺序退役空闲 Cell（不在运行且队列为空）。忙的 Cell 不退役，
   负载高时总数可以超过目标。除此之外不按失败、调用次数或内存回收 Cell。
5. 去掉 `ctx`：入口只接收业务参数（关键字参数）；宿主能力全部通过 SDK 模块函数使用，函数自动作用于当前 call。
6. 冷启动和一次性进程使用专用模板进程（全新解释器、预加载、`gc.freeze()`、按请求 fork），不再使用
   multiprocessing forkserver。整个 Runtime 只有一个模板进程，首次需要 Cell 时才启动；暂不在服务启动时预启动。
7. package 字节码由 Cell 写入宿主缓存目录（`sys.pycache_prefix`），每个 revision 首次导入时编译一次；export 树保持
   与 Git commit 一致。
8. admission 批量化：discovery 按目标 package 分组；同 package 一次回调处理整批 URL，跨 package 每个目标 package 一次调用。
   package 仍逐个 URL 实现 `can_admit_url`。
9. 脚本可调用的宿主函数只有一张 `@register` 表；learning、HTTP 配额、跨 package admission 等宿主内部服务直接调用，
   不再按名字二次转发。
10. 嵌套跨 package 调用在 FIFO 下可能互相等待：A 的 call 等 B 的队列，同时 B 的 call 等 A 的队列。本轮不处理、
    不增加代码，只在文档说明；两个 call 都会在各自 deadline 到期后失败。以后视情况再加规则，候选做法是目标 Cell 忙时
    改在一次性进程中执行。

## 执行模型

```text
宿主（serve）
├── AppResources：Engine/连接池、HTTP transport、browser、artifact storage、learning 模型
├── PackageRuntime
│   ├── 模板进程：全新解释器，预加载 runtime/SDK/依赖后 gc.freeze()，按请求 fork
│   ├── 每个 package：一个 FIFO，至多一个常驻 Cell（exact revision）
│   └── 全局 LRU：空闲 Cell 的退役顺序，软目标默认 16
└── 每个 call：Session/根事务、cookie、browser context、scratch、deadline、call 令牌
Cell（一个 package revision，一次一个 call）
└── router.select → package 代码 → SDK 函数 → RPC → 宿主
```

一次 call 的顺序：

1. 进入该 package 的 FIFO 排队，deadline 从此开始计算，包含排队时间。
2. 到达队首后解析 current revision；revision 已变化时退役旧 Cell。
3. 没有可用 Cell 时从模板进程冷启动一个（约 4–5 ms，另加 package 导入）。
4. 宿主建立本次 Session、根事务、scratch 和 call 令牌，把函数名与关键字参数发给 Cell。
5. Cell 执行期间的 SDK 调用由宿主在本次 call 的作用域内执行；同 package admission 通过回调回到同一个 Cell。
6. 结果完整编码并传回后，宿主裁决 COMMIT 或 ROLLBACK，清理本次资源。
7. Cell 回到空闲 LRU；总数超过软目标时退役最久未用的空闲 Cell。

取消与超时：

- 排队中的 call 直接移出队列，不产生任何效果。
- 运行中的 call 终止其 Cell：向进程组发 SIGTERM，在 shutdown timeout 内收尾，必要时 SIGKILL，可用时一并
  `cgroup.kill`。宿主取消本次 PostgreSQL driver 操作和 browser 请求，等受管理操作退出后回滚并清理，然后才报告停止。
- 队列中排在后面的 call 不受影响，由新启动的 Cell 继续执行。
- 提交与取消仍由同一状态裁决先后；已提交的效果保留。

Cell 只在以下情况结束：LRU 退役、所执行的 call 被取消或超时、进程崩溃、drain（authoring、activation、删除）、
revision 变化、应用关闭。进程组和可用的 cgroup 在 Cell 启动时建立一次，结束时回收整个进程树。

`drain(package_id)` 拒绝该 package 的新 call，等待已接受的 call（包括排队中的）完成，然后退役该 package 的 Cell。
lifecycle validation/activation 为 exact commit 启动一次性 Cell，不进入 FIFO 和 LRU，执行完即结束。

## 无 ctx 的 package 合同

| 文件 | 入口 |
|---|---|
| `router.py` | `select(url, function_name, kwargs)`，通常返回 `getattr(site, function_name)(**kwargs)` |
| `lifecycle.py` | `prepare()`、`trial()`，返回 `None` |
| `periodic.py`，可选 | `task(**kwargs)`；绑定 apex 的 plan 以 `apex_id=` 传入 |
| `frontend.py`，可选 | `action(payload)` |

站点对象的方法签名为 `can_admit_url(url)`、`process_url(request)`、`capture_url(url, *, method=..., ...)`、
`render(url, capture)`；process hook 为 `hook(script, state)`。入口参数一律按关键字传递，不使用位置参数。

| SDK 模块 | 能力 |
|---|---|
| `db` | `execute`、`scalar`、`scalars`，使用本次根事务，结果已物化 |
| `http`、`browser` | `get`/`post`、`fetch`，返回 `FetchedResponse` |
| `archive` | `store_response`、`store_response_if_changed`、`capture`、`read`、`store_artifact` |
| `urls` | URL 提交、状态更新、page reward 与 selected GET 的 fetch observation |
| `periodic`、`packages`、`url_blacklist`、`learning` | 定时注册、目标 admission、黑名单、只读预测与 lineage |
| `current` | 本次 call 的 `package_id()`、`scratch()`、`resources()`、`deadline()`、`remaining_seconds()`，不经过 RPC |

Cell 在每个 call 开始时把本次 call 的令牌放入一个 ContextVar，结束时清除；SDK 每次 RPC 都带上令牌，宿主只接受
当前 call 的令牌。没有当前 call 时 SDK 函数直接报错。在 call 内另起线程使用 SDK 时，需要用
`contextvars.copy_context().run(...)` 启动该线程的目标函数。

apex 等身份信息直接来自参数：`ProcessUrlRequest` 带有 URL、URL ID 与 apex，`can_admit_url` 的 URL 自身包含 apex。
原 `ctx.for_apex` 与多视图机制没有使用者，一并删除。

## 跨 call 状态

常驻 Cell 中，模块级对象（常量、单例及其属性、`lru_cache`、类属性）在同一 Cell 的所有 call 之间存活，
直到 Cell 结束；它们不是由宿主传递，而是留在 Cell 进程内存里。规则：模块全局只能放删除后不影响任何结果的东西。

- 允许：编译好的正则、常量表、包内静态配置、site 单例及其构造时建立的 hooks/pipeline、纯函数的有界缓存、
  从 `current.resources()` 读出且不会被改写的只读数据。
- 禁止：保存本次 call 的数据（请求、响应、数据库结果副本、“已见 URL”集合等随 call 增长的累积）、在单例上保存
  本次状态、自建 HTTP client/数据库连接/浏览器/线程池等资源、修改 `os.chdir`、`os.environ`、`sys.path`、
  全局 socket timeout、logging 配置或给第三方库打补丁。

理由：任何 call 都可能落在新启动的 Cell 上，validation 也总在一次性进程中运行，只在常驻 Cell 上出现的行为无法被验证。
令牌机制保证已结束 call 的引用不会误作用到新 call。

## 已知限制

- 嵌套跨 package 调用可能互相等待直到 deadline（决定 10）。
- 同 package 串行：抓取、periodic 与 frontend action 互相排队；单站点抓取的有效并发为 1。
- 只在常驻 Cell 上出现的跨 call 问题，一次性进程中的 validation 检查不到。

## 实施清单

2026-10-07 全部完成。

| 范围 | 内容 | 状态 |
|---|---|---|
| 模板进程 | `src/aichiver/packages/template.py`：全新解释器、预加载、`gc.freeze()`、fork、pidfd | 已完成 |
| 常驻 Cell | `src/aichiver/packages/cell.py`：一次一个 call、令牌、监督线程、进程组与 cgroup | 已完成 |
| Runtime | `src/aichiver/packages/runtime.py`：FIFO、LRU 软目标、drain、取消、lifecycle 一次性 Cell | 已完成 |
| SDK | 去掉 ctx 与 context 协议，新增 `current`，默认 hooks 与 `DefaultSiteScript` 不再接收 ctx | 已完成 |
| 宿主接口 | 一张 `@register` 表；删除按名字转发的服务层 | 已完成 |
| Admission | discovery 按目标 package 批量；跨 package 每目标一次调用 | 已完成 |
| 字节码缓存 | Cell 使用宿主 `pycache` 目录；export 丢弃时清理对应缓存 | 已完成 |
| Package 0、prompt、文档、测试 | 同步到无 ctx 合同与常驻模型 | 已完成 |

删除的模块：`src/aichiver/packages/services.py`、`src/aichiver/packages/lifecycle.py`、`src/site_package_sdk/context.py`、
`src/site_package_sdk/remote.py`。行为变化：绑定 apex 的 periodic plan 调用时多收到 `apex_id=` 关键字参数。

## 验证记录

2026-10-07，本工作树，源码静止时用系统 Python 运行：

| 命令 | 结果 |
|---|---|
| `python3 -m pytest`（unit + contract，默认排除 integration） | 3415 项全部通过，215 s |
| `python3 -m pytest -m integration tests/integration`（本机 PostgreSQL） | 499 项全部通过，119 s |

首次全量运行时 `tests/unit/api/test_inventory.py` 失败，与本轮无关：10-06 新增的
`POST /api/site-ai/jobs/{job_id}/resume` 未进入 10-05 生成的路由清单。随后按用户要求重新生成清单，并精简为只列
方法与路径（删去 tags、按 tags 推断的 readiness 分类和 endpoint 名，CLI 改为输出到 stdout），再跑上面两组全量。

经完整 `PackageRuntime`（宿主环境为桩，顺序调用，未做负载压测）的小样本测量：

| 场景 | 结果 |
|---|---|
| 首次调用（含模板进程启动与预加载，每个 Runtime 一次） | 约 290 ms |
| 模板就绪后新 Cell 的首次调用（最小 package） | 中位 3.35 ms，最小 2.94 ms |
| 热调用（最小 router，200 次） | 中位 88 µs |
| 热调用（Package 0 `can_admit_url`，200 次） | 中位 105 µs |
