# Operator Console 运维指南

控制台面向单实例、单主题部署，界面以英文为主，LLM 配置页和少量工作流提示使用中文并标注语言；没有用户或角色系统。启动、安全与持久化语义分别见
[本地启动](setup-local.md)、[安全边界](security.md)和[持久化原则](persistence-principles.md)。

## 访问与运行

运行 `make frontend-build` 后启动单 worker `serve`，在 `APP_ORIGIN` 访问控制台。一个 AppResources 同时拥有 HTTP、
常驻 frontier/periodic coordinator、workflow 和唯一 PackageRuntime；在线 CLI 通过 HTTP 使用这些资源。
服务启动先取得数据库 leadership，不能额外启动独立在线 coordinator。

浏览器只使用 `APP_ORIGIN` 一个地址：控制台、package frontend、回放与 package render 的 wrapper 都在其上；归档 payload
（`/replay/render/…`）和 package render 结果（`/package-render/…/document`）由同一地址提供，运行在 wrapper 的沙箱 iframe 内
（opaque origin，见[安全边界](security.md)）。部署应使用可信网络和反向代理认证，并保留 Host、scheme、raw path 与 query。

## 六个页面

| Path | 页面 | 用途 |
|---|---|---|
| `/overview` | Overview | Schema/execution readiness、共享 Runtime 与 Stop、页面模型学习指标、frontier 与 package 统计 |
| `/archive` | Archive | URL identity 搜索、所选 GET/POST identity 的完整 capture 历史和 replay 链接 |
| `/crawl` | Crawl | 手工抓取与回执、frontier retry/suppress、domain、黑名单解除和 crawl plan 管理 |
| `/site-ai` | Site AI | Apex binding、jobs、candidate 审核、package files、authoring policy 与 GLOBAL_NOTES 审核 |
| `/review` | Review | 页面主题审核、术语候选和 durable learning 状态 |
| `/llm-config` | LLM 配置 | CLI 命令模板、可复用配置、各场景候选顺序与生成类场景的会话/审核策略 |

## 读取、刷新与交互

顶栏 Refresh 与每 30 秒一次的 Auto refresh 都只重读当前挂载的 live 查询，不重算统计，也不使其他页面的缓存失效。
审核队列与 Current Label 不参加这个定时刷新，但仍响应手动 Refresh、Retry、标注、LLM batch 和 409 后的重读；
Learning Status 与术语候选继续参加定时刷新。绑定 exact commit 的源码、diff 和同参数命令预览不参加 live 刷新，
没有固定 commit 的 package 文件仍随当前部署读取。首次读取失败时仍可用相应 Retry 重试。

Live 只在本轮选中的全部查询都成功完成后更新；部分失败、暂停或取消都不会推进时间。
它不表示所有页面都已更新，也不是统计采样时间。刷新中按钮显示 busy；定时读取和 Live 变化不反复触发辅助技术播报。

Overview/Crawl 的规模统计共享最长 60 秒的展示缓存。Updated 显示服务端 `computed_at`，区块自己的 Refresh counts
发送 `refresh=true` 重读；顶栏 Refresh 和计时器仍可能取得同一缓存。调度、审核和发布判断不使用该缓存。
URL 规模使用 PostgreSQL 已有表统计估值，响应为 `frontier.estimated_total`；有值时显示 About N URLs，
尚无统计时为 null 并显示 URL estimate unavailable，不能当作零。Refresh counts 不触发 ANALYZE 或全表计数，
该时间只表示读到估值与控制表统计的时间，不表示估值刚被重新采样。suppressed/failed 汇总已删除，逐 URL 状态仍在 Crawl 显示。
package 统计仍精确按 ready / waiting / modifying / unavailable 分组，并提供 total、waiting_apex 与未完成 jobs 数。
完整 package 列表在 Site AI，不在 Overview 重复展示。
响应中的列表和统计字段固定存在；加载、失败和不可用状态单独显示，不把缺失数据显示为零。
Overview 的 runtime 来自唯一 AppResources；authoring preflight 不可用不表示已发布 package 无法执行。
Learning 面板显示实际模型状态、标注采样及首抓准入统计。模型参数由版本化 policy 加载。

初次读取失败显示错误与 Retry。后台读取失败保留缓存内容和未保存草稿，同时明确提示正在显示旧数据；缓存为空也会显示失败提示。
记录表格的 Retry 重读当前页；后台刷新失败保留该页缓存。源码和对话仍使用独立的 Load more，追加失败不会清空已加载条目。
422 校验数组显示字段路径和错误说明，不回显其中的提交值或校验上下文。错误通知保留到手动关闭，成功通知六秒后关闭。

侧栏换页更新标题、回到页面顶部并将焦点移到 h1；初次加载、重定向和浏览器前进/后退不强制移动焦点。
当前页面与列表选择具有可访问语义；Review 标签页的左右方向键只移动焦点，Enter 或 Space 才切换视图。
主题在页面绘制前按已保存选择或系统偏好确定，切换后保存在当前浏览器。

