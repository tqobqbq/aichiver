# Site-AI Package 与存储简化：现行设计与实现说明

状态：owner 已确认语义；fresh 主线已经落到当前 dirty working tree。代码边界和聚焦测试已经存在，真实 PostgreSQL、目标 Linux 主机、crash matrix 和全量回归仍是交付验证门。本文早期允许 package 共享宿主 network namespace、直接联网或使用 raw socket 出站的设计已被取代；现行边界是无 egress package namespace + 宿主 helper 联网。

本文同时记录 Site-AI package、验证、人工审核、Git 发布、运行路由和默认零持久化的现行详细设计及 as-built 边界。产品约束以 `docs/requirements-and-framework.md` 为最高权威；当前高层组合见 `docs/architecture.md`，尚待证明的交付项见 `docs/current-state-and-architecture-debt.md`。历史设计、研究日志和旧 rollout 文档没有规范效力。

## 1. 规范范围与 as-built 结论

项目尚未投入运行，因此当前主线直接采用唯一 fresh baseline，不提供旧库 upgrade、backfill、downgrade、双写读取或旧目录迁移。本文描述的是现行语义和已经建立的代码边界，不再保留按阶段实施的历史方案；代码级存在与目标环境已通过交付验证仍须严格区分。

当前实现遵循以下核心结论：

- 不兼容、不迁移、不回填旧数据，直接重建 fresh schema。
- package ID 稳定，代码在同一 ID 下原地更新；只有 apex binding 可以切换 package ID。
- package 只有 `updating / active` 两种状态；审核的“修改 / 拒绝 / 接受”不是 package 状态。
- 当前绑定、候选绑定和 waiting 分开保存，审核前永不改 current。
- LLM 自己编写 `prepare` 和 `trial`，平台不规定 trial 次数；动态验证成功后仍必须人工接受。
- 验证中的数据库效果统一 rollback，接受时只正式运行 `prepare`。
- 非零 package 共用一个 bare Git，每个 package 有独立线性 accepted 历史；只在人工接受后 commit。
- package 可通过 `ctx.db` 操作任意项目表、通过平台 helper 请求公网目标并启动子进程；package 及其子进程在无宿主/公网 egress 的独立 network namespace 中，平台守住事务、发布一致性、文件来源、helper-only egress 和进程资源边界。
- 普通抓取仍默认零内容持久化，统一 record backend 和逐 trial 历史彻底删除。

## 2. 不可破坏的系统语义

### 2.1 Package 是唯一代码治理单位

- 一个非零 package 始终对应 `site_ai_packages` 一行和一个 package ID。新建且尚未接受的 updating package 可以暂时只有 candidate；active package 有已激活 accepted Git ref 和只读运行快照，`publishing/activation_failed` job 对应的 updating package 也可能已有尚未激活的 accepted ref/release。
- package 内没有 crawler、codec、router、plan 或普通 Python 文件的数据库身份、状态、审核行和 trial 计数。
- 多个 apex 可以引用同一个 package。package 不拥有 apex，也不保存生成来源 hostname。
- package 更新不创建“新版本行”，不改变 package ID。若只需改变共享 package 的部分使用者，正确做法是创建新 package 并只切换那些 apex。

### 2.2 当前 binding 在接受前不变

每个 apex 分开保存：

```text
site_ai_package_id          当前最后一次已提交 live binding
pending_site_ai_package_id  尚未激活的下一 binding：候选接受或删除替代
site_ai_package_waiting     是否正在生成、验证、审核、发布或删除结算
```

- 生成、验证、人工修改和人工拒绝都不提前改 current。候选 workflow 内只有接受会切换 current；显式删除 package 时重绑到已选替代 package 是唯一管理例外。
- package 自身没有“切换 package”的概念。接受时只有发起 workflow 的 apex 将 current 原子设为 pending。
- pending 可以等于 current，例如在同一 ID 内修改代码；也可以指向其他已有 package、新 package，或显式删除当前 package 时已选的 replacement。
- waiting 可以在 pending 尚未确定时为 true，因为 LLM 可能仍在决定不创建、复用还是新建。

### 2.3 默认 package `0`

fresh bootstrap 必须先创建：

```text
site_ai_packages(id=0, is_active=true)
```

对应代码为：

```text
scripts/site_packages/0/
  router.py
  lifecycle.py
  ...default implementation...
```

- `0/` 表示平台默认路由和默认处理，不再保留 `0.py`。
- `apex_domains.site_ai_package_id` 默认值是 `0`，绝不使用 `NULL` 表示默认路由。
- `0/` 跟随主项目 Git 和主项目 fresh-schema bootstrap，不进入 Site-AI candidate、审核或非零 package 发布流程。
- “不可修改”指 Site-AI workflow/API 不得修改或删除 `0`；项目维护者仍可随主项目代码正常更新它。

### 2.4 默认零内容持久化

- routed fetch、网络响应、解析结果和 `router.run` 返回值默认只存在于当前内存。
- 平台不自动创建 capture、Artifact、request body、统一 record、package provenance 或发现记录。
- package 可显式写表、提交 frontier URL、保存 Artifact 或保存 archive capture，也可以什么都不保存。
- 删除 `site_ai_record_views` 后不建立任何 locator、统一 JSON 行、物化视图或其他同义 backend。

## 3. Fresh schema

### 3.1 `site_ai_packages`

当前表只有：

```text
site_ai_packages
  id          INTEGER PRIMARY KEY
  is_active   BOOLEAN NOT NULL DEFAULT false
  created_at  INTEGER NOT NULL  # ProjectSecond
  updated_at  INTEGER NOT NULL  # ProjectSecond
```

wire/API只暴露两个由`is_active`派生的生命周期值：

- `updating`：新 package 尚未接受、已有 package 正在修改、正在发布，或 active 代码已被确认存在 package 级错误。
- `active`：当前 accepted ref、运行快照和必要数据库准备均已成功发布，可以接收新执行。

数据库不保存：

- apex ID、hostname、script ID 或 package 路径；
- manifest、contract、change plan、failure summary 或 review checkpoint；
- trial 次数、成功计数、失败原因或人工审核状态；
- predecessor、version、content hash、Git ref 或 commit ID；
- production 运行计数、软删除和回滚指针。

数据库不保存这两个字符串，也不为它们建立enum、codebook、CHECK或trigger；`false`表示`updating`，
`true`表示`active`。业务边界负责wire值映射，路由只在`is_active=true`时准入。

所有已分配的非零 package ID 全局永不复用，无论对应行后来因拒绝还是显式删除而消失。普通 ID allocator 从 1 单调前进，bootstrap `0` 不参与普通分配。

### 3.2 `apex_domains`

在现有 apex 字段之外保留：

```text
site_ai_package_id
  INTEGER NOT NULL DEFAULT 0
  REFERENCES site_ai_packages(id) ON DELETE RESTRICT

pending_site_ai_package_id
  INTEGER NULL
  REFERENCES site_ai_packages(id) ON DELETE RESTRICT

site_ai_package_waiting
  BOOLEAN NOT NULL DEFAULT false
```

两个 package ID 都建立普通索引。waiting 不单独建索引，除非最终查询计划证明有真实热查询需要。

数据库不强制`waiting/pending/is_active`的组合关系。原因是waiting=true且pending=NULL在LLM尚未选定
package时合法；其他流程一致性由apex行锁和旧值CAS保证。

### 3.3 `crawl_plans`

plan 的身份属于 apex，不属于 package 文件：

```text
crawl_plans
  apex_domain_id  INTEGER NOT NULL REFERENCES apex_domains(id)
  entrypoint      VARCHAR NOT NULL
  ...plan schedule/cursor fields...

UNIQUE (apex_domain_id, entrypoint)
```

- 上述身份列是 PostgreSQL 有符号 32 位整数；当前 schema 的完整整数宽度矩阵见
  `docs/persistence-principles.md`。
- `entrypoint` 是传给 `router.run` 的逻辑名称，不是 `文件.py:函数名`。
- package 原地更新或 apex 换 binding 都不自动清空 plan cursor。若新代码需要改变业务数据或 cursor 语义，由 accepted `prepare` 在同一正式事务中处理。
- 删除 `route_script_id`，也不增加 bound package version。

### 3.4 `llm_jobs`

`llm_jobs` 只保存尚未结束工作的协调信息：

```text
job_id
apex_domain_id           普通生成/修改必填；package-wide delete coordinator 可空
target_package_id       nullable，LLM 作出选择前为空
operation               create / change / repair / delete 等业务值
state                   generating / validating / awaiting_review / publishing /
                        activated / activation_failed / canceling / aborting /
                        rejecting / fencing / draining
review_instruction      nullable，有界，覆盖旧意见而非追加历史
candidate_digest        nullable，仅在完整验证成功后存在
claim_owner             nullable
claim_expires_at        nullable
claim_epoch             INTEGER NOT NULL DEFAULT 0；单调 fencing epoch，审核态时也是 review epoch
必要时间字段
```

- apex 和 target package 只保留必要外键；operation/state 以 coded `SMALLINT`
  持久化，不使用 PostgreSQL native enum，也不增加 CHECK。
- `fencing/draining` 只用于 `operation=delete`；这些是可恢复 job 协调态，不是额外 package status，package 仍严格只有 `updating/active`。
- 候选源码、diff、trial 内容、网络响应、LLM transcript 和逐次错误不写入数据库。
- claim 查询只在实际查询计划需要时建立一个最小索引，不预建状态组合索引集合。
- workflow 和发布后清理全部完成即硬删除 job；不把它变成历史审计表。

### 3.5 必要数据库约束的边界

只保留：

- 主键；
- 上述必要 `NOT NULL` 和默认值；
- current/pending/package/plan/job 的必要外键；
- `(apex_domain_id, entrypoint)` 唯一约束；
- current/pending 路由与反向删除所需索引。

明确不增加：

- package lifecycle enum/CHECK、ID 正负 CHECK、JSON schema CHECK；
- waiting/pending 工作流 CHECK；
- 自动修正状态的 trigger；
- package hash/version/审核/trial 计数；
- 表来源、package 所有权或跨 package 权限元数据；
- 软删除字段。

这些约束减少了普通路由写放大和 schema 复杂度，但也意味着任意 SQL 若直接破坏控制表，数据库不会替业务层修复；第 15 节明确记录这一受信任代码取舍。

### 3.6 Fresh schema 中直接删除的概念

