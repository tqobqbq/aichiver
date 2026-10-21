# Operator Console 运维指南

控制台面向单实例、单主题部署，界面使用英文，没有用户或角色系统。启动、安全与持久化语义分别见
[本地启动](setup-local.md)、[安全边界](security.md)和[持久化原则](persistence-principles.md)。

## 访问与运行

运行 `make frontend-build` 后启动单 worker `serve`，在 `APP_ORIGIN` 访问控制台。一个 AppResources 同时拥有 HTTP、
常驻 frontier/periodic coordinator、workflow 和唯一 PackageRuntime；在线 CLI 通过 HTTP 使用这些资源。
服务启动先取得数据库 leadership，不能额外启动独立在线 coordinator。

浏览器使用三个不同的 origin：

- `APP_ORIGIN`：控制台、package frontend 和分享 replay wrapper；
- `REPLAY_ORIGIN`：iframe 内的归档 payload；
- `PACKAGE_RENDER_ORIGIN`：package render namespace。

它们可以指向同一 ASGI 进程，但任意两个 origin 的 scheme/host/port 组合必须不同。部署应使用可信网络和反向代理认证，并保留 Host、scheme、
raw path 与 query。三个 origin 的 DNS/TLS 配置见启动文档。

## 五个页面

| Path | 页面 | 用途 |
|---|---|---|
| `/overview` | Overview | Schema/execution readiness、共享 Runtime 状态、frontier 与 package 摘要 |
| `/archive` | Archive | URL identity 搜索、GET/POST capture 历史和 replay 链接 |
| `/crawl` | Crawl | 手工抓取、frontier retry/suppress、domain 和 crawl plan 管理 |
| `/site-ai` | Site AI | Apex binding、jobs、candidate 审核、package files、authoring policy 与 GLOBAL_NOTES 审核 |
| `/review` | Review | 页面主题审核、术语候选和 durable learning 状态 |
| `/llm-config` | LLM 配置 | CLI 命令模板、可复用配置、各场景候选顺序与会话/审核策略 |

顶栏 Auto refresh 每 30 秒刷新当前页面的数据；页面分别处理 loading、empty、error 和 retry。
Overview/Crawl 的规模统计共享最长 60 秒的展示缓存，显示采样时刻并可显式刷新；调度、审核和发布判断不使用该缓存。
响应中的列表和统计字段固定存在；Overview 的加载或失败状态单独显示，不把缺失数据显示为零。
Overview 的 runtime 来自唯一 AppResources；authoring preflight 不可用不表示已发布 package 无法执行。
Learning 的 policy 仍为 disabled，不能把机制存在或 checkpoint 缺失显示为已训练。

## 查看与停止脚本运行

`GET /health` 的 `runtime.package_runtime` 提供 `cell_target`、`active_count`、`blocked_package_ids`、`runs` 和 `cells`。
每个 run 是一次已接受调用，包含 `run_id`、`package_id`、`entry`、`state`（`queued`/`running`）以及执行它的
Cell `revision`、`pid`；同一 package 的调用按 FIFO 串行，排队中的 run 尚无 pid。每个 cell 包含 `package_id`、
`revision`、`pid`、`state`（`starting`/`idle`/`busy`）和已执行的 `calls`。运行记录在调用清理后回收，Cell 由 LRU
或 drain 退役，不能将 run_id 当作持久任务或 exactly-once 凭据。

停止指定运行使用 `POST /api/operator/scripts/{run_id}/cancel`，返回 `{"run_id":"…","stopped":true}`。
该请求等待宿主受管理操作结束、未提交事务回滚及资源清理完成；只停止指定 run。排队中的 run 直接移出队列；
运行中的 run 必要时终止其 Cell，同 package 后续调用使用新 Cell。运行已经结束或不存在时 `stopped` 为 false。
若提交已经先于停止获准，其已完成效果保留，因此 `stopped: true` 不表示本次运行未提交或没有外部效果。
运行状态和停止 API 直接使用共享 Runtime，不需要新增启动脚本的通用 HTTP 反射接口。

## Archive 与离线回放

Archive 按 canonical URL identity 搜索，再用 cursor 分页读取 capture 历史。Capture/Artifact ID 用十进制字符串传递，
不能转成 JavaScript number；Capture identity 必须同时携带 get/post kind。

GET 分享地址为：

```text
{APP_ORIGIN}/render/{unix_second}/{canonical_wire_url}
```

目标秒不必精确命中。nearest lookup 使用有界前后候选，等距选较早秒；同秒不承诺具体 capture ID。
完整历史经 `/api/archive/history` 显式逐页读取；没有独立 Timemap/Timegate HTTP 端点。
URL 未命中就显示空结果，不猜测其他 Unicode/percent identity。

