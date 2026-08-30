# 当前明确决策登记

本文只摘要已经确认且仍有效的决定。完整产品约束以 `requirements-and-framework.md` 为准；package/runtime 细化与
recovery matrix 见 `site-ai-package-runtime-contract.md`，Authoring 编写面见 `script-authoring.md`；
`site-ai-authoring-cli-progressive-disclosure-plan.md` 只保留历史实验记录。

## Fresh 基线

- 项目尚未投入运行；只维护 PostgreSQL 18 和唯一 `0001_fresh_schema`，不做 upgrade、backfill、downgrade、双写或兼容读取。
- ProjectSecond、typed GET/POST capture identity、XXH3-128 URL digest、packed Artifact locator、无通用软删除和无普通 capture FK
  是当前持久化基线。
- browser-facing capture/Artifact ID 使用 canonical decimal string；capture identity 必须同时携带 kind。
- 不提供 WARC/WACZ、统一 record backend、编号 crawler、逐 trial history 或 package provenance。

## Trusted Package Runtime

- current package 是 fully trusted 应用代码，worker 使用应用 DSN、direct network、filesystem、internal imports 和 subprocess。
- 一个 worker 只执行一个 operation；disposable process 是状态清理/recovery 边界，不是权限或 hostile-code security boundary。
- standard context adapter 绑定 root transaction并提供 typed/canonical/CAS convenience；package 可以绕过。
- package 不提供 limits declaration；ordinary deadline、frame/result bound 和 reap policy 由应用配置所有，只用于可用性。
- root rollback 只撤销该 transaction 的数据库 effect；额外 connection、HTTP、file、process 和 sequence 不可回滚且不保证 exactly-once。

## Package Contract

- `router.py:route(ctx, url)` 返回 handler；handler 固定 `can_admit_url/process_url/render` typed surface。
- `lifecycle.py:prepare/trial` 是同步入口并返回 exact `None`；validation 执行 `prepare -> trial -> rollback`，activation 只执行 prepare。
- `periodic.py:TASKS` 和 `frontend.py:handle` 可选，二者直接执行而不经过 router。
- 不使用通用manifest、强制基类、编号文件、codec binding或逐文件状态；内部文件布局完全属于package。唯一可选descriptor是只含
  `name/static_root`的strict`frontend.json`。
- public SDK facade 是 `site_package_sdk`，不保留旧 import、helper alias 或双入口。

## Frontier、Discovery 与主线二

- 主线二机制已进入 as-built；版本化 policy 当前仍为 disabled，所以 frontier 使用 pure-ID fallback，不能因代码存在就描述为
  active capability。真实数据、F0 与 Gate A–E 均未评估。
- 普通 frontier 继续按 ID 升序扫描，不建立持久优先队列；active mode 每轮由持久 `sweep_state.threshold_round` 对 URL urgency 做软门。
  cursor/start/fixed-tail/threshold/policy-version 在轮次开始时同事务冻结；同 version 重启续接复用，轮中不变化。
- URL urgency 综合 clamp 后的 `score/uncertainty`、成功完成次数、最近 processing/fetch 时间和固定 sweep time；网络/处理失败
  次数不进入公式；从未处理
  URL 使用最大 urgency。低于阈值只跳过本轮，不写 attempt、不 suppress。完整轮按 deadband 和变化上限调整下一轮阈值；恢复
  过的轮次不使用残缺内存统计调整一次。
- durable coordination 仍不建立 per-URL lease、operation marker、terminal row、持久 fast ticket、link sample/admission audit
  ledger 或 edge graph；queue、in-flight、安全前缀、fast frame 与 round counters 留在 coordinator 内存。
- 页面判断与链接判断分离：页面模型只由人工/LLM页面标签训练并服务于链接模型；HTML链接有 direct/一跳 expansion 两个独立
  head，资产使用独立 scorer。一跳 expansion 只聚合直接子页面 D，不递归使用 child expansion，也没有 `γ`。
- coordinator 主进程拥有唯一可变 learning singleton；disposable package worker 只通过只读 `ctx.learning` batch RPC预测，
  update/calibration/checkpoint 只在 target known COMMIT 后由主进程执行。
