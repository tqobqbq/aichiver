# 安全与信任边界

Site-AI package 是完全可信的应用代码。接受 package 意味着允许它使用应用服务账号执行代码；常驻 Cell、调用 token、
宿主 RunScope 和 validation 运行提供执行及资源生命周期管理，不构成不可信代码沙箱。本轮仅通过 prompt 约定使用 SDK，
不新增权限系统、安全校验或 import 限制。

## 代码与数据权限

package 可以取得应用 DSN，访问 source、SDK、内部 `aichiver.*`、第三方依赖、网络、文件和 subprocess。
标准 SDK 模块 `db/http/browser/archive/urls` 是正确性与易用性接口，package 可以另开连接或使用底层库绕过。
平台不提供 package 间数据库隔离、秘密保密或本机/公网隔离。

candidate 在人工发布审核前会执行 dynamic validation；生成器及 candidate 作者同样处于受信任边界。
人工审核是发布决策，不能把此前的代码执行或数据访问变成可撤销行为。

Authoring LLM 明确获得正式数据库完整 SQL、原 packfile、普通 candidate、网络和显式 Authoring proxy route。
provider transport 由客户端使用，不自动变成模型 shell 的站点代理；这一最小化不等于通用权限隔离。

provider token、可恢复 session、登录 cookie、browser storage state、加密 key 和无关 credential 不应无意义地复制到
Prompt、candidate、review payload、前端、普通日志或错误响应。审计假名化只使用[需求](requirements-and-framework.md)
已经批准的范围；不为日志或知识笔记新增摘要身份。

## 事务和外部效果

process_url、render、frontend 和 periodic 按 SDK 阶段提交，显式 `db.transaction()` 中的相关 SQL 整体提交；
异常只回滚尚未完成阶段。admission 保持根事务的正常 COMMIT/异常 ROLLBACK。
已提交阶段不因后续脚本、返回值序列化、宿主处理或响应失败而撤销，`skipped/deferred` 也不表示此前没有写入。
processing/schedule 等宿主事实随后由调用处的独立事务结算，阶段与结算之间可以崩溃，系统接受至少一次执行。

validation 只回滚它拥有的业务根事务；activation 则在同一事务提交 prepare 与 current/package/apex/job/frontend 事实。
中性主域身份登记、HTTP 请求与配额、文件、持久 resources、sequence、subprocess、额外连接和已提交的 Authoring SQL 不随 validation、reject 或 cancel
自动撤销。COMMIT acknowledgement 不确定不能推断为 rollback；调用处只能按已有业务事实恢复，不能声称 exactly-once。

平台读到损坏或自相矛盾的身份、graph、current revision 或协调事实时拒绝继续。受支持 writer 的校验和数据库约束
不限制可信 package 自己持有的服务权限。

## 并行运行、网络和取消

每个 package 至多一个常驻 Cell。`process_url` 按 FIFO 启动，并受 `PROCESS_URL_CONCURRENCY`（默认 1）限制；
periodic 与 frontend action 独占执行。render、admission 和 frontend.read 不进入写队列，可与同包调用并行，约定只读。
只读入口不是 SQL 权限沙箱；render/read 仍取得完整 live 调用作用域。不同 package 的 Cell 可以并行。
Engine/HTTP transport/browser 管理器/storage/模型只由宿主持有；Session、事务阶段、cookie、browser context 和
cancellation 按宿主任务隔离，scratch 按入口调用分配并清理，不跨调用共用可变 cookie 或事务状态。模块及单例在同一 Cell
的调用间保留，只应缓存与本次调用无关的数据；调用 token 使已结束调用的 SDK 请求被宿主拒绝。

标准 `http.get/post` 由宿主在发出请求前用 PostgreSQL 短事务预约 apex quota，每次显式调用预约一次，
重定向沿用该次预约。quota 与 package 根事务独立，后续 rollback 不退回已预约额度。
请求超时取显式值或默认值，并受本次剩余 deadline 约束；browser 导航同样使用剩余时间。

