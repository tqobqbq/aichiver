# 持久化原则

密度决策已经进入当前 ORM、唯一 fresh baseline、写入和读取路径；完整数据契约见
`docs/persistence-density-decisions.md`，已执行证据、最终验收结果及非发布阻塞的规模/运维验证项见
`docs/persistence-density-execution-plan.md`。

PostgreSQL 只保存最小身份、关系、调度和当前协调事实，以及 package 明确选择写入的数据。Artifact/object
storage 只保存 package 明确提交的 bytes 或显式 archive capture。一次普通 Site-AI fetch、解析结果和
`ProcessUrlResult`、`RenderResult` 和 handler 返回默认只存在于当前 operation 内存。

## 平台必要事实

- `apex_domains`、`full_domains`：域名身份及 apex current/pending/waiting；
- `get_urls`：显式提交的、几乎只读的 GET frontier 身份；
- `get_url_states`：与 GET URL 一对一的评分、抑制和最近 attempt/success 摘要；最新 GET Capture 不存 pointer，由 `(url_id,id)` 推导；
- `post_urls`：显式登记或 POST archive capture 所需的 fire-once endpoint 身份；
- `sweep_state`：GET id-watermark 的完整 round snapshot：cursor、ProjectSecond 起点、fixed tail、threshold round 与 urgency policy version；不保留 per-item completion marker；
- `crawl_plans`：`site_ai_package_id + apex_domain_id-or-NULL + task_name` 的 package-owned schedule 事实；
- `site_ai_packages`：稳定 package ID、紧凑的 `is_active` 状态、非零 package 的 nullable
  `current_commit_oid`，以及可选 frontend registration name/static root；
- `llm_jobs`：当前未完成 workflow/delete 的最小 state、target、latest instruction、`candidate_commit_oid` 和 claim fencing；
- topic labels/term candidates、秒粒度 apex rate-limit window，以及 `apex_blacklist` membership。

`llm_jobs` 不是审计历史。candidate source、diff、trial内容、LLM transcript和逐次错误不进数据库；job
结算并完成外部清理后删除。

package 表除非零 package 的唯一 current revision `current_commit_oid` 外，不保存 apex、hostname、source manifest、文件、Git
tree/blob OID、第二套version、验证次数、failure reason、审核 history或软删除标记。数据库也不保存逐文件 registry、逐 trial
event或统一 record view。

`site_ai_packages.current_commit_oid` 与 `llm_jobs.candidate_commit_oid` 都保存由同一个 bare `packages.git` owner 验证的 commit
OID。Package 0 的 current OID 永远为 `NULL`；尚未首次 activation 的非零 package 可以为 `NULL`，active 非零 package 必须有
OID。数据库不保存 candidate/package tree digest、moving accepted ref 或 runtime pointer；Git tree/blob OID只留在Git内部实现中。

Frontend registration 先从 exact commit/deployment source 根的可选 strict `frontend.json` 纯解析；当前 registration
直接下沉到 `site_ai_packages.frontend_registered_name/frontend_static_root`，release manifest 保存 immutable release facts 与
nullable `superseded_until`。`llm_jobs` 不复制 name/static_root，lifecycle 也没有 frontend mutation overlay。

## PostgreSQL 与整数宽度

项目数据库只支持 PostgreSQL，不在 ORM、迁移或运行时维护 SQLite 方言分支。PostgreSQL 原生整数均为
有符号整数；项目不建立 unsigned 类型模拟层。普通业务计数的范围主要在应用状态转换处校验；属于持久
格式正确性的 ProjectSecond codec、Capture/Artifact 位布局、singleton key 和冻结 code 域
在各自的可靠边界 fail closed。项目不建立通用“主键必须大于 0”契约；Capture、Artifact 和
GetUrlState 热路径不再用数据库 CHECK 重复中央 codec 已保证的 ProjectSecond 非负规则。低频协调表
现有的 ProjectSecond CHECK 可继续保护 raw SQL 写入，这与“ID 不要求为正”是两类不同约束。

ORM 只使用三个会同时写明符号和位数的别名；主键身份由列上的 `primary_key=True` 独立表达，不进入
类型别名：

| ORM 别名 | PostgreSQL 类型 | 字节/有符号范围 | 当前用途 |
|---|---|---|---|
| `SignedInt16` | `SMALLINT` | 2；-32,768～32,767 | Content-Type code、HTTP status、评分/不确定度、error/category code、crawl-plan 连续失败数、singleton key、label source code |
| `SignedInt32` | `INTEGER` | 4；-2,147,483,648～2,147,483,647 | URL 及其游标/外键；domain、apex、package、plan、job、label、Artifact-file 身份；ProjectSecond、claim epoch、秒数和限速 cost |
| `SignedInt64` | `BIGINT` | 8；-2^63～2^63-1 | Capture、packed Artifact 身份及引用列；packfile written bytes；matcher generation |

