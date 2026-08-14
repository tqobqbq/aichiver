# WebArchiver 架构

本文描述当前 dirty working tree。产品要求以 `docs/requirements-and-framework.md` 为准，Site-AI
详细流程以 `docs/site-ai-package-storage-simplification-plan.md` 为准，数据库事实以 ORM metadata
和唯一 Alembic baseline 为准。

## 当前状态

| 领域 | 当前实现 | 仍需端到端证明 |
|---|---|---|
| Schema | `0001_fresh_schema` 是唯一 baseline；旧 script/trial/record-view 表不在 metadata 中；bootstrap 创建 active package `0` | 真实 PostgreSQL fresh bootstrap 与 drift gate 的最终全量回归 |
| Package source | 非零 package 共用独立 bare Git；每包使用 `refs/packages/<id>/accepted`；candidate 在 Git 外按 job+digest 固定；release 是可校验、可重建的只读导出 | 多节点备份/恢复和每个发布 crash 边界的集成验证 |
| Workflow | current/pending/waiting、`updating/active`、job claim epoch、modify/reject/accept、delete/recovery CAS 已有 fresh 实现；runner、reconciler 和 delete coordinator 已进入生产组合 | 应用 lifespan 长期运行、COMMIT 不确定、SIGKILL 和多进程恢复矩阵 |
| Validation/runtime | 固定 `router.py:run` 与 `lifecycle.py:prepare/trial/LIMITS`；validation 严格一次 `prepare → trial → rollback`；正式接受只运行 `prepare`；每 invocation 新物理 DB connection 并关闭；package child 使用无 egress network namespace，联网只经宿主 helper | Linux cgroup v2、bubblewrap、network namespace、scratch quota、helper/broker 总资源边界在目标部署环境中的验证 |
| Routing | global/package gate、current 双读、waiting/updating 取消、maintenance/indeterminate 与 cursor 语义已接入生产 runtime；ProjectSession/fence 持有 lease 到 settlement | 真实 PostgreSQL、多进程和长期运行下覆盖所有入口的故障注入证明 |
| 内容持久化 | 普通 routed fetch 默认不写 capture、Artifact、record 或 provenance；archive capture 是显式写入口 | 全运行面零隐式持久化回归和真实对象存储故障注入 |

上述“已有实现”指代码边界和聚焦测试已经存在，不等于 hostile-code sandbox 或 production
readiness 已经得到证明。无法建立要求的执行边界时必须 fail closed，不能回退到宿主进程直接执行。

## 三条产品主线

1. **显式网页归档**：将被明确选择的 GET/POST 响应及其 URL、request body 和 Artifact 关系原子保存，
   只依赖这些持久事实离线回放。
2. **GET frontier**：按 `get_urls.id` 进行 id-watermark sweep；主题分数只影响发现准入，不把已准入
   URL 改排成持久优先队列。
3. **Site-AI package**：由 package 自己实现站点抓取、发现、持久化和返回逻辑，平台只协调身份、
   调度、审核、事务、发布和执行资源。

浏览器扩展、WARC/WACZ、统一 record backend 和旧 generated-script 控制面都不是当前运行面。

## Fresh 数据与路由

`site_ai_packages` 是唯一 package 注册表。一行只保存稳定 ID、`updating/active` 状态和时间；不保存
apex、manifest、文件、trial 次数、审核历史、Git OID 或版本。

每个 apex 保存：

```text
site_ai_package_id          current，NOT NULL，默认 0
pending_site_ai_package_id  尚未激活的下一 binding
site_ai_package_waiting     当前是否有未完成 workflow/delete 结算
```

路由只读取 current。取得 global shared execution lease 后，平台必须可靠确认 apex 不 waiting、current
package 为 active 且 immutable snapshot 有效，再取得并持续持有 package shared lease。waiting/updating
使 scheduler 请求直接取消并推进 cursor，但不写 attempt/result；维护 gate 或数据库结果不确定时不取项、
不运行也不推进。

GET sweep 用短生命周期的单列 marker 表 `sweep_completions(url_id)` 弥合 invocation COMMIT 与进程内
cursor buffer：当前轮次号只存于 singleton `sweep_state`，成功/失败/取消由 URL 结算事实表达，marker 不
重复保存 round 或 outcome。RUN success 将 authored effects、URL摘要和marker同事务提交，waiting/updating
只提交marker。后续 cursor transaction复核marker、只推进连续完成前缀，并原子删除已消费marker；
重启因此不会重复执行已经实际提交但回包丢失的URL。

`crawl_plans` 以 `(apex_domain_id, entrypoint)` 唯一。`entrypoint` 只是传给 `router.run` 的逻辑字符串，
不推导 Python 文件或 package 版本。package 更新和 apex 换 binding 都不自动重置 cursor。

