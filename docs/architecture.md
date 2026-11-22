# Aichiver 架构

Aichiver 在一个单 worker 的 `serve` 进程中运行 HTTP API、resident coordinator 和唯一的
`PackageRuntime`。每个 package 至多一个常驻脚本进程（Cell），写入口按 FIFO 取得执行位，只读入口可并行。
常驻服务的共享资源由宿主持有，脚本通过统一 SDK/RPC 使用；数据库保存可恢复的业务事实。

产品范围见 [需求](requirements-and-framework.md)，执行细节见
[Package Runtime 合同](site-ai-package-runtime-contract.md)。本文描述当前已实施的架构；实施清单见
[常驻脚本进程与无 ctx SDK](2026-10-07-resident-cell-runtime-design.md)，实现与验证证据见[现状](current-state-and-architecture-debt.md)。

## 资源所有权

```text
serve lifespan
└── AppResources
    ├── HTTP API / operator endpoints
    ├── resident coordinator ── frontier / periodic / workflow
    ├── PackageRuntime
    │   ├── 模板进程 ── 预加载 runtime/SDK，fork Cell
    │   ├── package A ── 写调用 FIFO / 只读直达 / 常驻 Cell（exact revision）/ Pipe
    │   ├── package B ── 写调用 FIFO / 只读直达 / 常驻 Cell / Pipe
    │   └── 每次调用 ── RunScope / Session / scratch / 调用令牌
    ├── database Engine / session factory
    ├── HostResources ── 借用上述 Engine / HTTP pool / browser manager / storage
    ├── exact-commit lifecycle runs
    ├── learning model / checkpoint writer
    └── AuthoringService / LLM adapter
```

[src/aichiver/app.py](../src/aichiver/app.py) 是常驻应用资源的组合入口。启动先取得 PostgreSQL session
advisory leadership 并清理遗留 authoring 进程，再构造资源并启动 coordinator。第二个连接到同一数据库的
`serve` 不能取得 leadership；多 Uvicorn worker 配置被拒绝。停止时先停止接收新调度，收尾调用与子进程，最后释放
leadership 和数据库资源。

API route 只使用 `app.state.resources`，调用、Runtime 状态与按 run_id 停止脚本都指向其中同一个
`package_runtime`，不另建 API 专用 Runtime。`archive-url`、`seed-topic`、`periodic-run` 和 `run-topic`
通过 HTTP 请求该进程。数据库 bootstrap/reset、migration 和离线 replay 保留独立命令。
bootstrap/reset 要求服务停止，migration 使用独立的 exclusive lock。

提交前候选工具的 `--validate` 是明确保留的例外：它在 authoring cgroup 内创建短命 Runtime、Engine 和
HostResources，使用相同数据库与 artifact 根目录执行真实 `prepare → trial → ROLLBACK`，不创建 coordinator
或 Learning owner。它供模型回合内修复候选，不能被提交后的 exact-commit validation 替代。资源统一需要比较
请求桥接、锁、取消和环境差异并验证，见[第六轮方案](2026-10-16-sixth-simplification-plan.md)。
作者的 `authoring.testing.sandbox` 也使用短命 Runtime，但它自行创建并销毁隔离 PostgreSQL、仓库和归档，
用于验证提交后读回、重入与 frontend；不连接应用数据库，不启动后台调度，也不发布候选。

resident coordinator 与有界 operator 调度共用 control lock，frontier 和 periodic 每次选择及恢复前检查 leadership。
leadership 不确定时停止新调度。资源状态由同一 `AppResources` 提供给 `/health` 和 `/api/readiness`。

## Package 执行