身份的符号契约按语义而不是按“是不是主键”划分：URL、Domain/Apex、Job、Plan、Label 接受对应
signed 类型完整范围；Site-AI package 也是 signed `INTEGER`，其中
0 是默认 package，只有明确的非默认 workflow 排除 0。Capture 与 Artifact 因冻结位布局必须非负但
允许 0；ArtifactFile/file ID 和 offset 因 locator 语义非负。singleton、epoch、PID、timeout、容量、
interval 与 code 的正值或范围限制仍按各自算法保留，不能据此恢复普通实体的通用正数 validator。

每个整数列都必须按唯一 fresh metadata 逐列审查；保留的每个整数外键必须与目标列同宽。
不在原则文档冻结会随 fresh schema 重构变化的列总数；实时数量由 metadata/catalog drift
检查给出。

普通低速自增列由 PostgreSQL 按存储宽度生成匹配的 `SMALLSERIAL` 或 `SERIAL`，cache 保持 1；当前没有
普通 `BIGSERIAL`。高吞吐 `get_urls.id`、`post_urls.id` 显式使用 Identity `CACHE 1024`。
ArtifactFile 0 由一次性初始化器显式插入，其普通 `SERIAL` 仍自然从 1 生成。singleton、组合主键和
“外键即主键”的一对一表不额外取号。两张 Capture 的非负 `BIGINT` ID 由
ProjectSecond/slot/duration codec 生成，Artifact `BIGINT` ID 由 23/40 packed locator codec 生成；
两者均无 sequence/autoincrement，且均允许 0。

容量假设是约 `10^9` 个 URL 和 `10^11` 个 capture。常规 URL sequence 从 1 生成时在 signed int32
的约 21.47 亿上限内，但正数不是 ID 的通用契约。capture/Artifact 必须用 signed int64。
Artifact ID 以 23-bit file ID + 40-bit offset 定位；packfile soft limit 必须严格小于 `2^40`，
file ID 格式空间为 `0..2^23-1`。该 file 上限只作文档/运维不变量，不增加 DB CHECK 或
常规 allocator 分支。累计 written bytes 仍需 64 位；对象 size 以 40 bit 编码在 `content_key`
内，不设独立列。Content-Type codebook
不是只有数百项的 MIME media-type 枚举：请求和响应使用同一套按 `boundary` 参数触发的正文身份规范化。
任意 media type 只有在顶层声明一个合法、非空 source boundary 时才启动扫描；匹配的 delimiter line 和可确认
嵌套 part 的 boundary 会被确定性改写。持久 Content-Type 不保存 source token 或部署固定 token，而是删除
`boundary=value`，在所有普通参数之后追加唯一的内部裸 marker `; boundary`。没有该 marker 就表示捕获时没有
可用的顶层 boundary：正文不扫描、不改写，也不从 payload 猜测嵌套结构；`multipart/*` 仍原样归档而不拒绝。
render 只消费这个 marker：有 marker 才把它替换为部署固定 `boundary=value`，无 marker 时即使 media type 是
`multipart/*` 也不补值。其他 Content-Type 参数和值仍会进入动态 codebook。因此
`content_type_codes.id` 收缩为 `SMALLINT`，只分配 `1..32767` 且不回收，耗尽时 fail closed；claim epoch 按单调使用上限评估后使用 32 位。Sweep 的 threshold round 使用 32 位，但没有独立 durable round-number 表。
实际行大小仍受 PostgreSQL 对齐、null bitmap、tuple header和索引布局影响，不能只把声明字节数直接相加。
fresh baseline 中的 heap 物理列序按 8-byte→4-byte→2-byte→boolean→varlena 排列，减少对齐填充；主键、
唯一约束和普通索引的 key 顺序独立保持查询语义，不随 heap 列序改变。

`content_type_codes` 是唯一的动态 codebook：只保留 `id` 和 `name`，不保留创建时间，也不建另外的普通
索引。顶层 boundary 是否存在直接编码在规范化 `name` 的末尾裸 marker 中，所以 `multipart/mixed` 与
`multipart/mixed; boundary` 是两个不同身份；数据库没有另一个 flag，也绝不保存任何 boundary token。
`name TEXT COLLATE "C"` 上的唯一约束会必然产生一个唯一索引；它不是为进程内缓存加速，而是在多进程、缓存
未命中和并发插入时保证数据库中 name↔id 一一对应，不能删除。进程缓存是有界 LRU，不是数据库约束的替代品。

