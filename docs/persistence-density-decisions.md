# 持久化密度与查询路径：当前决策

状态：本文是无旧数据兼容负担的当前唯一目标契约。fresh baseline、ORM、写入、Sweep、Replay、
Artifact packed locator、零号哨兵与高频外键/冗余 CHECK 收缩均已实施并通过功能发布门。
实际验收证据和仍待规模验证项以执行记录为准。

记录日期：2026-08-15。

执行记录、最终 gate 证据和尚待规模验证项见
[persistence-density-execution-plan.md](persistence-density-execution-plan.md)。

## 1. 部署边界与 PostgreSQL 18

项目基线要求 PostgreSQL 18 或更高版本；migration 和 readiness/schema inspection 都会在
`server_version_num < 180000` 时 fail closed。当前本机环境为：

| 项目 | 实时结果 |
|---|---|
| 主集群 | PostgreSQL 18.6，`18/main`，端口 5432，online，checksums on |
| 旧集群 | PostgreSQL 16，`16/main`，端口 5433，down；仍保留作人工回退材料 |
| PostgreSQL 18 core global index | 不存在；本项目也不依赖该能力 |
| Capture 物理表 | 普通未分区表，不是 partitioned table |
| 本机 live `webarchiver` | `0001_fresh_schema`；fresh reset/bootstrap 与实时 drift/catalog 核对已通过 |

旧 `0099_final_schema` 没有被 upgrade、stamp 或伪装成 `0001`；它只保留在已校验备份与隔离 restore
drill 中。live 数据库现在直接使用新 baseline 的 BIGINT Capture identity、ProjectSecond、无通用软删除
和 hot/cold URL schema，当前代码仍不接受旧库作为兼容输入。

### 1.1 备份

fresh-baseline 切换前新增了一个 PG18 custom-format 备份：

- `/var/backups/postgresql/webarchiver-pre-fresh-baseline-2026-08-14.dump`
  - SHA-256：`bc5ee96683465a50ae4689b6d35406126400f07597c43158461a51b0ba406287`
  - `pg_restore --list` 可读；archive 来源和工具版本均为 PostgreSQL 18.6；隔离 restore drill 已恢复
    26 张旧表、10 行与 `0099_final_schema`，逐表读取后清理临时库。

packed Artifact live reset 前另生成完整数据库备份（包含私有 control schema）：

- `/var/backups/postgresql/webarchiver-pre-packed-artifact-reset-2026-08-15.dump`
  - SHA-256：`1d479748838138e81203343adad2e2c7225ca14f3a948a6b3bab1012c40f60f5`
  - `pg_restore --list` 与隔离 restore drill 通过；恢复出的 23 张 public 表、control latch、旧 Artifact
    五列/sequence 和行数均核对后删除临时库。
- 旧 131-byte orphan file 1 可恢复地保存在
  `/var/backups/postgresql/webarchiver-packfiles-pre-packed-reset-2026-08-15/`，SHA-256 为
  `36497946efaec1999ab040509875916b6887e663954e0f1b9206d2f384f04a80`。

PG16 → PG18 系统升级前的主 SQL 备份仍保留：

- `/var/backups/postgresql/pre-pg18-final-2026-08-14.sql`
  - SHA-256：`a5ebe50c76d014b5aa8c2533823b9ef30de31592b2a7a0ac35346df987fc9b20`
- `/var/backups/postgresql/pre-pg18-2026-08-14.sql`
- `/var/backups/postgresql/pg16-config-2026-08-14.tar.gz`

本轮不删除 PG16 集群或备份，也没有对 live WebArchiver 数据库执行 restore 或集群切换。经用户明确
授权的 destructive 操作只有 fresh reset/bootstrap；已完成的 restore drill 仅作用于隔离临时库。

## 2. 最终选择总表

