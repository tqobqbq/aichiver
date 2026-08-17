# 当前状态与架构债务

本文回答“当前 dirty working tree 已实现什么，还必须证明或清理什么”。基线包括 staged、unstaged和
untracked文件，不只看 `HEAD`。产品目标以 `requirements-and-framework.md` 和
`site-ai-package-storage-simplification-plan.md` 为准。

## 已建立的 fresh 核心

### Schema 与模型

- PostgreSQL 18 是唯一受支持的数据库基线；migration、bootstrap和schema readiness拒绝更低版本。
- `migrations/versions/0001_fresh_schema.py` 是唯一 baseline/head；不存在旧 revision upgrade链，Capture表
  保持不分区，也没有分库分表或global-index兼容层。
- 持久时间点已统一为32位ProjectSecond INTEGER；数据库不保存平台`TIMESTAMPTZ`时间列。Capture非负BIGINT
  主键使用`[0 sign][31-bit finished ProjectSecond][8-bit slot=0][24-bit 10ms duration]`，冲突只递增
  duration tick，不使用BIGSERIAL/sequence。
- GET/POST URL的`path_digest`已统一为完整XXH3-128 UUID，命中后复核原始`path`；proxy身份与Capture
  引用使用SMALLINT。
- GET frontier已拆为冷身份`get_urls`和一对一热状态`get_url_states`；scheduler显式join，attempt/scoring
  更新不再重写包含完整path的身份tuple；`last_error_kind`以nullable SMALLINT codebook
  保存，API仍输出稳定字符串。
- Artifact ID以`(file_id << 40) | offset`打包23/40位永久locator，无Identity/sequence与
  `artifacts.file_id/offset`分列。一次性initializer创建ArtifactFile 0、空Artifact 0与以NUL开头的
  1-byte pack 0；仅在剩余soft-limit容量足够时file 0才从offset 1继续普通追加，否则按普通规则
  rollover到file 1/offset 0。未来relocation/repack需重新设计。
- `get_urls.id`、`post_urls.id`使用PostgreSQL Identity `CACHE 1024`，其他低速/较窄
  sequence保持`CACHE 1`；Artifact/Capture ID不使用sequence。
- GET/POST Capture、Artifact → ArtifactFile、`get_urls.full_domain_id`、`get_url_states.url_id`、
  `post_urls.full_domain_id/request_content_type_code`关系刻意移除外键；正式writer和replay graph verifier
  检查URL/domain、Artifact packed locator/file range、Content-Type、proxy和Capture ID并fail closed。
- 平台通用`is_deleted`、默认软删除过滤和revive语义已退出metadata与运行代码。
- GET sweep只持久`sweep_state.cursor + sweep_started_at`；completion marker、durable round number、queue、
  in-flight和round tail不持久化。cursor按安全完成前缀低频刷盘，重启按本轮attempt时间过滤。
- ordinary nearest replay已改为复合索引上的左右两个`LIMIT 1` probe，候选/graph阶段单SQL往返且最多两行；
  不再为nearest物化完整URL历史，也不承诺同秒最小Capture ID。
- 公开JSON中的Capture/Artifact identity为canonical nonnegative decimal string（`"0"`合法，`"00"`非法）；
  数据库/Python内部仍用整数，
  前端不经`Number`/`parseInt`转换超过`2^53-1`的ID。
- `site_ai_packages` 只保留 ID、`updating/active`状态和时间；bootstrap seed active package `0`。
- apex current默认 `0`、NOT NULL，并有 pending/waiting；current/pending都有 RESTRICT FK和索引。
- crawl plan身份改为 apex+logical entrypoint。
- unfinished `llm_jobs` 使用 fresh operation/state、claim owner/expiry和单调 claim epoch。
- 逐文件 registry、逐 trial event和统一 record-view表已退出 fresh metadata。

### Package source 与 workflow

- package tree/digest、非零共享 bare Git、每包 accepted CAS ref、线性历史和无空 commit已实现。
- immutable release具备 complete marker、只读 export、原子 pointer和fsync恢复构件。
- candidate按 job+digest隔离并可sealed；审核读取的diff/files来自固定 candidate。
- durable reviewed proof以`reviewed_epoch`绑定产生它的job `claim_epoch`；API/UI回传epoch，modify/reject/accept
  使用state+digest+epoch CAS，activation_failed modify使用state+epoch CAS，阻止同digest跨审核轮ABA。
- current/pending/waiting workflow、none/create/reuse/change/repair、claim fencing、modify/reject/accept CAS和
  cancel epoch fencing已有独立实现。
- delete workflow已有target fence、冲突结算、replacement和drain/finalize saga构件，HTTP入口已接入；
  runner、reconciler和delete coordinator已经由production runtime统一组合。

### Lifecycle、路由与零持久化

- 静态 package检查不import candidate，固定同步签名并解析validation/runtime LIMITS。
- validation编排严格一次prepare→trial，共用transaction/scratch并始终rollback；没有 code-supplied entry URL 时空 trial 合法，
  有入口时冻结验证要求至少一次真实 helper 请求，解析/持久化语义仍由候选断言和人工审核负责。
- 正式接受编排只执行prepare，cleanup发生在activation CAS/COMMIT之前，并区分COMMIT不确定。
- 路由gate已有RUN/CANCELLED/MAINTENANCE/INDETERMINATE、global-before-selection、current双读、package
  shared lease和cursor settlement语义。
