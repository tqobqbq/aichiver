# Operator Console 运维指南

本文说明当前单实例、单主题、无登录控制台的日常用法。界面文案固定为英文；部署、安全和数据语义
分别以 `docs/setup-local.md`、`docs/security.md` 和 `docs/persistence-principles.md` 为准。

## 访问与运行边界

先运行 `make frontend-build`，再启动 API。控制台位于 `APP_ORIGIN`，可直接打开以下七个稳定路径；
刷新、前进和后退不会丢失页面。系统没有用户、角色或管理员层，只应部署在可信网络。

浏览器隔离需要三个彼此不同的 origin：

- `APP_ORIGIN` 提供控制台和可分享的 replay wrapper；
- `REPLAY_ORIGIN` 只提供 iframe 内的存档 payload，不挂载控制台 API；
- `PACKAGE_RENDER_ORIGIN` 只提供 package render namespace，不挂载控制台或 replay API。

三个 origin 可以指向同一个 ASGI 进程和数据库，但不能合并为相同的 scheme/host/port。浏览器必须能解析并通过 HTTPS
访问这三个名称；反向代理必须原样保留 Host、scheme、raw path 和 query。

## 七个页面

| Path | 页面 | 日常用途 |
|---|---|---|
| `/overview` | Overview | execution、configured-disabled learning、governance、authoring 四平面 readiness，以及存储、frontier 和近期执行摘要 |
| `/archive` | Archive | 搜索 URL 身份、遍历完整 GET/POST 历史、查看 dossier、生成回放链接 |
| `/crawl` | Crawl | 手工 GET/POST、frontier retry/suppress、domain、crawl plan 和 execution trace |
| `/site-ai` | Site AI | apex current/pending/waiting、unfinished jobs、candidate diff/files、人工审核和 current package files |
| `/data` | Data | 表规模、列定义、存储估算和受控的服务端分页浏览 |
| `/review` | Review | 页面主题价值、术语候选、两类通用 capture 标签，以及 durable learning 状态 |
| `/settings` | Settings | 白名单运行参数的 default、override、active、pending 和 reset |

每页有独立 loading、empty、error、stale 和 retry 状态。顶栏 Auto refresh 只刷新当前页面的数据；手动
刷新也不会使其他页面的 query 失效。

Overview 不再用一个 Site-AI 状态覆盖全部能力。Execution 同时显示 runtime 与数据库/存储硬门；Learning 当前按 API slot
和版本化 policy 显示 disabled，这表示尚未激活而非代码机制不存在；Governance 独立显示 workflow/reconciler 和 package facts；
Authoring 独立显示 runtime、preflight 与 provider。
authoring unavailable 不应被解释为 current package 无法 render/process。

API 进程不是 coordinator，不取得 coordinator leadership，也不提供单步派发 URL 的 HTTP 入口。Frontier 与 periodic
执行由单独的 CLI coordinator 进程负责；`frontier-loop`、`periodic-run` 和 `run-topic` 竞争同一个 PostgreSQL session
advisory lock，所以同一数据库一次只能运行其中一个。控制台仍可读取队列，并执行 retry、suppress 和 plan 配置等管理操作。

## Archive 与离线回放

Archive 先搜索 URL identity，再按 cursor 加载其完整 capture 时间线。时间输入和普通 API 输出均使用
非负整数 Unix 秒；数据库实际保存从 `2026-08-01T00:00:00Z` 起算的 32 位 `ProjectSecond` 整秒，ORM/API
边界才转换为 aware UTC 时间或 Unix 秒；这些平台时间列不保存 `TIMESTAMPTZ`。

GET 分享地址为：

```text
{APP_ORIGIN}/render/{unix_second}/{canonical_wire_url}
```