| 项目 | 当前契约 |
|---|---|
| 数据库职责 | 只保存身份、关系、调度、协调和显式 package 选择的最小事实；正文进 Artifact packfile |
| 容量规划 | 约 `10^9` URL、`10^11` Capture 的上界假设；不是已验证部署规模 |
| 时间点 | 统一 32-bit `ProjectSecond`，epoch 固定为 `2026-08-01T00:00:00Z` |
| Capture ID | 非负 `BIGINT`，`[31-bit finish][8-bit slot][24-bit duration]`，无 sequence，`0` 合法 |
| URL digest | 完整 XXH3-128，原生 UUID 容器，命中后复核原始 `path` |
| URL 文本 | `original_url` 已删除；由 domain、scheme 和 `path` 无损重建 |
| 删除 | 通用软删除列、过滤和 revive 路径已删除；不建删除侧表 |
| Proxy | `proxy_endpoints.id` 及 Capture/session 引用为 `SMALLINT` |
| 高频 FK | Capture FK、Artifact → ArtifactFile FK 以及指定的 URL/state FK 不落库；完整性由 writer/verifier 保证 |
| Sweep | 单 coordinator、ID 水位；只持久 `cursor + sweep_started_at` |
| Replay | nearest 为左右边界 probe；Timemap 为独立 ID keyset page |
| 分区 | Capture 不分区，也不分库分表 |
| URL 热冷 | `get_urls` 身份表 + `get_url_states` 1:1 状态表，已采用 |
| Artifact ID | `(file_id << 40) | offset`；23-bit file ID + 40-bit offset，位置永久不变 |
| 零号哨兵 | 一次性创建 ArtifactFile 0、空 Artifact 0 和 1-byte pack 0；容量允许时 file 0 从 offset 1 继续普通使用 |
| 通用 ID | 不要求大于 0；sequence 可自然从 1 生成，但这不是数据契约 |
| Sequence | `get_urls/post_urls` 为 Identity `CACHE 1024`；Artifact 无 sequence，低速 sequence 为 1 |
| 物理参数 | 不分区，不固定 fillfactor，不全局启用 LZ4，不加默认 BRIN |

### 2.1 ID 符号与零值契约

PostgreSQL 的 `SMALLINT`、`INTEGER` 和 `BIGINT` 都是有符号类型。项目不再叠加“主键必须大于
0”的通用规则；是否限制符号只由该字段自身的持久格式或业务语义决定：

| 身份 | 当前契约 |
|---|---|
| URL、FullDomain、ApexDomain、Job、Plan、Label | 接受各自 PostgreSQL signed 类型的完整范围，包括 0 和负数；sequence 从 1 开始只是默认分配策略 |
| Proxy | 接受 signed `SMALLINT` 完整范围，包括 0 和负数；自动 sequence 的正数寿命不改变数据契约 |
| Site-AI package | signed `INTEGER`；默认 package 是 0，非默认 workflow 只排除 0，允许负数 |
| Capture | 31/8/24 frozen layout，必须非负，但 0 合法 |
| Artifact | 23/40 frozen locator，必须非负，但 0 合法 |
| ArtifactFile/file ID 与 offset | locator 组成部分，语义上非负；file ID 的 23-bit 上限只作文档/运维不变量 |
| singleton、epoch、PID、timeout、容量、interval、code | 保留各自算法所需的零值、正值或有界域；它们不是通用实体 ID 规则 |

应用/API/文件名/cursor 等边界必须保持上述 signed 范围，不能用 `> 0`、只匹配 `\d+` 或前端
`[0-9]+` 悄悄缩窄普通实体身份。需要非默认 package 时使用明确的 nonzero package validator；不能把它
复用到 Apex、URL、Job 等普通主键。

## 3. ProjectSecond

所有平台持久化“时间点”使用同一个 codec：

| 属性 | 契约 |
|---|---|
| PostgreSQL 类型 | `INTEGER`，有符号 32 位 |
| 合法范围 | `0..2_147_483_647` |
| epoch | `2026-08-01T00:00:00Z` |
| 精度 | UTC 整秒；普通观测时间向下取整 |
| deadline | 向上取整，避免持久化后提前到期 |
| NULL | 只表示缺失，不与 0 混用 |
| 负值/越界 | fail closed，不截断、不 wrap |

Python `encode_project_second`、SQL `public.webarchiver_project_second(timestamptz)`、数据库默认值和
Capture ID 高位共享同一 epoch 与边界。换算不经过 binary-float Unix timestamp。
一次性项目初始化器只记录 operational initialization time；它不生成、改写或替代
`PROJECT_EPOCH_UTC`。固定 epoch 仍为持久格式的一部分，不受部署时间、数据库 reset 或
packfile 初始化时间影响。