`PackageRuntime` 按 package 维护写调用 FIFO、至多一个常驻 Cell 和 drain 状态。Cell 从模板进程 fork：模板是全新解释器，
预加载 runtime、SDK 和常用依赖后冻结 GC，只负责 fork，从不执行 package 代码。Cell 加载一个 exact source revision。
写入口按到达顺序排队：process_url 至多并行 `router.PROCESS_URL_CONCURRENCY` 个，periodic 与 frontend action 独占写执行位；
队首独占调用等待时，后来的 process_url 不能越过它。render、admission 与 frontend.read 是只读入口，不进入写 FIFO，
不等待写队列，也不占用写并发额度；它们仍参与 Cell 启动协调、路由检查、取消和资源清理。不同 package 的 Cell 并行。
只读是入口约定，不另设 SQL 权限检查或 rollback-only 事务。调用取得执行位时读取一次路由状态；
revision 只在启动 Cell 时解析，activation 与删除都在 drain 内退役 Cell。
Cell 总数超过软目标（默认 16）时按 LRU 退役空闲 Cell，忙的 Cell 不退役；此外只在取消/超时、崩溃、drain 和关闭时结束。
空闲 Cell 的监督线程不轮询。lifecycle 使用 exact commit 的一次性 Cell。抓取、解析、发现、归档及业务编排尽量留在脚本。

常驻服务宿主拥有数据库 Engine/session factory、HTTP transport/连接池、browser 管理器和 Artifact storage；
`HostResources` 由 AppResources 组装，借用应用唯一 Engine/session factory；每次调用新建 `ProductionRunEnvironment`，
它的 close 不关闭共享资源。HTTP 每次调用的轻量 client 借用同一 transport 池，cookie 与配额回调独立；browser 在专用
asyncio 线程共享一个按需启动的浏览器，每次 fetch 独立创建和关闭 context/page。Session、根事务、deadline/cancellation、
scratch 和调用令牌按调用分配并清理；子任务共用调用 scratch，Session 和阶段控制各自隔离。持久 `current.resources()` 按 package 分目录，
独立于源码，package 负责写入的一致性。Cell 的字节码写入宿主 `runtime/pycache`，export 树保持与 Git commit 一致。

宿主以 `@register("name")` 注册函数，SDK 以 `f = expose("name")` 声明远程函数；导入不连接，Cell 启动时绑定 client，
每次调用开始时把调用令牌放入 ContextVar。方法名、args/kwargs、令牌、结果或错误用单次 pickle 编码及 Pipe
`send_bytes/recv_bytes` 传输，宿主只接受当前调用的令牌。连接按 invocation/task/request 标识多路复用；同包 admission
回调一次带整批 URL，可在原任务事务中继续调用 SDK，其他任务的请求独立处理。不使用共享内存或 `.pyi`；SDK 模块说明及宿主实现的
签名/docstring 提供模型接口信息。package 没有 `ctx`：入口只收关键字业务参数，宿主能力是自动作用于当前调用的 SDK 模块函数，
`site_package_sdk.current` 提供本次调用的 scratch/resources/deadline。数据库返回值已物化：execute 返回 rows/rowcount
字典，scalar 返回单值，scalars 返回 list；不返回活游标。脚本侧的纯计算、默认 hooks 与显式解析在 Cell 内执行，
默认网页结果的后续分析由宿主处理；Session、连接、browser 等活资源始终留在宿主。
模块全局变量在同一 Cell 的调用之间存活，只能作为可丢弃缓存。

调用只传固定入口、函数名、关键字参数和可选 URL。router 在 Cell 内选择自己的单例并执行方法，不向宿主传递实例。
返回值须能在宿主 pickle 解码（builtin 与 `site_package_sdk` 值），在最终确认前传回；传输失败不撤销此前已提交阶段，不设类型白名单。

