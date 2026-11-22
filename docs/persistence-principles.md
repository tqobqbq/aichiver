# 持久化原则

本文维护持久化职责、类型、约束与事务边界；位布局、Capture 分配和查询算法见
[密度决策](persistence-density-decisions.md)，日期性证据见[执行摘要](persistence-density-execution-plan.md)。
当前状态与未取得的验证统一见[当前状态](current-state-and-architecture-debt.md)。

[09-24 精简决定](2026-09-24-second-simplification-audit-and-decisions.md)的结构改造已实施：
ORM 为 schema 单一来源，frontend 只保存 current registration 与当前物化文件。
下文保留当前表和约束事实；不能据此把这些未完成要求判为过时。
2026-10-04 用户确认 `apex_blacklist` 保留独立表，不合并到 `apex_domains.status`；此前合并决定已撤回。

PostgreSQL 只保存最小身份、关系、调度和当前协调事实，以及 package 明确选择写入的数据。Artifact/object
storage 只保存 package 明确提交的 bytes 或显式 archive capture。一次普通 Site-AI fetch、解析结果和
`ProcessUrlResult`、`RenderResult` 和其他 package 返回值本身只在调用中传递，不自动形成内容记录。

## 平台必要事实

- `apex_domains`、`full_domains`：域名身份及 apex current/pending/waiting、success/failure/automatic-authoring 计数；
- `get_urls`：显式提交的、几乎只读的 GET frontier 身份；
- `get_url_states`：与 GET URL 一对一的评分、抑制、processing attempt/累计完成数及 fetch attempt/success 摘要；不保留 processing success 时间；最新 GET Capture 不存 pointer，由 `(url_id,id)` 推导；
- `post_urls`：显式登记或 POST archive capture 所需的 fire-once endpoint 身份；
- `capture_requests`：显式人工 Capture 的待执行请求、GET/POST 输入及终态回执；POST 请求体留在该调度行中，HTTP 提交限制为 1 MiB，不改变 SDK 归档合同；
- `sweep_state`：GET id-watermark 的完整 round snapshot：cursor、ProjectSecond 起点、fixed tail、threshold round 与结构化 urgency_policy_state；不保留 per-item completion marker；
- `crawl_plans`：`site_ai_package_id + apex_domain_id-or-NULL + task_name` 的 package-owned schedule 事实；
- `site_ai_packages`：稳定 package ID、未解决的 `runtime_paused` 故障状态、nullable
  `current_commit_oid`，以及可选 frontend registration name/static root；
- `llm_jobs`：单次 LLM 执行的 ID、工作流 ID、阶段及状态；终态不可重新运行。
- `llm_scheduler_state`：事务注册尾部和连续终态完成游标，取消/失败同样属于终态。
- `authoring_workflows`：authoring job 的运行及终态、target、latest instruction、`candidate_commit_oid` 和 review epoch（`claim_epoch`）；Discovery 的跨域等待仅增加 nullable `wait_for_apex_id`，与 `waiting_dependency` 在同一事务提交；
- `site_ai_authoring_policy`：单行 success/failure weight、原生 `INTEGER[] thresholds` 和 GLOBAL_NOTES AUTO/MANUAL 设置；
- `topic_page_labels`：直接以 `url_id` 为主键的当前有效人工或 LLM 标签，无独立 label ID、sequence 或 recent 索引；术语及其曝光时钟在流式 checkpoint 中；
- `runtime_failure_events`：仅保存默认 Package 0 的未知执行失败及诊断关联，不重复保存恒定 package ID；
- `site_accounts`：跨 package 版本共享的数字账号、凭据和完整 Cookie 快照，主键为 `(apex_domain_id, account_id)`；
- `llm_execution_policy`：当前 LLM 配置与场景执行策略；
- `apex_rate_limit_policies`：可替换部署默认窗口的逐 apex 限速策略；
- 秒粒度 `apex_rate_limit_windows` 与 `apex_blacklist` membership。

规范化主域文本只保存在 `apex_domains.apex_hostname`，其余结构化域名引用使用主域 ID。限速策略主键为
`apex_domain_id`，窗口主键为 `(apex_domain_id, duration_seconds)`；`authoring_workflows.apex_bindings` 只保存
`apex_domain_id/from_package_id`，API 关联主域表展示域名。请求 URL 和原始诊断证据不是另一套域名身份表。
主域身份由统一 registry 独立提交，具体业务、归属、计数和策略写入仍留在其业务事务中。