目标秒不必精确命中。ordinary nearest 不加载该 URL 的完整历史：候选 SQL 对 `(url_id, id)` 复合索引做
左右两个有界 probe，最多返回两条，再按完成秒的绝对距离选择；等距选较早秒，同一秒内不承诺具体
capture ID。Timemap 和 Timegate 只含 GET；lookup profile 只验证边界与被选项，temporal coverage 也按
keyset page 加一条 lookahead 有界读取。完整 timeline 必须由调用方显式逐页取得，不存在单请求全量入口。

Capture 行没有独立 `started_at`/`finished_at`：界面时间从主键高位的 finished ProjectSecond 解码。主键低
24 位是 10 ms duration tick，可能因极少的主键冲突递增，只适合作为近似诊断值。
控制台把 Capture ID 当作十进制字符串透传和显示，不转换成 JavaScript `number`；GET/POST kind 是身份的
另一部分，不能只凭数值 ID 混合两表。

搜索、timeline 和 replay 都只使用同一 `canonical_wire_url` identity；UI 不发送 Unicode/percent legacy
候选，后端也不做 equivalent-row 聚合。canonical identity 未命中时显示空结果，而不是兼容猜测。

POST 没有可单独打开的分享页面。归档 JavaScript、fetch、XHR 或 form 发出 POST 时，REPLAY origin 按
规范 URL、Content-Type 和规范化后的完整 request bytes 查找历史 POST capture；不匹配就返回本站错误。
boundary 规范化算法以 `docs/persistence-principles.md` 为准；对 operator 可见的结果是：Archive/Data 中
持久 Content-Type 末尾的裸 `; boundary` marker 是内部持久身份，不应作为原始 HTTP header 手工发送；
无 marker 的正文保持原样，回放也只在 marker 存在时恢复项目固定 boundary。

HTML、CSS、module URL 和常见动态浏览器请求会被改写到 REPLAY origin，CSP 对遗漏面 fail closed。未抓取
资源显示本地缺失或失败，绝不会回源。外层 wrapper 与 payload origin 不同是该保证的一部分；package render
也必须留在第三个 origin，三个 origin 不能合并。

## Crawl

Manual Capture 支持 GET 与 POST。POST 需要显式 Content-Type 和 request body；结果会显示 capture 或
结构化失败原因。它是一次显式 archive capture，不从 frontier 选项。Frontier 列表支持稳定 cursor、retry 和带人工原因的 suppress。Domain、
Crawl Plans 和 Executions 各自分页；选中执行事实后可查看 capture trace。

Frontier 状态同时显示 persisted cursor 和 volatile cursor。后者是当前进程已经安全结算的前缀，可以暂时
领先前者；系统按批次或时间间隔刷盘，crash 后从 persisted cursor 重扫，并用本轮 processing attempt 时间跳过已提交
请求。数据库另持久本轮 `fixed_tail/threshold_round/urgency_policy_version`，但没有逐 URL completion marker 或 round number，
因此运维上应接受少量重复扫描，不应把两个
cursor 的短暂差值当成数据丢失。`get_urls.id`使用 sequence cache，ID gap也属正常；cursor是水位而非
已处理行数。

Frontier 行将 processing 与 standard fetch 分开显示。processing error表示 package operation 结算失败；fetch error只表示默认
`fetch-url` 对 selected canonical GET 的 transport failure。HTTP 4xx/5xx 是已取得 response，显示 HTTP status而不是 transport
error；其他 URL、POST、browser或package自建client不会自动写这些字段。Retry只清 processing eligibility，不抹掉历史
fetch/capture facts。

POST 是 fire-once 请求，不进入 GET sweep，也不会由框架自动重试。操作按钮处于 pending 时会禁用，
避免重复提交。

## Site AI

Site AI 页面以 apex 为入口，明确显示：

- current package：当前已提交 live binding；
- pending package：尚未激活的下一 binding；
- waiting：该 apex 是否有生成、验证、审核、发布或删除结算；
- unfinished jobs：operation、state、target、latest instruction、`candidate_commit_oid`、`claim_epoch`和更新时间；
- packages：`updating/active`、`current_commit_oid`、current/pending引用数和只读revision files。