平台时间使用整秒；数据库保存从 `2026-08-01T00:00:00Z` 起算的 ProjectSecond，API 输出 Unix 秒。
Capture 完成时间由 ID 高位解码，低位 duration tick 只用于近似诊断，完整编码见持久化原则。

POST 没有独立分享页面。Replay 中的 POST 按 URL、Content-Type 和规范化 request bytes 查找历史 capture。
持久 Content-Type 末尾的裸 `; boundary` 是内部身份 marker，不应当作原始 HTTP header 发送。
HTML/CSS/module 和常见动态请求改写到 REPLAY origin；缺失归档资源返回本地错误，不回源。

## Crawl 与调度

Manual Capture 经当前 package router 选择并执行 `process_url(request, analyze=True)`，完成显式 GET/POST；可选择仅归档模式。完整 GET 与 frontier 共用完成记录、计数和自动生成判断。POST 需要 Content-Type
和 UTF-8 request body；GET 不带 body。页面显示返回的 capture、skipped 或失败结果，按钮 pending 时禁用重复提交。
POST 不进入 GET sweep，也不由框架自动重试。

Frontier 支持 cursor 分页、retry 和带原因的 suppression。Domain 可暂停或禁止；Crawl Plans 按 schedule version 更新
enabled，过时操作返回冲突，需要刷新。Retry 清理 processing eligibility，不抹掉历史 fetch/capture facts。
计划更新要求 `expected_schedule_version`，并至少修改 `enabled`、`interval_seconds` 或指定 `run_now: true`。
参数类型、范围、额外字段和显式空值由请求模型统一检查，错误返回 422；版本冲突仍返回 409。
Domain capture 列表的时间字段统一为 `captured_at`（Unix 秒）。

普通 URL 按 ID 扫描后进入同一内存 deque 右端，fast feedback 从左端进入，统一从左端取出；queued/in-flight URL 互斥。
持久 sweep 保存 cursor、start、fixed tail、threshold 和结构化 `urgency_policy_state`。cursor 是水位而非已处理行数，
ID gap 与重启后的少量重扫均正常；进程内 safe prefix 可以领先已刷盘 cursor。

Package 先提交自身事务，调用处再用短事务结算 processing、apex 计数与自动 authoring 决策。两次提交之间崩溃可能重复执行，
不承诺 exactly-once。只有 completed/failed 增加对应 apex 计数；skipped/deferred/cancel 不消耗自动触发计数。

Processing 与 standard fetch 分开显示。默认 hook 只观察 selected canonical GET：HTTP 4xx/5xx 属于已取得 response，
transport failure 才是 fetch error。成功事实写在 package root transaction 内；受管理调用已确认的失败观察由宿主
独立保存，并用四字段 baseline CAS 防止覆盖较新的事实。同一次调用已确认提交的成功可以推进自身 baseline；
deferred 或超时宽限期收到失败观察时只结算 fetch facts。请求校验、quota 失败或普通取消不会被推断为 transport failure。
自建 HTTP client、其他 URL、POST 或 browser 调用不会自动产生同样的观察，详见[Runtime 合同](site-ai-package-runtime-contract.md)。

## Site AI 与审核

`/llm-config` 先展示 Codex CLI / Claude Code CLI 的新会话与 resume 命令模板，再编辑可复用配置。
每份配置包含名称、CLI 类型、可执行文件、model、effort、超时和逐项额外参数；命令预览只拼接参数，不运行模型。
输出协议由宿主固定。每个场景引用有序配置列表，保存后运行中任务的下一次 provider 调用立即读取新配置。
只有额度不足、限流、模型不可用、服务不可用会顺延；鉴权失败、命令不存在、超时、无效输出等终止调用。

Codex 公共前缀仍由一个持久父会话初始化，每个页面通过同一 Codex 可执行文件的 App Server 创建独立临时分叉。
子会话按当前 thread/turn 的 `thread/tokenUsage/updated.last` 累加原生响应计数，重复通知去重；
`llm_usage` 记录 `native_response_usage`、响应数和 `first_response_usage`，可直接统计首个响应的缓存量与比例。
缺少计数标记 unavailable，中断或不完整计数标记 partial，不再扣减父会话计数来估算子会话成本。
旧实验的 `inherited_delta_unverified` 记录保留原口径，不能混入新的精确响应统计。
分叉支持附加参数 `--ephemeral`、`--enable`、`--disable`、`--strict-config` 和显式绕过沙箱参数；
不能映射到 App Server 的 exec 参数会明确报错，不静默忽略。普通生成与 resume 继续使用 exec。

