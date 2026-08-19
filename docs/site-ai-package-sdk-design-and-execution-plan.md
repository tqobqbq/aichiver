# Site-AI Package SDK、URL 路由、Hook、周期任务与前端扩展设计及执行方案

## 文档状态

本文记录 2026-08-18 已确认的设计、实施范围和剩余验证项。当前工作树已按 fresh baseline 落地阶段 0-7 的
核心运行面：正常 URL 执行使用 `router.route(ctx, url) → handler.process_url(ctx, request)`，六种 operation
共用 disposable `TrustedPackageWorker`，SDK、direct adapters、纯 ID frontier、package-owned periodic/frontend、
Package 0、fresh schema、authoring 契约和现行权威文档已同步。requirements、architecture、persistence 和
repository structure 仍按仓库声明的权威顺序约束实现，本文提供 Site-AI 的细化设计与 recovery matrix。

当前验证证据包括：PostgreSQL 18.6 上使用 `NOLOGIN owner + app LOGIN/SET ROLE` 的全新数据库完成唯一 Alembic revision、
幂等 bootstrap、schema drift 和 readiness；非 integration Python 套件 `4430 passed`；按目标库/管理库契约拆分执行的 integration
`15 passed`（其中 2 个为 opt-in 本地 live smoke）；operator console `40 passed` 且 production build 成功；源码 pyflakes、
compileall、局部 Black 和 `git diff --check` 通过。未配置的两个外部 live URL、真实 React/Vite package artifact
authoring/activation、真实 LLM、目标集群 stop-new/drain/mixed-tree 证明、
长期多进程故障注入和目标部署角色审计仍未完成，因此本文不把 fresh implementation baseline 表述为 production guarantee。

本文只约束具有平台特殊语义的入口和公共 SDK。除这些入口外，LLM 和人工编写者可以自由增加任意 Python、
前端、模板、解析、数据库、测试和资源文件。本文不建立逐文件注册表、编号 crawler、统一业务 manifest 或
强制继承体系。

项目尚未投产，本轮按 fresh baseline 直接重构。实现不保留 `router.run`、旧 plan dispatch、旧 helper 名称或
其他兼容入口，也不为不存在的线上数据设计 backfill、双栈切流和 downgrade；所有 runtime、Package 0、模板、
prompt、validation 和测试必须在同一次目标版本中切到新契约。

实施状态补充：本文中的 `FeatureVector(X)`、`ProcessUrlResult.page_reward(Y)` 和 runtime-private worker result
属于代码重排方案 WP-06 的 dormant contract；真正生成、传输和消费 X/Y，并恢复 fast-feedback lane，属于 WP-07
另行批准后才接通的可选新功能。当前 runtime 的 `ProcessUrlResult` 仍只有
`outcome/reason_code/retry_after_seconds`，frontier 仍只有 pure-ID durable lane；本次 `aichiver` 改名不包含 X/Y 接线。

## 零、实施前基线、上一版草案与最终方案的对应关系

这里区分三件事：本轮实施前的工作树、本文上一版曾提出但现已放弃的设计，以及当前已经落地的最终方案。否则历史
说明中的“旧方案”和“新方案”容易指向不同对象。

| 主题 | 实施前基线（历史） | 上一版草案 | 已落地 fresh baseline |
| --- | --- | --- | --- |
| Frontier 选择 | 单 coordinator 按 GET URL ID 升序 sweep，另有未闭合 X/Y、known-COMMIT 和训练语义的 process-local fast lane 半成品 | score/topic/uncertainty 多 lane、durable generation、每 URL lease | **当前只保留 GET URL ID 升序 durable lane；旧 fast lane 和所有评分重排均已删除。WP-07 可选恢复的是重新定义的 bounded probabilistic fast-feedback lane，不复用旧实现** |
| URL claim/recovery | queue、fixed tail、in-flight 在 coordinator 内存；DB 只存 sweep cursor/start time 和 URL attempt facts | 每 URL durable lease/operation ID/terminal fact | **继续不建 per-URL durable lease 或通用 operation history；用 sweep cursor/start time + processing facts 恢复** |
| Package DB | child 只经 host DB broker 使用宿主代持事务，不拿 DSN/native connection | worker 直接使用应用 DSN/session | **保留上一版 direct DB：fully trusted worker 取得应用 DSN；标准 `ctx.db` 仍绑定 runner 根事务** |
| Package 网络 | child 无直接 egress，`ctx.http/browser` 通过 host helper 联网 | worker 可直接联网并访问本机服务 | **保留上一版 direct network：不设置 package 网络安全边界** |
| Worker 生命周期 | 隔离 invocation child | 长生命周期 worker 缓存多个 revision/singleton | **一次 operation 一个 disposable trusted worker；这只是状态清理边界，不是 sandbox** |

### 1. “纯 ID sweep 是唯一选择策略”具体表示什么

GET URL 首次持久化时取得单调分配的整数 ID。当前 baseline 的 frontier 只有 durable lane，并只按
`get_urls.id ASC` 扫描；它不把 `score`、`topic_score`、`uncertainty`、apex、package、最近成功时间或其他可变字段
放进排序键。硬条件仍会先排除 suppressed URL、暂停/禁止 apex 和当前不应运行的 package，但所有通过硬条件的 URL
在 durable lane 内只有 ID 顺序这一种选择次序。只有 WP-07 获批后，才额外建立与 fixed-tail/FIFO 分离的、有界且可丢失的
probabilistic fast-feedback lane；它不改写 durable cursor、fixed tail 或 `id ASC` 相对顺序。
fast lane 采用有界 burst：默认连续 8 个 fast selection 后，只要普通 queue 非空就先处理一个普通 item。

三个评分字段仍可由 discovery/learning 写入，供人工查看、离线学习、报表或 source hook 在调用 `submit_many` **之前**
自行决定是否提交；URL 一旦进入 GET URL 表，标准 frontier 不再根据评分提前、延后或跳过它。这样牺牲了“高相关 URL
优先”的吞吐优化，换来更小、更容易恢复和验证的调度状态机。

一次 sweep 的 process-local fixed tail 是 coordinator 启动/恢复该轮时可见的最大 URL ID。sequence cache、并发未提交事务
和 crash gap 意味着“某个 URL 属于哪一轮”不能由 ID 分配时刻严格证明：tail 之后提交的高 ID 通常下一轮可见；预先缓存、
稍后提交的低 ID 可能在本轮 cursor 已经过它之后才出现，此时下一轮从 0 重扫才看见。本文只承诺 backlog 有界且最终会在
后续 sweep 被看到，不承诺严格的 generation 分代。

### 2. “无 per-URL durable lease”具体表示什么

系统只允许一个 active `FrontierCoordinator`；它通过一个 PostgreSQL session advisory leadership lock 防止多 coordinator
同时选 URL。它在内存中维护待派发 ID、fixed tail、in-flight ID 和已结算连续前缀。多个 disposable worker 可以并发执行，
但 worker 不自行从数据库抢 URL，也不在 `get_url_states` 写 lease owner/expiry/operation ID。

该 leadership 实际是 frontier/periodic 共用的 coordinator leadership：`frontier-loop`、`periodic-run` 和 `run-topic`
在一个专用 PostgreSQL session 上竞争同一把锁，并在每次选择和 recovery 前确认仍持有。API runtime 不取得该锁，也不提供
`POST /api/frontier/run-next`；它只暴露查询和 retry/suppress/plan 配置等管理入口。

数据库只保留：

```text
sweep_state.cursor
sweep_state.sweep_started_at          # ProjectSecond
get_url_states.last_processing_attempted_at
get_url_states.last_processing_success_at
get_url_states.last_processing_error_kind
get_url_states.processing_consecutive_failures
get_url_states.suppression_reason
```

coordinator 只把已经越过全部 queue/in-flight ID 的连续安全前缀批量写入 `cursor`。因此 crash 时 cursor 可以落后并导致重复，
但不能因为进程内 scan position 跑得更快而永久越过尚未结算的 URL。恢复时仍使用同一个 durable `sweep_started_at`：本轮已
提交的 completed/skipped/failure 都由 `last_processing_attempted_at >= sweep_started_at` 排除；suppression 决定 URL 是否
跨后续 sweep 持续排除；没有提交任何 durable fact 的 defer/cancellation 可以重复。

这不是 exactly-once。worker 在 COMMIT 回包前断开时，coordinator 重读本次选择的 processing/suppression facts：只有
`last_processing_attempted_at >= selected_sweep_started_at` 才证明本 sweep 已结算；新 suppression 非空则作为本 sweep
明确排除；旧 baseline 未变或只变成仍早于本 sweep 的 eligible baseline 时，才以相应 baseline 重派。数据库结果仍不确定时
停止推进该前缀并继续重查。
coordinator 自身崩溃后也按相同规则从 durable cursor 重扫。这里不需要 per-URL lease、lease expiry、generation marker 或
`operation_runs` 历史表。

### 3. “package 无直接网络/DSN”与本文 direct runtime 的区别

当前 broker/helper 模型中，package child 看不到 DSN、SQLAlchemy session、数据库 connection 或应用网络环境。`ctx.db`
把 SQL 通过 RPC 发给 host broker；`ctx.http/browser` 把请求通过 RPC 发给 host helper，真正的数据库和公网连接都由宿主
创建。这能让宿主代持 transaction、限制 SQL/session 操作、统一联网策略，并阻止 child 自建第二连接或直接访问本机服务。

本文最终采用相反但更简单的 fully trusted 模型：一次性 worker 直接取得应用 DSN，自己打开 root transaction，
`ctx.http/browser/archive` 直接调用同进程库，也可以自行创建 driver/client、额外连接、线程和 subprocess。标准 `ctx.db`
为了避免正常代码误提交 runner 的根事务，只公开 query/execute convenience，不公开 `commit/rollback/close`；但这只是
易用契约，package 仍能读取 DSN 后绕过它。额外连接、HTTP、文件和 subprocess 效果不属于 root transaction 原子性。

本轮明确接受这项信任取舍，不保留 package runtime 的网络、凭据、UID、namespace、cgroup 或 capability 安全护栏。一次性
worker 只用于避免合作代码的 Python globals、module cache 和普通后台线程自然流入下一次 operation，不能阻止 fully trusted
代码读取秘密、访问本机/公网、独立提交、修改文件或创建脱离已知进程树的进程。

## 一、目标与总原则

### 1. 宿主保留进程、HTTP 与轻量调度 coordinator

本轮明确采用 **fully trusted package worker**。宿主不再解析 package 业务路由、不代理数据库/HTTP/browser、不执行跨
apex admission，也不结算 package transaction。宿主负责：

1. 维护单一 frontier/periodic coordinator leadership，并按纯 ID sweep 或 due-plan ID 选择 work；
2. 启动、监控一次性 trusted operation worker，并通过有界本机 control pipe 传入 envelope、取回最终 result；
3. 提供 Web/API 入口及静态文件传输；
4. 观察数据库中的 sweep、URL processing、plan、workflow 和 release facts；
5. coordinator/worker 异常退出时按各 operation 的权威数据库事实恢复或明确返回 indeterminate。

coordinator 只决定“下一个 ID/plan 是什么”，不运行 package 路由或代理 package 能力。worker 接收一个已选择的 work，重读
URL/plan 和 package snapshot，执行 package Python，访问网络和数据库，保存 archive，写业务/结算状态并提交事务。GET URL
表和 `sweep_state` 是 frontier 的 durable facts；coordinator 的 queue/fixed tail/in-flight/完成前缀是可丢失内存状态。

### 2. Package 获得完整执行权限

每个 worker 都可以：

- 读取 Package 0、全部 accepted revisions、candidate/validation trees、模板和共享 SDK 源码，并在同一 Python 进程按
  package/revision 动态加载；
- 取得与应用服务相同的数据库凭据和完整权限，不使用 package 专用低权限 role；
- 直接访问公网、本机服务、环境变量、普通宿主文件和 archive storage；
- 创建 subprocess、线程和额外数据库连接；
- 直接读写 URL/frontier/package/plan/frontend 等平台表，并发送 PostgreSQL `NOTIFY`；
- 使用公共 SDK，也可以绕过 SDK 直接调用内部 `aichiver` 实现或第三方库。

平台不再声称能够强制 package 使用 `can_admit_url`、统一 transaction、资源 budget、只读 render context 或 typed helper。
这些仍是标准 API 契约和默认实现，但拥有完整权限的 package 可以绕过。接受 package 就等同于信任该代码拥有应用服务
账号的任意代码执行能力。

### 3. 默认父类仍保持薄

`DefaultSiteScript` 只组合默认公开接口、独立 hook list、process state、URL admission 和 render pipeline。HTTP、HTML
解析、链接发现、直接数据库写入和 archive 实现放在公共 SDK/内部库中。继承完全可选，package 可以部分覆盖、全部替换
或不使用 SDK。

### 4. 不建立虚假的安全或业务验证

平台仍可做 compile、固定入口、返回类型、schema shape 和普通测试，但这些不是安全边界。尤其：

- candidate 的 import、`prepare` 或 `trial` 一旦执行，就已经获得完整服务权限；
- PostgreSQL rollback 不能撤销额外连接、HTTP、文件、subprocess 或外部服务效果；
- 普通 timeout/worker exit 只能处理已知合作进程，不能撤销已泄露数据、已提交的独立事务或脱离进程树的进程；
- accepted snapshot 可用普通文件 ownership 保持只读以减少误修改，但这只是发布完整性，不是 package sandbox；
- 不验证 handler 继承、router 业务优先级、hook 顺序、任务内容、前端内部路径或 render 历史可复现性。

### 5. 术语与身份

- **宿主（host）**：Web/API、coordinator 与 operation worker supervisor。它不是 package capability broker，也不参与
  跨 apex package 业务执行；
- **coordinator**：可信应用组件，只按 ID/到期时间选择和跟踪 work，不 import package；frontier queue/in-flight 属于它的
  可丢失内存状态；
- **worker slot**：supervisor 允许同时存在的一份执行容量，不代表一个永久 Python interpreter；
- **operation**：一次顶层调用及其 transaction/result settlement，例如一次 `process_url`、`render` 或 periodic task；
- **operation worker**：只执行一个 operation 后退出的普通、完全可信 Python 子进程，不是 sandbox。它拥有全部 package
  source、DB/network/storage 权限；
- **来源 URL / 来源 apex / 来源 package**：coordinator 选出的 URL、其 apex，以及 worker 在事务内解析出的
  current active package revision；
- **候选 URL**：来源 package 从页面提取并交给 `ctx.urls.submit/submit_many` 的 absolute URL；
- **目标 URL / 目标 apex / 目标 package**：同一 worker 重新 canonicalize 候选后得到的 URL、推导出的 apex，以及事务内
  解析出的 current target package；未知 apex 使用 Package 0。

“child”只表示 OS 子进程，不表示子 URL、子 apex 或低权限主体。一次 operation 的 source 与 target package 都在同一个
一次性 worker 中执行。

## 二、目标运行结构

### 1. 正常 frontier URL 执行

```text
FrontierCoordinator 在专用 PostgreSQL session 持有 leadership advisory lock
→ coordinator 冻结本轮 fixed tail，按 get_urls.id ASC 选择一个 URL
→ supervisor 为该选择启动一个新的 disposable operation worker
→ worker 打开 package root transaction，重读 URL/apex 和该 URL 的 processing baseline
→ current live resolver 解析并 pin source package immutable snapshot
→ PackageRegistry 从 pinned snapshot 加载 source router
→ router.route(ctx, url).process_url(ctx, request)
→ package hooks 直接联网、写 DB、归档和发现 URL
→ runner 校验 ProcessUrlResult，并以 processing baseline 做 settlement CAS
→ package 的标准 DB effects 与 completed/skipped settlement 同一 root transaction COMMIT
→ worker 通过有界 control pipe 返回 runtime-private operation result，然后无条件退出；WP-07 获批后该私有结果可在公开
  ProcessUrlResult 之外附带本次 committed inserted-feature items
→ coordinator 结算内存 in-flight 项并只推进连续安全 cursor 前缀
```

这里没有“worker 抢任务”这一步：只有 coordinator 选择 URL，worker envelope 只携带被选中的 URL ID、本次 selection 的
`sweep_started_at`、该次读取到的 `last_processing_attempted_at` 与 `suppression_reason` baseline，以及普通 trace 信息。
对当前 URL，标准
`ctx.urls.suppress/unsuppress` 只写 operation-local settlement overlay；terminal `UPDATE` 用 SQL `IS NOT DISTINCT FROM`
同时匹配这两个可空旧值，并在一个 statement 中写 processing fields 与 overlay 的最终 suppression 值。如果旧 coordinator 的 worker 与 crash 后的新 worker
重叠，最先提交者改变 baseline，另一个 CAS 为 0 并回滚其标准根事务。这样允许重复执行，但标准 DB effects 最多只有一个
版本能够随本轮 settlement 提交。

package 正常返回 `completed` 或 `skipped` 时，processing settlement 与其标准 DB effects 同事务提交。package 异常时先
确认根事务已经 rollback，再由 worker/supervisor 用独立短事务按同一 baseline CAS 写 failure fact。worker 在 COMMIT 回包
前断开时，coordinator 重读 URL processing/suppression 行：attempted 已达到本 selection 的 sweep start 才按本轮结算，
suppression 变为非空则按本轮排除；仍是旧 baseline 或只出现更早 sweep 的 eligible baseline 时刷新 baseline 后重派；
数据库暂时无法给出结论时，该 URL 阻塞 cursor 前缀并继续重查。这里不需要 URL lease、expiry、generation marker 或
`operation_runs`。package 自行创建的额外连接、HTTP、文件或 subprocess effects 不在这个原子性范围内。

### 2. 同一 Worker 内的跨 Apex URL 准入

默认 discovery 只调用一个进程内接口：

```python
results = ctx.urls.submit_many(candidates)
```

其完整流程都在当前 worker 和当前 package root transaction 内完成：

```text
来源页面完成 fetch/postprocess/discovery/score
→ SDK 重新 canonicalize candidate，得到 target URL/apex
→ 只读查找 canonical target apex；已存在时取得 apex ID/binding，未知时保留 apex_domain_id=None 并使用 Package 0
→ current live resolver 解析 immutable source snapshot
→ PackageRegistry 在本 operation 内 pin 并加载该 snapshot
→ 构造 target apex view context
→ target.router.route(target_ctx, target_url)
→ target_handler.can_admit_url(target_url)
→ False：返回 rejected；未知 target 不创建 apex/domain/URL 行
→ True：未知 apex 此时才执行 INSERT ... ON CONFLICT 并重读唯一 row，再创建或解析 full_domain/get_url/get_url_state
→ durable frontier 有变化时，transaction COMMIT 后 PostgreSQL NOTIFY 唤醒 frontier poller
```

本方案不增加 `current accepted revision` 数据库行。本文的 **current live resolver** 对 Package 0 pin source-digest-addressed
immutable deployment snapshot；对其他 package 调用仓库已有的 `PackageReleaseStore.current()`，双读 runtime pointer，核对
accepted Git ref、commit/digest 和 immutable release tree；它要么返回一个自洽的 `RuntimeSnapshot`，要么在 pointer 并发
变化时失败。operation 对某个 package 第一次解析成功后，就按 `(package_id, commit/digest)` pin 该 snapshot 直到 worker
退出；该 package 的并发 activation 不改变已经 pin 的选择。尚未在本 operation 解析过的另一个 target package 采用它首次
解析时的 current snapshot，因此可能看到 operation 开始后完成的新 activation。发生在对应 package 代码调用前的
`RuntimePointerConflict` 可以重新解析，不需要为此持有数据库锁。

上述 current live resolver 只用于解析 current live package。lifecycle operation 不从它猜目标：`validation` envelope 固定
`(candidate_id, tree_digest)`，resolver 重新计算 digest 后 pin exact immutable candidate tree；`activation_prepare` envelope
固定 `(job_id, package_id, expected_commit, reviewed_digest, expected_pointer_predecessor)`，resolver 同时核对 publishing job
ownership、accepted ref、runtime pointer 和 exact immutable release，再 pin 人工审核过的 target tree。它不得退回旧
`current()`，也不得改读 mutable candidate。revision-addressed `frontend_action` 另按第十章的 manifest 与 currentness
线性化规则解析 exact source snapshot。

这里的 pin 是 **operation-local 选择固定**，不是 refcount、lease 或一直持有的 package lock。第一版让实现保持简单：普通
activation 只原子切换 pointer，绝不修改、repack 或在线 GC 任何曾经 accepted 的 Python release tree；显式 package 删除也
只撤销 pointer/DB 可达性，不物理删除这些 source trees。这样单节点和多节点 worker 的 `RuntimeSnapshot.source` 都不会在
operation 中途被另一节点 `rmtree`，无需 per-operation shared lock 或全局 refcount。package ID 不复用；不可达 immutable
source 只允许在所有 app/coordinator/worker 节点已停止并取得明确离线全局 barrier 后由运维 GC。未 accepted 的私有 staging
和从未发布的失败物仍可按现有 workflow 安全清理。代价是在线运行期间保守保留历史 source bytes，这是少锁方案的明确
取舍。

target apex binding 采用同样简单的“读取时快照”语义：`submit_many` 读取到哪个 binding，就由那个 package snapshot 完成
本次 admission；随后发生的 rebind 不推翻已经作出的决定。代价是并发 rebind 附近的一条 URL 可能由刚刚成为旧版本的
binding 准入，但后续调用会看到新 binding。本文明确接受这个线性化点，不把 apex/package/revision 锁一直持有到来源
transaction COMMIT。