停止排队调用会直接移出队列；运行中取消先拒绝该调用的新 SDK 工作及提交，协作取消对应任务和宿主操作，必要时终止
该 Cell 及已知进程树。强制重启会中断同 Cell 的其他运行任务，不取消其他 package 的调用；被终止或会话未完成的 Cell 不再复用。
脚本退出后，宿主仍须等待受管理操作结束，回滚未提交事务并清理资源，再报告停止完成；清理失败不能返回停止成功。
每次阶段提交与停止按运行状态裁决先后，已经完成的提交保留。process group/cgroup 和 deadline 用于生命周期管理，
不能保证可信代码无法主动脱离已知进程树或自行联网。
绕过 SDK 的资源与效果不纳入该清理保证；已经发送的外部请求不能撤回。

standard-fetch observation 只表示默认 hook 对 selected canonical GET 的观察，不是不可伪造的 transport audit；
`FetchedResponse` 也是普通可构造的 SDK value。宿主受管理调用确认的 fetch failure 通过四字段 baseline CAS 独立结算，
与 processing failure 同时发生时原子提交，不随 package 根事务回滚丢失。只有同一次调用已确认提交的成功能推进自身
baseline；停止前已确认的失败可以单独结算。未取得确认时不臆测 fetch facts，请求校验、quota 失败和普通取消
也不冒充 transport failure；详见 [Runtime 合同](site-ai-package-runtime-contract.md)。

## 浏览器 Origin 与部署认证

| 浏览器执行面 | Origin 与权限 |
|---|---|
| Archive replay | 与控制台同一地址：`/render/…` 返回 wrapper，`/replay/render/…` 提供已验证归档 payload |
| Package capture render | 与控制台同一地址：`/package-render/{kind}/{id}` 返回 wrapper，`…/document` 提供渲染结果 |
| Package static/action frontend | 与 operator console 同处 APP origin |

归档与 package render 的 payload 只有一种隔离方式：wrapper 用 `sandbox="allow-scripts allow-forms"` 的 iframe 加载同地址
payload，payload 响应自带 `Content-Security-Policy: sandbox …`，因此无论经 wrapper 还是被直接打开，文档都运行在 opaque
origin：读不到控制台的 cookie、存储和 DOM，`Origin: null` 的请求只能访问 `/replay/render/`、`/package-render/` 与候选预览
payload，访问其他路径一律 403。payload 的 CSP 把脚本、样式、图片、媒体、字体、连接、子 frame 和表单目标都限制在
`/replay/render/` 之下，缺失的归档资源不回源。不需要为回放另配 host、DNS 或证书，FRP 等不固定外网地址下同样可用。

opaque origin 的代价由浏览器决定：归档页面里的 cookie、localStorage/IndexedDB、Service Worker、从 URL 启动的
Worker/SharedWorker 不可用；payload 不带 `frame-ancestors`，因为沙箱内的祖先文档是 opaque origin，任何取值都会拦掉归档页面
自身嵌套的 frame。归档 payload 的 CORS 预检回显请求声明的头（归档脚本常带 `X-Requested-With` 等），这些头不参与选取数据。

对所有非 `GET/HEAD/OPTIONS` 请求检查 `Origin`，不限于 `/api`：除 `/replay/render/` 与候选预览 payload 外，必须与本次应用
工厂使用的 APP origin（`AICHIVER_APP_ORIGIN`）同源。缺失、`null`、跨源或带路径的 Origin 返回 403；通用 detail 为
`request origin rejected`，frontend action 保留 `frontend_action_origin_rejected`，均带 `Cache-Control: no-store`。
这些校验使用配置的 origin，不把请求的任意 `Host` 当作信任来源。

`AICHIVER_ENFORCE_WRITE_ORIGIN` 默认为 `true`。部署显式设为 `false` 时，跳过上述写请求 Origin 校验，
允许通过 FRP 的任意外网 Host/Origin 操作控制台、API 和 package frontend；请求体检查与沙箱 `Origin: null` 的拒绝仍生效。
此模式的访问控制由部署入口负责。

