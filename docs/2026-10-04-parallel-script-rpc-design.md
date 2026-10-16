# 主线三：并行脚本与统一 RPC

> 2026-10-07 起，执行模型由[常驻脚本进程与无 ctx SDK](2026-10-07-resident-cell-runtime-design.md)替代：
> 每个 package 一个常驻 Cell、FIFO 与 LRU 软目标，SDK 不再使用 `ctx`。本文的宿主唯一资源、统一 register/expose RPC、
> 事务与停止语义仍然有效；“每次运行独立进程、同 package 并行、不保留驻留 Cell/FIFO/LRU”的部分只作为历史记录。

本文件记录 2026-10-04 用户确认的设计，替代此前驻留 Cell、同 package FIFO 和 Cell 自建重资源的决定。
实施于 2026-10-05 完成，以下合同对应当前实现。验证范围与最终工作树结果在本文末尾单独记录；
实现完成不代表真实模型质量、远端站点覆盖或容量指标已经验收。

## 已确认的边界

- 主流程尽量收缩。抓取、解析、发现、归档、periodic、frontend 等站点业务由 Site-AI package 实现；宿主提供所需接口，
  保留运行监督、共享资源管理、事务与一致性、调度结算和 exact-source 发布等必要机制。
- package 是可信应用代码。通过 prompt 要求模型使用 SDK，不增加权限系统、沙箱、安全校验或 import 限制。
  直接网络、文件、额外连接等 Python 能力不因此被禁止；受管理资源的停止与清理保证以遵守 SDK 约定为前提。
- 脚本可以并行运行，包括同一 package 的多个 run。每次运行使用独立 forkserver 进程、双向 Pipe 和宿主 RunScope，
  结束即回收，不保留驻留 Cell、同 package FIFO、空闲进程 LRU 或模块全局状态的跨运行语义。
- 不采用线程作为脚本的强制终止边界。宿主可以用线程并发服务受管理接口，但不将脚本代码放入宿主线程执行。
- 本轮不使用共享内存、mmap 或大数据句柄传输，不生成 `.pyi`，不为 IDE 补全建立第二份接口定义。

## 资源只有一个宿主所有者

```text
脚本 run A → SDK → Pipe A → RunScope A ┐
脚本 run B → SDK → Pipe B → RunScope B ├→ AppResources 共享资源
脚本 run C → SDK → Pipe C → RunScope C ┘
```

AppResources 是生产资源的唯一组合入口，拥有数据库 Engine/session factory、HTTP transport/连接池、browser 管理器、
Artifact storage、Learning 模型与 checkpoint writer。各 run 借用这些资源，不在脚本进程重建它们。

`HostResources` 借用 AppResources 已有的 Engine/session factory，拥有共享 HTTP、browser、storage 与 blacklist；
每次运行新建 `ProductionRunEnvironment`，关闭它不关闭共享 owner。应用停止时先收尾运行，再关闭共享资源，最后释放 Engine。
HTTP 每个 run 的轻量 client 借用同一 transport 池，独立保存 cookies 和配额回调。browser 使用一个按需启动的浏览器和专用
asyncio 线程，每次 fetch 新建并关闭 context/page；同 run 的多次 browser fetch 也不隐式共享登录状态。

Session/根事务、HTTP cookie 状态、browser context/page、scratch、deadline/cancellation 和本次 discovery 属于 run，
不能作为可变全局状态交给并行脚本共享。必要的借出连接与独立运行状态不属于重复资源中心。
持久 package resources 仍按 package 分目录；并行写入的一致性由 package 使用事务或原子文件操作维护。

## 一套 SDK，一套 RPC

宿主显式注册接口实现，统一 SDK 声明远程函数：

```python
# 宿主：aichiver.packages.rpc 中的实现
@register("db.scalar")
def scalar(run, context, statement, parameters=None):
    return context.db.scalar(statement, parameters)

# SDK：site_package_sdk/db.py
from .rpc import expose
scalar = expose("db.scalar")

# package：普通模块调用，不需要自行创建 client
from site_package_sdk import db, http
count = db.scalar("SELECT count(*) FROM my_entries")
response = http.get(url, timeout_seconds=20)
```

`register` 维护宿主方法名到函数的映射，宿主统一注入本次 RunScope 与 operation context；HTTP 等标准 context 能力
从显式方法清单批量注册，数据库结果物化等特殊处理用独立注册函数实现。`expose` 创建本地代理，不向宿主重复注册。
SDK 导入不连接、不发消息。运行器在脚本进程启动时绑定该进程的 RpcClient，真正调用时传方法名、args、kwargs 与 context_id。
宿主从连接取得 RunScope，并在该 scope 内解析 context_id；Session、连接和服务实现不传给脚本。

