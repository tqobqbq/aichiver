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

worker只应得到operation真正需要的credential，但任何可达credential都必须视为package可读取。Authoring LLM明确可以取得正式项目
数据库的应用DSN、完整SQL能力、真实代理配置和其他生产等价能力；这些值不再被当作需要对模型隐藏的权限边界。

以下内容仍不得无意义地复制进普通prompt、review payload、前端、普通日志或错误响应：provider token、可恢复session、登录cookie、
browser storage state、加密key以及与任务无关的secret。该规则只减少意外记录和传播，不限制受信模型通过环境、配置、数据库客户端、
代理客户端或普通系统工具读取其实际可达值。宿主不得把“未主动回显”描述成隔离，也不为隐藏credential维持专用MCP/tool broker。

## 数据库与事务

标准 `ctx.db` 绑定 runner 的 root transaction，并省略 commit/rollback/close convenience。operation-specific settlement
将 package 的标准数据库 effects 与 processing、schedule、frontend 或 activation CAS 一起提交。

这只是 cooperative contract：package 可以读取应用 DSN、创建 native connection、直接提交或修改治理表。额外 connection
不属于 root transaction。平台读取到损坏或自相矛盾的治理事实必须 fail closed，不尝试用 trigger 或自动修复掩盖问题。

Validation总是rollback它拥有的root transaction，但不能撤销HTTP、文件、对象存储、subprocess、sequence、单独提交的数据库effect，
也不能撤销Authoring LLM此前直接在正式数据库执行并提交的SQL。Authoring不使用只读、round-local或disposable database；其DDL/DML
可能在代码审核和activation前永久生效，平台不提供通用rollback、diff或自动cleanup。Activation、process、periodic和frontend
action在COMMIT acknowledgment unknown时也可能已经产生effect；每个operation必须按自己的durable facts恢复，不建立虚构的
exactly-once保证。

## Worker 生命周期

每个 package operation 使用一个 disposable worker。supervisor 只承诺管理它启动并仍能识别的 process group：关闭 root
connection、等待或终止已知成员、reap 后再交付 result。这个边界避免普通 interpreter state 跨 operation 复用，并支持
失联恢复；它不是权限边界。

普通 deadline、frame/result 大小和进程终止策略用于服务可用性。fully trusted code 可以主动绕过这些约定，不能把它们写成
对秘密、network、filesystem、DB 或进程逃逸的安全保证。

## URL、Fetch 与 Archive

标准 URL/fetch/archive helper 会做 canonicalization、类型校验、apex policy 和 graph verification。package 自建 client 或
直接 SQL 可以绕过这些规则，因此这些是受支持路径的正确性属性，不是网络防火墙。

`FetchedResponse` 是普通对象，package 可以构造或修改；平台不宣称其来源可验证。默认 selected canonical GET 的 success
只有随 terminal root transaction COMMIT 才写入；transport exception 可以在 root rollback 后通过冻结 fetch baseline 的短事务
写 attempted/error。两者都只是 cooperative standard-hook fact，不是 transport audit proof；其他网络调用不会自动记录。

公开 replay 必须只读取已验证的 archive graph，缺失时不回源。GET 与 POST capture 始终用 `CaptureRef(kind, id)` 区分；
浏览器 JSON 中 ID 使用 canonical decimal string。

## Browser Origin 与 Package Frontend

三条浏览器执行面必须区分：

- archive replay payload 只在独立 `REPLAY_ORIGIN` 提供，`APP_ORIGIN` 只返回跨 origin sandbox wrapper；
- package handler 的 capture render 只在独立 `PACKAGE_RENDER_ORIGIN` 执行，`APP_ORIGIN` 同样只返回 wrapper；
- package-owned static/action frontend 当前仍与 operator console 同处 `APP_ORIGIN`。

Replay 与 package render origin 都不挂载 operator API，并由 Web 层设置各自的 CSP、`nosniff`、referrer、frame 和 cache
policy；Python runtime 的信任模型不能替代浏览器 origin 隔离。

同源 package frontend JavaScript 可能读取 operator console 的 localStorage、携带当前 cookie 并调用现有 API。项目是单用户
可信运维面，因此这一条 frontend 路径暂不提供独立 origin 或 frontend capability token。

同源不等于认证：

- 部署必须位于可信网络或受外部认证层保护；
- frontend action 必须校验 `Origin`、严格 JSON Content-Type，并在 cookie auth 下使用 CSRF token 或等价防护；
- 静态响应由 Web 层设置 CSP、`X-Content-Type-Options: nosniff`、referrer、form/frame/connect policy；
- registered name 和 revision 只是 locator，不是 credential；
- stale revision action 返回 409，过期或撤销的 manifest 返回 410，不能静默转到 current code。

## Source、发布与高风险操作

- candidate Git commit OID绑定静态检查、dynamic validation、human diff和review CAS；不再建立candidate/package tree digest或
  `PackageTree` snapshot；
- Package 0直接从主应用deployment读取，不建立独立deployment snapshot、digest或runtime pointer；
- 非零package只从数据库`current_commit_oid`指定的immutable Git commit/export加载；Git ref只保持object reachable；
- activation在package进入updating后使用frozen candidate commit和expected DB predecessor，不能重新读取latest workspace；
- runtime/frontend export只是可重建cache，不参与current-state判定；COMMIT unknown只重读数据库package/apex/job事实；
- shared SDK与Package 0换代使用stop-new、drain/terminate barrier，禁止两套版本rolling混跑；
- fresh schema reset、credential变更、candidate Accept/Reject和package delete都需要明确operator动作与旧值CAS。

项目尚未投入运行，不提供旧库 upgrade/backfill/downgrade 或旧 runtime compatibility。开发数据库 reset 是数据丢失操作，
只能针对已确认未投入使用的明确 schema。