公开 ISO 8601、Unix 秒和 `/render/{unix_seconds}/...` 仍使用 Unix/UTC 语义；ProjectSecond 只在明确
持久化边界内出现。duration、timeout、interval、monotonic elapsed、`duration_ns`、packfile offset 和
counter 不是时间点，不改成 ProjectSecond。

## 4. Capture ID 与 46 小时上限

`get_captures.id` 与 `post_captures.id` 均为非负 `BIGINT`，`autoincrement=False`，位布局固定为：

```text
bit 63       0，保持 signed BIGINT 非负
bits 62..32  31-bit finished ProjectSecond
bits 31..24  8-bit generator slot；生产固定为 0
bits 23..0   24-bit duration tick；1 tick = 10 ms
```

编码为：

```text
(finished_project_second << 32) | (slot << 24) | duration_tick
```

全零 ID 合法；不再为 epoch 秒、slot 0、真实 duration 0 的 Capture 人为把 seed tick
提升为 1。duration 使用 monotonic elapsed，不受 wall-clock 回退影响；finished time 使用结束时
wall clock 并向下取整到秒。允许时间误差、非严格单调和因冲突产生的 duration 轻微增大。

正常写入只做一次：

```sql
INSERT ... ON CONFLICT (id) DO NOTHING RETURNING id
```

主键冲突时只令 `duration_tick += 1` 并重试；不预查、不加进程锁、机器租约、sequence 或逻辑时钟，
也不向 slot/finished second 进位。tick 达到 `0xFFFFFF` 后硬失败，绝不 wrap。

24-bit duration 最大为 16,777,215 tick，即 46h36m12.15s。HTTP/Playwright 单次 timeout 上限为
165,600s（46h），保留 217,215 tick（36m12.15s）作为极端冲突余量；该上限不自动扩大 package、plan、
review 或通用进程 budget。

COMMIT outcome unknown 仍进入 indeterminate/quarantine/reconciliation；不能因为某个候选 ID 可读就把原
workflow 草率报为成功，也不能直接换 ID 再写一份 Capture。

### 4.1 Public wire

Capture ID 可以超过 JavaScript 精确整数上限 `2^53-1`。数据库、Python、SQL 边界和内部排序继续使用
整数；所有面向浏览器的公开 JSON Capture identity 必须是 canonical nonnegative decimal string，
包括对 `"0"` 的无损支持。禁止把
Capture ID 作为 JSON number 输出后再让前端转换。URL path 中的 decimal ID 和 opaque cursor 可在入口
严格解析回 Python `int`，但公开 JSON 中不得损失精度。

GET 与 POST 的数值 ID 可能相同；完整身份始终是 `(capture_kind, capture_id)`。

## 5. Capture 表、无 FK 与 graph verifier

最终固定列为：

```text
get_captures
  id BIGINT PK, artifact_id BIGINT, url_id INTEGER,
  content_type_code INTEGER, proxy_endpoint_id SMALLINT NULL,
  http_status SMALLINT NULL, final_url_override TEXT NULL

post_captures
  id BIGINT PK, request_artifact_id BIGINT, response_artifact_id BIGINT,
  url_id INTEGER, content_type_code INTEGER,
  proxy_endpoint_id SMALLINT NULL, http_status SMALLINT NULL,
  final_url_override TEXT NULL
```

`started_at`、`finished_at`、`is_deleted` 不再存在。finish 从 ID 解码；近似 start 为 finish 减去
`duration_tick * 10ms`。

Capture 的 Artifact、URL、Proxy 和 Content-Type FK 均已删除，目的是避免每次 `10^11` 量级插入的
FK probe。本轮同样删除第 10 节精确列出的高频 URL/state 外键和 Artifact 外键；不将“无外键”
扩大为所有表的无差别规则。写入端在提交前、reconciliation 和读取端显式验证完整 graph：

- Capture ID 可解码、slot 为 0，tick 范围正确；
- URL → FullDomain → ApexDomain 存在且一致；
- XXH3-128 与完整 `path` 重新计算结果一致；
- request/response Artifact 的 packed locator 可解码，对应 ArtifactFile 存在，且 offset、
  size/content identity 与 packfile 边界完整；