URL 数据面只有 `canonical_wire_url` 一种持久身份。archive、frontier、API search、replay 和 Memento 都先
使用同一 serializer，再按该精确 identity 读写；不聚合 Unicode 旧行、解码后的 percent 变体或其他
`equivalent_persisted_urls` 候选。fresh 项目没有需要兼容读取的旧 URL representation。

## Package source、Git 与 release

平台固定文件契约只有：

```python
# router.py
def run(ctx, request):
    ...

# lifecycle.py
LIMITS = {"validation": {...}, "runtime": {...}}

def prepare(ctx) -> None:
    ...

def trial(ctx) -> None:
    ...
```

其余文件完全属于 package，可任意命名、组合、修改和删除。codec、crawler、parser、template 与 fixture
没有平台身份，不存在 manifest、编号文件、codec 配对或追加不修改规则。

默认 package `scripts/site_packages/0/` 跟随主项目 Git，不进入 Site-AI workflow。所有非零 package
共用一个独立 bare Git；每包 accepted ref 形成自己的线性历史。只有人工接受产生 commit；整个 tree
不变时省略空 commit，`lifecycle.py` 的真实变化也会 commit。

candidate 目录按 job 隔离，并由完整 tree digest 固定。静态检查、动态验证、人工 diff 和最终 commit
必须面对同一 digest。accepted ref 是源码真相；runtime release 是只读、带 complete marker 的可重建
导出，pointer 不得指向未完成 release。

## Workflow、验证与人工审核

LLM 可选择不创建、复用或修改已有非零 active package、创建新 package，或者修复已知错误 package。
`llm_jobs` 只保存未完成工作的最小协调字段；候选正文在数据库外，workflow 完成后 job 删除。

每个新 digest 的动态验证只有一次平台编排：

```text
取得 global exclusive execution gate并重验 job/digest/claim
→ BEGIN
→ prepare(ctx)
→ trial(ctx)
→ 关闭 ctx/helper/broker ingress
→ 终止并等待 invocation 清空、确认无未结算 RPC
→ ROLLBACK
→ 释放 gate
→ 等待人工审核
```

没有 code-supplied entry URL 时，`trial` 可以为空；存在入口时，候选必须至少通过平台 helper 成功请求一个
真实入口，并自行用该响应解析、显式持久化和验证一个有用结果。冻结宿主硬门只证明真实目标请求，语义结果仍
须由 trial 断言并在人审时复核。fixture、mock、合成 URL 或吞掉错误都不满足。平台不规定 LLM 的修改/重试
次数；candidate 变化后必须从头验证。人工审核期间没有长事务，也不持有全局 gate。

人工动作只有 modify、reject、accept。modify 保留 waiting并让 LLM 按最新有界意见继续；reject 按
create/change/repair/recovery 分支删除新行或恢复原状态；accept 固定 digest、发布 accepted source，
正式只执行 `prepare`，再以 CAS 激活 package 和 apex binding。COMMIT 结果不确定时保留可恢复协调态，
重读数据库判定，不能声称已经 rollback。

durable `reviewed.json` 同时绑定 digest、effective limits 和产生该审核轮的 `reviewed_epoch`；该值等于 job
进入审核时的 `claim_epoch`。API/UI 展示 job `claim_epoch`，动作请求以 `expected_review_epoch` 回传。
modify/reject/accept 都 CAS state + digest + epoch，`activation_failed` modify CAS state + epoch，因此旧请求即使
遇到新一轮相同 digest 也不能形成 ABA 命中。

## 生产组合与数据库边界

`ProductionSiteAiRuntime` 组合 execution、validation、activation、workflow/reconciler、delete、frontier、
plan、archive 和 console 所需的共享 gate、repository 与 transaction 边界。API lifespan 在开放流量前先
通过同一数据库 gate 加载 runtime-settings overlay，再构造依赖并执行一次 recovery reconciliation；启动过程
一旦进入 poisoned 状态，同一进程会持续保持 quarantine，不会用进程内重试把未知结果降格成可服务状态。

正常执行通过 ProjectSession/fence 在 COMMIT 前复核准入条件，并把 global/package shared lease 保持到
invocation cleanup 和 transaction settlement 完成。waiting/updating 是已确定的取消；维护 gate、数据库读取
失败或 COMMIT outcome unknown 是 fail-closed/indeterminate，不能猜测 package、执行 package 或臆测推进 cursor。

fresh PostgreSQL 使用一个共同的 `NOLOGIN` owner role 持有项目 schema/objects。平台 app login 与 broker
data login 都是 owner 的 `INHERIT` member；受信任宿主连接在 migration、bootstrap 和 package SQL 前显式
`SET ROLE` 到共同 owner，因此平台与 package 新建对象具有相同 owner。role/login 凭据只存在于平台和
broker 进程，package child 只看到 `ctx.db` RPC；broker 拒绝 `SET ROLE`、`RESET ROLE` 和其他 session/role
控制，不能把共同 ownership 误解为向 child 下发数据库身份。backend-control login 不继承 owner，只持有
观察和终止 Site-AI backend 所需的最小 PostgreSQL 能力。startup preflight 使用真实 data credential 验证
角色/owner、DDL/DML rollback 和通过 `PUBLIC`、membership、扩展或 `SECURITY DEFINER` 暴露的函数面；
只验证角色属性或 SQL parser 不足以开放执行边界。