`authoring_workflows` 不保存逐 turn 审计历史。candidate source、diff、trial 内容、LLM transcript 和逐次错误不进数据库。
job 终态清理 candidate workspace 与 job refs，数据库保留最小终态事实；同步 package 删除会清理其关联 job。

package 表除非零 package 的唯一 current revision `current_commit_oid` 外，不保存 apex、hostname、source manifest、文件、Git
tree/blob OID、第二套version、验证次数、failure reason、审核 history或软删除标记。数据库也不保存逐文件 registry、逐 trial
event或统一 record view。

`site_ai_packages.current_commit_oid` 与 `authoring_workflows.candidate_commit_oid` 都保存由同一个 bare `packages.git` owner 验证的 commit
OID。Package 0 首次修复发布前的 current OID 为 `NULL`，之后也使用 Git commit OID；尚未首次 activation 的非零 package 可以为 `NULL`，active 非零 package 必须有
OID。数据库不保存 candidate/package tree digest、moving accepted ref 或 runtime pointer；Git tree/blob OID只留在Git内部实现中。

Frontend registration 先从 exact commit/deployment source 根的可选 `frontend.json` 解析 name/static_root；当前 name
保存在 `site_ai_packages.frontend_registered_name`，与 current source 在激活根事务中提交；static_root 只用于从源码物化文件。
不存在独立 release manifest 或保留期。`authoring_workflows` 不复制 name/static_root，lifecycle 也没有 frontend mutation overlay。

## PostgreSQL 与整数宽度