- `ProductionSiteAiRuntime` 已组合execution、validation、activation、workflow/reconciler、delete、frontier、
  plan、archive和console边界；ProjectSession/fence在COMMIT前复核并把lease持有到settlement。
- production broker每invocation新建一条spawned-process-owned physical PostgreSQL connection，结算后关闭并
  验证backend消失，不把data connection归还连接池。
- 普通router fetch与返回默认不写内容；`archive_capture.py`提供显式archive graph写入。
- fresh Site-AI API和前端工作区已提供package/job、current/pending/waiting、candidate diff/files和review动作。

这些结论表示代码和聚焦测试存在，不等于真实PostgreSQL、目标Linux主机和多进程crash条件已经完成验证。

## 必须完成或证明的工作

### Production execution boundary

`invocation_supervisor.py`、`invocation_child.py` 和 `db_broker.py` 已实现 Linux/cgroup/bubblewrap/RPC边界，
child hello也会验证关键隔离事实；但交付前仍必须用目标环境端到端证明：

- delegated cgroup v2 memory/PID、`cgroup.kill`和`populated=0`；
- 独立UID/GID、mount/PID namespace、只读snapshot、quota scratch和干净environment/fd；
- child没有项目DSN，无法绕过broker；
- broker语句边界、有界流/backpressure、late RPC fencing和每invocation独占session；
- rollback/COMMIT之后physical connection总是关闭且对应backend确实消失；
- result/log/RPC/scratch/browser/helper全部使用冻结的effective limits；
- package打印、double-fork、timeout、OOM和helper hang均不会留下进程/RPC或提前commit。

在这些条件没有被目标主机证明前，readiness必须fail closed；不能使用host-process或普通process-group
fallback并把它称为等价隔离。

### 生产组合与跨进程验证

生产runtime已经统一组合API、GET frontier、crawl plan、render、workflow runner、reconciler、delete coordinator
和orphan cleanup所需边界。剩余工作是证明组合在真实部署形态下没有旁路，而不是再建立一套平行接线：

- 用真实PostgreSQL和多worker验证所有直接执行入口都经过同一routing gate，global/package shared lease持续到
  invocation cleanup和transaction settlement；
- 故障注入验证scheduler始终区分maintenance（不取项/不推进）、waiting/updating cancellation（推进cursor但
  不计attempt）和DB/COMMIT indeterminate（不推进）；
- 对startup overlay、poisoned quarantine、workflow/reconciler/delete长期循环和进程重启进行集成验证；
- 最终扫描确认运行路径只加载immutable release，没有直接从可写 `scripts/site_packages/<id>`执行的旁路。

### Crash recovery 与 PostgreSQL integration test

需要在commit、accepted ref CAS、export、complete marker、pointer swap、正式prepare、DB COMMIT、job cleanup
和delete每个边界注入crash。可接受终态只有旧current+可恢复updating，或新current+active完整snapshot。

`tests/integration/test_site_ai_process_broker_postgres.py` 已覆盖prepare/trial DDL/DML互见与rollback、package
write和control CAS同事务commit、stale CAS rollback、COMMIT ack loss、partial frame、worker crash及backend
absence。它需要显式设置 `WEBARCHIVER_TEST_POSTGRES_URL`；未配置导致的skip不是证据，而且test-only
no-cgroup controller不能证明真实cgroup/bubblewrap。交付仍须在真实PostgreSQL和目标Linux executor上运行。

fresh persistence cutover另有真实PostgreSQL 18测试覆盖ProjectSecond codec、Capture并发主键冲突、无FK
悬空graph和nearest索引probe；100k-row PG18 CI benchmark已经记录heap/index/WAL/HOT、digest、sequence、
TOAST合成样本和nearest的相对结果。它仍不是production-like容量证明；交付尚需10M/超`shared_buffers`、
真实TOAST分布、长时间autovacuum、freeze/REINDEX与恢复证据。不能把理论TB估算或CI快档写成容量保证。

### 历史语义防回归扫描

旧 governance、record、trial、materialization、promotion、loader、worker和API实现已经不属于fresh主线，
不再把“可能仍存在一套旧模块”列为已知架构事实。交付前仍须以源码、mounted route、前端和测试的负向
扫描证明没有恢复下列语义；命中历史文档或明确的negative assertion不等于运行时依赖：

- package多状态或固定trial成功次数；
- manifest/编号crawler/codec配对；
- 候选隔离数据库schema/独立受限角色/候选record promotion；
- child-owned DB connection/commit；
- 自动source capture、统一record或强制package provenance；
- 旧generated-script/script-trial/review-dashboard HTTP面。
- PG15/旧主版本兼容、平台`TIMESTAMPTZ`列、SHA-256 URL path、BIGSERIAL Capture、通用软删除、
  sweep completion marker/durable round、ordinary nearest全量历史扫描或Capture分区。

纯template-tree/codec算法和benchmark可以保留，但必须明确是可选库/历史测量，不是package契约。

### 最终验证

- Python collect-only和全量unit/integration测试；
- fresh PostgreSQL bootstrap/schema drift；
- frontend test/build/audit；
- Git/release crash injection和routing cursor故障矩阵；
- `git diff --check`；
- 对现行源码/文档执行legacy术语和旧mounted route扫描。

任何一项未完成都应诚实报告，不以文档措辞将其升级为production-ready能力。