| 旧概念 | Fresh schema 处理 |
|---|---|
| `crawler_scripts` | 不创建；package 是唯一注册表 |
| `script_trials` | 不创建；无逐次 trial 行 |
| `site_ai_trial_runs` | 不创建；无 trial run 状态机 |
| `site_ai_record_views` | 不创建；无统一 record backend |
| package 五个大 JSON | 不创建，也不搬到其他表 |
| capture 的 script/processor script FK | 不创建，不换成强制 package provenance |
| `apex_domains.route_script_id` | 不创建；使用 current package ID |
| `crawl_plans.route_script_id` | 不创建；plan 归 apex |
| 逐文件 manifest/registry | 不创建 |

`topic_page_labels`、`topic_term_candidates` 和与统一 record 无关的 `human_labels` 消费者不因本方案自动删除；依赖 record-view subject 的路径必须删除。这里是 fresh schema 取舍，不存在旧行迁移或兼容映射。

## 4. Package 文件契约

### 4.1 固定入口

平台只识别两个固定文件和三个同步函数：

```python
# router.py
def run(ctx, request):
    ...

# lifecycle.py
LIMITS = {
    "validation": {...},
    "runtime": {...},
}

def prepare(ctx) -> None:
    ...

def trial(ctx) -> None:
    ...
```

- 函数正常返回即成功，抛出异常即失败。
- `router.run` 返回 `None` 或有效且有界的 JSON/bytes；返回结果只在内存跨边界，不自动保存。
- `prepare` 承载该候选正式启用前所需的建表、删表、改表、数据变换或其他一次性准备。
- `trial` 的内容完全由 LLM 决定，可以抓零个、一个或多个页面，可以修改表，可以调用任意内部代码，也可以是空函数。
- 平台不要求 `trial` 调用 `router.run`、抓网页、执行断言或达到固定成功次数。

### 4.2 任意内部组织

- 除固定入口外，文件可任意命名、增加、修改、重命名、组合或删除。
- crawler、codec、parser、template、fixture 只是可选内部实现，没有平台特殊身份。
- 删除 `N.py / N.codec.html` 命名、两者绑定、一一对应和“只追加不修改”规则。
- 不要求 manifest，不把目录内容镜像到数据库。
- package snapshot 不接受越出目录的 symlink、嵌入式 `.git` 或运行时生成的缓存文件；这只是确保 digest 和只读发布来源明确，不限制正常 Python 模块组织。

### 4.3 `request` 与逻辑 entrypoint

调度器把 apex 上下文、URL/plan 输入和逻辑 `entrypoint` 放入有界 `request`。`router.run` 自己决定如何分派；平台不通过 entrypoint 推导文件名，也不要求每个 entrypoint 对应一个 Python 函数或 codec。

## 5. Git、候选与运行快照

### 5.1 两个 Git 范围

- 主项目 Git 只管理默认 `scripts/site_packages/0/` 及平台代码。
- 所有非零 package 共用一个独立 bare Git 对象库，而不是每个目录一个 Git 仓库。
- 每个非零 package 的正式 ref 是 `refs/packages/<package_id>/accepted`。该 ref 表示代码已被人工接受，不等于正式 `prepare` 已成功；是否可运行仍由 package `active` 状态和有效 runtime snapshot 共同决定。commit 只以同 package 上一个 accepted commit 为 parent，形成独立线性历史。
- 共用 bare Git 减少仓库管理、对象重复和 GC 成本；独立 ref 防止 package 历史互相串联。
- package state root 从最近的已存在祖先开始逐层创建；每创建一层就立即 fsync 新目录和父目录。bare Git 的初始化、配置修复和维护由永不删除的 `repository.lock` 跨进程协调；普通 Git 操作持 shared flock，初始化和维护持 exclusive flock。Git 子进程显式继承本次 operation-lock fd，因此 owner 被 `SIGKILL` 后，尚未退出的 Git child 仍阻止维护并发进入。
- `repository.ready` 是绑定 bare repository device/inode 与当前规范配置的 canonical durable marker，不是“路径存在即完成”的缓存。marker 缺失、损坏、配置改变或仓库目录被替换时，都要在 exclusive lock 内重新同步完整仓库、原子重写 marker并 fsync state root。
- 禁用 Git 自动 GC 和隐式 prune。完整 workflow/delete/runtime reconciliation 之后才可 best-effort 触发显式 maintenance；默认至少间隔 24 小时，只 prune 已不可达至少 14 天的对象。maintenance 以 non-blocking exclusive flock 进入，busy 直接跳过，依次执行 pre-fsck、cruft GC、post-fsck并 durable 推进成功 marker；超时必须终止、杀死并 reap 整个进程组，失败不得推进 marker，下一轮可清理 allowlist 内的 Git transient 后重试。

### 5.2 Candidate 不进入 Git

- candidate 位于 bare Git 和主项目 Git 之外，以 job ID 推导工作目录，不在数据库保存路径。
- “修改”意见、LLM 中间稿和人工拒绝都不产生 commit。
- 人工接受并冻结 digest 后，才为候选创建 accepted commit。发布过程中可使用 job-scoped 的 `refs/packages/<id>/publishing/<job_id>/candidate`，并在已有 package 第一次发布时用同 namespace 的 `base` 固定最后一次已激活 ref；这些都是短期恢复 ref，不是未审核候选历史。
- accepted commit 与旧 accepted ref 使用 compare-and-swap 更新，CAS 失败说明出现并发 writer，当前发布必须停止并重读，不能 force push。
- publication contract 必须由 job operation 显式传入“新建”或“已有”，禁止根据 `base` 是否缺失猜测。新建 package 必须没有 base，accepted history 必须从无 parent root 开始且全程单亲线性；已有 package 必须已有 base，当前 accepted 必须是 base 的单亲线性后代。已有 package 缺 base、任一 merge/divergence 或 ref 形状不一致都返回 conflict/unknown，不得从 runtime 或当前 accepted 修造恢复事实。
- 推进 accepted 使用一个 `update-ref` transaction 同时 verify job candidate、base 和 expected accepted，再执行 CAS。未激活发布的 rewind 也在一个 ref transaction 内完成：accepted 未推进时删除未推进 candidate；existing 的 accepted 已从 base 推进到 B 且 job candidate 为其直接子 C 时只把 candidate 原子回指 B并保留 ownership proof。无法唯一证明该形状时保持 `UNKNOWN`。
- 如果整个候选目录逐字节完全相同，不创建空 commit；只要 `lifecycle.py` 有真实变化，就属于代码变化并创建 commit。

### 5.3 Digest

candidate digest 使用稳定的相对路径、文件类型/执行位和文件 bytes 计算，不包含临时缓存。它承担的唯一职责是证明以下阶段面对同一目录：

```text
确定性检查 = prepare/trial 验证 = 人工看到的 diff = accepted commit
```

- 等待审核时 candidate 只读。
- 任意增删改名、内容或执行位变化都清除 `candidate_digest`，job 回到验证前状态。
- `validating` 中断、digest/tree/effective limits 对不上，或 durable review proof 尚未完成时，不相信内存进度；对同一 sealed digest 从 `prepare` 开始完整重验。
- validation 已成功、平台已 durable 写入 `reviewed.json`，且随后以同一 claim CAS 提交 `awaiting_review` 后，该 proof 可跨进程复用。proof 必须同时绑定 job、digest、tree/effective limits 和 `reviewed_epoch`；`reviewed_epoch` 等于进入本轮审核时 job 的 `claim_epoch`。重启或多个 reconciler 只有在这组值仍完全匹配时才可避免重复运行 hook。
- digest 不是审核轮次身份：修改后即使未来生成逐字节相同的 tree/digest，新 claim 也有更大的 epoch，旧 `reviewed_epoch`、旧 UI 请求和旧 proof token 都不得命中新审核轮。

### 5.4 Immutable runtime snapshot

- Git ref 是 accepted 源码真相；`scripts/site_packages/<id>/` 或实际 runtime 路径只是可重建导出。
- 每次发布先导出到新的 immutable release，核对 digest，fsync 文件和父目录，再原子切换 package 的 runtime pointer。
- 每个 complete release 含只读 manifest，至少记录 package ID、commit OID、tree/candidate digest 和 complete marker；pointer 永不指向未 complete release。多执行节点必须从同一 durable bare Git materialize并验证同一 ref，不能把某节点本地 pointer 冒充全局完成。
- accepted snapshot 以只读方式挂载。运行进程使用独立 UID、network/mount/PID namespace 和清洁 environment/fd，看不到 bare Git、candidate、其他 package 源码、主项目 `.git` 或宿主凭据。network namespace 没有宿主/公网 egress；child 除 stdio 外无继承 fd，只能经只读挂载目录中的 pathname Unix socket 新连宿主 RPC。普通 INET socket 无 route，raw socket 因零 capability 不可用，子进程继承同一边界。
- 每次 invocation 只有独立且由 tmpfs/quota 限制的 scratch 可写；validation 的 `prepare` 与 `trial` 共用同一个 scratch，正式 `prepare` 和每次 `router.run` 各使用新的 scratch。
- `ctx.browser` 运行时，package 与 browser 共用这一 invocation scratch 总额度，不是各自拿到一份完整上限。平台冻结 package leaf，从该 mount namespace 的 `/proc/<pid>/root/scratch` 计量已用量，再以剩余额度创建 browser bubblewrap 的独立 tmpfs。package 保持冻结直到 browser worker 排空，解冻成功后才返回调用结果。
- invocation 结束时分别对 worker leaf 使用 cgroup v2 `cgroup.kill` 并等待其 `populated=0`；DB transaction 终结且 DB broker leaf 退出后，还必须证明 invocation 父 cgroup `populated=0`，再删除 scratch 和资源树。package 不能把宿主本地文件当作持久状态。
- candidate、publishing ref、release、runtime pointer 和清理共用 `runtime/locks/<package_id>.lock` 这一 package asset lock。它在线程内可重入、跨进程排他，并以 fd、device/inode、`O_NOFOLLOW` 和可见路径复核身份；package ID 永不复用，lock 文件也永不 unlink，避免旧/新 inode 同时被当作同一把锁。
- 任何 generation/freeze/validation/review/publication/delete 的资产写入都遵循：取得 package asset lock → fresh DB ownership/fence 复核 → Git/candidate/release side effect → fresh transactional settlement → 释放。DB claim 只决定谁有权写，asset lock 负责让已开始的旧 writer 与 delete cleanup 真正互斥；两者缺一不可。
- 任何同时需要 asset 与项目数据库的命令都不得在 request-scoped `ProjectSession` 或 global lease 内等待 asset lock。命令入口自行执行 `asset → 新建 gated 短 DB scope → fresh CAS/fence`；若必须先从 job ID 定位 package，可以先做一个已经完全释放的 DB-only read，再取得 asset并重新读取。delete 的首个 durable fencing transaction 是刻意的 DB-only 例外：它先提交删除意图而不等待 asset，后续真正清理资产时才按 `asset → fresh DB 复核` 执行。
- 生成时只有唯一 authoring CLI child 会收到 asset lease 的显式 `pass_fds` handoff。handoff 默认 close-on-exec，父端在 spawn 后立即关闭副本；若 owner 随后被 `SIGKILL`，仍存活的 authoring child 继续持有同一个 flock，delete 只能等它退出。runtime、Git 命令和其他普通子进程不得收到这个 asset fd。