Start workflow可以让LLM决定生成或复用，也可以针对已有非零package发起change/repair。Package 0不进入Site-AI修改或删除，
它直接随主应用Git/deployment更新。模型只写Git外candidate目录；宿主提交Git commit，模型不能直接修改job/revision ref或DB
`current_commit_oid`。

只有exact candidate commit完整validation成功的job进入人工审核。页面显示同一commit相对base/current revision的diff、candidate
files和validation summary。人工动作只有：

- Request changes：提交最新修改意见，保持 waiting，LLM 修改后重新完整验证；
- Reject：按 create/change/repair/recovery 分支删除新行或恢复/保持 package 状态；
- Accept：冻结candidate commit，纯解析根目录可选strict`frontend.json`，确保immutable revision ref和runtime/frontend cache可用，
  然后正式只运行`prepare`；成功时在同一DB COMMIT中更新`current_commit_oid`、冻结frontend facts并原子激活；
- Cancel：请求 workflow 可恢复地停止，不强杀后假装已经结算。

validation成功后若本轮产生可复用knowledge proposal，页面通过独立的inspect/promotion操作展示每个topic。人工必须核对并可编辑
目标path与通用内容，确认generic-knowledge attestation后逐项显式Promote；promotion以job、apex、candidate commit、review epoch、
proposal manifest和approved-file baseline做CAS。Accept只推进package activation，**绝不隐式promotion**；未晋升proposal在terminal cleanup中删除。

页面把当前job `claim_epoch`作为review epoch；审核请求同时携带`expected_candidate_commit_oid`和
`expected_review_epoch`。过时请求返回冲突；即使新审核轮复用相同commit，旧epoch也不能命中。人工等待期间不持有数据库
transaction或跨operation运行时锁。revision files只读，任何源码修改都必须形成新candidate commit并重新validation。

审核、修改和取消命令以job state、candidate commit和review epoch做CAS，每次只打开完成一次协调读取或写入所需的短
session/transaction。涉及Git、candidate或commit export的路径由job/package lock串行化并重新读取durable facts；模型运行和人工
等待不占用数据库transaction。Git ref只保持object reachable，不表示accepted/current；current revision只看DB。

Authoring LLM拥有正式数据库完整SQL。它在generation期间执行并提交的DDL/DML可能立即进入真实数据库，Reject、validation
rollback或Cancel不会自动撤销。Console必须把这一事实展示为受信Authoring操作边界，不得给operator造成“接受前无数据库effect”
的错觉。

Delete 对非零 package 建立可恢复 fence并为引用 apex选择 replacement；它不删除任何业务表。若部署中的
delete coordinator尚未通过 readiness/集成验证，UI/API应明确失败，不能退化成直接删除 package row。
删除请求的首个 fencing 事务只提交 durable intent，不等待可能由正在运行的 authoring process 持有的
asset lock；真正清理job/revision refs、candidate workspace和可重建runtime/frontend cache时才取得asset lock并重新复核delete fence。

## Data 与 Review

Data 默认使用 PostgreSQL planner estimate，不为大表自动执行精确 `COUNT(*)`。筛选、排序和 keyset
分页均在后端完成；credential 等敏感列遮蔽，artifact 正文不内联，也没有任意 SQL 控制台。当前唯一
数据库基线是 PostgreSQL 18，Capture 表不分区；控制台不提供旧版本或分区路由兼容层。

页面主题审核从最新完整 GET capture 的正文/DOM 生成有界 FeatureVector；浏览器不能提交或覆盖训练 X。
`strong/weak/irrelevant` 与 immutable X 一起 append 到 `topic_page_labels`，`abstain` 不建行。权威顺序固定为
human 高于 LLM，同级按 `(created_at, id)` 最新者生效；纠错永远追加新事实。训练重建只读每 URL 的权威
label/blob，不读取被标签回写后的 frontier score，因此不会发生 label leakage。