未知 apex 的线性化点也是首次只读 lookup：Package 0 以 `apex_domain_id=None` 作出 `True` 后，后置
`INSERT ... ON CONFLICT` 可能发现另一个事务已经创建并绑定了 custom package；本次仍保留已完成的 Package 0 decision，
只重读实际 apex ID 用于持久化，不回头执行第二次 admission。`False` 不留下 provisional apex row。后续 submit/process
读取已存在 binding 并使用 custom package。这是少锁方案明确接受的并发边界。

因此标准 helper 不取得 canonical-apex advisory lock、package-revision lock 或跨 package 协调锁。它只以稳定 canonical
顺序执行批量数据库写，让 PostgreSQL 唯一约束处理并发创建，再按输入顺序还原结果。若两个 fully trusted transaction
仍因直接 SQL 或多批交错触发 `40P01`，当前根事务失败并按该 operation 的失败规则结算；第一版不建立一个覆盖全部 package
写入的全局锁协议。发布 pointer 自身为保证原子替换所需的短存储层锁、数据库行更新自然取得的锁和唯一索引冲突等待不在
“删除协调锁”的范围内。

所有 package 使用唯一模块 namespace，例如
`aichiver_dynamic_packages.p{package_id}.r{revision_digest}`，避免不同 package 的 `router`、相对 import 和 globals 在
`sys.modules` 冲突。同一 snapshot 在本 operation 内可以缓存；operation 结束后整个 worker 退出，不存在跨 operation 的
revision cache。

`can_admit_url` 仍只接收 canonical URL。来源 HTML、anchor、DOM 和主题评分留在 source discovery hook。由于 package 有
完整 DB 和 durable frontier 表权限，它也可以绕过此接口直接插入 URL；因此“目标 package 决定准入”是受信任代码遵守的产品契约，不是
宿主可强制证明的安全属性。

默认 `True` 配合递归 discovery 会像通用 crawler 一样跨 apex 持续扩散。来源 hook 可以在调用 `submit_many` 前用主题
相关性决定不提交哪些候选，也可以把 `score/topic_score/uncertainty` 写入数据库供学习和报表使用；标准 frontier 对已经
提交的 URL 始终只按 ID 排序，不再消费这些分数字段。

### 3. Frontier 权威事实与通知

`get_urls/get_url_states/sweep_state` 是 durable facts；queue、fixed tail、scan position、in-flight set 和完成前缀是单个
coordinator 的可丢失内存状态。worker 在数据库事务中插入/更新 URL 行；`pg_notify` 只用于降低 coordinator 轮询延迟，
并在 COMMIT 后才对监听者可见。通知 payload 不是任务，也不携带权威顺序；通知丢失后定期数据库 polling 仍会按 ID 看见
URL。worker 不监听通知，也不自行从数据库 claim URL。

### 4. Render

Web 层先按 URL + `CaptureRef` 完成 capture graph、kind+ID 和 canonical requested URL 的完整绑定校验；只有校验成功后才
启动 trusted worker，避免错误 URL 先选择并执行错误 package。worker pin current package snapshot 并调用
`router.route(ctx, url).render(render_ctx, url, capture)`，返回显式 `RenderResult`；Web 层只完成 HTTP 编码和平台响应头。
`RenderContext` 在 API 上保持只读以避免无意副作用，但同进程 trusted package 可以绕过它直接联网或写 DB，平台不宣称
强制只读。

### 5. Periodic 与 Frontend Action

periodic worker 直接从 `crawl_plans.site_ai_package_id` 解析 package，加载 `periodic.TASKS[name]` 并执行；不经过 router。
frontend action 由 Web 层传给 trusted worker，worker 按 release manifest 加载 `frontend.py:handle`；静态文件仍由 Web 层
读取 immutable release。两者使用相同的 direct DB/network/storage runtime。

### 6. 一次 operation 一个 disposable worker

`TrustedPackageWorker` 是统一的启动/dispatch 实现，不是一个常驻 worker pool 中反复接任务的 interpreter。每个 worker
只接收一个有界 envelope，完成一次 `activation_prepare`、`validation`、`process_url`、`render`、`periodic` 或
`frontend_action`，返回一个有界最终 result 后退出。`activation_prepare` 只调用 `lifecycle.prepare`；`validation` 在同一
worker、同一 root transaction 内依次调用 `lifecycle.prepare → lifecycle.trial` 并最终 rollback。supervisor 可以同时占用
多个 worker slot 来获得并发；slot 只是并发名额，用完后下一个 operation 会启动新的进程。

`activation_prepare` envelope 必须在 worker 启动前冻结，至少包含：

```text
job_id
package_id
expected_commit
reviewed_digest
expected_pointer_predecessor     # 首次发布可为 NULL
```

`expected_commit/reviewed_digest` 是本次人工审核通过的 exact source identity，predecessor 是 publication CAS 唯一允许的
旧值。同一次 activation 的恢复与重派复用整组 envelope；candidate/review identity 改变必须创建新 activation，worker 不得
从 `current()`、latest candidate 或 latest review 重填这些值。

control pipe 只传 operation identity、必要 locator/config 和最终 codec result。它不是 DB/HTTP broker：package root
transaction、PackageRegistry、HTTP/browser/archive client 和 package Python 都在 worker 内；大正文使用 render 专用上限，
不让通用 JSON result 上限误伤默认 render。跨 apex admission 是某个顶层 operation 中的普通函数调用，不另开 operation、
worker 或容量配额。

最终 result 只有在 transaction outcome 已确定后才通过显式 framed write 发出；它在 supervisor reap worker 前仍是
provisional，不能先返回调用方或释放 slot。runner 关闭 root connection/pipe 后使用受控 `os._exit`，不进入 package 注册的
`atexit` handler，也不等待 non-daemon thread。每个 worker 位于独立的已知 process group；final result 后若未在短
`worker_exit_grace` 内退出，supervisor 终止并最终 `SIGKILL` 该已知 tree，reap 完成后才交付 result 和释放 slot。worker 在
result 前自行 `sys.exit`/`os._exit`、失联或无法 reap 时按相应 operation recovery 处理，不能把半个 control frame 当成功。
fully trusted code 主动 double-fork/setsid 等逃离已知 tree 仍可能存活，这是已接受的边界。

### 7. Worker、operation 和“污染”分别是什么

**worker** 是运行 package Python 的 OS 子进程。它拥有应用 DSN、网络、文件、archive 和 subprocess 权限。“子进程”只
描述进程父子关系，不表示低权限或 sandbox。supervisor 能可靠管理的只是自己已知的 worker/process tree；fully trusted
代码若主动让进程脱离该 tree，仍可能在 worker 退出后存活，这是本方案明确接受的风险。

**operation** 是一个有明确入口和结算规则的顶层工作单元。例如一次 URL 处理从读取 URL baseline 开始，到
completed/skipped/failure 的数据库事实可确认时结束；一次 render 从验证 capture binding 开始，到返回结果或请求失败时
结束。operation 不是数据库表，也不要求永久 ID。一次 `process_url` 内调用十次 `submit_many`，仍然只有一个 operation；
被调用的 target `can_admit_url` 也不是 nested operation。

**污染** 指 Python 进程内会自然留到下一次调用的状态，而不是“数据库被恶意写坏”的泛称。例如 package 修改 module
global、改变当前工作目录或环境变量、monkey patch 第三方函数、在 `sys.modules` 留下动态模块、修改 handler singleton、
注册 `atexit`/signal handler，或留下普通后台线程；若同一 interpreter 再跑另一个 package，这些状态会改变后者行为。
一次 operation 一个进程，加上上述受控退出/reap，使 globals、cwd、module cache、singleton、`atexit` 和普通后台线程不会
自然流入下一 operation。
它不能撤销已经提交的数据库、HTTP、文件、外部服务或脱离进程树的 effects，因此是**状态清理边界**，不是安全边界或
事务边界。

PackageRegistry 的 cache、router singleton 和 hook 配置只允许在本 operation 内复用。标准 hook chain 在首次执行前冻结；
同一 operation 内 source==target 的 route/admission 仍可能重入同一个 singleton，所以 handler 不应把一次调用的临时数据
留在 `self` 上，临时数据放在 `UrlProcessState` 或 context 中。

### 8. Operation-specific recovery，而不是通用历史表

第一版不建立 `operation_runs`。不同 operation 的权威事实不同，恢复规则也必须分别写清：

| operation | 权威事实 | crash / COMMIT acknowledgment unknown 的处理 |
| --- | --- | --- |
| `process_url` | selected sweep start、URL processing/suppression baseline 和 sweep cursor | 重读 URL 行；attempted 达到本 sweep start 才算本轮结算，非空 suppression 算排除，更早的 eligible baseline 只能刷新后重派，无法读取则阻塞该 cursor 前缀 |
| `periodic` | plan row 的 `schedule_version`、排期和最后 settlement token | token 命中则本次已提交；row 未变则可重派；row 被改/删则旧选择失效，不再执行旧 snapshot |
| `activation_prepare` | frozen activation envelope、workflow/package facts、accepted Git ref、runtime pointer 和 exact immutable release | 按下方 activation 矩阵 read back；只有能证明根事务未提交时才可重派同一 snapshot |
| `validation`（`prepare → trial`） | exact candidate identity、最终 rollback 和 workflow validation CAS | 成功只在 rollback 已确认后返回；回包丢失则整段重跑，不从 `trial` 续跑 |
| `render` | 已验证 capture graph；标准事务 rollback-only | worker 失败则 HTTP 请求失败；不自动重试 package code，不写 operation history |
| `frontend_action` | action 自己提交的业务事实 | COMMIT 回包不确定时返回 `indeterminate`，禁止 Web 层自动重试；需要 exactly-once 的业务以后自行增加 idempotency key |

periodic 的具体 token/CAS 和删除语义见第九章。所谓“恢复闭合”不是假装所有外部效果 exactly-once，而是每条路径都明确
回答三件事：看哪一行、什么结果允许重派、无法判断时是否停止。标准根事务之外的 HTTP、额外连接、文件和 subprocess
可能重复或残留，本文只要求 package/task 对这类重复负责。

`activation_prepare` 的 frozen envelope 是发布目标的唯一 identity；recovery 不用当前 pointer 反推“也许该执行哪个
prepare”。第一版固定以下判定矩阵，其中 predecessor/target 都必须与 envelope 的 commit/digest 完全一致：

| accepted ref | runtime pointer | workflow/package authoritative facts | 唯一动作 |
| --- | --- | --- | --- |
| predecessor | predecessor | 仍精确等于该 job 的 pre-activation baseline | 先确认旧 root connection/backend 已终止，再用 fresh transaction 证明未提交；之后才可按 expected-old CAS 继续发布并重派同一 frozen snapshot |
| target | predecessor/缺失 | job ownership、reviewed digest 和单亲 ancestry 都可证明 | 只把 pointer 向前修到 target，再按下面两行读取 DB；不得把 accepted ref 倒退 |
| target | target | 仍为该 job 的 `publishing/updating`、target pending 且 activation CAS 未出现 | 先确认旧 backend 已终止并 fresh-read 同一 baseline；之后才可从 `prepare` 开始重派同一 frozen snapshot |
| target | target | 同一 envelope 的 job 已 `activated`、package active、pending 已清 | 根事务已经提交；只做幂等发布清理，禁止重跑 `prepare` |
| 任意其他组合 | 任意其他组合 | 分叉、identity/digest/ownership 不符、事实组合不完整或数据库不可读 | fail closed，报告 `indeterminate` 并停止自动发布/重派 |

runtime pointer 到达 target 只证明 release publication，不证明 `prepare` 的数据库 COMMIT；反过来，DB 声称 activated 而
ref/pointer 仍为 predecessor 也是不一致状态，不能靠猜测修复。COMMIT acknowledgment unknown 时必须先走此矩阵，不得按
worker exit code 或“pointer 看起来是新的”盲目重跑。ACK unknown 后首次读到 pre-activation baseline 也不够：旧未提交
transaction 可能仍在运行，必须先确认对应 connection/backend 已结束，再从 fresh connection 重读。数据库暂时不可读时
保持 indeterminate 并重查，不能推进 storage。

`expected_commit == expected_pointer_predecessor` 是合法的 no-op source publication；此时 predecessor/target 的 storage
形状相同，必须完全依赖 workflow/package DB facts 判断 activation 是否提交，不能从 ref/pointer identity 得出结论。

validation worker 只有在 `prepare → trial` 已按固定顺序正常返回、且同一 root transaction 的 ROLLBACK 已确认后才返回
成功。workflow 再以 `(job_id, candidate_id, tree_digest)` 做 validation state CAS；该 CAS 的 acknowledgment 不确定时重读
job。worker result 丢失或进程失败时，新 worker 从 `prepare` 开始对 exact candidate 重跑整段 validation，绝不从 `trial`
续跑，也不把一次失败自动解释成通过。

## 三、五类具有特殊语义的文件

这里的“五类”是五类特殊能力，不是 package 只能包含五类文件。

### 1. `router.py`

- 每个 package 必须且只能有一个；
- 只根据 URL 选择执行对象；
- 可以直接 import 任意执行模块并使用模块级单例；
- 不处理 periodic task 或 frontend action；
- 不承担抓取、发现、归档、render 等主要实现。

目标接口：

```python
def route(ctx, url):
    ...
```

示例：

```python
from .default_site import DEFAULT_SITE
from .no_fetch_site import NO_FETCH_SITE
from .special_site import SPECIAL_SITE


def route(ctx, url):
    if ctx.url_blacklist.matches(url):
        return NO_FETCH_SITE
    if "/special/" in url:
        return SPECIAL_SITE
    return DEFAULT_SITE
```

返回对象只存在于当前 trusted worker 的 Python 内存中。runner 不会根据执行文件名二次 import，也不会把 handler
对象传回 Web/supervisor 进程；worker 在本进程内完成 route、方法调用、数据库写入和 transaction settlement。只有
`render`、`frontend_action` 等由 Web 请求发起的 operation 才把经过 codec 校验的最终值返回 Web 层。

### 2. 真正执行的文件

- 数量不限制，可以为 0；
- 文件名、目录、类名和内部组织由 LLM 或人工决定；
- 可以继承 `DefaultSiteScript`；
- 也可以不继承，只实现实际会被调用的方法；
- router 可以持有多个模块级单例；
- package 0 固定拥有两个执行对象：默认行为和 no-fetch 行为。

执行对象的目标公开接口为：

```python
def can_admit_url(self, url: str) -> bool:
    ...


def process_url(
    self,
    ctx,
    request: ProcessUrlRequest,
) -> ProcessUrlResult:
    ...


def render(self, ctx, url: str, capture: CaptureRef) -> RenderResult:
    ...
```

`discover_links` 和 `archive` 不再是公开接口，而是默认 `process_url` pipeline 中的 hooks。

### 3. `lifecycle.py`

- 每个 package 必须且只能有一个；
- 保留当前正确拼写 `trial`；
- 平台直接调用，不经过 router；
- 主要实现可以 import 其他任意文件。

```python
def prepare(ctx) -> None:
    ...


def trial(ctx) -> None:
    ...
```

不再要求或读取 package 级 `LIMITS`。普通 worker concurrency、coordinator polling/flush interval 和 supervisor timeout
属于部署/runner 配置，不是 package capability budget；package 代码也不能通过声明更高 `LIMITS` 获得“额外权限”，因为它
本来就拥有完整权限。

`prepare` 可以创建业务表、注册初始 periodic tasks、注册前端和完成其他幂等初始化。activation operation 只调用
`prepare` 并按 workflow 规则提交；candidate validation operation 在同一个一次性 worker 和 root transaction 内依次调用
`prepare`、`trial`，然后无条件 rollback。`trial` 由 package 自己决定验证内容；平台不自动逐个执行已注册任务。两者正常
顶层返回都必须是 `None`；JSON、bytes 或其他值是 contract error。
这里的 `None` 是 lifecycle 明确定义的唯一成功终态，与 `process_url` 遗漏返回不能算成功并不矛盾。

正式 activation 中，`prepare` 的标准 DML、periodic/frontend registration、该 release 的 manifest/tombstone，以及
package/apex/job 的 activation CAS 都由同一个 worker root transaction 提交或回滚。需要发布的 browser tree 必须先 durable
并通过 digest 校验，worker 才执行 terminal activation CAS 与 COMMIT；文件写入本身不受数据库 rollback，失败时可以留下
不可达 orphan，recovery 只能在 identity/digest 完全一致时复用。worker 只有在 COMMIT 明确成功后才返回 activation 成功；
acknowledgment unknown 必须按第二章的 workflow/ref/pointer/DB 矩阵 read back。

同一个 frozen activation 或 validation 可能被执行多次：只有 readback 已证明旧根事务未提交时，平台才会重跑。根事务内
DML 会一起 rollback，但 PostgreSQL sequence、HTTP、文件、subprocess 和 package 自开的额外连接效果可能重复；package
必须用稳定的 `job_id + package_id + commit/digest` identity 自行幂等，或明确接受这些外部重复。结果未知时不得盲重试。

本方案不为 activation 增加跨节点 package revision drain/lease。package 进入 updating 后不再开始以它为 source 的新 live
operation，尚未首次解析它的 target 也只能等待/失败或在 activation 完成后解析新 snapshot；但已经 pin predecessor 的
operation、已经 pin manifest/browser tree 的 static request，以及已通过 currentness admission 的 frontend action，允许
继续完成。因此 `prepare` 的业务 DDL 和数据变换必须
与 predecessor 的在途代码 online-compatible；破坏性 schema/data migration 只能在所有 app/coordinator/worker 节点停止并
取得离线全局 barrier 后执行。fully trusted package 可以绕过这一契约，这是发布审核与测试责任，不是假装存在的锁隔离。

显式 package delete 采用同一 admission-cut 语义，而不是隐式 drain：delete transaction COMMIT 是停止新 source dispatch、
target resolution、static/action admission 和删除 package-owned plan/registration 的线性化点；已经 pin source/target 或已通过
static manifest admission/action currentness admission 的 operation 允许结束。它的普通 DB effects 可能晚于 delete COMMIT
落库，或因 FK/CAS 已被
删除而整笔 rollback；HTTP、文件、subprocess 和额外连接 effects 仍可能残留。运行中的 periodic/activation 若 terminal
owner/job CAS 为 0 必须 rollback 标准根事务，不能复活 package。需要“删除返回后绝无旧代码/外部 effect”的强撤销只能走
stop-new + 全节点 drain/terminate 的显式运维流程，不能从删除一行 DB 或保留 immutable bytes 推断出来。

### 4. 定期任务文件

- 可以没有，也可以有多个任务实现文件；
- 建议使用一个可选 `periodic.py` 作为 task-name registry；
- task 实现可以位于任意其他文件；
- 一个 package 可注册多个逻辑任务；
- 任务需要显式注册后才生效；
- 初始注册由 LLM 决定，可在 `prepare` 中调用 `periodic.py` 的注册函数；
- 运行时允许动态注册、更新、启用、禁用和移除。

示例：

```python
from .jobs.discover import discover_new
from .jobs.refresh import refresh_existing


TASKS = {
    "discover-new": discover_new,
    "refresh-existing": refresh_existing,
}
```

数据库中注册的是稳定 task name 和调度配置，不是 Python 文件名或函数对象。

### 5. 前端文件

- 可选；
- 一个 package 最多注册一个前端根名称；
- 一个前端根内部可以有任意数量页面、路由、组件和静态资源；
- 平台只注册 package 前端根，不逐路径注册；
- package 可以提供可选 `frontend.py` 作为后端 action 入口；
- action 的实际实现可以在其他任意文件中；
- LLM 也可以完全自行实现。

示例访问路径：

```text
/frontend/default/
/frontend/default/abc
/frontend/default/settings
```

## 四、执行对象公开接口

### 1. `can_admit_url(url)`

输入只有一个 canonical absolute URL，返回布尔值。它表示该 URL 是否允许进入 GET URL 表。

默认实现返回 `True`。No-fetch 实现返回 `False`。复杂页面上下文、主题评分和链接来源分析不属于这个方法，
而属于 discovery hook。

标准 `ctx.urls` 只接受 exact `bool`；`None`、整数、truthy object 或异常都不是 reject，而是 target package contract
failure，并按调用者 root transaction 的失败策略处理，避免把实现错误静默吞成 `False`。

所有会调用 `router.route(ctx, url)` 的 context 都实现共同的易用子集：

```python
class RouteContext(Protocol):
    package_id: int
    apex_domain_id: int | None
    apex_hostname: str
    url_blacklist: UrlBlacklistMatcher       # matches/list convenience
    db: DatabaseQuery                        # scalar/scalars convenience
```

`ProcessUrlContext`、target apex view 和 `RenderContext` 可以在此基础上提供适合各自流程的便利成员。它们不是 capability
profile；`ProcessUrlContext.db` 的标准实现就是完整的 root-transaction `DatabaseSession`。worker 已经拥有完整 DB、网络、
文件和源码权限，package 可以直接 import 内部实现或另开连接绕过任何较窄 context。
target apex view 只是 `ctx.urls.submit_many` 在同一 worker、同一根事务中切换 route identity 的普通对象，不是另一个
child 或 RPC context。未知目标 apex 使用 `apex_domain_id=None` 和 canonical hostname。这样同一个 Package 0 router
可用于 process/admission/render，也不会对“只读”作无法兑现的安全承诺。

### 2. `process_url(ctx, request)`