## 6. LIMITS 与执行能力

### 6.1 Effective limits

- 全局默认值复用现有 `runtime_settings`，并通过前端修改，不新增设置表。
- `lifecycle.py.LIMITS["validation"]` 和 `["runtime"]` 分别覆盖相应全局默认；package 提供的值优先，缺失键回退全局值。
- 不设置不可突破的全局硬上限。所有最终生效的数值必须类型正确、有限且大于零；未知键 fail closed。
- supervisor monotonic timer 执行整个 invocation 的 wall deadline。在启动 DB broker 之前，平台先创建唯一 `invocation-<128-bit-hex>` 父 cgroup，把 effective `memory_bytes` 和 `pids` 写入父层；`package-*`、`db-*`、`http-*` 和 `browser-*` 是同一父层下的兄弟 leaf。因此 package、物理 DB broker、HTTP worker 和 browser worker 的并发内存/PID 之和受父层统一上限，不能把四个 leaf 当成四份可相加预算。
- leaf 不再写入一份独立 memory/PID 额度，而是直接继承父层的汇总限制；leaf 只负责该类 worker 的 attach、`cgroup.kill`、`populated=0` 和 reap 证明。package/helper 已结算后，DB broker leaf 可继续存活以执行唯一 COMMIT/ROLLBACK。物理连接和 DB broker 终结后，父 cgroup 必须可证明 `populated=0` 并删除；否则 poison/quarantine 且 fail closed。
- scratch 使用同一 effective `scratch_bytes`。普通 package 运行使用该大小的 `/scratch` tmpfs；每次 `ctx.browser` 调用前，平台必须冻结唯一 `package-*` leaf 并等待 `frozen=1`，从 leaf 成员中识别实际挂载该 tmpfs 的 mount namespace，再通过对应 `/proc/<pid>/root/scratch` 用 `statvfs` 计量已用字节，只把 `scratch_bytes - used` 传给 browser bubblewrap 的 `--size <remaining> --tmpfs /scratch`。package leaf 在 browser worker 全部退出且 browser leaf 排空前始终冻结，之后等待 `frozen=0`；这使 package 已用量与 browser 最大可用量之和不超过 invocation 总额度。不使用 `RLIMIT_FSIZE` 冒充总 scratch 边界；冻结、计量、剩余额度、worker 结算或解冻任一无法证明都使 invocation fail closed。
- 结果、日志、RPC 和序列化 buffer 边界使用同一套全局默认与 package override 机制，而不是藏一份未声明硬上限。
- 每个 runtime frame 在准入时固定其 effective limits 和 immutable snapshot，中途设置变化不影响已运行 frame。

### 6.2 网络与子进程

`prepare`、`trial` 和 `router.run` 都允许：

- 使用 `ctx.http` / `ctx.browser`；
- 使用 `ctx.archive_capture` 抓取并显式保存；
- 启动子进程；
- 在 `prepare` 中通过平台 helper 联网。

package child 及其后代位于无宿主/公网 egress 的独立 network namespace。普通 INET socket 即使创建也
无法连接宿主 localhost 或公网，raw socket 因 capability set 清零而不可用，subprocess 继承同一边界。
helper、DB broker 和控制 RPC 通过只读挂载目录中的 pathname Unix socket 新连接，不是继承 fd。无法建立
或验证这些事实时 invocation fail closed。

所有公网连接必须经过平台 helper。结果是：

- 单请求 timeout、响应大小、URL policy 和 apex fixed-window policy 位于宿主 helper 边界；
- 宿主 transport 可配置 `direct`、`pool:auto` 或 opaque route；`direct` 只表示 helper worker 直连，runtime child 不获得 proxy 坐标或逐调用 route 选择接口；
- scheduler plan 的宿主预算在 dispatch `ctx.http.get/post`、`ctx.browser.fetch` 或 `ctx.archive_capture` 前预扣一次 `max_fetches`，失败也消费；exhaustion latch 不能被 package 捕获后清除；
- `max_seconds` 由宿主 monotonic deadline 强制并收紧 child/helper 工作时间，不依赖候选自报；
- 进程退出后不得遗留后台子进程；cgroup/PID namespace 必须能捕获 double-fork，而不能只 kill 直接 child。

### 6.3 数据库

- 三个入口都可读取、插入、更新、删除、建表、改表或删表，目标可以是任何项目表；不区分公共表、当前 package 表或其他 package 表。
- 对项目 PostgreSQL 的所有操作只通过 `ctx.db`。package 不得到 DSN、密码、可继承连接 fd、原生 connection/cursor，也不能自行 commit、rollback 或创建第二个项目数据库连接。package 没有任意 TCP egress，因此也不能用外部数据库协议绕过 broker；通过获准 HTTP(S) helper 产生的外部服务效果不属于项目 transaction。
- `ctx.db` 使用进程外 broker/RPC，把针对任意项目表的 DML 和可事务化 DDL 绑定到平台持有的当前 transaction，同时不把数据库凭据交给 package。运行网络也不得直接暴露免密 DB socket。
- fresh PostgreSQL 使用一个共同的 `NOLOGIN` owner role 持有项目 schema 和对象；平台 app login 与 broker data login 都是该 owner 的 `INHERIT` member。受信任宿主连接在 migration、bootstrap 和 package SQL 前显式 `SET ROLE` 到共同 owner，使平台和 package 新建对象始终具有同一 owner；login 凭据和已认证 connection 只存在于宿主 broker/platform 进程，绝不进入 package child。
- “任意项目表”不等于任意 transaction/session/role/cluster/server-file 命令。broker 拒绝 `BEGIN/COMMIT/ROLLBACK/SAVEPOINT`、role/cluster 管理、`ALTER SYSTEM`、server file/program 等破坏平台边界的语句；执行角色不是 superuser，也没有 role-admin、server-file/program 或 backend-signal 等集群权限。
- `ctx.db` 必须把 `SET ROLE`、`RESET ROLE` 及等价 role/session 切换作为禁止语句；共同 owner 解决的是可信宿主创建对象的 ownership 一致性，不向 package 暴露身份切换能力。
- startup preflight 必须使用真实 data credential 验证 `session_user`、共同 owner membership/切换、事务内 DDL/DML 与 rollback，并审计通过 `PUBLIC`、membership、扩展或 `SECURITY DEFINER` 实际可调用的危险函数面；仅检查角色属性或仅依赖 SQL parser 都不足以建立边界。
- PostgreSQL 不允许在 transaction 内运行的命令，例如 `VACUUM`、`CREATE DATABASE` 或 `CREATE INDEX CONCURRENTLY`，应按异常失败；平台不为了执行它们另开连接。
- broker 的 package data transaction 与 execution-gate/backend-control connection 分离；control login 不是共同 owner 的 member，只持有观察和终止 Site-AI backend 所需的最小 PostgreSQL 能力。package 不能访问或释放 gate。SQL、参数、行结果和序列化采用有效 limits 下的有界流式传输与 backpressure。
- 当前 broker 为每次 invocation 新建一条由 spawned broker process 独占的 physical psycopg connection。事务结算后无论成功或失败都关闭它，并确认对应 PostgreSQL backend 已消失；当前实现不把 data connection 归还连接池。若未来引入复用，完整 session reset、reset 成功验证以及失败即关闭是启用复用前的硬门；session advisory lock、临时对象、prepared statement、LISTEN 或 session setting 不得泄漏给下一次 invocation。
- 每次 `router.run` 使用一个平台代持事务。只有函数正常返回、返回值通过边界校验，且 package/helper worker leaf 和所有 RPC 已结算时才尝试 commit；异常、超时、取消、输出越界或残留进程在 COMMIT 前 rollback。COMMIT/ROLLBACK 终结 DB broker 后还必须证明父 cgroup 清空。COMMIT 回包不确定时不能宣称 rollback，结果标为 indeterminate并停止后续 DB-dependent 流程；恢复后重试可能重复已经提交的效果。

### 6.4 无法回滚的效果

“验证始终 rollback”只保证同一 PostgreSQL transaction 内可事务化的数据变化：

- 已由平台 helper 发出的网络请求、对象存储和外部服务效果不可 rollback；
- PostgreSQL sequence 的 `nextval/setval` 不随 transaction rollback 撤销，identity 取号也不会回收；
- 事务外系统的日志或服务端行为也不可 rollback；
- 验证、正式 `prepare` 和故障重试都可能重复外部效果，不提供 exactly-once。

因此 `prepare` 虽是每个 accepted 候选的逻辑一次性入口，仍必须可安全重入。对不可重复的外部操作，package 自己负责幂等 key 或接受重复风险。

## 7. 生成和候选选择

### 7.1 开始 workflow

在短事务内锁定 apex 旧值：

1. 确认没有同 apex 未完成 job；
2. 设置 `site_ai_package_waiting=true`；
3. 保持 current 不变，pending 初始为空；
4. 创建最小 `llm_job`。

人工等待、LLM 运行、网络探索和审核期间不持有这个事务或行锁。

### 7.2 LLM 的三种决定

**不新建/不采用 package**

- 不创建 package 行。
- 先以 CAS 将 job 置为 `canceling`，幂等清理 job candidate；最终短事务保持 current 原值、清 waiting/pending并删除 job。reconciler 可从任一 crash 点继续。
- 这不是“人工拒绝一个已生成 package”，不会消耗 package ID。

**复用已有 package**