生成和修复场景分别配置新会话或 resume。初始生成续接站点选择；普通返修续接候选的生成会话；新建手动修复和运行诊断
续接当前发布版本对应的最近生成/修复会话。CLI 命令或其额外参数改变、跨 CLI 或没有历史时，新建会话并保留代码与任务上下文。
每类生成/修复另选人工审核、LLM 审核或不审核。LLM 审核使用独立场景配置，只读审核已验证的 exact commit，
输出 accept/modify/reject。modify 自动返修、重新验证并重审，整个自动循环沿用最初选择的审核场景规则。
最多自动返修轮数及达到上限后转人工或停止均可配置；轮数持久化，重启不重置。
不审核会在 exact-commit validation 通过后进入 publishing，activation prepare 继续执行。
候选声明从其他生成包迁移主域时，任何场景都转人工审核。LLM 名额按严格优先级分配：运行故障修复（Package 0 最先）、
已有候选的返修与人工修复、Discovery、新生成；同级按任务 ID。

页面显示 apex 当前绑定、由 job 派生的 pending/waiting，以及统一 route_state。package 展示
ready / waiting / modifying / unavailable、runtime_paused、has_writer、current revision 与引用数。
运行故障暂停属于整个包；有无域名参数的调度都读取相同状态。故障暂停且没有 writer 时仍允许人工发起修复。
任务详情提供 runtime_error 和 resolution；Discovery 的选择理由、拒绝或失败原因在临时目录清理后仍可读取。
候选声明附加主域绑定时，审核页逐项列出主域及其提交时所属的 package（新主域、package 0 或待迁移的生成包）；
发布时逐项核对，归属已变的项跳过并写入 resolution。
失败的 Discovery 可通过重新排队按钮继续。package 0 可以原位修复，不允许删除。

排队等待与修改阶段见[发布流程](rollout.md)。只有已经开始的业务调用继续；排队调用退回，
取消任务先等待生成进程退出再释放阻塞。重启按持久 job 阶段恢复，不依赖另一份 inactive 标志。

人工审核浏览同一个已验证 commit 的 diff、files 和结果，请求同时携带 candidate commit 与 review epoch：

diff 比较 exact Git 源码，仅读取变化对象；符号链接展示目标路径，子模块引用展示 commit OID，不读取子仓库。
源码文件浏览和运行仍使用该 commit 的导出目录，因此 `export-ignore` / `export-subst` 只影响导出结果，不改变 Git diff 的内容。

文本文件显示逐行 diff；二进制文件显示新增、修改或删除摘要、文件路径及旧/新字节数，不在 diff 中展开完整 base64 内容。
源码浏览中的二进制文件只返回路径、大小、执行位和 revision 等元信息，不再传输或展示 base64 正文。
文本和 diff 的字节长度在收到新响应时检查一次；追加页只核对 revision、页连续性和总长度，不重新编码旧页。
这属于运维控制台，不影响生成 package 的 frontend 或归档网页。

- Request changes：继续修改并重新完整验证，保持 drain；
- Reject：保留原 current，清理 pending/waiting；已有 current 仅在没有运行故障暂停时恢复 active；
- Accept：允许尚未加载完整 diff 时确认接受，界面明确提示未加载内容；进入 publishing，从该 commit 正式 prepare，并在同一事务发布 current/binding/job/frontend/periodic facts；
- Cancel：停止生成并等待退出后结算；publishing 时不能取消。

过时请求返回 409。源码文件只读；修改必须形成 candidate commit 并重新验证。失败、拒绝或取消的新 package 若没有 current，
保持 inactive；终态 job 保留，临时 refs/workspace 清理。详细 COMMIT 确认丢失处理以发布流程为准。
分页或读取错误仍展示并阻止 Accept；允许部分加载不会放宽服务端的 commit/epoch 绑定与发布验证。

运行错误会立即暂停站点并交给 LLM 诊断，失败、拒绝或取消不解除故障暂停。LLM 可提交修复供审核，或在未提交候选时
明确给出原版继续的依据；后者只恢复原 current，不发布候选修改。共享 Package 0 仅暂停出错 apex，修复生成专用 package。

模型按支持的 authoring 流程编辑 candidate，由宿主提交 Git 和激活。Authoring LLM 同时拥有正式数据库完整 SQL；
它在生成期间直接提交的 DDL/DML 不会被 Reject、Cancel 或 validation rollback 自动撤销。

删除是同步操作，共用 drain。Package 0、current/pending apex 引用、enabled plan 或未完成 job 都会阻止删除。
必须先解除引用；删除不会自动选择 replacement，也不会删除或推测 package 业务表。

## Authoring policy 与 GLOBAL_NOTES

Site AI 的 Authoring policy 可调整 success/failure 权重、自动触发 thresholds 和 GLOBAL_NOTES AUTO/MANUAL。
空 thresholds 关闭基于计数的自动 authoring，不关闭运行错误诊断；手工 workflow 与运行错误诊断不消耗自动次数，
阈值触发的自动失败或拒绝也不返还已消耗次数。