production broker 每次 invocation 都在 spawned process 中新建一条独占 physical psycopg connection。
transaction 结算后无论成功或失败都关闭 connection，并确认对应 PostgreSQL backend 已消失；当前没有
data connection 回池路径。未来若引入复用，完整 session reset 与 reset 失败即关闭必须先成为硬门。

## Invocation 与事务边界

`site_ai/lifecycle_executor.py` 和 `site_ai/router_runtime.py` 只负责顺序与 settlement 语义；effectful
边界通过 supervisor、transaction scope、context factory 和 gate 注入。package 不应在宿主进程 import。

当前 Linux executor 位于 `site_ai/invocation_supervisor.py`、`invocation_child.py` 和 `db_broker.py`，并在
child hello 时自检关键隔离事实：

- package 进程只得到只读 snapshot、独立 scratch、RPC endpoint 和无项目凭据的 `ctx.db` client；
- package 进程位于无宿主/公网 egress 的独立 network namespace；只读挂载目录中的 pathname Unix RPC socket 可用，普通 INET socket 无 route，raw socket 因零 capability 不可用，子进程继承同一边界；
- 平台持有 PostgreSQL transaction；package 不能自行 commit/rollback或另建项目 DB connection；
- broker 允许任意项目表的事务内 DDL/DML，但拒绝 transaction/session/role/cluster/server-file 管理；
- cgroup v2 约束总 memory/PID，monotonic deadline 约束总时间，result/log/RPC/scratch 使用 effective limits；
- hook 返回后先封闭所有 ingress、终止并等待整个 invocation 清空，再 rollback 或 commit；
- broker process 新建并独占 physical DB connection，结算后总是关闭并证明 backend 已退出。

上述代码实现和 hello 自检仍不是目标部署主机的端到端证据。当前文档不声称所有部署主机已具备
delegated cgroup、bubblewrap、独立 UID/GID、network/mount/PID namespace 或 quota scratch；缺一项时 Site-AI
执行应不可用，而不是降低隔离级别。

三个入口只能通过 `ctx.http`、`ctx.browser` 或 `ctx.archive_capture` 出站，实际连接由宿主 helper worker
执行。宿主 transport 可配置 `direct`、`pool:auto` 或 opaque route；runtime child 不按调用选择 route，也看不到
proxy 坐标。`direct` 表示宿主 helper 直连，不表示 package namespace 有 egress。任意项目表读取加获准的
helper 请求仍意味着 candidate 与 package 是 trusted code；人工审核是发布门，不是防外传安全边界。

PlanRunner 为 scheduler invocation 创建 host-only budget。四种联网/归档 helper 在 dispatch 前预扣
`max_fetches`，包括随后失败的 attempt；耗尽状态不能被候选捕获后清除。`max_seconds` 使用宿主 monotonic
deadline，并收紧 package/helper 工作时间。边界清理成功的单纯预算耗尽按 plan continuation 结算，不能记作
普通成功或 package failure。

## 持久化与回放

普通 `router.run` 的 response、解析结果和返回值默认只在本次执行内存中。成功不要求创建 URL、capture、
Artifact、record 或 package provenance。durable effect 只能来自 package 明确调用：

- `submit_url`：提交 GET frontier 身份；
- archive-capture API：原子保存明确的 GET/POST archive capture；
- `store_artifact`：保存指定 bytes；
- `ctx.db`：执行 package 明确给出的 SQL。

公开 `/render/{unix_seconds}/{original_url:path}` 只读取显式 archive capture，未命中不回源。普通 routed
fetch 没有历史查询、统一 review、重提取或通用 replay 承诺。

## 目录与规范入口

- HTTP 组合：`src/webarchiver/api/app.py`、`api/runtime.py`、`api/routes_site_ai.py`
- 路由 gate：`src/webarchiver/route_packages/{gates,postgres_gates,routing,execution_context}.py`
- lifecycle/runtime：`src/webarchiver/site_ai/{lifecycle_contract,lifecycle_executor,router_runtime}.py`
- execution boundary：`src/webarchiver/site_ai/{invocation_supervisor,invocation_child,db_broker}.py`
- source/release：`src/webarchiver/site_ai/{package_tree,package_repository,package_releases}.py`
- workflow/review/delete：`src/webarchiver/site_ai/{workflow_state,workflow_store,workflow_runner,review_workflow,delete_workflow}.py`
- 显式归档：`src/webarchiver/application/archive_capture.py`

当前实现差距见 `docs/current-state-and-architecture-debt.md`；mounted HTTP 真相见
`docs/api-route-inventory.md`。
