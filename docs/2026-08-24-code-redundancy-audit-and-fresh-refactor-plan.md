# Aichiver 代码冗余审计与 Fresh 大重构执行方案

> 状态：当前最高优先级重构决定与执行基线
>
> 基线日期：2026-08-24 JST
>
> 审计对象：当前 dirty working tree
>
> 最高产品权威：`docs/requirements-and-framework.md`
>
> 执行快照：截至 2026-08-27 UTC，代码 cutover 与自动化验收已完成；仅真实模型端到端 B5 smoke 尚待执行

本文记录当前项目结构、代码冗余结论、最终目标架构和详细执行顺序。项目尚未投入运行，因此可以直接修改唯一 fresh schema、删除旧机制、重排目录和重写内部协议；不建立兼容层、双写、backfill、deprecated alias 或过渡双栈。

本方案只处理平台代码和普通文档。**Template-tree codec 暂时完全冻结**：不修改 `src/aichiver/site_ai/template_tree/**` 的格式、算法、行为和测试判据。

本文已经从 pre-cutover 计划进入 as-built 收口阶段。WP-01、WP-02、EPIC-A、WP-03 以及 EPIC-B 的生产代码迁移均已落地；旧 source/version 双数据面、PackageTree、Site-AI MCP/tool broker 和 Authoring 临时数据面没有作为兼容路径保留。Python、fresh PostgreSQL、真实浏览器、Codex direct capability、frontend、静态检查与冻结值复验均已通过。尚未取得的是一次实际模型调用驱动的完整 B5 链路证据；它不能由 no-model preflight、sandbox canary 或 mock workflow 测试代替。因此代码 cutover 与自动化验收已完成，但包含真实模型证据的整轮 Definition of Done 仍诚实保持未完成。

---

## 1. 已确认且不再讨论的产品决定

### 1.1 彻底删除 PackageTree

删除：

- `src/aichiver/site_ai/package/tree.py`；
- `PackageTree`、`PackageTreeEntry`、`PackageTreeCaptureLimits` 及全部异常；
- tree SHA-256；
- stable tree capture；
- inode/root replacement复验；
- symlink/special-file tree scanner；
- tree路径与资源预算；
- candidate bytes snapshot；
- snapshot materialization、restore和custom export；
- runtime/frontend整树扫描及依赖这些结果的完整性状态。

不抽取“SecureTree”“SafeDirectorySnapshot”或其他同类替代层。Git commit export、普通目录读取和现有 package contract validation 足以承担最终流程。

Template-tree codec 与这里的 package文件树无关，继续冻结。

### 1.2 Package 0 直接属于主项目

Package 0：

- 位于 `scripts/site_packages/0/` 或后续等价主项目源码位置；
- 由主项目 Git 管理；
- 随应用 deployment 和重启更新；
- 不进入 Site-AI workflow；
- 没有 candidate；
- 没有 accepted ref；
- 没有 package source digest；
- 没有独立 deployment copy；
- 没有 runtime pointer；
- 没有 PackageTree验证。

运行时直接读取当前应用 deployment 中的 Package 0源码。共享 SDK或Package 0换代仍通过应用级stop-new、drain/terminate和部署完成，不建立package级热切换系统。

### 1.3 非零 package 当前 revision 由数据库唯一保存

Fresh schema给 `site_ai_packages` 增加：

```text
current_commit_oid NULL
```

规则：

- Package 0的该字段为NULL；
- 新建非零package在首次activation前为NULL；
- active非零package必须有有效commit OID；
- `site_ai_packages.current_commit_oid`是当前运行source revision唯一业务真相；
- 不存在moving `refs/packages/<id>/accepted`；
- 不存在runtime current pointer；
- Git ref只保持object reachable，不表达current/accepted业务状态；
- runtime export是commit-addressed可重建cache，不能反向成为source truth。

### 1.4 Candidate只使用Git commit OID

Fresh schema把：

```text
llm_jobs.candidate_digest
```

直接替换为：

```text
llm_jobs.candidate_commit_oid
```

不保留双列、fallback parser、backfill或旧字段测试。

commit OID是candidate revision identity。Git tree/blob OID只在Git内部用于：

- `git write-tree`；
- same-tree no-op判断；
-读取commit内容；
- Git GC和object校验。