正文规范化使用每个请求或响应独立的映射字典。第一个 source token 映射为恰好 64 个安全 ASCII 字符且首字符
非数字的部署 boundary `B`；随后首次出现的不同 token 依次映射为 `1B`、`2B`……，同一 source token 始终
复用已有值。数字前置且 `B` 首字符非数字，使生成值互不为前缀；MIME 70-byte 上限允许索引
`0..999999`，其中 `0` 省略。若 wire 顶层 token 已等于 `B`，正文被视为 render 后的 canonical bytes 并
完全旁路扫描；否则 payload 中原有的完整 `--B` 行会在第二次规范化时变成不可区分的 framing，破坏 POST
replay 身份幂等。该极窄情形中的任何未规范化内层 boundary 因而保持 opaque。递归只在当前 active delimiter
后、以空行结束且可确认的 part header block 中
解析一个合法 Content-Type boundary，并只原位替换该参数值和对应 delimiter line。缺少有效顶层 boundary、
畸形或截断 header、超过 64 KiB 的 part header、超过 128 层的嵌套以及超出映射容量的子树都保持 opaque；
系统保留已收到 bytes，不猜测 payload，也不因正文结构拒绝 capture。活动祖先复用同一 token 时采用最浅层
优先的确定性解释，保留原 MIME 的固有歧义；固定 token 与 payload 的碰撞同样不作为拒绝理由。

有界状态和类别优先使用 `SMALLINT` adapter，在稳定 wire string 与数字 code 之间转换，不使用 PostgreSQL native enum，
也不保存重复字符串。GetUrl processing/fetch error kind 的 DB 越界值读取时映射为 `UNKNOWN`；`UNKNOWN` sentinel 不允许由
官方 writer 持久化。`topic_page_labels.source_code` 使用 human=2、llm=1，使权威优先级与 B-tree DESC 顺序一致。
crawl plan 使用 `enabled BOOLEAN`；`topic_term_candidates.is_approved` 用 nullable `BOOLEAN` 表示 pending/true/false。
code 一旦发布就永不重排或复用。

## 外键按写入频率分层

外键没有每行 heap 存储成本，主要成本是写入时的目标索引 probe 与锁。因此不采用“所有表统一有/无 FK”的规则：

- **Capture-rate / URL hot path**：`get_captures`、`post_captures`、`artifacts`、`get_urls`、`post_urls`、
  `get_url_states` 不为了可由官方 writer/graph verifier证明的关系增加高频 FK。
- **控制面 / 标注速率**：package/apex/full-domain/crawl-plan/job/frontend manifest/topic label 等低频事实保留 FK，
  因为 Authoring/package/raw SQL 都可能绕过官方 writer，数据库约束是覆盖全部合法写入者的唯一统一执行点。
- `apex_blacklist.apex_domain_id` 是低频 membership，直接以 FK 作为主键并 `ON DELETE CASCADE`；不重复保存 hostname。

删 FK 的依据必须是**写入频率 + 可替代的完整性证明**，不是“约束数量”或“省行宽”。

## GET Capture / label writer 锁序

`get_url_states.last_complete_get_capture_id` 已删除；最新完整 GET Capture 由
`MAX(get_captures.id) WHERE url_id=:id` 在 `(url_id,id)` 索引上推导。为了保持陈旧证据拒绝与并发语义，
Capture writer 和 label writer 必须遵守同一个不可反转的锁序：

1. 先 `SELECT get_url_states ... WHERE url_id=:id FOR UPDATE`；
2. 持有该 state 行锁后，Capture writer 才 INSERT `get_captures`；label writer 才读取 `MAX(id)` 并比较 evidence capture id；
3. 不得先锁/写 `get_captures` 再回头锁 state，否则会与另一路径形成反向等待。

2026-08-29 实测 40 轮 writer/label 竞争中，label 在 writer commit 后都读到新的 MAX；stale evidence 被拒绝，
`pg_stat_database.deadlocks` 增量为 **0**。该锁序是持久化协议，不是实现细节。

## 显式 archive capture

只有明确调用 durable archive-capture API 才写：

- `get_captures` / `post_captures`；
- `artifacts` / `artifact_files`；
- 对应 URL/domain/content-type 关系。

这些关系在一个 transaction 内结算。POST 请求 bytes 不经过任何中间 row，
`post_captures.request_artifact_id` 直接引用 Artifact；GET/POST 响应 Artifact 和 Content-Type 是
capture 的必填事实。Capture 不保存 `started_at`/`finished_at`，而从 ID 解码 finished ProjectSecond 与近似 duration。

