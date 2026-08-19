# 安全、权限与信任边界

Site-AI package 是 fully trusted 应用代码。平台不把它当 hostile code，也不声称用 Python API、进程边界、网络设置或
数据库 wrapper 防止它访问数据和服务。接受 package 等同于允许其使用应用服务账号执行代码。

## 信任模型

operation worker 可以取得应用 DSN，并可访问全部 package source、共享 SDK、内部 `aichiver` 模块、网络、文件系统、
对象存储和 subprocess。标准 context 只提供易用性和正确的默认事务组合；package 可以直接使用底层库或另开连接绕过。

因此系统不提供：

- package 间数据库隔离；
- package 与本机/公网的网络隔离；
- package 对应用 credential、source 或可达文件的保密边界；
- 对 package 创建的额外线程、连接或脱离已知 process tree 的强制清理；
- hostile-code resource sandbox 或不可伪造的 fetch provenance。

候选在人工审核前会执行 dynamic validation，因此 candidate 作者和生成器也必须处于同一受信任边界。人工审核是发布决策，
不是保密、防外传或多租户隔离。

## Secret 与日志

worker 只应得到 operation 必需的 credential，但任何可达 credential 都必须视为 package 可读取。以下内容仍不得进入
模型 prompt、authoring tool 文本、review payload、前端、普通日志或错误响应：

- 数据库和对象存储 credential；
- CLI provider token、配置和可恢复 session；
- proxy secret、登录 cookie、browser storage state 和 solver secret；
- `AICHIVER_SECRET_KEY`、加密 key 和宿主绝对路径。

这项日志/模型最小化不会限制 accepted runtime。对 package 隐藏一个 context 字段也不能被描述为安全控制，因为 trusted
code 可以使用普通 Python 和进程环境访问同一服务。

## 数据库与事务

标准 `ctx.db` 绑定 runner 的 root transaction，并省略 commit/rollback/close convenience。operation-specific settlement
将 package 的标准数据库 effects 与 processing、schedule、frontend 或 activation CAS 一起提交。

这只是 cooperative contract：package 可以读取应用 DSN、创建 native connection、直接提交或修改治理表。额外 connection
不属于 root transaction。平台读取到损坏或自相矛盾的治理事实必须 fail closed，不尝试用 trigger 或自动修复掩盖问题。

Validation 总是 rollback root transaction，但不能撤销 HTTP、文件、对象存储、subprocess、sequence 或单独提交的数据库
effects。Activation、process、periodic 和 frontend action 在 COMMIT acknowledgment unknown 时也可能已经产生 effect；
每个 operation 必须按自己的 durable facts恢复，不建立虚构的 exactly-once 保证。

## Worker 生命周期

每个 package operation 使用一个 disposable worker。supervisor 只承诺管理它启动并仍能识别的 process group：关闭 root
connection、等待或终止已知成员、reap 后再交付 result。这个边界避免普通 interpreter state 跨 operation 复用，并支持
失联恢复；它不是权限边界。

普通 deadline、frame/result 大小和进程终止策略用于服务可用性。fully trusted code 可以主动绕过这些约定，不能把它们写成
对秘密、network、filesystem、DB 或进程逃逸的安全保证。

## URL、Fetch 与 Archive

标准 URL/fetch/archive helper 会做 canonicalization、类型校验、apex policy 和 graph verification。package 自建 client 或
直接 SQL 可以绕过这些规则，因此这些是受支持路径的正确性属性，不是网络防火墙。

`FetchedResponse` 是普通对象，package 可以构造或修改；平台不宣称其来源可验证。只有与成功 root transaction 一起提交的
标准 fetch observation 才是 durable observation，且仍不是 transport audit proof。

公开 replay 必须只读取已验证的 archive graph，缺失时不回源。GET 与 POST capture 始终用 `CaptureRef(kind, id)` 区分；
浏览器 JSON 中 ID 使用 canonical decimal string。

## Browser Origin 与 Package Frontend

archive replay/render 使用独立 replay origin，并由 Web 层设置 CSP、`nosniff`、referrer、frame 和 cache policy；Python
runtime 的信任模型不能替代浏览器 origin 隔离。

第一阶段 package frontend 与 operator console 同源。这意味着 package JavaScript 可能读取同源 localStorage、携带当前
cookie 并调用现有 API。项目是单用户可信运维面，因此暂不提供 iframe、独立 origin 或 frontend capability token。

同源不等于认证：

- 部署必须位于可信网络或受外部认证层保护；
- frontend action 必须校验 `Origin`、严格 JSON Content-Type，并在 cookie auth 下使用 CSRF token 或等价防护；
- 静态响应由 Web 层设置 CSP、`X-Content-Type-Options: nosniff`、referrer、form/frame/connect policy；
- registered name 和 revision 只是 locator，不是 credential；
- stale revision action 返回 409，过期或撤销的 manifest 返回 410，不能静默转到 current code。

## Source、发布与高风险操作

- candidate digest 绑定静态检查、dynamic validation、human diff 和 accepted commit；
- runtime 只从 immutable release 或 deployment snapshot 加载；
- activation 在 package 进入 updating 后使用 frozen reviewed identity，不能重新读取“最新 candidate”；
- accepted Python/browser bytes 不在线物理删除；GC 只在所有节点停止并取得离线全局 barrier 后进行；
- shared SDK 与 Package 0 deploy 也使用 stop-new、drain/terminate barrier，禁止两套版本 rolling 混跑；
- fresh schema reset、credential 变更、candidate accept/reject 和 package delete 都需要明确 operator 动作与旧值 CAS。

项目尚未投入运行，不提供旧库 upgrade/backfill/downgrade 或旧 runtime compatibility。开发数据库 reset 是数据丢失操作，
只能针对已确认未投入使用的明确 schema。