业务层不再保存tree OID、blob OID或第二套content identity。

### 1.5 Git流程保持简单高效

复用现有单一bare `packages.git`，不建立每轮私有repository或第二个object store。

模型编辑Git外普通candidate目录。宿主使用job-private index：

```text
candidate directory
+ packages.git
+ GIT_INDEX_FILE=<job-private-index>
```

一次submit/repair后的提交：

```text
job lock
-> git add -A
-> git write-tree
-> 与current commit tree比较
-> 相同则复用current commit
-> 不同则git commit-tree
-> CAS更新job current ref
-> 更新DB candidate_commit_oid
-> 导出exact commit并validation
```

不永久保存每个attempt ref。最小ref topology：

```text
refs/jobs/<job_id>/<claim_epoch>/current
refs/jobs/<job_id>/<claim_epoch>/best
refs/packages/<package_id>/revisions/<commit_oid>
```

- `claim_epoch`进入job ref路径，避免旧claim ABA覆盖；
- current表示当前candidate；
- best只用于Repair回归；
- immutable package revision ref只保证object reachable；
-失败commit失去引用后由现有Git maintenance按grace回收。

### 1.6 Authoring直接使用正式项目数据库完整SQL

Authoring LLM直接获得正式项目数据库的应用级完整SQL能力：

- SELECT；
- INSERT/UPDATE/DELETE；
- DDL；
-显式transaction；
-数据库客户端支持的其他普通SQL操作。

禁止擅自改成：

- read-only；
- SELECT-only；
- Apex-scoped；
- round-local database；
- disposable database；
- shadow clone；
-自动snapshot/restore。

Authoring SQL effect可能在代码review和activation之前永久提交。Reject、Cancel、validation rollback和package删除不承诺撤销这些effect。Prompt应提醒避免无必要破坏，但平台不通过权限层限制模型。

### 1.7 Authoring使用直接能力，删除旧MCP数据面

最终模型直接使用：

-普通数据库客户端或`site-ai sql` convenience CLI；
-原packfile路径和offset；
-shell、Python和普通文件工具；
-普通可写candidate目录；
-真实网络；
-真实代理配置；
-当前正式源码、SDK、通用文档和批准知识；
-严格阶段终态JSON。

删除：

- Site-AI MCP stdio/JSON-RPC；
- MCP forwarding；
- `AuthoringToolBroker`旧数据面；
- draft-file MCP；
- URL/Capture/Artifact Apex投影；
- Artifact JSON/text/base64/range/search工具；
- opaque live-response handles；
- opaque proxy route投影；
- `site_ai_live_capture_ids`；
- `notes_json`旧授权链；
- giant tool catalog中被普通CLI取代的schema；
-只服务旧MCP输入的visibility wrapper和tests-only facade。

若上游Codex运行环境物理上无法直接连接某项能力，只允许保留不改变权限、数据范围和结果语义的最小relay/adapter。它不是产品broker、安全边界或保密层。

### 1.8 直接在当前dirty tree继续

不创建WIP snapshot、回退分支或兼容工作树。执行时：

-直接修改当前工作树；
-不reset、checkout或覆盖无关已有改动；
-同一文件内以当前内容为准继续编辑；
-每个阶段用diff和测试确认结果；
-不因无法整体回退而保留旧机制。

### 1.9 确认低效即可直接优化

不要求先证明收益才允许明显优化。以下可以直接重构：

- browser每次fetch启动Chromium；
- archive/live-fetch每请求创建`httpx.Client`；
- frontend每asset整树扫描；
- disabled learning仍创建socket/RPC facade和无用feature；
- overview N+1；
- readiness高频执行deep audit。

优化后再用测试、trace或benchmark验证没有退化。

### 1.10 Frontend registration属于immutable source

exact commit/deployment source根可以包含一个strict`frontend.json`，且只能声明`name/static_root`；文件缺失表示不注册frontend。
registration由宿主纯解析，不在`prepare`中通过`ctx.frontend`动态修改，也不为`llm_jobs`增加registration列。activation先按冻结
descriptor物化browser bytes，再在root transaction中结算frontend facts与current commit。

---

## 2. 项目结构与主要职责

Aichiver有三条产品主线：

