# 需求与框架总览

本文是 Aichiver 的产品需求和工程约束入口。实现细节见 `docs/architecture.md`，Site-AI 的完整
算法和故障矩阵见 `docs/site-ai-package-sdk-design-and-execution-plan.md`，持久化规则见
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
- 只有存在已写明且测试覆盖的项目内部必要不变量时才允许 hash：内容寻址的 Artifact、不可变 candidate/package
  source identity、敌对边界上的完整性 pin、持久审计状态中对可恢复会话/调用 capability ID 的不可逆假名化，或无法由
  数据库 revision/唯一约束表达的并发 CAS。新增 hash 字段必须在
  本节或对应权威设计中指出它保护的具体不变量；没有该说明就不得合入。
- 已有 Artifact `content_hash`、URL `path_digest` 和 sealed package tree digest 属于持久身份或冲突校验，不重复计算
  第二份摘要。模型 Prompt、LLM 输出、工具响应、实验目标、轮次报告和普通知识笔记不得生成装饰性 SHA-256。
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
- `ctx.db/http/browser/archive/urls/periodic/packages/scratch` 是 direct in-process convenience API，不是权限边界；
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
request/action dict dispatcher、`LIMITS`、manifest、强制基类、编号文件或 crawler/codec 配对。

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
- lifecycle `prepare` 中通过 `ctx.frontend` 注册或撤销一个 frontend root。

periodic task 和 frontend action 都直接执行，不经过 router。

## Operation 与事务结果

所有 package Python 通过一个 `TrustedPackageWorker` launcher 执行；每个进程只接收一个 frozen envelope，
返回一个有界最终结果后退出并被 reap。并发 slot 不复用解释器。

| operation | dispatch | 标准 root transaction 结果 |
|---|---|---|
| `activation_prepare` | frozen reviewed release 的 `lifecycle.prepare` | prepare、frontend registration 和 activation CAS 同一 COMMIT |
| `validation` | sealed candidate 的 `prepare` 后接 `trial` | 始终 ROLLBACK |
| `process_url` | `route(url).process_url` | completed/skipped COMMIT；deferred ROLLBACK；异常 rollback 后独立 failure CAS |
| `render` | `route(url).render` | rollback-only/read-only convention |
| `periodic` | `periodic.TASKS[name]` | task effects 与 schedule CAS 同一 COMMIT |
| `frontend_action` | exact manifest revision 的 `frontend.handle` | action effects 与 result COMMIT；unknown 不自动重试 |

worker 可以绕过标准 transaction，因此上表是受支持 API 的结算语义，不是强制隔离。root COMMIT acknowledgment
不确定时必须按 operation 的 durable facts 重读；没有通用 operation-history 表。

## URL、Frontier 与跨 Apex 准入

实施状态：下述 `FeatureVector(X)`、`page_reward(Y)`、private worker result 和 fast-feedback lane 是代码重排方案中
WP-06/WP-07 的后续可选合同；当前 runtime 尚未实现这些字段/数据流，本次包名/目录改名也不启用 learning。旧版虽有
`FastFeedbackLane` 和概率配置，但没有 production push/update 闭环，fresh runtime 已将其删除。

- URL 只有一种 `canonical_wire_url` 身份：IDNA A-label host、规范端口和路径、UTF-8 percent encoding，fragment 不持久化。
- 默认 GET frontier 是 `get_urls.id ASC` 的 watermark sweep。score、topic score 和 uncertainty 只是 metadata，不重排
  普通 lane；只有 WP-07 获批后，概率抽中的新 URL 才可进入一个进程内 fast-feedback lane 并优先于普通 FIFO 执行。
  连续 fast selection 必须有上限；默认每 8 个后，只要普通 queue 非空就先执行一个普通 item，防止普通 backlog 饥饿。
- durable coordinator facts 只有 `sweep_state(cursor, sweep_started_at)` 与 URL processing/suppression facts；fixed tail、
  queue、in-flight、defer-not-before 和连续安全前缀只在 coordinator 内存。
- 不建立 per-URL lease、generation、operation marker、terminal row 或持久优先队列。可选 fast-feedback lane 不持久化，
  必须和普通 lane 共用 hard gate、URL 去重、in-flight 与 settlement/rollover barrier；`url_id + X` 一起进入 in-flight
  selection 并保留到结算。
- `ProcessUrlRequest(url, url_id, apex_domain_id, apex_hostname)` 由 worker 重读 coordinator selection 后构造；handler
  不能覆盖 identity 或 settlement baseline。
- `ProcessUrlResult` 的控制状态只有 `completed`、`skipped(reason_code)` 和
  `deferred(reason_code, retry_after_seconds)`；learning activation 只允许额外返回 finite `0..1` 的
  `page_reward`（Y），且只有 completed 可带 Y。host 的 inserted URL 列表不属于 package 返回值。

发现 URL 必须调用 `ctx.urls.submit/submit_many(UrlCandidate(..., feature_vector=X?))`：