停止排队调用时移出队列；运行中调用先拒绝新请求与未获准提交，再协作取消受管理任务，必要时结束 Cell 进程树。
宿主等待操作退出、回滚未完成事务并清理资源后才报告停止。同步 HTTP 仍需等待有界 I/O 返回，不能承诺瞬时中断。
未处理的任务异常在事务退出后持久暂停对应站点并排队 LLM 诊断；已提交阶段保留。
取消、清理与提交裁决的完整合同见 [Runtime](site-ai-package-runtime-contract.md#drain更新和取消)。

嵌套跨 package 调用只有 admission，它是只读入口，不等待目标 package 的写调用，因此不会在 FIFO 中互相等待。
宿主不把黑名单主域的调用路由给任何 package。

## 默认网页分析

`DefaultSiteScript.process_url(request)` 在脚本内执行 fetch、显式 archive 和 response postprocess，再把响应交回宿主。
SDK 的脚本侧 `HookChain` 仍可由 package 定制；宿主的 `crawl.analysis.process_page` 是固定的线性流程，不再维护另一套可变 hook/state 调度：

```text
completed 且携带 page 的结果
→ 按响应 url_kind 判断网页，缺失时才回退 MIME
→ 解码并解析发现用 DOM
→ 读取本次 learning lineage；预测开启时观察页面价值
→ 提取 references、按需构造链接特征
→ 一次 submit_discovered，清除结果中的临时 page
```

页面价值仍检查成功状态、非空正文、challenge 和标注证据；不满足价值条件不会自动跳过链接发现。
非网页不进入 HTML 分析，已有 Capture 引用保留。解码失败记录失败回执；后续宿主分析失败也不能撤销先前已提交的归档阶段。
专用脚本可自行完成业务存储和所需 SDK 提交，不要求返回网页响应；自动调度、seed 与显式抓取共用 `process_url(request)` 入口。

## 事务与持久化

平台数据库由当前代码创建，修改 schema 后重建，创建后不随意修改平台定义。生产只核对 revision，
不进行深度 schema 漂移审计。生成 prompt 动态列出主项目表并禁止更改其结构，package 可管理自建业务表。

普通 live 调用按 SDK 阶段提交，相关业务 SQL 由 `db.transaction()` 分组；异常只回滚未完成阶段。
validation 使用一次性 Cell 执行 `prepare → trial`，根事务始终 ROLLBACK。activation 使用 exact reviewed commit
执行 `prepare`，并在同一事务提交 current source、package/apex/job 和 frontend 发布事实。

`db.apex_identity` 是主域文本到整数身份的唯一登记入口。新主域先在独立短事务中提交，账号、URL、限速策略与窗口
引用该 ID；登记不创建 frontier URL、不触发 authoring，也不绑定专用 package。`urls.resolve_apex(url)` 暴露这项中性身份解析。
validation 回滚其业务写入，已经登记的主域身份与已预约配额保留，避免限速连接等待本调用尚未提交的同名主域。
限速按每次显式 GET/POST 的目标 URL 解析主域，单独请求 CDN 时使用 CDN 的 ID，重定向沿用本次预约；数据库时钟、策略与窗口在一次查询中读取。
账号通过 `(apex_domain_id, account_id)` 标识，16 位账号槽由脚本选择，SDK 默认 0，用户名和完整 Cookie 快照保留。

阶段写入与调用后的调度结算分别提交：

```text
package 调用 SDK，完成各阶段提交
→ 返回结果，宿主完成必要分析并确认结束
→ frontier / periodic 等调用处提交自己的后续事实
```

进程可能在两步间崩溃；package 数据可能已保存而调度结算尚未完成。系统接受至少一次执行，package 应使用站点原生
identity、唯一约束和幂等写入。COMMIT acknowledgement 不确定不能推断为回滚；调用处只能读取本业务已有的数据库事实
进行恢复。网络、文件、sequence 和额外数据库连接的效果不随标准根事务回滚。

Capture 内容只通过 package 的显式调用写入。第一方 `CaptureWriter` 统一完成 GET/POST identity、规范化、条件去重、
Artifact 存储和 Capture 行写入；API、CLI 和 seed 不绕过 package 写正文。`CaptureRef(kind, id)` 始终携带 GET/POST
namespace。回放读取已存数据，package render 前验证 URL、Capture 和 Artifact 的绑定。

## Source、更新与 Authoring

Package 0 首次原位修复前使用 `scripts/site_packages/0/` 的部署源码与 `deployment` revision；修复发布后也使用 commit。
生成和修复的 package source 保存在共享 bare
`packages.git`；`site_ai_packages.current_commit_oid` 是 current revision 的唯一业务事实。candidate、review 和
activation 绑定 exact commit，commit export 可由 Git 重建，Git refs 只维持对象可达性。导出、验证和 Runtime 共用
`RuntimeSnapshot`。Frontend URL 直接使用 source revision，只保留 current 的物化文件；旧静态请求返回 410、旧 action
返回 409。请求不自动补建缺失文件，Package 0 的文件在应用启动时重建。没有 release manifest 或保留期，见[发布流程](rollout.md)。

已有 package 的 authoring、activation 和删除共用 `runtime.drain(package_id)`：排队写调用退回调用端，等待已运行调用
完成及清理，退役其 Cell，然后保持 blocked；等待写调用结束期间只读入口仍可使用旧 Cell。
持久化的 job 阶段派生修改状态，重启后也维持该阻塞。
普通更新的 reject/cancel 恢复旧 current；运行错误导致的 `runtime_paused` 保持暂停，直到 LLM 明确决定原版继续，
或修复通过验证、审核和 activation。activation 切换新 current；退出 drain 后新调用才加载对应 revision。

运行错误诊断不等待自动生成阈值。非零 package 暂停其全部绑定站点；共享 Package 0 不暂停，未知错误按约一小时的批次
原位修复共享默认实现，批次证据按错误签名聚合并限长。错误与调用上下文写入 `AuthoringWorkflow.runtime_error`；明确原版继续的依据写入
`resolution`，不发布候选修改。拒绝、取消或 provider 失败不解除故障暂停。详见[运行错误处置](site-ai-package-runtime-contract.md#运行错误处置)。

删除在 drain 内同步检查 current/pending apex、enabled plan 和 unfinished job 引用。满足条件后删除数据库事实，
再清理 refs、缓存和 package resources。数据库删除已提交后，文件清理失败只留下待清理文件，不恢复 package，
也不自动迁移或删除 package 自建业务表。

Workflow 状态见[发布流程](rollout.md#current-与工作流事实)。`llm_execution_policy` 保存 CLI profiles 和各场景有序候选、session/review 策略，`/llm-config` 可实时编辑。
`SceneExecutor` 在每次 provider 调用前读取最新策略，只对额度不足、限流、模型/服务不可用顺延。
`AuthoringService` 通过统一 `LLMRequest` 提供工作目录、Prompt、
输出 schema、deadline 和可选 continuation。Codex 与 Claude adapter 分别构造本机 `codex exec` 和 `claude --print`
命令，复用同一个 CLI 执行器完成 cgroup 清理、取消、超时和事件解析；terminal 合同在 adapter 边界统一校验一次，
JSON schema 从该合同生成。页面标注使用同一调用接口。
适配器以独立回调报告 provider session ID，原始事件只用于审计。`session.json` 同时保存恢复状态、结构化结果与宿主计量，不再另外写 `result.json`；无需回放原始事件。各生成/修复场景分别选择新会话或续接前序；跨 CLI 环境时保留候选代码与任务上下文并开新会话。
完整上下文与每次实际请求分别保存，见[请求审计](rollout.md#prompt-与请求审计)。
`authoring_workflows` 保存包所有权、候选、审核与依赖；`llm_jobs` 每行只代表一次 Discovery、生成/修复或 LLM 审核。
完成的执行 ID 不再重新排队，后续阶段及显式重试创建新 ID。人工审核、依赖等待及发布不占 LLM 队列。
待执行候选使用内存优先级队列，默认容量 128、低水位 32；运行中的任务已出队。
启动先从完成游标顺序分批扫描到本轮固定尾部，扫完才分配名额；低水位触发下一轮，空闲时不反复扫描。
入队时若满，只允许更高档任务替换最低档最早入队项；被淘汰者仍持久为 queued。
新任务提交后仅在能压过现有较低档候选时走快速插入，否则留待 sweep；空队列由 sweep 填充。
优先档为运行故障修复（Package 0 最先）、已有候选的返修与人工修复、Discovery、新生成；同档按本轮入队顺序取出，
不保证跨轮执行 ID 全局有序。事务提交通知唤醒单实例 leader，依赖解除只按受影响主域和包重新判断。
`llm_scheduler_state` 将注册尾部与完成前缀游标持久化；事务计数器保证较小 ID 不会晚于已扫描尾部提交。
完成恰好位于游标下一位时，查询首个未终结 ID 并跨越连续终态；运行中、未入队或被淘汰任务都阻止游标跨越。
重启仅将尚未完成的 running 恢复为 queued，并重建内存队列；已完成 CLI 的检查点直接重放结果。
详见[调度与恢复](llm-job-scheduling.md)。
Discovery 输出 action、package_id、apex_id 与理由，理由交给随后的 Authoring。生成 prompt 由 `prompts.py` 的固定段落、
全文注入的设计原则、平台表清单和 TARGET CONTEXT 组成；续接同一 provider 会话时只发送场景说明、终止合同和 TARGET CONTEXT。
提交前宿主要求非 Package 0 候选有 `SITE_NOTES.md`，并把 `bind_apexes` 规划为仅含主域 ID 与原 package ID 的
`authoring_workflows.apex_bindings`；缺失主域身份此时独立登记，API 在读取时关联域名展示。
候选检查与精确提交验证复用静态资源物化检查；验证成功和失败共用报告，保留耗时、当前阶段、prepare/trial 各阶段 SDK 计数，
失败附限长包内 traceback。任务上下文、提交理由和本轮证据目录按 job 与候选 commit 持久化，交给独立审核。
activation 在同一事务中逐项核对并应用附加主域绑定，
从其他生成包迁移主域只能经人工审核。

URL 状态继续采用热冷拆分，状态表按定长宽度排列并删除无调度消费者的 `last_processing_success_at`。
当前标签直接以 URL ID 为主键；默认包失败事件不重复保存恒为 0 的 package ID，诊断汇总流式读取完整证据，
每组仅保留两条摘要样本。Overview/Crawl 的 URL 规模读取 PostgreSQL 表统计估值，未知时返回 null；小型控制表仍精确计数。
展示缓存不参与业务判断，`run-topic` 只返回本轮阶段结果，不在结束时扫描全库 URL/Capture 计算 totals。
`authoring_workflows` 持久记录当前生成场景、自动审核循环来源/轮数和转人工标志。LLM 审核对 exact candidate commit 只读，
modify 进入修复、重新验证和重审；轮数达到配置上限后转人工或停止。不审核仍保留 exact-commit validation 和 activation prepare。
正式共享 GLOBAL_NOTES 的 AUTO 在 turn 后直接替换，MANUAL 只做独立的 approve/reject。实验 round 的冻结输入及跨轮
notes 控制位于 `local_experiments/`；实验服务复用正式 lifespan，在 coordinator 启动前冻结配置。

## Frontier、Learning 与 Template Tree

协调器维护首抓和复抓两个内存队列，并跨队列排除已在途的 URL。首抓按分层 rank 与 URL ID 从持久事实重建；复抓保存固定 tail、策略、阈值和安全完成水位。两者都有工作时由 `recrawl_share` 分配复抓比例。默认发现一次提交规范化的整页链接，按来源页分位、关键词和抽样决定网页准入。

应用进程拥有唯一页面模型及 checkpoint，Cell 的 SDK 通过 Pipe 查询预测与 lineage，每次调用复用首次取得的快照。有效分类在当前标签提交后训练，自动采样以有界 FIFO 派发，人工标注优先。详细调度、分层和故障恢复见 [G2](g2-topic-frontier-loop.md)；模型和标注参数见[运行合同](site-ai-package-runtime-contract.md#urldiscoverylearning-与-frontier)。

SDK 保留 HTML、JSON、text 处理、默认 hooks 与显式 archive/render，也保留
[Template Tree](template-tree-codec-contract-reference.md) 的归纳、抽取、render 和 drift 检查。
Template Tree 是正文表示工具，与 package source revision 无关。

## 可信代码边界

package 是完全可信的应用代码，Cell 进程是执行与资源生命周期边界。package 可以导入自身模块、第三方依赖和 `aichiver.*`，
也可以另开连接、访问网络和文件。通过 prompt 约定使用 SDK，不新增权限或安全校验；绕过 SDK 的效果不纳入受管理清理保证。
稳定接口集中在按需导入的 `site_package_sdk`；内部模块不承诺稳定。

固定入口验证依靠 exact source 的真实 import 和 lifecycle 执行。HTTP 同源检查、Capture graph 验证、数据库约束和具体
业务 CAS 各自保护其事实；进程清理与调用 deadline 不构成不可信代码的权限隔离。

当前 Runtime 位于 `src/aichiver/packages/`，authoring 与调度分别归属 `src/aichiver/authoring/` 和
`src/aichiver/crawl/`。具体导航与保留的内聚子包见[仓库结构](repository-structure.md)。