这是 frontier 选出 URL 后唯一调用的执行接口。request 使用 SDK 显式类型，并保持最小：

```python
@dataclass(frozen=True, slots=True)
class ProcessUrlRequest:
    url: str
    url_id: int
    apex_domain_id: int
    apex_hostname: str
```

四个字段都由 trusted worker 从 coordinator 选中的数据库行构造，不接受 router 自由返回的 dict 覆盖 identity。用于
settlement CAS 的旧 `last_processing_attempted_at` baseline 只在 runner envelope/context 内部，不交给 handler 修改。由于
package 具有完整数据库权限，这只是标准 runner 的数据流契约，不是对恶意 package 的防伪边界。
主流程不再向执行对象暴露没有必要的 `kind="frontier"`、`entrypoint="fetch"` 或 `discover=True` 等历史分发字段。

`process_url` 可以：

- 使用默认 hook pipeline；
- 修改默认 hook 列表；
- 完全替换默认 pipeline；
- 抓取或不抓取；
- 通过 `ctx.urls` 提交任意发现 URL，并统一经过目标 package admission；
- 显式归档或不归档；
- 通过 `ctx.db` 的当前 transaction-bound session 执行任意 SQL，也可以自行创建额外数据库连接；
- 显式返回主流程需要的控制结果。

### 3. `ProcessUrlResult`

主流程不需要也不解析 hook runner state、抓取响应、完整发现列表、capture 或任意 report。它需要三个正常控制结果；
learning activation 另外使用目标页面最终的 `page_reward`（Y）：

```text
completed
skipped
deferred
```

`skipped` 用于动态黑名单、非目标内容等正常短路；`deferred` 用于 rate limit、短暂 challenge 或依赖暂不可用，告诉
coordinator 本次不写 processing settlement，并为后续 sweep 记一个可丢失的进程内 not-before。三者都不是
HTTP/capture 报告。

公共 SDK 提供：

```python
@dataclass(frozen=True, slots=True)
class FeatureVector:
    indices: tuple[int, ...]

@dataclass(frozen=True, slots=True)
class ProcessUrlResult:
    outcome: Literal["completed", "skipped", "deferred"]
    page_reward: float | None = None
    reason_code: str | None = None
    retry_after_seconds: int | None = None

    @classmethod
    def completed(
        cls,
        *,
        page_reward: float | None = None,
    ) -> ProcessUrlResult: ...

    @classmethod
    def skipped(cls, reason_code: str) -> ProcessUrlResult: ...

    @classmethod
    def deferred(
        cls,
        reason_code: str,
        *,
        retry_after_seconds: int,
    ) -> ProcessUrlResult: ...

    def __post_init__(self): ...  # 校验合法字段组合，不只依赖 Literal 类型提示
```

返回契约：

- `handler.process_url` 必须显式返回 SDK `ProcessUrlResult`；
- `None`、普通 JSON、bytes、hook state 或其他对象都是 package contract error，不能把遗漏 `return` 静默记为成功；
- `completed`：package 声明本轮 URL 处理单元正常完成，worker 写本轮 processing attempt/success；这不等于平台证明发生过
  HTTP fetch、HTTP 2xx 或 capture persistence；
- `skipped`：这是正常处理结果，写 processing attempted、清空本次 processing error、但不写 processing success；若希望
  以后所有 sweep 都跳过，还必须在同一 transaction 调用 `ctx.urls.suppress`；
- `deferred`：runner rollback 标准根事务，不修改 processing facts；coordinator 记录进程内 not-before，把本次 selection
  标为“本 sweep 暂时排除”并允许安全 cursor 越过。后续 sweep 在 not-before 到期前继续进程内排除，到期后的某一轮才按
  正常 ID 顺序重新执行；coordinator crash 会丢失等待时间并可能提前重复，这是无 durable lease/claim 的已接受语义；
- 异常：root transaction rollback 后，用独立短 transaction 和原 baseline CAS 写 processing failure；
- `reason_code` 必须匹配 `^[a-z0-9][a-z0-9._-]{0,63}$`；`completed` 要求它为 `None`，`skipped/deferred` 要求它非空；
- `page_reward` 必须是 finite `0..1`；没有有效页面 reward 时为 `None`，且 `skipped/deferred` 必须为 `None`；
- `FeatureVector.indices` 只包含严格递增、去重且位于 `0 <= index < HASH_DIM` 的 exact `int`，拒绝 `bool`，有明确数量和
  编码字节上限，不含原始 DOM、无限文本或自由形状 `dict`；
- `retry_after_seconds` 只允许且必须在 `deferred` 中出现，拒绝 `bool`，第一版范围为 `1..86400`；`completed/skipped` 要求
  它为 `None`，其他字段组合在 worker 内立即报 contract error；
- COMMIT acknowledgment 不确定：按第二章重读 URL processing/suppression facts，不按 exit code 或 operation ID 臆测。

fresh schema 必须把三类事实分开，API/CLI/报表也同步改名，不能继续把 `last_success_at` 解释成 fetched：

```text
processing: last_processing_attempted_at / last_processing_success_at /
            last_processing_error_kind / processing_consecutive_failures
committed standard fetch observation:
            last_fetch_attempted_at / last_fetch_success_at /
            last_http_status / last_fetch_error_kind
capture:    last_complete_get_capture_id（以及现有 capture graph）
```

`last_complete_get_capture_id` 不保留含混的裸 `last_capture_id`：它只指向与当前 GET URL graph
绑定、已经完整写入并随根事务 COMMIT 的 GET capture；同一 operation 产生多个匹配 GET capture 时取最大 ID。POST capture
或其他 URL 的 capture 不写该列，只通过现有 capture graph 和 `CaptureRef(kind, id)` 定位。任何公开 API 都把该列物化为
`CaptureRef(kind="get", id=...)`，绝不从裸数值猜 namespace。

这组 fetch 字段不是 transport audit log。只有默认 fetch hook 对本次 selected frontier URL 发出的 canonical GET 才在 package
root transaction 内暂存 observation，并且整个 operation 的根事务成功 COMMIT 后，它才成为 durable fact；hook 改成 POST
或另一个网络 URL 时仍正常执行请求，但不会把它冒充成本次 frontier GET observation。网络请求之后若有 hook 异常、
`deferred`、cancellation 或根事务 rollback，本次真实网络观察也不会留下这些字段。package 绕过标准 hook 直接使用网络同样
不会自动写它们。API/CLI/UI 必须把它们标成“最近一次已提交的标准 fetch 观察”，不得显示成“所有真实 fetch 的最后一次
尝试/成功”。`completed` 只证明 package 的处理单元正常返回；archive adapter 成功才产生 capture fact。因此 no-fetch、
只读数据库或只提交 discovery 的 handler 可以诚实 completed/skipped，而不会被 UI 统计成 fetched。

机器学习的 X 在发现候选时由 hook 压成有界 `FeatureVector`，放入对应的
`UrlCandidate(..., feature_vector=X)`，batch 仍调用现有 `ctx.urls.submit_many(candidates)`。`DirectUrls` 只把本次
`inserted + X` 汇入 runtime-private worker result；公开 `ProcessUrlResult` 只有
`outcome/page_reward/reason_code/retry_after_seconds`，不承载、也不能伪造 URL insertion 事实。当前 source
operation known COMMIT 后，parent learning service 才校验 X，并按 `topic-learning-policy` 的配置概率决定是否把 URL + X 放进独立的 bounded
fast-feedback lane。这个 lane 只在 WP-07 获批后存在，不向 durable fixed-tail queue 直接插入新 ID；所有 inserted URL
无论是否抽中、lane 是否满或进程是否重启，都仍留在数据库并由普通 `get_urls.id ASC` durable lane 执行。fast item 被选择时，
`url_id + X` 从 fast queue 一起转入 shared in-flight selection，保留到结算；默认每 8 个 fast selection 后为非空普通 queue
让出一次。目标页处理后的 Y 由 `ProcessUrlResult.page_reward` 返回。rollback、COMMIT acknowledgment unknown、lane 满或重启只丢快速反馈和训练
机会。上述字段必须同步进入 SDK 类型、private worker codec、settlement、文档和测试，主流程不猜测自由形状 dict。

No-fetch handler 可以先调用：

```python
ctx.urls.suppress(request.url_id, reason="runtime-blacklist")
```

然后返回：

```python
ProcessUrlResult.skipped("runtime-blacklist")
```

对当前 request URL，这个调用把 suppression 暂存在 settlement overlay，而不是先更新 URL row。这样 suppression effect、
processing attempted 和 baseline CAS 由同一个 terminal `UPDATE` 在同一根 transaction 中提交。COMMIT acknowledgment 不确定
时重读这三项事实；没有 generation marker，也不需要通用 terminal row。

### 4. `CaptureRef`、`RenderContext` 与 `RenderResult`

GET capture 与 POST capture 位于两个独立 identity namespace，同一个数值 ID 可以同时存在，因此 URL 加裸
`capture_id` 不能唯一定位 capture。所有 SDK render/archive read 接口使用：

```python
@dataclass(frozen=True, slots=True)
class CaptureRef:
    kind: Literal["get", "post"]
    id: int


@dataclass(frozen=True, slots=True)
class ArchiveReadResult:
    body: bytes
    content_type: str
    status_code: int | None
    final_url: str
```

`kind` 只接受小写 `get/post`；`id` 必须通过 capture layout 验证，拒绝 `bool`，其中 `0` 是合法 ID。数据库和可信
Python 内部保持 `int`；所有 browser-facing JSON 同时携带 `kind`，并把 ID 编码为 canonical
非负十进制字符串，例如 `{"capture": {"kind": "get", "id": "9007199254740993"}}`。JSON number、负数、`+1`、
`00`、小数、指数和带空白的字符串都非法，避免超过 JavaScript safe integer 后丢精度。

Web/runner 必须在解析 package route 前验证 exact kind+ID 的完整 capture graph 属于该 canonical requested URL；
`ctx.archive.read` 再做防御性复核。`body` 是 **archive-normalized representation** 的 exact bytes，不是源站 raw wire bytes：
multipart response/request 会先经过 `normalize_http_body_identity()` / request identity normalization，boundary delimiter 可能被
改写成部署固定值。`content_type` 是调用 `render_http_content_type()` 后与这些 bytes 匹配、可直接发送的非空 HTTP
Content-Type；缺失 wire header 在 capture 时已按现有逻辑落为 `application/octet-stream`，完整 graph verifier 不把缺失
codebook row 当作合法 `None`。`status_code/final_url` 是 `store_response` 提交并持久化的响应元数据。结果不包含 response
headers/cookies。平台不声称这些元数据不可伪造：fully trusted package 可以构造对象、直接写表或绕过 archive API。

目标 render 接口是：

```python
def render(
    self,
    ctx: RenderContext,
    url: str,
    capture: CaptureRef,
) -> RenderResult:
    ...


@dataclass(frozen=True, slots=True)
class RenderResult:
    body: bytes
    media_type: str
    status_code: int = 200
```

`status_code` 必须是非 `bool` 的有效 HTTP final-response status；第一版拒绝 1xx 和需要 package 自定义 `Location` 的
3xx。204 等无正文 status 必须使用空 body。`media_type` 必须通过平台现有 Content-Type normalization。render 使用独立
`render_result_max_bytes`，不能沿用当前适合小 JSON 的 1 MiB 通用 result cap；该上限只校验最终 `RenderResult.body`，不能在
启动 worker 前拿 capture 输入大小代替输出大小，因为自定义 render 可以把大 capture 生成很小的摘要。`ctx.archive.read`
若需要限制单次读取，使用独立的 `archive_read_max_bytes` 输入配置；两者都不是安全边界。最终结果在写 control pipe 前校验，
第一版不实现 streaming。编码后 JSON 和错误文本继续受较小通用上限约束。

只允许显式 `RenderResult`。原因不是类型洁癖，而是 HTTP 响应至少需要这些互相独立的信息：

- 裸 `None` 无法区分“204 无内容”“404 不可渲染”和“忘记 return”；
- 裸 JSON 值没有声明采用哪种 JSON 编码、media type 和 HTTP status；
- 裸 bytes 不知道是 HTML、图片、JSON、纯文本还是下载文件，也没有 charset/status；
- Python 中所谓“HTML”本质只是 `str`，无法和普通文本区分，更不能表达 status 或浏览器安全策略。

SDK 可以提供 `RenderResult.html(...)`、`RenderResult.json(...)`、`RenderResult.empty(status_code=...)` 等构造便利函数，
但 wire 上仍只有一个确定类型。package 不返回任意 HTTP headers；Web 层校验 media type、status 和 body 上限后统一附加
CSP、`X-Content-Type-Options`、Referrer Policy、缓存策略等安全头。所有 package render payload 固定从与
`APP_ORIGIN` 不同的 `PACKAGE_RENDER_ORIGIN` 返回；控制台如需嵌入，使用 Web 层生成的 sandbox iframe wrapper。这里的
浏览器 origin/iframe 隔离只保护控制台页面，与已经删除的 Python package runtime sandbox 无关。不能因为 package
frontend 暂时同源，就让可能包含归档内容的 render 继承控制台权限。

标准 `RenderContext` 只公开定位本次 URL/capture 的 `ctx.archive.read`、查询便利方法和必要 identity/config；runner 为
标准 render 路径打开 read-only/rollback-only transaction，默认实现不会联网、归档或改变项目状态。这是降低误操作的
API 约定，不是权限边界：同一个 fully trusted worker 仍能 import 其他模块、直接联网、使用服务账号另开可写连接或修改
文件。审查 package 代码才是避免 render 副作用的手段。

URL 用于解析当前 apex/package/handler，`CaptureRef` 用于读取明确归档；两者的绑定必须先于 package dispatch 完成。
第一阶段不保存 renderer provenance，也不固定历史 package 版本；同一个 capture 可以被当前 active package 的新 render
逻辑渲染成不同结果，因此 package render HTTP 响应固定使用 `Cache-Control: no-store`，不能把可变 current render 当成
immutable capture response 缓存。

## 五、`DefaultSiteScript` 与 Hook Pipeline

### 1. 薄父类

目标形态：

```python
class DefaultSiteScript:
    def __init__(self):
        self.process_hooks = default_process_hooks()
        self.url_admission = default_url_admission()
        self.render_pipeline = default_render_pipeline()

    def can_admit_url(self, url):
        return self.url_admission.can_admit(url)

    def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult:
        state = create_url_process_state(request)
        control = run_process_hooks(self, ctx, state, self.process_hooks)
        if control is not None:
            return control
        return ProcessUrlResult.completed()

    def render(self, ctx, url, capture):
        return self.render_pipeline.render(self, ctx, url, capture)
```

`default_process_hooks()` 每次返回一份独立的 `HookChain`；它不是共享 list，因而不同 handler 的增删、替换和冻结状态不会
互相泄漏。

`default_render_pipeline()` 的行为必须固定，不能留给实现者猜测：

```python
saved = ctx.archive.read(url=url, capture=capture)
return RenderResult(
    body=saved.body,
    media_type=saved.content_type,
    status_code=200,
)
```

它逐字节返回 archive-normalized body，并使用 `ctx.archive.read` 已经通过 `render_http_content_type()` 物化的非空
Content-Type。它始终返回 `200`，不把 capture 的 `None`、3xx、204 等抓取状态直接映射成 package render 状态，也不根据
`final_url` 生成重定向。原因是 package render 是“由当前 package 展示某个已保存表示”，不是 HTTP 协议级回放；需要
保留 capture status/final URL 语义的请求继续走独立的 platform replay。

父类不直接实现 HTTP、HTML parser、URL insertion 或 capture persistence；它只调用公共 SDK 组件。

### 2. 默认 process state

SDK 提供一个可扩展状态对象，但 operation identity 与可变 pipeline state 必须分开：

```python
@dataclass(frozen=True, slots=True)
class FetchRequest:
    url: str
    method: Literal["GET", "POST"] = "GET"
    body: bytes = b""
    content_type: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    cookies: tuple[Mapping[str, object], ...] = ()
    timeout_seconds: float | None = None


@dataclass
class UrlProcessState:
    _request: ProcessUrlRequest
    fetch_request: FetchRequest | None = None
    response: FetchedResponse | None = None
    decoded_text: str | None = None
    document: object | None = None
    submission_results: list[UrlSubmissionResult] = field(default_factory=list)
    capture_refs: list[CaptureRef] = field(default_factory=list)
    metrics: dict[str, object] = field(default_factory=dict)
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def request(self) -> ProcessUrlRequest: ...  # read-only

    @property
    def url(self) -> str: ...                    # request.url 的 read-only convenience

    def replace_response(self, response: FetchedResponse) -> None:
        self.response = response
        self.decoded_text = None
        self.document = None
```

这只是默认 SDK 的内部状态，不是强制所有 package 使用的数据模型。自行实现 `process_url` 的 package 可以完全忽略它。
hook runner 的 state 永远留在 trusted worker 内，不作为 `process_url` 的主流程返回值。state 不再保存第二份可变 `url`；
runner 在每个 hook 返回后校验原始 `(url, url_id, apex_domain_id, apex_hostname)` 未改变。`fetch_request.url` 可以由 package
显式改成其他网络目标，但那不会改变本次要结算的 frontier identity，审查和日志必须同时展示两者。

替换 response 必须调用 `replace_response()`，使旧 response 派生的 text/DOM 自动失效；否则后续 discovery 可能读取 A 的
DOM，却归档 B 的 body。`submission_results` 保留每个候选的 ordered inserted/existing/rejected/duplicate 结果及 URL ID，
供 learning hook 正确关联输入，不能只留下无法对应 rejected/duplicate 的 ID 列表。`metrics/metadata` 只是 hooks 间的
operation-local scratch；要持久化或上报必须显式调用对应 adapter。

### 3. 默认 hook 顺序

第一版默认 hooks 的规范顺序为：

```text
1. build_request_hook
2. fetch_url_hook
3. response_postprocess_hook
4. decode_or_parse_hook
5. discover_links_hook
6. archive_response_hook
7. learning_or_metrics_hook
```

登录页、验证码、Cloudflare、Cookie、内容修复等功能不建立独立公共执行接口，而是以后按需要作为
`response_postprocess_hook` 前后插入的普通 hooks。

默认阶段条件也固定：build 必须产生 `FetchRequest`；fetch 消费它并通过 `replace_response` 写入 response；postprocess
替换 response 时同样使用该方法；decode 对非文本/不支持格式保持 `decoded_text/document=None` 并正常继续；discovery 在
没有 document 时是 no-op；archive 要求当前 response 非空并保存它；learning 读取 ordered submission results。需要等待的
fetch 返回 `deferred`，不可恢复的缺失前置状态是 contract error，不靠 `None` 猜测。

### 4. Hook 调用形式

```python
def hook(script, ctx, state):
    ...
    return state  # 或显式 ProcessUrlResult.skipped/deferred(...)
```

Hook 可以：

- 原样返回 state；
- 修改或替换 state；
- 返回 `ProcessUrlResult.skipped(...)` 或 `deferred(...)` 正常停止剩余 hooks；
- 写 `metadata` 或 `metrics`；
- 添加 ordered submission result 或 `CaptureRef`；
- 抛出异常停止流程；
- 调用任意 `ctx` adapter，或直接使用 worker 内部/外部能力。

每个 hook 必须返回 `UrlProcessState` 或上述两种显式控制结果。返回 state 时 runner 校验 exact SDK 类型和不可变
operation identity 后继续；返回 skipped/deferred 时立即停止且不运行隐式 finalizer；返回 completed、`None` 或其他对象是
contract error。全部 hooks 正常完成时父类丢弃内部 state 并返回 `completed()`。因此 post-fetch 才知道“不应继续”的 hook
有一条正常、typed 的短路路径，不需要抛异常或让所有后续 hook 自行猜 no-op。

### 5. 子类修改 hook 列表

默认 hook 以稳定 ID 注册，例如 `build-request`、`fetch-url`、`response-postprocess`、`decode-parse`、`discover-links`、
`archive-response`、`learning-metrics`。每个执行单例拥有独立 `HookChain`；只能在构造期按 ID `insert_before/after`、
`replace/remove`，首次执行时冻结。运行中修改已冻结 chain 是 contract error，避免裸 list index 随 SDK 默认顺序漂移。

```python
class MySite(DefaultSiteScript):
    def __init__(self):
        super().__init__()
        self.process_hooks.insert_after(
            "fetch-url", "detect-login", detect_login_hook
        )
        self.process_hooks.insert_after(
            "detect-login", "detect-challenge", detect_challenge_hook
        )
        self.process_hooks.replace(
            "archive-response", "custom-archive", my_archive_hook
        )
```

也允许：

```python
class MySite(DefaultSiteScript):
    def __init__(self):
        super().__init__()
        self.process_hooks = HookChain([
            ("custom-fetch", my_fetch),
            ("custom-discover", my_discover),
            ("custom-store", my_store),
        ])
```

### 6. `discover_links_hook`

默认 hook 负责完整闭环，而不是把发现结果返回主流程：

```text
读取 HTML/DOM
→ 提取候选 href/src 等链接
→ 以 response.final_url 解析有效 HTML <base>，再以该 base 解析相对 URL
→ 规范化和去重
→ 可选规则/ML/站点评分
→ ctx.urls.submit_many(UrlCandidate(...))
→ 当前 worker 读取候选目标 apex binding 并 pin package snapshot
→ 当前 worker 加载目标 snapshot 并执行 route + can_admit_url
→ 当前 worker 在来源根事务中只提交明确准入的 URL
→ 将 ordered UrlSubmissionResult 写回 state.submission_results
```

