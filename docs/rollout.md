# Site-AI Package 审核、激活与删除

本文说明当前 package lifecycle；运行与事务合同见[Package Runtime 合同](site-ai-package-runtime-contract.md)，
作者入口见[作者指南](script-authoring.md)。项目采用 fresh schema，不保留旧 workflow 或删除流程。

## Current 与工作流事实

Package 0 直接随主项目 Git 和应用 deployment 发布，不进入 Site-AI 修改或删除。非零 package 的 current source
只由 `site_ai_packages.current_commit_oid` 表示；`is_active` 决定能否接受新调用。Git refs 保持 commit 可达，
源码导出可由 Git 重建，导出、验证和 Runtime 共用 `RuntimeSnapshot`。Frontend URL revision 直接使用 current commit OID，
只保留 current 的物化文件，请求时不自动重建丢失文件。Package 0 使用 `deployment`，每次启动重新物化且响应禁用缓存。
Frontend registration 保存在 package 行，与 current 同事务更新；没有 release manifest 表、编码 token 或旧版本保留期。

每个 apex 保存 current package、pending package 和 waiting。生成、验证和人工审核保留原 current；激活成功时才原子切换。
同一个 apex 至多有一个未完成 job，同一个非零 package 至多有一个 writer；短事务行锁、claim epoch 和旧值 CAS 负责协调。

工作流只有九种状态：

| 状态 | 含义 |
|---|---|
| `queued` | 等待执行 |
| `generating` | 选择目标或修改 candidate |
| `validating` | 验证 exact candidate commit |
| `awaiting_review` | 等待人工审核已验证 commit |
| `publishing` | 对已接受 commit 执行正式 prepare 和激活 |
| `succeeded` | 激活已提交 |
| `failed` | 工作流失败并完成终态结算 |
| `cancelled` | 工作流取消 |
| `rejected` | 人工拒绝候选 |

Selection 可以选择不建立 package、create 或 reuse；针对已有 package 的 change/repair 使用同一流程。
删除是独立同步操作，不是 job operation。终态 job 行保留，临时 refs 和 candidate workspace 在结算后清理。

## Candidate 与验证

模型编辑 Git 外普通 candidate 目录；支持的流程由宿主写入 bare `packages.git` 并保存 `candidate_commit_oid`。
job ref 按 `job_id/claim_epoch` 隔离，每个 claim 只有一条 current ref，package revision ref 按 commit 保持已发布 source 可达。
相同 Git tree 可以复用现有 commit，不建立第二套 source 摘要或 snapshot。

静态检查、动态验证和人工文件浏览都读取 exact commit export，后续 workspace 修改不会改变已验证对象。
验证在一次性 Cell 内导入所有存在的固定入口，并在一个 root transaction 中执行：

```text
exact commit → prepare() → trial() → ROLLBACK
```

只有两个函数正常返回并完成 rollback 才算验证成功；Cell 或结果丢失时，下一次完整验证仍从 prepare 开始。
验证使用正常 package resource 目录。额外数据库连接、HTTP、文件、对象存储、subprocess 和 sequence effect 不随 root
transaction 回滚。Authoring LLM 是受信代码，拥有正式数据库完整 SQL；人工 Accept 不是这些外部 effect 的提交门。

## 更新与共享 drain

已有 package 开始 authoring 前取得 `runtime.drain(package_id)`：拒绝新 run，等待该 package 全部已接受 run 完成并清理，
并保留阻止冷启动的 sentinel。随后持久化 `is_active=False`，在生成、验证和人工等待期间持续保持停用。
其他 package 仍可运行，变更方可以在自己的 drain 内执行一次性 validation 或 activation。

服务存活期间，同一 drain 持有至工作流终态，包括失败；人工等待不占用数据库事务。关停释放进程内 drain，
持久 inactive 状态继续阻止旧代码冷启动。恢复后根据 job/current 事实继续处理，不从 refs 或 cache 猜测激活结果。

## 人工动作

审核请求同时绑定 `awaiting_review`、`expected_candidate_commit_oid` 和 `expected_review_epoch`；review epoch
使用当前 claim epoch。即使两个审核轮复用相同 commit，旧请求也不能命中新一轮。

| 动作 | 结果 |
|---|---|
| Request changes | 保存修改意见并回到 generating；新候选须重新完整验证和审核，drain 保留 |
| Reject | job 进入 rejected，清理 apex pending/waiting；已有 current 保留，仅在没有运行故障暂停时恢复 active，无 current 的新 package 保持 inactive |
| Accept | 进入 publishing，冻结原 current/apex binding，按已审核 commit 激活 |
| Cancel | 停止当前生成并等待退出，再结算取消和释放 drain；publishing 阶段拒绝取消 |