- Content-Type code 与非空 Proxy 引用存在且相符；
- HTTP status 和 `final_url_override` 合法；与原 URL 相同的冗余 override 也拒绝。

nearest 先确定最近 Capture，再验证被选中的 graph；损坏时 fail closed，不回退到更远记录。取消 FK
意味着 raw SQL 仍可制造悬空记录，这是明确接受的风险，不是删除 verifier 的理由。

## 6. URL identity、重建与热冷拆分

`get_urls` 和 `post_urls` 只保存稳定身份：domain 引用、scheme、`path_digest UUID`、完整 `path`；POST
额外保存 request Content-Type code。`original_url` 已删除，统一由 `reconstruct_persisted_url` 从 apex、
subdomain、scheme、非默认端口 sentinel 和 path/query 重建。IDNA、IPv6 方括号、端口、percent escape
和 query 的 golden/property tests 是删除该列的依据。

`path_digest` 为：

```text
UUID(bytes=XXH3-128(persisted_path.encode("utf-8")))
```

完整 128 bit 原样保存，不覆写 UUID version/variant bits。摘要只加速域内身份查找；命中后仍比较原始
`path`，不同即 fail closed。没有采用 80-bit 截断或 SHA-256 BYTEA。

PG18 CI benchmark 后，热冷拆分已采用：

- `get_urls`：几乎只读的身份行；
- `get_url_states`：以 `url_id` 为 PK 的 1:1 窄状态行，保存 attempt/success、最近 Capture/status、
  score、failure、suppression 和 error code。

相对 counterfactual 单表默认布局，拆分使初始 heap+index 从 304.01 增至 362.00 B/URL（+19.08%），
一次性 insert 时间 +125.40%、insert WAL +30.34%；但每次 attempt WAL 从 474.49 降为 235.66 B
（-50.34%），update 时间 -43.03%。point lookup p95 +2.65%，full-scan JOIN +84.51%。按存储+WAL约
0.77 次 attempt 回本、按时间约 2.63 次回本，因此“URL 生命周期通常超过 3 次 attempt”支持采用；
不再声称笼统的 5 倍写放大下降。

## 7. 删除与 Proxy

平台通用 `is_deleted/deleted_at/include_deleted/revive` 语义已经删除，也没有 `deleted_captures` 侧表。
显式 package 治理删除、active/waiting、proxy health/enabled 和 URL suppression 是各自业务状态，不属于
通用软删除。

`proxy_endpoints.id`、Capture proxy 引用和 session sticky proxy 引用为 `SMALLINT`。常规 sequence
自然从 1 生成，因此自动生成空间的实际寿命上限仍是 32,767；达到上限前必须升级 schema，
不能 wrap 或复用。但数据契约不增加通用 `id > 0` CHECK 或重复的应用层正数校验。
Proxy 属于低速窄 ID，sequence cache 保持 1。

## 8. Sweep

Sweep 保持 `get_urls.id` 升序水位扫描，不改成优先队列，也没有持久 claim lease。唯一持久状态是：

```text
sweep_state(id SMALLINT PK CHECK id=1,
            cursor INTEGER NOT NULL,
            sweep_started_at INTEGER NULL)
```

`sweep_completions`、durable `round_number` 和 marker 查询均已删除。queue、fixed tail、scan position、
in-flight 和完成前缀都留在单 coordinator 进程内。

只有所有已选中的较小 ID 都结算后，volatile cursor 才能推进。默认每 1,024 个 settled item 或 30 秒
flush 一次，barrier/clean shutdown 尽力 flush。持久 cursor 可以落后，绝不能领先未完成项。

重启从持久 cursor 后继续；`get_url_states.last_attempted_at >= sweep_started_at` 的 URL 跳过。cursor 滞后
主要造成有界重复；用户已接受近似恢复，不为追求 exactly-once 恢复 marker 表。round tail 不持久化，重启
重新 snapshot。换轮在一个事务中写 `cursor=0` 和严格递增的数据库 ProjectSecond；数据库秒未前进或回退时
在事务外短轮询，horizon 到达则 fail closed。

该契约只覆盖一个数据库、一个 coordinator、进程内多个 worker。多个独立 coordinator 需要新的 leader/
claim 协议，不能共享这一个易失完成前缀并宣称精确。