## 查看与停止脚本运行

Overview 的 Runtime 卡使用 `GET /api/readiness` 中唯一共享 Runtime 的权威快照，展示整体状态与运行列表，并为各 run 提供 Stop。
下列是 API 完整快照字段，不表示界面逐项展示了所有 Cell 明细或时长列。
`runtime.package_runtime` 直接就是快照，没有额外的 `available` 包装。缺少 AppResources 时返回 503、`detail="application is unavailable"`；
读取失败或 Runtime 不可用时明确显示错误或 unavailable，不能用零运行伪装成正常空闲；可重试读取。
`/health` 是不访问数据库的存活检查，返回 status/app，不是运行列表的数据源。

Overview 的 Page Model 卡读取同一快照的 `runtime.learning`：已学习的标注数、参照页数、关键词权重，以及最近 5 个标注区块
（每 200 条）的 random/audit log loss、verify 精度、漏报和误报。log loss 仍在下降表示模型还在学习，稳定不降的水平是页面特征
无法表达的部分；界面不展示逐页不确定性。

快照提供 `closed`、`cell_target`（空闲 Cell 的软 LRU 目标）、`active_count`、`blocked_package_ids`、`runs` 和 `cells`。
`active_count` 包含所有已接受、仍排队或运行的调用，也包括 lifecycle。每个 run 包含 `run_id`、`package_id`、`entry`、
`function_name`、`url`、`state`（`queued`/`running`）、`queue_seconds`、`execution_seconds`，以及 Cell `revision`、`pid`；
开始执行前 `execution_seconds` 为 null，分配 Cell 前 `revision`/`pid` 为 null。每个常驻 cell 包含 `package_id`、`revision`、`pid`、
`state`（`starting`/`idle`/`busy`）、已执行的 `calls` 及 `process_url_concurrency`。一次性 lifecycle Cell 不出现在 `cells` 中。
运行记录在调用清理后回收，常驻 Cell 由 LRU 或 drain 退役；不能将 run_id 当作持久任务或 exactly-once 凭据。

同一 package 的写入口按 FIFO 顺序启动，而不是一概串行执行：`router.process_url` 在声明的并发上限内运行，
periodic 与 frontend action 独占写执行；`router.render`、`admission.can_admit_url`、`frontend.read` 绕过这条写队列。
快照区分排队时长与执行时长，不能把等待当作脚本执行时间。Drain 将尚未启动的队列调用按 waiting/modifying 退回；
只有现有 writer 尚在排空时 reader 才可使用旧 Cell，排空完成后不再接受旧 Cell 读取。

停止指定运行使用 `POST /api/operator/scripts/{run_id}/cancel`，返回 `{"run_id":"…","stopped":true}`。
该请求等待宿主受管理操作结束、未提交事务回滚及资源清理完成。排队中的目标 run 直接移出队列；
运行中的任务若不响应取消，可能迫使共享 Cell 终止并一并取消其中的并发调用，其余排队调用改用新 Cell。
运行已经结束或不存在时 `stopped` 为 false。若提交已经先于停止获准，其已完成效果保留，
因此 `stopped: true` 不表示本次运行未提交或没有外部效果，也不承诺停止操作只影响同 Cell 中这一个调用。
运行状态和停止 API 直接使用共享 Runtime，不需要新增启动脚本的通用 HTTP 反射接口。

## 统一记录表格

Apex、Full domain、Frontier URL、归档 URL、Capture、Authoring job、Package 和 Crawl plan 使用同一 RecordTable：
固定表头、右侧纵向滚动条、必要时横向滚动、固定操作列、状态文字与颜色标记，以及底部首页／上一页／下一页和页码跳转。
每页可选 25、50、100 条，列表按 ID 倒序，Capture 按 Capture ID 倒序；同 ID 的 GET/POST 以 kind 确定顺序。
显示本页条数与范围，不执行全表 COUNT 来计算总页数。跳到空页仍可回到首页。

搜索提交到后端，默认 Exact match。ID 使用主键等值查询；完整域名按规范化 apex/subdomain 匹配；
完整 URL 使用域名、scheme、path digest 与 path 匹配，复用现有唯一索引。Package 还支持已注册前端名。
Contains 显式执行不区分大小写的字面子串匹配，`%`、`_` 不作为通配符；这种模式可能扫描更多行。
Job 可按任务、apex、package 或 conversation 查找，并独立按状态筛选；查询范围涵盖服务端记录。

连续翻页在上一页缓存可用时传递 next_cursor；直接跳页使用 `offset=(page-1)*limit`，数据库仅返回目标页及一条 lookahead。
GET/POST 混合列表使用统一的 ID 与 kind 游标位置，跳页后的下一页也从该位置继续。
搜索和每页条数变化均回到第一页，旧请求可取消。列表是实时视图，并发新增或删除后页码范围可能移动；深页 offset 跳转的成本也会增加。
各资源通过 columns、toolbar、actions 配置列与按钮，沿用原有审核、重试、状态更新和版本检查逻辑。

