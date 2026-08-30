# Site-AI Package 审核、激活与删除

本文定义 fresh package lifecycle。package 状态只保留 `updating` 与 `active`；Modify、Reject、Accept 是人工动作，job state 是可恢复协调态，不增加第三套 package status。

本合同采用以下唯一 source 事实：

- Package 0 直接属于主项目 Git 与应用 deployment，不进入 Site-AI workflow；
- 非零 package 的当前运行 revision 只由 `site_ai_packages.current_commit_oid` 表示；
- Git 保存 immutable commit object，ref 只用于 reachability；
- 不存在 moving accepted ref、runtime current pointer、candidate digest、package tree digest 或 `PackageTree` snapshot。

## 治理单位与 binding

审核单位是一个 exact Git commit 所表示的完整 package revision。package 内没有 crawler、codec、plan 或普通 Python 文件的独立 approval/status。

每个 apex 保存：

```text
current  = site_ai_package_id
pending  = pending_site_ai_package_id
waiting  = site_ai_package_waiting
```

workflow 生成、验证、Modify 和 Reject 不提前改变 current binding。只有 Accept 后的 activation transaction 才能切换 package revision 或 apex binding；删除 current package 时按 replacement 重绑是唯一管理例外。

## 进入 workflow

LLM 可以决定：

- **none**：不创建、不复用，不产生 package row；
- **create**：分配永不复用的新 ID，创建 `updating` row，`current_commit_oid=NULL`；
- **reuse**：选择已有非零 package，并可继续修改；
- **change**：在同一个 package ID 内更新 source；
- **repair**：修复已确认的 package-level deterministic error；
- **delete**：执行 package-wide 删除协调。

普通 workflow 由 apex 发起。同一个 apex 同时最多一个 unfinished job；同一个非零 package 同时最多一个 writer。行锁、claim owner/expiry、单调 `claim_epoch` 与旧值 CAS 串行化。Package 0 不进入 create/reuse/change/repair/delete。

## Candidate Git

candidate 是 Git 外普通可写目录，模型看不到 Git metadata。宿主是唯一 Git writer，并复用项目已有的单一 bare `packages.git`。

最小 ref topology：

```text
refs/jobs/<job_id>/<claim_epoch>/current
refs/jobs/<job_id>/<claim_epoch>/best
refs/packages/<package_id>/revisions/<commit_oid>
```

规则：

1. 宿主使用 job-private Git index 执行 `git add -A` 与 `git write-tree`；Git tree 是提交内容的直接来源，不构造内存 bytes tree；
2. 若新 tree 与 current commit 的 tree 相同，复用 current commit，不创建 no-op commit；
3. 否则以 current commit 为 parent 创建一个新 commit，并 CAS 更新 job current ref；
4. validation 成功且质量优于当前 best 时更新 best ref；Repair 回归时把 candidate workspace/current ref 恢复到 best；
5. 不建立永久 attempt ref；失败 commit 失去引用后由普通 Git maintenance 回收；
6. `llm_jobs.candidate_commit_oid` 保存当前 candidate revision，API、review 与 workflow CAS 使用 commit OID；
7. Git tree/blob OID 只是 Git 内部写入、读取与 no-op 判断事实，不进入额外业务字段；
8. 不存在 `PackageTree`、candidate SHA-256、bytes snapshot、snapshot materialization 或第二套 restore/export。

静态检查、dynamic validation 与人工 review 都从 exact commit 导出目录，不读取仍可编辑的 workspace。后续 workspace 修改不会改变已验证结果。

## Validation

一次 validation 在同一个 disposable trusted worker 与 root transaction 中执行：

```text
exact commit export
→ prepare(ctx)
→ frontend candidate validation
→ trial(ctx)
→ ROLLBACK
```

无 frontend 时中间步骤为空。只有两个 lifecycle 函数正常返回且 rollback 明确成功，validation 才成功。worker/result 丢失时对同一 commit 从 `prepare` 重跑，不从 `trial` 续跑。

Validation 只能回滚它拥有的 root transaction。Authoring LLM 对正式数据库执行的完整 SQL、额外 connection、HTTP、文件、对象存储、subprocess 与 sequence effect 不会被 validation 撤销；人工 review 也不是这些 effect 的提交门。

成功 job 进入 `awaiting_review`，并以：

```text
candidate_commit_oid
review_epoch = claim_epoch
```

作为本轮 review CAS。相同 commit 在新的 review epoch 中仍是新的人工动作轮，旧请求不得形成 ABA 命中。

## 人工动作

### Modify

以 `awaiting_review + expected candidate_commit_oid + expected review_epoch` CAS：

- 保存新的有界 instruction；
- 回到 generation；
- 保留 package updating/waiting；
- 模型继续修改普通 candidate directory；
- 新 commit 必须重新完整 validation。

### Reject

- create：取消 pending binding，删除未激活 package row 与 job；package ID 不复用；
- ordinary change/reuse：数据库 current commit 从未提前改变，因此恢复 package active 并保留原 `current_commit_oid`；
- repair：保持 updating，因为原 current revision 已知有问题；
- activation failure：数据库 current commit 若仍是 predecessor，则可回到 `activation_failed` 后继续修改或重试同一 commit。

Reject 先以 state + expected commit + expected review epoch 写 rejecting intent，再结算数据库事实。COMMIT 后删除 job refs与可重建 candidate workspace；不可达 Git object 由 maintenance 回收。

