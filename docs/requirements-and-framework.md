# 需求与框架总览

本文是 Aichiver 的产品需求和工程约束入口。实现细节见 `docs/architecture.md`，Site-AI package/runtime
细化契约和故障矩阵见 `docs/site-ai-package-runtime-contract.md`，持久化规则见
`docs/persistence-principles.md`。

## 权威与解释规则

- 用户明确指定的需求优先于仓库文档。
- 文档冲突时依次采用：本文、`docs/architecture.md`、`docs/persistence-principles.md`、
  `docs/repository-structure.md`。
- 历史设计、研究日志和 benchmark 记录不具有规范效力。
- 本项目尚未投入运行；只实现一个 fresh PostgreSQL 18 baseline，不提供旧 schema、旧 package 入口、
  旧 import 或旧 HTTP API 的兼容层。
- 数据正确性优先于吞吐、兼容性和表面完整度。数据库状态不确定时 fail closed，不猜测成功或回滚。

## 最小机制与 Hash 禁令

- 默认绝对不新增 SHA-256、其他 cryptographic hash、digest 或 fingerprint。不能为了“看起来可校验”、日志对比、
  报告去重、短标签、普通缓存 key 或重复展示内容而再次计算 hash；直接保存和比较已有结构化字段、数据库 ID、
  revision、长度或原值。
- 只有存在已写明且测试覆盖的项目内部必要不变量时才允许 hash：内容寻址的 Artifact、URL request-target identity、Git
  object identity、持久审计状态中对可恢复会话/调用 capability ID 的不可逆假名化，或无法由数据库 revision/唯一约束表达的
  并发 CAS。新增 hash 字段必须在本节或对应权威设计中指出它保护的具体不变量；没有该说明就不得合入。
- 已有 Artifact `content_hash`、URL `path_digest` 和 Git object ID 属于必要身份；不再建立 package tree digest、candidate
  digest、runtime tree digest 或第二套 source fingerprint。业务层使用 Git commit OID 表示 candidate/package revision；Git
  tree/blob OID 仅是 Git 内部读写与 no-op 判断事实，不扩展为另一套业务状态。模型 Prompt、LLM 输出、工具响应、实验目标、
  轮次报告和普通知识笔记不得生成装饰性 SHA-256。
- 优先删除机制而不是给机制增加 fingerprint。缓存应优先使用结构化 key 或直接取消无价值缓存；观测报告应记录
  可读的真实字段，不以 hash 隐藏设计问题。

## 产品目标

Aichiver 是面向论坛、博客和个人站点的 Python-first 归档抓取平台。系统必须：

- 以 PostgreSQL 保存最小的 URL 身份、调度、发布和结算事实；
- 通过可恢复的 GET frontier 持续处理显式准入的 URL；
- 让 Site-AI package 自己实现站点抓取、发现、持久化、render、periodic task 和可选前端；
- 对 candidate 执行静态 contract 检查、rollback 型 `prepare + trial` 和人工审核；
- 只对 package 显式保存的 archive capture 提供离线回放。

浏览器扩展、WARC/WACZ、统一 record backend、编号 crawler 和旧 generated-script 控制面不属于当前产品。

## Fresh 持久化基线

- PostgreSQL 18 是唯一数据库基线，`migrations/versions/0001_fresh_schema.py` 是唯一 revision。
- 平台时间事实使用 `ProjectSecond INTEGER`，epoch 为 `2026-08-01T00:00:00Z`，合法范围为
  `0..2_147_483_647`。
- GET/POST capture ID 是非负 `BIGINT`，由 finished ProjectSecond、slot 和 10ms duration 编码；`0` 合法。
  浏览器 JSON 必须将 ID 编码为 canonical nonnegative decimal string。
- GET 与 POST capture 是不同 namespace；任何显式跨层 identity 都必须是 `CaptureRef(kind, id)`，不能只传裸 ID。
- Artifact ID 是永久 physical locator `(file_id << 40) | offset`。初始化器建立 ArtifactFile 0、空 Artifact 0
  和 NUL 开头的 packfile 0。
- URL 的 `path_digest` 是完整持久 request target UTF-8 bytes 的 XXH3-128；命中后仍比较完整 `path`。
- `get_urls` 保存冷身份；一对一 `get_url_states` 保存评分、抑制、processing 和最近一次已提交的标准
  fetch observation。创建身份和 state 必须在同一事务完成。