## 9. Replay 与 Timemap

Capture 表不分区，复合索引为：

```text
get_captures  (url_id, id)
post_captures (url_id, id)
post_captures (request_artifact_id, url_id, id)
```

范围内 target 的 ordinary nearest 在一个候选+graph SQL 往返中执行：

```text
left:  id <  target_second_boundary ORDER BY id DESC LIMIT 1
right: id >= target_second_boundary ORDER BY id ASC  LIMIT 1
```

最多两条候选，Python 最终只比较绝对秒差；相同距离取较早秒。不承诺同秒最小 ID，也不执行全量
`COUNT`。epoch 前只探测最早，horizon 后和 latest 只探测最新。

Timemap 不复用全历史 materialization，而使用 `(url_id,id)` ASC keyset、cursor 后 `id > boundary` 和
`limit+1`。POST 的普通 URL history/domain page 同样由 `(url_id,id)` 支撑；精确 request-body nearest
使用三列索引。

不分区使每个方向只下降一棵 B-tree，避免跨分区 fan-out/Append 和每分区重复索引探测。明确接受单表
数 TB 索引的 freeze、REINDEX、ANALYZE、损坏处置和无法 detach 老数据等运维风险；未来若要分区必须
重新 benchmark 和立项，PG18 升级本身不会提供 global index。

## 10. Artifact locator、一次性初始化与约束边界

### 10.1 唯一位置主键

Artifact 表收缩为：

```text
artifacts
  id          BIGINT PRIMARY KEY
  created_at  ProjectSecond INTEGER NOT NULL DEFAULT ProjectSecond-now
  content_key UUID NOT NULL UNIQUE
```

`id` 本身就是物理 locator：

```text
bit 63       = 0
bits 62..40  = 23-bit file_id
bits 39..0   = 40-bit offset

artifact_id = (file_id << 40) | offset
file_id     = artifact_id >> 40
offset      = artifact_id & ((1 << 40) - 1)
```

`artifacts.file_id`、`artifacts.offset`、Artifact Identity/sequence 以及 Artifact → ArtifactFile FK
全部删除。`created_at` 仍是独立 ProjectSecond，不打入 ID。`content_key` 继续为
5-byte logical size + 11-byte XXH3-128 prefix；`size_bytes` 从它推导，`storage_path`、
`file_id` 和 `offset` 从 ID 推导，不再落冗余列。

Artifact 位置是当前持久格式的永久不变量：创建后不得在不改 ID 的情况下移动内容。
未来若要 relocation、repack、compaction 或跨存储层迁移，必须另立格式设计（例如引入
间接定位层）并同步修改所有解码、读取、验证和引用路径；不能把就地改
packfile 当成实现细节。

### 10.2 Artifact 0 与 packfile 0

项目第一次启动任何正常写入前，一次性、幂等初始化器在 exclusive maintenance
scope 和同一项目初始化临界区中
建立三个一致事实：

```text
artifact_files(id=0, written_bytes=1)
artifacts(id=0, created_at=<initializer ProjectSecond>, content_key=artifact_content_key(b""))
<local_artifact_root>/packfiles/00000000000000000000.pack   # 物理初始长度 1 byte
```

pack 0 的单字节是固定 NUL (`0x00`) 物理 padding，不属于空 Artifact 的逻辑内容。Artifact 0 在 offset 0、
logical size 0，因此读取结果始终是 `b""`；后续空内容写入直接命中唯一
`content_key` 并返回 ID 0。file 0 不是专用墓碑；当非空 payload 能装入 file 0 的剩余 soft limit 时，
普通 allocator 从 offset 1 继续追加。若 soft limit 为 1，或首个 payload 已超过剩余容量，则按同一
rollover 规则写入 file 1/offset 0。这里不增加 `max(1, logical_size)` 或“首个非空 ID 必须为 1”的特殊分支。