`/replay/render/` 的写请求例外只用于归档 POST 表单回放，不允许访问 operator API，也不回源执行表单：POST 依照
Content-Type、原始请求体和时间匹配已存 Capture，另受请求体上限限制；`/render/` 的 wrapper 只接受 GET。顶层直接导航到
payload 的 GET 会 307 到 wrapper。Web 层继续提供 CSP、nosniff 和 referrer policy。GET/POST 使用 `CaptureRef(kind, id)`，
浏览器大整数以 canonical decimal string 传递。

同源 package frontend 可以携带 operator cookie、读取同源存储并访问 API，这是单用户可信运维面的既定权限。
registered name 和 revision 是 locator，不是 credential；stale action/read 返回 409，撤销或过期静态 manifest 返回 410。
动态 action/read 使用 no-store；静态资源沿用既有版本、ETag 和 HEAD 分支，不因这次边界调整新增 Range 合同。
Package 0 的 deployment revision 使用 no-store 且不发 ETag，不能用常量 revision 验证上一次部署的字节。

Origin 校验与内容类型校验独立：operator 写接口仍要求 `application/json`；frontend action 只接受该媒体类型及可选的
UTF-8 charset，否则返回 415，不因已通过 Origin 检查而放宽。CLI 和其他非浏览器客户端的写请求同样需要匹配的 Origin；
live CLI 从配置的 APP origin 构造该头。Vite 开发代理只把与显式开发 origin（`AICHIVER_DEV_ORIGIN`，默认
`http://localhost:5173`）完全匹配的 Origin 改写为配置的 APP origin（默认 `http://localhost:8000`）；缺失、外站或
伪造 Host 的请求不会因此获得改写。

部署需使用可信网络或外部认证层；若外部层采用 cookie 认证，还需提供 CSRF token 或等价防护。Origin 检查本身不认证用户。
CLI 的 `AICHIVER_OPERATOR_AUTHORIZATION` 只转发给已有认证层，应用没有因此增加内建登录或 token 校验机制。
客户端不自动重试写请求；错误响应也不能证明写入未发生。

## 请求体上限

| 入口 | 按字节计算的上限 | 超限响应 |
|---|---|---|
| `POST /api/archive/captures` 的 POST 采集 `body` | 字符串编码后的 UTF-8 字节不超过 1 MiB；不是字符数，也不是整个 JSON envelope 的长度 | 413 `POST capture body must not exceed 1 MiB`，在 submit 前拒绝 |
| `POST /replay/render/...` | 原始回放请求体不超过 1 MiB，与 Capture 入口共用 `MAX_CAPTURE_BODY_BYTES` | 413 `replay_post_body_too_large` |
| `POST /frontend/{name}/_rev/{revision}/_action` | 整个 JSON 请求体不超过 1 MiB，保留独立的 action 上限 | 413 `frontend_action_body_too_large` |

流式入口同时检查声明的 Content-Length 和实际逐块累积的字节数，缺失或低报长度不会放宽应用上限。
Content-Length 的协议语法由 HTTP parser 负责；应用不另建畸形头兼容路径。

## HTTP 校验与失败语义

当前端点以[已挂载路由清单](api-route-inventory.md)为准；下列边界不新增认证、通用重试或事务补偿协议。