失败与取消也保留原 current 并清理 pending/waiting，但不解除 `runtime_paused`。
运行故障只有已审核修复 activation 或 LLM 明确的原版继续决定才能解除，见[运行错误处置](site-ai-package-runtime-contract.md#运行错误处置)。
新建但未激活的 package 行可以保持 inactive，之后按引用检查删除；
ID 不复用。GLOBAL_NOTES 的 AUTO/MANUAL 更新独立于以上审核，见[运维指南](operator-console.md)。

## 激活事务

Accept 后依次完成：

1. 保持 shared drain，准备 exact commit 的 revision ref 和源码 export。
2. 读取可选 `frontend.json` 中必需的字符串 `name/static_root`，准备该 revision 的静态文件；不在激活时运行 build。
3. 一次性 Cell 从该 commit 执行正式 `lifecycle.prepare()`。
4. 在 prepare 的同一个 root transaction 内提交业务写入、prepare 注册的 periodic facts、frontend facts、
   `current_commit_oid`、active、apex binding 和 job succeeded。
5. 确认提交后清理非 current 的 frontend 文件与 job refs/workspace，释放 drain；下一次调用由新 Cell 加载新 current。

数据库 COMMIT 是激活的唯一线性化点。Git ref、export 或 frontend bytes 预先存在只表示准备过文件，不表示已发布。
普通 live 调用采用 package COMMIT 后再由调用处结算 processing/schedule 的两个事务；上述 activation 是明确的原子发布例外。

若 activation 的提交确认丢失，先等一次性进程退出，再锁定并读取该 job 的具体事实：已是同 commit 的 succeeded 时只清理，
不重跑 prepare；仍是本轮 publishing 且可确认未提交时回到 generating，修复后重新验证和审核。无法读取或事实冲突时报告
不确定结果，不能从文件存在性推断成功，也不建立通用 operation ledger。

准备新 frontend 文件时仍保留原 current 文件，直到读取到确定的激活结果。明确回滚后清理未发布文件；确认成功后只保留
新 current，若新版本移除了 frontend 则清理整个 browser revision 集合。清理失败留下不可访问的文件垃圾，由维护命令回收。
旧 revision 静态请求返回 410，action 返回 409；失败或结果不确定的 action 不自动重试。

## 同步删除

非零 package 删除使用同一个 shared drain，先等待已有调用完成，再在短事务内复查引用。以下情况拒绝删除：

- Package 0；
- 仍被任意 apex 的 current 或 pending 引用；
- 仍有 enabled crawl plan；
- 仍有未完成 authoring job。

解除引用后，事务删除 package 和相关平台事实；COMMIT 后清理该 package 的 job/revision refs、源码/frontend cache
和 resource 目录。清理失败会留下待维护的文件垃圾，不改变已经提交的删除事实。

删除不会选择 replacement、自动重绑 apex 或建立删除 saga，也不推测、drop 或迁移 package 的业务表。
数据库、bare Git、packfile、package resources 与 current frontend 文件需要协调备份。
真实 PostgreSQL、Git/FS 故障和进程提交确认丢失的验证结果统一登记于
[当前状态与债务](current-state-and-architecture-debt.md)。

## 显式维护入口

上面各处"待维护"的文件垃圾由唯一的显式命令回收，没有常驻 daemon，也没有通用维护账本：

```bash
python3 -m aichiver maintain
```

先按[本机配置](setup-local.md#本机配置)导出 `.env.local`。该命令取得 serve 启动时使用的同一把 PostgreSQL leadership，
因此必须在 serve 停止时运行；serve 正在运行时输出
`{"error_kind": "maintenance_unavailable"}` 并以 1 退出。一次执行按固定顺序进行：

1. 读取权威数据库事实：非零 package 的 current commit、frontend registration，以及未结束 job 的 claim epoch 与 candidate commit。
2. 清理失效 claim workspace 与其 job ref、崩溃遗留的 staging、确认不可达的源码导出和 frontend 文件。
   源码导出保留 current 和未完成 candidate；frontend 只保留仍有 registration 的 current，包括更新期间 inactive 的原 current，
   以便 reject/cancel 后恢复。Package 0 的 deployment 文件由应用启动负责替换，维护命令跳过。
3. 执行带 14 天 grace 的 cruft GC；current 与未完成 candidate 由 revision/job ref 保持可达。
4. 打印 `status` 与 `cleaned` / `failed` 明细。存在 failed 时以 1 退出。

中途失败可以直接重跑：每次执行都从 current 与 unfinished job 的权威事实重新计算回收集合。