- 正确性依赖的唯一约束、CAS、graph verifier 和 codebook 不能被进程内缓存或先查后写替代。

## Fully Trusted Package 模型

Site-AI package 是人工接受后运行的完全可信应用代码，不是受限插件：

- operation worker 取得应用 DSN，可直接创建数据库 connection、HTTP client、browser、线程和 subprocess；
- package 可读取全部 package source、共享 SDK 和内部 `aichiver` 模块，并可访问文件系统和网络；
- `ctx.db/http/browser/archive/urls/periodic/packages/scratch/resources` 是 direct in-process convenience API，不是权限边界；
- 标准 `ctx.db` 绑定当前 root transaction 且省略 `commit/rollback/close`，只用于减少误操作。package 可绕过它；
- 一次 operation 一个 disposable worker 只清理普通 Python 状态，不提供网络、凭据、UID、namespace、cgroup
  或 capability 安全保证；
- 审核和部署信任是安全边界。平台不承诺阻止 package 读取秘密、访问本机/公网、独立提交或修改平台表。

应用只应把 operation 所需的服务账号和秘密交给 worker，但凡 worker 可读取的内容都必须视为 package 可读取。
标准 root transaction 之外的数据库、HTTP、文件、对象存储和 subprocess 效果不具备原子性，也不保证 exactly-once。

## 唯一 Package 契约

平台固定的 Python 文件入口只有：

```python
# router.py
def route(ctx, url: str):
    ...  # return one handler

# lifecycle.py
def prepare(ctx) -> None:
    ...

def trial(ctx) -> None:
    ...
```

`route`、`prepare` 和 `trial` 都是同步函数。lifecycle 两个函数必须返回 exact `None`。不存在 `run`、
request/action dict dispatcher、`LIMITS`、通用package manifest、强制基类、编号文件或 crawler/codec 配对。

handler 必须提供：

```python
def can_admit_url(self, url: str) -> bool: ...
def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult: ...
def render(self, ctx, url: str, capture: CaptureRef) -> RenderResult: ...
```

`route(ctx, url)` 只选择 handler，不执行抓取。平台只接受 exact typed return；`None`、truthy object、自由 dict
或 bytes 都不能替代 SDK result。作者可以继承 `DefaultSiteScript`、替换单个 hook、替换整个 pipeline，或实现
任意 duck-typed handler。

其余 package 文件完全由作者所有。可选平台入口只有：

- `periodic.py:TASKS`：稳定 task name 到同步 callable 的映射；
- `frontend.py:handle(ctx, FrontendActionRequest) -> FrontendActionResult`；
- source根目录的可选strict `frontend.json`，内容只能是`{"name": "...", "static_root": "..."}`；缺失表示不注册frontend。

periodic task 和 frontend action 都直接执行，不经过 router。

## Operation 与事务结果

所有 package Python 通过一个 `TrustedPackageWorker` launcher 执行；每个进程只接收一个 frozen envelope，
返回一个有界最终结果后退出并被 reap。并发 slot 不复用解释器。

| operation | dispatch | 标准 root transaction 结果 |
|---|---|---|
| `activation_prepare` | frozen reviewed commit export 的 `lifecycle.prepare` | prepare、已纯解析的frontend registration和activation CAS同一COMMIT |
| `validation` | exact candidate Git commit 导出的目录中执行 `prepare` 后接 `trial` | 始终 ROLLBACK |
| `process_url` | `route(url).process_url` | completed/skipped COMMIT；deferred ROLLBACK；异常 rollback 后独立 failure CAS |
| `render` | `route(url).render` | rollback-only/read-only convention |
| `periodic` | `periodic.TASKS[name]` | task effects 与 schedule CAS 同一 COMMIT |
| `frontend_action` | exact manifest revision 的 `frontend.handle` | action effects 与 result COMMIT；unknown 不自动重试 |

worker 可以绕过标准 transaction，因此上表是受支持 API 的结算语义，不是强制隔离。root COMMIT acknowledgment
不确定时必须按 operation 的 durable facts 重读；没有通用 operation-history 表。