## Archive 与离线回放

Archive 按 URL 搜索 identity。完整 HTTP(S) URL 按 canonical scheme/host/path/query 精确匹配，fragment 忽略；
有效绝对 URL 未命中不会回退为模糊搜索。ID 与完整 hostname 也支持精确搜索；选择 Contains 可搜索路径片段或 `example.com/path`。
检索条件与选择保留在当前页面，不写入浏览器地址栏。初次打开即显示归档 URL 与全局 Capture 列表。

选择项由 `(capture_kind, url_id)` 唯一标识，历史请求与缓存也使用这个组合，而不是仅使用 URL 字符串。
一个选中项对应一条时间线：同 URL 的 GET 与 POST、不同 POST Content-Type identity 不混合显示；
同一 POST Content-Type identity 下不同 request body 的 capture 仍属于同一条完整历史。列表显示可读的 request Content-Type。
控制台通过 `GET /api/archive/captures` 浏览全局 Capture，选择 URL 后传入 `capture_kind`、`url_id` 限定完整历史。
该接口也可按 apex、Capture ID、URL、HTTP 状态与时间范围搜索；使用 opaque cursor 或 offset 分页。
不存在或没有 capture 的 identity 返回空列表；URL identity ID 是带符号 32 位整数，不应把负值误判为非法 ID。

选择 identity 时不把外层状态和时间条件带入其历史，Capture 表格可另行提交搜索。
Capture Detail 直接使用已加载的 Capture 条目，包括 `finished_at`、近似 `started_at` 和近似耗时 `duration_seconds`；
耗时来自 Capture ID 中的 duration tick，不用两个整秒时间戳相减来推断。不再调用已删除的 `GET /api/captures/{kind}/{id}`。
回放链接由所选 identity 和 capture 的事实构造。
Capture/Artifact ID 用十进制字符串传递，不能转成 JavaScript number；Capture identity 必须同时携带 get/post kind。

成功 GET capture 默认使用 `finished_at` 作为分享链接目标 Unix 秒，仍可手动编辑。输入只在 Enter/提交或失焦且值有效时应用，
逐字输入、空值或无效值不会反复重载 iframe 或替换上次有效的链接。切换 identity/capture 才重置这一回放选择。
失败的 GET capture 默认展示已存的错误而不加载 iframe；仍可明确提交目标秒尝试回放。分享地址为：

```text
{APP_ORIGIN}/render/{unix_second}/{canonical_wire_url}
```

目标秒不必精确命中。nearest lookup 使用有界前后候选，等距选较早秒；同秒不承诺具体 capture ID。
完整历史显式逐页读取；没有独立 Timemap/Timegate HTTP 端点。
URL 未命中就显示空结果，不猜测其他 Unicode/percent identity。

平台时间使用整秒；数据库保存从 `2026-08-01T00:00:00Z` 起算的 ProjectSecond，API 输出 Unix 秒。
Capture 完成时间由 ID 高位解码，低位 duration tick 只用于近似诊断，完整编码见持久化原则。

POST 没有独立分享页面。Replay 中的 POST 按 URL、Content-Type 和规范化 request bytes 查找历史 capture。
持久 Content-Type 末尾的裸 `; boundary` 是内部身份 marker，不应当作原始 HTTP header 发送。
HTML/CSS/module 和常见动态请求改写到本地址的 `/replay/render/`；缺失归档资源返回本地错误，不回源。

## Crawl 与调度

Manual Capture 经当前 package router 选择并执行 `process_url(request)`，完成显式 GET/POST；没有另一个“仅归档”开关。
完整 GET 与 frontier 共用完成记录、计数和自动生成判断。POST 需要 Content-Type 和 UTF-8 request body；GET 不带 body。
`POST /api/archive/captures` 接受的 POST body 按 UTF-8 编码后最多 1 MiB（1,048,576 字节），超出时在提交前返回 413。
提交后显示持久 request 回执，pending/running 时每 2.5 秒读取同一个 request 的状态，进入终态或离开页面后停止轮询，
不再提供 Check 按钮。终态回执在顶栏刷新时也保持冻结；缓存状态读取失败时保留回执，Retry 只重试状态 GET。
读取状态不会重新提交 GET/POST；提交及请求尚未结束时禁用重复提交，读取失败也不应靠再次提交来查询结果。
页面保留 capture、skipped 和失败结果及可用的 replay 链接。提交响应按最终回执保留 HTTP 错误状态：无更具体分类的业务
failed 为 502；已保存 failed 的 `failure_kind` 为 script、timeout、host、unexpected 时，分别为 502、504、503、500。
HTTP 先执行与 worker 先完成使用同一规则；即时意外异常仍向外传播。`settlement_failed` 返回 503，只有最终回执事务提交
成功后才能确认持久 request state 为 failed；遗留 running 重启后转为 indeterminate。结果不确定时须先核对状态，不能假定
没有外部效果，也不能自动重发请求。
POST 不进入 GET sweep，也不由框架自动重试；礼貌调度尚未获准的持久请求可保留为 pending，等待 `next_attempt_at`。
即使 `AICHIVER_BACKGROUND_CRAWL_ENABLED=false`，coordinator 仍运行显式 Capture retry 与 workflow 两条 lane，
不启动普通 frontier/sweep 与 periodic 调度；coordinator 活跃时 `running=true` 仍然有效。只重试确认 deferred 或尚未开始执行的
pending 请求，不自动重放 failed 或重启恢复为结果不确定的 POST。