正式 GLOBAL_NOTES 是独立的共享文件：AUTO 在每 turn 结束后直接原子更新，随后验证或 provider 失败不会撤销；
MANUAL 展示独立 diff，由 Approve notes 或 Reject notes 决定。Package Accept 不隐式接受 notes。
不使用旧 proposal topic、manifest digest 或 promotion 流程。

主线三实验的复杂 notes 控制器只属于 `local_experiments/site_ai/`：原始 round notes 不自动成为下一轮输入，
实验控制 LLM 依据证据维护共享 baseline。它与正式 AUTO/MANUAL 分开。

通用运行配置通过 `.env.local` 和部署配置管理；控制台没有通用 Settings 或任意 SQL 页面。
生产 authoring 每次调用读取 `/llm-config` 保存的最新配置，无需重启；实验在 round 开始前冻结输入和执行策略。

## 页面主题审核

页面审核从最新完整 GET capture 的正文/DOM 生成有界 FeatureVector，浏览器不能替换训练 X。
`strong/weak/irrelevant` 按 URL 覆盖当前标签，`abstain` 不写行；训练 X 与正文仅用于当次反馈。
最新有效人工或 LLM 标签生效；只有当前 Capture 来自 fast-feedback 才在线训练，不追溯撤销旧梯度。

投影语义保持：strong 令 D/V 为 1；weak 的 D 为 0.4；irrelevant 的 D 为 0。已有 E1 时按
`V=1-(1-D)(1-E1)` 重算；E1 未知时 weak 只保证 V 不低于 0.4，irrelevant 保留旧 V。
Suppression 是独立动作，weak/irrelevant 也不伪造新的 uncertainty。

卡片提供 readable text、关键词、DOM evidence、预测和当前 D/E1/V；Blind mode 隐藏模型和规则提示。
人工请求仅提交 `url_id`、`observed_capture_id` 和 `label`；confidence 固定为 1，reason codes、evidence 和 provenance
由服务端根据当前证据构造。capture ID 是瞬时乐观锁；409 后重新读取证据。当前标签可直接更正，旧标签不保留。
人工标签、LLM batch 和术语决定使用严格请求模型；错误字段或类型返回 422。术语决定接受 `pin/veto/clear`，
数组或对象等错误输入不会进入业务处理。统计达标的领域词自动启用，人工固定与否决也受容量约束。

Learning Status 读取服务已加载的 policy、各 head 持久 checkpoint header 和 SweepState，显示 lineage/schema/calibration、计数和
sweep 事实。页面预测读取 live learning runtime，与这个只读 checkpoint 摘要的 status 接口不同。
实时队列大小、Pipe 请求延迟及未 checkpoint 的 update count 不进入该 API；缺失 evidence 明确 unavailable。
控制台不提供在线 link-head reset，也不提供人工 link-importance gold。

审核页的 Run LLM batch 手动调用 `/api/topic-review/llm-labels/batch`，每批最多检查 25 个尚无标签的候选。
页面显示保存、abstain 和无证据跳过的数量；有后续候选时由 Continue LLM batch 携带 opaque cursor 继续，也可重置扫描。
不会自动运行下一批。每个已保存标签独立提交，后续调用失败不撤销此前标签，页面会刷新已提交结果。

AppResources 组装页面 provider，手动标注与自动标注分别读取对应场景的最新配置和候选顺序，复用同一 CLI 执行器与本机登录；
没有可用 topic vocabulary 时不构造 provider，API 返回 503。模型失败或无效输出返回错误，不写成 irrelevant；
缺少证据时不调用模型。term 候选仍只由人工 approve/reject，接口返回独立的 `reviewed_at` 时间字段。

自动标注沿用 fast-feedback 候选范围和现有综合评分（不确定度、信任度、新颖度、漂移、冷启动），
取消随机抽样，改为容量 32 的最大优先堆；每次取最高分，同分按入队顺序。并发度仍由 LLM 配置控制。
队列已满时沿用原行为：新事件继续软反馈学习，不进入本次标注队列，也不替换已排队候选。

## 检查与排障

```bash
make test
make frontend-test
make frontend-build
make local-gate
make local-readiness
```

Frontend 未构建时先运行 build；replay iframe 失败时核对三个 origin 与代理转发；归档资源 404 时核对 Capture/Artifact。
审核 409 时刷新 job 后重新决定。Job 不推进时查看共享 coordinator/workflow 状态、authoring preflight、current commit、
claim epoch 与 source export；不要依靠目录 mtime 猜测成功。

准确 HTTP 路径见 [API 路由清单](api-route-inventory.md)；它只列出已挂载的方法与路径，不表示功能已接通。
产品化检查边界见[本地产品化检查](productization-readiness.md)。