LLM 可以删除这个 hook、替换 parser、改变来源过滤/评分、直接调用 `ctx.urls.submit/submit_many` 或完全不发现链接。
默认 `discover_links_hook` 必须走上述目标 package admission 路径，这是产品所需的标准行为。fully trusted package 同时
拥有这些平台表的完整权限，因此可以直接 SQL 插入、修改或删除 URL/frontier 行，绕过 `route + can_admit_url`。本文不再
虚构 authored-SQL broker 或不可绕过的 control relation；是否接受这种代码由 package 审核和运维信任决定。

### 7. `archive_response_hook`

默认 hook 保存已经由 `fetch_url_hook` 获取的 response，不能为了归档再次联网：

```text
fetch_url_hook 得到 FetchedResponse
→ response_postprocess_hook 选择/修复最终 state.response
→ ctx.archive.store_response(state.response)
→ 得到 CaptureRef(kind, id)
→ 写入 state.capture_refs
```

现有“一次调用同时联网和归档”的能力可以继续作为便利函数保留，但默认 process pipeline 应使用
“fetch once + store existing response”。

这里的“existing response”明确指 **postprocess 后 `state.response` 当前选定的表示**，不是强制回退到最初的 raw
transport body。默认目标是保存真正可用的内容页：

```python
response = ctx.http.get(url)
if is_cloudflare_challenge(response):
    response = ctx.browser.fetch(url)       # 用浏览器取得真正内容页
response = response.with_content(           # 修复正文，保留该 response 的请求/status/final URL
    body=repair_html(response.body),
    content_type="text/html; charset=utf-8",
)
state.replace_response(response)
state.capture_refs.append(ctx.archive.store_response(response))
```

因此 capture 是“package 经 postprocess 后显式选择、再经过 archive identity normalization 的 response 表示”，不承诺正文
逐字节等于最初 wire body；对 multipart，连 postprocess 结果的 boundary bytes 也会在 archive normalization 中被改写。
Cloudflare/challenge 页面只是中间结果时，默认 archive 保存后续取得并修复的内容页，绝不能因持久化实现而退回保存挑战
页。由于 package 可以直接联网、构造 `FetchedResponse` 和写数据库，平台不提供 host-verified fetch provenance；若以后
需要 forensic raw-wire 证据，必须另建独立、受信采集路径，不能改变默认 archive 的修复后内容语义。

### 8. 学习与评分

`process_url` 返回 completed/skipped/deferred 控制状态，并可返回固定、可选、finite `0..1` 的 `page_reward`（Y）。

发现时 URL state 需要的字段包括：

```text
score
topic_score
uncertainty
```

这些字段仍由 discovery 写入 URL state；训练所需 X 放入对应的候选：

```python
ctx.urls.submit_many([
    UrlCandidate(url=url, feature_vector=X),
    # 每个 URL 有自己的可选 X
])
```

host `DirectUrls` 只为 `inserted + X` 生成 runtime-private worker result。WP-07 获批后，source operation known COMMIT
才允许 parent learning service 校验/评估 X，并按配置概率把 URL + X 放进与 durable queue 分离的 bounded
fast-feedback lane；existing/duplicate 不重复加入，未抽中、lane 满或重启后的 URL 仍由普通 `get_urls.id ASC` durable
lane 执行。fast-feedback URL 完成后，主流程只在目标 operation known COMMIT 且 X/Y 都存在时调用注入的
`learning.record(X, Y)`。缺 X、缺 Y、deferred、rollback 或 commit unknown 均不训练。learning service 内部负责模型加载、
预测、calibration、训练和 checkpoint；execution 只调用窄 learning port，不直接 import 或调用全局模型。

## 六、脚本可调用的丰富 Context 接口

### 1. 保留的现有能力

以下对象都是 trusted worker 内的直接 Python adapter，不是 RPC、broker 或 capability token。`ctx.db` 绑定标准 operation
的根 transaction；其他 adapter 直接调用进程内库或外部服务。package 也可以绕过它们，直接 import 内部模块、使用服务
账号 DSN、操作 archive storage、创建客户端或写 frontier 表。

```python
ctx.db.execute(...)
ctx.db.scalar(...)
ctx.db.scalars(...)
ctx.http.get(...)
ctx.http.post(...)
ctx.browser.fetch(...)
ctx.store_artifact(...)
ctx.archive.capture(...)
ctx.scratch
```

### 2. URL 接口

```python
@dataclass(frozen=True, slots=True)
class UrlCandidate:
    url: str
    score: int = 0
    topic_score: int = 0
    uncertainty: int = 100


@dataclass(frozen=True, slots=True)
class UrlScoreState:
    url_id: int
    score: int
    topic_score: int
    uncertainty: int
    score_version: int


class UrlScoreConflict(Exception):
    url_id: int
    expected_score_version: int
    current: UrlScoreState


class UrlStateAccessError(Exception):
    pass

ctx.urls.submit(
    candidate,
)

ctx.urls.submit_many(
    candidates,
)

ctx.urls.get_states(url_ids)  # -> list[UrlScoreState]
ctx.urls.update_scores(
    url_id,
    expected_score_version=...,
    score=...,
    topic_score=...,
    uncertainty=...,
)  # -> UrlScoreState

ctx.urls.suppress(url_id, reason)
ctx.urls.unsuppress(url_id)
```

在 `process_url` operation 中，若 `url_id` 就是当前 `ProcessUrlRequest.url_id`，标准 suppress/unsuppress helper 只修改
operation-local settlement overlay；runner 最后以 selection 时的 processing + suppression baseline 做一次 CAS；两个可空值
都用 SQL `IS NOT DISTINCT FROM` 比较，同时写入
最终 suppression 和 processing outcome。对其他 URL，或在 periodic/frontend action 等 operation 中，helper 直接在当前
root transaction 更新目标行。fully trusted package 若对当前 URL 绕过 helper 先执行 direct SQL，会使标准 terminal CAS
冲突并 rollback；平台不试图猜测或合并这种绕过。

`submit` 是单项便利形式，语义与批量版本一致；不存在旧 `ctx.submit_url` alias。`submit_many` 是当前 worker 内、绑定
来源根 transaction 的直接 batch API：它必须按第二章定义的目标 apex/package 准入流程，批量完成 canonical identity、
binding 读取、immutable snapshot 解析以及 `apex_domains/full_domains/get_urls/get_url_states` 的创建或已有行解析，以减少数据库
round trip。返回值按输入顺序给出 `inserted/existing/rejected/duplicate` 和允许项的 URL ID；重复 canonical URL 只做
一次目标准入和一次持久化。

同一 batch 出现 canonical collision 时，**第一项的完整 `UrlCandidate`（包括三个 score）胜出**，不做隐藏 max/平均。
后续项返回 `duplicate` 和 zero-based `duplicate_of=<first_input_index>`；首项被允许时重复项复用同一 URL ID，首项被拒绝时都没有
URL ID。调用方若需要合并多个 anchor/page 观察，必须在 submit 前自行聚合，或在成功取得 ID 后走显式 score CAS。

每个 batch 中的 unique canonical target URL 都执行当前目标 package admission，已有 URL 也不例外：明确 `True` 时新行
返回 `inserted`、旧行返回 `existing`；明确 `False` 时返回 `rejected` 且不给该调用方 URL ID。拒绝一个已有 URL 不删除、
不 suppress 其历史行，因为 `can_admit_url` 只决定本次 discovery 是否采用它；该 URL 真正被 frontier 处理时仍由其当前
router/no-fetch 策略决定。这样“已有行快速路径”也不能绕过用户要求的目标 `route + can_admit_url`。

标准 helper 拒绝 `bool` 和超出对应 signed-int16 数据库范围的 score/topic/uncertainty，并对 batch 数量和单 URL 字节数
做普通输入保护。这些检查避免 accidental misuse，不是 sandbox：package 能直接写 DB，也能自行分批或绕过 helper。

`get_states` 返回与输入 ID 对应的显式
`UrlScoreState(url_id, score, topic_score, uncertainty, score_version)`。fresh schema 增加
`get_url_states.score_version INTEGER NOT NULL DEFAULT 0`。第一版的评分写入规则保持简单且确定：新建
`get_url_states` 时使用候选的 `score/topic_score/uncertainty` 且 `score_version=0`；URL 已存在时，
`submit/submit_many` 保留现值，只返回既有 ID，不能因候选默认参数而重置评分。重新发现带来新证据时，hook 读取当前
state，自行计算三个新值，再把读取到的 `score_version` 作为 `expected_score_version` 调用 `update_scores`。三个 score
字段都是必填的精确赋值；helper 执行 `WHERE url_id=:id AND score_version=:expected` 的单行 CAS，成功时在当前 worker
transaction 内原子写入并以 checked arithmetic 递增 `score_version`，返回新 `UrlScoreState`；`score_version`
不匹配时 SDK 只抛出 typed、
retryable `UrlScoreConflict`，其中携带 current state，绝不 last-write-wins，也不存在“有时返回 conflict”的第二种 wire
形状。`score_version` 只允许 `0..2^31-1`；到达上限后拒绝更新并抛出 non-retryable `UrlStateAccessError`，不回绕。所有标准
platform、人工标注和 package score writer 都经过同一 `score_version` 规则；direct SQL 仍能绕过，这是完整
数据库权限的已接受结果。

typed helper 的默认 scope 是当前 archive project：它允许读取/更新该项目内任意 GET URL 的 score，因为来源 package
必须能为跨 apex 候选评分，periodic learning 也可能重评历史 URL。不存在、scope 不匹配、非法 URL ID 或超范围值抛出
非 retryable `UrlStateAccessError`。这是 API 数据模型，不是数据库权限隔离；服务账号和直接 SQL 可以访问其数据库角色
本来可见的所有项目/tenant 数据。

SDK 不做 `max`、平均、首次值优先等隐藏合并，采用何种观测合并策略由 package/learning hook 明确决定。这样既不会意外
用默认值覆盖旧评分，也能保留后来更强的相关性证据供报表、学习或未来提交前决策使用，并且不会因两个来源并发执行
`get_states → update_scores` 而静默丢失其中一个观察。标准 frontier 明确不读取这些值。

#### Frontier 不消费评分：纯 ID sweep 的完整协议

`score/topic_score/uncertainty` 是 URL metadata，不是 durable queue key。当前 baseline 的标准 durable frontier 对已提交
URL 不设 topic threshold、exploit/exploration lane、fairness lane 或 priority budget；唯一顺序是 `get_urls.id ASC`。
想阻止低相关候选进入 backlog，source package 必须在 `submit_many` 前作出决定；一旦写入 GET URL 表，评分更新不会改变
它在 durable sweep 中的位置。WP-07 可选 fast-feedback lane 只消费 committed `inserted + X` 并按概率准入，既不读取这些
持久化 score 字段作为 durable 排序键，也不改变 durable sweep。

第一版只持久化以下调度/处理事实：

```text
sweep_state.id = 1
sweep_state.cursor                         已安全结算/排除的 ID 连续前缀
sweep_state.sweep_started_at               当前 sweep 的 ProjectSecond 起点

get_url_states.last_processing_attempted_at
get_url_states.last_processing_success_at
get_url_states.last_processing_error_kind
get_url_states.processing_consecutive_failures
get_url_states.suppression_reason
```

没有 generation/tail/config/dispatch index/budget state，也没有 URL lease owner/expiry/operation ID/claimed generation。
fixed tail、scan position、queue、in-flight set、defer-not-before、当轮临时排除项和已完成前缀都属于 active coordinator
内存。

**启动和选择：** coordinator 用一个专用长连接取得固定 advisory leadership lock；失去连接就停止新 dispatch，新的
coordinator 取得同一 lock 后才开始恢复。它读取/初始化 singleton `sweep_state`，从 durable `cursor` 恢复 scan position，
并把此刻可见的 `max(get_urls.id)` 记为 process-local fixed tail。随后分批执行等价查询：

```sql
WHERE get_urls.id > :scan_id
  AND get_urls.id <= :fixed_tail
  AND suppression_reason IS NULL
  AND apex/package 通过当前硬 eligibility
  AND (
        last_processing_attempted_at IS NULL
        OR last_processing_attempted_at < :sweep_started_at
      )
ORDER BY get_urls.id ASC
LIMIT :batch_size
```

“硬 eligibility”只表示 paused/banned/inactive 等此刻不能运行的状态，不允许借此读 score 或改变 eligible URL 的 ID
相对顺序。查询把 item 放入 FIFO queue；若同一 coordinator 的 defer-not-before 尚未到期，则把它标为本 sweep 临时排除，
否则从 queue 头部派发到空闲 worker slot 并记入内存 in-flight。多个 worker 可以乱序完成，但选择次序仍是 ID 升序；慢 ID
不阻止较大 ID 被执行，只阻止 durable cursor 越过它。

**安全 cursor：** scan position 可以先读到很远，durable cursor 不可以。coordinator 只把 `min(queue IDs,
in-flight IDs) - 1` 之前且已经扫描过、并已结算或明确作为本 sweep 临时排除的连续前缀视为安全；没有 pending item 时
最多推进到 scan position。cursor 按
`flush_every` 或 `flush_interval` 用短 transaction 批量写入，并核对 `sweep_started_at` 仍是本轮值。crash 可能丢掉尚未
flush 的内存完成信息，所以恢复后会重复一段 ID；它不能让 cursor 因 scan 领先而越过未结算 item。

**每个 URL 的 settlement：** selection 同时记录本轮 `sweep_started_at`、读取到的旧
`last_processing_attempted_at` 与 `suppression_reason`；下式中的 start 始终是该 selection 冻结的值。当前 URL 的标准
suppress/unsuppress 只进入 overlay；正常 root transaction 最后以两个旧值通过 SQL `IS NOT DISTINCT FROM` 做
CAS，并在同一个 terminal
`UPDATE` 中写 processing outcome 与 overlay 的最终 suppression：

- `completed`：写 `last_processing_attempted_at=settlement_second`、`last_processing_success_at=settlement_second`，清 error，
  consecutive failures 归零；
- `skipped`：写 processing attempted，清本次 error 并把 consecutive failures 归零，但不写 processing success；需要
  跨 sweep 持续跳过时同事务写 `suppression_reason`；
- package/platform failure：package root transaction rollback 后，独立短 transaction 按旧 baseline 写 attempted、
  error kind 和递增 failure count；
- `deferred`：root transaction rollback，不改任何 processing 字段；coordinator 只在内存中记录 not-before，把该 item
  作为本 sweep 临时排除并允许连续安全前缀越过；后续 sweep 到期后再按 ID 顺序执行；
- worker 在执行或 rollback 前被取消：不结算、不推进该 item，待连接确认关闭后重派。

每次 completed/skipped/failure CAS 都在数据库中计算一次：

```text
settlement_second = max(ProjectSecond(clock_timestamp()), sweep_started_at)
```

同一 settlement 的 attempted/success 字段复用这个值，不使用 worker wall clock。这样即使数据库时钟在 sweep 期间回拨，
本轮 terminal attempt 仍满足 `last_processing_attempted_at >= sweep_started_at`，能被恢复查询可靠排除。

**重叠与 COMMIT unknown：** coordinator crash 后，旧 worker 可能仍在运行，新 coordinator 也可能从落后的 cursor 重派
同一 URL。使用相同 baseline 的 worker 中，先提交者改变它，后提交者 CAS 为 0 并 rollback 标准 DB effects。若 COMMIT
请求已发出但 ACK 丢失，coordinator 读回 URL 行：只有
`last_processing_attempted_at >= selected_sweep_started_at` 才证明该 sweep 已有标准结算；suppression 变为非空则重新检查
hard eligibility，并可作为本 sweep 排除。若 baseline 未变可以重派；若 baseline 已变但 attempted 仍早于本 sweep 且 URL
仍 eligible，说明本 selection 没有结算，只能以新 baseline 重派，不能推进 cursor。数据库不可读则保持 item/prefix
blocked 并重试读取。这里要证明的是“该 sweep 的 URL 已结算”，不是辨认究竟哪一个进程赢，因此不需要 durable
operation ID。rollover 前还必须确认本 coordinator 已知的所有 losing/cancelled worker 已退出或其 DB connection 已关闭；
跨 rollover 才到达 terminal CAS 的更早 worker 只能匹配它冻结的旧 baseline，不得被新 sweep 错认成结算。

**rollover：** 只有 scan 到 fixed tail、queue 为空、in-flight 全部有确定结果且安全 cursor 已 flush，coordinator 才开始
下一 sweep。它等待可配置的 `min_sweep_interval`，再在短 transaction 中按下式计算并 CAS singleton；同一 statement 把
`cursor` 置 0：

```text
new_sweep_started_at = max(
    ProjectSecond(clock_timestamp()),
    checked_add(old_sweep_started_at, 1 second),
)
```

`checked_add` 溢出时整笔 rollover transaction fail closed：`cursor` 与 `sweep_started_at` 都保持旧值，报告
`ProjectSecond` 范围错误并停止新 sweep；绝不回绕、饱和、复用旧起点或只提交 `cursor=0`。COMMIT unknown 时先读回
singleton；成功后重新从 0 扫描并取得新的 process-local fixed tail。该公式同时覆盖一秒精度碰撞和数据库时钟回拨。

`get_urls.id` 使用 sequence cache，所以 fixed tail 只能让当时可见的 backlog 有界，不能证明提交时刻的严格分代：旧连接
可能在 tail 冻结后提交一个预先缓存的低 ID，而 cursor 已经过它；下一 sweep 从 0 重扫时会看到它。本文承诺的是最终可见
和 crash 不因 cursor 跳跃而漏掉已选择 URL，不承诺“tail 后创建的 URL 必定只属于下一代”。

这个方案明确接受三项代价：crash/ACK unknown 附近可以重复调用 package，process-local defer 延迟可在 crash 后丢失并
提前重试，高分 URL 不能插队。deferred item 不阻塞 fixed-tail rollover；同一 coordinator 只会在 not-before 到期后的后续
sweep 再执行它。得到的收益是只有一个排序键、一个 singleton cursor/start time 和一组本来就需要的 processing facts，
不再维护 lease reclaim、generation rollover、lane fairness、durable budget 和通用 operation history 的组合状态机。

### 3. 已抓取响应归档接口

```python
ctx.archive.store_response(response) -> CaptureRef

ctx.archive.capture(url, ...)
ctx.archive.read(url=url, capture=capture_ref) -> ArchiveReadResult
```

- `store_response`：保存 postprocess 后已有 response，不重新联网，返回 `CaptureRef`；
- `capture`：便利模式，一体化抓取并立即归档，也返回 `CaptureRef`；需要自定义修复时使用 fetch → postprocess →
  `store_response` 的拆分形式；
- `read`：供 package render 按 URL+`CaptureRef` 读取已保存表示。

`ctx.http.get/post` 和 `ctx.browser.fetch` 直接在 worker 内执行，返回普通显式值。`FetchedResponse` 携带 archive 需要的
request identity、最终 URL、status、正文和 Content-Type；headers/cookies 可供本次处理逻辑临时读取，但不是 capture
持久字段：

```python
@dataclass(frozen=True, slots=True)
class FetchedResponse:
    requested_url: str
    request_method: Literal["GET", "POST"]
    request_body: bytes | None
    request_content_type: str | None
    body: bytes
    status_code: int | None
    content_type: str | None
    final_url: str
    headers: Mapping[str, str]          # 只在当前 worker 流程中使用
    cookies: tuple[Mapping[str, object], ...]

    def with_content(self, *, body: bytes, content_type: str | None = None): ...
```

`with_content(..., content_type=None)` 明确表示保留当前 response 的 Content-Type，不是清空；需要改成通用二进制类型时显式
传入 `application/octet-stream`。第一版不提供“删除 Content-Type”这一第三种状态，避免 `None` 同时表示默认参数和
override value。

`store_response` 是进程内 direct archive adapter。它从传入值读取 request identity、status、final URL、最终 body 和
Content-Type，在当前 root transaction 中直接写 archive；没有 response ledger、opaque handle 或 child→host RPC。
正文经 `with_content` 修复后，保存的是该表示再经过 archive normalization 的 bytes；非 multipart 通常不变，multipart
boundary 可能被规范化。Cloudflare 绕过等产生另一份 response 时，hook 通过 `state.replace_response` 选择新 response，
于是归档新 response 的 request/status/final URL 和内容页。

这个模型不提供不可伪造 provenance。fully trusted package 可以手工构造/修改 `FetchedResponse`、直接写 capture 表，或
让额外连接独立提交。标准 adapter 仍校验 URL、GET/POST request shape、status、body 和 Content-Type 形状，但它只能保证
正常 API 的一致性，不能证明网络请求真实发生过。

持久化继续严格沿用当前 capture 模型：保存 request identity、archive-normalized response body、持久化 Content-Type
identity、HTTP status 和必要的 final URL override；POST 另保存 archive-normalized request Content-Type/body artifact。
multipart request body 同样可能改写 boundary，因此不能称为 raw exact request bytes。packfile/local backend 必须保留现有
崩溃顺序：正文在数据库 metadata COMMIT 前写入并 fsync；rollback 可以留下无引用尾部，但不能让已提交 capture 指向尚未
durable 的正文。任意 response headers/cookies 只在 operation 内供 hook 使用，不写入 capture，也不参与 GET/POST durable
identity。

### 4. 进程内 PackageRegistry 与路由

operation worker 持有一个只活到本 operation 结束的 `PackageRegistry`。低层内部代码可以直接解析任意 URL 对应的 target
apex/current package，并从首次解析时 pin 的 revision-specific snapshot 取得 router/handler：

