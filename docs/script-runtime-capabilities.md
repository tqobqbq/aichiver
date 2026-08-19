# Site-AI Trusted Runtime Access

本文件保留为旧链接的现行说明，不定义 capability allowlist。Site-AI package 是 fully trusted 应用代码；平台没有
manifest grant、AST permission、网络隔离或数据库权限隔离。

## Package 可以做什么

`router.route` 选出的 handler、`lifecycle.prepare/trial`、`periodic.py:TASKS` 和 `frontend.py:handle` 都可以：

- 使用应用 DSN 和原生数据库 driver，读写任意项目表或另开 connection；
- 使用 `ctx.db` 参与当前 root transaction；
- 通过 `ctx.http`、`ctx.browser`、`ctx.archive` 或任意自建 client 访问网络；
- 读写可达文件、使用对象存储、启动线程和 subprocess；
- import 共享 SDK、全部 package source 和内部 `aichiver` 模块；
- 直接修改 durable frontier 或治理事实。

标准 context adapter 提供 canonicalization、typed result、CAS 和事务组合，目的是减少合作代码的错误。它们不阻止 package
绕过。人工审核和部署信任是唯一 Python 代码安全边界。

## Disposable Process 提供什么

每个 operation 在一个新 worker 中运行，结束后关闭 root connection 并 reap 已知 process group。它降低普通 globals、
module cache、thread 和 connection 被无意复用的风险，也允许 supervisor 对失联 operation 做明确 recovery。

它不限制代码能访问的资源，不保证恶意或主动绕过代码被终止，也不建立 secret、network、filesystem、database 或
package-to-package 隔离。

## Root Transaction 提供什么

标准 operation 将 `ctx.db` 和 direct helpers 绑定一个 root transaction，并按 typed operation result COMMIT 或 ROLLBACK。
只有通过该 transaction 的数据库 effects 参与原子 settlement。额外 connection、HTTP、文件、subprocess、sequence 和
外部服务 effects 不受 root rollback 控制，也不保证 exactly-once。

## 审核规则

静态 contract validation 只证明文件、签名和 typed shape；dynamic validation 只证明 candidate 在一次
`prepare -> trial -> rollback` 中按预期运行。两者都不是安全验证。审核必须按完整源码和 dependency 评估 package 将获得的
应用权限。