1. **归档执行**：GET frontier、trusted package operation、显式Capture/Artifact、offline replay；
2. **学习与调度**：页面价值、链接direct/one-hop、asset scoring、adaptive sweep和fast feedback；
3. **Site-AI**：LLM Authoring、candidate validation、人工review、activation、delete和accepted execution。

四个运行平面：

```text
execution   DB current revision、process/render/periodic/frontend、frontier
learning    coordinator-owned model/checkpoint、worker prediction
governance  candidate Git、validation、activation、review、delete
authoring   provider、CLI、正式DB完整SQL、packfile、files/network
```

规范依赖方向：

```text
composition
  -> application/use case
    -> runtime/domain protocol
      -> DB/Git/storage/network leaf
```

API不直接组合Git、worker或model internals；workflow只依赖窄generator、operation executor和recovery protocol。

---

## 3. 修正后的冗余审计结论

### 3.1 可以直接删除的production代码

#### `learning/feedback/rewards.py`

它不是`page_reward.py`的同义实现，而是旧benchmark-oriented heuristic reward shaping。当前无production runtime consumer，应迁入benchmark或删除，不再留在production package。

#### `site_ai/authoring/tools/evidence.py`

只有tests消费，重复Apex Capture查询、Artifact读取、解码和ownership验证。旧MCP数据面退役后整文件和专属测试删除。

#### Replay dependency-index builder

产品没有dependency-index store。保留实际replay rewrite decision，删除只被tests使用的HTML/CSS dependency collection和版本profile。

#### Scheduler URL实验helper

SURT、Bloom-style seen-key和diagnostic profile不属于production URL identity。迁入benchmark或删除；production保留PSL/apex identity。

#### 无真实产品consumer的wrapper和barrel

以下不因contract test声明而自动成为产品API：

- tests-only runtime context/settlement/store barrel；
- visibility convenience wrapper；
-仅local experiment消费的production facade；
-空ownership package；
-无consumer private method。

删除前迁移真实consumer；旧tests改为导入唯一owner。小facade只有在确有外部SDK/API语义时保留。

### 3.2 假Settings与假schema状态

删除无production行为的Settings：

- `debug`；
- `plan_failure_retry_seconds`；
- `plan_degraded_after`；
- `default_playwright_timeout_seconds`。

删除只写不读字段：

- `ProxyEndpoint.last_failed_at`；
- `ApexSession.cookies_updated_at`；
- `ApexSession.last_login_at`。

`ApexDomain.notes_json`已随 Authoring 数据面 cutover 与旧`site_ai_live_capture_ids`授权链一起删除；生产代码中不再存在依赖它们的 MCP 读取路径。

### 3.3 必须保留的复杂度

不删除：

- root transaction、CAS、COMMIT unknown readback；
- execution/governance entrypoint分离；
- URL/Capture/Artifact graph verification；
- scheduler leadership和frontier recovery；
- workflow claim/epoch；
- package updating fence；
- typed `CaptureRef(kind,id)`；
- Artifact packfile fsync/locator规则；
-主线二正式模型和feedback机制。

删除的是重复source/version/data-plane机制，不是这些真实一致性边界。

---

## 4. 最终Source、Activation与Runtime模型

### 4.1 Fresh DB字段

`site_ai_packages`：

```text
id
is_active
current_commit_oid NULL
created_at
updated_at
```

约束：

- `id=0 -> current_commit_oid IS NULL`；
- `id!=0 AND is_active -> current_commit_oid IS NOT NULL`；
-新package在首次activation前允许NULL；
-commit OID格式由单一Git repository owner验证，业务模块不复制regex。

`llm_jobs`：

```text
candidate_commit_oid NULL
claim_epoch
...
```

删除`candidate_digest`及所有digest-shaped API/event字段。

### 4.2 Candidate提交

宿主拥有：

- candidate directory；
- job lock；
- private Git index；
- job refs；
- DB job row。

模型只编辑普通目录。提交后：

- DB和job current ref必须最终指向同一commit；
-更新使用`claim_epoch`和旧commit CAS；
-commit已写但DB/ref未更新时只是可回收Git object；
-DB写入成功但ACK unknown时重读job row；
-不通过workspace文件或mtime猜candidate revision。

### 4.3 Validation