`store_response` 明确表示“创建一个历史 Capture”；`store_response_if_changed` 表示“只有最新 exact request identity 的规范化
bytes、Content-Type、status 或 final URL 变化时才创建 Capture”。后者在 URL identity 行锁内比较最新完整 graph，返回
`ArchiveStoreResult(capture, created)`；相同内容复用旧 ref 且不生成新的 Capture 时间。Artifact content key 继续负责跨 Capture
byte 去重，两层职责不能混淆。

package 在选择条件 Capture 或版本化存储时，应先把目标站推断为最小源原生模型——稳定 source identity、authored
fields、关系/order、媒体变体、源时间和 availability——再按需要移除 HTTP/HTML transport、观测时间、推荐/session/ranking 和无产品
价值的易变计数，形成 deterministic canonical bytes。archive-backed semantic version 的观测时间已经由 Capture ID 编码，
不应再在语义 JSON 中复制 `observed_at`；DB-only version 可保存本模型需要的 transition time。网络 fetch、URL attempt summary 和
semantic version 是不同概念。条件 Capture 只决定 Capture 是否复用，不能判断或约束 package 的其他表、URL、Artifact、资源文件或外部
状态；正式 runtime 和 validation 不 replay 输入，也不以 whole-package 零写作为 acceptance gate。package 可按其源原生模型做幂等
维护、frontier、availability 或版本状态更新。周期发现通常只保存 current fingerprint/source marker/reference 与 compact watermark，
按最近 source-ordered index 提交新增或可能变化的 identity，并在已知水位停止，而不是每轮重提整个 corpus。
公开 `/render/{unix_seconds}/{original_url:path}`、Timemap/Timegate
和资源 replay 只读取已保存数据；未匹配时本站失败且不回源。平台不为 replay 复制统一 record、locator、
派生 URL-key projection 或 package provenance。

URL 只以 `canonical_wire_url` 写入和读取。平台不保存或查询 Unicode 旧 representation、percent-decoded
候选或 `equivalent_persisted_urls`，也不在读取时聚合多个等价 URL row；fresh canonical identity 是唯一真相。
协议不经 codebook，而以 `is_https BOOLEAN` 表示。GET 身份键是
`(full_domain_id, is_https, path_digest)`，POST 再增加 `request_content_type_code`；`path_digest` 是完整持久
request-target identity UTF-8 bytes 的 XXH3-128，以原生 UUID 保存；原始 `path` 仍用于回放和命中后的碰撞复核。

Artifact 以单列原生 `UUID content_key` 作为内容身份，16 bytes 按 `[5-byte big-endian size][11-byte
XXH3-128 前缀]` 打包；命中或并发唯一冲突后直接复用，不重新读取 packfile 逐字节复核。size 必须小于
`2^40`，持久 hash 是 88 bit/22 hex 字符。这不是页面正文去重；不增加 `content_signature`、SimHash、
duplicate reward或相似页面唯一索引。Artifact 主键是永久物理位置：
`(file_id << 40) | offset`；不再落 `file_id/offset` 分列或维护它们的索引/外键，也不提供就地
relocation/repack。一次性初始化建立 ArtifactFile 0、空 Artifact 0 与以 NUL 开头的 pack 0，
容量允许时后续非空内容从 offset 1 继续追加，否则按普通 rollover 写入下一个文件。本地健康检查验证首字节哨兵、
`artifact_files.written_bytes` 和物理文件边界，但不扫描所有 Artifact byte range 或推导 overlap/hole。

## 普通 runtime 不隐式持久化内容

以下行为本身没有内容持久化：

| 行为 | 默认 durable effect |
|---|---|
| `ctx.http` / `ctx.browser` 直接 fetch | fetch 调用本身无 durable effect |
| package 自建网络 client/socket | 允许直接使用；本身不会自动创建内容事实 |
| handler/process 返回 | 无 |
| 日志/异常 | 仅有界运行诊断，不可装载响应正文绕过本原则 |

默认 `fetch_url_hook` 只观察 selected frontier URL 的 canonical GET；POST、其他 URL、browser、自建 client 和后续解析异常
都不冒充该事实。成功 response 暂存在当前 root transaction，只有随 completed/skipped settlement COMMIT 后才写
attempted/success/status 并清 error。transport exception 先只在 operation 内暂存，root rollback 后通过独立短事务写
attempted/error、清 status并保留历史 success；operation 同时异常时 processing/fetch failure 在同一短事务原子提交，caught
failure 后 deferred 只写 fetch fact。四字段旧 fetch baseline 以 `IS NOT DISTINCT FROM` 做 CAS，竞争写入不能静默覆盖。
response body 仍不会因此自动持久化，这些字段也不是不可伪造 transport audit。