- 只能选择非零 active package；`0` 不进入复用或修改，updating package 必须先完成它已有的 repair/publish workflow。pending 指向所选 package，current 仍不变。
- LLM 仍可修改 `prepare`、`trial`、runtime 或任何其他代码。
- 即使最终目录完全不变，也必须执行完整 `prepare + trial + 人工审核`；接受时仍正式执行 `prepare`，只是没有空 Git commit。

**创建新 package**

- 分配永不复用的新 ID，插入`is_active=false`行，pending指向它。
- candidate 在 Git 外生成。
- 人工拒绝后硬删除行和目录；sequence 的空洞保留，不尝试复用 ID。

### 7.3 修改已有 package 时何时阻断

- candidate 是 active snapshot 的副本，不直接覆盖 live 目录。
- 首次检测到 `lifecycle.py` 之外任意文件真实新增、删除、改名或内容变化时，以 CAS 将 package 从 `active` 置为 `updating`。
- 一旦本 workflow 因 runtime 文件变化进入 `updating`，即使 LLM 后来把差异改回，也保持 updating 到人工接受或拒绝，避免反复开关准入。
- 只有 `lifecycle.py` 变化时，package 在生成、验证和人工审核期间可保持 active；发起 apex 因 waiting 仍被取消，其他使用者继续固定旧 snapshot。
- 已知 package 级错误触发修复时，package 从一开始就是 updating，不适用 lifecycle-only 继续 active 的例外。

### 7.4 并发 writer

- 同一 apex 只允许一个未结束 workflow，同一 target package 只允许一个 writer。
- target 和 operation 一旦冻结，`create/change/repair` 不得被改写来绕过对应的拒绝恢复语义；updating package 不能以普通 change 接管并在拒绝时恢复 active。唯一例外是人工明确删除整个 package：它可以在 fencing/claim CAS 下把该 target 的现有 recovery job 原地接管为 terminal `delete`，但绝不能借此恢复代码。
- delete coordinator 的 durable fence 一旦提交，新的 workflow、reuse、writer 或 pending binding 不得再选择 target，也不得在 current/pending 已引用 target 的 apex 上开始新 workflow；删除因此先 fencing，后扫描和选择 replacement，而不是反过来留下竞态窗口。
- 使用短事务、apex/package 行锁、job claim、必要 advisory lock 和 affected-row=1 的 CAS；不靠数据库 enum/trigger/复杂唯一约束实现状态机。
- generation 的 writer authority 只有 DB workflow claim 和 `CandidateStore` 的 claim-epoch fence；不存在旧式 `.locks` 目录、mkdir lease 或第二套 review-history 锁。永久的 package asset flock 只负责把已获授权的文件/Git/runtime side effect 与 delete 串行化，不产生 writer ownership，也不能替代 fresh DB fence。
- 锁顺序固定，建议为全局 publish gate、package ID 升序、apex ID 升序、job，避免交叉更新死锁。
- CAS 输者释放 claim、重读当前状态，绝不覆盖 winner。

### 7.5 Authoring MCP 能力与短 DB scope

- 长生命的 CLI agent 和它启动的 stdio MCP server 不持有项目数据库会话。平台注入 MCP 的 authoring capability 恰好只有一个指向 mode `0600` 私有 Unix socket 的路径和一个 32-byte 随机值的 64-hex token；不向子进程传入项目 DSN、密码、已认证 connection/fd、cursor 或 `ProjectSession`。
- MCP server 只把 JSON-RPC 请求通过这个 capability 转发到 host-side `AuthoringToolBroker`。broker 使用常数时间 token 比较并校验有界 frame；伪造、过大或格式错误的请求在创建 DB scope 前失败。asset-lock handoff fd 只用于保持 package 文件互斥，不是数据库凭据或绕过 broker 的通道。
- 宿主对每个已认证的 `tools/call` 单独进入共享 execution gate，绑定当次 lease，再新建 gated `ProjectSession` 和 `SiteAiToolContext`。工具响应完成即关闭 context/session 并释放 lease；下一个调用必须重新走门和新建 scope。`ping` 和 catalog 等不执行工具的 MCP 请求不打开 DB scope。
- 因此整个 model turn、网络探索或人工等待都不持有 request-scoped session/transaction 或 execution lease。gate、数据库或 host broker 不可用时，当次工具调用失败，可在恢复后重试，但不能绕过 DB 继续依赖它的流程。

## 8. 动态验证

### 8.1 验证前检查

不进入全局维护 gate 就能完成的检查应先完成：

- candidate tree 和 digest 合法；
- `router.py`、`lifecycle.py` 存在；
- 仅以 AST/compile 做 Python 语法检查，并以 AST 检查固定函数是同步定义且签名正确；
- `LIMITS` 必须是可静态解析的字面量 mapping，effective values 有效、有限且为正数；
- snapshot 无越界 symlink、嵌入 Git 或不可发布文件；
- 当前 job、apex、pending 和 target package 仍匹配旧值。

这些是 package 级确定性检查，不要求 codec、manifest、页面样本、正式路由调用或断言。gate 外不得 import candidate、求值动态 Python 或运行任何顶层代码；首次执行 candidate 必须发生在 cgroup、scratch、全局 gate 和项目 DB transaction 都建立之后。

### 8.2 可靠的 rollback 型验证

动态验证严格按以下顺序：

```text
取得同一 DB 的应用级 execution gate
→ 暂停项目 API / scheduler / worker 的新 DB 执行
→ 排空已有 DB execution frame
→ BEGIN
→ 在同一 transaction 与 scratch 中加载 candidate
→ prepare(ctx)
→ trial(ctx)
→ 关闭本次 invocation 的 ctx / helper / broker ingress
→ 终止 package leaf，排空 HTTP/browser leaf 并确认 helper/broker 没有未结算请求
→ 无论成功或失败始终 ROLLBACK，关闭 physical data connection并证明 DB backend/leaf 已消失
→ 确认 invocation 父 cgroup populated=0 并删除资源树
→ 清理 scratch
→ 释放 gate，恢复系统
→ 成功后进入人工审核
```

- execution gate 是应用级、跨进程且崩溃可释放的协调门，不等同于锁住整个 PostgreSQL 实例。外部数据库客户端仍可能受到 candidate DDL/SQL 自身的正常表锁影响。
- 所有项目 API、scheduler、worker、helper 和 broker data transaction 在接触项目 DB 前都必须持有共享 execution lease；validation/publish 持有带 fencing token 的独占 lease，并通过与 package 隔离的 control lane 执行自己的 transaction。单进程 RWLock 或没有 fencing 的 TTL 不满足此契约。
- supervisor 记录 helper/broker backend identity 和 DB backend PID。无论 hook 成功、失败、超时还是 worker 崩溃，都先关闭全部 ingress并清空 package/helper worker leaf；若仍有 RPC 或 backend 状态不明，则 cancel/terminate 对应 backend，并确认 DB transaction 已结束或连接已由 PostgreSQL 回收。最后证明父 cgroup 已清空，才能释放独占 gate。DB 不可达且无法证明结束时保持维护/fail closed。
- gate 期间 scheduler 不取新项、不推进 cursor，API 返回明确的短暂维护响应。这与某个 apex waiting 时“取消并推进 cursor”不是同一语义。
- 人工审核开始前 transaction 已 rollback、全局 gate 已释放；人工等待多久都不阻塞数据库或其他 apex。
- `prepare` 和 `trial` 同属一批操作，trial 能看到 prepare 的未提交表/数据变化。
- `trial` 正常返回即可进入审核，即使它没有抓网页、没有调用正式入口、没有断言或没有写表。

### 8.3 重试由 LLM 和 job 决定

- 平台不设置“必须成功 N 次”或固定最大尝试次数，也不保存 trial 计数。
- 一个 validation pass 只调用一次 `prepare`、一次 `trial`；函数内部如何请求和重试由 LLM 写入代码。
- hook 失败后释放全局 gate并 rollback。LLM 可以自行决定继续修改和再次验证多少次；任何文件变化都必须从头走完整验证。
- LLM 决定停止时不进入人工审核，而是把 job 以 CAS 置为 `aborting`。未选 target 按“不创建”结算；create 无论是否已有未激活 accepted ref，都先幂等清 candidate/ref/runtime，再在最终短事务清 pending、置 waiting=false、删除 package 行/job，且 ID 不复用；尚未推进未激活 ref 的普通已有修改恢复旧 active，repair 保持 `updating`，两者随后清 pending/waiting/job。只有 existing change/repair 已推进未激活 accepted ref 时不删除 recovery job/base，改按第 9.4 节进入 `activation_failed`。崩溃后 reconciler 继续同一状态的结算。
- worker crash、claim 过期且 durable proof 未完成，或无法证明验证对应当前 digest + review epoch 时，从头验证，不恢复“上次跑到第几次”；只有 job/digest/`reviewed_epoch` 与 `awaiting_review` DB 状态精确匹配的 durable proof 才可跨进程恢复。
- DB 不可用时不加载/运行依赖 DB transaction 的 hook；释放或等待 claim，稍后从该阶段重试。

### 8.4 审核输入

人工审核必须能看到：

- 完整 candidate diff；
- target package 和 operation；
- 当前 candidate digest；
- 当前 review epoch；API/UI 从 job 的 `claim_epoch` 回传，并在动作请求中作为 `expected_review_epoch` 原样提交；
- effective validation/runtime limits。

平台不要求 capture、Artifact、统一 record 或持久 trial dossier。本次成功验证的详细摘要可在当前 worker/UI 会话中有界展示，但不是审核正确性 proof；崩溃后可以显示为不可用，不为重建摘要而重复执行已经由 durable proof 证明成功的 hook。

## 9. 人工审核与结算

### 9.1 修改

- 以 `state=awaiting_review + expected_candidate_digest + expected_review_epoch` 做 CAS；其中 epoch 必须等于当前 job `claim_epoch`，并与 durable proof 的 `reviewed_epoch` 相同。winner 原子写入最新有界 `review_instruction`、清除 digest并把 job 置回 `generating`；不追加历史 transcript。
- `activation_failed` 没有可接受 digest，但修改仍必须提交 `expected_review_epoch`，用 `state=activation_failed + current claim_epoch` 的专用 CAS 写 instruction并转 `generating`；base/pending/waiting 保持，不能走接受。
- waiting 和 pending 保持不变。修改、拒绝、接受三个请求竞争同一个 state/digest（适用时）/review epoch，只有一个 winner；stale 请求返回 conflict。即使新一轮 tree 恰好得到相同 digest，旧 epoch 请求也绝不能触碰它或已经 publishing/rejecting 的 candidate。
- CAS 成功后 LLM 才能继续修改 candidate，之后完整重验。

