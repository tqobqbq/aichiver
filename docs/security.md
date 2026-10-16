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

所有 live package 调用正常返回都 COMMIT，包括 deferred/render；异常 ROLLBACK。返回值在 COMMIT 前序列化。
processing/schedule 等宿主事实随后由调用处的独立事务结算，两个提交之间可以崩溃，系统接受至少一次执行。

validation 只回滚它拥有的根事务；activation 则在同一事务提交 prepare 与 current/package/apex/job/frontend 事实。
HTTP、文件、持久 resources、sequence、subprocess、额外连接和已提交的 Authoring SQL 不随 validation、reject 或 cancel
自动撤销。COMMIT acknowledgement 不确定不能推断为 rollback；调用处只能按已有业务事实恢复，不能声称 exactly-once。

平台读到损坏或自相矛盾的身份、graph、current revision 或协调事实时拒绝继续。受支持 writer 的校验和数据库约束
不限制可信 package 自己持有的服务权限。

## 并行运行、网络和取消

router/frontend/periodic 调用进入该 package 的 FIFO，在其常驻 Cell 中串行执行；不同 package 的 Cell 并行。
Engine/HTTP transport/browser 管理器/storage/模型只由宿主持有；Session、根事务、cookie、browser context、scratch 和
cancellation 按调用分配并清理，不跨调用共用可变 cookie 或事务状态。模块及单例在同一 Cell 的调用间保留，只应缓存
与本次调用无关的数据；调用 token 使已结束调用的 SDK 请求被宿主拒绝。

标准 `http.get/post` 由宿主在发出请求前用 PostgreSQL 短事务预约 apex quota，每次显式调用预约一次，
重定向沿用该次预约。quota 与 package 根事务独立，后续 rollback 不退回已预约额度。
请求超时取显式值或默认值，并受本次剩余 deadline 约束；browser 导航同样使用剩余时间。

停止由 Cell 的独立监督线程拒绝本次调用的新 SDK 操作并发出 cancellation，必要时终止该 Cell 及已知进程树，
不取消其他 package 的调用；被终止或会话未完成的 Cell 不再复用。
脚本退出后，宿主仍须等待受管理操作结束，回滚未提交事务并清理资源，再报告停止完成。提交与停止按运行状态裁决先后，
已经完成的提交保留。process group/cgroup 和 deadline 用于生命周期管理，不能保证可信代码无法主动脱离已知进程树或自行联网。
绕过 SDK 的资源与效果不纳入该清理保证；已经发送的外部请求不能撤回。

standard-fetch observation 只表示默认 hook 对 selected canonical GET 的观察，不是不可伪造的 transport audit；
`FetchedResponse` 也是普通可构造的 SDK value。宿主受管理调用确认的 fetch failure 通过四字段 baseline CAS 独立结算，
与 processing failure 同时发生时原子提交，不随 package 根事务回滚丢失。只有同一次调用已确认提交的成功能推进自身
baseline；停止前已确认的失败可以单独结算。未取得确认时不臆测 fetch facts，请求校验、quota 失败和普通取消
也不冒充 transport failure；详见 [Runtime 合同](site-ai-package-runtime-contract.md)。

## 浏览器 Origin 与部署认证

| 浏览器执行面 | Origin 与权限 |
|---|---|
| Archive replay | 独立 REPLAY origin，只提供已验证归档 payload；APP origin 返回 wrapper |
| Package capture render | 独立 PACKAGE_RENDER origin，APP origin 返回 wrapper |
| Package static/action frontend | 与 operator console 同处 APP origin |

replay 和 package render origin 不挂载 operator API。Web 层提供相应 CSP、nosniff、referrer 和 frame policy；
缺失归档资源不回源。GET/POST 使用 `CaptureRef(kind, id)`，浏览器大整数以 canonical decimal string 传递。

同源 package frontend 可以携带 operator cookie、读取同源存储并访问 API，这是单用户可信运维面的既定权限。
registered name 和 revision 是 locator，不是 credential；stale action 返回 409，撤销或过期 manifest 返回 410。

部署需使用可信网络或外部认证层。operator endpoints 校验 Origin 和 JSON Content-Type，frontend action 同样校验 Origin
及请求格式；若外部层采用 cookie 认证，还需提供 CSRF token 或等价防护。Origin 检查本身不认证用户。
CLI 的 `AICHIVER_OPERATOR_AUTHORIZATION` 只转发给已有认证层，应用没有因此增加内建登录或 token 校验机制。
客户端不自动重试写请求；错误响应也不能证明写入未发生。

## Source 与运维操作

非零 package 只从数据库 current commit 指定的 immutable source 加载，review 绑定 exact candidate commit 与 epoch。
已有 package 的 authoring、activation、删除先进入同一个 drain，拒绝新调用，等待已接受调用（含排队）完成并清理、退役 Cell；authoring 前持久化 inactive，
重启也不能重新载入旧代码。Package 0 与 SDK 随应用停止并重新部署，不在活跃解释器中混用两个版本。

同步删除先检查 apex、enabled plan 和 unfinished job 引用，再提交数据库删除并清理文件。它不自动删除 package 自建表，
文件清理失败也不恢复已经提交的数据库事实。

bootstrap/reset 要求 serve 停止，migration 使用维护互斥。开发 schema reset 的显式参数确认数据丢失范围；
项目只维护 fresh baseline，不提供旧库或旧 Runtime 兼容路径。详细事务边界见[Runtime 合同](site-ai-package-runtime-contract.md)。
