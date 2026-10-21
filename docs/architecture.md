# Aichiver 架构

Aichiver 在一个单 worker 的 `serve` 进程中运行 HTTP API、resident coordinator 和唯一的
`PackageRuntime`。每个 package 至多一个常驻脚本进程（Cell），同 package 的调用按 FIFO 串行，不同 package 并行。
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
    │   ├── package A ── FIFO / 常驻 Cell（exact revision）/ Pipe
    │   ├── package B ── FIFO / 常驻 Cell / Pipe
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

API route 只使用 `app.state.resources`。`archive-url`、`seed-topic`、`periodic-run` 和 `run-topic`
通过 HTTP 请求该进程；operator API 也提供按 run_id 停止脚本的入口。数据库 bootstrap/reset、migration 和离线 replay
保留独立命令。bootstrap/reset 要求服务停止，migration 使用独立的 exclusive lock。

提交前候选工具的 `--validate` 是明确保留的例外：它在 authoring cgroup 内创建短命 Runtime、Engine 和
HostResources，使用相同数据库与 artifact 根目录执行真实 `prepare → trial → ROLLBACK`，不创建 coordinator
或 Learning owner。它供模型回合内修复候选，不能被提交后的 exact-commit validation 替代。资源统一需要比较
请求桥接、锁、取消和环境差异并验证，见[第六轮方案](2026-10-16-sixth-simplification-plan.md)。

resident coordinator 与有界 operator 调度共用 control lock，frontier 和 periodic 每次选择及恢复前检查 leadership。
leadership 不确定时停止新调度。资源状态由同一 `AppResources` 提供给 `/health` 和 `/api/readiness`。

## Package 执行

`PackageRuntime` 按 package 维护写调用 FIFO、至多一个常驻 Cell 和 drain 状态。Cell 从模板进程 fork：模板是全新解释器，
预加载 runtime、SDK 和常用依赖后冻结 GC，只负责 fork，从不执行 package 代码。Cell 加载一个 exact source revision。
写入口按到达顺序排队：process_url 至多并行 `router.PROCESS_URL_CONCURRENCY` 个，periodic 与 frontend action 独占执行；
render、admission 与 frontend.read 是只读入口，不排队，可与该 package 的任何调用并行。不同 package 的 Cell 并行。
调用取得执行位时读取一次路由状态；revision 只在启动 Cell 时解析，activation 与删除都在 drain 内退役 Cell。
Cell 总数超过软目标（默认 16）时按 LRU 退役空闲 Cell，忙的 Cell 不退役；此外只在取消/超时、崩溃、drain 和关闭时结束。
空闲 Cell 的监督线程不轮询。lifecycle 使用 exact commit 的一次性 Cell。抓取、解析、发现、归档及业务编排尽量留在脚本。

常驻服务宿主拥有数据库 Engine/session factory、HTTP transport/连接池、browser 管理器和 Artifact storage；
`HostResources` 由 AppResources 组装，借用应用唯一 Engine/session factory；每次调用新建 `ProductionRunEnvironment`，
它的 close 不关闭共享资源。HTTP 每次调用的轻量 client 借用同一 transport 池，cookie 与配额回调独立；browser 在专用
asyncio 线程共享一个按需启动的浏览器，每次 fetch 独立创建和关闭 context/page。Session、根事务、deadline/cancellation、
scratch 和调用令牌按调用分配并清理，同一 Cell 的前后调用也不共享。持久 `current.resources()` 按 package 分目录，
独立于源码，package 负责写入的一致性。Cell 的字节码写入宿主 `runtime/pycache`，export 树保持与 Git commit 一致。

宿主以 `@register("name")` 注册函数，SDK 以 `f = expose("name")` 声明远程函数；导入不连接，Cell 启动时绑定 client，
每次调用开始时把调用令牌放入 ContextVar。方法名、args/kwargs、令牌、结果或错误用单次 pickle 编码及 Pipe
`send_bytes/recv_bytes` 传输，宿主只接受当前调用的令牌。每条连接一个同步调用栈，不并发多路复用；同包 admission
回调一次带整批 URL，可在栈内继续调用 SDK。不同 Cell 的连接并发处理。不使用共享内存或 `.pyi`；SDK 模块说明及宿主实现的
签名/docstring 提供模型接口信息。package 没有 `ctx`：入口只收关键字业务参数，宿主能力是自动作用于当前调用的 SDK 模块函数，
`site_package_sdk.current` 提供本次调用的 scratch/resources/deadline。数据库返回值已物化：execute 返回 rows/rowcount
字典，scalar 返回单值，scalars 返回 list；不返回活游标。纯计算、默认 hooks 与解析在脚本执行，Session、连接、browser
等活资源始终留在宿主。模块全局变量在同一 Cell 的调用之间存活，只能作为可丢弃缓存。

调用只传固定入口、函数名、关键字参数和可选 URL。router 在 Cell 内选择自己的单例并执行方法，不向宿主传递实例。
返回值须能在宿主 pickle 解码（builtin 与 `site_package_sdk` 值），在 COMMIT 前传回；不设类型白名单。