Frontier 支持 cursor 分页、retry 和带原因的 suppression。Domain 可暂停或禁止；Crawl Plans 按 schedule version 更新
enabled，过时操作返回冲突，需要刷新。Retry 清理 processing eligibility，不抹掉历史 fetch/capture facts，
返回 `{url_id, queued}`，不承诺一定入队；列表也显示 `admitted=false`。Suppression 原因去除首尾空白后须为 1–120 字符，
非法请求体或分页 limit 返回 422。计划更新要求 `expected_schedule_version`，并至少修改 `enabled`、`interval_seconds` 或指定 `run_now: true`。
参数类型、范围、额外字段和显式空值由请求模型统一检查，错误返回 422；版本冲突仍返回 409。
Domain 状态更新只接受精确的 `active`、`paused`、`banned`，错误 JSON、额外字段、前后空白或大小写变体均返回 422。
Domain 与 package 列表不提供 status 过滤。Domain capture 响应不重复补入 domain 对象；capture 的时间字段为 `captured_at`（Unix 秒）。

Crawl 与 Site AI 都展示 apex 黑名单并提供解除操作，不新增拉黑按钮。黑名单阻止人工和自动重新发起生成，
Site AI 对被拉黑主域禁用 Start 和 repair。解除成功后刷新 domain 列表；失败时保留 blocked 状态并显示错误通知。
解除只删除黑名单成员关系，不自动重新生成或恢复以前的 package 绑定；domain 的 paused/banned 状态与黑名单是不同事实，不能互相替代。

新 URL 按分层 rank 和 ID 首抓，已处理 URL 按 ID 扫描复抓。两个队列共享 queued/in-flight 互斥状态。复抓持久化 cursor、开始时间、fixed tail、threshold 和策略，cursor 表示已安全完成的水位。

Package 先提交自身事务，调用处再用短事务结算 processing、apex 计数与自动 authoring 决策。两次提交之间崩溃可能重复执行，
不承诺 exactly-once。只有 completed/failed 增加对应 apex 计数；skipped/deferred/cancel 不消耗自动触发计数。

Processing 与 standard fetch 分开显示。默认 hook 只观察 selected canonical GET：HTTP 4xx/5xx 属于已取得 response，
transport failure 才是 fetch error。成功事实写在 package root transaction 内；受管理调用已确认的失败观察由宿主
独立保存，并用四字段 baseline CAS 防止覆盖较新的事实。同一次调用已确认提交的成功可以推进自身 baseline；
deferred 或超时宽限期收到失败观察时只结算 fetch facts。请求校验、quota 失败或普通取消不会被推断为 transport failure。
自建 HTTP client、其他 URL、POST 或 browser 调用不会自动产生同样的观察，详见[Runtime 合同](site-ai-package-runtime-contract.md)。

## Site AI 与审核

`/llm-config` 先展示 Codex CLI / Claude Code CLI 的新会话与 resume 命令模板，再编辑可复用配置。
每份配置包含名称、CLI 类型、可执行文件、model、effort、超时和逐项额外参数；effort 词表包含 `ultra`，
Claude 配置仍须显式填写 model/effort。命令预览只拼接参数，不运行模型，输出协议由宿主固定。
场景以 `generation` 表示生成类能力：只有生成/修复场景同时提供会话方式与审核策略，不再分别维护两套能力标志。
每个场景引用有序配置列表；保存后运行中任务的下一次 provider 调用立即读取新配置，无需重启或重建任务，已发出的调用不被改写。
限流、模型容量不足、临时服务/连接故障、调用超时、额度耗尽和模型不可用均在当前候选上进行指数退避重试。
每个候选首次调用之外最多重试 10 次（共 11 次调用），等待为 `60 × 1.5^(重试序号−1)` 秒。
重试耗尽后切换下一个候选，并重置重试次数和等待时间；鉴权失败、命令不存在、schema/输出错误及未识别的调用错误直接切换下一个候选。
最后一个候选沿用同一规则，尝试切换时没有下一个候选则以错误结束，不回到之前的候选。
重试受任务总 deadline 约束，取消可打断等待；每次调用仍受对应 profile 的超时约束。
这里统计应用层调用，CLI 内部网络重连另计。
未编辑的配置表单随最新服务端策略更新；已有草稿不会被后台读取覆盖，Discard 恢复最新服务端策略，保存失败保留草稿。
自动返修上限必须为非负安全整数，允许 0，不接受小数、负数或超出安全整数范围的值。