| 状态 | 边界含义 |
|---|---|
| 400 | 非法 cursor、replay/render 身份语法、源码内容 offset/UTF-8 边界或 frontend action 的严格 JSON/shape 校验；不是所有请求形状错误的统一状态 |
| 403 | APP Origin 拒绝、沙箱 `Origin: null` 访问控制台路径，或 replay payload 的直接 POST 文档导航 |
| 404 | 资源不存在、render 身份不匹配或黑名单 render |
| 409 | 当前业务事实冲突：revision/binding、审核 commit/epoch、证据版本、并行任务或 coordinator 控制锁冲突 |
| 413 | 流式请求体或声明的字节数超过该入口上限 |
| 415 | 独立的媒体类型要求未满足；归档 POST replay 缺失 Content-Type 也属于此类 |
| 422 | 请求模型的字段、范围和字段组合校验失败；归档 replay 的已记录失败 Capture/内容解码失败也保留既有 422 |
| 502 | package 脚本异常、合同/返回值错误或不能序列化的 frontend action 结果 |
| 503 | Cell/Runtime、宿主处理或结算失败，以及已知不可用、draining 或维护状态 |
| 504 | package 调用超时或已取得 operator 控制权后的操作 deadline 耗尽 |

请求模型负责纯形状错误，例如 select 不带 target package、repair 必须带 target package、只有 modify review
可且必须提供非空 instruction、policy thresholds 必须用整数数组提供且元素为正 32 位整数并严格递增，以及域状态必须是精确枚举值且无多余字段；
这些在进入业务操作前返回 422。已存在的业务错误字符串和真实 409 冲突不改作模型错误：stale candidate commit/epoch、
当前 workflow 状态不允许操作或 LLM 自动审核仍持有审核权时的人工 review，仍返回 409。
CursorError 由统一入口返回 400，detail 保留 `status=error`、`error_kind=validation_error`、`reason=invalid_cursor`、
`next_action=fix_request` 和 message；cursor 绑定列表 scope 与筛选条件，不能跨列表或修改筛选后沿用。

已知 package 调用失败按 502/503/504 分类，不以裸 500 兜底。frontend action 的超时以及 Cell、宿主处理、结算等不确定
失败保留 `action_outcome_indeterminate`（分别为 504 或 503）；这不是“没有执行”的证明。read 对应失败保留
`frontend_unavailable`。已知 draining/unavailable 仍返回 503 `frontend_unavailable`；脚本/合同失败使用 502
`frontend_action_failed` 或 `frontend_read_failed`。render 的真实 binding/revision 冲突仍为 409，不改作脚本失败。

显式采集 `POST /api/archive/captures` 的即时完成/skipped 返回 201，pending/running 返回 202。提交接口按最终回执
分类：无更具体分类的业务 failed 为 502；已保存 failed 的 `failure_kind` 为 script、timeout、host、unexpected 时，
分别返回 502、504、503、500；`result.status=settlement_failed` 返回 503。HTTP 先执行与 worker 先完成使用同一规则，
非 2xx 回执仍保留 request_id、url、status 和持久字段，不替换成通用异常 envelope。即时意外异常仍向外传播，不伪装成
已知 package 失败。`settlement_failed` 不是 error_kind；仅在最终请求回执事务提交成功后，才能确认持久 state 为 failed。
`GET /api/archive/capture-requests/{id}` 只读取已保存回执，缺失返回 404，不重新执行请求。URL 规范化与 GET body/content-type
组合错误由 submit 返回 400；任何响应丢失或不确定结果都不授权自动重放。

## 身份、证据与运维状态

Archive 时间线绑定 `(capture_kind, url_id)`，不能把相同 URL 文本的 GET/POST 或不同 POST 请求身份合并。
控制台通过 `GET /api/archive/captures` 传入 `capture_kind=get|post` 和 signed-int32 `url_id` 读取完整历史。列表返回 `{items, has_more, next_cursor}`，未知或尚无 Capture 的身份返回 200 空列表。游标绑定当前筛选，错用返回 400。选中页的 Capture/Artifact graph 损坏时返回 503。

详情直接使用 Capture 条目，保留 `started_at`、`finished_at` 和耗时等展示字段，移除 `replay_url` 与 `identities`；
`GET /api/captures/{capture_kind}/{capture_id}` 已删除，旧路径返回 404。身份检索 `/api/archive/urls` 仍保留 HTTP 状态、
时间和 get/post/all 筛选；POST 身份返回 `request_content_type` 字符串，不再返回媒体类型编码。