项目数据库只支持 PostgreSQL，不在 ORM、迁移或运行时维护 SQLite 方言分支。PostgreSQL 原生整数均为
有符号整数；项目不建立 unsigned 类型模拟层。普通业务计数的范围主要在应用状态转换处校验；属于持久
格式正确性的 ProjectSecond codec、Capture/Artifact 位布局、singleton key 和冻结 code 域
在各自的可靠边界 fail closed。项目不建立通用“主键必须大于 0”契约，数据库也不用 CHECK 重复 codec
或 writer 已保证的范围，见[约束边界](#约束边界)。

ORM 只使用三个会同时写明符号和位数的别名；主键身份由列上的 `primary_key=True` 独立表达，不进入
类型别名：

| ORM 别名 | PostgreSQL 类型 | 字节/有符号范围 | 当前用途 |
|---|---|---|---|
| `SignedInt16` | `SMALLINT` | 2；-32,768～32,767 | Content-Type code、HTTP status、评分/不确定度、error/category code、crawl-plan 与 GET URL 连续失败数、apex 自动 authoring 计数、singleton key、label source code、数字账号槽 |
| `SignedInt32` | `INTEGER` | 4；-2,147,483,648～2,147,483,647 | URL 及其引用列；domain、apex、package、plan、job、Artifact-file 身份；ProjectSecond、claim epoch、秒数、限速 cost、apex success/failure 计数、authoring 阈值数组元素 |
| `SignedInt64` | `BIGINT` | 8；-2^63～2^63-1 | Capture、packed Artifact 身份及引用列；runtime failure event 身份；packfile written bytes；sweep cursor/fixed tail 扫描位置 |

身份的符号契约按语义而不是按“是不是主键”划分：URL、Domain/Apex、Job、Plan
与 Content-Type code 接受对应 signed 类型完整范围；Site-AI package 使用 signed `INTEGER` 的非负范围，
0 是默认 package，后续从 1 起递增，只有明确的非默认 workflow 排除 0。Capture 与 Artifact 因冻结位布局必须非负但
允许 0；ArtifactFile/file ID 和 offset 因 locator 语义非负。singleton、epoch、PID、timeout、容量、
interval 与冻结 enum code 的正值或范围限制仍按各自算法保留，不能据此恢复普通实体的通用正数 validator。
标签身份直接继承 URL ID。`account_id` 是脚本选择的 `0..32767` 账号槽，SDK 默认 0，无 sequence，也不另存名称映射。
apex success/failure 是非负精确累计值，单列上限为 `2_147_483_647`；不采用饱和、截断或回绕补偿。

每个整数列都必须按唯一 fresh metadata 逐列审查；保留的每个整数外键必须与目标列同宽。
不在原则文档冻结会随 fresh schema 重构变化的列总数；定义与实际建库行为由 ORM 和隔离数据库测试核对。

每个代理主键 sequence 都是 ORM 列上显式的 `Identity`（`GENERATED BY DEFAULT`），不使用隐式
`SERIAL`/`SMALLSERIAL`。start、minvalue 与 cache 只由该 `Identity` 声明；隔离数据库测试验证实际生成行为，本文不另立逐列清单。所有 sequence 的 start 与 minvalue 均为 0，向上递增：`INTEGER` 约 21.5 亿个，
`SMALLINT` 32,768 个。高吞吐的 `INTEGER` `get_urls.id`、`post_urls.id`
使用 `CACHE 1024`，其余低速或窄 sequence 保持 cache 1。`artifact_files.id` 和 `site_ai_packages.id` 的 0 由初始化占用：
bootstrap 通过各自 sequence 的首次取号创建 file 0 和默认 package 0，之后正常分配 1、2、3……。file ID 是非负
Artifact locator 的组成部分，当前 packfile 取最大 file ID；package 采用非负编号，容量为约 21.5 亿个。

singleton `id=1` 是显式插入的常量键；组合主键和“外键即主键”的一对一表也不取号。
bootstrap 在 0 行已存在时跳过取号；仅在表为空时将 sequence 状态归零后省略 `id` 插入，
以支持 PostgreSQL 取号不随事务回滚时的初始化重试。表非空却缺少 0 行时初始化报错，不倒退已有数据的 sequence。
两张 Capture 的非负 `BIGINT` ID 由 ProjectSecond/slot/duration codec 生成，Artifact `BIGINT` ID 由 23/40
packed locator codec 生成；两者均无 sequence/autoincrement，且均允许 0。

容量假设是约 `10^9` 个 URL 和 `10^11` 个 capture。URL sequence 从 0 起约有 21.5 亿个 ID，
覆盖该假设。capture/Artifact 必须用 signed int64。
Artifact ID 以 23-bit file ID + 40-bit offset 定位；packfile soft limit 必须严格小于 `2^40`，
file ID 格式空间为 `0..2^23-1`。该 file 上限只作文档/运维不变量，不增加 DB CHECK 或
常规 allocator 分支。累计 written bytes 仍需 64 位；对象 size 以 40 bit 编码在 `content_key`
内，不设独立列。Content-Type codebook
不是只有数百项的 MIME media-type 枚举：请求和响应使用同一套按 `boundary` 参数触发的正文身份规范化。
任意 media type 只有在顶层声明一个合法、非空 source boundary 时才启动扫描；匹配的 delimiter line 和可确认
嵌套 part 的 boundary 会被确定性改写。持久 Content-Type 不保存 source token 或代码固定 token，而是删除
`boundary=value`，在所有普通参数之后追加唯一的内部裸 marker `; boundary`。没有该 marker 就表示捕获时没有
可用的顶层 boundary：正文不扫描、不改写，也不从 payload 猜测嵌套结构；`multipart/*` 仍原样归档而不拒绝。
render 只消费这个 marker：有 marker 才把它替换为代码常量 `MULTIPART_BOUNDARY`，无 marker 时即使 media type 是
`multipart/*` 也不补值。其他 Content-Type 参数和值仍会进入动态 codebook。因此
`content_type_codes.id` 使用 `SMALLINT`，从 0 起分配 32,768 个 code 且不回收，耗尽时 fail closed；claim epoch 按单调使用上限评估后使用 32 位。Sweep 的 threshold round 使用 32 位，但没有独立 durable round-number 表。
实际行大小仍受 PostgreSQL 对齐、null bitmap、tuple header和索引布局影响，不能只把声明字节数直接相加。
高基数状态/标签表的 heap 物理列序按 8-byte→4-byte→2-byte→boolean→varlena 排列，减少对齐填充；主键、
唯一约束和普通索引的 key 顺序独立保持查询语义，不随 heap 列序改变。

`content_type_codes` 是专用的动态 Content-Type codebook：只保留 `id` 和 `name`，不保留创建时间，也不建另外的普通
索引。顶层 boundary 是否存在直接编码在规范化 `name` 的末尾裸 marker 中，所以 `multipart/mixed` 与
`multipart/mixed; boundary` 是两个不同身份；数据库没有另一个 flag，也绝不保存任何 boundary token。
`name TEXT COLLATE "C"` 上的唯一约束会必然产生一个唯一索引，并在并发插入时保证数据库中 name↔id 一一对应，
不能删除。2026-10-10 起不设进程缓存，每次在调用方事务内按唯一索引查找或 get-or-create。
URL 和正文 Content-Type 在输入边界规范化，内部 URL 持久化与 codebook 接收已规范化身份，不逐层重新处理。
数据库重建时仍校验持久身份；内部 `; boundary` marker 不再交给原始 HTTP header normalizer。

正文规范化使用每个请求或响应独立的映射字典。第一个 source token 映射为恰好 64 个安全 ASCII 字符且首字符
非数字的固定 boundary `B`（代码常量，不可配置）；随后首次出现的不同 token 依次映射为 `1B`、`2B`……，同一 source token 始终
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
也不保存重复字符串。`SignedInt16Enum` 读到未定义的 code 直接报错（fail closed），不设 `UNKNOWN` 哨兵。
`topic_page_labels.source` 以 coded enum 存为 human=2、llm=1，使权威优先级与 B-tree DESC 顺序一致。
crawl plan 使用 `enabled BOOLEAN`。code 一旦发布就永不重排或复用。

## 约束边界

约束的主要成本是写入 probe、锁、唯一索引和重复校验，而不是每行 heap。只有约束是某项正确性的唯一执行点，
或被代码直接消费（如 `ON CONFLICT`）时才保留，不按“低频表都加约束”堆叠。package 经
`db.execute` 在本次调用的根事务内执行任意 SQL，也可另开连接，LLM 编写的 package 代码与 raw SQL 一样可以绕过官方 writer；由此产生的悬空引用或
越界值是已接受风险，读取方必须 fail closed。

FK 只保留以下关系，每条一个理由：

- `crawl_plans.site_ai_package_id`（`ON DELETE CASCADE`）：同步 package 删除靠级联清理 disabled plan，
  FK 同时关闭插入与删除之间的竞态。
- `crawl_plans.apex_domain_id`：periodic register 不查询 apex 是否存在，FK 是该写入路径唯一的存在性校验；
  没有它，写错的 apex 会注册成功却永不调度。
- `apex_blacklist.apex_domain_id`（兼作主键）：membership 由运维直接写入，FK 是唯一校验；悬空 id 会在加载
  JOIN 时被静默丢弃，使 blacklist fail open。不重复保存 hostname。
- `site_accounts.apex_domain_id`：账号只接受既有主域整数身份，FK 保证写入不会留下无归属的凭据。
- `apex_rate_limit_policies.apex_domain_id`、`apex_rate_limit_windows.apex_domain_id`：策略和已计费窗口使用同一个永久主域身份，
  FK 阻止悬空域名引用；身份先独立提交，配额连接不依赖业务事务尚未提交的行。

上述引用的 apex 从不删除，使用默认 `NO ACTION`。其余引用都不建 FK，包括 Capture-rate / URL hot path
的全部关系，以及 apex current/pending package、full domain→apex、job→apex/package、page label→URL；
writer 只写本事务已确认或已锁定的行，reader fail closed，查询所需索引照常保留。

UNIQUE 各有直接消费者，并保证跨事务身份唯一：

- `uq_apex_domain_host`、`uq_full_domains_apex_subdomain`、`uq_get_urls_identity` 是 URL/域名写入和 authoring
  对应 `ON CONFLICT` 的 arbiter；apex 身份独立登记，full-domain/URL/state 写入仍由调用方事务拥有；
- `uq_post_urls_identity`、`uq_content_type_codes_name` 支持先查、未命中时 `ON CONFLICT DO NOTHING RETURNING`、
  冲突后重读的 get-or-create；POST 命中仍比较原始 path，摘要碰撞直接报错；
- `uq_artifacts_content_key` 是 content-key advisory lock 加锁内复查后的唯一兜底；绕过锁直接写表产生的
  唯一冲突直接报错，不自动恢复；
- `topic_page_labels` 的 `url_id` 主键保证每个 URL 只有一个当前标签；writer 在 state 行锁下先查后插，reader 的
  `one_or_none` 依赖该唯一性，不再另建同列 UNIQUE；
- 部分唯一索引 `uq_site_ai_packages_frontend_name` 是 frontend 名称唯一的唯一保护，activation 不检查其他
  package 是否已占用同名。

同一 apex/package 至多一个未完成 `authoring_workflows`，由创建者先锁 apex/package 行再检查未完成 job，并由部分唯一
索引 `uq_authoring_workflows_apex_workflow`、`uq_authoring_workflows_package_writer` 兜底。Discovery 等待仍占其源 apex 工作流，但 target package 为空，不占目标包 writer；新增依赖边使用
短事务 advisory lock 序列化循环检查与落库，唤醒只移除边。`crawl_plans` 的 package/apex/task 身份由 per-package advisory lock 下的读取与插入串行化，只保留普通
索引 `ix_crawl_plans_site_ai_package_id`。

范围、singleton 与 ProjectSecond 规则由 writer 校验，reader 构造状态对象时 fail closed。
`authoring_workflows` 的 CHECK 保证操作与 target/apex 的形状，并保证等待态仅用于 SELECT、依赖非空且非自身，其他状态依赖为空。
页面标签不保存恒定 confidence 或空 reason codes；真实来源与两标签由写入边界确定。
旧 SQL 挖词表已由流式 checkpoint 替代，外部 checkpoint 的结构与数值校验保留在恢复边界。

删约束的依据必须是**另有执行点或无人依赖 + reader fail closed**，不是“约束数量”或“省行宽”。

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

package 显式调用 SDK `archive` 后，由唯一第一方 CaptureWriter 写入完整归档关系。HTTP API、CLI 与 seed 都先调用
当前 package，不直接构造正文 writer。归档关系包括：

- `get_captures` / `post_captures`；
- `artifacts` / `artifact_files`；
- 对应 URL/domain/content-type 关系。

一次 `archive.store` 在同一数据库 stage 内一致性写入这些关系。普通 live 调用在该 SDK 调用返回前提交，
不等待整次 package 调用结束；后续脚本失败不撤销已提交的 stage。lifecycle、validation 和 admission 保留外层原子事务。
`post_captures.request_artifact_id` 直接引用请求 Artifact；
显式人工 Capture 调度还会在 `capture_requests.body` 中保存待发送请求体。HTTP 提交入口将其 UTF-8 bytes
限制为 1 MiB，超限返回 413，不改变该持久字段。Content-Type 是 Capture 必填事实，失败 Capture 可以没有
响应 Artifact。Capture 不保存 `started_at`/`finished_at`，而从 ID 解码 finished ProjectSecond 与近似 duration。
writer 使用 `FetchedResponse.finished_at/elapsed_ns` 编码 ID：SDK HTTP 测量实际发送至完整 body 读取，browser 测量导航至
页面内容快照完成；限速等待、解析、转换与数据库写入不计入。响应内容转换保留这些获取事实，避免保存延迟改变观测时间。
合成响应默认使用构造时刻和零耗时；第三方网络库的获取时间不会自动测量。

`archive.store(response, *, if_changed=False)` 将已取得的响应交给宿主保存。
保存前可使用 `with_content()` 转换响应的保存表示并保留其获取时间。
默认创建历史 Capture；`if_changed=True` 表示只有最新 exact request identity 的规范化 bytes、Content-Type、status、
final URL 或 url_kind 变化时才创建 Capture，在 URL identity 行锁内比较最新完整 graph。调用始终返回 `ArchiveStoreResult(capture, created)`；
相同内容复用旧 ref 且不生成新的 Capture 时间。默认 archive hook 复用同一条件保存入口。Artifact content key 继续负责跨
Capture byte 去重，两层职责不能混淆。

package 在选择条件 Capture 或版本化存储时，应先把目标站推断为最小源原生模型——稳定 source identity、authored
fields、关系/order、媒体变体、源时间和 availability——再按需要移除 HTTP/HTML transport、观测时间、推荐/session/ranking 和无产品
价值的易变计数，形成 deterministic canonical bytes。archive-backed semantic version 的观测时间已经由 Capture ID 编码，
不应再在语义 JSON 中复制 `observed_at`；DB-only version 可保存本模型需要的 transition time。网络 fetch、URL attempt summary 和
semantic version 是不同概念。条件 Capture 只决定 Capture 是否复用，不能判断或约束 package 的其他表、URL、Artifact、资源文件或外部
状态；正式 runtime 和 validation 不 replay 输入，也不以 whole-package 零写作为 acceptance gate。package 可按其源原生模型做幂等
维护、frontier、availability或版本状态更新。周期发现通常只保存源站原生revision/sequence marker或reference与compact watermark，
直接比较这些结构化原值；不得为方便另算content fingerprint。按最近source-ordered index提交新增或可能变化的identity，并在已知水位
停止，而不是每轮重提整个corpus。
公开 `/render/{unix_seconds}/{original_url:path}` 与资源 replay 只读取已保存数据；未匹配时本站失败且不回源。
底层 GET 历史分页 helper 沿用 Timemap 名称和 keyset 查询合同，但当前没有独立 Timemap/Timegate HTTP 端点。
平台不为 replay 复制统一 record、locator、派生 URL-key projection 或 package provenance。

URL 只以 `canonical_wire_url` 写入和读取。平台不保存或查询 Unicode 旧 representation、percent-decoded
候选或 `equivalent_persisted_urls`，也不在读取时聚合多个等价 URL row；fresh canonical identity 是唯一真相。
协议不经 codebook，而以 `is_https BOOLEAN` 表示。GET 身份键是
`(full_domain_id, is_https, path_digest)`，POST 再增加 `request_content_type_code`；`path_digest` 是完整持久
request-target identity UTF-8 bytes 的 XXH3-128，以原生 UUID 保存；原始 `path` 仍用于回放和命中后的碰撞复核。

Artifact 以单列原生 `UUID content_key` 作为内容身份，16 bytes 按 `[5-byte big-endian size][11-byte
XXH3-128 前缀]` 打包；普通命中或 content-key advisory lock 内复查命中后直接复用，不重新读取 packfile 逐字节复核。
绕过 writer 的唯一冲突直接失败，不做冲突恢复。size 必须小于
`2^40`，持久 hash 是 88 bit/22 hex 字符。这不是页面正文去重；不增加 `content_signature`、SimHash、
duplicate reward或相似页面唯一索引。Artifact 主键是永久物理位置：
`(file_id << 40) | offset`；不再落 `file_id/offset` 分列或维护它们的索引/外键，也不提供就地
relocation/repack。一次性初始化建立 ArtifactFile 0、空 Artifact 0 与以 NUL 开头的 pack 0，
容量允许时后续非空内容从 offset 1 继续追加，否则按普通 rollover 写入下一个文件。离线 productization-gate
的 deep readiness 只比较 `artifact_files.written_bytes` 与物理文件长度，报告缺失、截断和孤儿文件，
不读取首字节，也不扫描所有 Artifact byte range 或推导 overlap/hole。
经 replay、archive.read 或 archive.read_artifact 读取的 Artifact 均校验实际字节的 content_key；
缺失、短读或摘要不符作为存储错误报告，不改变写入去重命中时直接复用的规则。

## 普通 runtime 不隐式持久化内容

以下行为本身没有内容持久化：

| 行为 | 默认内容写入 |
|---|---|
| SDK `http` / `browser` 直接 fetch | 不创建 Capture/Artifact；HTTP quota 另用独立短事务预约 |
| package 自建网络 client/socket | 允许直接使用；本身不会自动创建内容事实 |
| package 函数返回 | 返回值本身不自动创建内容记录 |
| 抓取日志/异常 | 仅有界运行诊断，不可装载站点响应正文绕过本原则 |

LLM 页面标注审计是显式保存的训练证据：记录送给模型的文本与固定前缀、原始输出、归一化及弃用原因和 Capture 身份，
不替代站点 Capture/Artifact。有效当前标签与完整审计分开，模型失败、abstain/unknown 或过期证据不能伪造训练负例。

默认 `fetch_url_hook` 只观察 selected frontier URL 的 canonical GET；POST、其他 URL、browser、自建 client 和后续解析异常
都不冒充该事实。成功 observation 通过 `urls.stage_fetch_observation` 保存 attempted/success/status 并清 error；
普通 live 调用在这个 SDK stage 返回前提交，随后解析或其他 stage 失败不会撤销它。只有已确认 COMMIT 才推进宿主的成功 baseline。

2026-10-04 用户确认 transport failure 必须独立保存，并以 selection 冻结的四字段 baseline 做 CAS：
写 attempted/error、清 status、保留历史 success；package 同时异常时，与 processing failure 在独立短事务原子提交。
完整合同及 caught/deferred、stale baseline 边界见[密度决策第 11.3 节](persistence-density-decisions.md#113-processingfetch-error-kind)。
Cell 通过完成的结果或异常响应传回已确认失败，宿主执行上述 CAS。确认的 transport observation 与持久失败 Capture 是
不同事实；IPC 中断本身既不能证明 fetch failure，也不能证明事务回滚。不确定结果按各调用方的结算规则处理。
response body 不因 observation 自动持久化，这些字段也不是 transport audit proof。

除上述 standard observation 外，只有 package 主动调用以下 API 才写入内容或新的 URL/capture facts：

| 调用 | durable effect |
|---|---|
| `urls.submit/submit_many` | GET frontier identity/discovery；不保存当前 response |
| `archive.store_artifact` | 指定 bytes 和 Artifact metadata；不创建 capture/record |
| `archive.store`、默认 archive hook | package 明确请求的 replayable URL/body/capture/Artifact graph |
| `db.execute/scalar/scalars` | package 明确给出的 transaction 内 SQL |

成功不要求创建 URL、capture、Artifact、record 或 provenance。平台不能因为 response太大、审查方便、
历史重提取或统一 UI而强制 Artifact indirection或通用 record backend。

## Transaction 与外部效果

普通 live 调用采用短 SDK stages：数据库型 SDK 调用在返回前提交；`db.transaction()` 只将显式 SQL 合并为一个
业务 stage，禁止其中调用 HTTP、archive 或其他非 db SDK。函数返回后，宿主仍须完成结果后处理、未关闭业务事务检查与
剩余事务结算。异常只回滚尚未完成的事务，不撤销此前已提交的 stages。render/frontend-read 的只读含义是入口合同，
不是 rollback-only 执行；Cell 在返回后继续驻留，进程退出不作为提交凭证。

package stages 提交后，调用方用另一笔事务更新 processing、schedule 和自动 authoring 等主流程事实。阶段之间允许崩溃，
因此 package 数据可能已经存在而主流程尚未结算，系统接受至少一次执行；package 应采用站点原生 identity、唯一约束和幂等写法。

validation 的 prepare/trial 在一次性 Cell 的同一外层事务执行，最终始终 rollback。activation 对 exact reviewed commit
运行 prepare；脚本返回、取消与未关闭事务检查通过后，宿主 `before_commit(Session)` 回调执行 exact job/epoch/package/commit/
baseline CAS。prepare SQL、periodic facts、current source、package/apex/job 与 frontend registration 一起 COMMIT；该回调不进入 IPC。

Rollback 不能撤销：

- 先前已经提交的 SDK 或业务 stages；
- 主域 registry 独立提交的中性 `apex_domains` 身份；它只建立默认 Package 0 归属，不准入 URL、不触发 authoring，后续绑定仍由 activation 提交；
- 网络和外部服务请求，以及独立短事务中已预约的 HTTP quota；
- 文件、持久 `current.resources()`、subprocess 与通过标准 adapter 或自建 client 触发的外部服务/对象存储写入；
- package 或 Authoring LLM 通过额外连接独立提交的数据库效果；
- PostgreSQL sequence 的 `nextval/setval` 或 identity取号；
- 已经产生但平台不知道结果的外部 effect。

COMMIT 回包不确定不能记成 rollback；脚本已返回、Cell 空闲或 PID 退出也不能证明业务结算成功。
未知结果按调用路径处理，不存在通用 Runtime readback 或恢复阻塞协议。Authoring publication 使用 exact job 的锁内读回
判定已发布、仍待发布或结果未知；frontier 结算不确定时释放 selection，由下一轮扫描已有 processing facts 决定是否再跑。
显式 Capture 仅在最终回执事务提交成功后保存 `state=failed` 与 `result.status=settlement_failed`；重启恢复的 running 请求
转为 indeterminate，failed/indeterminate 请求都不自动重发。frontend action 返回 `action_outcome_indeterminate`，不自动重放。
系统不提供 exactly-once。

## 流式学习状态

页面模型 checkpoint 保存标准化统计、在线回归参数、滚动分位和冻结前等待更新的特征向量。标注采样器保存 warm-up 计数，词表保存聚合与人工决定。`topic_page_labels` 每 URL 一条当前有效标签。学习样本正文随队列处理释放；常规模型更新直接消费本次证据。

`get_url_states.learning_capture_id` 标记与当前 GET Capture 对应的可审核页面证据。派发自动标注与写回标签需要核对 Capture 仍为最新。

## 易失或可重建状态

- 首抓与复抓队列、in-flight 集合和安全完成前缀；复抓的 fixed tail、threshold、策略与 cursor 已持久化；
- 驻留 Cell、模块单例、HTTP 连接与 lazy browser；它们不保存可替代数据库 current 的事实；
- 候选发现的source-target edge、anchor/DOM诊断和概率拒绝；
- 普通网络response、package返回、render中间结果和agent transcript；
- candidate workspace；由未完成job、`claim_epoch`和`candidate_commit_oid`协调，不作为数据库blob；
- runtime source export与frontend revision directory；由Git commit重建，不保存current pointer；
- 显式 proxy 对应的 Cell 客户端、每次调用的 cookie 状态和网络协商；
- metadata-only search之外的正文索引。

非零package的current source事实是数据库`site_ai_packages.current_commit_oid`。bare Git object store不是易失cache，因为数据库可能引用
其中的commit；数据库与`packages.git`必须协调备份。immutable revision ref只保持object reachable，不表示current状态；runtime
export和frontend directory不能反向提升为source truth。Package 0 首次修复发布前属于主应用 deployment，修复发布后共用 Git source 持久层。

## 删除与数据归属

同步 package 删除先进入 `runtime.drain(package_id)`，完成已接受 FIFO 并关闭旧 Cell，再检查非 Package 0、无 current/pending
apex 引用、无 enabled plan、无 unfinished job。短事务删除 package 及关联 job/plan/frontend 事实；COMMIT 后清理无可达引用的
Git refs、可重建 runtime/frontend cache 和 package resources。文件清理失败只留下垃圾，不恢复已提交的删除，也不建立删除任务状态机。

平台不保存“业务表属于哪个 package”的元数据，不自动删除、迁移或归档 package 自建业务数据。业务清理由明确 SQL、
activated prepare 或独立人工操作完成。Authoring LLM 在正式数据库独立提交的 SQL 不因 reject、validation 或 package 删除撤销。

## Fresh-schema 规则

项目尚未投入运行，只维护一个以 PostgreSQL 18 为最低版本的 fresh baseline。
ORM metadata 是结构唯一来源；迁移与隔离测试通过 `db/schema.py:create_schema` 建表，
额外 SQL 只负责 PostgreSQL 版本门和 ProjectSecond 函数。平台数据库由当前代码创建，修改 schema 后重建，
创建后不随意修改平台定义。readiness 只核对 Alembic revision，不保留生产侧 schema 漂移巡检或自动修复。
生成的脚本及工具不得删除、重命名或修改主项目表的结构、列、约束、索引及所属序列；受保护名称由 ORM metadata
和迁移表名称自动注入现有 prompt，package 可以管理自建业务表。不增加 SQL 拦截。不维护旧数据
upgrade/downgrade chain，baseline 也不提供反向删除整个 schema 的 `downgrade()`。开发环境需要重建时显式重建库；
不要增加旧表兼容读取、双写、backfill、shadow index、同义注册表或旧目录迁移工具。删除一个持久概念时应同时删除其 model、route、service、
test和现行文档消费者，而不是换个名字保留。

新增 durable state 前必须回答：它是 crash/recovery、路由、调度、人工动作或 replay之后必须读取的
共享事实，还是只帮助本次调用安排下一步？后者默认保持易失；前者也只保存保证正确性的最小字段。

Sweep 的 signed ID 水位、固定 tail、完成前缀与重启语义统一见[密度决策第 8 节](persistence-density-decisions.md#8-sweep)。
