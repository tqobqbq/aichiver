# 持久化密度与查询路径：当前决策

本文说明已采用的持久格式、分配算法与查询路径；持久化职责、类型和约束理由见
[持久化原则](persistence-principles.md)。历史测试只证明对应日期的工作树，不是本轮验证。

[第二轮精简决定](2026-09-24-second-simplification-audit-and-decisions.md)的结构改造已实施：
迁移与测试共用 ORM 建表入口；frontend release manifest 与 retention 已删除。当前约束以 ORM 为准。
2026-10-04 用户确认 `apex_blacklist` 保留独立表，不合并到 `apex_domains.status`；此前合并决定已撤回。
2026-10-04 已确认并实现 fetch failure 独立持久化与 CAS，见第 11.3 节。
2026-11-05 的域名身份、数字账号、当前标签和展示统计调整见[本轮决策](2026-11-05-schema-density-and-domain-identity.md)。

记录日期：2026-08-15；2026-09-23 追加序列起点与约束精简。当前约束及保留理由见
[持久化原则](persistence-principles.md#约束边界)。

执行记录、最终 gate 证据和尚待规模验证项见
[persistence-density-execution-plan.md](persistence-density-execution-plan.md)。

## 1. 部署边界与 PostgreSQL 18

项目基线要求 PostgreSQL 18 或更高版本；migration 和 readiness/schema inspection 在
`server_version_num < 180000` 时 fail closed。只接受唯一 `0001_fresh_schema`，不 upgrade、stamp 或兼容读取
`0099_final_schema`。Capture 使用普通未分区表；设计不依赖 PostgreSQL core global index。

本机集群版本、live reset、备份与隔离 restore drill 属于 2026-08-14～15 的历史证据；
[执行摘要](persistence-density-execution-plan.md)保留结论，原始参数和备份清单从该文件的 Git history 查阅。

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
| Proxy | 集中 proxy pool / session 持久化已删除；仅保留每次请求显式 `proxy_url` transport |
| 高频 FK | Capture FK、Artifact → ArtifactFile FK 以及指定的 URL/state FK 不落库；完整性由 writer/verifier 保证 |
| Content-Type code | `content_type_codes.id` 与 GET/POST Capture、POST URL 引用统一 `SMALLINT`；从 0 起分配 32,768 个 code，耗尽 fail closed |
| 主域引用 | 域名原文只在 `apex_domains.apex_hostname`；账号、限速和附加绑定计划保存整数主域引用 |
| 账号 | `(apex_domain_id INTEGER, account_id SMALLINT)` 复合主键；账号槽 `0..32767`，SDK 默认 0，无别名码表 |
| 主域累计 | `success_count/failure_count INTEGER`，单列上限 `2_147_483_647`，不饱和或回绕 |
| Blacklist | `apex_blacklist(apex_domain_id PK/FK)`；独立 membership，由统一路由和准入实时消费 |
| Label authority | `url_id INTEGER` 主键，无独立 label ID；`source SMALLINT`：human=2、llm=1，API 映射为字符串 |
| Rate limit | `(apex_domain_id, duration_seconds)` 主键 + `window_ends_at/used_cost`；不持久 `window_started_at` |
| Authoring thresholds | 原生 `INTEGER[]`；API 数组，`[]` 关闭阈值自动生成 |
| 展示规模 | URL 数量只读 catalog 估值，缺失为 null；小型控制表精确计数，run-topic 不计算全库 totals |
| Sweep | 单 coordinator、ID 水位；持久完整 round snapshot：`cursor/sweep_started_at/fixed_tail/threshold_round/urgency_policy_state` |
| Replay | nearest 为左右边界 probe；Timemap 为独立 ID keyset page |
| 分区 | Capture 不分区，也不分库分表 |
| URL 热冷 | `get_urls` 身份表 + `get_url_states` 1:1 状态表，已采用 |
| Artifact ID | `(file_id << 40) | offset`；23-bit file ID + 40-bit offset，位置永久不变 |
| 零号哨兵 | 一次性创建 ArtifactFile 0、空 Artifact 0 和 1-byte pack 0；容量允许时 file 0 从 offset 1 继续普通使用 |
| 通用 ID | 不要求大于 0；所有代理主键 sequence 从 0 起分配，`artifact_files/site_ai_packages` 的 0 由初始化占用 |
| 约束 | 以 ORM 为唯一来源；保留约束的职责见[持久化原则](persistence-principles.md#约束边界) |
| Sequence | 全部为 ORM 显式 Identity；start/minvalue 均为 0；`get_urls/post_urls` 为 `CACHE 1024`，其余为 1；Capture/Artifact 无 sequence |
| 物理参数 | 不分区，不固定 fillfactor，不全局启用 LZ4，不加默认 BRIN |

### 2.1 ID 符号与零值契约

PostgreSQL 的 `SMALLINT`、`INTEGER` 和 `BIGINT` 都是有符号类型。项目不再叠加“主键必须大于
0”的通用规则；是否限制符号只由该字段自身的持久格式或业务语义决定：

| 身份 | 当前契约 |
|---|---|
| URL、FullDomain、ApexDomain、Job、Plan、Content-Type code | 接受各自 PostgreSQL signed 类型的完整范围，包括 0 和负数；sequence 从 0 起分配 |
| 当前标签 | 身份直接使用 URL ID，不另行取号 |
| 数字账号 | 每个 apex 内的 `account_id` 为 `0..32767`，由脚本选择，无 sequence |
| Site-AI package | signed `INTEGER` 的非负范围；bootstrap 由 sequence 取得默认 package 0，后续从 1 起递增；非默认 workflow 排除 0 |
| Capture | 31/8/24 frozen layout，必须非负，但 0 合法 |
| Artifact | 23/40 frozen locator，必须非负，但 0 合法 |
| ArtifactFile/file ID 与 offset | locator 组成部分，语义上非负；bootstrap 由 sequence 取得 file 0，后续从 1 起递增，当前 packfile 取最大 file ID；23-bit 上限只作文档/运维不变量 |
| singleton、epoch、PID、timeout、容量、interval、code | 保留各自算法所需的零值、正值或有界域；它们不是通用实体 ID 规则 |

应用/API/文件名/cursor 等边界必须保持上述 signed 范围，不能用 `> 0`、只匹配 `\d+` 或前端
`[0-9]+` 悄悄缩窄普通实体身份。需要非默认 package 时使用明确的 nonzero package validator；不能把它
复用到 Apex、URL、Job 等普通主键。

### 2.2 主域登记与当前事实

中性主域身份由 `db.apex_identity` 在独立短事务中登记并复用。业务回滚可以留下默认 Package 0 的主域行，
不会因此创建 URL、准入 frontier、排队 authoring 或绑定候选包。这样账号和限速窗口可共享同一个已提交的整数 ID，
限速的独立连接也不必等待 validation/prepare 尚未提交的主域。策略、账号、业务数据和发布绑定仍遵守各自原子事务。
限速按实际网络目标解析身份；数据库时间、策略和窗口在一次读取中取得，配额预约继续独立提交。

`topic_page_labels` 每 URL 一条当前记录，只保留 `url_id` 主键；删除额外 ID、对应 sequence 和没有查询消费者的 recent 索引。
`runtime_failure_events` 专用于 Package 0，移除恒定 package ID 及 pending 索引的相应列；按批流式读取原始证据，
每组只在内存保留计数、起止时间与两条样本，不删减数据库中的完整证据。

Overview/Crawl 只读取 `pg_class.reltuples` 作为 URL 规模估值，不 JOIN 扫描 URL/state 计算 total/suppressed/failed。
未 ANALYZE 的未知值返回 null，刷新展示缓存也不主动 ANALYZE。小型控制表精确统计继续保留，展示数据不参与业务判断。
`run-topic` 的响应只报告本轮阶段结果，不追加全库 URL/Capture COUNT。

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

Python `encode_project_second`、SQL `public.aichiver_project_second(timestamptz)`、数据库默认值和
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

每个候选 ID 使用一条 `INSERT … SELECT … ON CONFLICT … RETURNING`。同语句内的 `CASE` 对已可见
ID 直接跳过；其余通过 `pg_try_advisory_xact_lock` 非阻塞争取候选归属，主键继续保护唯一性。
这项 2026-09-07 修订避免 Capture writer 持有 URL/state 行锁时等待另一事务的同秒候选 ID，
实现见 [Capture writer](../src/aichiver/archive/persistence/writer.py)。

候选已存在或正在被占用时，只令 `duration_tick += 1` 并重试；不增加独立预查往返、进程锁、
机器租约、sequence 或逻辑时钟，也不向 slot/finished second 进位。tick 到达最大值后再需递增即硬失败，绝不 wrap。

24-bit duration 最大为 16,777,215 tick，即 46h36m12.15s。HTTP/Playwright 单次 timeout 上限为
165,600s（46h），保留 217,215 tick（36m12.15s）作为极端冲突余量；该上限不自动扩大 package、plan、
review 或通用进程 budget。

COMMIT 回包不确定时，Runtime 报告本次调用失败，由对应业务读取其已有事实判断后续动作，
不恢复全局 quarantine 或通用恢复账本。候选 Capture 图存在只证明该图已经持久化，不能单独证明外层
workflow 成功，也不能据此盲目换 ID 重写；事务边界见[持久化原则](persistence-principles.md#transaction-与外部效果)。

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
  id BIGINT PK, artifact_id BIGINT NULL, url_id INTEGER,
  content_type_code SMALLINT, url_kind SMALLINT NULL,
  http_status SMALLINT NULL, final_url_override TEXT NULL,
  error_kind SMALLINT NULL, error_message TEXT NULL

post_captures
  id BIGINT PK, request_artifact_id BIGINT, response_artifact_id BIGINT NULL,
  url_id INTEGER, content_type_code SMALLINT, url_kind SMALLINT NULL,
  http_status SMALLINT NULL, final_url_override TEXT NULL,
  error_kind SMALLINT NULL, error_message TEXT NULL
```

`started_at`、`finished_at`、`is_deleted` 不再存在。finish 从 ID 解码；近似 start 为 finish 减去
`duration_tick * 10ms`。

Capture 的 Artifact、URL 和 Content-Type FK 均不落库，目的是避免每次 `10^11` 量级插入的
FK probe。本轮同样删除第 10 节精确列出的高频 URL/state 外键和 Artifact 外键；不将“无外键”
扩大为所有表的无差别规则。写入端在提交前、reconciliation 和读取端显式验证完整 graph：

- Capture ID 可解码、slot 为 0，tick 范围正确；
- URL → FullDomain → ApexDomain 存在且一致；
- XXH3-128 与完整 `path` 重新计算结果一致；
- request/response Artifact 的 packed locator 可解码，对应 ArtifactFile 存在，且 offset、
  size/content identity 与 packfile 边界完整；
- Content-Type code 可按 codebook 正常解码；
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
- `get_url_states`：以 `url_id` 为 PK 的 1:1 窄状态行，保存 processing attempt/完成次数、fetch attempt/success、status、score、failure、
  suppression 和 error code；**不保存 latest Capture pointer**，最新 GET Capture 由 `(url_id,id)` 索引 `MAX(id)` 推导。

相对 counterfactual 单表默认布局，拆分使初始 heap+index 从 304.01 增至 362.00 B/URL（+19.08%），
一次性 insert 时间 +125.40%、insert WAL +30.34%；但每次 attempt WAL 从 474.49 降为 235.66 B
（-50.34%），update 时间 -43.03%。point lookup p95 +2.65%，full-scan JOIN +84.51%。按存储+WAL约
0.77 次 attempt 回本、按时间约 2.63 次回本，因此“URL 生命周期通常超过 3 次 attempt”支持采用；
不再声称笼统的 5 倍写放大下降。

上述数字保留为原 PG18 CI 基线的热冷拆分证据，不代表 2026-11-05 新字段布局的重新测量。
当前状态表删除了只服务全库成功计数的 `last_processing_success_at`，保留调度实际使用的完成次数与 fetch 时间；
重新排列定长列，varlena 放在尾部。少量行的长度比较见本轮决策，不能将 tuple 长度差直接乘行数宣称磁盘收益。

## 7. 删除与 Proxy

平台通用 `is_deleted/deleted_at/include_deleted/revive` 语义已经删除，也没有 `deleted_captures` 侧表。
显式 package 治理删除、active/waiting 和 URL suppression 是各自业务状态，不属于通用软删除。

集中 proxy pool、`proxy_endpoints`/`capture_proxy_endpoints` 持久化、apex sticky session 和 Capture 上的
proxy endpoint identity 都已删除。**保留的能力只有显式 per-request `proxy_url`**：调用者为一次 HTTP/
browser/archive 请求选择具体 URL transport；它不进入数据库身份，也没有 pool health、weight、cooldown、
sequence 或 readiness 状态面。

## 8. Sweep

Sweep 保持 `get_urls.id` 升序水位扫描，不改成优先队列，也没有持久 claim lease。持久化的是一个完整
round snapshot：

```text
sweep_state(id SMALLINT PK,            -- 唯一行 id=1
            cursor BIGINT NOT NULL,
            sweep_started_at INTEGER NOT NULL,
            fixed_tail BIGINT NOT NULL,
            threshold_round INTEGER NOT NULL,
            urgency_policy_state TEXT NOT NULL)
```

`sweep_completions`、durable per-item marker 和 claim 表均不存在。in-flight 与完成前缀留在单 coordinator
进程内；`fixed_tail/threshold_round/urgency_policy_state` 持久化用于重启后恢复同一轮的确定边界与策略状态。
cursor/fixed_tail 是扫描位置而非 URL 身份，范围 `-2147483649..2147483647` 与 `cursor <= fixed_tail` 在写入和读取
snapshot 时校验，数据库不设 CHECK。已扫前缀是 `(-2147483649, cursor]`，起点哨兵比最小 URL ID 小 1，负 ID 与 0
同样进入普通 sweep。

只有所有已选中的较小 ID 都结算后，volatile cursor 才能推进。默认每 1,024 个 settled item 或 30 秒
flush 一次，barrier/clean shutdown 尽力 flush。持久 cursor 可以落后，绝不能领先未完成项。

重启从持久 cursor/fixed tail/threshold round 继续；`get_url_states.last_processing_attempted_at >= sweep_started_at`
的 URL 跳过。cursor 滞后主要造成有界重复；不为追求 exactly-once 恢复 marker 表。唯一 leader 在分发新轮前，
以一笔 upsert 事务写新的 fixed tail（`max(get_urls.id)`，空表取哨兵）、`cursor=-2147483649` 和 threshold/policy snapshot。
首轮起点取数据库 ProjectSecond；后续取数据库当前秒与上轮起点加 1 的较大值，不轮询等待时钟前进。
换轮 COMMIT 回执不确定时，重试覆盖尚未分发的新轮，不引入 rollover CAS/readback 状态机；
ProjectSecond 编码边界不变。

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

`artifacts.file_id`、`artifacts.offset`、`artifacts.created_at`、Artifact Identity/sequence 以及
Artifact → ArtifactFile FK 全部删除。时间事实由引用它的 Capture ID 表达；`content_key` 继续为
5-byte logical size + 11-byte XXH3-128 prefix；`size_bytes` 从它推导，
`file_id` 和 `offset` 从 ID 推导，不再落冗余列。

唯一 byte storage 是 `LocalArtifactStorage`：`put_bytes(data, db=...)` 返回 packed Artifact ID，
`get_bytes(artifact_id, size_bytes)` 直接读取对应范围。writer、replay 和 bootstrap 使用这个具体实现；
不保留 Provider/Storage Protocol、`StoredArtifact.version_id`、backend capability 分支或 `storage_path` 字符串往返。
pending packfile fsync 由所在阶段的根事务提交触发，SAVEPOINT release 不提前完成 durability；数据库分配锁、短写与物理截断检查继续保留。

Artifact 位置是当前持久格式的永久不变量：创建后不得在不改 ID 的情况下移动内容。
未来若要 relocation、repack、compaction 或跨存储层迁移，必须另立格式设计（例如引入
间接定位层）并同步修改所有解码、读取、验证和引用路径；不能把就地改
packfile 当成实现细节。

### 10.2 Artifact 0 与 packfile 0

项目第一次启动任何正常写入前，幂等 bootstrap 在 serve leadership 与
`migration_bootstrap_lock` 下运行，建立以下初始事实：

```text
artifact_files(id=0, written_bytes=1)
artifacts(id=0, content_key=artifact_content_key(b""))
<local_artifact_root>/packfiles/00000000000000000000.pack   # 物理初始长度 1 byte
```

pack 0 的单字节是固定 NUL (`0x00`) 物理 padding，不属于空 Artifact 的逻辑内容。Artifact 0 在 offset 0、
logical size 0，因此读取结果始终是 `b""`；后续空内容写入直接命中唯一
`content_key` 并返回 ID 0。file 0 不是专用墓碑；当非空 payload 能装入 file 0 的剩余 soft limit 时，
普通 allocator 从 offset 1 继续追加。若 soft limit 为 1，或首个 payload 已超过剩余容量，则按同一
rollover 规则写入 file 1/offset 0。这里不增加 `max(1, logical_size)` 或“首个非空 ID 必须为 1”的特殊分支。

初始化遵循“文件先 durable，数据库后 commit”的顺序：pack 0 缺失或长度为 0 时写入 NUL，
fsync 文件与目录；已有文件非空即视为已初始化，不覆盖、不截断，也不读取其内容。
随后在一个数据库事务中建立 ArtifactFile 0、Artifact 0 等初始行。Artifact 0 不保存独立创建时间。
在线 readiness 只确认这两行和 pack 0 文件存在；离线 deep gate 另比较 `written_bytes` 与物理长度，
报告缺失、截断和孤儿文件，不读取首字节，也不扫描各 Artifact byte range。
初始化后 file 0 是普通 packfile，`written_bytes` 和物理长度可随后续 payload 增大。
字节 0 由 bootstrap 写为 NUL；后续写入只从 `written_bytes` 处追加，不会触及它。
`artifact_files` 与 `site_ai_packages` 的 identity 均从 0 开始：初始化省略 `id`，由 sequence 分配 file 0
与默认 package 0，后续分配 1、2、3……。重复初始化在 0 行已存在时跳过取号；仅空表允许重置 sequence
状态来重试未提交的首次初始化，已有数据却缺少 0 行时报错。package 因此使用 signed int32 的非负半区。

### 10.3 容量与溢出责任

40-bit offset 表示 `0..2^40-1`。packfile soft limit 必须严格小于 `2^40` bytes，
并在 Settings 配置加载以及 backend/writer 构造边界校验；该设置启动时固定，没有运行时修改入口。不在每次 INSERT 或数据库 CHECK 中重复校验。23-bit file ID 的格式空间为
`0..2^23-1`，即最多 `2^23` 个可编码
file ID。这是运维/格式不变量，按当前容量不可能逼近，故不增加数据库 CHECK 或
常规写路径分支。若容量预测可能触及该上限，必须在溢出前停止写入并升级持久格式；
绝不 wrap、截断或覆盖旧文件。

### 10.4 FK 与 CHECK 收缩

除已删除的 Capture FK 外，本轮删除：

- `get_urls.full_domain_id` 外键；
- `get_url_states.url_id` 外键（PK 仍保留）；
- `post_urls.full_domain_id` 外键；
- `post_urls.request_content_type_code` 外键；
- Artifact → ArtifactFile 外键（随 `artifacts.file_id` 列一同消失）。

同时删除 GET/POST Capture `id > 0`、Artifact `created_at >= 0`，以及
`get_url_states` processing/fetch time 与五个 error/counter/version domain CHECK；这些范围由中央
ID/ProjectSecond codec 或写入边界保证。不建立“所有 ID 必须为正”的数据库
或应用层通用 validator；所有 sequence 从 0 起分配，普通实体仍可显式写入负数 ID；
file 与 package identity 的 0 由 bootstrap 占用，后续从 1 起分配。
Capture 只按 31/8/24 位布局产生非负 ID，`id=0` 不禁止；公开 wire
因此使用 canonical nonnegative decimal string。

删除这些 FK/CHECK 为减少高频写入 probe 和重复校验，不是每行存储节省；FK、CHECK
和 NOT NULL 本身不在每行携带一份约束数据。PK、`artifacts.content_key` UNIQUE、GET/POST URL
identity UNIQUE、domain/code get-or-create UNIQUE、nearest/provenance 索引与必要 NOT NULL 保留。
`apex_rate_limit_windows` 的 4 条 duration/order/ProjectSecond CHECK 也已删除；`GetUrlState` error code
由唯一 writer 写入，`SignedInt16Enum` 直接按 code 解码，官方 writer 负责 counter/version 范围。
2026-09-23 的历史删除记录包含 Sweep snapshot、LLM workflow、frontend shape、label provenance/size 等低频
CHECK，当时 schema 不含 CHECK；这不是现行约束清单。当前 `llm_jobs` 有 3 条形状 CHECK 和 2 个未完成工作流
部分唯一索引，定义以 `src/aichiver/db/models/console.py` 为准。
2026-10-10 起 reader 不再复查列类型已保证的类型与范围，只保留悬空引用、URL 重建与
Capture graph 等语义检查；raw SQL 写入的越界值属于运维错误，不由读取路径兜底。
原 `ck_topic_page_labels_evidence` 还会误拒合法写入：`pg_column_size` 在 TOAST 压缩前求值，16 项、每项 255 个
汉字的合法 evidence 实测 12,869 bytes，超过 8,192。09-23 当时还删除了 6 条无唯一职责的低频 FK、
`llm_jobs` 的两个未完成 job 部分唯一索引和 `uq_crawl_plans_package_apex_task`；上述 job 索引已非现行删除状态。
现行 FK/UNIQUE 及理由见[持久化原则](persistence-principles.md#约束边界)。不为配合文档反向新增约束。
删除 FK/CHECK 后由 writer 校验、reader fail closed；高频 Capture/URL 图由 graph verifier 覆盖，deep readiness
只盘点 URL→state 完整性；raw SQL 与 package `db.execute` 可制造悬空引用或越界值是明确接受的风险。

### 10.5 其他物理参数

带日期的 PG18 benchmark、参数和精确结果见执行记录；现行选择是：

- `get_urls.id`、`post_urls.id` 使用 `CACHE 1024`，其他低速或窄 ID sequence 保持 `CACHE 1`；
- Artifact、Capture 和 singleton 状态表不使用 sequence；
- 不设置表级 fillfactor，已有小规模证据不足以冻结 80/85/90 任一值；
- 不全局设置 LZ4，真实 cookies/evidence 分布尚未测；
- 不默认增加 BRIN；时间范围可先转换成 Capture ID 边界并用现有 B-tree；
- 不写入固定 autovacuum 参数，等待更大、超 shared_buffers 的稳态测试。

## 11. suppression 与错误类别

### 11.1 suppression_reason

`suppression_reason` 保留为 `VARCHAR(120) NULL` 自由文本，不做 codebook；它控制停抓，与删除语义不同。

### 11.2 transient outcome

当前 frontier 对普通 `deferred` 返回延后调度；主动取消、draining、unavailable 与尚未开始执行的期限耗尽
不新增 processing 结果，已开始执行后的超时按失败结算。已确认的 transport failure 可以独立结算 fetch facts，
不能把控制异常本身当成 fetch observation。package 按 SDK 阶段提交，`deferred` 和后续异常都保留先前已提交进度。
`call_failure=unsettled` 不写 processing facts；frontier 释放 selection，下一轮扫描按已有事实决定是否再跑，不做读回分类。
显式 Capture 的结算失败为 `result.status=settlement_failed`、持久 `state=failed`，不新增 error-kind enum，也不自动重发不确定 POST。
旧 `routing_indeterminate`、`platform_persistence_failed` 专用 outcome 名称不再是现行 Runtime 协议。

### 11.3 processing/fetch error kind

2026-08-19 的 fact split 把原 `last_error_kind` 改成
`last_processing_error_kind` 与 `last_fetch_error_kind`。两列都使用 `GetUrlErrorKind` nullable
`SMALLINT` adapter，wire/API 保持稳定字符串；数据库不设 CHECK，也不设读取哨兵（2026-10-10 删除 `unknown`）。

processing failure 经统一 failure-kind normalization 写 `last_processing_error_kind`；completed/skipped、operator retry 和
workflow reset 清空它。

默认 selected canonical GET 的 success 在其 SDK 阶段写 fetch attempted/success/status 并清
`last_fetch_error_kind`。

**2026-10-04 用户确认并已实现独立保存 fetch failure 与 CAS。**
transport failure 使用选中 URL 实际调用前冻结的 attempted/success/status/error 四字段 baseline，以
`IS NOT DISTINCT FROM` 做 CAS：写新的 attempted/error、清 status，并保留上一次 success。operation 同时异常时 processing 与
fetch failure 在同一独立短事务原子提交；caught failure 后返回 deferred 时只写 fetch failure。stale baseline 使整个对应
transaction rollback，不能覆盖并发新 observation。其他 URL、POST、自建 client 或后续解析异常不自动写 fetch fact。

同次调用先成功再失败，且成功观察阶段的 COMMIT 已确认时，failure CAS 的 baseline 推进为实际写入的四字段；
因此最后失败不会与自己的成功记录冲突，也不覆盖随后外部写入的新观察。后续阶段回滚不撤销已确认的成功；
成功观察自身回滚或 COMMIT 未知时不推进 baseline。

[Cell environment](../src/aichiver/packages/environment.py) 将确认失败暂存在 operation 内，通过完成的 Cell 响应传给
宿主；[FrontierRunner](../src/aichiver/crawl/frontier/runner.py) 执行独立 CAS 结算。取消/超时 grace 收到确认的 transport
failure 时仍可仅结算 fetch；单纯取消、请求验证或 quota/RPC 错误、无响应的 hard kill 不构成该事实。
结算失败或 COMMIT 回执丢失时释放该 selection（2026-10-10 Q1）：下一轮扫描按
`last_processing_attempted_at` 重新决定是否再跑，系统接受至少一次执行，不再维护读回分类状态机。

code 表只含实际产出的值（2026-10-10 Q4 重新编号；项目尚无存量数据）：network_error=0、timeout=1、
not_found=2、validation_error=3、permission_denied=4、runtime_error=5、content_decoding_error=6。
异常按类名映射（`ContentDecodingError` 对应 code 6），未列出的类与
package 自报的未知类别都归入 runtime_error。发布后只能追加新 code，已发布 code 永不重排或复用；不建立逐行探测的
codebook 外键表。

## 12. Benchmark 口径与剩余风险

2026-08-14 PG18 CI 快档的摘要见[执行记录](persistence-density-execution-plan.md)，原报告、参数与
scratch database 清理记录从该文件 Git history 查阅。它只支持相对布局与查询形态决策，
不证明 `10^11` 行绝对延迟、vacuum/freeze/reindex 时长或 TB 级故障恢复。

以下非发布阻塞的容量与运维证据尚待完成：

- 10M 人工容量档（一次运行被主机意外重启中断，没有完整报告，不能计为通过）；
- 数据量超过 shared_buffers 的对照；
- 真实 cookies/evidence TOAST 样本；
- autovacuum 参数档；
- TB 级单表 REINDEX/freeze/恢复演练；
- TB 级或大数据量 restore drill。

已有 CI WAL 含 FPI/checkpoint 与 server-wide sequence 噪声，只能作相对证据；“4～5 TB heap”或“5 倍写放大下降”
不作为验收事实。

## 13. 不可逆约束

- epoch 与 Capture bit layout 首写后不可修改；ProjectSecond horizon 约 68 年；
- public Capture identity 必须同时携带 kind，并以 canonical nonnegative decimal string
  过浏览器 JSON 边界；`"0"` 合法，`"00"` 不合法；
- 不存在通用“ID 必须大于 0”契约；Content-Type code 不回收，从 0 自动分配的 lifetime 上限为 32,768 个；
- duration++ 可使诊断 duration 比真实值略大；
- Artifact 23/40 locator 、file 0/Artifact 0 与位置不变契约在首写后不得就地修改；
- Artifact 与高频 URL/Capture 无 FK 后，writer/readiness/replay verifier 是硬门；
- 单表数 TB 索引是“不分区”的已接受运维代价；
- fresh baseline 不提供旧库 upgrade、backfill、downgrade 或兼容读；
- live `0001_fresh_schema` 是明确授权后直接重建的结果；旧 `0099_final_schema` 只可从备份隔离恢复，
  不能作为兼容输入或原地伪装成 `0001`。