```text
candidate_commit_oid
-> git archive/export
-> static package contract
-> disposable worker
-> prepare
-> optional frontend validation
-> trial
-> root ROLLBACK
```

Validation直接读取export目录。没有PackageTree、tree digest、stable capture或第二次整树seal。

### 4.4 Accept与activation

Accept冻结：

```text
job_id
claim_epoch
package_id
candidate_commit_oid
expected_current_commit_oid
expected apex/package facts
frontend registration纯解析自exact candidate commit根的可选strict `frontend.json`
```

`frontend.json`缺失表示不注册；存在时只能包含string `name/static_root`。registration不由`prepare`动态修改，也不增加
`llm_jobs`列。

外部准备：

1. 确认commit存在；
2. 创建immutablerevision ref；
3. 创建commit-addressed runtime export；
4. 纯解析`frontend.json`并创建revision-addressed frontend bytes。

随后root transaction：

1. 锁job/package/apex；
2. 复核claim、candidate commit和expected predecessor；
3. 加载frozen commit并运行`prepare`；
4. 结算periodic和已冻结frontend facts；
5. 设置`site_ai_packages.current_commit_oid=target`；
6. 结算package/apex/job；
7. COMMIT。

`current_commit_oid`是唯一线性化点。外部准备失败不启动prepare；DB失败不改变current revision，只可能留下垃圾ref/cache。

### 4.5 COMMIT unknown

只重读数据库：

- current仍是predecessor且job仍publishing同一commit：旧worker结束后可重试同一commit；
- current是target且package/apex/job事实完成：已提交，禁止重跑prepare；
-其他组合：fail closed。

不再读取accepted ref或runtime pointer分类。

### 4.6 Runtime读取

非零package：

```text
DB current_commit_oid
-> runtime/releases/<package>/<commit>
-> missing时从packages.git重建
-> operation pin commit直到结束
```

Package 0：

```text
application deployment source
-> operation直接加载
```

没有package source digest或current pointer。

### 4.7 Frontend

浏览器文件必须进入candidate Git commit。activation只做确定性复制/placeholder替换，不运行非确定性build。

exact commit/deployment source根可选strict`frontend.json`，恰好包含`name/static_root`；缺失表示不注册。registration由immutable
source纯解析，不存在`ctx.frontend.register/unregister`，也不为它增加`llm_jobs`字段。

revision identity：

- 非零package：`package_id + current_commit_oid + registration`；
- Package 0：主应用deployment revision + registration。

删除：

- aggregate `materialized_digest`；
- request-time PackageTree扫描；
-整树digest复验。

static request按revision打开immutable目录中的单个文件。ETag可由immutable revision+relative path产生，或在首次读取时缓存单文件值；不重扫整树。

### 4.8 Delete

DB transaction删除binding、plan、frontend、job和package row，是唯一删除线性化点。COMMIT后：

-删job refs；
-删无DB/frontend reachability的immutable revision refs；
-删runtime/frontend cache；
-Git object由maintenance grace回收；
-不自动drop或迁移package业务表；
-不撤销Authoring直接SQL。

---

## 5. 最终Authoring模型

### 5.1 直接正式数据库

模型使用与应用等价的数据库连接。`site-ai sql`若保留，只是便利CLI，不是权限broker。

允许模型：

-探索schema和数据；
-创建业务表、index、constraint；
-修改现有行；
-写Artifact关联；
-执行迁移实验；
-使用transaction和普通数据库工具。

平台不建立跨多次调用的authoring transaction，也不自动恢复数据库。

### 5.2 原packfile

SQL返回：

```text
file_id
file path
offset
size
content type/capture context
```

模型直接读取真实文件。packfile可只读挂载保护归档字节，但不做Apex/Artifact授权投影。

### 5.3 Files与Git

模型用普通文件工具写candidate。宿主负责Git提交、ref、validation export和DB workflow CAS。模型无需专用draft MCP。

### 5.4 Network与proxy

模型直接使用普通网络和真实代理配置。只有上游CLI物理限制要求时才保留最小relay；不隐藏route ID、不做opaque capability projection。

### 5.5 阶段协议

```text
Discovery -> {generate|skip}
Authoring/Repair -> {submit|refuse}
```

严格最终JSON即可，不保留workflow MCP。