初始化遵循“文件先 durable，数据库后 commit”的顺序：使用 exclusive create 创建 1-byte
pack 0，fsync 文件与目录，再于数据库事务中建立/核对两行。若崩溃留下 O_EXCL
创建但尚未写入的 0-byte file 0，重试可完成首字节；若留下精确 1-byte NUL file 0 但 DB
事务未 commit，重试可继续完成 DB 阶段。已 commit 的 DB 哨兵则使文件路径
只读验证。任何路径都不覆盖、截断或“修复”已有 pack 0。就绪门必须在三个事实缺任一或
不一致时 fail closed。Artifact 0 的 `created_at` 保存首次成功初始化的 operational
ProjectSecond；重入不改写它，它也不改变第 3 节的固定 epoch。
初始化后 file 0 是普通 packfile；其 `written_bytes` 和物理长度可随后续 payload 增大，但字节 0
必须永远为 NUL，且物理长度不得小于已 commit 的 `written_bytes`。

### 10.3 容量与溢出责任

40-bit offset 表示 `0..2^40-1`。packfile soft limit 必须严格小于 `2^40` bytes，
并在 Settings 配置加载以及所有 backend/writer 构造边界统一校验；该设置在当前 runtime overlay 中
只读，没有运行时修改入口。不在每次 INSERT 或数据库 CHECK 中重复校验。23-bit file ID 的格式空间为
`0..2^23-1`，即最多 `2^23` 个可编码
file ID。这是运维/格式不变量，按当前容量不可能逼近，故不增加数据库 CHECK 或
常规写路径分支。若容量预测可能触及该上限，必须在溢出前停止写入并升级持久格式；
绝不 wrap、截断或覆盖旧文件。

### 10.4 高频 FK 与冗余 CHECK

除已删除的 Capture FK 外，本轮删除：

- `get_urls.full_domain_id` 外键；
- `get_url_states.url_id` 外键（PK 仍保留）；
- `post_urls.full_domain_id` 外键；
- `post_urls.request_content_type_code` 外键；
- Artifact → ArtifactFile 外键（随 `artifacts.file_id` 列一同消失）。

同时删除 GET/POST Capture `id > 0`、Proxy ID `1..32767`、Artifact `created_at >= 0`、
`get_url_states.last_attempted_at >= 0` 和 `last_success_at >= 0` CHECK；后三者只重复
ProjectSecond codec 的非负契约。不建立“所有 ID 必须为正”的数据库
或应用层通用 validator；普通 sequence 可继续自然从 1 生成，但正数不是这些主键的
持久契约。Capture 只按 31/8/24 位布局产生非负 ID，`id=0` 不禁止；公开 wire
因此使用 canonical nonnegative decimal string。

删除这些 FK/CHECK 为减少高频写入 probe 和重复校验，不是每行存储节省；FK、CHECK
和 NOT NULL 本身不在每行携带一份约束数据。PK、`artifacts.content_key` UNIQUE、GET/POST URL
identity UNIQUE、domain/code get-or-create UNIQUE、nearest/provenance 索引与必要 NOT NULL 保留。
rate-limit window duration/order、Sweep singleton/cursor、error-code domain 以及其余低频表中明确保护
ProjectSecond 的 CHECK 也保留。当前 metadata 没有 HTTP status、score、topic score、uncertainty 或
failure-count CHECK；不为配合文档反向新增它们。
删除 FK 后，writer/readiness/graph verifier 必须对应验证引用完整性；raw SQL 可制造悬空引用
是明确接受的风险。

### 10.5 其他物理参数

PG18 CI benchmark 后的其他选择不变：

- `get_urls.id`、`post_urls.id` 使用 Identity `CACHE 1024`；Artifact 不使用 sequence；
- 其他低速或窄 ID sequence 保持 `CACHE 1`；Capture 和 SweepState 不使用 sequence；
- 不设置表级 fillfactor；实测最高 HOT 也只有 34.85%，不足以冻结 80/85/90 任一值；
- 不全局设置 LZ4；当前服务器 `default_toast_compression=pglz`，真实 cookies/evidence 分布尚未测；
- 不默认增加 BRIN；时间范围可先转换成 Capture ID 边界并用现有 B-tree；
- 不写入固定 autovacuum 参数，等待更大、超 shared_buffers 的稳态测试。

## 11. suppression 与错误类别

### 11.1 suppression_reason

`suppression_reason` 保留为 `VARCHAR(120) NULL` 自由文本，不做 codebook；它控制停抓，与删除语义不同。

### 11.2 transient outcome