### Accept

Accept 以 `awaiting_review + expected candidate_commit_oid + expected review_epoch` 冻结：

```text
job_id
claim_epoch
package_id
candidate_commit_oid
expected_current_commit_oid
expected apex/package facts
frontend registration identity纯解析自candidate commit根的可选frontend.json
```

`frontend.json`不存在表示不注册；存在时必须是只含`name/static_root`的strict object。该identity属于frozen activation envelope，
不新增`llm_jobs` registration列，也不由`prepare`动态修改。

执行顺序：

1. job 进入 publishing，package 置 updating；新 operation admission 停止；
2. 创建或确认 immutable revision ref `refs/packages/<package>/revisions/<commit>`，使 commit 保持 reachable；
3. 创建或确认 `runtime/releases/<package>/<commit>` immutable export；该目录只是可重建 cache；
4. 从exact commit纯解析`frontend.json`，并按该registration创建或确认revision-addressed frontend bytes。浏览器文件必须已进入被审核 commit，activation 不运行非确定性 build，也不计算额外 materialized tree digest；
5. 启动 `activation_prepare`，只加载 frozen commit；
6. 在同一个 root transaction 中运行 `prepare`，并提交 prepare effects、periodic registration、已冻结frontend facts/retention、`site_ai_packages.current_commit_oid`、package/apex/job CAS；
7. 只有 COMMIT 明确成功或数据库 readback 证明成功后，才删除 job refs、candidate workspace 与 finished job残留。

Git ref、runtime export 与 frontend bytes 都在 DB transaction 前准备，因此失败可能留下垃圾；它们不表示 current revision。数据库 `current_commit_oid` 是唯一 activation 线性化点。

## COMMIT unknown 与恢复

不再存在 accepted ref/runtime pointer/DB 三方 recovery。恢复只读取数据库和 frozen job identity：

| 数据库事实 | 处理 |
|---|---|
| current 仍是 expected predecessor，job 仍 publishing/updating，claim/commit 一致 | 确认旧 worker 已结束后，可对同一 commit 从 `prepare` 重试 |
| current 是 target，package active，pending/waiting 已结算，job terminal 或已删除 | activation 已提交；禁止重跑 `prepare`，只做幂等 cleanup |
| current、job、claim、apex facts 不匹配 | fail closed，报告 indeterminate，停止自动推进 |

`candidate_commit_oid == expected_current_commit_oid` 的 no-op activation 合法。此时仍通过 DB package/apex/job facts区分是否提交，不能从 Git ref或export存在性猜测。

## Package Git 与 runtime cache

- Package 0 只在主项目 Git，运行时直接读取应用 deployment source；
- 非零 package 共用一个 bare `packages.git`；
- `site_ai_packages.current_commit_oid` 是 current source truth；
- immutable package revision ref只防止 Git GC，不表示 accepted/current；
- job refs绑定 `job_id + claim_epoch`，防止旧 claim 对新 claim 的 ABA 写入；
- runtime release 和 frontend revision directory都是可重建cache；
- 不保存 runtime pointer；operation 从数据库读取 commit OID并派生 release路径；
- 数据库与 bare Git仍应协调备份，因为数据库可能引用 Git commit object；cache不需要作为source truth备份。

## 更新期间的准入

`updating` 是新 operation 的 admission fence，不是 revision drain/lease。它禁止以该 package 为 source 的新 process/render/periodic、尚未首次解析的 cross-apex target 以及 current static/action。新请求失败或取消，不等待、不 fallback 到 Package 0，也不读取 pending revision。

已在一次 operation 中 pin predecessor source/target 的 worker、已 pin frontend revision 的 static request，以及已通过 currentness admission 的 frontend action可以使用原revision完成。新 `prepare` 的数据库变化必须与 predecessor 在途代码 online-compatible；破坏性 migration只能在全节点 stop-new、drain/terminate 后执行。

## 删除非零 package

删除是 DB-authoritative 可恢复 saga：

1. 锁 target并创建/接管 delete job，立即置 updating；
2. 禁止新 workflow/reuse/binding选择target，不取消已pin operation；
3. 取消仅pending引用；
4. 为current引用选择active replacement（默认0），写pending/waiting；
5. 最终transaction复查引用集合和replacement，原子切current、清pending/waiting、删除package-owned periodic/frontend rows、job与package row；
6. COMMIT是删除的线性化点；已pin source/target/static或已通过action admission的operation可以结束，但terminal CAS失败时其root transaction必须rollback；
7. COMMIT后删除该package的job refs、无DB/frontend reachability的immutable revision refs以及runtime/frontend cache；Git object按maintenance grace回收。

删除不自动drop、迁移、归档或猜测package业务表，也不复用package ID。`ON DELETE RESTRICT` 是遗漏引用的最后保护。

## 恢复不变量

任何 crash 后只允许收敛到：

- DB current仍是predecessor，package保持updating/pending/waiting并保留同一candidate commit的可恢复job；或
- DB current是target，package active，binding与frontend/periodic事实完整提交。

Git refs和cache不得反向覆盖数据库，不得从candidate workspace、export目录或文件mtime猜测current revision。实现必须用真实PostgreSQL、Git/FS故障注入和worker COMMIT-ack-loss测试证明；文档本身不构成证明。
