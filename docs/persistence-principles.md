# 持久化原则

PostgreSQL 只保存最小身份、关系、调度和当前协调事实，以及 package 明确选择写入的数据。Artifact/object
storage 只保存 package 明确提交的 bytes 或显式 archive capture。一次普通 Site-AI fetch、解析结果和
`router.run` 返回默认只存在于当前 invocation 内存。

## 平台必要事实

- `apex_domains`、`full_domains`：域名身份及 apex current/pending/waiting；
- `get_urls`：显式提交的 GET frontier 身份、评分、抑制和最近 attempt/success 摘要；
- `post_urls`：显式登记或 POST archive capture 所需的 fire-once endpoint 身份；
- `sweep_state`：GET id-watermark 完成水位；
- `sweep_completions`：当前轮次中尚未被水位消费的 URL 完成标记；
- `crawl_plans`：`apex_domain_id + logical entrypoint` 的 schedule/cursor 事实；
- `site_ai_packages`：稳定 package ID、紧凑的 `is_active` 状态和时间；
- `llm_jobs`：当前未完成 workflow/delete 的最小 state、target、latest instruction、digest和 claim fencing；
- `runtime_settings`：有类型的非秘密运行默认/override；
- topic labels/term candidates 和必要的限速/session/proxy/credential 协调事实。

`llm_jobs` 不是审计历史。candidate source、diff、trial内容、LLM transcript和逐次错误不进数据库；job
结算并完成外部清理后删除。

package 表不保存 apex、hostname、manifest、文件、Git OID、version、验证次数、failure reason、审核
history或软删除标记。数据库也不保存逐文件 registry、逐 trial event或统一 record view。

## PostgreSQL 与整数宽度

项目数据库只支持 PostgreSQL，不在 ORM、迁移或运行时维护 SQLite 方言分支。PostgreSQL 原生整数均为
有符号整数；项目不模拟 unsigned，也不为模拟 unsigned 增加非负 `CHECK`。业务上的非负、范围和容量
限制在应用输入与状态转换处校验。

ORM 只使用三个会同时写明符号和位数的别名；主键身份由列上的 `primary_key=True` 独立表达，不进入
类型别名：

| ORM 别名 | PostgreSQL 类型 | 字节/有符号范围 | 当前用途 |
|---|---|---|---|
| `SignedInt16` | `SMALLINT` | 2；-32,768～32,767 | 有界状态/类别 code、HTTP status、0～100 分数/权重、crawl-plan 连续失败数、singleton sweep key |
| `SignedInt32` | `INTEGER` | 4；-2,147,483,648～2,147,483,647 | URL 及其游标/marker/外键；domain、apex、package、plan、job、label、proxy、Content-Type、Artifact-file 身份；apex 计数、sweep round、claim epoch、秒数和限速 cost |
| `SignedInt64` | `BIGINT` | 8；-2^63～2^63-1 | capture、Artifact 身份及外键；Artifact offset 与 packfile written bytes；proxy 长生命累计计数、纳秒 duration、最近 capture 和多态 label subject |

当前 metadata 共 73 个整数列：18 个 16 位、42 个 32 位、13 个 64 位；每个整数外键必须与目标列同宽。
自增列由 PostgreSQL 按存储宽度生成匹配的 `SMALLSERIAL`、`SERIAL` 或 `BIGSERIAL`，singleton、组合主键
和“外键即主键”的一对一表不额外取号。