### 5.6 跨轮评测污染

继续禁止：

-前轮candidate；
-前轮模型输出；
-评测报告、失败分析和站点特异答案；
-实验目录和历史round材料；
-未批准知识候选。

不禁止模型读取正式源码、全部数据库、packfile、proxy、credential、网络和系统工具。

---

## 6. 性能和结构优化

### 6.1 Overview与Readiness

-修复`fingerprint`字段错误；
-package binding count改grouped/conditional aggregate；
-frontier summary一次SQL聚合；
-high-frequency readiness只检查DB revision、bootstrap、URL/state一致性、package0/current commit基本可用性和runtime slot；
-schema/index/constraint/owner/sequence和packfile inventory改为显式deep audit；
-productization gate复用一次采样，不重复schema scan。

### 6.2 HTTP

`DirectHttpClient`已经operation-local，不重做其生命周期。

优化对象：

- archive capture facade；
- Authoring live fetch；
-其他每request新建`httpx.Client`路径。

按direct/proxy/pinned/trust-env分开复用client或transport，request cookie/header不写入共享状态。

### 6.3 Browser

把`DirectBrowserClient`改为operation-local lazy browser：

```text
首次fetch -> 启动Playwright/Chromium
每次fetch -> 新context/page
fetch结束 -> 关闭context
operation结束 -> 关闭browser
```

不再每次fetch启动Chromium。补齐timeout、crash和cleanup测试。

### 6.4 Frontend

删除request-time整树扫描和aggregate tree digest；revision目录不可变，单文件读取只做必要path/open/stat操作。

### 6.5 Disabled learning

已完成：disabled coordinator不构造model/checkpoint/families/fast lane。

剩余：

- disabled时不创建worker learning socketpair；
- child不构造LearningRpcProxy；
-默认page hook不提取不会消费的page features；
-默认discovery不提取不会消费的link features。

### 6.6 Authoring大函数

在旧MCP和source系统删除后，再把Codex turn/session/supervisor拆为：

```text
InvocationSpec
AttemptLauncher
StreamObserver
BudgetState
ContinuationPolicy
TerminalParser
CleanupAttestor
AttemptOutcome
SessionStateMachine
```

不在旧机制仍存在时机械拆helper。

---

## 7. 执行方案

所有source和Authoring大迁移作为**原子cutover epic**。内部可以分阶段开发，但不能把未接线primitive或长期双栈当作完成状态。

### 执行快照（截至 2026-08-27 UTC）

已落地：

- WP-00、WP-01、WP-02；
- EPIC-A 的 fresh schema、Git candidate、全量 consumer、DB-authoritative activation、Package 0 直读和旧系统删除；
- WP-03 的 candidate knowledge proposal、显式 review/promotion 与 crash-safe journal；
- EPIC-B 的 direct production SQL、普通文件/packfile/network 能力和旧 MCP/tool-broker 数据面删除；
- commit-addressed export/cache、GC/recovery、frontend registration/currentness 与 ownership 收口。

已有验证证据：

- Python non-integration：`3337 passed, 483 deselected`；
- fresh PostgreSQL integration：分离空白管理库与 schema-readiness 库后单次 `483 passed, 3337 deselected`，无 skip；
- PostgreSQL owner-role、execution-gate、fresh schema、candidate/activation CAS、COMMIT-unknown 和 delete/recovery 场景实际执行通过；
- Codex CLI `0.148.0` provider version smoke 通过，实际 `site-ai-agent-preflight` 返回 `ready`；
- Codex Linux sandbox canary 真实完成应用数据库完整 DDL/DML、精确 raw packfile range、Unix socket、localhost/private HTTP 与 proxy environment；
- Playwright Chromium、Firefox browser network-isolation integration 均实际执行通过；
- import graph、runtime layout、import boundaries 和 test collection layout 契约测试通过；
- frontend：14 个测试文件、47 个测试通过，production build 通过；
- `compileall`、`pyflakes` 和 `git diff --check` 通过；
- migration/ORM rollout 冻结值分别为 `8fae3de73dbe860b613a169118cbd281a5f436c100df6086d7e6fd62cc7cd5f5` 与 `1bba9cb85abbfa6c54261c6ed1b56aef30746229b9afaf6e528df2902ed7c0e4`；
- Template-tree 六项冻结哈希与基线一致。

