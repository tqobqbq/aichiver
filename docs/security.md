# 安全、权限与信任边界

本文描述 fresh Site-AI 的真实信任模型和 fail-closed 条件。允许 candidate/package 读取任意项目表、
任意联网和启动子进程后，它们必须被视为 trusted code；人工审核是发布门，不是保密、租户隔离或
防外传边界。

## 部署与秘密

当前产品是单用户运维面，没有多用户/workspace 授权模型，也没有浏览器扩展认证面。控制台只能部署
在可信网络或由外部接入层保护。

以下内容不得进入日志、模型上下文、前端可修改的 `runtime_settings`、candidate、package Git 或 review payload：

- 项目数据库 DSN、密码、connection fd 和 broker capability token；
- CLI provider token、配置和可恢复 session；
- 代理 URL 中的 secret、登录 cookie、storage state 和 solver secret；
- `WEBARCHIVER_SECRET_KEY`、credential encryption key 和宿主凭据；
- bare Git、candidate/release 的宿主绝对路径。

对模型可见的错误和工具结果必须统一清洗并做 leakage audit；失败时宁可返回有界通用错误，也不回显
参数、SQL secret、文件路径或原始异常链。

生成 CLI 的受信任 authoring subprocess 可以按配置取得仅供 MCP/tool 使用的 authoring-data 数据库 URL；
该凭据属于生成器进程的宿主能力，不得进入模型 prompt、tool 文本、日志、candidate 或 review payload。
这不改变 accepted runtime/package child 永远不取得项目数据库凭据的边界。

## Candidate 在审核前已有能力

动态 validation 发生在人工审核之前，并允许 `prepare`/`trial`：

- 通过 `ctx.db` 读写、建改删任意项目表；
- 使用平台 helper 或自建 client 联网；
- 使用 raw socket 和子进程；
- 调用外部数据库、对象存储或服务。

PostgreSQL transaction rollback 只能撤销当前 transaction 内可事务化的数据库变化。它不能撤销外部
请求、对象存储、外部数据库效果或 PostgreSQL sequence 取号。因此“validation 始终 rollback”不等于
“candidate 没有真实副作用”，也不保护数据库内容免于外传。

不要用“尚未人工接受”来向 candidate 暴露更高价值 secret。生成器、candidate 和 accepted package
都必须来自同一受信任边界。

## 数据库边界

package 不获得项目数据库凭据或原生 driver object。所有项目 PostgreSQL 操作经过进程外 `ctx.db`
broker，由平台持有一个 invocation-exclusive physical data session 和 transaction。

broker 允许任意项目表的 transaction 内 DDL/DML，但必须拒绝：

- `BEGIN`、`COMMIT`、`ROLLBACK`、savepoint 和其他 transaction control；
- `SET`、`RESET`、`SET ROLE`、`RESET ROLE`、`DISCARD`、LISTEN、session advisory state 等 session/role control；
- role/user/database/tablespace/cluster/`ALTER SYSTEM` 管理；
- server file/program、backend signal 和其他越出平台 transaction 的能力；
- PostgreSQL 不能在 transaction 内运行的命令。

fresh 数据库只有一个共同的 `NOLOGIN` owner。应用和 data 登录角色彼此不同、只以 `INHERIT` 继承
该 owner；宿主验证 `session_user` 后在可信边界 `SET ROLE owner`，使迁移、应用和 package 新建对象
都归同一 owner。package SQL 不能执行 `SET/RESET ROLE`。owner、app 和 data 均不是 superuser，也不
持有 createdb、createrole、replication、bypass-RLS、server file/program 或 backend-signal 权限；data
不得继承 owner 之外的角色。独立 backend-control login 不继承 owner，只持有观察和终止 Site-AI backend
所需的最小能力。所有 login/owner 能力和已认证 connection 都只存在于可信宿主，不进入 package child；
package 网络也不应能通过免密 Unix socket 或继承 fd 绕过 broker。

启动时还必须验证 data/owner 通过 `PUBLIC` 或 role membership 实际可执行的函数面。非审核扩展、
`dblink_*`、非系统 schema 函数、`SECURITY DEFINER` 和其他可建立第二连接或产生 session/cluster 效果的
函数都会使执行边界不可用；不能只检查角色属性后假定 SQL parser 足够。

每次 invocation 都由 spawned broker process 新建并独占一条 physical psycopg connection。transaction 结算后
无论成功或失败都关闭 connection，并确认对应 PostgreSQL backend 已消失；当前没有归还 data connection
到连接池的路径。若未来引入复用，完整 session reset、成功验证和失败即关闭是启用前硬门。session lock、
临时对象、prepared statement、LISTEN 或 setting 不得泄漏给下一 invocation。

这不是 package 间表权限隔离。package A 可以通过已授权 SQL 修改 package B 所使用的表，甚至治理表；
数据库不会用 trigger/CHECK 替业务层自动修复。控制面读取到非法组合必须 fail closed并由 operator 修复。

## 文件与发布来源