Codex 公共前缀仍由一个持久父会话初始化，每个页面通过同一 Codex 可执行文件的 App Server 创建独立临时分叉。
子会话按当前 thread/turn 的 `thread/tokenUsage/updated.last` 累加原生响应计数，重复通知去重；
`llm_usage` 记录 `native_response_usage`、响应数和 `first_response_usage`，可直接统计首个响应的缓存量与比例。
缺少计数标记 unavailable，中断或不完整计数标记 partial，不再扣减父会话计数来估算子会话成本。
旧实验的 `inherited_delta_unverified` 记录保留原口径，不能混入新的精确响应统计。
分叉支持附加参数 `--ephemeral`、`--enable`、`--disable`、`--strict-config` 和显式绕过沙箱参数；
不能映射到 App Server 的 exec 参数会明确报错，不静默忽略。普通生成与 resume 继续使用 exec。

生成和修复场景分别配置新会话或 resume。初始生成续接站点选择；普通返修续接候选的生成会话；新建手动修复和运行诊断
续接当前发布版本对应的最近生成/修复会话。会话选项只决定首次进入本流程时是否承接前一流程；本流程内的重试与候选切换统一优先续接当前会话。
CLI 命令或其额外参数改变、跨 CLI 或没有历史时，新建会话并保留代码与任务上下文。
每类生成/修复另选人工审核、LLM 审核或不审核。LLM 审核使用独立场景配置，只读审核已验证的 exact commit，
输出 accept/modify/reject。modify 自动返修、重新验证并重审，整个自动循环沿用最初选择的审核场景规则。
最多自动返修轮数及达到上限后转人工或停止均可配置；轮数持久化，重启不重置。
不审核会在 exact-commit validation 通过后进入 publishing，activation prepare 继续执行。
候选声明从其他生成包迁移主域时，任何场景都转人工审核。LLM 名额按严格优先级分配：运行故障修复（Package 0 最先）、
已有候选的返修与人工修复、Discovery、新生成；同级按任务 ID。

页面显示 apex 当前绑定、由 job 派生的 pending/waiting，以及统一 route_state。Domain 列表直接提供
`site_ai_package_has_writer` 与 `blacklisted`，ApexWorkflow 不为判断 writer 再读取 package 详情；黑名单主域的 route_state 为 unavailable。
package 展示 ready / waiting / modifying / unavailable、runtime_paused、has_writer、current revision 与引用数。
运行故障暂停属于整个包；有无域名参数的调度都读取相同状态。故障暂停且没有 writer 时仍允许人工发起修复。
任务详情提供 runtime_error 和 resolution；Discovery 的选择理由、拒绝或失败原因在临时目录清理后仍可读取。
候选声明附加主域绑定时，审核页逐项列出主域及其提交时所属的 package（新主域、package 0 或待迁移的生成包）；
发布时逐项核对，归属已变的项跳过并写入 resolution。
失败的 Discovery 可通过重新排队按钮继续。有目标 package 的可恢复 provider 错误或超时耗尽重试后保留候选工作区，
通过 resume 继续同一任务；保留原始任务、会话与已计费用，使用最新配置的新调用时限。界面根据服务端的
`allowed_actions`、`review_owner` 与 `resumable` 展示操作，不仅凭状态字符串猜测是否可审核或恢复。package 0 可以原位修复，不允许删除。

排队等待与修改阶段见[发布流程](rollout.md)。只有已经开始的业务调用继续；排队调用退回，
取消任务先等待生成进程退出再释放阻塞。重启按持久 job 阶段恢复，不依赖另一份 inactive 标志。

`review_owner=automatic` 时由 LLM 独占审核，页面显示审核中且只提供 Cancel，不提供 Accept、Reject 或 Request changes；
此时人工 review 请求立即返回 409。只有审核权转为 `human`（例如自动返修达到上限后按策略转人工）才开放人工审核。
人工审核浏览同一个已验证 commit 的 diff、files 和结果，请求同时携带 candidate commit 与 review epoch。

待审核任务的「候选前端与试运行」支持启动可交互的候选前端。宿主对包含 PostgreSQL、归档、
package 资源和源码仓库的同一个 Btrfs 子卷创建原子可写快照，在独立 PostgreSQL 与运行进程中执行 `prepare → trial`。
未变化的数据块共享，分支不再执行整库导出恢复或全量文件复制。正式环境的后续写入不自动同步到分支。
部署与容量管理见 [writable-snapshots.md](writable-snapshots.md)。
这次试运行的业务 SQL 提交到副本，页面可以查询和修改试运行结果；正式数据库、路由和学习状态不变。
审核前的常规宿主验证仍然回滚业务 SQL，审核通过后的正式发布仍只执行 `prepare`。