尚待最终验收：

- 使用真实模型实际驱动 generate、same-session Repair、best fallback、review/activation 与 accepted execution 的完整 B5 smoke；
- 该外部 smoke 还须确认真实模型轮次间没有历史污染。当前 no-model direct capability、真实 browser/network/proxy、workflow 与 crash-matrix 证据均已取得，但不得冒充模型推理结果。

### WP-00：文档统一

状态：已完成，并在最终验收期间按 as-built 事实持续校准。

操作：

1. 更新最高需求；
2. 更新架构、运行时合同、rollout、持久化和security；
3. 更新Authoring实验计划；
4. 更新operator、README和repository ownership；
5. 重写本文；
6. 将旧执行计划标为historical/superseded；
7. 搜索现行文档冲突。

完成判据：现行规范统一为DB current commit、直接正式DB完整SQL、无PackageTree/accepted ref/runtime pointer。

### WP-01：低风险死代码与假状态

状态：已完成。

1. 删除benchmark-only `learning/feedback/rewards.py`或迁入benchmark；
2. 删除tests-only evidence facade；
3. 收缩replay dependency builder和URL实验helper；
4. 删除无产品consumer的barrel/wrapper；
5. 删除无行为Settings；
6. 删除三个只写不读时间字段；
7. 随 Authoring cutover 同步删除`notes_json`和旧授权链；
8. 更新tests和docs。

验收：non-integration、contract、benchmark、compileall、pyflakes、fresh schema tests。

### WP-02：Overview、Readiness与运行成本

状态：已完成。

1. 修复fingerprint；
2. SQL聚合消除N+1；
3. light readiness/deep audit拆分；
4. archive/live-fetch client复用；
5. operation-local lazy browser；
6. frontend单文件读取；
7. disabled learning socket/feature fast path。

该WP不触碰Template-tree codec。

### EPIC-A：Source与Activation原子cutover

状态：生产代码 cutover 已完成；最终 PostgreSQL 全量验收并入 WP-05。

该 epic 已在当前工作树原子落地；内部 primitive 未作为长期双栈保留。

#### A1 Fresh schema

-增加`site_ai_packages.current_commit_oid`；
- `candidate_digest -> candidate_commit_oid`；
-删除digest/check和旧wire字段；
-更新ORM、migration、schema status和fixtures。

#### A2 Git candidate

-复用`packages.git`；
-job-private index；
-`job_id/claim_epoch` current/best refs；
-commit no-op复用；
-DB/ref CAS和cleanup；
-exact commit export。

#### A3 Consumer全量切换

- generation；
- static validation；
- dynamic validation；
- review diff/files；
- console/API/frontend DTO；
- workflow state/store/runner；
- candidate knowledge identity；
- activation envelope；
- delete/recovery。

#### A4 DB-authoritative activation

-immutable revision refs；
-commit-addressed runtime export；
-DB current commit CAS；
-删除accepted ref和runtime pointer；
-简化COMMIT unknown recovery。

#### A5 Package 0

-直接加载主应用source；
-删除default deployment copy、digest、pointer、lock和verification。

#### A6 删除旧系统

彻底删除：

- `package/tree.py`；
- CandidateStore snapshot链；
- candidate/tree digest；
- repository PackageTree转换；
-accepted publication refs；
-runtime pointer；
-release integrity tree scan；
-旧API/events/tests/docs。

#### A7 故障矩阵

覆盖：

-commit写入但ref/DB未更新；
-ref更新但DB未更新；
-DB candidate commit ACK unknown；
-runtime export创建后activation rollback；
-activation COMMIT ACK unknown；
-job claim epoch变化；
-delete/GC并发；
-current export缺失后的Git重建。

EPIC-A完成判据：生产树中无`PackageTree`、candidate digest、accepted ref或runtime pointer；DB current commit是唯一current truth。

### WP-03：Candidate knowledge review

状态：已完成；proposal journal 是 promotion durability 的唯一 owner。

已在 EPIC-A 之后完成：

1. validation成功后capture本次knowledge delta；
2.绑定job、apex、candidate commit和review epoch；
3.人工review显式promotion；
4.Accept不自动promotion；
5. cleanup未晋升proposal；
6.删除重复snapshot/promote wrapper。