人工审核队列只列出 `url_id/url`，单页证据由 `GET /api/topic-review/labels/{url_id}` 的 `{subject, label, review_item}`
读取。`POST /api/topic-review/labels` 必须提交观察到的 `observed_capture_id`（canonical decimal string）与 `url_id`、标签，
用于把人工选择绑定到该次 Capture；缺失或非法请求字段返回 422，证据已变化/不可用返回 409，URL 不存在返回 404。
成功回执是当前标签记录或 null，不是无条件成功标记；仍保留业务值/证据不足错误的 400。收到 409 应先重读当前证据，不能盲目重发旧选择。

同一 Capture 已有人工标签时，晚到或复用的 LLM 结果不会覆盖它；新 Capture 的 LLM 标签仍可替换旧证据标签。
LLM batch 中某页证据变化只跳过该页并继续，已有手动 batch 运行时新请求返回 409；provider 未配置返回 503，provider
决定失败返回 502 并中止本批，但此前已提交的标签保留。batch 回执只含 `persisted_count`、`abstained_count`、
`human_label_kept_count`、`skipped_no_evidence_count`、`skipped_input_limit_count`、`skipped_evidence_changed_count`
和 `next_cursor`。abstain+unknown 是前端跳过动作，不发人工标注请求。标注、batch 和冲突后的刷新不能把旧 Capture 的
证据或选择复用到新 Capture。

域与 package 列表不再提供 `status` 查询过滤；域列表直接给出 `site_ai_package_has_writer` 与 `blacklisted`，黑名单域的
`route_state` 为 unavailable。域 Capture 列表只返回 `{items, has_more, next_cursor}`，不再重复返回 domain。
黑名单展示使用域列表的 `blacklisted` 字段；`DELETE /api/domains/{id}/blacklist` 幂等返回 `{id, blacklisted: false}`，
未知 apex 返回 404，写操作仍通过统一 APP Origin 边界。

`GET /health` 只报告进程存活，不访问数据库；`GET /api/readiness` 才组合持久 readiness、authoring preflight 和
`runtime`。live runtime 由本次 serve 的 AppResources 提供，包含 `package_runtime/coordinator/learning`，没有重复的
顶层 state，也不会为状态查询创建另一个 Runtime。`GET /api/topic-review/status` 只报告持久 policy/checkpoints/sweep，
不再包含实时 runtime 块。

停止仍通过 `POST /api/operator/scripts/{run_id}/cancel`，需要 APP Origin 与 JSON Content-Type；不等待 coordinator
操作锁，但必须完成受管理调用的清理后才能报告停止。前端动态 read/action 的版本解析在同一次工作线程调用中结束读事务，
随后调用 AppResources 持有的唯一 PackageRuntime；不会让请求读事务跨越脚本执行。frontend 规范地址跳转保留原始 query，
使用 307 和 no-store；package render 原样发送 `RenderResult.media_type`，不擅自补写 charset。

## Source 与运维操作

非零 package 只从数据库 current commit 指定的 immutable source 加载，review 绑定 exact candidate commit 与 epoch。
已有 package 的 authoring、activation、删除复用 drain：阻止新写调用，退回尚未开始的排队调用，等待正在运行的调用完成
并清理、退役 Cell。等待旧写调用期间，只读入口仍可使用旧 Cell；进入修改后不再调用旧脚本。authoring 的 writer/draining
和故障暂停依照数据库事实恢复，重启不会绕过这些边界。Package 0 与 SDK 随应用停止并重新部署，不在活跃解释器中混用两个版本。

同步删除先检查 apex、enabled plan 和 unfinished job 引用，再提交数据库删除并清理文件。它不自动删除 package 自建表，
文件清理失败也不恢复已经提交的数据库事实。

bootstrap/reset 要求 serve 停止，migration 使用维护互斥。开发 schema reset 的显式参数确认数据丢失范围；
项目只维护 fresh baseline，不提供旧库或旧 Runtime 兼容路径。详细事务边界见[Runtime 合同](site-ai-package-runtime-contract.md)。