投影只更新当前 `D/E1/V`：strong 令 D/V 为 1；weak 的 D 为 0.4；irrelevant 的 D 为 0。已有 E1 时按
`V=1-(1-D)(1-E1)` 重算；E1 未知时 weak 只保证 V 不低于 0.4，irrelevant 保留旧 V。irrelevant 不等于
suppression，suppression 仍由 operator/package 独立拥有；weak/irrelevant 也不伪造新的 uncertainty。

页面卡显示 readable text、关键词、DOM evidence、page-direct mean/trust/disagreement 和当前 D/E1/V。
Blind mode 会隐藏模型提示；快捷键可提交 strong/weak/irrelevant/abstain，成功后本地前进到下一项。
历史明确展示 human/LLM provenance，并说明 correction 不会追溯撤销旧 link-head gradients。

Learning Status 只读取三个 family 的 committed manifest 与数据库 `SweepState`，显示 lineage、schema、
calibration、update/sample counts、threshold/fixed-tail/policy version。RPC latency、fast-lane size 和未 checkpoint
计数不进入该 API。exact-expansion/lower-bound/weak-expansion 尚无独立 durable receipt 时明确显示 unavailable，
不得以 live counter 或伪造的 0 代替。

通用 `human_labels` 现在只承载 Capture Quality 与 Search Relevance；旧 `link_importance` 已删除，链接学习
只接受由抓取结果产生的 bounded fast feedback，不提供人工 link-importance gold。通用标签仍 append-only，
当前值取 `(created_at, id)` 最新者。统一 record/extraction-quality subject 也已删除，不能恢复为 package 输出索引。

## Settings 生效方式

每项同时显示环境 default、数据库 override、当前 active 和等待生效的 pending。Reset 只删除 override，
回到环境 default。

`next-run` 参数在下一次对应操作边界读取：

- `default_request_timeout_seconds`；

该 fetch timeout 的当前校验上限为 165,600 秒（46 小时）；这是允许的配置上限，不是默认值，也不会
扩大 package operation 的执行预算。

以下参数修改后保持 pending，必须重启对应进程/组件：

- `crawl_workers`：crawl pool；
- `periodic_workers`：periodic task pool；
- `sweep_min_round_interval_seconds`：sweep runner；
- `learning_checkpoint_every_updates`：coordinator learning runtime。

连接串、密钥、artifact 路径、multipart boundary、host/port 和 authoring cgroup/run 配置只读且按需遮蔽，
必须通过环境配置并重启。固定 boundary 不写入 Content-Type codebook；codebook 只记录末尾裸 marker。但固定值存在于规范化
Artifact bytes，改变它仍会改变所有带 boundary 参数的持久请求和响应 Artifact 身份，不能在已有数据上
随意更换。

## 验证与排障

```bash
make test
make frontend-test
make frontend-build
make local-schema-drift-check
make local-readiness
```

常见问题：

- 根页面提示 frontend 未构建：运行 `make frontend-build` 后重启服务；
- replay wrapper 打开但 iframe 失败：核对 `APP_ORIGIN`/`REPLAY_ORIGIN`、DNS/TLS、Host 转发和 raw request-target 保留；
- archived resource 为 404：确认该 URL/capture/artifact 已持久化；系统不会用 live site 兜底；
- 设置显示 pending：按行内 restart target 重启对应服务；
- 审核返回409：candidate commit、review epoch或job state已变化，刷新job后重新决定；
- Site-AI job长时间不推进：检查workflow runner/reconciler、数据库`current_commit_oid`、Git job/revision refs、commit export、job
  claim/epoch和trusted worker结果；
- 表行数与预期略有差异：统计页显示 planner estimate，数据分页结果才是实际行事实。

当前挂载的精确 HTTP 面见 `docs/api-route-inventory.md`。