### EPIC-B：Authoring数据面原子cutover

状态：B1-B4 代码 cutover 和 direct live capability 证据已完成；B5 仅剩真实模型端到端证据。

#### B1 Direct production SQL

-直接暴露应用DSN或普通数据库CLI；
-完整SQL，不创建只读/round-local database；
-删除临时database/role/snapshot/restore目标逻辑；
-Prompt明确写入不可自动回滚。

#### B2 Direct data/files/network

-原packfile路径；
-普通candidate文件；
-普通源码/SDK/docs；
-真实network/proxy；
-严格terminal JSON。

#### B3 删除旧数据面

- MCP server/protocol/forwarding；
- AuthoringToolBroker旧路径；
- tool catalog；
- Apex/Artifact projection；
- draft/reference/live-response tools；
- `notes_json`和`site_ai_live_capture_ids`；
-旧visibility/redaction facade；
-旧tests/profiles/docs。

#### B4 最小adapter例外

上游Codex若无法物理直连，只能保留透明relay；不得限制SQL、Apex、proxy或credential，也不得恢复MCP tool semantics。

#### B5 真实模型验收

- generate完整流程；
- same-session Repair；
- best回退；
- direct production SQL读写；
- raw packfile；
- network/proxy；
- review/activation；
- accepted execution；
-跨轮污染为零。

截至 2026-08-27，完整 SQL、raw packfile、network/proxy、Unix socket、workspace、Git/workflow/review/activation 的宿主与 sandbox 路径均已有自动化或真实进程证据；尚未执行的是由真实模型推理把这些步骤串成一次完整业务链路，故本节不标记完成。

EPIC-B完成判据：正式generation不启动Site-AI MCP/tool broker，不使用round-local/read-only DB。

### WP-04：Authoring状态机重写

状态：已完成。旧 MCP 分支已删除，budget、terminal、session/supervision 责任已显式化；最终 cohesion 与 legacy-path 审查未发现第二个 durability owner。保持当前窄责任边界，不以文件行数机械拆分同一 durability owner。

### WP-05：最终ownership和验收

状态：代码与自动化验收已完成。production ownership、legacy 清理、Python、fresh PostgreSQL、Git/DB crash matrix、真实 browser、Codex provider/preflight/direct capability、frontend、静态检查与冻结值均已通过；只剩不属于代码修复的真实模型端到端 B5 smoke 证据。

-删除空目录、compat alias和旧profile；
-更新route inventory、README、repository structure；
-local experiment胜出能力迁入后删除重复实现；
-frontend build/tests；
-Python全量non-integration/contract；
-fresh PostgreSQL integration；
-worker/provider/browser真实smoke；
-Git/DB crash matrix；
-diff-check和legacy symbol search。

---

## 8. 目标目录

```text
src/aichiver/site_ai/
├── authoring/
│   ├── prompts/guides
│   ├── provider/session
│   ├── cli invocation
│   └── clean-room audit
├── package/
│   ├── contract.py
│   ├── layout.py
│   ├── durability.py
│   └── asset/delete primitives
├── source/
│   ├── repository/          # single packages.git
│   ├── refs.py              # job + immutable revision reachability
│   └── exports.py           # commit-addressed cache
├── workflow/
│   ├── state/store
│   ├── generation/review
│   ├── activation
│   └── delete/recovery
└── runtime/
    ├── worker/protocol
    ├── operation graph
    ├── context/settlement
    └── frontend/render
```

不再存在：

```text
package/tree.py
source/candidates snapshot store
source/releases pointer owner
accepted-ref publication owner
authoring/mcp
old authoring tool broker/catalog
```

---

## 9. 最终验收矩阵

### Python与结构

- strict collection；
- non-integration全通过；
- contract全通过；
- compileall、pyflakes、diff-check；
-无legacy import/path/symbol；
-Template-tree codec无本轮行为改动。

### PostgreSQL

- fresh migration/bootstrap/schema status；
- `current_commit_oid`约束；
- `candidate_commit_oid`CAS；
- claim epoch ABA；
- activation current commit COMMIT unknown；
- delete与current revision并发；
- Authoring直接正式DB完整SQL真实可用。

### Git/source