审核页显示本次试运行的阶段、SDK 调用、耗时、错误位置，并提供内嵌页面与新标签页入口。
预览地址走现有控制台端口；候选脚本的前端 API 代理到该副本，页面采用独立浏览器 origin，不能调用正式控制台 API。
预览不启动后台爬取、LLM 或定时任务，但 `trial` 与前端动作可以按脚本逻辑访问真实源站。
候选 commit / 审核 epoch 变化或审核结束后，旧预览立即不可访问，后台至迟 30 秒回收；
30 分钟无访问、手动停止或服务重启也会释放副本；异常终止后根据持久化记录清理进程与子卷。
审核页显示创建耗时、引用量、独占量与独占上限，不通过遍历全部归档计算空间。
试运行报告与进程日志保留在 authoring audit 的 `review-previews/` 中。
这是一轮新的快照试运行，不能把其结果冒充提交时的历史验证；源站内容变化或外部请求失败会独立显示。

diff 比较 exact Git 源码，仅读取变化对象；符号链接展示目标路径，子模块引用展示 commit OID，不读取子仓库。
源码文件浏览和运行仍使用该 commit 的导出目录，因此 `export-ignore` / `export-subst` 只影响导出结果，不改变 Git diff 的内容。

文本文件显示逐行 diff；二进制文件显示新增、修改或删除摘要、文件路径及旧/新字节数，不在 diff 中展开完整 base64 内容。
源码浏览中的二进制文件只返回路径、大小、执行位和 revision 等元信息，不再传输或展示 base64 正文。
候选源码和 diff 请求由服务端绑定所请求的 exact commit，不匹配返回 409；浏览器不重复检查 candidate commit 回显或宿主整数字段。
package 路径不接收请求 commit，仍须核对各页 revision，避免将不同部署的内容拼在一起；固定 commit 的候选内容与随部署变化的包文件不能共用刷新语义。
文本和 diff 的字节长度在收到新响应时检查一次，不重新编码旧页；仍检查页连续性、进度、边界、重复文件路径和 diff base 一致性。
源码分页由 offset、总量及本页文件数或 content_bytes 推导后续位置，不重复传递 has_more / next_offset。
发布包源码的 Retry 先刷新 package 元数据，若 revision 已变则读取新版本，不反复重试过时版本；追加页 Retry 仍只重试该页。
活跃任务（含自动审核）的快速轮询由任务列表统一负责；相同结果不触发域名、package 或 GLOBAL_NOTES 的关联刷新。
选中任务的详情请求只提供 `runtime_error` 诊断，不覆盖列表中的状态、审核权或操作；它没有独立轮询，也不参加顶栏计时器，
只在选择、任务事实变化或手动 Refresh 时重读。任务切换会清空上一任务的修改指令；任务从列表移除后不残留旧选择或诊断。
这属于运维控制台，不影响生成 package 的 frontend 或归档网页。

- Request changes：继续修改并重新完整验证，保持 drain；
- Reject：保留原 current，清理 pending/waiting；已有 current 仅在没有运行故障暂停时恢复 active；
- Accept：允许尚未加载完整 diff 时确认接受，界面明确提示未加载内容；进入 publishing，从该 commit 正式 prepare，并在同一事务发布 current/binding/job/frontend/periodic facts；
- Cancel：停止生成并等待退出后结算；publishing 时不能取消。

过时请求返回 409。源码文件只读；修改必须形成 candidate commit 并重新验证。失败、拒绝或取消的新 package 若没有 current，
保持 inactive；终态 job 保留，临时 refs/workspace 清理。详细 COMMIT 确认丢失处理以发布流程为准。
候选 diff、文件列表和当前选中文件正文的读取、后台重读、追加页或内容拼接校验只要仍有错误，就展示对应错误并禁用 Accept；
缓存内容仍可查看，但不能凭旧内容越过错误门槛。允许尚未加载完整 diff 的确认不等于允许忽略错误，也不放宽服务端的 commit/epoch 绑定与发布验证。

运行错误会立即暂停站点并交给 LLM 诊断，失败、拒绝或取消不解除故障暂停。LLM 可提交修复供审核，或在未提交候选时
明确给出原版继续的依据；后者只恢复原 current，不发布候选修改。Package 0 的未知错误先累计，首次待处理错误满一小时后
按批次诊断；收集期间继续运行，诊断 writer 开始后共享 Package 0 会 drain，影响其全部绑定站点。修复原位发布到同一 Package 0，
沿用候选验证、审核和激活流程，不因一次错误自动建立专用 package。

模型按支持的 authoring 流程编辑 candidate，由宿主提交 Git 和激活。Authoring LLM 同时拥有正式数据库完整 SQL；
它在生成期间直接提交的 DDL/DML 不会被 Reject、Cancel 或 validation rollback 自动撤销。

删除是同步操作，共用 drain。Package 0、current/pending apex 引用、enabled plan 或未完成 job 都会阻止删除。
必须先解除引用；删除不会自动选择 replacement，也不会删除或推测 package 业务表。