模型读取 SDK 模块说明、对应宿主实现的签名/docstring 及[编写指南](script-authoring.md)；不生成 `.pyi`，
不为类型补全维护第二套签名。默认 hooks、HTML/JSON/text 解析、Template Tree 等纯计算继续在脚本内执行。
脚本 `ctx` 保存 identity、目录和绑定指定 context 的 SDK 代理。直接导入的模块函数默认使用 run 的根 context（context_id=0）；
使用 `ctx.for_apex(...)` 的派生视图或 admission callback 提供的站点视图时，调用相应 `ctx` 上的代理。

数据库 RPC 在宿主读取并关闭结果对象，再返回普通数据：

| SDK 调用 | 返回值 |
|---|---|
| `db.execute(statement, parameters=None)` | `{"rows": list[dict], "rowcount": int}`；无返回行时 rows 为空，rowcount 沿用驱动语义，可为 -1 |
| `db.scalar(statement, parameters=None)` | 第一行第一列，没有行时为 None |
| `db.scalars(statement, parameters=None)` | 每行第一列构成的 list |

字符串 SQL 使用 `:name` 参数，也可传可序列化的 SQLAlchemy statement；接口不返回活游标、Result 或 Session。
`ctx.db` 与模块 `db` 使用同一事务。结果一次性物化，大查询由脚本用 SQL 分页；插入、更新可批量传参数减少往返。

通信使用 `multiprocessing.Pipe`，统一 pickle 编码后 `send_bytes/recv_bytes`，每条消息仅编码一次。
参数、结果、稳定 SDK value 和正文 bytes 走同一通道；Session、连接、browser 等活资源不跨 Pipe。
每条连接只允许一个同步调用栈，不并发多路复用；不同 run 的连接由宿主并发处理。
同 package admission 由宿主通过固定 callback 请求本次脚本的 router，仍使用同一根事务；callback 内可以继续调用 SDK，
各层按栈顺序同步处理，不把动态 package 代码导入宿主。
不引入请求多路复用、远程对象系统、消息队列、网络 RPC 框架或额外协议兼容层。
批量查询、URL 提交与模型预测应提供自然的批量接口，减少逐项往返。

## 停止、提交与清理

停止由独立监督路径处理，不能排在同一条被耗时接口阻塞的普通 RPC 队列后面：

1. 独立监督器裁决本次 run 停止，设置取消信号并拒绝新调用和未获准的提交。
2. 立即向脚本进程组发 SIGTERM；在 shutdown timeout 内收尾，必要时 SIGKILL。已有可写 cgroup 时一并回收其进程树。
3. 取消该 run 的 PostgreSQL driver 操作和 browser 异步请求；跨 package 同步调用派生出的 run 继承取消信号。
4. 等待宿主受管理操作结束，由资源所属线程回滚未提交根事务，关闭 browser context、释放连接并删除 scratch。
5. 全部清理成功后才报告停止完成；清理失败传播错误，取消接口不返回成功。其他独立 run 继续运行。

这里没有先让脚本继续业务执行的额外取消宽限期；shutdown timeout 用于终止与回收进程。
同步 HTTP 在发送、重定向和读取正文期间检查取消，每个 I/O 阶段使用请求 timeout 与剩余 deadline 的较小值；
没有显式阶段 timeout 时使用默认值。已经阻塞的 I/O 要先返回或超时，宿主才能完成后续清理。
这不是 HTTP 请求总墙钟的严格截止保证，也不能把系统 DNS 或自定义阻塞 transport 当作可瞬时中断的线程。

提交与停止必须有明确先后裁决：停止先获准则拒绝新提交；提交先获准则确认其数据库结果后保留已完成效果。
不能在另一个线程仍使用 Session 时并发 rollback/close，也不能强杀拥有全部共享资源的宿主来清理单个 run。
底层操作不能立即取消时，依靠其 timeout 收尾并持续保持 stopping 状态，不虚报已停止。

所有 live 正常返回仍先完整序列化结果再提交根事务，包括 completed/skipped/deferred/render；异常回滚。
validation `prepare → trial` 只保证根事务回滚；activation 的 `prepare` 与 current/package/apex/job/frontend/periodic
发布事实同一事务提交。COMMIT acknowledgement 不确定时按已有业务事实恢复，不推断为 rollback。
已提交操作和已经发送的外部请求不能撤回；系统接受至少一次执行，不增加通用 exactly-once 账本。