### 9.2 拒绝

若已有 package 的同一 recovery job 曾推进未激活 accepted ref，人工拒绝当前修订 candidate 也必须先匹配 `expected_candidate_digest + expected_review_epoch`；winner 才能进入拒绝 saga并最终 CAS 回 `activation_failed`、清当前 digest/candidate并继续保留 waiting、base ref和 job，不能进入下面的普通 restore-active 结算。新 package 仍可选择删除。

其余普通拒绝先以 `awaiting_review + expected_candidate_digest + expected_review_epoch` CAS 将 job 置为 `rejecting`，冻结 operation/target，并保持 apex waiting。reconciler 可据此幂等完成 Git/runtime/candidate 清理或恢复；外部清理完成后，才在最后一个短事务中结算 apex/package并删除 job。这样任何 crash 都不会丢失拒绝意图。

**拒绝新 package**

1. 删除 candidate、全部未激活 runtime、job-scoped base/candidate refs；若正式 `accepted` ref 已在失败发布中创建，也一并以 expected-old CAS 删除。重复执行必须安全。
2. 最终短事务以旧值 CAS 清 pending、置 waiting=false、删除 package 行和 rejecting job；current 从未改变。
3. ID 永不复用；若 crash 只留下无 row/job 的文件，周期 orphan scanner 仍会清理。

**拒绝普通已有 package 修改/复用**

1. 确认当前正式 accepted ref 和旧 immutable runtime 可重建；正常 awaiting-review 候选尚未推进 accepted ref。
2. 幂等删除 candidate和未启用的临时文件。
3. 最终短事务以旧值 CAS 清 pending、置 waiting=false、将 target 恢复 `active` 并删除 rejecting job。current 保持原值；没有提前切换，因此不需要所谓“package_id 回退”。

**拒绝已知错误修复**

- 同样确认旧 accepted ref/runtime并清理 candidate；最终短事务清 pending、置 waiting=false、删除 rejecting job，但 target 保持 `updating`。
- 旧代码已经确定有 package 级错误，不能因为修复方案被拒绝就重新放行。
- 所有仍指向该 updating package 的请求继续按取消规则处理，直到后续修复接受或 apex/package 被替换/删除。

上述“普通已有修改恢复 active”只适用于本 workflow 尚未推进任何未激活 accepted ref 的正常审核。若 workflow 曾在正式 `prepare` 阶段失败并已推进 ref，第 9.4 节的 fail-closed 规则优先。

### 9.3 接受发布协议

Git、文件系统和PostgreSQL不能组成真正的单一原子事务。实现必须使用`package.is_active=false`作为
crash-durable执行围栏，并按可恢复saga发布，不能把一次rename宣称为跨系统原子。

发布顺序：

1. 冻结审核必须是一个短事务：把发起 apex、该 apex 的 current package 和本 job 的 target package 纳入同一加锁与复查单元；两个 package 按实现统一的确定性 ID 顺序加锁，相同 ID 只锁一次，跨对象类型的具体顺序遵守全 workflow 共用的锁序。随后复核 current/pending binding、waiting、job target、digest 和 review epoch 均未变化，且 current package 仍为 `active`。只有这些条件全部成立，才以 `awaiting_review + expected_candidate_digest + expected_review_epoch` CAS 将 job 置为 `publishing`，并把尚为 active 的 target 置为 `updating`。任一复查失败整笔 rollback，job 保持 `awaiting_review`，不得留下只被置为 updating 的 package。
2. 在全局维护 gate 外重新计算 candidate digest；不匹配则退出 publishing，回到完整验证。
3. 人工已接受的 candidate 才创建 commit。已有 package 第一次发布时以短期 `base` ref 固定最后一次已激活 ref；新 commit 的 parent 是当前 accepted ref（首次时等于 base，正式 prepare 失败后再修改时则是上一个未激活 accepted commit）。新 package 的首个 accepted commit 是无 parent 的 root commit。`candidate` publishing ref 指向新 commit。
4. 从 accepted commit 导出、校验并 fsync 新 immutable release，但暂不切换 runtime pointer。Git objects、tree、publishing ref及其目录也必须在继续前达到 power-loss durable。
5. 取得带 fencing token 的全局 DB exclusive execution gate，关闭并排空所有共享 DB lease；随后取得 target package 独占 generation gate。统一锁序是 global gate → package gate，等待期间不持 DB row transaction。
6. 用 expected-old CAS 将 `refs/packages/<id>/accepted` 指向 accepted commit；只有 CAS winner 才能继续。确保 accepted ref durable 后，在 package 仍 updating 时把 runtime pointer 原子切到带 complete marker 的新 release。无代码变化时 publishing ref 可指向现有 accepted ref，且跳过空 commit/ref/runtime 替换，但后续步骤不省略。
7. `BEGIN`，从新 snapshot 调用正式 `prepare(ctx)`，不调用 `trial`。
8. `prepare` 正常返回后，先关闭本次 invocation 的 ctx/helper/broker ingress，终止并等待 package/helper worker leaf 达到 `populated=0`，确认没有未结算 RPC、后台子进程或越界返回。任一清理或确认失败都按 `prepare` 失败处理并 rollback；DB broker leaf 保留到步骤 10 的事务终结。
9. 只有步骤8明确成功后，平台才以旧值CAS写入：target `is_active=true`、apex current=pending、
   pending=NULL、waiting=false，并把job标记为`activated`；任一affected-row不是1都抛错。
10. `COMMIT` 后关闭 physical data connection、证明 backend/DB broker leaf 已消失，再证明 invocation 父 cgroup `populated=0` 并释放 package/global gate。然后删除 candidate、publishing ref、无 frame 引用的旧 runtime，最后删除已完成 job。

步骤 7～10 共用一个 transaction，其中正式 `prepare` 的可事务化数据库变化和步骤 9 的状态 CAS 原子提交。步骤 1～6 依赖的恢复 journal 只由现有 `llm_jobs` 当前状态、job-scoped base/candidate refs 和 runtime complete marker 组成，不新增历史表；它们与 updating 围栏和恢复器共同达到 fail closed。全局 DB 维护窗口只覆盖步骤 5～10，不覆盖 digest、Git commit 或 release 导出。

两个 apex 同时尝试 `A→B` 与 `B→A` 的跨 package 接受时，两笔冻结事务接触同一对 package 行并按同一确定性顺序串行化。第一笔成功后，其 target 已是 `updating`；第二笔重新复核时发现自己的 current 不再 active，必须零 mutation 失败并保留 `awaiting_review`。禁止让两笔都进入 publishing，再双双落入 `activation_failed`。

### 9.4 发布失败和崩溃恢复

- commit/ref/export 失败：不运行正式 `prepare`；package 保持 updating，current 不变，pending/waiting/job 与 base/candidate 恢复信息保留，修复后继续同一 publishing job。
- 正式 `prepare`、invocation 清理、CAS 或 COMMIT 失败：COMMIT 前可确认的失败使该 transaction rollback；current 不变，pending/waiting 保留，package 保持 updating，新 snapshot 的 `router.run` 不得准入。已经调用的正式 `prepare` 可能留下不可回滚的网络、外部服务或 sequence 效果；稍后重试已接受发布时这些效果可能重复。
- 短暂 DB/环境故障重试同一冻结 candidate。若正式 `prepare` 被判定为确定性代码错误，不能静默改写已审核 snapshot：保留 rollback-base 和 accepted commit，把 job 转回 `generating`、清 digest，并从失败 commit 导出新的 mutable candidate；任何修改都重新 `prepare + trial + 人工审核`，下一次接受生成它的线性子 commit。
- 一旦 existing package 的 accepted ref 已推进但尚未激活，后续“拒绝”或 LLM 停止不能把旧代码直接重新标 active。原子清除当前 mutable candidate/digest后，保持 target updating、pending 原值、waiting=true，并把同一 recovery job 置为 `activation_failed`；base ref 保留。此状态不允许“接受”，人工“修改”使用不含 digest、但必须匹配 `expected_review_epoch` 的 `activation_failed→generating` CAS 写入新 instruction并开始新 candidate。只有新 candidate 成功激活或 package 被显式删除才清 waiting/job/base。若要恢复 base tree，也要从该 job 把它导出为新 candidate，重新验证、人工接受并生成线性 commit。新 package 仍可按创建拒绝直接删除。
- COMMIT 回包不确定：先重连读取 job、package 和 apex。若 job 仍 publishing 且 binding 未切换，视为未提交；若 job 已 activated、target active 且 pending 已清，视为已提交。禁止盲目重跑 `prepare`。
- worker 崩溃时，DB transaction 自动中止，全局 lease 应崩溃释放；package 的 updating 状态继续阻止新代码执行。
- 启动/后台 reconciler 扫描全部未结束 job state：generating/validating/awaiting_review 复核 candidate 与 claim，canceling/aborting/rejecting 续做幂等清理，publishing/activated 续做发布判定，activation_failed 保护 base ref并等待修改，delete/fencing/draining 续做封闭引用、替代重绑和删除。它同时检查孤儿 updating package、apex waiting 与 job 的对应关系；orphan scanner 不得删除任何 unfinished job 引用的 ref/runtime。DB 不可达时保持 fail closed。
- 正式 accepted ref 始终是源码真相，runtime 永不反向提升为真相。runtime 与有效 ref 不一致时先 fail closed，再从 ref 重建；ref 缺失、对象损坏，或 publishing 中 ref 既不是期望 parent 也不是当前 candidate 时保持 updating并等待 Git 备份/人工协调恢复，禁止从 runtime force 反写 Git。
- DB 已提交但清理未完成时只向前清理，不回退已经 active 的代码和 binding。

### 9.5 lifecycle-only 与无变化候选

- lifecycle-only candidate 在审核期间不覆盖 live snapshot，因此 target 可继续 active；发起 apex 仍因 waiting 取消。
- 人工接受后，target 仍先进入 updating、排空 frame，再切 snapshot和正式 `prepare`。新旧 limits/hook 不会混在一个 frame 中。
- 整个目录完全相同时不创建空 commit、不切 runtime，但仍执行 rollback 型 `prepare + trial`、人工审核和接受时正式 `prepare`。
- 仅 `lifecycle.py` 变化不属于“整个目录无变化”，必须生成 accepted commit。