## URL、Frontier 与跨 Apex 准入

主线二机制已进入 as-built runtime；版本化 `config/topic-learning-policy.json` 当前仍为 `mode: disabled`。disabled 表示
coordinator 不构造 model/checkpoint/lane state，prediction/update、learning admission、fast dispatch 和 adaptive ordinary gate
不改变 production 行为，不表示这些合同尚未实现。真实数据、F0 与 Gate A–E 尚未评估；任何非 disabled mode 都仍受正式
design 与 execution plan 的 rollout gates 约束。

- URL 只有一种 `canonical_wire_url` 身份：IDNA A-label host、规范端口和路径、UTF-8 percent encoding，fragment 不持久化。
- GET frontier 始终是 `get_urls.id ASC` watermark sweep。`active`/`expansion_active` 以持久的本轮
  `threshold_round` 对 value、uncertainty、成功次数、失败事实和上次抓取时间计算出的 urgency 做软门；低于阈值只跳过本轮，
  不 suppress、不写 attempt，也不建立持久优先队列。公式读取现有 SMALLINT 分数时统一 clamp 到 `0..100`。
- durable coordinator facts 是 `sweep_state(cursor, sweep_started_at, fixed_tail, threshold_round, urgency_policy_version)`；这些值
  在 rollover 同事务写入，同一 policy version 的重启续接必须复用完整 round facts。
  queue、in-flight、fast ticket/frame、round considered/selected counters 和连续安全前缀仍只在 coordinator 内存。
- 不建立 per-URL lease、operation marker、terminal row、持久优先队列、完整 edge graph、link sample ledger 或 admission audit ledger。
- 页面判断与链接判断分离：页面模型只由人工/LLM页面标签监督并为链接模型产生目标页面价值；HTML链接使用 direct 与
  **一跳 expansion** 两个独立 head，资产使用独立 scorer。一跳 expansion 只聚合目标页面直接 HTML 子页面的直接 `D`，不递归
  使用子页面 expansion，也没有多跳衰减链。
- coordinator 主进程拥有唯一可变 learning singleton；disposable package worker 只通过有数量/字节/deadline 限制的只读
  `ctx.learning` batch RPC预测，
  所有 update/calibration/checkpoint 只在 target known COMMIT 后由主进程执行。