容量假设是约 `10^9` 个 URL 和 `10^11` 个 capture。正数 URL ID 在 signed int32 的约 21.47 亿上限内，
capture/Artifact 则必须用 signed int64。默认 10 GiB packfile 下，32 位 `artifact_files.id`
已经覆盖远超现实的总容量，但单文件 offset 和累计 written bytes 仍需 64 位；对象 size 以 40 bit
编码在 `content_key` 内，不设独立列。Content-Type codebook
不是只有数百项的 MIME media-type 枚举：请求和响应使用同一套按 `boundary` 参数触发的正文身份规范化。
任意 media type 只有在顶层声明一个合法、非空 source boundary 时才启动扫描；匹配的 delimiter line 和可确认
嵌套 part 的 boundary 会被确定性改写。持久 Content-Type 不保存 source token 或部署固定 token，而是删除
`boundary=value`，在所有普通参数之后追加唯一的内部裸 marker `; boundary`。没有该 marker 就表示捕获时没有
可用的顶层 boundary：正文不扫描、不改写，也不从 payload 猜测嵌套结构；`multipart/*` 仍原样归档而不拒绝。
render 只消费这个 marker：有 marker 才把它替换为部署固定 `boundary=value`，无 marker 时即使 media type 是
`multipart/*` 也不补值。其他 Content-Type 参数和值仍会进入动态 codebook。因此
`content_type_codes.id` 保留 32 位；sweep round 和 claim epoch 按单调使用上限评估后改用 32 位。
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

有界状态和类别在 PostgreSQL 中统一存为 `SMALLINT`，由 ORM adapter 在稳定 wire string 与数字 code 之间转换，不使用
PostgreSQL native enum，也不保存重复字符串。当前 8 列使用该 adapter：apex status、proxy health、crawl-plan
status、LLM operation/state、topic label 和 human-label subject/judgment。code 一旦发布就永不重排或复用。
纯二态状态使用 `BOOLEAN`；`apex_sessions.login_succeeded` 和 `topic_term_candidates.is_approved` 用 nullable
`BOOLEAN` 表示 unknown/pending、true 和 false 三态，避免再为三个值引入字符串或 codebook。

## 显式 archive capture

只有明确调用 durable archive-capture API 才写：

- `get_captures` / `post_captures`；
- `artifacts` / `artifact_files`；
- 对应 URL/domain/content-type 关系。

这些关系在一个 transaction 内结算。POST 请求 bytes 不经过任何中间 row，
`post_captures.request_artifact_id` 直接引用 Artifact；GET/POST 响应 Artifact、Content-Type 以及
`started_at`/`finished_at` 都是 capture 的必填事实。公开 `/render/{unix_seconds}/{original_url:path}`、Timemap/Timegate
和资源 replay 只读取已保存数据；未匹配时本站失败且不回源。平台不为 replay 复制统一 record、locator、
派生 URL-key projection 或 package provenance。

URL 只以 `canonical_wire_url` 写入和读取。平台不保存或查询 Unicode 旧 representation、percent-decoded
候选或 `equivalent_persisted_urls`，也不在读取时聚合多个等价 URL row；fresh canonical identity 是唯一真相。
协议不经 codebook，而以 `is_https BOOLEAN` 表示。GET 身份键是
`(full_domain_id, is_https, path_digest)`，POST 再增加 `request_content_type_code`；`path_digest` 是 canonical path+query
的 32-byte SHA-256，原始 `path` 仍用于回放和命中后的碰撞复核。

Artifact 以单列原生 `UUID content_key` 作为内容身份，16 bytes 按 `[5-byte big-endian size][11-byte
XXH3-128 前缀]` 打包；命中或并发唯一冲突后直接复用，不重新读取 packfile 逐字节复核。size 必须小于
`2^40`，持久 hash 是 88 bit/22 hex 字符。这不是页面正文去重；不增加 `content_signature`、SimHash、
duplicate reward或相似页面唯一索引。本地健康检查只按 packfile 比较 `artifact_files.written_bytes` 与物理文件大小，
不扫描 Artifact byte range、推导 overlap/hole，也不维护 `(file_id, offset)` 索引。

## 普通 runtime 默认零写入

以下行为本身没有内容持久化：

| 行为 | 默认 durable effect |
|---|---|
| `ctx.http` / `ctx.browser` fetch | 无内容写入；仅 helper 限速/资源协调事实 |
| package 自建网络 client/socket | 普通 INET socket 无宿主/公网 route，raw socket因零capability不可用；本身不创建内容事实 |
| `router.run` 返回 | 无 |
| 日志/异常 | 仅有界运行诊断，不可装载响应正文绕过本原则 |