1. canonicalize 并在 batch 内 first-item-wins 去重；
2. 以 response final URL 和有效 HTML base 解析相对链接；
3. 对每个 target URL 解析 target apex 和 current package；未知 apex 使用 Package 0；
4. 在同一个 worker 中执行 target `route(target_ctx, url).can_admit_url(url)`；
5. 只有 exact `True` 才创建未知 apex/full-domain/URL/state；`False` 不留下 provisional apex；
6. 按稳定 canonical identity 写入，并以输入顺序返回 typed `UrlSubmissionResult`；host `DirectUrls` 只为本次
   `inserted + X` 形成 private worker result；existing/duplicate 不重复前插，也不覆盖已有 X。

dispatcher 在 source COMMIT 前完成 private result 的有界编码校验，只有 known COMMIT 后 parent 才接收 URL + X。learning
service 预测并按 `topic-learning-policy` 中的 `0..1` 配置概率抽样；该概率属于训练采样策略，不属于 hard URL safety
policy。抽中项只把 URL + X 放进 bounded fast-feedback queue；X 不另存一份 pending
store。served prediction/confidence 第一版不随队列传递。rollback、COMMIT acknowledgment unknown、队列满或重启只丢快速训练机会，URL 仍由普通
ID sweep 执行。原始 DOM、无限文本和自由形状 `dict` 不得进入 URL 行、队列项或 worker result。

fast-feedback 目标页面 completed 且 known COMMIT 后，主流程才把队列中的 X 和 `page_reward(Y)` 交给 learning service；
它内部负责模型、calibration 和 checkpoint。缺 X/Y、其他 outcome 或结果不确定均不训练。

已存在 URL 仍经过目标 package admission，且不会被 submission 默认分数覆盖。显式 score update 使用
`score_version` CAS；冲突抛 `UrlScoreConflict`，访问或版本耗尽抛 `UrlStateAccessError`。当前 process URL 的
suppress/unsuppress 使用 settlement overlay；其他 URL 在当前 root transaction 中直接更新。

Package 0 提供默认 handler、no-fetch handler 和持久 exact/host/path-prefix/glob blacklist。blacklist 只定义
Package 0 的 route/admission 行为，不是网络防火墙。

## 抓取、归档与 Render

- 标准 fetch 返回普通 `FetchedResponse`；它不携带宿主可验证 provenance。package 可直接构造或修改它。
- 普通 fetch、process result 和 render result默认只存在于内存；不会隐式创建 URL、capture、Artifact、record 或 provenance。
- durable effect 只来自 package 明确调用 `ctx.urls`、`ctx.archive`、`ctx.store_artifact` 或数据库写入。
- Artifact 保存归档响应 body 的字节表示；Capture 表保存 URL、状态码、Content-Type、时间和 Artifact 关联。这里的字节是
  选定/后处理响应 body 的持久表示，不是包含 HTTP headers、传输分块或压缩 framing 的 packet-level 原始线流。
- Authoring 工具对 Artifact 做的字符集解码、文本搜索、JSON 投影或 HTML 提示都只是读取时的可选解释层，不修改也不替代
  已保存字节。只有声明为文本媒体类型且成功解码时才能使用文本/JSON 模式；任意字节通过 JSON 工具接口返回时可使用
  base64 作为无损传输编码，base64 不是归档格式。
- 默认 fetch observation 只有与 completed/skipped root transaction 一起 COMMIT 后才是持久事实；deferred、异常或
  rollback 不记录本次网络观察。package 绕过标准 helper 时平台不自动观察。
- `ctx.archive.store_response` 和 archive read 使用 `CaptureRef(kind, id)`。URL state 的
  `last_complete_get_capture_id` 只表示当前 URL graph 中已完整提交的 GET capture；公开时转换为 typed GET ref。
- Web 层在启动 worker 前验证 requested URL、capture kind+ID 和完整 capture graph 绑定；然后调用
  `route(ctx, url).render(ctx, url, capture)`。handler 必须返回 `RenderResult(body, media_type, status_code)`。
- `RenderContext` 的只读是 API convention。fully trusted code 可以绕过，平台不声称强制只读。
- archive replay 与 package render 使用独立 replay origin、CSP 和 `Cache-Control: no-store`；未命中不得回源。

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
  last_failure_at    NULL
  consecutive_failures
  last_error_text    NULL
  schedule_version
  last_settlement_token NULL