## Authoring policy 与 GLOBAL_NOTES

Site AI 的 Authoring policy 可调整 success/failure 权重、自动触发 thresholds 和 GLOBAL_NOTES AUTO/MANUAL。
thresholds 在 API 和数据库中为严格递增的正 32 位整数数组，界面仍使用逗号分隔编辑；空输入提交 `[]`。
空 thresholds 关闭基于计数的自动 authoring，不关闭运行错误诊断；手工 workflow 与运行错误诊断不消耗自动次数，
阈值触发的自动失败或拒绝也不返还已消耗次数。

正式 GLOBAL_NOTES 是独立的共享文件：AUTO 在每 turn 结束后直接原子更新，随后验证或 provider 失败不会撤销；
MANUAL 展示独立 diff，由 Approve notes 或 Reject notes 决定。Package Accept 不隐式接受 notes。
不使用旧 proposal topic、manifest digest 或 promotion 流程。GLOBAL_NOTES 不另设无条件快速轮询；任务事实变化、顶栏刷新、
审核操作和 revision 冲突会触发重读，Approve/Reject 保留 `expected_revision` 冲突检查。

主线三实验的复杂 notes 控制器只属于 `local_experiments/site_ai/`：原始 round notes 不自动成为下一轮输入，
实验控制 LLM 依据证据维护共享 baseline。它与正式 AUTO/MANUAL 分开。

通用运行配置通过 `.env.local` 和部署配置管理；控制台没有通用 Settings 或任意 SQL 页面。
生产 authoring 每次调用读取 `/llm-config` 保存的最新配置，无需重启；实验在 round 开始前冻结输入和执行策略。

## 页面主题审核

同一 Review 页面内切换标签页保留 Blind、已审核 URL 集合、当前选择、batch cursor 与进行中的操作；
非当前视图仍卸载，不把视图切换当作重新开始一轮审核。
审核队列只返回每项的 `url_id` 与 `url`，不在列表中重复传输正文和预测。当前卡片通过
`/api/topic-review/labels/{url_id}` 读取标签、capture 证据与预测，与 Current Label 共用同一详情缓存，只预取下一条。
队列与详情不随顶栏的 30 秒计时器重读；手动 Refresh、Retry、标注、LLM batch 和 409 仍会刷新相应事实。
人工保存成功后只更新提交时 URL 的标签缓存并立即释放按钮，关联队列在后台更新；刷新完成前其他条目可能短暂保留旧分数，
不阻塞下一次人工操作。409 同样只重读提交时 URL 的证据，不因等待期间切换选择而改用另一个目标。

页面审核从最新完整 GET capture 的正文/DOM 生成有界 FeatureVector，浏览器不能替换训练 X。
direct 的 `strong/weak/irrelevant` 与 discovery 判断按 URL 保存当前标签。队列卡片上的 `abstain + unknown` 是纯前端跳过：
不发送标签 POST、不写标签或更新状态，但仍把该 URL 选入 Current Label。Current Label 中这个组合也是 no-op，保存按钮禁用。
direct 为 abstain、discovery 已知时仍保存 discovery 标签，direct 不作为页面训练目标。训练特征在当次反馈中消费。
LLM 标注审计单独保存到 package store 状态目录的 `label-usage.jsonl`，可从 `/api/topic-review/llm-labels/usage` 分页导出：包括 request/Capture 身份、
每次标注作为单轮 exec 发送的完整输入（规则、主题词与页面文本）、每次尝试的原始返回（先于 JSON/schema 校验）、模型配置、解析结果、归一化判断与原因、用量，
以及保存成功、过期 Capture、无训练目标或取消等最终处置。重试同样新开会话，不续接失败的会话。
截断文本不能证明全页不相关或无有用链接，相应负判断降为 abstain/unknown；保留原始判断但不把它当作训练真值。
实验需在清空运行目录前把日志和关联 Capture 证据归档到该轮实验目录，历史审计不自动进入下一轮训练。
当前 Capture 已有人工标签时，晚到或复用的 LLM 结果在锁内丢弃并记为 `human_label_current`，不能覆盖这次人工判断；
新 Capture 的有效 LLM 标签仍可替换旧标签。有效分类随提交进入在线学习，不追溯撤销旧梯度。当前标签给 URL 的调度 score 使用 strong=1、weak=0.4、irrelevant=0；训练页面相关概率时 strong 和 weak 均作正例。仅 discovery 标签时保留既有 score。

卡片提供 readable text、DOM evidence、关键词、页面预测和当前分数。Blind mode 保留原始内容证据，隐藏已有判断及预测提示。
详情首次读取尚未完成或最近一次读取失败时，所有标注操作与快捷键禁用，即使仍可查看缓存也不例外；成功读取但证据不完整时，只允许队列上的本地 abstain 跳过。
队列快捷键为 `1/S` strong、`2/W` weak、`3/I` irrelevant、`4/A` abstain；保存中、带修饰键或长按重复事件时不生效。
焦点位于 input、textarea、contenteditable 或任何 select 时也不触发快捷键，避免原生下拉选择或 Current Label 编辑误写队列标签。