只有 package 主动调用才写：

| 调用 | durable effect |
|---|---|
| `submit_url` | GET frontier identity/discovery；不保存当前 response |
| `store_artifact` | 指定 bytes 和 Artifact metadata；不创建 capture/record |
| archive-capture API | 明确请求的 replayable URL/body/capture/Artifact graph |
| `ctx.db` | package 明确给出的 transaction 内 SQL |

成功不要求创建 URL、capture、Artifact、record 或 provenance。平台不能因为 response太大、审查方便、
历史重提取或统一 UI而强制 Artifact indirection或通用 record backend。

## Transaction 与外部效果

Validation 中 `prepare` 和 `trial` 共用一个 PostgreSQL transaction，结束时始终 rollback。普通 runtime
和正式 prepare只有在返回、边界校验、ingress关闭、进程/RPC清空都成功后才尝试 COMMIT。

Rollback 不能撤销：

- 网络和外部服务请求；
- 通过平台 helper 触发的外部服务/对象存储写入；
- PostgreSQL sequence 的 `nextval/setval` 或 identity取号；
- 已经产生但平台不知道结果的外部 effect。

COMMIT 回包不确定不能记成 rollback；相关 workflow/runtime 返回 indeterminate，停止后续 DB-dependent
流程并在恢复后重读 durable state。重试可能重复已经提交的数据库或外部效果，不提供 exactly-once。

## 易失或可重建状态

- GET sweep 的进程内 queue、in-flight、fast-feedback lane和已提交 marker 通知 buffer；
- 候选发现的 source-target edge、anchor/DOM诊断和概率拒绝；
- 普通网络 response、package返回、render中间结果和 agent transcript；
- candidate workspace；由未完成 job + digest协调，不作为数据库 blob；
- immutable runtime export；由 accepted ref重建；
- proxy选择的短 TTL/LRU 和单次网络协商；
- metadata-only search之外的正文索引。

非零 accepted source 的 durable bare Git不是易失缓存。它与项目数据库必须作为协调备份/恢复单元；
runtime directory不能替代 ref成为源码真相。

## 删除与数据归属

删除 package只结算治理引用、运行 frame、runtime和Git ref，不自动删除、迁移或归档任何业务表/数据。
平台不保存“表属于哪个 package”的元数据，因此也不能安全猜测清理范围。业务数据清理由明确 SQL、
accepted `prepare` 或独立人工操作完成。

## Fresh-schema 规则

项目尚未投入运行，只维护唯一 PostgreSQL 15+ fresh baseline。不维护旧数据
upgrade/downgrade chain，baseline 也不提供反向删除整个 schema 的 `downgrade()`。开发环境需要重建时显式重建库；
不要增加旧表兼容读取、双写、backfill、shadow index、同义注册表或旧目录迁移工具。删除一个持久概念时应同时删除其 model、route、service、
test和现行文档消费者，而不是换个名字保留。

新增 durable state 前必须回答：它是 crash/recovery、路由、调度、人工动作或 replay之后必须读取的
共享事实，还是只帮助当前 worker安排下一步？后者默认保持易失；前者也只保存保证正确性的最小字段。

`sweep_completions` 是这个规则的窄例外：它不是 URL state machine、attempt history或结果表，只含
`url_id INTEGER PRIMARY KEY`。当前 `round_number` 只存在 singleton `sweep_state`；换轮时会先清空 marker，因此每行无需重复
round 或 kind。RUN success 的 URL 摘要与 marker 跟 package authored effects 在同一
transaction提交；普通失败的 URL 摘要与 failed marker、waiting/updating 的 cancelled marker分别在
平台 transaction提交。cursor flush先复核 marker，再在同一transaction推进连续水位并删除已消费
marker。DB/COMMIT结果不确定时不产生内存完成通知，也不推进水位；若 COMMIT 实际已成功，重启从
marker恢复而不重复运行 package。