## 10. 路由、cursor 与运行 frame

### 10.1 唯一正常准入条件

全局 execution lease 位于调度选择之前：scheduler 必须先取得 shared lease，才可选择或 claim 待处理项；API/render 也先取得该 lease。validation/publish 已持有或正在取得 global exclusive gate、shared lease 暂时不可得时属于系统维护，scheduler 不取项、不推进 cursor，API/render 返回维护结果。

调度或 API 路由只读取 current，绝不读取 pending 作为运行目标。正常准入必须同时满足：

```text
apex.site_ai_package_waiting = false
AND current package.is_active = true
AND current accepted Git/runtime snapshot 可验证
AND 当前没有覆盖它的 package generation/delete 独占 gate
```

持有global shared execution lease后，准入采用非阻塞双检：初读状态，尝试取得package shared generation
lease，再复查current、waiting、`is_active`和snapshot；复查成功才是frame开始的线性化点。package gate
冲突时先重读数据库，只有可靠确认waiting或current package非active才进入取消结算；原因无法确认时不推进cursor。

### 10.2 waiting/updating 时直接取消

已经取得 global shared execution lease并可靠读到任一准入条件不满足时：

- 直接取消当前请求；
- 不等待、不 fallback 到 `0`、不延后、不重新排队；
- 若来自 scheduler，将该项视为本轮已处理并推进对应 sweep cursor/连续完成水位；同步 API/render 请求没有 scheduler cursor，只返回明确取消结果；
- 不写 `last_attempted`、success、failure、网络 attempt 或限流 counter；
- active-plan scheduler 同样越过本次选择，同一 admission round 不立即再次挑选。

下一轮正常 sweep 仍可再次遇到该 URL/plan。这里推进的是平台调度 cursor，不修改 package 自己保存在业务表中的 cursor。

global execution gate 冲突不适用本节：它发生在选择项之前，按维护语义不取项、不推进。package generation/delete gate 冲突只有经 DB 复核为 waiting/updating 后才适用本节。

### 10.3 DB 故障是另一种语义

如果无法可靠读取binding/`is_active`、登记取消或提交cursor：

- 不运行 current，也不猜测默认 `0`；
- 不臆测性推进 cursor；
- 整个 DB-dependent 调度步骤 fail closed，数据库恢复后重试。

因此“waiting/updating 取消并推进”不适用于数据库本身不可用。

GET sweep 的唯一持久协调行是
`sweep_state(id=1, cursor, sweep_started_at ProjectSecond)`；数据库不保存 completion marker、round number、
逐 URL claim 或 outcome。scan position、固定 tail、FIFO、in-flight 集合和安全完成前缀只存在于单
coordinator 进程内。可靠取消不修改 URL 的 attempt/success/failure 字段；RUN success 把 package authored
effects 与 URL success 摘要放在同一个 invocation transaction，普通 package 失败回滚 authored
transaction 后，由平台单独提交 URL failure 摘要。

只有对应 transaction outcome 已可靠确定，coordinator 才把该选择从 queue/in-flight 结算；多 worker
乱序完成时，volatile cursor 不能越过更早的未结算项。cursor 默认累计约 1,024 次结算或约 30 秒才用短
transaction flush，barrier、rollover 和正常 shutdown 也会尽力 flush。COMMIT/gate/DB 结果不确定时不
结算、不推进。crash 后从持久 cursor 重扫，并以 `last_attempted_at >= sweep_started_at` 跳过本 sweep 已
提交的 attempt；落盘水位滞后会造成有界重复，没有 attempt 时间的取消项也可能再次经过 gate。该简化
契约明确不提供 exactly-once 恢复。

### 10.4 更新 drain

- 更新先提交 `active→updating`，再等待 package 独占 gate；不在等待旧执行期间持 DB row lock 或人工审核 transaction。
- 已取得 shared lease 的旧 frame 固定旧 immutable snapshot和旧 limits，可以正常完成。
- 新 frame 在双检时看到 updating 并按上一节取消。
- updater 不因等待 drain 而提前杀死旧 frame；它等待每个 frame 正常完成或到达该 frame 自己的 runtime limit。达到 runtime limit 时终止整个 cgroup、取消 SQL 并 rollback，按一次已经准入的正常 timeout attempt 结算并推进 cursor，但这种 runtime/environment timeout 不改变 package status。
- frame 归零后才允许替换 runtime pointer。

### 10.5 `router.run` 结算

- 正常返回、结果验证成功、子进程全部退出且 DB COMMIT 明确成功，才算一次 package 执行成功。
- `None`、JSON 或 bytes 不会被平台自动保存；调用方只获得有界内存结果。
- package 显式 DB 写入随该 invocation transaction 原子 commit；COMMIT 前的异常、超限或取消 rollback。COMMIT 回包不确定时，DB 写入可能已提交，当前执行不得报告成功或继续结算；数据库恢复后按 indeterminate 请求重试，可能产生重复效果。
- 网络和其他外部效果仍可能已经发生，不能随 DB rollback 撤销。
- 对 scheduler-originated 请求，已经准入后的正常 success、脚本异常或站点失败都作为一次 attempt/result 推进 cursor；只有路由所需 DB 读取、COMMIT 或结算状态不确定时不臆测推进。同步 API/render 仍不涉及 cursor。

### 10.6 错误归属

| 错误 | Package 处理 |
|---|---|
| 当前 accepted 非零 snapshot 可复现的语法、import、固定签名、接口或确定性 package 逻辑错误 | target 进入 `updating`，创建/继续 repair workflow；`0` fail closed并走主项目修复 |
| 可复现且由 package SQL 本身造成的确定性错误 | 可归为 package 错误；不确定时 fail closed 但不误改状态 |
| 网络、目标站点、代理、限流或认证临时故障 | 不改变 package 状态 |
| DB、worker、对象存储或宿主环境故障 | 不改变 package 状态，不绕过故障继续 |

共享 package 的确定性错误会阻断所有引用它的新请求；单个 apex 的站点/网络故障只结算该 apex/plan，不冻结共享 package。

## 11. Package 删除

### 11.1 被拒绝的新 package

按第 9.2 节硬删除 candidate 和 package 行，ID 留空洞。不存在保留拒绝历史、软删除查询或 ID 复用。

### 11.2 删除任意非零 package

1. 删除请求的第一个短事务先锁定 target package，再锁定当时全部 `current=target OR pending=target` 的 apex 和这些 apex 的全部未完成 job；锁内重读必须得到同一完整引用集合。任何 mutation 之前先验证：除 `target_package_id=target` 的唯一 package writer 可以被接管外，只要任一引用 apex 存在 target 不等于被删 package 的未完成 job——包括 `target_package_id=NULL`、尚未完成选择的 select——整笔请求零写入拒绝。不得先置 `updating`、创建 delete job 或改 pending，再去取消这个冲突 workflow。
2. 上述检查全部通过后，以 fencing/claim CAS 把 target 自己唯一的 writer/recovery job 原地接管为 `operation=delete, state=fencing`，保留全部待清理 ref；不存在时创建 target-scoped delete job。随后把 target 置/保持 `updating` 并提交。这个首个 DB-only fence 不取得或等待 package asset lock；其目的正是先让旧 writer 的下一次 fresh DB 复核失败。target 不是非零 package、writer 不唯一、完整引用集合发生变化或任一旧值不符时整笔 rollback。
3. fence 提交后，所有 workflow/reuse/binding 入口在锁定 apex/package 后都必须拒绝新选择 target，也拒绝在 current/pending 已引用 target 的 apex 上开始新 workflow。首事务已经证明不存在需要自动结算的跨 target 冲突，因此 delete coordinator 不在 fence 后替 operator 执行 cancel/abort/reject；若恢复时又观察到此类 job，视为越过 fence 的不变量破坏并 fail closed。被接管 writer 的发起 apex 若仅 pending=target 而 current 不等于 target，则在持久化 replacement plan 时清该候选 binding 和 waiting，并把 delete job 变为纯 target-scoped coordinator；current=target 则按普通引用处理。
4. 为每个 current=target 的 apex 选择一个 active 替代 package；UI 默认选择 `0`，也可显式选择其他 active ID，替代不能等于 target。在一个短事务中按 ID 锁定完整引用集合并复查 delete fence、不存在跨 target job且没有新增引用，把各 replacement 写入 pending、置 waiting=true，再将 job 从 `fencing` CAS 为 `draining`。这些 pending 映射和 delete job 共同构成 durable intent。
5. 关闭新 frame并排空旧 frame。进程 crash 后 reconciler 依据 delete job/pending 继续，不能从孤立 updating 状态猜测替代映射。
6. 按 ID 顺序取得目标/替代 package gate 和 apex 行锁，在最终 transaction 中重新确认 delete job、完整引用集合、全部 replacement 仍 active、snapshot 可用且不等于 target；把每个 current 原子设为 pending，清 pending、置 waiting=false，删除 delete job，最后删除 package 行。任一复查或 affected-row 失败都 rollback。
7. `ON DELETE RESTRICT` 是遗漏 current/pending/job 引用时的最后保护；若触发则 transaction rollback，不强删。COMMIT 回包不确定时重连读取 package/job/apex：package 已不存在表示重绑已提交，只做清理；job 仍 draining表示未提交，继续同一 saga；无法判定时 fail closed。
8. DB 提交后删除 runtime、candidate/publishing/base ref 和正式 accepted ref；失败只留下不可路由文件/ref，由 orphan scanner 重试。bare Git 中不可达对象按后续正常 GC 回收。

删除 package 绝不自动 drop、迁移、归档或猜测它曾经使用的业务表和数据。`0` 永不可通过此流程删除；任何已删除 ID 都不再分配。

## 12. 默认零持久化的具体边界

### 12.1 平台 helper 一项一效

| 调用 | 默认 durable effect |
|---|---|
| `fetch_http` / `fetch_playwright` | 无内容写入；平台 helper 只结算自己的限速/执行预算 |
| `submit_url` | 写 GET frontier 身份/发现事实，不保存当前响应 |
| `store_artifact` | 写指定 bytes 和 Artifact 元数据，不创建 capture/record |
| durable archive-capture API | 原子写明确请求的 URL/body/capture/Artifact 图 |
| `ctx.db` | 只执行 package 明确提交的 SQL；可以有多个有意效果 |
| `router.run` 返回值 | 无自动 durable effect |