- package `0` 属于主项目 Git；Site-AI workflow/API 不允许修改或删除它；
- 非零 accepted source 只来自独立 bare Git 的 package accepted ref；
- candidate 在 Git 外按 job 隔离，digest 绑定静态检查、dynamic validation、human diff 和 commit；
- runtime release 必须 immutable、complete、可从 ref 重建，pointer 不得指向半成品；
- package child 看不到 bare Git、candidate、其他 package source、主项目 `.git` 或宿主凭据；
- package tree 不允许逃逸 symlink、嵌入 `.git`、设备或非 regular file。

“package 0 不可修改”只是受支持 lifecycle/API 的业务规则，不是 SQL 表级保护。拥有任意项目表写能力的
trusted package 可以破坏治理行；系统对此只能 fail closed，不能宣称数据库阻止了它。

## Invocation 资源边界

当前 production executor 已实现并在 child hello 中自检：

- package 在与平台不同的 UID/GID 和隔离 namespace 中运行；
- package snapshot 只读，scratch 独立且受有效容量约束；
- delegated cgroup v2 对整个进程树执行 memory/PID limit；
- monotonic deadline 覆盖 import、hook、helper/RPC、cleanup 和 settlement；
- stdout/stderr、result 和 RPC 都有 effective limit；
- hook 返回后先封闭 ctx/helper/broker ingress，再 `cgroup.kill` 并等待 `populated=0`；
- 没有未结算 helper/broker RPC 后才允许 rollback 或 COMMIT。

这些代码级检查不证明目标机器已经端到端满足条件。delegated cgroup、bubblewrap、独立 identity、
mount/PID namespace 或 quota scratch 任一在目标主机不可验证时必须拒绝运行，不得回退到宿主进程、
普通 process group 或 child-owned DB transaction。

这些边界限制资源和发布来源，不构成 hostile-code sandbox。尤其不能阻止 package 把它有权读取的数据
通过任意网络发送出去。

## URL 与网络

平台 helper 在发送前拒绝畸形 URL、内嵌凭据、控制字符和本地/内网地址，并按规范 apex hostname 使用
PostgreSQL fixed-window policy；数据库/lock/commit 不确定时 fail closed。POST helper 不自动重试。

这些保证只适用于平台 helper。package 被明确允许自建网络 client、raw socket 和子进程，可能绕过
URL policy、per-request response limit和 apex rate limit，只可靠受到 invocation 总资源边界约束。文档、
readiness 和 UI 不得把 helper policy 描述成全局 outbound firewall。

当前 Linux executor 为保留任意直连和 raw socket，显式共享宿主 network namespace，并在 package
identity 中保留 `CAP_NET_RAW`。因此 trusted package 理论上可以访问宿主 localhost 服务，并通过
`AF_PACKET` 观察或注入宿主网络流量；这不是网络隔离边界。若未来改为运行不可信 package，必须使用
每 invocation 独立 network namespace 加 veth/NAT 或 pasta/slirp 等受控 egress，并只在该 namespace
内授予 raw capability；简单 `unshare-net` 会同时切断用户已要求保留的任意联网能力。

## Validation、激活与 transaction settlement

Validation 必须在 global exclusive execution gate 内、平台代持 transaction 中严格执行一次
`prepare → trial`，然后封闭/清空 invocation并始终 rollback。数据库不可用时不得运行 hook；人工审核
期间 transaction 和 gate 已释放。

正式接受先固定 accepted source/release，再在 global+package exclusive gate 内只运行 `prepare`。只有
cleanup、package/binding/job CAS 和 COMMIT 都明确成功才激活。COMMIT 结果不确定时保留 recovery state，
重读数据库判定；禁止调用 rollback后宣称外部/数据库效果未发生。

正常 `router.run` 同样使用平台 transaction。结果校验、进程/RPC cleanup 发生在 COMMIT 前。失败在
COMMIT 前 rollback；COMMIT 不确定返回 indeterminate并停止后续 DB-dependent 流程。

## 内容持久化与回放

普通 fetch 和 package 返回默认不保存内容。这能减少数据面，但不是安全净化：package 仍可通过
`ctx.db`、`store_artifact`、archive capture 或外部服务主动保存数据。

公开 replay 只读取显式 archive capture，APP 与 REPLAY origin 必须分离，缺失内容不回源。Artifact、
capture 和 request-body API 不应向模型或 package 泄漏宿主 storage path。

## 高风险管理动作

fresh schema reset、credential 变更、candidate accept/reject、package delete 和 replacement rebinding 都
需要显式 operator 动作和旧值 CAS。删除非零 package 先建立 durable fence、结算 current/pending 引用、
排空 frame，再删除 package row/ref/runtime；不自动删除或迁移任何业务表。

项目尚未投入运行，所以不提供旧库 upgrade、backfill、downgrade 或兼容恢复。开发库 reset 是数据丢失
操作，目标必须是明确的未投入使用数据库，不能对共享 schema 猜测执行。