`routing_indeterminate`、`rate_limited`、`platform_persistence_failed` 是 requeue 后立即返回的 transient
outcome，不写入 `last_error_kind`。

### 11.3 last_error_kind

suppression_reason 保留自由文本，不做 codebook。last_error_kind 的生产写入 inventory 已完成：普通失败
只能经 normalize_error_kind 收敛为 21 个稳定值；成功、operator retry 和 workflow reset 只写 NULL；读取端
只判断 NULL/非 NULL 或输出 wire string，不按具体字符串驱动持久逻辑。routing_indeterminate、rate_limited、
platform_persistence_failed 是 requeue 后立即返回的非持久调度结果，不会写入 last_error_kind。

因此 get_url_states.last_error_kind 冻结为 nullable SMALLINT，并由 GetUrlErrorKind adapter 保持 wire/API
字符串不变。初始 code 表为：auth_error=0、challenge_blocked=1、configuration_error=2、conflict=3、
historical_acceptance_fail=4、network_error=5、not_found=6、permission_denied=7、quota_exhausted=8、
record_assert_fail=9、render_assert_fail=10、runtime_error=11、script_error=12、site_ai_runtime_error=13、
storage_error=14、structure_assert_fail=15、timeout=16、unavailable=17、unknown_route=18、
validation_error=19、worker_error=20。后续只能追加新 code，已发布 code 永不重排或复用。这个决定只确认
编码边界；精确 CHECK 允许 NULL 或上述 code，并让绕过 ORM 的非法 raw SQL 写入 fail closed，不建立逐行
探测的 codebook 外键表。未以未知 NULL 比例夸大容量收益。

## 12. Benchmark 口径与剩余风险

已完成报告为
`benchmark-results/persistence-hot-paths-pg18-ci-2026-08-14.json`，SHA-256
`ea245917e38c25e44a2dc2208f069a460513ac35147214a0de8091d8e78d4b55`。它使用 100k URL/digest、2 次
update pass、80 次 lookup/position、2k 合成 TOAST 行、100k sequence calls × 3 trials/4 workers 的
PG18.6 CI 快档，状态为 `ok`，scratch database 已删除。它证明相对布局和查询形态，不证明 `10^11` 行的
绝对延迟、vacuum/freeze/reindex 时长或 TB 级故障恢复。

XXH3 UUID 的 heap+identity index 相对 SHA-256 BYTEA 小 14.0%，约少 40.96 B/URL；nearest 的
1/1k/100k capture-per-URL 档均为双索引 probe、无 SeqScan。以下非发布阻塞的容量与运维证据尚待完成：

- 10M 人工容量档（一次运行被主机意外重启中断，没有完整报告，不能计为通过）；
- 数据量超过 shared_buffers 的对照；
- 真实 cookies/evidence TOAST 样本；
- autovacuum 参数档；
- TB 级单表 REINDEX/freeze/恢复演练；
- TB 级或大数据量 restore drill（当前只完成小型旧库的隔离恢复证明）。

CI WAL 包含 FPI/checkpoint 与 server-wide sequence 噪声，因此只作为相对证据。原先“4～5 TB heap”或
“5 倍写放大下降”的说法不再作为验收事实。

## 13. 不可逆约束

- epoch 与 Capture bit layout 首写后不可修改；ProjectSecond horizon 约 68 年；
- public Capture identity 必须同时携带 kind，并以 canonical nonnegative decimal string
  过浏览器 JSON 边界；`"0"` 合法，`"00"` 不合法；
- 不存在通用“ID 必须大于 0”契约；Proxy sequence 的当前自动生成 lifetime 上限为 32,767；
- duration++ 可使诊断 duration 比真实值略大；
- Artifact 23/40 locator 、file 0/Artifact 0 与位置不变契约在首写后不得就地修改；
- Artifact 与高频 URL/Capture 无 FK 后，writer/readiness/replay verifier 是硬门；
- 单表数 TB 索引是“不分区”的已接受运维代价；
- fresh baseline 不提供旧库 upgrade、backfill、downgrade 或兼容读；
- live `0001_fresh_schema` 是明确授权后直接重建的结果；旧 `0099_final_schema` 只可从备份隔离恢复，
  不能作为兼容输入或原地伪装成 `0001`。