- 默认完整 discovery helper 在一次调用中做一次 uniform-vs-history 概率分支；history 分支只从
  `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 的最高非空类别等概率选一项，整个调用至多选择一个 HTML URL。
  文档/prompt要求每页优先一次批量调用；fully trusted package 多次调用时平台不建立
  operation-global强制状态机。
- 普通分数未达到 admission 但被默认 fast selector 选中的 URL，与普通高分 URL 使用同一个 `DirectUrls` 持久化入口加入 URL 表；
  不增加 fast 专用 insert 路径。已入表 URL 再由普通 ID-sweep软门决定本轮抓取。
- `ProcessUrlRequest(url, url_id, apex_domain_id, apex_hostname)` 由 worker 重读 coordinator selection 后构造；handler
  不能覆盖 identity 或 settlement baseline。
- `ProcessUrlResult` 只有 `completed`、`skipped(reason_code)` 和 `deferred(reason_code, retry_after_seconds)`；仅 completed
  可携带 finite `page_reward 0..1`，表示当前页面直接价值。host insertion list、探索聚合和自由 report 不进入
  public result。

低层发现 URL 调用 `ctx.urls.submit/submit_many(UrlCandidate(...))`：

1. canonicalize 并在 batch 内 first-item-wins 去重；
2. 以 response final URL 和有效 HTML base 解析相对链接；
3. 对每个 target URL 解析 target apex 和 current package；未知 apex 使用 Package 0；
4. 在同一个 worker 中执行 target `route(target_ctx, url).can_admit_url(url)`；
5. 只有 exact `True` 才创建未知 apex/full-domain/URL/state；`False` 不留下 provisional apex；
6. 按稳定 canonical identity 写入，并以输入顺序返回 typed `UrlSubmissionResult`。

已存在 URL 仍经过目标 package admission，且不会被 submission 默认分数覆盖。显式 score update 使用
`score_version` CAS；冲突抛 `UrlScoreConflict`，访问或版本耗尽抛 `UrlStateAccessError`。当前 process URL 的
suppress/unsuppress 使用 settlement overlay；其他 URL 在当前 root transaction 中直接更新。

默认 HTML discovery 应把一页链接一次性交给 `ctx.urls.submit_discovered_html`。该 helper 在 target admission 之后完成 batch
prediction、normal admission、至多一个 fast override 与统一 persist；disabled mode 保留 target-admitted high-recall baseline，
不调用模型或创建 feedback ticket。HTML 与 asset scorer 分离；持久 score/one-hop projection 不能反向当作训练 gold。

Package 0 提供默认 handler、no-fetch handler 和持久 exact/host/path-prefix/glob blacklist。blacklist 只定义
Package 0 的 route/admission 行为，不是网络防火墙。

## 抓取、归档与 Render

- 标准 fetch 返回普通 `FetchedResponse`；它不携带宿主可验证 provenance。package 可直接构造或修改它。
- 普通 fetch、process result 和 render result默认只存在于内存；不会隐式创建 URL、capture、Artifact、record 或 provenance。
- durable effect 来自 package 明确调用 `ctx.urls`、`ctx.archive`、`ctx.store_artifact`、数据库写入或 `ctx.resources` 文件写入；
  `ctx.resources` 位于不可变 package source 之外且不随数据库事务 rollback。
- Artifact 保存归档响应 body 的字节表示；Capture 表保存 URL、状态码、Content-Type、时间和 Artifact 关联。这里的字节是
  选定/后处理响应 body 的持久表示，不是包含 HTTP headers、传输分块或压缩 framing 的 packet-level 原始线流。
- 已保存字节是归档内容的唯一真相；字符集解码、搜索、JSON 投影或 HTML 分析都只是读取解释层，不修改或替代字节。
  自动 authoring 的 locator-only 原 packfile 读取规则统一见后文，不在抓取契约中重复定义数据面。
- 默认 `fetch-url` hook 对 selected frontier URL 的 canonical GET 建立 standard fetch fact。成功 response 随
  completed/skipped root transaction COMMIT，写 attempted/success/status 并清 error；失败先在 operation 内暂存，root
  rollback 后通过独立短事务写 attempted/error、清 status 并保留上一次 success。该短事务与 processing failure 同时发生时
  两组事实原子提交，并使用冻结的四字段 fetch baseline CAS；caught failure 后返回 deferred 时只提交 fetch failure，不写
  processing fact。其他 URL、POST、自建 client 和后续解析异常不得伪装成新的 fetch fact；COMMIT outcome unknown 时不得凭
  内存声称已写入或自动重放。
- `ctx.archive.store_response` 和 archive read 使用 `CaptureRef(kind, id)`。URL state 不持久化 latest-capture pointer；
  需要当前最新完整 GET capture 时，以 `get_url_states` 行锁为并发栅栏，从 `get_captures(url_id,id)` 推导 `MAX(id)`，
  公开时转换为 typed GET ref。
- Web 层在启动 worker 前验证 requested URL、capture kind+ID 和完整 capture graph 绑定；然后调用
  `route(ctx, url).render(ctx, url, capture)`。handler 必须返回 `RenderResult(body, media_type, status_code)`。
- `RenderContext` 的只读是 API convention。fully trusted code 可以绕过，平台不声称强制只读。
- archive replay 与 package capture render 分别使用互不相同的 `REPLAY_ORIGIN` 和 `PACKAGE_RENDER_ORIGIN`，各自设置
  CSP 与 `Cache-Control: no-store`；两个 origin 都不挂载 operator API，未命中不得回源。

## Package-owned Periodic

`crawl_plans` 是 package-owned scheduler fact：

```text
crawl_plans
  id
  site_ai_package_id NOT NULL
  apex_domain_id     NULL
  task_name          NOT NULL
  interval_seconds   NOT NULL
  enabled            NOT NULL
  next_run_at        NOT NULL
  last_run_at        NULL
  consecutive_failures
  last_error         NULL
  schedule_version
  last_settlement_token NULL