```python
target = ctx.packages.route_for_url(url)
handler = target.router.route(target.context, target.canonical_url)
```

这完全发生在当前 worker，不经过 Web/supervisor、RPC 或另一个 child。`ctx.urls.submit/submit_many` 是推荐的一站式公开
接口，因为它在同一根 transaction 中统一完成 target identity create/read、binding snapshot、route、`can_admit_url` 和
URL/frontier 写入。低层 registry 入口不会自动持久化 URL；fully trusted package 也始终可以绕过 registry 直接 import
其他 package 源码或写 DB。

### 5. 动态 URL 黑名单

```python
ctx.url_blacklist.matches(url)
ctx.url_blacklist.list()
ctx.url_blacklist.add(kind=..., pattern=...)
ctx.url_blacklist.remove(rule_id)
```

第一版支持已确认的规则类型：

```text
exact
host
path_prefix
glob
```

### 6. 周期任务控制

```python
ctx.periodic.register(name, interval_seconds, *, apex_id=None)
ctx.periodic.unregister(name, *, apex_id=None)
ctx.periodic.enable(name, *, apex_id=None, run_now=True)
ctx.periodic.disable(name, *, apex_id=None)
```

`None` 是明确的 package-wide scope，不隐式采用当前 apex；完整 ownership、调度和 limit 语义见第九章。

### 7. 前端注册

```python
ctx.frontend.register(
    name="default",
    static_root="frontend/dist",
)

ctx.frontend.unregister()
```

标准 `ctx.frontend.register/unregister` 只出现在 lifecycle prepare context：validation 中的变更随根事务 rollback，activation 中
的最终 registration 由发布 workflow 冻结进该 accepted source identity 的 frontend manifest。process URL、periodic、render
和 frontend action context 不暴露这个 helper，避免 current registration 在没有对应 immutable browser artifact 时漂移；
fully trusted package 仍能 direct SQL 绕过，Web 遇到 registration/manifest 不一致时必须 fail closed。

### 8. 暂缓接口

以下系统暂不实现：

- 持久浏览器 Cookie/profile；
- 登录凭据和加密 session store；
- 验证码 solver；
- renderer provenance；
- 面向 package、可绕过 learning service 的强制在线模型训练 API。

普通 package 仍可以在当前 invocation 使用 HTTP response 中的 headers/cookies，并自行通过业务表实现它需要的逻辑；
这些 headers/cookies 默认不进入 capture。

## 七、Package 0

Package 0 是主项目固定代码，不经过 LLM workflow，不由 Site-AI 发布流程修改。

目标目录：

```text
scripts/site_packages/0/
├── router.py
├── lifecycle.py
├── default_site.py
├── no_fetch_site.py
├── periodic.py          # 有默认任务时才需要
├── frontend.py          # 有前端 action 时才需要
└── frontend/            # 可选浏览器静态文件
```

这个目录是应用构建输入，不是 worker 在线读取的可变 live tree。部署必须把 Package 0 复制/校验为按 source digest 命名的
immutable deployment snapshot，operation resolver pin 该 exact root；禁止在运行节点原地覆盖 `scripts/site_packages/0` 后
让旧进程继续 lazy import/resource read。Package 0 与共享 SDK/应用代码一起发布：集群先停止新 worker，drain/终止全部
in-flight worker，再物化并验证 Package 0 source/browser manifest、原子切换 deployment identity，最后统一重启；第一版不做
新旧 Package 0/SDK 混跑的 rolling deploy。历史 snapshot 与普通 accepted/browser tree 一样不在线物理 GC，只能在离线
全局 barrier 下清理。

### 1. 默认执行对象

```python
class PackageZeroDefaultSite(DefaultSiteScript):
    pass


DEFAULT_SITE = PackageZeroDefaultSite()
```

默认行为：

- URL 允许准入；
- `process_url` 使用默认 hooks；
- 抓取 URL；
- 从 HTML 中解析候选链接，由当前 worker 按目标 apex/package 路由准入并提交；
- 显式归档 postprocess 后选定的 response；
- 提供默认 render。

### 2. No-fetch 执行对象

```python
class PackageZeroNoFetchSite(DefaultSiteScript):
    def can_admit_url(self, url):
        return False

    def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult:
        ctx.urls.suppress(request.url_id, "runtime-blacklist")
        return ProcessUrlResult.skipped("runtime-blacklist")

    def render(self, ctx, url, capture):
        return RenderResult.empty(status_code=404)
```

### 3. 动态 URL 路由黑名单

Package 0 router 首先检查持久运行时黑名单，命中后路由到 no-fetch 对象。黑名单需要持久化，不能只存于
模块级 list，因为多个 worker、进程重启和 revision cache 必须共享同一份运行时策略。

建议增加项目级 `url_blacklist_rules`：

```text
id
kind                 exact / host / path_prefix / glob
pattern
enabled
created_at
updated_at
```

运行时修改通过 API、package frontend 或 `ctx.url_blacklist` 完成。规则新增后：

- 新发现 URL：router 命中 no-fetch，`can_admit_url=False`，不进入 URL 表；
- 已存在 frontier URL：router 命中 no-fetch，transaction 内 suppress，并返回 skipped；
- `process_url` 不执行抓取、不新增归档；package render 路由到 no-fetch handler 并返回明确 404；
- 不自动删除历史 capture；
- 不阻止平台已有的离线 replay 查看历史 capture。

这个规则按当前方案是 **Package 0 的 route/admission 策略**，不是 PAC 或网络层防火墙。它保证直接交给 Package 0 的
初始 URL 在命中时走 no-fetch；第一版不要求 `ctx.http`/browser 的每次 redirect 和子资源请求重新进入 router，因此
不承诺“任何 transport 永远不可能到达匹配 URL”。规则删除只影响后续 route/admission；已经 suppress 的 URL 由
operator/package 显式 `unsuppress`，不做重叠规则的自动推断。

Package 0 router 读取 matcher snapshot 的时刻就是该次策略判断的线性化点；并发 add/remove 不回滚已经完成的 target
decision，只影响随后开始的 route/admission。这与黑名单不是网络防火墙的范围一致，不为它增加全局
blacklist-generation fence。

## 八、Lifecycle

### 1. `prepare`

目标职责包括：

- 幂等创建/修改 package 业务表；
- 调用 `ctx.periodic.register` 注册初始任务；
- 调用 `ctx.frontend.register` 注册前端根；
- 初始化 package 自有配置；
- 允许把主要实现放在 `periodic.py`、`frontend.py` 或其他模块。

### 2. `trial`

- 拼写固定为 `trial`；
- validation 中与 `prepare` 共享 transaction，最终 rollback；
- package 自己决定测试哪些 URL、hooks、render、任务或 action；
- 平台不自动枚举并执行全部 periodic tasks；
- 删除当前“每个已注册 plan 必须恰好执行一次成功网络请求”等 plan validation 约束。

## 九、周期任务设计

### 1. Package-owned 所有权与数据模型

`crawl_plans` 继续作为唯一调度控制事实，但 fresh schema 直接从 apex-owned 改为 **package-owned**，不保留旧字段
兼容：

```text
crawl_plans
  id
  site_ai_package_id        NOT NULL
  apex_domain_id            NULL
  task_name                 NOT NULL
  interval_seconds          NOT NULL
  enabled                   NOT NULL
  next_run_at               NOT NULL
  last_run_at               NULL
  consecutive_failures      NOT NULL
  last_error                NULL
  schedule_version          NOT NULL DEFAULT 0
  last_settlement_token     UUID NULL DEFAULT NULL
  created_at
  updated_at
```

逻辑 identity 是 `(site_ai_package_id, apex_domain_id-or-NULL, task_name)`，NULL 必须按“相等”参与唯一约束。同名的
package-wide task 与 apex-specific task 是两个不同任务。`site_ai_package_id` 是选择 package code/snapshot 的唯一
权威来源，调度器不能再从 apex 当前 package 反推任务 owner。

外键语义：删除 package 级联删除其全部任务；删除 apex 级联删除显式绑定该 apex 的任务；package-wide task 不受单个
apex 生命周期影响。`crawl_plans` 是 package-owned durable scheduler fact，不是宿主私有 control relation。标准代码使用
`ctx.periodic` 保持 identity/version 一致，但 fully trusted package 也可以直接 SQL 读写或修改 schema。

`apex_domain_id` 只表示该 task 希望得到的可选运行上下文，不改变 owner。apex 换绑其他 package 时不删除、不转移这些
plans；是否保留、改绑或删除由 owner package/LLM 决定。package 暂时 inactive/updating 时，其 enabled plans 保留原排期
但标准 scheduler 不 dispatch、不计 failure；重新 active 后已到期任务重新具备资格。package 删除由 FK cascade 清理。

### 2. 注册 API 与 Apex 选择

```python
ctx.periodic.register(
    name,
    interval_seconds,
    *,
    apex_id=None,
)

ctx.periodic.unregister(name, *, apex_id=None)
ctx.periodic.enable(name, *, apex_id=None, run_now=True)
ctx.periodic.disable(name, *, apex_id=None)
```

typed helper 从当前 worker operation identity 自动填入 `site_ai_package_id`，API 不接收该参数。`apex_id=None` 明确表示
package-wide，即使当前 operation 有 apex context 也不隐式继承；需要 apex-specific task 时，LLM 显式传入
`apex_id`。helper 只做 ID/外键和基本 shape 检查，不要求 apex 当前绑定该 package，也不判断“这个任务在业务上是否
应该绑定该 apex”。直接 SQL 可以绕过 helper 的默认 identity，因此 package ownership 是信任契约而非访问控制。

`register` 创建或更新 interval；`unregister` 删除未来调度；`enable/disable` 保留配置并切换状态。每次实际变更递增
`schedule_version`。为避免排期语义留给实现者猜，第一版固定：新 registration 默认为 enabled、`schedule_version=0`、
`last_settlement_token=NULL`，且 `next_run_at = database_now + interval`；对已有 registration 再次 `register` 只更新 interval
并保留 enabled/next_run；`enable(run_now=True)` 把 next run
设为 database now，`run_now=False` 则设为 now + interval；disable 保留 next_run 但 scheduler 不选。正常完成和失败都从本次
`finished_at + interval` 排下一次，不从旧 next_run 追赶，不加 jitter，也不另设指数 backoff；failure count 只供观察和未来
策略使用。

`prepare` 是命令式且幂等的 API：本次未提及的旧 registration 默认保留，LLM 删除任务时必须显式 `unregister`；平台不
扫描文件猜测 desired state，也不自动执行所有任务来替 LLM 发现问题。

periodic invocation 可以用标准 `ctx.periodic` 修改任何 plan，包括当前 plan，但 helper 在 task 运行期间只把 mutation 暂存
在 operation-local overlay；同一 task 通过 helper 读取时能看到 overlay。正常返回后，runner 根据最终 overlay 计算当前
plan 的 delete/disable/update/next-run 结果。settlement 只在写入阶段按 package ID 升序取得 transaction-scoped advisory
lock，再把已有 plan 按 plan ID 升序写入、尚无 ID 的 registration 按稳定 ownership/identity 顺序插入；每个已有行都用
读取到的 `schedule_version` 做 CAS。这样不需要任务执行前长持当前 plan row lock，也避免两个标准 task 因各自先锁自己、
再改对方形成 A↔B 死锁。任一 CAS 或 registration identity 冲突使整个 root transaction rollback；package 直接 SQL 不
经过 overlay，仍可造成普通数据库冲突/死锁，这是 fully trusted 模型的已接受范围。

### 3. Registry 与执行 Context

一个 package 可以注册多个稳定 task name；`periodic.py` 是可选 registry，实际函数可以位于任意文件：

```python
TASKS = {
    "discover-new": discover_new,
    "refresh-existing": refresh_existing,
}
```

注册的是 task name 和 schedule，不是文件名或 Python 函数对象。文件改名但 task name 不变时 identity 不变；平台不按
文件数量自动扫描注册。到期时按 package snapshot 加载 `periodic.TASKS[name]` 并直接调用，不经过 router。缺失 task、
签名错误或运行异常形成普通 package failure，不增加“LLM 生成的任务是否合理”一类业务验证。

第一版 task 签名固定为 `def task(ctx) -> None`；持久结果通过 `ctx` 显式写入，正常顶层返回只能是 `None`，不把自由
JSON/bytes 当成隐式 report。调度器只关心正常返回、异常、schedule CAS 和 transaction outcome。

apex-specific task 的 context 直接带非空 `ctx.apex_domain_id/apex_hostname`，作为 HTTP、URL 和 archive helper 的默认
identity。package-wide task 的这些字段是 `None`；需要指定 apex 的便利视图时，由任务逻辑显式选择：

```python
apex_ctx = ctx.for_apex(apex_id)
apex_ctx.http.get(...)
apex_ctx.urls.submit(...)
```

`ctx.for_apex` 在当前 worker/root transaction 中直接读取 apex 并返回另一个 identity view，不经过宿主、RPC 或 nested
invocation，也不要求 apex 绑定当前 package。它只是减少重复传参；package 始终可以直接创建客户端或操作任意可见数据。

### 4. 调度与结算

```text
单 active coordinator 按 plan ID 升序选择 due plan，并在内存 reservation set 中登记
→ 为该 selection 启动 disposable worker
→ worker 重读 plan、schedule_version、enabled/due 与可选 apex context；不锁行跨 task 执行
→ current live resolver 解析并 pin package immutable snapshot
→ 当前 trusted worker 直接调用 periodic.TASKS[task_name](ctx)
→ 按 plan ID 应用 staged helper mutations
→ task effects、current plan schedule CAS 与 last_settlement_token 在同一 root transaction 提交
→ worker 退出，coordinator 释放内存 reservation
```

coordinator selection snapshot 至少包含 `plan_id/schedule_version/enabled/next_run_at/package_id/task_name/interval/apex_id`，
并生成一个随机 settlement token；token 不是 lease，也没有 expiry，只保留在 envelope 和 current plan 的最后结算列中。
worker 在调用 package 前发现 row 缺失、disabled/not-due 或 version/identity 改变，就取消旧 selection，不执行 task。

正常返回时，未修改的 current plan 写 `last_run_at=finished_at`、failure count=0、error=NULL、
`next_run_at=finished_at+interval`、`schedule_version+1` 和本次 token。标准 helper staged 了 self-disable/update 时按最终值写同一
行并带 token；self-unregister 则删除该行。异常时 root transaction rollback，再用独立短 transaction 对 selection version
做 CAS，写 failure、`next_run_at=finished_at+interval`、version+1 和 token。staged 的其他 mutation 不在 failure transaction
重放。

没有 per-plan durable lease。正常运行时内存 reservation 防止同一 coordinator 重复派发；coordinator crash 后旧、新 worker
可以重叠，但只有一个能以旧 `schedule_version` 提交标准 DB effects。外部 HTTP、额外连接提交、文件或 subprocess effects
仍可能重复，因此 task 必须可重入，平台不宣称 exactly-once。

COMMIT acknowledgment unknown 时只读回 current plan：`last_settlement_token` 等于 envelope token 表示本次已提交；row
不存在表示 task/self-mutation 或外部管理已删除它，旧 selection 终止；version 已改变但 token 不同表示旧 snapshot 已失效，
也不重跑旧 snapshot；row 仍精确等于 selection baseline 才允许重新派发；数据库不可读则保留 reservation 并继续查询。
这使 recovery 协议闭合，而不需要 plan lease 或通用 `operation_runs` 表。

### 5. 限制重新评估

删除固定最多 16 个任务、validation 自动执行全部任务、每个任务必须联网、必须恰好成功一次请求，以及按文件数量
推断 task 数量等业务假设。任务数量不设置任意常数；由 LLM 决定创建多少任务、是否绑定 apex 以及任务内容。

保留的只是 scheduler 为正确运行所需的机械约束：task name/interval 的数据库形状、正 interval、due scan 批量上限、
普通 worker 并发、进程内 reservation、schedule CAS 和可配置的普通 wall timeout。没有固定 task 数量、每个 package 的业务
配额、RPC/fetch 次数或 sandbox memory/PID/cgroup limit。fully trusted package 可以直接改表、另开连接或创建进程，所以
这些调度参数也不是安全边界；它们只定义标准 scheduler 的行为。

## 十、Package 前端

### 1. 注册粒度

一个 package 最多注册一个前端根名称；除平台保留 path segment 外，内部页面数量和业务路径不建数据库行或任意上限：

```text
/frontend/{name}/
/frontend/{name}/{path...}
```

当前 registration 持久化：

```text
package_id
registered name
static_root
```

current registered name 全局唯一，package ID 唯一，因此一 package 最多一行。available 状态由 package active/current accepted
snapshot 和文件存在性派生，不重复持久化第二个 active flag，避免两套状态漂移。Web 请求在短数据库事务中解析并 pin
revision，只读取该 revision 内经过验证的相对 `static_root`。

此外，每个 accepted source + activation 最终 registration identity 在发布时必须写入不可变的
`FrontendReleaseManifest`，或者写入明确的 no-frontend tombstone。同一 source 若在不同 activation 得到不同
name/static root，会形成不同 browser release，而不是覆盖旧 manifest。immutable identity/digest 与可变 retention 分表：

```text
FrontendReleaseManifest
package_id
package_revision             globally unique immutable token
source_commit_oid            Package 0 可为 NULL
source_digest                accepted Python source tree digest
registered_name              frontend manifest 必需，tombstone 为 NULL
static_root                  frontend manifest 必需，tombstone 为 NULL
materialized_digest          frontend manifest 必需，tombstone 为 NULL

FrontendReleaseRetention
package_revision             PK/FK -> FrontendReleaseManifest ON DELETE CASCADE
superseded_until             ProjectSecond NOT NULL
```

current revision 没有 retention row；换代时为 predecessor upsert 有界 deadline，重新激活同一个 token 时删除 target 的
retention row。retention 只控制 superseded release 的在线可达期限，不参与 revision identity，也不定义 currentness。显式
package 删除通过 FK cascade 同时删除 manifest/tombstone 和 retention row。

`package_revision` 在任何 placeholder substitution 之前由 accepted source identity 和 activation 已冻结的 registration
identity 共同确定；registration 使用 `none` sentinel，或 exact UTF-8 `registered_name/static_root`。它不依赖
`materialized_digest`，因此不存在“先知道 revision 才能构建、先构建才知道 revision”的循环；Package 0 使用 NULL commit
和部署时 source digest，同样得到稳定 token。所有字段使用长度前缀，不靠分隔符猜边界：

```text
frame(x) = uint32_be(len(x)) + x
registration = frame(b"none")
            or frame(b"frontend") + frame(registered_name.utf8) + frame(static_root.utf8)
payload = frame(b"site-ai-frontend-revision-v1")
        + frame(canonical_decimal(package_id).ascii)
        + frame(source_commit_oid.ascii if non-NULL else b"")
        + frame(source_digest.lower_hex_ascii)
        + frame(registration)
package_revision = base64url_without_padding(SHA256(payload).digest())
```

`FrontendReleaseManifest` 本身就是 source identity + frozen registration identity → `package_revision` 的持久映射。同一 token
重复插入时只能 read back 并接受全部 immutable identity 与 `materialized_digest` 完全相同的行；任何同 token 异值都作为
digest/identity collision fail closed，绝不 UPDATE 或覆盖。materialized digest 只验证 substitution 后的 browser tree，
不反向参与 revision token。

current URL 使用 optimistic combined resolver，不能“读一次 registration，再读一次 pointer”后拼出跨 activation 的混合
identity：

```text
读 D1 = (package active/updating state, current registration)
→ current live source resolver 得到 S1 = (commit-or-NULL, digest)
→ 再读同一 DB tuple 得到 D2
→ 再次 current live source resolver 得到 S2
```

只有 D1/D2 完全相同且都为 active、S1/S2 完全相同，并且推导出的 revision 与 manifest/tombstone 全部 identity/digest
一致时才接受；pointer conflict 可有界重试，仍不稳定或处于 updating/inactive 则 503 且不执行 package code。activation 在
修改 accepted ref/runtime pointer 前必须先把 package 置为 updating，使这组双采样不会把新 source 与旧 active
registration 当作 current。这里不需要 current accepted revision DB row，也不把任何锁持到请求 COMMIT。

`/_rev/{package_revision}/...` 先用全局唯一 token 定位 immutable manifest，再核对 path 中的 name，不能反查可变
registration。revision 只有在它等于上述 combined resolver 得到的 current identity，或存在尚未到期的 retention row 时才
能读取；其他情况返回 410。这样 A revision 发布后，即使 B 改名、移动 static root 或 unregister，A 页面仍能在 grace 内
读取 A 的完整静态树；其 action locator 也能稳定定位 A，然后因 A 已非 current 返回 409。registered name 若被新 package
复用，也不能改变旧 revision URL 的解析结果。

registration 是 package-owned control fact：package 删除时 FK cascade；inactive/updating 时 current URL 不提供服务；
新 snapshot 的 `prepare` 未调用 register/unregister 时保留原 registration，LLM 删除或移动前端时必须显式更新。若 current
accepted snapshot 中 `static_root` 缺失、不是目录或越过 snapshot 边界，服务 fail closed，不回退到旧 current revision。

为避免 package 更新时 `index.html`、JS/CSS 和 action 混用两个 revision，非 revision URL 只做 current resolution：

```text
/frontend/{name}/{path...}
→ 307 到 /frontend/{name}/_rev/{package_revision}/{path...}

/frontend/{name}/_rev/{package_revision}/{path...}
→ 只从该 immutable materialized browser release 读取静态文件
```