停止排队中的调用时直接移出队列。运行中调用由每个 Cell 的监督线程停止：拒绝本次调用的新请求与未获准提交，立即
SIGTERM 该 Cell 的进程组，必要时 SIGKILL；宿主取消本次 PostgreSQL driver 操作与 browser 异步请求，嵌套跨 package
调用继承取消信号。同步 HTTP 检查取消并约束 I/O 阶段 timeout；已阻塞的 I/O 需要先返回或超时，不能承诺瞬时中断或严格
总墙钟截止。宿主等待受管理操作退出，回滚未提交事务并清理资源后才报告停止完成；清理失败传播错误，其他 package 不受影响，
同 package 恢复可用后的调用由新 Cell 执行。未处理的任务异常在根事务退出后持久暂停对应站点并排队 LLM 诊断；
普通异常不强制销毁 Cell，但暂停期间不继续任务。提交与取消有明确先后裁决；
不能在其他线程仍使用 Session 时并发关闭，也不能把脚本退出当成宿主操作已停止。

嵌套跨 package 调用只有 admission，它是只读入口，不等待目标 package 的写调用，因此不会在 FIFO 中互相等待。
宿主不把黑名单主域的调用路由给任何 package。

## 事务与持久化

平台数据库由当前代码创建，修改 schema 后重建，创建后不随意修改平台定义。生产只核对 revision，
不进行深度 schema 漂移审计。生成 prompt 动态列出主项目表并禁止更改其结构，package 可管理自建业务表。

所有 live package 调用正常返回均 COMMIT，包括 `completed`、`skipped`、`deferred` 和 render；异常 ROLLBACK。
validation 使用一次性 Cell 执行 `prepare → trial`，根事务始终 ROLLBACK。activation 使用 exact reviewed commit
执行 `prepare`，并在同一事务提交 current source、package/apex/job 和 frontend 发布事实。

一般调用存在两个独立事务：

```text
宿主提交该调用的 package 根事务
→ 返回结果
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
原位修复共享默认实现，批次证据按错误签名聚合并限长。错误与调用上下文写入 `LlmJob.runtime_error`；明确原版继续的依据写入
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
适配器以独立回调报告 provider session ID，原始事件只用于审计。`session.json` 是恢复的唯一依据，优先于之前 turn 的
`result.json`；无需回放原始事件。各生成/修复场景分别选择新会话或续接前序；跨 CLI 环境时保留候选代码与任务上下文并开新会话。
完整上下文与每次实际请求分别保存，见[请求审计](rollout.md#prompt-与请求审计)。
LLM 名额按严格优先级分配：运行故障修复（Package 0 最先）、已有候选的返修与人工修复、Discovery、新生成。
Discovery 输出 action、package_id、apex_id 与理由，理由交给随后的 Authoring。生成 prompt 由 `prompts.py` 的固定段落、
全文注入的设计原则、平台表清单和 TARGET CONTEXT 组成；续接同一 provider 会话时只发送场景说明、终止合同和 TARGET CONTEXT。
提交前宿主要求非 Package 0 候选有 `SITE_NOTES.md`，并把 `bind_apexes` 规划为 `llm_jobs.apex_bindings`；验证成功返回耗时与
prepare 与 trial 合计的 SDK 请求计数，失败反馈附限长的包内 traceback 帧。activation 在同一事务中逐项核对并应用附加主域绑定，
从其他生成包迁移主域只能经人工审核。
`llm_jobs` 持久记录当前生成场景、自动审核循环来源/轮数和转人工标志。LLM 审核对 exact candidate commit 只读，
modify 进入修复、重新验证和重审；轮数达到配置上限后转人工或停止。不审核仍保留 exact-commit validation 和 activation prepare。
正式共享 GLOBAL_NOTES 的 AUTO 在 turn 后直接替换，MANUAL 只做独立的 approve/reject。实验 round 的冻结输入及跨轮
notes 控制位于 `local_experiments/`；实验服务复用正式 lifespan，在 coordinator 启动前冻结配置。

## Frontier、Learning 与 Template Tree

frontier 只有一个 deque：ID scan 从右侧追加，已提交的 fast discovery 从左侧追加，统一从左侧取出。
URL 不同时 queued/in-flight；fast 内存入口丢失后，持久 URL 仍由 ID scan 发现。adaptive sweep 保留固定 tail、阈值、
结构化 `urgency_policy_state` 和可恢复 cursor；低 urgency 只软跳过当前轮。

fast selection 使用 `0 <= fast_feedback_probability < 1` 的独立抽样，然后按已有未抓取、新 URL、已有已抓取的
history priority 或均匀探索选择。该机制不给出确定性的有限等待上界；初始概率默认值为 `0.8`。
各模式已统一使用 fast feedback，当前 `mode: disabled` 也共用 ID scan 与 fast 路径。开启训练时，快速抓取的 Y
配对内存 X；预测不可用时仍可 fast 抓取，不保留无效训练证据。
模型能力已确认按 Gate 分阶段开放：通过对应及前序 Gate 后启用相应模式，
无需等待后续 Gate；当前真实评估未完成，配置仍为 disabled。

可变 Learning 模型和 checkpoint writer 由应用进程唯一持有；脚本的 SDK `learning` 经 Cell 的 Pipe 请求只读预测和
lineage；同一 operation 首次有效 lineage 读取后复用该快照。discovery 的训练/fast ingress 只在 package COMMIT
明确成功后进行；这些内存效果丢失不会撤销数据库提交。
模型三族、page reward、one-hop evidence 和 adaptive frontier 仍保留，真实数据 rollout gate 未因 Runtime 重构而自动通过。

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
