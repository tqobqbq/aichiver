# Site-AI Package 审核、发布与删除

本文描述 fresh package lifecycle。package 状态只有 `updating` 和 `active`；modify/reject/accept 是人工动作，
job state 是可恢复工作流协调态，都不是额外 package status。

## 治理单位与 binding

审核单位是完整 package tree。package 内没有 crawler、codec、plan 或普通 Python 文件的独立身份、状态、
trial 次数或 approval。

每个 apex 分别保存：

```text
current  = site_ai_package_id
pending  = pending_site_ai_package_id
waiting  = site_ai_package_waiting
```

workflow 生成、验证、人工修改和人工拒绝都不会提前改变 current。pending 可以等于 current（同 package ID
原地改代码），也可以是新/复用 package。只有人工接受的激活 transaction 会把 candidate binding 切为
current；删除当前 package 时按 replacement 重绑是唯一管理例外。

## 进入 workflow

LLM 可以决定：

- **none**：不创建、不复用；不产生 package row；
- **create**：分配永不复用的新 ID，创建 `updating` row；
- **reuse**：选择已有非零 active package，并可继续修改代码；
- **change**：在同一个已有 package ID 内更新代码；
- **repair**：修复已确认的 package-level deterministic error；package 保持 `updating`；
- **delete**：package-wide coordinator，不要求 apex owner。

普通 workflow 由 apex 发起。同一个 apex 同时最多一个 unfinished job，同一个非零 package 同时最多一个
writer；行锁、claim owner/expiry、单调 claim epoch和旧值 CAS串行化。package `0` 不进入 create/reuse/
change/repair/delete。

## 候选与验证

候选位于 Git 外的 job workspace。完整 tree digest 固定静态检查、rollback validation、人工 diff/files
和最终 commit。任何字节、路径、file mode 增删都会清旧 digest并要求完整重验。

一次 validation 只执行：

```text
prepare(ctx) → trial(ctx) → cleanup → ROLLBACK
```

平台不设置 retry count。candidate hook 失败、worker crash或人工 modify 后，LLM 决定是否继续；每个新
digest 从头验证。只有验证成功并 sealed digest 的 job 能进入 `awaiting_review`。durable `reviewed.json`
还绑定产生该审核轮的 `reviewed_epoch`，其值等于 job 当前 `claim_epoch`；digest 相同不代表审核轮相同。
LLM 主动停止时按 none/create/change/repair 分支结算，不伪造成 reject review。

第一次实际改变 `lifecycle.py` 以外的文件时，已有 package 进入 `updating`，引用它的所有新 request
取消；只改变 `lifecycle.py` 时可在审核期间保持旧 snapshot active，但接受发布前仍短暂 fencing/drain。

## 人工动作

### Modify

正常路径以 `awaiting_review + expected digest + expected review epoch` CAS：覆盖最新有界 instruction、
清 digest、回到生成并保持 waiting。`activation_failed` 没有 digest，但专用 CAS 也必须匹配 expected
review epoch；修订后必须重新完整验证和审核。

### Reject

- create：清 candidate/ref/runtime，删除新 package row，ID 永不复用；
- ordinary change/reuse：若尚未推进未激活 accepted ref，恢复上一个 accepted release并将 package 置 active；
- repair：保持 package updating，因为旧代码已知错误；
- accepted ref 已推进但激活失败：不能直接回启旧代码；保留 updating、pending/waiting、recovery job/base，
  回到 `activation_failed`，后续修订或恢复旧 tree 都必须作为新 candidate 重新接受。

拒绝先以 state + expected digest + expected review epoch 把 job CAS 到可恢复的 rejecting intent，再做
文件/ref清理，最后短 transaction 清 pending/waiting、恢复 status或删新行并删除 job。crash 后
reconciler 续跑，不用孤立文件猜测结果。

### Accept

Accept 以 state + expected digest + expected review epoch 锁定本轮 proof。只有这一步产生 accepted commit：

1. 以同 package 上一个 accepted commit 为 parent，CAS 更新 `refs/packages/<id>/accepted`；
2. 整个 tree 相同则不创建空 commit；任何真实变化（包括仅 `lifecycle.py`）都会 commit；
3. 导出、校验并完成新的 immutable release；
4. 在 global+package exclusive gate内正式只运行 `prepare`；
5. 清空 invocation 后，以旧值 CAS 激活 package/binding/job并 COMMIT；
6. 确认 COMMIT 后完成 recovery ref/release清理并删除 finished job。

API/UI 以 job `claim_epoch` 展示 review epoch，并在动作请求中回传 `expected_review_epoch`。新审核轮即使
再次得到相同 digest，旧 epoch 的 modify/reject/accept 也必须 conflict，不能形成 ABA 命中。

Git/ref/export 失败时不运行正式 prepare。正式 transaction 在 COMMIT 前失败会 rollback，current不变，
pending/waiting和 updating recovery state保留。COMMIT 回包不确定时重读 package/job/apex 判定，不能盲目
重跑 prepare或宣称 rollback。

## Package Git

- package `0` 只在主项目 Git；
- 所有非零 package 共用一个 bare Git object store；
- 每包 accepted ref 形成独立线性历史；
- modify/reject/LLM 中间稿不 commit；
- 数据库不保存 commit/OID/version，accepted ref 是源码真相；
- runtime release 只是可重建导出，不可反向提升为 source truth；
- 数据库与 durable bare Git必须作为协调备份/恢复单元。

accepted ref 表示人工接受，不单独证明正式 prepare 已激活。只有 package `active` 且 runtime snapshot
有效，路由才准入。

## 更新期间的路由

更新先关闭新 package frame，再等待旧 frame完成；超时终止整个旧 invocation。frame清零前不得切换
runtime pointer。新 request 可靠确认 waiting/updating 后直接取消，不等待、不 fallback 到 package `0`，
也不尝试 pending。

Scheduler 取消会推进本轮 cursor，但不写 network attempt、success/failure或结果；同步 API/render只返回
取消。global maintenance或数据库/COMMIT结果不确定时不推进。

## 删除非零 package

删除是可恢复 saga，不是直接 `DELETE`：

1. 在第一个短 transaction 中锁 target，创建/接管 target-scoped delete job，并立即把 target置 `updating`；
2. fence 后禁止新 workflow/reuse/binding选择 target；
3. 结算全部 current/pending冲突；仅 pending引用 target 的候选 binding 被取消；
4. 为每个 current引用选择 active replacement（默认 `0`），写入各 apex pending并保持 waiting；
5. 关闭新 frame并排空旧 frame；
6. 最终 transaction 复查完整引用集合和 replacement active，原子切 current、清 pending/waiting、删除 job
   和 package row；
7. COMMIT 后清 runtime/ref/candidate，失败由 orphan cleanup重试。

`ON DELETE RESTRICT` 是遗漏引用的最后保护。COMMIT 不确定时先重读 DB。删除永不自动 drop、迁移或
猜测 package 使用过的业务表，也不复用 package ID。

## 恢复不变量

任何 crash 后，只允许收敛到：

- 旧 current + 可恢复的 updating/pending/waiting；或
- 新 current + active package + 完整 runtime snapshot。

不得运行半发布 snapshot、从 pending路由、把未知 COMMIT 当失败重做或在已知坏包上清除 updating fence。
实现是否达到这些不变量必须用真实 PostgreSQL、Git/FS crash injection 和 production gate integration test
证明；文档本身不构成证明。