除上述 standard observation 外，只有 package 主动调用以下 API 才写入内容或新的 URL/capture facts：

| 调用 | durable effect |
|---|---|
| `ctx.urls.submit/submit_many` | GET frontier identity/discovery；不保存当前 response |
| `store_artifact` | 指定 bytes 和 Artifact metadata；不创建 capture/record |
| archive-capture API | 明确请求的 replayable URL/body/capture/Artifact graph |
| `ctx.db` | package 明确给出的 transaction 内 SQL |

成功不要求创建 URL、capture、Artifact、record 或 provenance。平台不能因为 response太大、审查方便、
历史重提取或统一 UI而强制 Artifact indirection或通用 record backend。

## Transaction 与外部效果

Validation 中 `prepare` 和 `trial` 共用一个 root transaction，结束时始终 rollback。Process、periodic、frontend action
和正式 prepare 只有在 typed return、operation-specific CAS 与 root COMMIT 明确成功后才算成功；worker result 在已知
process tree 退出并 reap 前仍是 provisional。

Rollback 不能撤销：

- 网络和外部服务请求；
- 通过标准 adapter 或 package 自建 client 触发的外部服务/对象存储写入；
- PostgreSQL sequence 的 `nextval/setval` 或 identity取号；
- 已经产生但平台不知道结果的外部 effect。

COMMIT 回包不确定不能记成 rollback；相关 workflow/runtime 返回 indeterminate，停止后续 DB-dependent
流程并在恢复后重读 durable state。重试可能重复已经提交的数据库或外部效果，不提供 exactly-once。

## 易失或可重建状态

- GET sweep 的进程内 queue、in-flight 和安全完成前缀；fixed tail/threshold/policy snapshot 已持久化；
- 候选发现的source-target edge、anchor/DOM诊断和概率拒绝；
- 普通网络response、package返回、render中间结果和agent transcript；
- candidate workspace；由未完成job、`claim_epoch`和`candidate_commit_oid`协调，不作为数据库blob；
- runtime source export与frontend revision directory；由Git commit重建，不保存current pointer；
- proxy选择的短TTL/LRU和单次网络协商；
- metadata-only search之外的正文索引。

非零package的current source事实是数据库`site_ai_packages.current_commit_oid`。bare Git object store不是易失cache，因为数据库可能引用
其中的commit；数据库与`packages.git`必须协调备份。immutable revision ref只保持object reachable，不表示current状态；runtime
export和frontend directory不能反向提升为source truth。Package 0直接属于主应用deployment，不建立独立source持久层。

## 删除与数据归属

删除package只结算数据库binding、package-owned plan/frontend rows、workflow job和package row；不自动删除、迁移或归档任何业务表/
数据。COMMIT后可以删除失去DB/job/frontend reachability的Git refs和可重建runtime/frontend cache，Git object按maintenance grace回收。
平台不保存“表属于哪个package”的元数据，因此不能安全猜测清理范围。业务数据清理由明确SQL、activated `prepare`或独立人工操作
完成。Authoring LLM直接对正式数据库执行的完整SQL同样不会因Reject、validation rollback或package删除而自动撤销。

## Fresh-schema 规则

项目尚未投入运行，只维护一个以 PostgreSQL 18 为最低版本的 fresh baseline。不维护旧数据
upgrade/downgrade chain，baseline 也不提供反向删除整个 schema 的 `downgrade()`。开发环境需要重建时显式重建库；
不要增加旧表兼容读取、双写、backfill、shadow index、同义注册表或旧目录迁移工具。删除一个持久概念时应同时删除其 model、route、service、
test和现行文档消费者，而不是换个名字保留。

新增 durable state 前必须回答：它是 crash/recovery、路由、调度、人工动作或 replay之后必须读取的
共享事实，还是只帮助当前 worker安排下一步？后者默认保持易失；前者也只保存保证正确性的最小字段。

Sweep 不保留 `sweep_completions` 或 durable `round_number`。singleton 只保存 cursor 与
sweep_started ProjectSecond；queue/in-flight/完成前缀留在单 coordinator 内存。只有已选项全部结算的
连续前缀才能推进 cursor，约每 1,024 次推进或 30 秒批量落盘。重启从持久 cursor 重扫，并用
`last_processing_attempted_at >= sweep_started_at` 跳过本轮已提交 attempt；允许有界重复，不允许 cursor 越过未结算项。