```

逻辑 identity 是 `(site_ai_package_id, apex_domain_id-or-NULL, task_name)`，NULL 以相等参与唯一约束。
package ID 是 code owner 的唯一来源；apex 只是可选 execution context。apex rebind 不转移或删除 task。

`prepare` 通过 `ctx.periodic.register/update/unregister/enable/disable` 管理 schedule；任务实现为
`def task(ctx) -> None`。scheduler 按 due plan ID 选择，以进程内 reservation、`schedule_version` CAS 和随机
settlement token 结算，不建立 durable lease。package inactive/updating 时保留排期但不 dispatch。

## Package Frontend

- exact commit/deployment source根的可选`frontend.json`是frontend registration唯一输入。文件必须是strict JSON object，恰好包含
  string `name`与相对`static_root`；duplicate/unknown/missing key或不安全路径均拒绝。缺失表示该revision不注册frontend。
- 一个 package 因而最多有一个全局唯一 frontend name 和一个相对 `static_root`；内部页面数量不限。lifecycle没有
  `ctx.frontend.register/unregister` mutation。
- 浏览器产物在 authoring 阶段构建并进入 candidate/review；请求期只读取 immutable materialized release，不运行构建。
- 非 revision URL 307 到 `/frontend/{name}/_rev/{revision}/...`。非零 package 的 revision 由数据库当前 source commit 与最终
  registration 推导；Package 0 使用主应用 deployment revision。静态文件必须已经进入被审核的 source revision，activation
  不运行非确定性构建，也不保存额外 materialized tree digest。旧 revision 只在有界 retention 内读取。
- 顶层 `_rev` 和 `_action` 是保留路径。静态服务必须拒绝 traversal，并只读取对应 immutable source/export 中的文件。
- action 只接受严格 JSON typed request/result。Web 层从 manifest 绑定 identity，worker 再验证 currentness 后加载 exact
  source；stale revision 返回 409，已撤销/过期 locator 返回 410，状态不稳定返回 503。
- package frontend 第一阶段与 operator console 同源，因此其 JavaScript 拥有同源 cookie、localStorage 和 API 权限。
  部署必须依赖可信网络或外部认证，并为 action 提供 Origin、JSON Content-Type 和 CSRF 防护；name/revision 不是凭证。

## Source、审核、激活与删除

- Package 0 位于 `scripts/site_packages/0/`，是主项目 Git 和应用 deployment 的一部分。它没有 Site-AI candidate、accepted ref、
  package source digest、独立 runtime deployment、runtime pointer 或 workflow；应用升级和重启直接更新它。
- 所有非零 package 共用一个 bare `packages.git` object store。`site_ai_packages.current_commit_oid` 是当前运行 source revision 的
  唯一业务真相；Git ref 只保持对象可达，不表示 current/accepted 状态。数据库不镜像 moving accepted ref，因为不存在 moving
  accepted ref。
- candidate 是 Git 外普通可写目录。宿主用 Git index/tree/commit直接提交它，`llm_jobs.candidate_commit_oid` 保存当前 candidate
  revision。静态检查、dynamic validation、人工 diff、Modify/Reject/Accept 都面对同一 exact commit；不再建立 `PackageTree`、
  candidate tree digest、bytes snapshot、snapshot materialization 或 custom restore/export。
- job ref 按 `job_id + claim_epoch` 隔离，只保留 current/best 等工作流需要的最小引用；人工接受前创建 immutable package revision
  ref保证 commit 可达。失败 attempt 不要求永久 ref，由 Git maintenance 在失去引用后回收。
- runtime source export 是按 commit OID 派生的可重建缓存，不是 source truth，也没有 current pointer。operation 先从数据库读取并
  pin `current_commit_oid`，然后读取或按需重建该 commit 的 immutable export。
- validation 在一个 disposable worker/root transaction 中执行 `prepare -> trial -> ROLLBACK`。外部、Authoring SQL 和独立连接
  effect 不可回滚。
- Accept 冻结 reviewed commit 与 expected DB predecessor。宿主从exact commit纯解析`frontend.json`，先确保Git object、immutable
  revision ref、runtime export和对应frontend bytes可用，再在一个root transaction中运行该commit的`prepare`；prepare effects、
  `current_commit_oid`、已冻结frontend facts、periodic registration、package/apex/job CAS同一COMMIT。数据库不为此给`llm_jobs`
  增加registration列。COMMIT结果只需重读数据库事实，不再协调accepted ref或runtime pointer。
- updating 停止新 process/render/periodic source dispatch、未 pin 的 cross-apex target 和 current static/action admission；已 pin
  predecessor/source/manifest 的 operation 可完成。因此 `prepare` 必须与在途 predecessor online-compatible。
- destructive schema/data migration和共享SDK/Package 0换代只允许在集群stop-new、drain/terminate后的离线全局barrier中进行。
  非零package的Git object和runtime/frontend cache在确认不再被DB current、unfinished job或frontend retention引用并经过maintenance
  grace后可以在线清理，不需要为纯可重建垃圾建立全局barrier。
- 删除 package先在数据库事务中停止新 admission并撤销 package-owned plan/frontend/job和 binding事实；不自动删除或迁移业务表。
  transaction提交后删除不再需要的 job/revision reachability ref和可重建 export，Git object按维护策略回收。

## Authoring 与完成门

LLM 只参与离线 authoring、验证修复和审核，不参与在线路由。提示、guide、reference、tools 和 minimal/standard/full
模板只能教授本文件中的新契约。Prompt 应准确描述目标、必要契约、已有事实、工具能力和真实安全边界，不替模型规定
固定的取证/阅读/调用顺序，也不设置“必须先读持久证据才能 live fetch”“最多读取一个 guide/源码符号/知识主题”等没有
平台强制依据的流程门槛。只有真实 schema、权限、安全、资源和一致性约束可以写成强制规则；其余由模型依据任务选择。

已归档 body 不通过 MCP/JSON/base64 或逐 Artifact 临时文件交给模型。模型直接获得正式项目数据库的应用级完整 SQL能力，
可以在真实数据库中执行查询、DML、DDL、事务和数据库客户端支持的其他操作；不建立 SELECT-only role、read-only transaction、
Apex scope、round-local clone或 disposable authoring database。模型的 SQL effect可能在代码审核和 activation 之前永久提交，平台
不承诺通用 rollback、diff或自动清理，因此 Authoring 本身是受信任的数据库管理操作。

SQL和普通数据库查询给出真实 packfile名、Artifact offset和size；模型自行使用 `pread`、流式程序、`mmap`或其他本地工具读取
原始 Artifact bytes。模型可以读取全部应用表和packfile区间，包括其他 Apex、GET/POST request/response Artifact和无引用 tail；
不实现按 Apex/Artifact 的投影或数据保密层。packfile可以只读挂载以避免误修改归档字节，但这不是对模型的数据访问限制。
正式环境使用普通 CLI、shell、Python、数据库客户端、直接网络和直接代理能力；不保留自定义 Site-AI MCP、Artifact tool broker或
无必要的凭据/路由隐藏。仅当上游 CLI 的物理运行环境无法直接连接时，才允许存在不改变权限和数据面的最小转发 adapter。
详细架构与实验见 `docs/site-ai-authoring-cli-progressive-disclosure-plan.md`。

本项目所说的 authoring“防泄漏”专指评测污染：当轮模型不得看到前轮候选、前轮输出、评测报告、失败分析、调试日志、
因前轮结果形成的目标站点特异提示或补丁说明、私有验收答案、Git 历史和实验目录。它应看到当前正式候选版本在上线后
本来会拥有的完整能力，包括当前生产源码和通用文档、批准知识、全库数据、全部原 packfile、网络和系统工具。经审核
合入当前生产候选版本的通用改进属于真实产品能力，可以在后续轮次正常可见；禁止的是额外暴露改进过程和前轮答案。

脚本契约采用阶段化渐进披露：探索阶段只提供目标、SQL/packfile/live evidence 能力和决定门；模型选择生成后，宿主在
同一 conversation 中再开放 `AUTHORING.md`、candidate、SDK、hooks、示例、批准知识和净化生产源码。静态 validation直接检查
exact Git commit export中的文件和 contract shape，不构造 package tree snapshot，也不是安全审查；task数量、可选 apex、
frontend和业务合理性由作者决定。

目标代码和现行文档必须只保留一套入口：direct trusted runtime、`router.route -> handler`、typed SDK、package-owned
periodic/frontend 和 typed `CaptureRef`。不得保留旧入口、helper alias、双栈或 compatibility adapter。