`package_revision` 是平台按上文 source identity 推导并验证的 URL-safe immutable release token，不是 package/浏览器可自报
的可信 identity。普通 A→B 更新为已发出的 A 页面保留 immutable manifest + mutable retention row 的有界 grace
window；grace 到期后在短 transaction 中删除 retention 和 manifest/tombstone 的在线可达性，使请求返回 410，不在线
`rmtree` immutable browser tree。**显式 package 删除是撤销
操作**：在删除事务中立即删除 current registration，并由 FK cascade 删除其 release manifests；旧 static/action URL 从此
返回 410，物理 bytes 同样保留为不可达对象。和 Python source tree 一样，browser tree 只允许在所有 app/worker 节点停止并
取得离线全局 barrier 后运维 GC。因此 manifest 不需要脱离 package FK，也不会在 package 已删除后假装仍可执行 action。action URL 同样携带
revision，但只允许 current revision 执行；普通更新留下的旧页面提交 action 时返回 409
`frontend_revision_changed` 并由页面 reload，不能静默改用新 code。

### 2. “浏览器可直接读取的静态目录”

`frontend/dist` 只是 React/Vite 常见的构建结果，不是强制目录。

React/Vite 源码：

```text
frontend/src/*.tsx
frontend/package.json
```

执行 `npm run build` 后通常产生：

```text
frontend/dist/index.html
frontend/dist/assets/*.js
frontend/dist/assets/*.css
```

浏览器只能直接运行构建后的 HTML/JS/CSS，不能直接运行 TSX。因此“服务预构建 frontend/dist”表示：

```text
LLM/authoring 阶段生成源码并完成构建
→ 构建产物进入 candidate tree 和人工审核
→ accepted package 发布时携带静态产物
→ HTTP 请求只读取静态文件，不在请求时 npm install/build
```

由于页面最终挂在带 revision 的 `/frontend/{name}/_rev/{revision}/` 下，绝不能把 bundle base 写成不带 revision 的
`/frontend/{name}/`：旧 A 页面否则会在 B 发布后请求 B 的 JS/CSS，破坏 revision 隔离。第一版冻结一个受限的发布协议：

- frontend build 使用保留占位符 `__SITE_AI_FRONTEND_BASE__/` 作为 Vite asset base，并让 history router 从同一注入值取得
  basename；也可以使用不产生外部路径的纯单文件 HTML；
- workflow 在修改 accepted ref/runtime pointer 前先把 package 置为 `updating` 并冻结 pending target；current static/action
  resolver 此时 fail closed。publication 只按 frozen activation envelope 的 expected-old CAS 前进，不能重新取 latest review；
- `activation_prepare` 从 reviewed commit/digest pin exact release，在一个 root transaction 内执行 `prepare` 并取得最终
  registration。然后按上文公式推导 revision token，把 registered static root 复制到独立 browser-release staging tree；
  只在声明为 UTF-8 text 的构建产物中把 exact 占位符替换为 `/frontend/{name}/_rev/{revision}/`，accepted Python source
  tree 始终不改；
- substitution 后验证无残留占位符，计算独立的 `materialized_digest`，fsync 并原子发布 browser tree；无 registration 时
  不建 tree。tree durable 后，root transaction 插入 identity 完整的 immutable manifest 或 no-frontend tombstone，对旧
  current revision upsert retention、删除新 target 的 retention，并与 `prepare` effects、registration 和 package/apex/job
  activation CAS 一起 COMMIT。这个 COMMIT 是新 frontend current 的 publication point；在它之前不会暴露混合
  source/registration/artifact；
- existing token 只允许全部 identity/digest exact readback；崩溃可留下不可达 browser tree，但 recovery 只在三方
  identity/digest 完全一致时复用。manifest/retention/activation transaction 未提交时 package 保留 updating，不能服务；
- candidate validation 拒绝 `/assets/...` 和不带 revision 的 `/frontend/{name}/...`，并检查需要外部资源的 build 使用
  exact placeholder；不做 exact substitution 之外的任意 HTML/JS 重写；
- SPA fallback 始终返回该 revision 已 materialize 的 `index.html`，因此任意深度内部路径仍加载同一 revision 的 assets。

模板和真实生成测试必须提供这一 build 配置。revision 是平台发布值，不要求 LLM 在 authoring 时猜测；发布后静态文件
服务只读 immutable materialized tree，请求期不运行构建或替换。

纯 HTML package 可以直接注册：

```python
ctx.frontend.register(name="simple", static_root="frontend")
```

### 3. 内部路径

- 文件存在时直接返回；
- SPA 可以对内部未知路径回退到 registered root 的 `index.html`；
- 第一版保留内部路径的首段 `_rev` 与 `_action`：前者属于 revision URL grammar，后者属于 action endpoint；candidate/
  materialization 遇到这两个顶层文件或目录就拒绝，不提供 escaping 或 precedence 猜测；
- 不为 `/abc`、`/settings` 等每个 path 建数据库行。

### 4. 前端 action

可选 `frontend.py`：

```python
def handle(ctx, request: FrontendActionRequest) -> FrontendActionResult:
    ...


@dataclass(frozen=True, slots=True)
class FrontendActionRequest:
    action: str
    payload: JsonValue


@dataclass(frozen=True, slots=True)
class FrontendActionResult:
    payload: JsonValue
    status_code: int = 200
```

浏览器只通过 `POST /frontend/{name}/_rev/{revision}/_action` 提交严格 JSON。Web 层从 path/release manifest 绑定 package
和 revision，不信任 payload 自报 identity；manifest/retention 已不存在或已过期返回 410，superseded 但仍在 grace 的
revision 返回 409，两者都不执行 package code。`action`、payload、编码后 JSON result 和错误文本都
有界。因为 `payload` 必填且 wire body 始终是 JSON，status 只允许 `200..203`、`206..299` 或 `400..599`；204/205、
1xx 和 3xx 都拒绝。response media type 固定为 `application/json`，安全/缓存头由 Web 层提供。`None`、bytes 或任意自由
形状的顶层返回都是 contract error。

Web 层的 manifest/retention 检查只是提前拒绝；它把 exact
`(package_id, package_revision, source_commit_oid, source_digest, registered_name, static_root, materialized_digest)` 放入
`frontend_action` envelope。worker 在调用 package code 前重复上节的 D1/S1/D2/S2 combined resolver；action 的 D1/D2 还
必须包含请求 manifest 的 exact identity 及 current-or-unexpired-retention reachability。成功的第二次 DB tuple
读取 D2 是 action currentness admission 的线性化点，随后的 S2 必须继续与 S1 和 manifest identity 相同，否则不执行并按
conflict 处理：在该点已经 stale 返回 409，retention/manifest 已失效返回 410，updating 或 identity 不自洽返回 503。

若请求 revision 在该线性化点仍 current，worker 就按 envelope/manifest pin exact source 并允许 action 完成；随后开始的
activation 不取消它，也不能把它切换到新 revision code。这里的“只允许 current revision”只约束 admission 点，不承诺
整个 action transaction 期间 revision 一直 current，也不持 package/revision lock 到 COMMIT。supervisor 为它启动一次性
trusted worker，worker 直接加载并调用，不经过 router。`frontend.py` 可以 import 任意 package 或内部实现；action context
默认绑定该 package，但不隐式绑定 apex，调用
typed periodic 等 apex-specific 便利接口时显式提供 apex。它同时拥有完整数据库、网络、文件、process 和队列权限。

Web 层只有在 worker 明确确认 root COMMIT 后才返回 package 的成功 result。第一版没有 frontend action 的通用 durable
readback key；worker 在发出 COMMIT 后断开时，平台返回稳定的 `503 action_outcome_indeterminate`，并禁止 HTTP middleware/
supervisor 自动重试。数据库或外部 effect 可能已经发生，调用方应刷新状态后自行决定。第一版不为所有 action 增加通用
operation history；确需幂等的业务 action 以后在该业务 API 中增加 idempotency key 和 durable result。

### 5. 当前接受的安全取舍

第一阶段可以和主控制台使用同一个 origin。这样 package 前端 JavaScript 可能携带当前控制台 Cookie、访问同源
localStorage 并调用现有 API。项目当前是单用户可信运维面，因此暂不实现 iframe、独立 origin 或 capability token
隔离，但必须在安全文档中明确这个权限范围。

同源不是认证。部署必须由可信网络或外部认证层保护；action POST 还要校验 `Origin`、限定 JSON Content-Type，并在使用
Cookie 认证时具备 CSRF token/等价防护。静态响应设置 Web 层 CSP、`nosniff`、referrer、form/frame/connect policy；
registered name 和 revision 只是 locator，不是权限凭证。

持久 Cookie/登录资料系统暂不实现；前端只是未来可承载这些管理功能的入口，不代表当前已经有宿主凭据系统。

## 十一、公共 SDK、源码可见性与 Trusted Runtime

### 1. 目标目录

公共实现采用独立顶层 Python package，为 package 提供稳定、易懂的默认 API。它是 ergonomics layer，不用于隐藏内部
`aichiver` 或限制权限：

```text
src/aichiver_site_package_sdk/
├── __init__.py
├── base.py
├── hooks.py
├── state.py
├── results.py
├── context_types.py
├── pipelines/
│   ├── process_url.py
│   ├── discovery.py
│   ├── archive.py
│   └── render.py
└── defaults/
    ├── fetch.py
    ├── discovery.py
    ├── archive.py
    └── render.py
```

永久 public facade 作为普通安装包放在：

```text
src/site_package_sdk/__init__.py
```

它不是临时 compatibility re-export：项目 packaging 必须同时安装 `site_package_sdk` 与内部实现
`aichiver_site_package_sdk`，因此 clean worker interpreter 可直接按标准 import machinery 执行
`import site_package_sdk`，不修改 `sys.path`、不注册 import hook，也不依赖 `scripts/site_packages/sdk.py` 的文件名猜 alias。

示例：

```python
from aichiver_site_package_sdk import (
    ArchiveReadResult,
    CaptureRef,
    DefaultSiteScript,
    FetchedResponse,
    FetchRequest,
    FrontendActionRequest,
    FrontendActionResult,
    ProcessUrlRequest,
    ProcessUrlResult,
    RenderContext,
    RenderResult,
    UrlCandidate,
    UrlProcessState,
    UrlScoreConflict,
    UrlScoreState,
    UrlStateAccessError,
    default_process_hooks,
)

__all__ = [
    "ArchiveReadResult",
    "CaptureRef",
    "DefaultSiteScript",
    "FetchedResponse",
    "FetchRequest",
    "FrontendActionRequest",
    "FrontendActionResult",
    "ProcessUrlRequest",
    "ProcessUrlResult",
    "RenderContext",
    "RenderResult",
    "UrlCandidate",
    "UrlProcessState",
    "UrlScoreConflict",
    "UrlScoreState",
    "UrlStateAccessError",
    "default_process_hooks",
]
```

Package 使用：

```python
from site_package_sdk import (
    ArchiveReadResult,
    CaptureRef,
    DefaultSiteScript,
    FetchRequest,
    ProcessUrlRequest,
    ProcessUrlResult,
    RenderResult,
    UrlScoreConflict,
    UrlStateAccessError,
)
```

### 2. Runtime 可见性与模块加载

trusted worker 使用应用的普通 Python environment，不进入 mount/PID/network/user namespace，也不使用 `python -I`、seccomp、
cgroup security policy、独立 UID/GID、只读 SDK mount、import allowlist 或 direct-egress proxy。`site_package_sdk` 作为正常
安装的永久 facade 可 import；`aichiver_site_package_sdk`、内部 `aichiver`、标准库和已安装第三方库同样可 import。

worker 的服务账号可以读取 source repository 中的全部 package 源码，包括 Package 0、所有 accepted revisions、candidate/
validation trees、模板和共享 SDK，而不只看到当前 source package。标准 resolver 必须按 operation 分流：live
`process_url`、`render`、`periodic` 及首次解析的 cross-apex target 通过 current live resolver（Package 0 deployment
snapshot 或其他 package 的 `PackageReleaseStore.current(package_id)`）选择并
operation-local pin；`validation` 从 envelope 加载 sealed `(candidate_id, tree_digest)`；`activation_prepare` 从 frozen
`(package_id, expected_commit, reviewed_digest)` 加载 reviewed release；`frontend_action` 从 Web 已验证的 exact revision
manifest/source identity 加载。validation/activation 两种 lifecycle resolver 绝不退化为 `current()`：candidate 尚未 accepted，而 activation
恢复时 pointer 可能位于 predecessor 或 target。package 代码仍可自行读取或 import 其他 revision，平台不阻止。

为了让正常动态加载可预测，registry 为每个 package/revision 建立唯一 namespace：

```text
aichiver_dynamic_packages.p{package_id}.r{revision_digest}
aichiver_dynamic_candidates.c{candidate_id}.r{tree_digest}
```

package 内相对 import 在对应 namespace 中解析；同一 pinned snapshot 可在一个 operation worker 内缓存，operation 结束后
缓存随进程消失。不同 package 即使都有 `router.py`、`utils.py` 或同名 globals 也不能发生 `sys.modules` 碰撞。并发
activation 不在旧 namespace 上 reload：已经 pin 某 package 的 operation 继续使用旧 snapshot；尚未首次解析该 package 的
target 可以在 activation 完成后看到新 snapshot；`frontend_action` 按 path manifest pin exact source，并只在 admission 点
判断 currentness。缓存只影响标准 runner 的 dispatch；fully trusted package 可以使用任何其他 Python 加载方式。

accepted source/release tree 可以继续由普通发布流程保持 immutable/read-only，以防 accidental corruption 和便于 digest
审计，但这不是安全边界：同一服务账号能读取其他源码、写普通宿主路径、直接修改数据库/存储，也可以把代码复制到可写
位置后执行。candidate 的 import、`prepare` 和 `trial` 与 accepted runtime 使用同一服务权限，不存在“先在低权限 sandbox
试运行”的阶段。

### 3. 完整信任的后果

接受或试运行一个 package，等同于允许它以应用服务账号执行任意代码。它可以读取环境变量/DSN/普通宿主文件和所有
package source，访问公网及本机服务，直接读写完整数据库和 archive storage，修改 durable frontier facts，发送
`NOTIFY`，创建线程/subprocess/额外连接、影响同服务账号进程，并绕过 SDK、route admission、transaction、scheduler 和
result 类型约定。

worker process 边界只提供普通故障回收：对合作代码，supervisor 可以观察退出、终止已知 process tree，并按 URL
processing/sweep、plan schedule token 或 workflow/release 等 operation-specific facts 决定重派、终止或返回 indeterminate。
它不能撤销外部网络效果、独立提交、文件改动、泄露数据或逃离已知
process tree 的进程；同账号 package 也可能影响 supervisor/其他 worker，因此这不是对抗性故障隔离。本文不再使用
“sandbox escape”“capability 越权”或“不可伪造 provenance”作为可测试安全属性。任何不受信代码都不能进入 candidate
import/validation，更不能被 accepted。

这也意味着现有“LLM 先生成 candidate → runtime import/prepare/trial → 人工 review”的顺序中，人工 review 不是执行前
安全门：candidate validation 发生时 LLM 产物已经拥有服务权限。本文按用户选择接受该风险，把 LLM/candidate 同样视为
受信代码。将来若要运行不受信生成结果，只能引入独立机器/账号/数据库或重新建立真正隔离环境，不能靠本设计的 worker
process/context 假装隔离。

归档 HTML 的独立 render origin、iframe sandbox、CSP、CSRF 和静态路径校验仍然保留，因为它们保护浏览器/Web 请求边界；
它们不构成 Python runtime sandbox，也不减少 package 在服务端的权限。

### 4. 当前接受的 SDK 版本取舍

共享 SDK 不进入每个 package tree digest。应用/SDK/Package 0 部署使用第七章的集群级 stop-new + drain/terminate barrier，
再原子切换整套 deployment identity 并恢复 dispatch；因此已开始的 operation 不会在中途热 reload，部署完成后的新 worker
统一 import 新 SDK 并 pin 同一 Package 0 deployment snapshot。继承默认行为的旧 package 会静默获得新 SDK 实现，这是已
明确接受的产品取舍。本轮不增加 package-level SDK pin、多版本并存、旧 SDK 保留或 renderer provenance 机制。

## 十二、模板和 LLM 生成

模板是仓库中的真实代码骨架，不只是 prompt 文本：

```text
scripts/site_packages/_templates/
├── minimal/
├── standard/
└── full/
```

### 1. Minimal

```text
router.py
lifecycle.py
site.py
```

### 2. Standard

```text
router.py
lifecycle.py
default_site.py
no_fetch_site.py
```

### 3. Full

```text
router.py
lifecycle.py
handlers/
periodic.py
jobs/
frontend.py
frontend/
```

模板只是起点。LLM 可以删除、重命名普通文件，增加任意新文件或完全重写实现。只有 `router.py` 和
`lifecycle.py` 是 package 必需文件。

Prompt、generation guide 和 clean-room reference 必须解释：

- 五类特殊文件的作用；
- router 只按 URL 路由；
- periodic/frontend 不经过 router；
- 执行对象的三个公开接口；
- `CaptureRef`、`ProcessUrlResult` 和 `RenderResult` 的显式返回契约；
- `process_url` 默认 hooks；
- URL discovery 在来源 hook 内完成，目标 apex/package admission 与 insertion 由当前 worker 内的 `ctx.urls` 直接完成；
- 所有 package 源码、内部模块、数据库、网络、archive、process 和 durable frontier 对 trusted package 可见，SDK 不是
  sandbox 或强制边界；
- SDK 可选，不强制继承；
- LLM 可以自由增加其他文件；
- package 前端需要包含浏览器可直接读取的静态产物；
- 不要为了模板生成无用功能。

## 十三、Replay、Package Render 与 Provenance

### 1. Platform replay

现有 replay 从显式 archive capture 读取保存的 response 表示，离线重现而不再次访问源站。该表示可能先被 package
postprocess，再经过 `normalize_http_body_identity()`；multipart delimiter 和 Content-Type boundary identity 会被规范化，
因此只能称为 **archive-normalized representation 的 exact bytes**，不能称为源站或 postprocess 对象的 raw exact wire
bytes。向 HTTP/render 暴露时必须用 `render_http_content_type()` 物化与这些 bytes 匹配的 boundary。现有公开路径类似：

```text
/render/{timestamp}/{original_url}
```

它是平台固定功能，不经过 package `render`。

### 2. Package render

本文新增的 package render 是站点脚本自定义视图：

```python
handler.render(render_ctx, url, capture_ref)
```

标准实现通过 API-level read-only context 读取 capture、提取结构化数据、生成阅读视图或读取业务表，并返回显式
`RenderResult`。默认 render 不联网、不产生 durable effect；fully trusted package 仍可绕过 context 直接联网、写 DB
或产生其他效果，因此这里的“只读”是约定而非强制权限。

### 3. Renderer provenance

Renderer provenance 指记录“某次 render 使用了哪个 package 代码版本”。本文明确暂缓：

- render 永远使用 URL 当前 active package；
- 不把 capture 绑定旧 package revision；
- 不保证同一 capture 的 package render 长期逐字节一致；
- platform replay 继续独立回放显式保存的 response 表示；
- 动态黑名单不自动阻止查看历史 platform replay。

## 十四、目标目录层级

本轮是 fresh clean-slate 重构，新模块创建时直接放入最终层级；不先在旧扁平目录增加实现、再做第二次搬迁：

```text
src/aichiver/site_ai/
├── runtime/
│   ├── worker.py
│   ├── composition.py
│   ├── dispatch.py
│   ├── package_registry.py
│   ├── operations.py
│   ├── direct_context.py
│   ├── settlement.py
│   ├── recovery.py
│   └── validation.py
├── extensions/
│   ├── frontier.py
│   ├── periodic.py
│   ├── frontend.py
│   └── blacklist.py
├── authoring/
│   ├── prompts.py
│   ├── generation.py
│   ├── guide.py
│   ├── reference.py
│   └── templates.py
├── workflow/
│   ├── runner.py
│   ├── store.py
│   ├── review.py
│   └── delete.py
└── source/
    ├── repository.py
    ├── releases.py
    └── candidates.py
```

公共 package SDK 单独位于：

```text
src/aichiver_site_package_sdk/
src/site_package_sdk/                 # 永久 public facade
```

旧模块、旧 import 和旧测试在对应新模块接入时直接删除或改写，不增加临时 re-export、双入口或 compatibility adapter。
机械移动仍应与语义修改保持可审查的提交边界，但目标版本只存在一套最终入口。

## 十五、详尽执行方案

本项目未投产，以下阶段是实现依赖顺序，不是线上兼容迁移。阶段 0-7 的核心代码面已经落地；`[x]` 只表示当前源码、
文档或自动化测试能够证明该条目，不代表阶段 8 的生产证据已经取得。一个条目的剩余验收若依赖集群部署、目标
PostgreSQL 角色权限、真实 build/LLM 或未完成目录归并，就继续保留 `[ ]`；不建设 v1/v2 双栈。

### 阶段 0：先同步 ADR/Requirements，并冻结最终契约

先冻结 `ProcessUrlRequest/Result`、`UrlCandidate`、`UrlScoreState`/typed errors、直接 `FetchedResponse`、`CaptureRef`、
`ArchiveReadResult`、`RenderResult`、`FrontendActionRequest/Result`、各 context 便利接口和 operation envelope。建立唯一
operation matrix：