人工保存请求仅提交 `url_id`、必填的 `observed_capture_id`、`label` 和 `discovery`；真实 provenance 由服务端构造，
不构造或展示恒定 confidence、空 reason codes 和摘录。capture ID 是保存时核对的乐观锁，不能用新证据保存旧判断；
409 后重新读取证据再决定。当前标签直接以 `url_id` 标识，无独立 label ID；可直接更正，旧标签不保留。
人工标签、LLM batch 和术语决定使用严格请求模型；
错误字段或类型返回 422，数组或对象等错误输入不会进入业务处理。

术语决定接受 `pin/veto/clear`；人工 pin 的词和后续标签证据达标的自动候选作为主题关键词启用（链接文本或 URL 命中即准入，
并计入页面 keyword score），veto 的词不启用；启用词受 matcher 容量约束，pin 优先。
列表返回全部人工决定，包括已无证据的词；`limit` 只限制自动候选，按证据强弱排序。
页面分别显示人工决定数与已显示/总自动候选数（`candidate_total`），不提供搜索。
八项词项统计都按两位小数显示；一项决定及其后续刷新完成前，所有术语行的操作都保持禁用。

Learning Status 读取服务已加载的 policy、各 head 持久 checkpoint header 和 SweepState，显示 lineage/schema/calibration、计数和
持久 sweep 事实，水位使用 `persisted_cursor`。Checkpoint 区分 committed/missing/invalid，并显示 policy 错误。
页面预测读取 live learning runtime，与这个只读 checkpoint 摘要的 status 接口不同。
实时队列大小、Pipe 请求延迟及未 checkpoint 的 update count 不进入该 API；缺失 evidence 明确 unavailable。
控制台不提供在线 link-head reset，也不提供人工 link-importance gold。

审核页的 Run LLM batch 手动调用 `/api/topic-review/llm-labels/batch`，每批最多检查 25 个尚无标签的候选。
同一服务已有 batch 运行时，新 batch 请求返回 409；批内某页的 Capture 在模型返回前变化时只跳过该页，继续处理其他候选。
页面分别显示六类结果：已保存、abstain、保留人工标签、缺少证据、超出输入上限、证据已变化。
有后续候选时由 Continue LLM batch 携带 opaque cursor 继续，也可重置扫描。
不会自动运行下一批。每个已保存标签独立提交，后续调用失败不撤销此前标签，页面会刷新已提交结果。

AppResources 组装页面 provider，手动标注与自动标注分别读取对应场景的最新配置和候选顺序，复用同一 CLI 执行器与本机登录；
没有可用 topic vocabulary 时不构造 provider，API 返回 503。模型失败或无效输出返回错误，不写成 irrelevant；
缺少证据时不调用模型。Term Candidates 主列表只显示有后续正负区分证据的词和人工决定；未达门槛的提案单独折叠。
新词仅由有效正例标签提出，优先完整引用标题和完整词单元；发现当次不进入后续命中/曝光。
自动候选要求后续正例命中至少2次，且提升度（后续正例命中率的Wilson下界除以参照样本命中率的Wilson上界）不低于100；无关标注不参与。
界面显示来源、发现次数、后续正例命中/曝光与比例、参照命中/页数及提升度，尚无数据时显示No data；参照命中只统计到判定所需为止，常见词显示的是封顶值。人工仍使用pin/veto/clear调整。
自动候选在界面标为 Enabled：它与 pin 的词一起进入发布的关键词快照，下一次 package 调用起生效。

术语标签独立于页面分类模型。同 Capture 仅首次持久化结果为有效分类时计入术语证据；其他 Capture 或 URL 的重复正文可以分别贡献观察。

自动标注按 warm-up、value、random、audit 抽样，有界 FIFO 使用 LLM 配置中的实时并发限额。队列满时丢弃本次入队；停机时释放尚未处理的样本。人工优先级在派发和写入时核对。

## 检查与排障

```bash
make test
make frontend-test
make frontend-build
make local-gate
make local-readiness
```

Frontend 未构建时先运行 build；replay iframe 失败时核对代理是否原样转发 Host、raw path 与 query；归档资源 404 时核对 Capture/Artifact。
Site AI 审核 409 时刷新 job，核对审核权、candidate commit 与 review epoch 后重新决定；页面主题标注 409 时重新读取当前 Capture 证据，
不能直接重放旧判断。Job 不推进时查看共享 coordinator/workflow 状态、authoring preflight、current commit、
claim epoch 与 source export；不要依靠目录 mtime 猜测成功。

准确 HTTP 路径见 [API 路由清单](api-route-inventory.md)；它只列出已挂载的方法与路径，不表示功能已接通。
产品化检查边界见[本地产品化检查](productization-readiness.md)。