- 默认完整 discovery helper 每次调用只做一次 uniform-vs-history 概率分支；history 分支从
  `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 的最高非空类别等概率选一项，整个调用至多选择一个。文档/prompt要求每页一次
  批量调用，但 fully trusted package 多次调用时不建立全局强制状态机。
- 普通 learning admission 未通过但被默认 fast selector 选中的新 URL，与普通高分 URL 共用同一个 `DirectUrls` persist；已入表 URL
  再由普通 sweep软门决定本轮抓取。
- 一跳 parent frame 只保留到 selected child terminal outcome；direct/合格 strong expansion 或 prediction-top1 corrected weak
  expansion 结算后立即释放，不携带祖先链。
- `ctx.urls.submit_many` 仍在同一 worker 中对 target apex/current package 执行 `route + can_admit_url`；模型不能替代 canonical
  validity、target package admission 或显式 blacklist/suppression。
- 现有 score字段继续 SMALLINT；model/helper 写 `0..100`，公式读取时 clamp。URL score 使用 `score_version` typed CAS；页面
  `irrelevant` 不再自动等价于 suppression。
- 完整设计与机制实施状态、实际顺序偏差及证据缺口分别见 `learning-link-value-and-adaptive-frontier-design.md` 和对应 execution plan。

## Archive 与 Render

- 普通 fetch、handler/result 和 render 默认零内容持久化；只有显式 archive、Artifact、URL submission 或 SQL 写入产生 durable effect。
- `FetchedResponse` 是普通 direct object，不提供 host-verified provenance。
- 默认 selected canonical GET 的 success 随 terminal root COMMIT 写 standard-fetch attempted/success/status；transport failure
  用冻结四字段 baseline 的独立短事务写 attempted/error、清 status并保留历史 success。operation 同时异常时 processing/fetch
  failure 原子提交，caught failure 后 deferred 只写 fetch fact；其他网络调用不自动观察。
- 所有 SDK/package/API capture identity 使用 `CaptureRef(kind, id)`；公开 JSON ID 是无损十进制字符串。
- Web 在 package render 前验证 canonical URL + CaptureRef graph/binding；handler 返回 exact `RenderResult`。
- `RenderContext` read-only 是 API convention；replay/package render origin、CSP 和 iframe 才是 browser boundary。

## Periodic 与 Frontend

- `crawl_plans` 由 package 拥有，identity 是 `(package_id, apex_id-or-NULL, task_name)`；apex 只是可选 context，rebind 不转移 owner。
- periodic scheduler 使用 process-local reservation、schedule version 和 settlement token CAS，不建 durable lease。
- exact commit/deployment source根的可选strict`frontend.json`是唯一registration输入，缺失表示不注册；lifecycle没有
  `ctx.frontend.register/unregister`。非零package的DB current commit + 纯解析registration产生revision-addressed immutable browser
  directory，Package 0使用主应用deployment revision；不增加`llm_jobs` registration列，也不保存aggregate materialized tree digest。
- static request 不执行 Python；action 使用 typed JSON，在 exact current manifest source 的 trusted worker 中执行。
- stale action 返回 409，已撤销/过期 locator 返回 410，COMMIT unknown 返回 indeterminate 且不自动重试。
- package frontend 第一阶段与 operator console 同源，因此拥有同源 browser 权限；部署依赖 trusted network/auth、Origin 与 CSRF 防护。

## 自动 Authoring

- Prompt 保持站点无关，只追加结构化 apex/topic 输入；不得注入站点特异 `mission`、前轮候选、失败分析或私有验收答案。
- “防泄漏”只指跨轮评测污染，不指数据库、其他 Apex、packfile、代理池、源码、credential 或网络数据保密。
- Authoring LLM 是受信任的数据库管理主体，直接取得正式项目数据库的应用级完整 SQL能力。不得擅自收窄为只读、SELECT-only、
  Apex-scoped、round-local clone或 disposable database；SQL写入可以在代码审核和activation前永久生效，平台不提供通用回滚或清理。
- Artifact body 不通过 MCP/JSON/base64 或逐 Artifact 临时文件搬运；SQL返回真实packfile、offset和size，模型自行流式读取原始字节。
- 模型使用普通CLI、shell、Python、数据库客户端、真实网络和代理；正式generation不启动自定义Site-AI MCP。只有上游CLI物理上无法直接
  连接时才允许不改变权限的最小转发adapter，不保留旧tool broker、数据投影或无必要credential hiding。
- 探索阶段先给目标、证据能力与决定门；选择生成后在同一conversation中开放AUTHORING/SDK/candidate/reference/知识。
- Prompt不规定没有平台依据的固定工具顺序或阅读配额；最终动作由阶段化严格JSON表达。
- `src/aichiver/site_ai/template_tree/` 于 2026-08-28 经 owner 决定继续保留，作为 authoring 能力储备与可选 codec 格式参考（见 `docs/template-tree-codec-contract-reference.md`）。当前生产零调用方是已知且接受的状态，不作为死代码或待删项处理；后续接线另行决策，不由本条隐含。

## Source、Activation 与删除

- Package 0直接跟随主项目Git和应用deployment，从部署源码读取；没有Site-AI candidate、accepted ref、独立deployment、digest或
  runtime pointer。
- 非零package共用`packages.git`。`site_ai_packages.current_commit_oid`是当前运行revision的唯一业务真相；Git ref只保持object
  reachable，不存在moving accepted ref，也不存在runtime current pointer。
- candidate使用Git commit OID作为revision identity；`llm_jobs.candidate_commit_oid`、静态检查、dynamic validation、human diff和
  review CAS面对同一commit。删除`PackageTree`、candidate digest、tree digest、bytes snapshot和custom restore/export。
- Accept先确保commit、immutable revision ref和可重建runtime/frontend bytes可用，再在一个root transaction中运行frozen commit的
  `prepare`；prepare effects、`current_commit_oid`、纯解析frontend facts与package/apex/job CAS同一COMMIT。COMMIT unknown只重读DB。
- runtime export是`commit_oid`派生缓存；丢失时可从Git重建，不可反向成为source truth。
- updating阻止新source dispatch，但已经pin predecessor/source/manifest的operation允许完成；prepare必须online-compatible。
- destructive migration和shared SDK/Package 0换代只在集群stop-new + drain/terminate的离线barrier中进行；非零package的无引用Git object与runtime/frontend cache按DB reachability和maintenance grace在线清理。
- package delete撤销新admission、plans/frontend reachability、job、binding和package row，不自动删除或迁移业务表；不再清理accepted
  ref或runtime pointer，只清理失去DB reachability的job/revision ref和可重建cache。

## 维护规则

新决定先写入最高权威需求，必要时在本文摘要。失效决定直接删除，不在现行正文保留双栈。尚未证明的生产能力放入
`current-state-and-architecture-debt.md`，不能因存在接口或 test double 就标成完成。