| operation | trusted worker dispatch | 标准 transaction outcome |
| --- | --- | --- |
| `activation_prepare` | frozen reviewed release 的 `lifecycle.prepare` | prepare effects、frontend settlement 与 package/apex/job activation CAS 同一 COMMIT |
| `validation` | `lifecycle.prepare → lifecycle.trial` | 同一 worker/root transaction，最终 ROLLBACK |
| `process_url` | `route(url).process_url` | completed/skipped：effects + processing CAS COMMIT；deferred：ROLLBACK；异常：ROLLBACK 后独立 failure CAS |
| `render` | `route(url).render` | 标准 `RenderContext`；默认 read-only/rollback-only |
| `periodic` | `periodic.TASKS[name]` | 正常时 effects + schedule/token CAS COMMIT；异常时 root ROLLBACK 后独立 failure CAS |
| `frontend_action` | `frontend.handle` | action context；effects COMMIT；ACK unknown 返回 indeterminate 且不自动重试 |

跨 apex admission 不是 operation：它是 `process_url`/periodic/action 可调用的进程内 `ctx.urls.submit_many`，在调用者根
transaction 中直接加载 target package、执行 `route + can_admit_url` 并写 URL/frontier。

- [x] 先更新 requirements、architecture/runtime、storage 和相关 ADR，使纯 ID sweep、operation-specific recovery、
  disposable worker、direct DSN/network 与 fully trusted 风险成为唯一书面合同；
- [x] 冻结当前 `ProcessUrlResult` 三态、processing / committed-standard-fetch-observation / capture 分离、typed `FetchRequest`、immutable state identity、
  archive-normalized bytes、HTTP-ready Content-Type 和 render graph pre-validation；
- [ ] WP-06 获批后冻结 dormant `FeatureVector`、可选 `page_reward` 和 private inserted-feature worker result contract；
  WP-07 另行获批后才生成/传输/消费 X/Y，并恢复新的 bounded probabilistic fast-feedback lane；这些都不是当前三态实现的
  已完成项；
- [x] 冻结每种 operation 的 COMMIT/rollback/unknown 矩阵；明确不建 `operation_runs`、per-URL/per-plan lease、frontier
  generation 或 current accepted revision row；
- [x] 列出最终必须删除的 `router.run`、`invoke_router`、`RouterExecutor`、旧 plan-router evidence、旧顶层 helper/alias、
  sandbox/broker/receipt/target child、历史半成品 fast lane 和对应配置/测试；开发中可以分提交替换，目标版本不能双栈；
- [x] 文件影响表覆盖 frontier、validation、Package 0、plan scheduler、render API、frontend、authoring 和 schema readiness；
- [x] 冻结 apex 换绑、package inactive/update/delete 时 periodic/frontend registration 的状态转换；
- [x] 明确静态 frontend 文件服务不执行 package Python，只有 action 进入 executor；
- [x] 明确共享 SDK 不 pin；旧 package 默认行为允许随共享 SDK 静默改变；
- [ ] 应用/SDK/Package 0 deploy 以集群级 stop-new + drain/terminate barrier 原子换代，Package 0 从 immutable deployment
  snapshot 加载，并在目标集群证明不会两套 Package 0/SDK mixed-tree rolling 混跑。

完成门：类型、worker 数据流、result codec、事务结算和 recovery 规则不存在“实现时再猜”的空项；文档不再把 context
shape、普通 timeout 或 accepted tree ownership 描述成安全权限。

### 阶段 1：先建立 Fresh Schema、权威 facts 与 recovery primitives

- [x] fresh schema/ORM/readiness 一次加入 package-owned `crawl_plans`、`url_blacklist_rules`、processing / committed standard
  fetch observation 分离字段、无歧义的 `last_complete_get_capture_id`、
  `get_url_states.score_version INTEGER NOT NULL DEFAULT 0`、
  `crawl_plans.schedule_version DEFAULT 0`/`last_settlement_token DEFAULT NULL`、current frontend registration、immutable frontend manifest/tombstone 与独立 mutable
  `FrontendReleaseRetention(package_revision, superseded_until)`；
- [x] 保留 `sweep_state.cursor/sweep_started_at`，删除历史半成品 process-local fast-lane 行为、配置和通知路径；当前
  baseline 不增加 frontier generation、lease、operation marker、budget state 或 `operation_runs`。WP-07 若获批，只恢复
  与 durable cursor/fixed tail 分离的 bounded probabilistic fast-feedback lane；
- [x] `crawl_plans` 采用 `(package_id, apex_id-or-NULL, task_name)` identity，并以 PostgreSQL `UNIQUE NULLS NOT DISTINCT`
  让 package-wide 的 NULL 正确参与唯一性；apex 只是 owner package 可选的 execution context，apex rebind 不改变 owner 或
  自动删除 plan；
- [x] 复用 `PackageReleaseStore.current()` pointer 双读、accepted Git ref/digest 校验和 immutable release tree；不增加 current
  revision DB row；同时建立 sealed candidate、frozen activation 与 manifest-addressed action resolver，不把 lifecycle/action
  退化为 current resolver；
- [x] frozen activation envelope 固定 job/package/expected commit/reviewed digest/expected predecessor；建立 workflow/ref/pointer/
  exact release readback matrix，覆盖 pre-commit 重派、pointer roll-forward、DONE 只清理和分叉/不可读 fail closed；
- [x] 建立 URL processing + nullable suppression baseline CAS、failure control settlement、sweep singleton CAS、periodic
  schedule/token CAS 和各自 COMMIT readback helper；nullable baseline 用 `IS NOT DISTINCT FROM`，terminal rowcount 为 0 时
  整个标准根事务 rollback，不建立通用 recovery 表；
- [x] 保留 archive backend 的“正文先写并 fsync，metadata 后 COMMIT，rollback 可留无引用尾部”耐久协议；
- [x] URL settlement 使用 `max(ProjectSecond(clock_timestamp()), selected_sweep_started_at)`；rollover 与 `cursor=0` 在同一
  transaction 使用 `max(ProjectSecond(clock_timestamp()), checked_add(old_sweep_started_at, 1 second))`，checked overflow
  保持 singleton 原值并 fail closed；其他时间事实同样不使用 worker wall clock 或 SQL timestamp column；
- [x] accepted Python source、materialized browser tree，以及历史 Package 0 source/browser deployment snapshot 都不在线物理
  GC；显式删除只撤销 pointer/DB reachability，bytes 只在全部节点停止并取得离线全局 barrier 后清理。

完成门：fresh DB 可直接 bootstrap；schema 中不存在被放弃的 generation/lease/operation/revision-row 设计；URL 和 periodic
的 commit/rollback/unknown 可仅凭各自权威行得到唯一的重派/终止/等待结论。

### 阶段 2：建立公共 SDK、Direct Context 与 Disposable Worker

- [x] 在最终目录建立 `TrustedPackageWorker` launcher、operation dispatcher、direct session factory 和 operation-specific
  settlement；每个进程严格一个 operation，control pipe 只传 envelope/最终 result；
- [x] 建立 operation-local `PackageRegistry`，为 accepted `(package_id, revision_digest)` 和 candidate
  `(candidate_id, tree_digest)` 使用不同 namespace；验证 pointer 并发变化只会得到旧/新完整 snapshot 或显式 conflict；
- [x] worker 能读取 Package 0、全部 accepted/candidate trees、共享 SDK 和内部 `aichiver`；live current、sealed
  candidate、frozen reviewed activation 和 manifest-addressed action 四路 resolver 各自校验并 pin exact snapshot；
- [x] `activation_prepare` 独立调用 `prepare`，其标准 effects 与 activation CAS 同一 COMMIT；validation 在一个 worker/root
  transaction 内依次调用 `prepare → trial` 并确认 rollback 后才返回，丢失 result 时按同一 candidate digest 从 `prepare`
  整段重跑，不从 `trial` 续跑；两者的 HTTP、文件、subprocess 和额外连接 effects 都不会被 rollback；
- [x] 建立公共 SDK、正常安装的永久 `src/site_package_sdk/__init__.py` facade 和显式类型；clean interpreter 不靠
  `sys.path` 修改/import hook 就能 import，`ProcessUrlResult` constructors/`__post_init__` 做运行时校验，hook state 不离开
  worker；删除含混的 `scripts/site_packages/sdk.py` bridge；
- [x] `ctx.db` 是 root transaction-bound direct session；`ctx.http/browser/archive/urls/periodic/frontend` 是进程内 adapter，
  不通过 host RPC，package 也可以直接使用底层库/连接；标准 `frontend.register/unregister` 只暴露在 lifecycle prepare
  context，process/periodic/render/frontend-action context 不暴露该 registration helper；
- [x] `UrlScoreState`/`update_scores` 实现 exact `score_version` CAS 与 checked increment；版本等于 `2^31-1` 时零 mutation、
  不回绕，并抛 non-retryable `UrlStateAccessError`；
- [x] 删除 package runtime 的 sandbox process protocol、helper/broker RPC、isolated mount、`python -I`、独立 UID/GID、namespace/seccomp/
  cgroup、direct-egress proxy 和内部 import block；worker 直接取得应用 DSN、网络、archive、环境、文件和 subprocess 权限；
- [x] worker/package 直接使用应用服务 session，不创建 package 专用低权限 role，并删除 authored-SQL allowlist 和“只允许
  typed helper 写平台表”的假设；
- [ ] 在目标 PostgreSQL 验证该应用角色对所需 schema/table/sequence/function 的完整 DML/DDL/ownership 权限；
- [x] final result 在 worker reap 前保持 provisional；runner 受控 `os._exit`，supervisor 在 cleanup deadline 后 kill/reap 已知
  process group，只有随后才返回 result/释放 slot；fixture 覆盖 `atexit`、non-daemon thread、半帧和无法退出，另明确
  detached process/外部 effects 不会被该边界回收；
- [x] Package 0 从 source-digest-addressed operation-local deployment snapshot 加载，不在 operation 中途混读 live tree；
- [ ] 应用/SDK/Package 0 deploy 统一 drain，历史 Package 0 source/browser snapshot 只离线 GC，并在目标集群证明不会 mixed-tree；
- [x] activation 不 drain 已 pin predecessor 的 worker；updating 阻止新 process/render/periodic source dispatch、尚未 pin 的
  cross-apex target 与 current static/action admission；
- [ ] `prepare` DDL/data mutation 与 predecessor 在途代码 online-compatible；破坏性 migration 只走离线全局 barrier，并由
  目标部署并发验证和审核证明。

状态说明：direct application session、Package 0 的 operation-local immutable snapshot 和 updating admission 已有实现与
聚焦测试；数据库角色的实际 ownership/DDL 权限、集群级 SDK/Package 0 换代、在途 predecessor 与 migration 的部署证明
仍未勾选。

完成门：六种 operation 都能通过同一 launcher 启动独立进程；package 可直接访问全部源码、内部 import、DB、网络、archive
和 process；代码中不存在仍被 runtime 调用的 sandbox/broker 路径，也不存在常驻 interpreter 跨 operation cache。

### 阶段 3：完成默认 Pipeline、跨 Apex Discovery 与 Package 0

- [x] 实现独立且每实例复制的 default hooks：build request、fetch、postprocess、decode/parse、discovery、archive、learning；
- [x] hook 返回 exact `UrlProcessState`，或以 `ProcessUrlResult.skipped/deferred` 显式短路；`completed`、`None` 和其他对象
  在 hook 层非法，只有父类在 hook chain 正常耗尽后返回 `ProcessUrlResult.completed()`；
- [x] discovery 以 response `final_url` 和有效 `<base>` 解析链接；来源上下文评分由 package hook 在 submit 前显式决定；
- [x] `ctx.urls.submit_many` 批量解析目标 apex，现有 apex 解析 current active package，未知 apex 使用 Package 0；
- [x] 每个 target package 都由当前 worker 的 PackageRegistry 在 revision-specific namespace 中加载，直接执行 route +
  `can_admit_url`，只提交明确 `True`；source==target 与 source!=target 走相同函数，不创建 operation/child/lease；
- [x] `submit_many` 按稳定 canonical 顺序只读查找 target apex/binding；未知 apex 先以 `apex_domain_id=None` 和 Package 0
  完成 admission，只有明确 `True` 后才用 `INSERT ... ON CONFLICT` 创建/重读唯一 apex row，`False` 不留 provisional row；
  已读取的 custom binding 再由 `PackageReleaseStore.current()` 双读并在 operation 内 pin immutable snapshot；Package 0 则
  pin immutable deployment snapshot。不建 current revision
  DB row，不取得 canonical-apex/package-revision 协调锁，也不持锁到 root COMMIT；并发创建/rebind 后本次保留读取时 decision，
  后续读取才使用新 binding；
- [x] target route/admission 异常使调用者 root transaction 按明确 policy 回滚/失败，不把不确定结果静默当作 reject；
- [x] archive hook 保存 postprocess 后 `state.response`；custom Cloudflare/challenge 升级 hook 可用 `replace_response` 选择新
  response，正文修复使用 `with_content`；
- [x] 默认 fetch hook 只为 selected frontier URL 的 canonical GET 在调用者 root transaction 暂存 standard fetch
  observation；POST/其他 URL、直接联网不记录，且只有根事务 COMMIT 才持久化，fetch 后 `deferred`、后续异常、取消或
  rollback 不留本次 observation；
- [x] Package 0 提供 default/no-fetch 对象和 exact/host/path_prefix/glob 持久规则；
- [x] blacklist 只承诺 Package 0 对直接输入 URL 的 route/admission 行为，不宣称 redirect/subresource 的网络层阻断。

完成门：一个来源页面可在同一 worker 中发现另一个 apex，由另一个 active package 决定准入并直接写入 durable frontier；
Package 0 默认允许持续递归扩散。测试同时证明 standard helper 遵守 route/admission，也明确 direct SQL 能在信任模型下绕过。

### 阶段 4：接入 Frontier 与 Package Render

- [x] coordinator envelope 只携带选中的 URL ID、selected `sweep_started_at`、旧
  `last_processing_attempted_at`/`suppression_reason` nullable baseline 和 trace identity；worker 重读 URL/apex/package rows，
  pin source snapshot，构造 `ProcessUrlRequest` 并调用 `operation=process_url`；
- [x] 当前 baseline 只实现 `get_urls.id ASC` durable lane；`score/topic_score/uncertainty` 不参与该 lane 中已入表 URL 的
  排序、阈值或相对次序。WP-07 的可选 fast-feedback lane 尚未实现；
- [x] `frontier-loop`、`periodic-run` 和 `run-topic` 的单 active coordinator 共用唯一 session advisory leadership lock；API
  runtime 不取得 leadership，也不暴露手动 run-next；durable state 只有
  `sweep_state.cursor/sweep_started_at` 与 processing/suppression facts，fixed tail、FIFO queue、in-flight、defer-not-before
  和连续安全前缀都留在内存；不建 generation、lane/budget、per-URL lease、operation ID 或 terminal marker；
- [x] `completed` 写 processing attempted/success；`skipped` 写 attempted、清本次 error/连续失败但不写 success，跨 sweep
  持续跳过时同事务写 suppression；`deferred` rollback 且不写 processing fact；异常在 root rollback 后按旧 baseline 用独立
  短事务 CAS 写 failure；completed/skipped/failure 同一 settlement 的时间都复用
  `max(ProjectSecond(clock_timestamp()), selected_sweep_started_at)`；
- [x] package 标准 DB effects、completed/skipped processing baseline CAS 与可选 suppression 在同一 root transaction 提交；
  nullable baseline 用 `IS NOT DISTINCT FROM`，CAS rowcount 为 0 则 rollback，不写通用 operation terminal fact；
- [x] rollover 原子执行 `cursor=0` 与 checked monotonic start CAS；数据库时钟回拨仍取 old start + 1，`ProjectSecond`
  overflow 时两字段保持旧值并停止新 sweep；
- [x] main flow 不读取 hook state、capture、discovery、ML score 或 report；
- [x] API 输入使用 URL + `CaptureRef`，按 exact kind+ID+requested URL 验证 binding；
- [x] render 只接受显式 `RenderResult`，使用当前 active package；标准 `RenderContext`/transaction 是 API-level
  read-only/rollback-only convention，不宣称阻止 package 另开连接或联网；
- [x] default render 逐字节读取 archive-normalized body，使用物化后的非空 HTTP-ready Content-Type 并固定返回 200；capture
  status/final URL 只由 platform replay 解释；
- [x] platform replay 保留独立路径，回放显式保存的 response 表示，不回源；
- [x] process COMMIT acknowledgment unknown 时重读 processing/suppression：attempted 达到 selected sweep start 才算本轮
  结算，非空 suppression 算本轮排除；未变或只变成更早 sweep 的 eligible baseline 时刷新 baseline 重派，数据库不可读
  则阻塞该 cursor 前缀继续查询；不从 exit code、operation ID、terminal row 或 lease 臆测 outcome；
- [x] rollover 前确认本 coordinator 已知的 cancelled/losing worker 已退出或连接关闭；更早 sweep 的迟到 worker 不能被当前
  sweep readback 错认成 settlement。

完成门：Package 0 的普通 URL 完成 fetch → postprocess → cross-apex admission → submit → archive → replay/render 全链路。

### 阶段 5：接入 Package-owned Periodic Task

- [x] `periodic.py:TASKS` 按稳定 name 解析，不经过 router；
- [x] 实现 register/update/unregister/enable/disable；typed helper 从当前 operation 填 package ID，apex 显式可选且不要求
  当前绑定 owner package；
- [x] package-wide task 可通过 `ctx.for_apex` 取得便利 identity view，也可以直接使用底层 DB/network/archive；
- [x] periodic invocation 可修改当前或其他 plan；当前 plan 的 delete/disable/update 按第九章 final-row semantics 结算；
- [x] 持有 frontier/periodic 共用 coordinator leadership 的单 coordinator 按 due plan ID 选择并登记进程内 reservation；
  worker 重读 selection baseline、pin package snapshot，
  以 `schedule_version` CAS 和随机 `last_settlement_token` 提交/读回结算；不建 per-plan durable lease；
- [x] task effects 与成功排期结算同事务；外部 effect 明确为 at-least-once/retry-safe，而非 exactly-once；
- [x] task 异常先 rollback root transaction，再以 selection `schedule_version` 在独立短 transaction 写 failure、下一排期、
  version+1 和 token；staged mutations 不重放，ACK unknown 仍按 token/version/row read back；
- [x] package 删除、apex 删除、apex 换绑、disable/unregister、activation rollback 和 package inactive 的 lifecycle 闭合；
  delete COMMIT 只停止新 admission/cascade owner rows，已 pin operation 可结束，periodic/activation terminal CAS 不得复活
  已删除 owner；
- [x] 删除固定 16 项、自动执行全部 task、必须联网和恰好一次成功请求等旧验证。

完成门：同一 package 的 package-wide 与多个 apex-specific task 可共存，LLM 可选择是否指定 apex，调度器不从 apex
反推 owner。

### 阶段 6：接入 Package Frontend 与 Action

- [x] current registration 绑定 package/name/static root；accepted source identity + frozen registration identity 通过长度前缀
  SHA-256 唯一映射到 immutable manifest/no-frontend tombstone，`materialized_digest` 独立且不参与 token；
- [x] `FrontendReleaseRetention(package_revision, superseded_until)` 独立可变；current 无 retention row，supersede upsert
  predecessor、重新激活同 token 删除 target retention，package delete cascade 两表；
- [x] current URL 用 DB registration/package state + release pointer 双采样 combined resolver，重定向到 revision-addressed static
  URL；superseded static release 仅在未过期 retention 内可读，stale action 返回 409，失效 locator 返回 410；
- [x] 静态服务防 path traversal/symlink 逃逸，处理 SPA fallback、index/cache 与 hash asset 缓存；
- [ ] 用真实 React/Vite build 证明 `__SITE_AI_FRONTEND_BASE__/` 产出 browser-ready artifact；
- [x] activation 依序冻结 reviewed source/final registration、推导 token、exact substitution、fsync/原子发布 browser tree，
  再把 immutable manifest、predecessor/target retention 与 activation CAS 同一 transaction COMMIT；existing token 只接受
  exact identity/digest readback；
- [x] candidate validation 拒绝 unrevisioned absolute asset/base；materialized release 拒绝残留 placeholder；action 拒绝
  非法 JSON-body status；candidate/materialization 同时拒绝顶层 `_rev`/`_action` 保留路径，不做 escaping；
- [ ] browser-ready build artifact 真实进入 candidate diff/人工审核/accepted release；
- [x] 请求期只读取 accepted immutable browser release，不运行 npm install/build；
- [x] action 通过统一 trusted worker `frontend_action` operation 和标准 root transaction，不经过 router；
- [x] action 只接受严格 JSON `FrontendActionRequest/Result`；Web 层从 path/manifest 绑定 revision、限制 status/body 并提供
  HTTP response headers；worker 在 package code 前重复 combined resolver，以第二次 DB tuple read 作为 currentness admission
  线性化点并 pin manifest exact source；之后的 activation 不取消已开始 action，worker/action 内仍拥有完整服务权限；
- [x] registration 删除、package 删除/失活/更新和同名冲突有确定 lifecycle；delete 前已通过 currentness admission 的 action
  可按 pinned source 完成，delete 后的新请求 410；
- [x] accepted source/browser bytes 均不在线 `rmtree`；grace expiry/显式删除只撤销 DB reachability，物理清理必须离线全局
  barrier；
