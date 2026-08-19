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

一次 validation 在同一个一次性 trusted worker 和 root transaction 中执行：

```text
pin sealed candidate → prepare(ctx) → frontend candidate validation → trial(ctx) → ROLLBACK
```

无 frontend 时中间步骤为空；无论成功或失败都不提交 candidate 的数据库效果。平台不设置 retry count。candidate hook
失败、worker crash或人工 modify 后，LLM 决定是否继续；每个新 digest 从 `prepare` 开始完整验证。只有验证成功并 sealed
digest 的 job 能进入 `awaiting_review`。durable `reviewed.json`
还绑定产生该审核轮的 `reviewed_epoch`，其值等于 job 当前 `claim_epoch`；digest 相同不代表审核轮相同。
LLM 主动停止时按 none/create/change/repair 分支结算，不伪造成 reject review。

第一次实际改变 `lifecycle.py` 以外的文件时，已有 package 进入 `updating`，引用它的所有新 request
取消；只改变 `lifecycle.py` 时可在审核期间保持旧 snapshot active，但接受发布在改变 accepted ref/runtime
pointer 前仍须先进入 `updating`。该 fence 只停止新准入，不排空或取消已 pin 的 operation。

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

Accept 以 state + expected digest + expected review epoch 锁定本轮 proof，并冻结包含 job/package、reviewed
digest、expected predecessor 和 expected-old CAS 的 activation identity。只有这一步产生
accepted commit：

1. 先把 job 切到 publishing，把 package 置为 `updating`；在此之后才允许改变 accepted ref/runtime
   pointer；
2. 以同 package 上一个 accepted commit 为 parent 准备 commit；整个 tree 相同则不创建空
   commit，任何真实变化（包括仅 `lifecycle.py`）都会 commit；
3. 导出并校验 exact immutable source release，再以 expected predecessor CAS 推进 accepted ref 和
   runtime pointer，形成完整 frozen activation envelope；
4. `activation_prepare` 只按 frozen envelope pin reviewed release，在一个 root transaction 中运行 `prepare`；
5. 如果注册 frontend，以冻结的 source + registration identity 生成 revision，先将替换过 exact base
   placeholder 的 browser tree fsync 并原子发布；
6. 把 `prepare` effects、periodic/frontend registration、immutable manifest 或 tombstone、retention 和
   package/apex/job activation CAS 在该 root transaction 中一次 COMMIT；
7. 只有 COMMIT 明确成功或 durable readback 证明已提交后，才清理 candidate/recovery refs 并删除
   finished job。

API/UI 以 job `claim_epoch` 展示 review epoch，并在动作请求中回传 `expected_review_epoch`。新审核轮即使
再次得到相同 digest，旧 epoch 的 modify/reject/accept 也必须 conflict，不能形成 ABA 命中。

Git/ref/export 失败时不运行正式 prepare。正式 transaction 在 COMMIT 前失败会 rollback，DB current
不变，pending/waiting 和 updating recovery state 保留；先行 durable 但不可达的 source/browser tree 留给精确
identity readback 复用或离线 GC。COMMIT 回包不确定时重读 workflow/ref/pointer/DB facts 判定，不能
盲目重跑 prepare 或宣称 rollback。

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

## 更新期间的准入

`updating` 是新 operation 的 admission fence，不是 revision drain/lease。它禁止以该 package 为 source 的新
process/render/periodic、尚未首次解析的 cross-apex target 以及 current static/action。新请求显式
取消或失败，不等待、不 fallback 到 package `0`，也不尝试 pending。只有已冻结的本轮
`activation_prepare` 可以按 exact envelope 继续；它不通过 current live resolver 重新选择 target。

已在一次 operation 内 pin predecessor source/target 的 worker、已 pin manifest/browser tree 的 static request，以及已通过
currentness admission 的 frontend action 继续使用原 snapshot 完成；activation 不取消它们，也不把它们
切换到新 code。因此新 `prepare` 中的 DDL/data mutation 必须与 predecessor 在途代码 online-compatible。
破坏性 schema/data migration 只能停止所有 app/coordinator/worker 节点，取得离线全局 barrier 后执行。

Scheduler 在 fence 后的未准入 URL 会按取消分支推进本轮 cursor，但不写 network attempt、
success/failure 或结果；已准入 operation 按它 pin 的 snapshot 正常结算。global maintenance 或数据库/
COMMIT 结果不确定时不推进。

## 删除非零 package

删除是可恢复 saga，不是直接 `DELETE`：

1. 在第一个短 transaction 中锁 target，创建/接管 target-scoped delete job，并立即把 target 置
   `updating`；
2. fence 后禁止新 workflow/reuse/binding 选择 target，但不取消已 pin operation；
3. 结算全部 current/pending冲突；仅 pending引用 target 的候选 binding 被取消；
4. 为每个 current引用选择 active replacement（默认 `0`），写入各 apex pending并保持 waiting；
5. 最终 transaction 复查完整引用集合和 replacement active，原子切 current、清 pending/waiting、cascade
   package-owned periodic/frontend rows，并删除 job 和 package row；
6. 该 COMMIT 是截断新 source/target/static/action/periodic/activation admission 的线性化点。已 pin source/
   target/static tree 或已通过 action currentness admission 的 operation 允许结束；terminal owner/job CAS 失败时
   它的标准根事务必须 rollback，不得复活 package；
7. COMMIT 后只撤销 runtime pointer/DB reachability 并清理未发布的私有 candidate。曾经 accepted 的
   source/browser bytes 在线保留，只能在全部节点停止并取得离线全局 barrier 后物理 GC。

`ON DELETE RESTRICT` 是遗漏引用的最后保护。COMMIT 不确定时先重读 DB。删除永不自动 drop、迁移或
猜测 package 使用过的业务表，也不复用 package ID。

## 恢复不变量

ref/pointer 可能在 DB activation COMMIT 前已按 frozen envelope 前进，因此 recovery 必须同时重读
workflow/ref/pointer/DB，不能只看 package status 或某个文件。任何 crash 后，只允许收敛到：

- DB 仍是 predecessor current，package 保持 updating/pending/waiting，并保留可分类的 frozen activation
  journal；或
- target current + active package + 完整且 identity 自洽的 source/frontend snapshot。

不得运行半发布 snapshot、从 pending 路由、把未知 COMMIT 当失败重做、删除已 pin operation
仍在使用的 immutable bytes，或在已知坏包上清除 updating fence。
实现是否达到这些不变量必须用真实 PostgreSQL、Git/FS crash injection 和 production gate integration test
证明；文档本身不构成证明。