平台 helper 不得互相夹带副作用。package 自己通过 `ctx.db` 编排多表事务是明确行为，不受“一项一效”限制。

### 12.2 显式 archive capture

显式archive capture使用`get_captures`、`post_captures`和`artifacts`；POST请求bytes由
`post_captures.request_artifact_id`直接引用Artifact，不建立request-body中间表。进入该路径时继续保证：

- URL/request body/capture/Artifact 关系原子；
- exact bytes 和 Content-Type 校验；
- `/render/{unix_seconds}/{original_url:path}` 离线回放；
- APP origin 与 REPLAY origin 分离；
- 匹配失败不回源，损坏 Artifact fail closed。

capture 不强制保存 script/package provenance。package 如有审计需要，自己显式设计表。

### 12.3 删除统一 record 后的消费者

| 旧消费者 | 现行处理 |
|---|---|
| approval staging row gate | 删除；审核 package 代码和即时验证，不要求 record |
| `get_record_by_url` | 平台不再实现；package 可自建 |
| `render_url` | 仅 package 自有数据或显式 archive capture 支持 |
| historical acceptance | 删除统一重提取；可选 fixture/live/package-owned data |
| production recent-record review | 删除统一查询 |
| review dossier | 不查询 record-view；只显示当前有界候选信息 |
| extraction-quality record label | 删除 record-view subject/queue |
| generic table browser record view | 删除 |
| staging record promotion | 删除；validation DB 始终 rollback |
| record persistence identity/hash | 删除，不换 locator |

## 13. As-built 实现映射与剩余验证

fresh 主线已经实现，不再维护分阶段的未来实施顺序。当前 dirty working tree 的主要映射如下：

| 边界 | 当前实现 |
|---|---|
| Schema 与 bootstrap | 唯一 Alembic baseline `0001_fresh_schema`、ORM metadata 和 bootstrap 直接建立最小 package/apex/plan/job 模型，并创建 active package `0` |
| Source 与 release | `package_layout.py`、`package_tree.py`、`package_repository.py`、`candidate_store.py`、`package_asset_lock.py`、`package_releases.py` 实现 durable layout/ready marker、candidate digest、accepted ref CAS、线性历史、统一资产锁、complete release、atomic pointer 和 delayed cruft GC |
| Contract 与 execution | `lifecycle_contract.py` 进行不执行候选顶层代码的 AST/compile 检查；`lifecycle_executor.py`、`router_runtime.py` 与 invocation supervisor/broker 实现验证、激活和运行事务边界 |
| Authoring 数据库边界 | `authoring_tool_broker.py` 在宿主执行 MCP tools；CLI/stdio 子进程只持有 socket + token capability，每个 `tools/call` 新建并关闭一个 gated 短 DB scope |
| Invocation 资源 | `db_broker_resources.py`、`invocation_supervisor.py`、`platform_helpers.py` 和 `playwright_browser.py` 使用单一父 cgroup 汇总 package/DB/HTTP/browser memory/PID，leaf 负责 worker 结算；browser 按冻结后的 package scratch 剩余额度创建 tmpfs |
| Workflow 与恢复 | `workflow_store.py`、`workflow_runner.py`、`review_workflow.py`、`delete_workflow.py` 和 reconciler 实现 current/pending/waiting、审核 CAS、恢复与删除 saga |
| 生产组合 | `api/runtime.py` 的生产组合共享 execution、validation、activation、workflow/reconciler、delete、frontier、plan、archive 和 console 边界；startup quarantine 在 poisoned 初始化后保持 fail closed |
| 路由与 cursor | route package gate、ProjectSession/fence 和进程内安全完成前缀实现 RUN/CANCELLED/MAINTENANCE/INDETERMINATE 及对应 cursor settlement；数据库只持久 singleton cursor/start |
| 零默认持久化 | routed fetch 默认不写内容；frontier、Artifact、archive capture 和 `ctx.db` 只在 package 显式调用时产生 durable effect |

上述是代码和聚焦测试层面的 as-built 事实，不是 production-ready 声明。交付前仍需取得并记录以下证据：

1. 在目标 Linux 主机实测 delegated cgroup v2、bubblewrap、独立 UID/GID、只读 mount、network/PID namespace、scratch quota、helper-only egress、普通 INET socket 无 route、零 capability/raw socket 不可用、子进程无法绕过、double-fork 与 cleanup；
2. 使用真实 PostgreSQL 运行 opt-in broker integration，并验证 DDL/DML rollback、CAS commit、COMMIT 结果不确定、worker crash、物理连接关闭和 backend 消失；
3. 对 accepted ref、export、complete marker、pointer swap、正式 `prepare`、DB COMMIT、job cleanup 和 delete 边界执行 crash/SIGKILL/multi-process recovery matrix；
4. 在目标 cgroup v2 上实测父层 aggregate memory/PID、四类 leaf 清理和 browser scratch 冻结/剩余额度协议，并完成 Python 全量测试、frontend test/build/audit、schema drift、route inventory 和 legacy 负向扫描。

## 14. 测试证据与验证矩阵

仓库已有覆盖 schema、source/release、workflow、routing、lifecycle 和 broker 的聚焦测试。下列条目是必须持续满足的回归矩阵，不表示本次文档审校已运行或证明所有条目；真实数据库、Linux 隔离和 crash 条目必须以目标环境的实际结果为准。

### 14.1 Schema 与默认路由

- fresh bootstrap只产生目标schema并预置`id=0, is_active=true`；
- apex current 默认 0 且 NOT NULL，current/pending FK 与索引存在；
- package `is_active`默认false，数据库没有字符串status列或生命周期CHECK/enum/trigger；
- plan 唯一身份是 apex + logical entrypoint；
- 四张删除表和 package/capture 旧字段完全不存在；
- 不存在 upgrade、backfill 或 downgrade 测试。

### 14.2 Git 与文件契约

- `0/` 只属于主 Git；多个非零 package 共享 bare Git但历史/ref 独立；
- 拒绝和“修改”不 commit，接受才 commit；
- accepted ref CAS 冲突 fail closed；
- create/existing publication 必须显式区分；existing 缺 base、new 出现 base、merge/divergence history 和 ref transaction 任一 verify 失败都 fail closed；
- `repository.ready` 缺失/损坏、Git 配置变化、仓库 inode 替换和初始化任一目录 fsync crash 都可恢复；repository lock 跨实例/进程生效；
- 普通 Git owner 被 `SIGKILL` 后，仍运行的 Git child 继续阻止 exclusive maintenance；maintenance busy 不等待，24h marker节流、14d unreachable grace、timeout process-group cleanup 和下一轮重试均有回归；
- 任意 candidate 变化清 digest并强制重验；
- lifecycle-only 变化产生 commit，整个 tree 相同不产生空 commit；
- runtime snapshot 可由 ref 重建且对 package 只读；
- 任意内部文件名可用，不存在 N.py/codec 配对测试。

### 14.3 Validation 与权限

- authoring CLI/stdio MCP 环境不含项目 DSN/connection，authoring 授权字段恰好只有完整 socket + 64-hex token capability；伪造 capability 在打开 DB scope 前失败；
- 连续两个 authoring `tools/call` 分别打开和关闭两个 gated `ProjectSession`，ping/catalog 不打开 DB scope，且 model turn 期间没有长 session/lease；
- `prepare` 创建/修改/删除任意项目表后，`trial` 能看到，最终统一 rollback；
- `trial` 可空、可不调用 router、可自定网络次数；
- lifecycle-only candidate 的确定性检查失败不误把仍在运行的旧 accepted snapshot 置为 updating；
- package A 可通过 ctx.db 读写 package B 使用的表，不存在来源权限 gate；
- validation 的 sequence 取号不错误声称会 rollback；
- 事务外网络效果测试明确可能重复；
- DB 不可用时 hook 不运行；
- 人工审核期间 API/scheduler/worker 已恢复且无长 transaction。

### 14.4 审核状态机

- LLM 不创建 package 时没有 package 行；
- validation 未成功时不能进入人工审核；LLM 停止后的 no-target/create/change/repair 四个 abort 分支分别得到正确 current/pending/waiting/job/status 终态；
- 没有有效 digest 时接受不可用；正常“修改/拒绝/接受”竞争同一 state+digest+review-epoch CAS，`activation_failed` 修改竞争 state+review-epoch CAS，只有一个 winner；同 digest 在新 epoch 再现时旧请求仍必须 conflict；
- 跨 package accept/freeze 在同一短事务锁定 apex、current package 和 target package，复核 binding 未变且 current 仍 active 后才进入 publishing、置 target updating；并发 `A→B` 与 `B→A` 只有一个 winner，loser 零 mutation 留在 `awaiting_review`，不得产生双 `activation_failed`；
- 新建后拒绝会删行、清 pending/waiting且 ID 不复用；
- 普通已有修改拒绝恢复 active，已知错误修复拒绝保持 updating；
- “修改”保留 waiting、覆盖最新意见并重新验证；
- 复用已有 package 即使无代码差异也完整验证、审核和正式 prepare；
- 接受只重跑 prepare，不重跑 trial；
- 正式事务失败时 current/pending/waiting/status 满足第 9.4 节。
- existing accepted ref 未激活时，拒绝/LLM stop 均回到 activation_failed并保持 updating、pending、waiting、job/base；activation_failed→generating 后必须重新验证和审核；create 则可删除全部 refs/runtime/row且 ID 不复用。

### 14.5 路由与并发

- 已取得 global shared execution lease 后，waiting=true、current 非 active、snapshot 无效，或 package generation/delete gate 冲突并经 DB 复核为 waiting/updating 时直接取消；
- global execution gate 冲突属于维护：scheduler 不取项、不推进 cursor，API/render 返回维护结果；
- 取消推进 scheduler cursor，但 attempt/success/failure/限流计数不变；
- pending 从不被运行，且不 fallback 到 0；
- DB 路由/结算故障时 package 不运行、cursor 不推进；
- 已开始旧 frame 可完成，之后的新 frame取消，frame 归零前不切 runtime；
- 已准入 frame 到达自身 runtime limit时按正常 timeout attempt 结算、杀整个 cgroup并 rollback，没有 orphan 子进程；
- 同 apex 双 job和同 package 双 writer由锁/CAS串行化；
- 多 apex 共用非零 package 时站点故障不冻结 package，当前 accepted snapshot 的确定性 package 错误会统一进入 updating；`0` 的错误 fail closed并走主项目修复，不创建 Site-AI repair。