- [x] 同源控制台权限取舍、部署认证前提、CSP/connect/form/frame policy 写入安全文档。

状态说明：revision token、placeholder materialization、manifest/retention/currentness、静态路由和 action runtime 已由源码与
contract tests 覆盖；真实 React/Vite browser-ready artifact 的 authoring/review/activation 链路留在阶段 8。

完成门：静态页面使用 revision-addressed snapshot；action 只在其 revision 仍为 current 时执行，否则明确要求 reload；
action 可通过 typed helper 动态控制 periodic task。

### 阶段 7：同步 Authoring、模板、目录与文档

- [x] minimal/standard/full 模板只使用最终 SDK、route、result、CaptureRef、periodic 和 frontend 契约；
- [x] prompt、generation guide、clean-room reference、tool catalog 和 validation 删除所有旧 run/plan evidence 说明；
- [x] 清楚解释来源/目标 apex/package、同 worker cross-apex admission、postprocessed capture 与 API-level render
  read-only convention；
- [ ] LLM 可以继承、替换单个 hook、完全自写 handler 或增加任意普通文件；
- [ ] LLM 自己决定 task 数量、可选 apex、frontend 和业务合理性；平台只做普通 contract/shape 测试，不把它描述成对
  trusted code 的安全验证；
- [x] 新实现直接进入第十四章最终目录，旧模块和 import 直接删除；
- [x] 同步 requirements、architecture、script runtime/authoring、security、repository structure、G1/G2 和存储文档。

状态说明：模板、prompt、reference 和 authoring contract 已同步，runtime/extensions/authoring/workflow/source 已进入
第十四章目标层级，旧物理模块和 import 已删除；“LLM 可以/会选择”的能力仍需 Real Flow 证明。

完成门：仓库搜索不到旧固定入口、helper alias、apex-owned plan、host capability broker、runtime sandbox 或裸 capture ID
render 契约。

### 阶段 8：全量证明

#### Unit / Contract

以下 X/Y、private worker result 和 fast-feedback 项只在选择实施 WP-06/WP-07 时成为完成门；未选择该可选分支时，完成门是
证明当前三态公开结果和 pure-ID durable baseline 未被提前接线。

- [ ] 每个 handler 的 `HookChain` 独立，稳定 ID 的增删/替换、首次执行冻结、state replacement identity 校验及非法
  hook/process/render 返回均有覆盖；
- [ ] `ProcessUrlResult` 三态与可选 `page_reward` 字段组合严格校验：`None` 不是成功，completed/skipped 按规定结算，
  deferred rollback、零 processing mutation 且只产生可丢失的进程内 not-before；
- [ ] standard fetch observation 在根事务 completed/skipped COMMIT 时随事务持久化；fetch 后 deferred、后续 hook 异常、
  cancellation/rollback 保持旧 observation，direct http/browser/custom client 不自动记录，API/CLI/UI 使用 committed-
  observation 标签而非 transport-audit 文案；
- [ ] `CaptureRef` kind 必需、GET/POST 同数值 ID 不冲突、public decimal string 无 JS 精度损失；URL state 只保存
  `last_complete_get_capture_id`，多 capture 取最大 matching complete GET，POST 不写该列，公开时物化 typed GET ref；
- [ ] `ProcessUrlRequest`/`ArchiveReadResult` 字段和 lifecycle `None` 返回经过严格 codec 验证；
- [ ] final URL + `<base>`、canonicalization、fragment、重复、digest collision 与 batch ordering；
- [ ] runtime-private worker result 只包含本次 `inserted + X`，并只在 source known COMMIT 后参与 WP-07 的概率
  fast-feedback admission；它不直接写 durable fixed-tail queue。已存在 URL 不被 submit 默认评分或 X 覆盖，canonical
  duplicate 是 first-item-wins + typed duplicate outcome；
- [ ] 显式 score update 是 project-bound version/CAS 精确赋值，只以 typed conflict exception 重算重试；
- [ ] `score_version=2^31-1` 时 update 零 mutation、不回绕并抛 non-retryable `UrlStateAccessError`；低于上限的成功 CAS
  checked +1，stale version 只抛携带 current state 的 `UrlScoreConflict`；
- [ ] `score/topic_score/uncertainty` 只是 metadata/source-hook 输入；更新它们不改变 durable lane 中已入表 URL 的 ID
  顺序，durable selector 的 schema/config 不存在 score threshold、fairness 或 priority budget。若执行 WP-07，独立
  fast-feedback lane 只有明确的概率、条数、字节和连续 burst 上限；覆盖 `p=0`、`p=1`，并证明持续 fast 输入不会让
  普通 backlog 饥饿，lane 故障或丢失不影响 durable URL；
- [ ] process-local fixed tail、FIFO/in-flight 乱序完成、连续安全 cursor、singleton rollover CAS、sequence-cache 迟交低 ID、
  新高 ID、cancellation、cursor flush 前后 crash 与 COMMIT acknowledgment unknown 均不让 cursor 越过真正 pending item；
  旧 sweep worker 跨 rollover 到达 CAS 时不能被新 sweep 错认，允许有界重复并证明迟交 URL 最终可见；
- [ ] `deferred` 不写 processing fact，但作为本 sweep 临时排除允许 cursor 越过并完成 rollover；后续 sweep 在进程内
  not-before 到期前继续排除，coordinator crash 丢失 not-before 时允许提前重试，最终仍按 ID 顺序可见；
- [ ] sweep 期间数据库时钟回拨时 completed/skipped/failure attempted 均不早于 selected start；同秒/回拨 rollover 使用
  old + 1；`ProjectSecond` 最大值处 overflow 不改 cursor/start、不回绕，并覆盖 COMMIT-unknown readback；
- [ ] source==target、source!=target 和 A→B/B→A 都在当前 worker 普通调用栈中完成，不产生 nested-operation 容量死锁；
- [ ] revision namespace 不冲突、同 revision cache 稳定、切 revision 加载新 namespace；
- [ ] live current、sealed candidate、frozen reviewed activation 和 manifest-addressed action resolver 分流；activation resolver
  不调用 current/latest candidate，validation result 丢失从同 digest 的 `prepare` 整段重跑，digest 改变拒收旧结果；
- [ ] 未知 apex Package 0、target 非 bool/异常、canonical collision/batch ordering、读取时 binding snapshot、runtime pointer
  双读和 operation-local pin；并发 rebind/activation 只能得到旧或新完整 snapshot/显式 conflict，不依赖协调锁或 current
  revision DB row；
- [ ] blacklist matcher 和“直接输入 no-fetch，但不承诺 redirect 网络防火墙”的准确行为；
- [ ] package-wide/apex-specific periodic identity、optional apex API、new plan `schedule_version=0`/token NULL、version/CAS；
- [ ] default render 对已存 archive-normalized body、缺失 wire Content-Type（物化为 `application/octet-stream`）和 capture
  `None/3xx/204` status 均固定产生明确 200 表示；缺失 codebook row 则 graph verification fail closed；
- [ ] `RenderResult` 拒绝 1xx/3xx、要求 204 空 body、校验 media type 与独立 body cap；render transaction 最终 rollback，
  worker 失败使 HTTP 请求失败且不自动重试 package code；
- [ ] periodic task 修改其他 plan 成功；删除/禁用/更新自身后按 final-row semantics 正确结算；
- [ ] `with_content(content_type=None)` 保留原值，显式 Content-Type override 才改变保存值；
- [ ] frontend source+frozen-registration → revision 映射、独立 materialized digest、immutable manifest/tombstone、mutable
  retention、placeholder materialization、SPA fallback、path/symlink、顶层 `_rev`/`_action` 拒绝、严格 action result 和
  registration lifecycle；process/periodic/render/action context 均不暴露 frontend registration helper；
- [ ] 非 revision current URL 的 D1/S1/D2/S2 resolver 在 activation/updating/pointer-conflict 交错下只得到 coherent old、
  coherent new 或 503，绝不拼出旧 registration + 新 source；已完成 old static admission 的读取可以按 pinned tree 完成；
- [ ] page revision A 更新到 B，或 B rename/unregister 后，A 仍只取 A manifest/static assets，A action 返回 409；A action
  在 currentness admission 前/中/后并发 B activation 分别得到 409/503-or-retry/允许 pinned A 完成，绝不改跑 B code；
- [ ] package delete 与 process/render/periodic/cross-apex target/static/action/activation 并发：delete 后这些 surface 都不再新
  admit；delete 前已 pin 的 source/target/static tree 或 admitted action 可结束，owner/job CAS 0 会 rollback 且不能复活
  package，强撤销只有显式 stop-new + drain/terminate；

#### PostgreSQL / Transaction

- [ ] process effects + completed settlement、suppression + skipped settlement、discovery batch 和 capture graph 原子写；两个
  nullable baseline 用 `IS NOT DISTINCT FROM`，terminal rowcount 0 时整个 package root transaction rollback；
- [ ] standard fetch observation 与调用者 root transaction 同成败；异常路径只有独立 processing failure CAS 可以落库，不把
  实际网络尝试误写为 committed observation；
- [ ] standard target admission 只在来源根事务写 URL，准入失败不留下半个 apex/URL；
- [ ] decision 后 apex rebind 不推翻本次读取时 binding decision，后续 submit 看见新 binding；unknown apex 并发由唯一约束
  + `INSERT ... ON CONFLICT`/重读收敛，activation 只产生旧/新完整 `RuntimeSnapshot` 或显式 conflict；
- [ ] modified body/Content-Type 经 archive identity normalization 后被精确 replay，multipart boundary 可被规范化；
  status/final URL/request identity 来自直接传入并持久化的 `FetchedResponse`，测试明确允许 trusted package 构造这些元数据，
  不声称 host provenance；
- [ ] headers/cookies 不进入 capture，GET/POST capture graph identity 保持各自 namespace；GET URL summary 只按
  `last_complete_get_capture_id` 的 matching-complete/max-ID 规则更新，`last_http_status` 独立属于 committed standard fetch
  observation，两者不再耦合；
- [ ] 所有标准 score writer 都递增 `score_version`，并发 package/label/model update 的 stale CAS 不覆盖新值；
- [ ] worker 的应用数据库角色可直接对 URL/apex/plan/frontend 等平台关系执行所需 DML/DDL；typed helper 与 direct SQL
  使用同一数据库并明确后者可绕过业务契约；
- [ ] periodic registration、调度 CAS、apex 换绑不转移/删除 owner plan、package delete cascade 和 frontend
  activation/recovery；
- [ ] activation recovery 覆盖 ref/pointer/DB 分别为 predecessor/predecessor/PRE、target/predecessor/PRE-or-DONE、
  target/target/PRE、target/target/DONE，以及 no-op source publication、分叉/损坏、旧 backend 未结束、DB unreadable 与
  COMMIT ACK unknown；DONE
  只清理，任何未知状态都不重跑 `prepare`；
- [ ] frontend current registration、immutable manifest/tombstone、mutable retention、同 token reactivation、expiry、
  exact-readback collision、explicit-delete cascade/410 和 name reuse 使用真实 PostgreSQL 验证；prepare effects、manifest/
  retention 与 activation CAS 原子提交，browser tree 先 durable；
- [ ] 每种 operation 的 COMMIT/rollback/acknowledgment-unknown 矩阵和 operation-specific authoritative-fact/readback recovery
  均有证据，不依赖通用 lease/history。

#### Trusted Runtime / Queue / Recovery

- [ ] worker 能读取 Package 0、全部 accepted/candidate package source、共享 SDK、内部 `aichiver`、环境/普通文件和
  archive storage；
- [ ] package 可直接使用应用 DSN、完整 DB 权限、公网/本机网络、线程/subprocess 和 durable frontier/`pg_notify`；
- [ ] source/target package 在同一 worker 中加载并调用，不存在 target child、RPC、broker 或 admission quota；
- [ ] URL/frontier insert 与 `pg_notify` 同 transaction，通知只在 COMMIT 后可见；主动丢弃通知后，定期 DB polling 仍领取
  work；
- [ ] worker 在 COMMIT 前或 acknowledgment 前退出时，process URL 重读 processing baseline/suppression，periodic 重读
  plan token/version/row；process 只有 attempted 达到 selected start 或非空 suppression 才结算/排除，更早 eligible baseline
  刷新后重派；periodic 按 token/version/row 终止或重派，数据库不可读则阻塞 prefix/reservation；validation/render 失败不
  自动当作成功，frontend action 返回 indeterminate 且不自动重试；
- [ ] final result 只在 worker/process-group reap 后交付并释放 slot；覆盖 `atexit`、non-daemon thread、result 后 hang、半 control
  frame、cleanup deadline 与 detached-process 明确边界；
- [ ] Package 0 operation 始终 pin immutable deployment snapshot；应用/SDK/Package 0 stop-new + drain/terminate + atomic switch
  不产生 mixed-tree worker；accepted source/browser tree 和历史 Package 0 source/browser deployment snapshot 在线期间都不
  物理删除；
- [ ] activation updating 阻止新 source dispatch，但已 pin predecessor/action 可以结束；测试 predecessor code 与新 `prepare`
  并发，模板/审核拒绝不兼容的 destructive online migration；
- [ ] 仓库和部署配置中不存在仍生效的 package sandbox、import block、独立低权限 DB role 或 direct-egress 禁止。

#### Real Flow / LLM

- [ ] 普通 HTML、redirect + `<base>`、跨 apex、目标 no-fetch、Cloudflare/challenge 升级和修复正文归档；
- [ ] 默认递归扩散可以跨站继续；source hook 可在 submit 前消费/持久化 score/topic_score/uncertainty，URL 入表后始终只按
  ID 升序选择；
- [ ] package render、platform replay、periodic package-wide/apex-specific 和 frontend action 均真实运行；
- [ ] 从 standard 模板真实生成新 package，只改一个 hook 也能工作；
- [ ] 模型可选择不实现 periodic/frontend，或实现并产出 browser-ready build；
- [ ] 关键 PostgreSQL、trusted-runtime、queue recovery 和真实 LLM 测试在目标环境不得以 skip 代替证据。

## 十六、最终完成定义

全部满足时，本文目标才算实现：

1. host/worker child、来源/目标 apex/package 和候选 URL 身份在代码、文档和日志中不混用；host 只做 Web/API 与普通
   supervisor，不代理 package 业务操作；
2. 所有 package Python operation 共用一个 `TrustedPackageWorker` launcher/runner，每个进程只执行一个 operation，result
   只在进程组 reap 后交付并释放 slot；activation pin frozen reviewed commit/digest/predecessor，单独调用 `prepare` 并将
   effects 与 activation CAS 同一 COMMIT：PRE 只有在旧 backend 结束并 fresh-read 后才重派，target-ref/old-pointer 只向前
   修复，DONE 只清理，no-op source 依赖 DB facts，分叉/损坏/DB 不可读一律 fail closed；validation pin sealed candidate，
   在同一 worker/root transaction 内调用 `prepare → trial` 并确认 rollback，重派时从头执行。activation updating 阻止新
   process/render/periodic source、unresolved target 与 current static/action admission，但已 pin source/target/static tree 或
   admitted action 可完成，`prepare` 必须与 predecessor 在途代码 online-compatible；
3. worker/package 能读取全部 package source 和内部 `aichiver`，并拥有应用服务账号的完整 DB、网络、archive、文件、
   process 与 durable frontier facts 权限；不存在 Python runtime sandbox、broker 或 capability security claim；
4. router 只按 URL 返回当前 worker 内 handler，periodic/frontend 不经过 router；
5. 默认 discovery 以 final URL/`<base>` 解析；当前 worker 以本次读取的 target apex binding 为 admission snapshot，
   current live resolver 对 custom package 双读 pointer、对 Package 0 pin deployment snapshot，并在 operation 内固定
   immutable release，然后执行目标
   `route + can_admit_url`、写 URL/frontier。未知 apex 先以 `apex_domain_id=None` 让 Package 0 admission，True 后才
   `INSERT ... ON CONFLICT`，False 不建 row；已 pin package 不受 activation 影响，尚未首次解析的 target 可在 activation
   完成后看到新 snapshot。并发 rebind 只影响后续读取；不建 current revision DB row 或跨事务协调锁；
6. 默认递归 discovery 可以跨 apex 持续扩散；主题相关性由 source hook 在 submit 前决定或写作 metadata。当前 baseline 的
   durable frontier 不消费 score/topic_score/uncertainty，只按 `get_urls.id ASC` 选择；WP-07 若获批，另以 committed
   `inserted + X` 按概率进入独立 bounded fast-feedback lane，但不改变 durable lane。显式 score update 使用不回绕的
   `score_version` CAS，不做 last-write-wins；达到 `2^31-1` 时零 mutation 并抛 non-retryable typed error；
7. `process_url` 公开结果只有显式 `outcome/page_reward/reason_code/retry_after_seconds`；outcome 仍固定为
   `completed/skipped/deferred`，`page_reward` 仅在 WP-07 learning activation 中作为可选 Y 使用。hook state、report、capture
   和 insertion facts 不跨该公开结果，`None` 不会被当成成功。completed 不伪称平台已证明 fetch/capture 成功，deferred
   rollback 且不写 processing facts；`last_fetch_*` 只表示随根事务提交的 standard fetch observation，rollback/direct
   network 可以无记录，UI 不把它称为 transport audit；
8. 默认 archive 保存 postprocess 后选择的 response；Cloudflare/challenge 是中间页时保存取得并修复后的内容页；
9. `FetchedResponse` 和 archive adapter 是 worker 内普通直接对象，不提供 host-verified provenance；capture 继续只保存现有
   request identity、archive-normalized body/Content-Type identity、status/final URL，不持久化任意 headers/cookies；
10. 所有显式传递 capture identity 的 SDK/package/API 接口使用 `CaptureRef(kind, id)`，公开 JSON 的 ID 是无损十进制字符串；
    URL state 的 `last_complete_get_capture_id` 只代表 matching complete GET，POST identity 永不塞进该裸数值列；
11. package render 必须返回 `RenderResult`；Web 在 route 前完成 exact URL + kind + ID graph/binding validation，默认 render
    使用 HTTP-ready Content-Type 固定返回 200；`RenderContext` 的只读是 API convention，可被 trusted package 绕过，独立
    render origin/CSP/iframe 是浏览器安全边界，不是 Python sandbox；
12. Package 0 有 default/no-fetch 对象和动态规则，规则保证范围准确描述为 Package 0 route/admission，而非网络防火墙；
13. `crawl_plans` 由 package 拥有，apex 是 LLM 注册时可选的 execution context，apex rebind 不改变 owner，任务数量没有
    任意业务常数；
14. periodic task 和 frontend action 在 trusted worker 内直接执行；periodic 以进程内 reservation、root transaction、
    `schedule_version`/settlement token CAS 和读回恢复，不建 per-plan lease；task 异常先 rollback root，再以独立 failure CAS
    排下次执行。frontend action 在 COMMIT acknowledgment unknown 时返回 indeterminate 且不自动重试。两者都不依赖通用
    operation history，也不宣称能约束 package 的额外连接、进程或外部 effect；
15. 一个 package 最多注册一个 frontend root，内部页面数量不限但顶层 `_rev`/`_action` 为平台保留；registration helper 只
    暴露在 lifecycle prepare context。每个 accepted source identity + frozen registration identity
    映射一个 immutable manifest/tombstone 和独立 materialized browser digest，mutable retention 另表；current/action 用
    combined resolver 定点线性化并 pin exact source，旧页面不会加载新 revision assets；accepted source/browser bytes 不
    在线物理 GC。package delete 以 COMMIT 截断新 process/render/periodic/target/static/action/activation admission，但不取消
    此前已 pin source/target/static tree 或 admitted action；在途 activation 的 terminal job/owner CAS 为 0 时整根事务 rollback，
    不得复活 package；强撤销需显式全节点 drain；
16. SDK 通过正常安装的永久 `site_package_sdk` facade 普通 import，不靠 path/import-hook 魔法；内部实现和其他源码同样
    可见。共享 SDK 更新可以静默改变旧 package，且本轮不做 pin
    或多版本兼容。Package 0 则 pin source-digest-addressed immutable deployment snapshot，并与应用/SDK 通过集群 stop-new +
    drain/terminate barrier 原子换代，不做 mixed-version rolling deploy；其历史 source/browser deployment snapshot 也只在
    离线全局 barrier 下物理 GC；
17. PostgreSQL 中的 URL/state/sweep/plan 行是 durable authoritative facts；frontier queue、fixed tail 和 in-flight 只在
    coordinator 内存。terminal time 下限钳制到 selected sweep start，rollover 用 checked 单调公式，overflow 原子保持
    cursor/start 并 fail closed；processing/suppression 两个 nullable baseline 用 `IS NOT DISTINCT FROM`，terminal rowcount
    为 0 时整根 transaction rollback；readback 只把 attempted 达到本轮 start 或非空 suppression 当作结算/排除。worker
    写 URL/frontier 并在 COMMIT 时 `NOTIFY`，通知只用于唤醒，丢失由数据库 polling 恢复；
18. 不保留 `router.run`、旧 plan dispatch、旧 helper alias、sandbox/broker/receipt/target-child 路径、临时 re-export、双栈、
    backfill 或 downgrade；
19. LLM 可以继承、部分覆盖、完全覆盖或不使用 SDK，并决定普通业务文件、task/apex 和 frontend；platform replay 与 package
    render 并存，renderer provenance、持久 Cookie/login 继续暂缓；
20. runtime、fresh schema、Package 0、文档、prompt、模板、frontend、tests 和真实 LLM 流程全部与唯一新信任契约一致。