运维入口为 `GET /health` 的 `runtime.package_runtime`：返回 active_count、blocked_package_ids 及每个 run 的
run_id/package_id/revision/pid/state。`POST /api/operator/scripts/{run_id}/cancel` 等待该 run 的停止与清理，
返回 `{"run_id":"…","stopped":true}`；运行不存在或已经结束返回 stopped=false。提交先获准时已完成效果仍然保留，
stopped=true 不构成零效果证明。run_id 只标识内存运行，不持久化为任务账本。

## 保留的必要宿主流程

- Source revision 在每个 run 内固定；validation 和人工 review/activation 继续绑定 exact Git commit。
- `drain(package_id)` 拒绝该 package 的新 run，并等待全部已接受 run 完成及清理。drain 持续期间不能冷启动；
  authoring 的持久 inactive、reject/cancel 恢复及 activation 原子切换保持原语义。
- package 提交与 frontier/periodic 后续结算仍是两个事务，保留对应 CAS 与不确定结果恢复。
- fast feedback/discovery/学习 ingress 只能在 package COMMIT 明确成功后发布。
- Capture graph、URL identity、数据库唯一约束及发布边界仍承担数据正确性；不因可信代码而删除必要不变量。

## 已完成的实施

| 范围 | 当前实现 |
|---|---|
| 并行执行与独立停止 | [runtime.py](../src/aichiver/packages/runtime.py) 按 run_id 管理运行；[cell.py](../src/aichiver/packages/cell.py) 的 ScriptRun 负责一次进程、监督与清理；保留 package drain，移除 FIFO/LRU/max_cells |
| 共享 owner 与每次事务 | [factory.py](../src/aichiver/packages/factory.py) 构造 HostResources；[environment.py](../src/aichiver/packages/environment.py) 提供 ProductionRunEnvironment；[app.py](../src/aichiver/app.py) 统一组装与关闭 |
| 注册接口与统一 SDK | [宿主注册表](../src/aichiver/packages/rpc.py)、[SDK RPC](../src/site_package_sdk/rpc.py) 与各 SDK 模块统一处理声明、编码、错误与回调；无共享内存和 .pyi |
| HTTP 与 browser 并发 | [http.py](../src/aichiver/infra/http.py) 共享 transport、隔离 cookie/cancel/配额回调；[browser.py](../src/aichiver/infra/browser.py) 共享异步浏览器 owner、独立请求 context |
| 业务边界与运维 | lifecycle/activation、同包 admission、frontend/periodic 与 post-commit discovery 接入；health 展示 active runs，operator 按 run_id 取消 |
| 文档与生成约定 | 当前架构、Runtime 合同、编写指南与生成 prompt 使用相同接口和事务语义，不保留旧驻留 Cell 兼容层 |

## 验证记录

本轮已执行针对性单测、进程测试和真实 PostgreSQL 集成，覆盖同 package 并行、单 run 取消、停止与提交的两种先后顺序、
脚本异常退出期间的宿主操作取消、live/validation 派生运行的取消传播、祖先取消在接口及提交边界的同步检查、
drain、exact-source validation/activation、HTTP 连接复用与 cookie 隔离、fetch observations
和 post-commit discovery。真实 PostgreSQL 测试通过 SDK 执行并行 pg_sleep，验证只回滚被取消的事务、另一事务继续提交、
共享连接池归还连接并移除运行临时目录。浏览器还完成了本机 HTTP 服务上的两个真实 Chromium 并行请求与关闭冒烟。

2026-10-05 最终工作树串行运行完整 pytest：**3,858 passed**，耗时 381.96 秒；其中 unit/contract 3,369 项、
integration 489 项，真实 PostgreSQL 已启用。仅有 Starlette/httpx 与 AnyIO 的两个上游弃用警告，没有取消信号资源泄漏警告。
运行时覆盖默认的 integration 排除选项：

```bash
rtk proxy .venv/bin/python -m pytest \
  -o 'addopts=-p no:nengo --strict-markers --import-mode=importlib' -q
```

数据库连接通过 `AICHIVER_TEST_POSTGRES_URL` 配置。文档相对链接与测试路径合同检查通过，`git diff --check` 通过。

未进行极限负载压测。上述功能证据不证明远端网站覆盖、付费模型质量、生产吞吐或 RSS 上限；旧驻留进程的性能记录
不用于推导本次架构的启动与通信成本。
