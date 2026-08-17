# 当前明确决策登记

本文只摘要已经确认且仍有效的决定。完整产品约束以 `requirements-and-framework.md` 为准，详细 Site-AI
流程以 `site-ai-package-storage-simplification-plan.md` 为准；实现状态见 `architecture.md` 与
`current-state-and-architecture-debt.md`。

## 2026-08-14 持久化密度决策

已确认的 PG18、ProjectSecond/Capture ID、XXH3-128、Proxy SMALLINT、高频关系无 FK、无通用软删除、
简化 Sweep、SQL nearest replay 和不分区决定，统一登记在
docs/persistence-density-decisions.md；详细原子切换、测试、benchmark 和回滚见
docs/persistence-density-execution-plan.md。epoch 已冻结为 `2026-08-01T00:00:00Z`；Capture 公开 JSON
identity 使用 canonical nonnegative decimal string。Artifact ID 已冻结为 23-bit file ID + 40-bit
offset 的永久 packed locator，并由一次性 initializer 建立 ArtifactFile 0、空 Artifact 0 和
1-byte pack 0；Artifact 无 sequence，只有 GET/POST URL 保留 `CACHE 1024` Identity。fillfactor、
全局 LZ4、BRIN 和固定 autovacuum 参数继续暂缓；实际执行/验收状态以执行记录为准。

## Fresh 项目原则

- 项目尚未投入运行；只建立 fresh schema和新代码，不做 upgrade、backfill、downgrade、兼容读取、
  双写或旧目录迁移。
- 正确性优先于吞吐、兼容性和表面完整度。
- package能力最大，平台主线最小；站点特化抓取、持久化、发现和渲染属于 package。
- 不做页面正文去重；Artifact的 exact-byte复用不属于正文去重。
- URL读写只有`canonical_wire_url`一种身份；不保留Unicode/percent旧表示或等价候选兼容读取。
- 不提供 WARC/WACZ，不添加 GitHub Actions。

## Package 与 Apex

- `site_ai_packages` 是唯一 package注册表，一包一行，可被多个 apex复用。
- package ID稳定，同一 ID原地更新；如果只改变共享 package的一部分 apex，创建新 package并只切换
  这些 apex。
- package状态只有 `updating/active`。modify/reject/accept是人工动作，不是状态。
- apex保存 current/pending/waiting；current默认 `0` 且 NOT NULL。候选接受前不改变 current。
- package `0`属于主项目 Git和默认路由，不进入 Site-AI修改、复用、repair或删除流程。
- 已分配非零 ID永不复用。

## 文件与 Git

- 固定入口只有 `router.py:run` 和 `lifecycle.py:prepare/trial/LIMITS`；三个函数使用固定同步签名。
- 其他文件任意命名和组织；没有 manifest、编号文件、codec绑定、一一对应或追加不修改规则。
- `0/`跟随主项目 Git；所有非零 package共用一个独立 bare Git，每包有独立 accepted ref和线性历史。
- 只有人工 accept commit；modify、reject和生成中间稿不 commit。整个 tree完全相同才省略空 commit，
  lifecycle真实变化也 commit。
- 数据库不保存 Git OID/version；accepted ref是源码真相，runtime是可重建只读 export。

## 生成、验证与审核

- LLM可以决定 none、复用、修改、创建或修复；复用已有 package仍可改任意代码并走完整流程。
- 平台不规定 LLM尝试次数。candidate变化后完整重验。
- validation严格一次 `prepare → trial → cleanup → rollback`；两个 hook共享 transaction/scratch。
- 空 trial合法，不要求联网、调用 router或断言。
- 人工审核期间不持有 transaction或 global execution gate。
- 人工动作只有 modify、reject、accept；accept后正式只运行 prepare，不重跑 trial。
- durable review proof绑定 digest与`reviewed_epoch`；API/UI把job `claim_epoch`作为review epoch回传，三个动作
  都以expected epoch做CAS，`activation_failed` modify也不例外，同digest不能跨审核轮形成ABA。
- prepare必须按可能重入设计；网络、外部服务和 PostgreSQL sequence效果不可 rollback，不提供 exactly-once。

## 数据库、网络与信任模型

- 三个入口都可通过 `ctx.db`读写、建改删任意项目表；不区分公共/当前/其他 package表。
- package没有项目 DSN，不能自行 transaction control或另建项目连接；broker拒绝 session/role/cluster/
  server-file等平台边界外命令。
- fresh PostgreSQL由共同`NOLOGIN` owner持有对象；app/data login继承owner且仅可信宿主`SET ROLE`，
  package child既无凭据也不能通过`ctx.db`切换role。
- 三个入口只通过`ctx.http`、`ctx.browser`或`ctx.archive_capture`联网；package及其子进程处于无egress
  network namespace，普通INET socket无route，raw socket因零capability不可用。
- 实际联网由宿主helper执行；transport可配置`direct`、`pool:auto`或opaque route。`direct`不是package直连，
  runtime child不获得代理坐标或逐调用route选择接口。
- 候选在人工审核前的 validation就能读表并发出获准的helper请求，因此 candidate/package是 trusted code，人工审核不是
  数据隔离或防外传边界。

## Limits 与执行

- validation/runtime各有可由前端修改的全局默认；package `LIMITS`可逐项覆盖。
- 不设置全局硬上限；effective值必须有效、有限且为正，未知 key fail closed。
- invocation必须在 hook返回后关闭 ctx/helper/broker ingress，清空整个进程树和未结算 RPC，然后才可
  rollback或COMMIT。
- scheduler plan的四种network/archive helper在dispatch前由宿主预扣`max_fetches`；`max_seconds`由宿主
  monotonic deadline强制。候选吞掉耗尽异常也不能形成普通成功。
- runtime snapshot只读，scratch独立有界，package不得看见bare Git、candidate、其他 package source或
  宿主凭据。
- production隔离是否可用必须由部署环境和真实测试证明；边界无法建立时fail closed，不降级执行。

## 路由、Cursor 与 DB 故障

- scheduler先取得 global shared execution lease，再选择工作；global exclusive gate冲突属于维护，
  不取项、不推进 cursor。
- waiting或current package非active时取消请求，不延后、不fallback、不运行pending。scheduler取消推进
  cursor但不写attempt/result；同步请求只返回取消。
- DB路由读取、取消结算或COMMIT不确定时不运行、不推进；数据库恢复后重试数据库流程。
- package更新先关新 frame并排空旧 frame；shared package不允许新旧 snapshot混跑。

## 持久化与回放

- 普通 Site-AI fetch、response和返回默认零内容持久化。
- 只有显式 `submit_url`、archive capture、`store_artifact`或`ctx.db` SQL产生 durable effect。
- 不存在统一 record backend、逐 trial历史、逐文件 registry或强制 package provenance。
- 公开 replay只覆盖显式 archive capture，APP/REPLAY origin分离，未命中不回源。

## 删除

- 删除非零 package先建立 durable fence，结算所有 current/pending引用，为current引用选择active replacement，
  排空 frame后原子重绑并删行。
- 删除不自动处理业务表；ref/runtime cleanup可在 DB COMMIT后重试。
- package `0`不能通过 Site-AI lifecycle/API删除或修改。

## 维护规则

新决定先写入最高权威需求，必要时在本文摘要。失效决定直接删除，不在现行正文保留“取代注”。尚未
证明的生产能力必须放入实现债务，不能因存在接口或测试 double就标成已落地。