```

逻辑 identity 是 `(site_ai_package_id, apex_domain_id-or-NULL, task_name)`，NULL 以相等参与唯一约束。
package ID 是 code owner 的唯一来源；apex 只是可选 execution context。apex rebind 不转移或删除 task。

`prepare` 通过 `ctx.periodic.register/update/unregister/enable/disable` 管理 schedule；任务实现为
`def task(ctx) -> None`。scheduler 按 due plan ID 选择，以进程内 reservation、`schedule_version` CAS 和随机
settlement token 结算，不建立 durable lease。package inactive/updating 时保留排期但不 dispatch。

## Package Frontend

- 一个 package 最多注册一个全局唯一 frontend name 和一个相对 `static_root`；内部页面数量不限。
- 浏览器产物在 authoring 阶段构建并进入 candidate/review；请求期只读取 immutable materialized release，不运行构建。
- 非 revision URL 307 到 `/frontend/{name}/_rev/{revision}/...`。revision 绑定 accepted source、最终 registration
  和 materialized digest；旧 revision 只在有界 retention 内读取。
- 顶层 `_rev` 和 `_action` 是保留路径。静态服务必须拒绝 traversal、symlink escape 和 identity/digest mismatch。
- action 只接受严格 JSON typed request/result。Web 层从 manifest 绑定 identity，worker 再验证 currentness 后加载 exact
  source；stale revision 返回 409，已撤销/过期 locator 返回 410，状态不稳定返回 503。
- package frontend 第一阶段与 operator console 同源，因此其 JavaScript 拥有同源 cookie、localStorage 和 API 权限。
  部署必须依赖可信网络或外部认证，并为 action 提供 Origin、JSON Content-Type 和 CSRF 防护；name/revision 不是凭证。

## Source、审核、激活与删除

- Package 0 位于 `scripts/site_packages/0/`，跟随应用 deployment snapshot；workflow 不修改或删除它。
- 非零 accepted source 的真相是独立 bare Git 的 `refs/packages/<id>/accepted`；runtime release 是 immutable、可重建导出。
- candidate 位于 Git 外并由完整 tree digest sealed。静态检查、validation、人工 diff 和 accept 必须面对同一 digest。
- validation 在一个 disposable worker/root transaction 中执行 `prepare -> trial -> ROLLBACK`。外部和独立连接效果不可回滚。
- accept 冻结 reviewed commit/digest/predecessor；activation 只执行 `prepare`，并把 standard effects、frontend settlement
  与 package/apex/job CAS 放入同一 COMMIT。
- updating 停止新 process/render/periodic source dispatch、未 pin 的 cross-apex target 和 current static/action admission；
  已 pin predecessor/source/manifest 的 operation 可完成。因此 `prepare` 必须与在途 predecessor online-compatible。
- destructive schema/data migration、共享 SDK/Package 0 换代和 source/browser physical GC 只允许在集群 stop-new、
  drain/terminate 后的离线全局 barrier 中进行。
- 删除 package 先以数据库事务停止新 admission 并撤销 package-owned plan/frontend reachability，再清理治理事实；不自动
  删除或迁移 package 业务表。immutable source/browser bytes 只离线 GC。

## Authoring 与完成门

LLM 只参与离线 authoring、验证修复和审核，不参与在线路由。提示、guide、reference、tools 和 minimal/standard/full
模板只能教授本文件中的新契约。Prompt 应准确描述目标、必要契约、已有事实、工具能力和真实安全边界，不替模型规定
固定的取证/阅读/调用顺序，也不设置“必须先读持久证据才能 live fetch”“最多读取一个 guide/源码符号/知识主题”等没有
平台强制依据的流程门槛。只有真实 schema、权限、安全、资源和一致性约束可以写成强制规则；其余由模型依据任务选择。

已归档 body 不通过 MCP/JSON/base64 或逐 Artifact 临时文件交给模型。SQL 证据返回真实只读 packfile 名、Artifact
offset 和 Artifact size；模型自行使用 `pread`、流式程序、`mmap` 或其他本地工具读取原始 Artifact bytes。authoring
采用显式全库信任模式：模型可以查询全部应用表并读取全部 packfile 区间，包括其他 Apex、GET/POST request/response
Artifact 和无引用 tail；不实现按 Apex/Artifact 的区间投影或数据保密层。packfile 只读用于防误修改，不是权限边界。
详细候选架构与实验见 `docs/site-ai-authoring-cli-progressive-disclosure-plan.md`。

本项目所说的 authoring“防泄漏”专指评测污染：当轮模型不得看到前轮候选、前轮输出、评测报告、失败分析、调试日志、
因前轮结果形成的目标站点特异提示或补丁说明、私有验收答案、Git 历史和实验目录。它应看到当前正式候选版本在上线后
本来会拥有的完整能力，包括当前生产源码和通用文档、批准知识、全库数据、全部原 packfile、网络和系统工具。经审核
合入当前生产候选版本的通用改进属于真实产品能力，可以在后续轮次正常可见；禁止的是额外暴露改进过程和前轮答案。

脚本契约采用阶段化渐进披露：探索阶段只提供目标、SQL/packfile/live evidence 能力和决定门；模型选择生成后，宿主在
同一 conversation 中再开放 `AUTHORING.md`、candidate、SDK、hooks、示例、批准知识和净化生产源码。静态 validation
只检查 tree 和 contract shape，不是安全审查；task 数量、可选 apex、frontend 和业务合理性由作者决定。

目标代码和现行文档必须只保留一套入口：direct trusted runtime、`router.route -> handler`、typed SDK、package-owned
periodic/frontend 和 typed `CaptureRef`。不得保留旧入口、helper alias、双栈或 compatibility adapter。