- same-tree commit复用；
- current/best refs；
- claim epoch ref isolation；
- immutable revision reachability；
- export重建；
- GC grace；
- Package 0直接source；
-无PackageTree/digest/pointer/accepted ref。

### Worker/runtime

- process/render/periodic/frontend pin DB current commit；
- old revision in-flight completion；
- activation prepare；
- timeout/partial frame/reap；
- browser lazy lifecycle；
- disabled learning no socket/feature work。

### Authoring

- direct application DSN/full SQL；
- DDL/DML effect可观察且不被伪称rollback；
- raw packfile；
- files/network/proxy；
- zero custom MCP；
- strict terminal JSON；
- generate/skip/Repair/review/activation；
- cross-round pollution zero。

### Frontend

- revision由current commit+registration推导；
-无materialized tree digest；
- no request-time tree scan；
- stale/gone/action语义；
- Origin/CSRF/browser flow。

---

## 10. Definition of Done

本轮大重构只有在同时满足以下条件时完成：

当前状态：代码 cutover 与自动化验收已完成；整轮仍未宣告完成，因为第 19 项中的真实模型端到端证据尚未取得。PostgreSQL、provider transport/no-model preflight、browser、direct SQL/files/network/proxy 与其余必需证据均已通过。

1. Template-tree codec未改变；
2. `package/tree.py`和全部PackageTree功能删除；
3. Package 0直接属于主项目deployment；
4. DB `current_commit_oid`是非零package current source唯一真相；
5. DB `candidate_commit_oid`是workflow candidate revision；
6. 不存在candidate/package tree digest；
7. 不存在moving accepted ref；
8. 不存在runtime current pointer；
9. runtime/frontend export只是commit-addressed cache；
10. Authoring直接使用正式数据库完整SQL；
11. 不存在read-only/round-local/disposable Authoring DB；
12. 不存在自定义Site-AI MCP和旧tool broker；
13. 原packfile、network、proxy和普通files直接可用；
14. Browser和HTTP明显低效路径已经重构；
15. disabled learning不创建无用RPC/feature工作；
16. readiness高频路径不执行deep audit；
17. production没有tests-only facade、假配置、只写不读字段或旧profile；
18. frontend registration只来自exact source根的可选strict`frontend.json`，没有lifecycle mutation或额外job列；
19. 所有必需单元、契约、PostgreSQL、Git、worker、browser、provider和真实模型证据通过；
20. 现行文档只描述这套唯一目标与准确as-built gap。

---

## 11. 本轮记录

- 2026-08-24：完成全仓冗余审计初稿。
- 2026-08-24：用户明确决定彻底删除PackageTree/tree.py全部功能；Package 0直接随主项目Git/deployment；非零package由DB保存current commit OID；Authoring直接获得正式项目数据库完整SQL；不要求dirty tree回退；确认低效机制可直接优化。
- 2026-08-24：据此重写本方案，并同步修改最高需求、架构、runtime contract、rollout、持久化、安全、Authoring、operator和ownership文档；该条是当日 pre-cutover 记录，后续执行状态见下。
- 2026-08-26：WP-01、WP-02、EPIC-A、WP-03 和 EPIC-B 的生产代码迁移落地；旧 PackageTree、candidate digest、accepted ref、runtime pointer、Site-AI MCP/tool broker 与临时 Authoring 数据面被直接删除，没有兼容层或双数据面。
- 2026-08-26：Python non-integration、结构契约、frontend tests/build、compileall、pyflakes、diff-check 与 Template-tree 冻结哈希复验通过。
- 2026-08-27：进入 WP-05 最终验收；真实 PostgreSQL 全量 integration 与真实 provider/browser/live/B5 证据仍在收敛，尚未宣告 Definition of Done。
- 2026-08-27：最终 Python `3337 passed`、fresh PostgreSQL integration `483 passed`（无 skip）、frontend `47 passed`/production build、静态检查、真实 Chromium/Firefox、Codex `0.148.0` provider/preflight 与 direct SQL/packfile/Unix-socket/network/proxy canary 全部通过；Template-tree 与 migration/ORM 冻结值复验一致。仅真实模型 generate/Repair/best-fallback/review/activation/accepted-execution 串联 smoke 尚未执行，因此不虚报整轮 Definition of Done。
