# 当前明确决策登记

本文只摘要已经确认且仍有效的决定。完整产品约束以 `requirements-and-framework.md` 为准，详细 Site-AI
流程以 `site-ai-package-sdk-design-and-execution-plan.md` 为准。

## Fresh 基线

- 项目尚未投入运行；只维护 PostgreSQL 18 和唯一 `0001_fresh_schema`，不做 upgrade、backfill、downgrade、双写或兼容读取。
- ProjectSecond、typed GET/POST capture identity、XXH3-128 URL digest、packed Artifact locator、无通用软删除和无普通 capture FK
  是当前持久化基线。
- browser-facing capture/Artifact ID 使用 canonical decimal string；capture identity 必须同时携带 kind。
- 不提供 WARC/WACZ、统一 record backend、编号 crawler、逐 trial history 或 package provenance。

## Trusted Package Runtime

- accepted package 是 fully trusted 应用代码，worker 使用应用 DSN、direct network、filesystem、internal imports 和 subprocess。
- 一个 worker 只执行一个 operation；disposable process 是状态清理/recovery 边界，不是权限或 hostile-code security boundary。
- standard context adapter 绑定 root transaction并提供 typed/canonical/CAS convenience；package 可以绕过。
- package 不提供 limits declaration；ordinary deadline、frame/result bound 和 reap policy 由应用配置所有，只用于可用性。
- root rollback 只撤销该 transaction 的数据库 effect；额外 connection、HTTP、file、process 和 sequence 不可回滚且不保证 exactly-once。

## Package Contract

- `router.py:route(ctx, url)` 返回 handler；handler 固定 `can_admit_url/process_url/render` typed surface。
- `lifecycle.py:prepare/trial` 是同步入口并返回 exact `None`；validation 执行 `prepare -> trial -> rollback`，activation 只执行 prepare。
- `periodic.py:TASKS` 和 `frontend.py:handle` 可选，二者直接执行而不经过 router。
- 不使用 manifest、强制基类、编号文件、codec binding 或逐文件状态；内部 tree 完全属于 package。
- public SDK facade 是 `site_package_sdk`，不保留旧 import、helper alias 或双入口。

## Frontier 与 Discovery

- frontier 只按 `get_urls.id ASC` sweep；score/topic/uncertainty 是 metadata，不参与已准入 URL 的选择。
- durable coordination 只有 sweep singleton 与 processing/suppression facts；queue、in-flight、fixed tail 和安全前缀留在 coordinator 内存。
- 不建立 per-URL lease、generation、operation marker、terminal row、额外 lane 或持久优先队列。
- `ctx.urls.submit_many` 在同一 worker 中对 target apex/current package 执行 `route + can_admit_url`；未知 apex 先由 Package 0 决策。
- URL score 使用 `score_version` typed CAS；当前 process URL 的 suppression 与 terminal processing 一起 CAS。

## Archive 与 Render

- 普通 fetch、handler/result 和 render 默认零内容持久化；只有显式 archive、Artifact、URL submission 或 SQL 写入产生 durable effect。
- `FetchedResponse` 是普通 direct object，不提供 host-verified provenance。
- 所有 SDK/package/API capture identity 使用 `CaptureRef(kind, id)`；公开 JSON ID 是无损十进制字符串。
- Web 在 package render 前验证 canonical URL + CaptureRef graph/binding；handler 返回 exact `RenderResult`。
- `RenderContext` read-only 是 API convention；replay/package render origin、CSP 和 iframe 才是 browser boundary。

## Periodic 与 Frontend

- `crawl_plans` 由 package 拥有，identity 是 `(package_id, apex_id-or-NULL, task_name)`；apex 只是可选 context，rebind 不转移 owner。
- periodic scheduler 使用 process-local reservation、schedule version 和 settlement token CAS，不建 durable lease。
- 一个 package 最多注册一个 frontend root；accepted source + frozen registration 产生 revision-addressed immutable browser release。
- static request 不执行 Python；action 使用 typed JSON，在 exact current manifest source 的 trusted worker 中执行。
- stale action 返回 409，已撤销/过期 locator 返回 410，COMMIT unknown 返回 indeterminate 且不自动重试。
- package frontend 第一阶段与 operator console 同源，因此拥有同源 browser 权限；部署依赖 trusted network/auth、Origin 与 CSRF 防护。

## Source、Activation 与删除

- Package 0 跟随主项目 immutable deployment snapshot；非零 source truth 是独立 bare Git accepted ref。
- candidate digest 绑定静态检查、dynamic validation、human diff 和 accept；runtime 只加载 immutable release。
- activation pin frozen reviewed commit/digest/predecessor，prepare effects、frontend settlement 与 package/apex/job CAS 同一 COMMIT。
- updating 阻止新 source dispatch，但已经 pin predecessor/source/manifest 的 operation 允许完成；prepare 必须 online-compatible。
- destructive migration、shared SDK/Package 0 换代和 source/browser physical GC 只在集群 stop-new + drain/terminate 的离线 barrier 中进行。
- package delete 撤销新 admission、plans/frontend reachability 和治理事实，不自动删除或迁移业务表。

## 维护规则

新决定先写入最高权威需求，必要时在本文摘要。失效决定直接删除，不在现行正文保留双栈。尚未证明的生产能力放入
`current-state-and-architecture-debt.md`，不能因存在接口或 test double 就标成完成。