### 14.6 Runtime transaction 与 limits

- 一个 `invocation-*` 父 cgroup 持有汇总 memory/PID 上限，`package-*`、`db-*`、`http-*`、`browser-*` 都是其直接子 leaf；父层上限不能被四份 leaf 预算放大；
- browser 调用冻结 package leaf，按 `/proc/<pid>/root/scratch` 已用量只授予剩余 tmpfs，在 browser worker 结算后解冻；冻结/计量/解冻失败 fail closed，且 browser worker 不使用 `RLIMIT_FSIZE` 代替总 scratch 限制；
- router 正常返回且 cleanup 成功才 commit显式 DB 写入；
- COMMIT 前的异常、结果越界、超时或残留 child均 rollback；COMMIT 回包不确定标记 indeterminate，不报告成功或继续结算，恢复后重试可能重复已提交效果；
- None/JSON/bytes 不自动写内容表或对象存储；
- validation/runtime 分别继承全局默认并应用 package override；
- 非有限、非正数或未知 limit fail closed，没有隐藏全局硬上限；
- package 和子进程的普通 INET socket 无法连接宿主或公网，raw socket 因零 capability 不可用；只有宿主 helper worker 联网，`direct` route 不改变该事实。

### 14.7 发布恢复与删除

- 在 commit、export、runtime swap、ref CAS、prepare、DB COMMIT 和 cleanup 每个边界注入 crash；
- 正式 prepare 返回后若仍有 authored child、helper/broker RPC 或 package/helper worker leaf 未清空，必须在状态 CAS/COMMIT 前失败并 rollback；DB broker leaf 在事务终结后退出，随后父 cgroup 也必须清空；
- 在 canceling/aborting/rejecting/activation_failed/delete-fencing-draining 的每个外部清理和最终事务边界注入 crash，并覆盖 activation_failed→generating 与 target 自身唯一 recovery-job→delete 原地接管；
- 恢复结果只能是旧 current + updating pending，或新 current + active，不能执行半发布 snapshot；
- COMMIT 回包不确定通过 DB 状态判定，不盲目重跑 prepare；
- active runtime 与 Git ref 不符时 fail closed并重建；
- 删除被引用 package 先批量切替代，漏引用由 FK RESTRICT 拒绝；
- delete/fencing/draining crash 后从 coordinator job + 各 apex pending replacement 继续，不丢替代映射；最终事务重新确认 replacement active；
- delete 首事务必须锁定完整 current/pending apex 集及其未完成 job；引用 apex 上存在未选 target 的 select（`target_package_id=NULL`）或指向 package B 的 `activation_failed` 等跨 target job 时必须零 mutation 拒绝，不能先 fence 后自动 cancel；与这些 job 的锁交错回归必须证明不存在漏检窗口；
- 反向跨 package accept 的 loser 保持 `awaiting_review` 后，其 target package delete 可以按“target 自身唯一 writer”规则原地接管该 loser；accept-freeze 与 delete-fence 的锁交错必须只有一个合法终态；
- delete/fencing 必须在 replacement 选择前阻止新 workflow/reuse/binding 进入 target，持续并发下也能收敛；
- generation/publisher 持 package asset lock 时 delete cleanup 必须等待；delete fence 提交后，旧 writer 在任何新 side effect 前的 fresh DB fence 必须失败且不得重建 candidate/ref/release。owner 被 `SIGKILL` 而 authoring child仍存活时，child handoff fd继续阻塞 delete，child退出后才放行；普通 runtime/Git child看不到该 asset fd；
- recovery job 的发起 apex 仅 pending 指向被删 package、current 指向其他包时，删除接管会清该 pending/waiting，最终不被 pending FK 卡住；
- 删除相关 workflow 后 pending=NULL、waiting=false 且 job 不存在；
- 删除后业务表数据保持不变，ref/runtime cleanup 可重试；
- 被拒绝或显式删除的任意 package ID 都不复用；
- package 0 的 Site-AI 修改/删除全部拒绝。

### 14.8 默认零持久化

- 普通 GET/POST/Playwright fetch 前后 capture/request body/Artifact/record 和 object bytes 不变；
- `submit_url`、ctx.db、store_artifact 和 archive capture 只产生显式请求的效果；
- 显式 GET/POST archive capture 可离线回放且不回源；
- 代码、API、前端和 schema 中没有统一 record backend、逐 trial event 或逐文件 registry 替代物。

### 14.9 验证命令与证据解释

```bash
make test
make test-integration
make frontend-test
make frontend-build
make local-schema-drift-check
make local-readiness
make local-gate
```

只验证 fresh install/bootstrap、正常运行、故障 rollback 和 crash recovery；不验证旧库 upgrade、备份迁移、downgrade 或兼容 API。`tests/integration/test_site_ai_process_broker_postgres.py` 只有在设置 `WEBARCHIVER_TEST_POSTGRES_URL` 时才会运行；未配置导致的 skip 不是 PostgreSQL 证据。该 harness 为聚焦数据库语义而使用 test-only no-cgroup controller，也不能替代目标主机的 cgroup/bubblewrap 验证。

## 15. 风险与明确接受的取舍

| 风险/失去能力 | 处理或接受方式 |
|---|---|
| validation 可长时间暂停同 DB 的项目入口 | 使用 effective validation limit 和可取消 gate；无全局硬上限意味着错误配置仍可能造成很长维护窗口，这是已接受取舍 |
| candidate DDL 即使应用暂停也可能锁住外部 DB client | 接受 PostgreSQL 正常锁语义；人工审核期间不持锁 |
| candidate/package 可操作任意项目表 | candidate 在人工审核前的 validation 已获得该能力；生成器和候选从此时起即属于 trusted-code threat model，不存在 package 间数据隔离 |
| 任意表读取 + 公网 helper 仍允许数据外传 | network namespace 阻止直连绕过，但不能阻止 package 把它有权读取的数据放入通过平台策略的 helper URL/header/body；仍按 trusted code 审核 |
| 无 package lifecycle CHECK/工作流 trigger | 平台流程以锁/CAS保证自身写入；任意 SQL 破坏控制行时只能 fail closed并人工修复 |
| package 尝试直接网络绕过 helper policy | 无 egress network namespace 阻断；边界无法验证时 fail closed，不降级为共享宿主网络 |
| plan 代码捕获预算异常并继续 | host-only exhaustion latch 阻止普通成功；`max_fetches` 在 dispatch 前预扣，`max_seconds` 由宿主 deadline 强制 |
| 网络/对象存储/sequence 效果不能 rollback | 接受；prepare 需可重入，外部 exactly-once 不提供 |
| package 可设置极高但有限的 limits | 前端展示 effective limits并允许 operator 取消；按决定不设全局硬上限 |
| Git/FS/DB 无跨系统 ACID | 使用 updating 围栏、publishing job、immutable snapshot、CAS 和启动恢复器；不执行半发布代码 |
| DB 不存 activation commit，job 完成后即删除 | DB 与 durable bare Git 必须作为同一备份/恢复单元；ref和runtime若一起被静默回滚到旧 accepted commit，平台无法仅凭 DB 自动检测 |
| bare Git ref 被越权改写或对象丢失 | bare Git 只允许 publisher 写并启用持久化/fsync；ref 是源码真相，因此越权改写无法靠 DB hash 自动识别，缺失/损坏时 fail closed并从协调备份恢复 |
| 同 ID 原地更新影响全部共享 apex | 这是同 ID 语义；只改部分 apex 时新建 package |
| 已知坏包修复被拒后持续不可用 | 保持 updating 比重新启用已知错误代码更可靠；改绑 0/其他包或继续修复 |
| 不保存 trial/job 历史 | 接受较弱审计；只保留当前协调和 Git accepted 历史 |
| 无默认 capture/record/provenance | 接受无法历史重提取、统一 review、通用查询或证明生产者 |
| package 删除不清业务数据 | 避免猜测表归属；数据清理由显式 accepted prepare 或独立人工操作负责 |
| runtime 不允许依赖宿主可写文件 | 使用 DB、对象存储或外部服务显式持久化；本地 scratch 只用于一次 invocation |

这里最重要的安全事实是：即使 package 不能直接出站，未审核 candidate 在 rollback 型 validation 中仍能读取任意项目表，并把数据放入获准的公网 helper 请求或制造外部效果。生成器、candidate 和 accepted package 都必须被视为受信任代码；人工审核只决定是否发布，不是数据隔离边界。network namespace、cgroup、只读 snapshot 和凭据隔离缩小绕过面，但不能提供 package 间数据访问隔离或完整防外传承诺。

## 16. 持续不变量与交付门

现行代码必须持续满足以下不变量：

1. fresh schema 没有 legacy package/script/trial/record 概念和兼容路径；
2. package 只有 updating/active，current/pending/waiting 的业务语义完整；
3. 默认 `0` 非 NULL 路由可用且不进入 Site-AI 发布；
4. 固定入口只有 `router.py` 与 `lifecycle.py`，内部文件无命名/绑定历史负担；
5. LLM 无固定尝试次数，rollback 型 prepare/trial 成功后必须人工审核；
6. 修改、拒绝、接受、新建、复用、已知错误修复和 lifecycle-only 分支均按本文结算；
7. accepted-only Git、digest、immutable runtime、updating 围栏和 crash recovery 不会执行半发布代码；
8. waiting/updating 取消推进平台 cursor但不伪造 attempt/result，DB 故障则不推进；
9. authoring MCP 无 DSN 且每工具调用使用 fresh gated DB scope；ctx.db transaction、任意项目表能力、helper-only egress、子进程和 effective limits 与文档一致；
10. 单一 invocation 父 cgroup 汇总 package/DB/HTTP/browser memory/PID，leaf 只承担单类 worker 结算，browser scratch 严格使用冻结后的剩余额度；
11. 普通抓取默认零内容持久化，显式 archive capture 仍可严格离线回放；
12. 删除 package 不遗留可路由代码，也不误删业务数据；
13. 后端、前端、API、测试和现行文档不再承诺旧 trial 计数、统一 record、逐文件状态或兼容迁移。

对外声称 production-ready 还必须完成第 13 节的真实 PostgreSQL、目标 Linux、crash/multi-process 和全量回归验证，并保留可复核结果。聚焦测试存在、测试被 collect，或 opt-in integration 因未配置而 skip，都不能替代这些交付证据。
