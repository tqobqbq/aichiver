# 持久化密度改造：执行记录与当前计划

状态：Artifact packed locator、Artifact/File 0 初始化、高频 FK/冗余 CHECK 收缩和 signed-ID
收口已经实施；第 19 节功能发布门与 live reset/bootstrap 均于 2026-08-15 通过。第 18.2 节的
真实规模/长期运维 benchmark 仍是独立待办，不冒充本轮功能验收。

本文记录的已实施 Sweep 是 pure-ID fresh runtime；它没有 fast-feedback lane 或 production training。代码重排方案
WP-06/WP-07 中的 X/Y contract、概率 fast-feedback 和 checkpoint 接线是可选未来 activation，不属于本文已完成发布门。

最终契约见 [persistence-density-decisions.md](persistence-density-decisions.md)。

## 1. 交付边界

这次变更没有兼容负担，只维护一个 fresh revision：

- `migrations/versions/0001_fresh_schema.py` 是唯一 baseline；
- 不提供从 `0099_final_schema` 的 Alembic upgrade、backfill、dual-read、dual-write 或 downgrade；
- 隔离测试数据库可以 create/drop/reset；未明确授权时不得 reset live DSN；
- PostgreSQL 系统升级与 Aichiver schema reset 是两件事：两者均已完成并分别验收，schema 是直接
  fresh rebuild，不是 legacy upgrade。

上一阶段 as-built 已包含：PG18 gate、ProjectSecond、compact Capture ID、XXH3-128、无通用软删除、Proxy
SMALLINT、Capture 无 FK、hot/cold URL 状态、简化 Sweep、SQL nearest、Timemap keyset、不分区、46h
timeout、序列策略和 graph verifier。

本轮新增交付是：Artifact ID 改为 23/40 packed locator，删除分列 locator/Artifact sequence/FK；
以 ArtifactFile 0 + Artifact 0 + 1-byte pack 0 一次性初始化空内容；使通用 ID 不再默认
要求大于 0；删除指定高频 FK 和仅重复 codec 的 CHECK。仍明确不实施 Capture 分区、
分库分表、默认 BRIN、固定 fillfactor、全局 LZ4、固定 autovacuum 参数、删除侧表和旧库兼容层。

## 2. 执行阶段总览

| 阶段 | 状态 | 已执行结果 |
|---|---|---|
| 0. 环境与备份 | 已完成，restore 已演练 | PG18.6 online；PG16 down；custom dump 校验并实际恢复成功 |
| 1. ProjectSecond | 已实施并定向验证 | Python/SQL 共用 2026-08-01 epoch、floor/deadline/horizon |
| 2. Capture identity | 已实施并定向验证 | 31/8/24 layout、slot 0、duration++、46h、溢出 fail closed |
| 3. ORM/0001 | 已实施并隔离验证 | fresh metadata/migration 一致；Capture 普通表；PG18 gate |
| 4. URL identity | 已实施并定向验证 | XXH3-128 UUID、path 复核、`original_url` 删除与 URL 重建 |
| 5. Capture writer | 已实施并定向验证 | 无 sequence、单次 INSERT 正常路径、graph verifier、unknown outcome |
| 6. 删除/Proxy/FK（上阶段） | 已实施并定向验证 | 无通用软删除；Proxy SMALLINT；Capture FK 删除 |
| 7. Sweep | 已实施并定向验证 | pure-ID singleton cursor/start；lazy flush；无 fast lane、marker/round/lease |
| 8. Replay/Timemap | 已实施并定向验证 | nearest 双 probe 单 graph SQL；Timemap ID keyset `limit+1` |
| 9. hot/cold 与 error code | 已实施并 CI benchmark | `get_url_states` 采用；21-code SMALLINT CHECK |
| 10. sequence/物理参数（上阶段） | 已按 benchmark 决策完成 | 当时三个 Identity `CACHE 1024`；fillfactor/LZ4/BRIN/autovacuum 有意暂缓 |
| 11. Public Capture wire（上阶段） | 已完成并通过聚合回归 | 当时的 strict codec 排除 0；本轮改为 canonical nonnegative |
| 12. 发布门（上阶段） | 已完成 | live reset/readiness/gate、全量 unit、integration skip 审计和 frontend test/build 均已闭合 |
| 13. Artifact locator/schema | 已完成 | 23/40 codec；Artifact 三列表；删除分列 locator、sequence 和 FK |
| 14. 一次性初始化 | 已完成 | file 0/Artifact 0/1-byte pack 0 一致、durable、幂等建立 |
| 15. 存储与全链路 | 已完成 | 容量允许时 file 0 从 offset 1 继续写；所有 locator consumer 从 ID 解码 |
| 16. ID/FK/CHECK 收缩 | 已完成 | Capture 0 合法；public nonnegative wire；普通实体 signed 全范围；指定高频约束删除 |
| 17. 本轮发布门 | 已完成 | 第 19 节 schema/storage/crash/API/聚合/Live 三方证据全部通过 |

## 3. 环境、备份与实时数据库核对

### 3.1 PostgreSQL 集群

实际执行 `pg_lsclusters`，结果为：

```text
18 main 5432 online
16 main 5433 down
```

PG18 实时版本为 `18.6 (Ubuntu 18.6-1.pgdg24.04+2)`，checksums on。迁移与 schema inspection 还会
独立校验 `server_version_num >= 180000`，不能只靠运维文档保证版本。

### 3.2 新备份

fresh-baseline 前生成：

```text
/var/backups/postgresql/aichiver-pre-fresh-baseline-2026-08-14.dump
SHA-256 bc5ee96683465a50ae4689b6d35406126400f07597c43158461a51b0ba406287
```

`file` 与 `pg_restore --list` 确认它是 PostgreSQL custom-format archive，创建/来源/工具版本均为 18.6，
TOC 可读。2026-08-15 又将它以 `--exit-on-error` 实际恢复到隔离库：得到 26 张旧表、总计 10 行和
`0099_final_schema` revision；逐表读取成功后，确认 owner 与零连接并删除隔离库。备份文件继续保留。

系统升级前备份仍有：

```text
/var/backups/postgresql/pre-pg18-final-2026-08-14.sql
SHA-256 a5ebe50c76d014b5aa8c2533823b9ef30de31592b2a7a0ac35346df987fc9b20
```

packed Artifact live reset 前又以 PostgreSQL superuser 生成一份包含 `public` 和私有 control schema
的 exact whole-database custom dump：

```text
/var/backups/postgresql/aichiver-pre-packed-artifact-reset-2026-08-15.dump
size 68,191 bytes
SHA-256 1d479748838138e81203343adad2e2c7225ca14f3a948a6b3bab1012c40f60f5
```

TOC 明确包含 `aichiver_control.execution_gate` 的 TABLE/TABLE DATA、旧 `artifacts`/
`artifact_files` 和 `artifacts_id_seq`。该 dump 以 `--exit-on-error` 恢复到隔离库，核对 23 张
public 表、latch `1/false/5`、旧 Artifact 五列、sequence 与行数后删除隔离库。旧 131-byte
orphan file 1 未删除，而是移动到：

```text
/var/backups/postgresql/aichiver-packfiles-pre-packed-reset-2026-08-15/00000000000000000001.pack
SHA-256 36497946efaec1999ab040509875916b6887e663954e0f1b9206d2f384f04a80
```

### 3.3 本轮开始前的 Live schema 事实

2026-08-15 在再次核对目标、连接数和备份 SHA 后，按用户明确授权执行 destructive fresh
reset/bootstrap。以下是 Artifact locator 本轮改造前的历史 gate 结果，不是新 schema 的验收：

- `server_version_num=180006`，即 PostgreSQL 18.6；
- database、`public` schema、23 张 public table 及其 sequence/function 均归
  `aichiver_owner`，owner drift 为零；
- `alembic_version.version_num=0001_fresh_schema`，唯一 revision 与唯一 head 一致；
- Capture PK 为 BIGINT（当时仍有正数契约，本轮已明确取消），无 `started_at/finished_at/is_deleted`
  和 Capture FK，两个 Capture 表均为普通
  未分区表；Proxy 引用为 SMALLINT；
- `get_urls/get_url_states/sweep_state` 新组合存在，URL digest 为 UUID，ProjectSecond 列为 INTEGER；
- `(url_id,id)` nearest 索引、URL identity 索引和三条 `CACHE 1024` sequence 均与 frozen baseline 一致；
- `aichiver_control.execution_gate` 保留在私有 schema，最终 `poisoned=false`、epoch 已增长，且没有遗留
  advisory lock。

旧 `0099_final_schema` 没有 upgrade、stamp 或兼容读取路径；只能从已验证备份恢复到隔离环境。

## 4. ProjectSecond 与 Capture identity

冻结的格式常量：

```text
PROJECT_EPOCH_UTC = 2026-08-01T00:00:00Z
PROJECT_SECOND_MAX = 2_147_483_647
Capture BIGINT = [0 sign][31-bit finished][8-bit slot][24-bit duration]
CAPTURE_GENERATOR_SLOT = 0
CAPTURE_DURATION_TICK_NS = 10_000_000
CAPTURE_DURATION_MAX = 16_777_215
CAPTURE_TIMEOUT_MAX_SECONDS = 165_600
```

实施点：

- 所有 ORM 平台时间点改为 `ProjectSecond INTEGER`；没有残留 ORM `DateTime/TIMESTAMPTZ` 列；
- SQL function 使用同一 epoch、floor 和 `0..INT32_MAX` 检查；
- deadline codec 向上取整；普通观测时间向下取整；
- Capture ID 正常路径不读 sequence，不做 INSERT 前 SELECT；
- 主键冲突只增加低 24-bit duration；低位耗尽硬失败；
- wall-clock 回退允许，duration 始终来自 monotonic elapsed；
- all-zero ID 合法，epoch+zero-duration seed 不再自动提升为 tick 1；
- approximate start 只由 finished minus decoded duration 推导。

公开浏览器 JSON 的 Capture identity 不能用 JavaScript `number`。内部 DB/Python 保持 `int`；公开值使用
canonical nonnegative decimal string，并在输入边界严格 parse/unpack；`"0"` 合法，
`"00"`、正号、负号和空白包裹都不是 canonical 输入。

`PROJECT_EPOCH_UTC` 继续固定为 `2026-08-01T00:00:00Z`。本轮一次性 Artifact 初始化器只记录
operational initialization time，不参与 ProjectSecond 编解码，也不生成动态 epoch。

## 5. Fresh schema 本轮验收目标

本轮 ORM、唯一 `0001_fresh_schema` 和 schema drift 必须收敛到以下核心布局：

```text
artifacts:
  id BIGINT PK                         # (file_id << 40) | offset，无 Identity/sequence
  created_at INTEGER NOT NULL DEFAULT ProjectSecond-now, content_key UUID UNIQUE

get_urls:
  id INTEGER Identity CACHE 1024
  full_domain_id INTEGER, is_https BOOL, path_digest UUID, path TEXT

get_url_states:
  last_capture_id BIGINT NULL
  last_attempted_at/last_success_at INTEGER NULL
  url_id INTEGER PK
  score/topic_score/uncertainty/consecutive_failures SMALLINT
  last_http_status SMALLINT NULL
  last_error_kind SMALLINT NULL CHECK 0..20
  suppression_reason VARCHAR(120) NULL

post_urls:
  id INTEGER Identity CACHE 1024
  full_domain_id/request_content_type_code INTEGER（无 FK）, is_https BOOL,
  path_digest UUID, path TEXT

get_captures:
  id BIGINT PK, artifact_id BIGINT, url_id INTEGER, content_type_code INTEGER,
  proxy_endpoint_id/http_status SMALLINT NULL, final_url_override TEXT NULL

post_captures:
  id BIGINT PK, request_artifact_id/response_artifact_id BIGINT,
  url_id/content_type_code INTEGER, proxy_endpoint_id/http_status SMALLINT NULL,
  final_url_override TEXT NULL

sweep_state:
  sweep_started_at INTEGER NULL, cursor INTEGER, id SMALLINT PK CHECK id=1
```

Capture 的 reference columns 没有 FK。Artifact → ArtifactFile、`get_urls.full_domain_id`、
`get_url_states.url_id`、`post_urls.full_domain_id` 和 `post_urls.request_content_type_code` 也没有 FK。
Capture 表的 relkind/partition inspection 仍要求普通 `r` 且 `relispartition=false`。

`original_url`、Capture `started_at/finished_at/is_deleted`、`sweep_completions` 和 durable round 不在 fresh
baseline。`artifacts.file_id`、`artifacts.offset`、Artifact sequence、GET/POST Capture `id > 0`、
Proxy ID `1..32767`、Artifact `created_at >= 0`、GetUrlState attempt/success 非负 CHECK 也不在 baseline。
error-code domain、Sweep singleton/cursor、rate-limit window duration/order以及其余实际存在的低频
ProjectSecond CHECK 必须保留；当前 metadata 没有 HTTP/status/score CHECK，也不新增。

## 6. URL identity 与重建

中央 `path_digest` 直接返回 `UUID(bytes=xxh3_128_digest(path UTF-8))`，保存全部 128 bit。GET identity 为
`(full_domain_id,is_https,path_digest)`；POST 再增加 request Content-Type code。所有 lookup 在摘要命中后
比较原始 path，强制碰撞时 fail closed。

删除 `original_url` 前已统一 URL reconstruction，并覆盖 IDNA、IPv6、默认/非默认端口 sentinel、percent
escape 和 query。archive、replay、search、manifest、domain view、human label 与 Site-AI consumer 不再从
URL 行读取 `original_url`。

## 7. Capture persistence 与 graph 完整性

writer 构造 URL/Artifact/code/proxy graph 后，用 Capture PK 的 `ON CONFLICT DO NOTHING RETURNING` 作为
唯一跨进程协调点。正常路径一条 INSERT；冲突只推进 duration。提交前 verifier 会强制 current-row read，
并检查 Capture intent、URL/domain/path digest、Artifact packed ID 解码、ArtifactFile 存在性、packfile
boundary、Content-Type、Proxy 和 slot/tick。无 FK 的 URL/state 写入路径同样必须在应用协调路径内
先 get-or-create/查得引用行，readiness 和定向完整性检查对悬空引用 fail closed。

COMMIT 结果不确定进入 indeterminate/quarantine；reconciliation 只有在完整 graph 与原 intent 相符时才承认
候选已存在。ID 相同但 graph 不同才是真冲突；不能在事务整体效果未知时直接换 ID 插第二行。

读取端同样使用 outer-join graph verifier。identity map 读取强制 refresh；Apex、Proxy、ArtifactFile 和
ContentType 使用窄标量投影，避免旧 Session 值掩盖破损 graph，也避免读取 notes/credential 等宽列。

## 8. Sweep 执行结果

持久状态缩为 `sweep_state(id=1,cursor,sweep_started_at)`。默认 batch 100；完成前缀每 1,024 settled item
或 30 秒 lazy flush。scan position、fixed tail、普通 FIFO、selected set 和 in-flight 都是进程内状态；当前 runtime
没有 fast-feedback lane 或 production learning，也没有持久 marker/round/lease。

cursor 只能落后，不能越过未结算选项；重启依据 `GetUrlState.last_processing_attempted_at` 跳过本轮已提交 attempt。
换轮事务写 cursor 0 与严格更大的 DB ProjectSecond；时钟未前进时事务外短等待。一个数据库只允许一个
coordinator；多 coordinator 不在本次契约内。

只有 WP-06/WP-07 另行批准后，才可增加独立、bounded、process-local fast-feedback lane：source operation known COMMIT
后，runtime-private worker result 把本次真正 `inserted` 的 URL + `FeatureVector(X)` 交给 parent learning service；predict
后按 `topic-learning-policy` 的 `0..1` 概率抽样，命中项才进入 fast lane。该概率不是 hard URL safety policy。fast lane
优先于普通 FIFO，但默认每连续 8 个 fast selection 后为非空普通 queue 让出一次。它必须和普通 lane 共用 hard gate、
URL 去重、in-flight、settlement/recovery 与 rollover barrier；fast 项被选择时 `url_id + X` 一起进入共享 in-flight
selection，并保留到结果判定结束。普通 DB scan 和 durable cursor 始终按 `get_urls.id ASC`，不增加 lane、sample 或 claim
数据库表。

fast-feedback 目标 `process_url` 只在 `completed` 时可返回 finite `0..1` 的 `page_reward(Y)`；目标事务 known COMMIT 且
X/Y 都存在时才调用 `learning.record(X, Y)`。原始 DOM、X、lane membership、served prediction/confidence 和 sample ledger
均不持久化；队列满、rollback、COMMIT unknown、重启或 learning degraded 只丢快速训练机会。checkpoint 也不进入数据库：
先原子 replace 模型文件，再原子 replace 以 model digest/update count 绑定的 calibration 文件；两次 replace 之间崩溃时
保留有效模型并重置不匹配 calibration，不提供 bundle-level atomicity 或 exactly-once 训练。

## 9. Replay 与 Timemap 执行结果

GET 使用 `(url_id,id)`；POST 的普通 URL history/domain page 使用 `(url_id,id)`，精确 request-body nearest
使用 `(request_artifact_id,url_id,id)`。范围内 nearest 在单个候选+graph SQL
中合并左右两次 `LIMIT 1` probe，最多两条候选；epoch/horizon 外只做一次。最终 tie 只按绝对秒差和较早秒，
不承诺同秒最小 ID，不做全量 COUNT，也不回退到损坏候选之后的更远记录。

Timemap 已从全历史 Python 过滤改为 `(url_id,id)` ASC keyset + `limit+1`，cursor 同时校验 Unix 秒、Capture
ID 和 slot。lookup profile 只返回 count/min/max 聚合并验证 first/latest 与可选 nearest；temporal coverage
验证 cursor predecessor 和当前 keyset page 加一条 lookahead。两个 profile 都不在单次请求中加载完整历史。

Capture 表没有分区；EXPLAIN 验证的是普通复合 B-tree，不是 PG18 global index。

## 10. Hot/cold 与 PG18 benchmark

实际 CI 命令：

```text
rtk python3 local_experiments/persistence_hot_paths.py \
  --admin-url <dedicated-maintenance-DSN> \
  --profile ci \
  --output benchmark-results/persistence-hot-paths-pg18-ci-2026-08-14.json
```

报告不保存 DSN；随机 scratch database 在结束后 drop，残留计数为 0。profile 为 100k URL/digest、2 update
passes、80 lookups/position、2k TOAST、100k sequence calls × 3 trials/4 workers。

报告状态为 `ok`，SHA-256 为
`ea245917e38c25e44a2dc2208f069a460513ac35147214a0de8091d8e78d4b55`。

已据报告实施：

- hot/cold：每 attempt WAL -50.34%、update time -43.03%；即使 initial storage/insert 更贵，约 0.77 次
  attempt 在 storage+WAL 回本、2.63 次在时间回本，因此采用；
- XXH3 UUID：heap+identity index 相对 SHA-256 BYTEA -14.0%，约 -40.96 B/URL；
- replay：1、1k、100k Capture/URL 均为双 index probe，无 SeqScan；
- sequence：当时给 `artifacts/get_urls/post_urls` Identity 设 `CACHE 1024`；本轮 Artifact 改为
  packed locator 后删除其 Identity，GET/POST URL 的结论不变。

未据 CI 快档冻结：

- fillfactor：默认 HOT 仍很低，80/85/90 的最高值也仅 34.85%，全部 defer；
- LZ4：不改全局 `default_toast_compression`，真实 payload 分布尚未测；
- BRIN：不添加默认索引；
- autovacuum：不写固定参数；
- Artifact locator：CI 快档当时不足以单独证明其收益；后续 owner 已在明确接受无 FK、
  23-bit file 空间和位置不变代价后冻结实施。这是新契约，不应伪装成旧 benchmark 的结论。

这些数字来自内存可容纳的 CI 快档，只能作为相对决策证据。10M manual 档曾启动，但主机意外重启使其
中断；没有完整报告，重启日志也没有 orderly shutdown/OOM 证据，所以它不能算通过。超
`shared_buffers`、真实 TOAST、autovacuum 和大表维护档同样尚待规模验证。

## 11. Sequence 策略

中央 policy 明确：

```text
CACHE 1024: get_urls.id, post_urls.id
CACHE 1:    apex_domains, artifact_files, content_type_codes, crawl_plans,
            full_domains, human_labels, llm_jobs, proxy_endpoints,
            site_ai_packages, topic_page_labels, topic_term_candidates
no sequence: artifacts.id, get_captures.id, post_captures.id, sweep_state.id
```

`artifact_files` 的低速 sequence 可自然从 1 生成，ID 0 由一次性初始化器显式建立；
“从 1 生成”不等于“ID 必须为正”的持久契约。cache 允许 crash gap，不改变唯一性。
Proxy 是 SMALLINT lifetime ID，不能因吞吐方便而扩大 cache。

## 12. Public wire 切换

Capture ID 的 DB/Python 类型仍为 `BIGINT/int`，排序、索引、cursor 解码和 graph verifier 不改为字符串。
公开浏览器 JSON 中的 Capture identity 必须统一调用 central wire codec 输出 decimal string；JSON body 入口
只接受 canonical nonnegative decimal string；`"0"` 合法而 `"00"` 非法。前端类型、API client、
详情 URL、search/domain/archive/replay/
manifest/memento payload 与测试必须一起切换，禁止局部 number/string 双态兼容。

上一阶段源码与前端类型已完成 Capture wire 切换；本轮要求输入 codec 改为接受 0 的
canonical nonnegative 契约。Artifact packed ID 同样可超过 `2^53-1`，因此它的公开浏览器 JSON/API
identity 也必须改为 canonical nonnegative decimal string，不得经过 JavaScript `number`。普通 URL/domain
ID 和 Unix 秒仍为 number。旧的 7 files/36 tests 只证明上一阶段 Capture wire；新 Artifact wire 与
Capture 0 必须通过第 19 节的新回归。

## 13. last_error_kind 实施

`GetUrlErrorKind` 是冻结的 SMALLINT adapter；wire/API 仍输出稳定字符串。code 0..20 只能追加不能重排，
raw SQL code 21 会被 CHECK 拒绝。成功、operator retry 和 workflow reset 清空为 NULL；三个 transient requeue
outcome 不持久化。`suppression_reason` 保持自由文本。

## 14. Timeout、错误码与物理参数

### 14.1 Timeout

HTTP/Playwright requested/effective timeout 接受最大 165,600 秒，超过即拒绝；Playwright 转换为
165,600,000ms。默认 timeout 不因此变成 46h，host monotonic deadline 和 package budget 仍可进一步收紧。

### 14.2 last_error_kind

生产 inventory 已确认持久值域封闭：普通失败统一经过 normalize_error_kind，成功与人工重试只清空为
NULL；routing_indeterminate、rate_limited、platform_persistence_failed 只作为非持久 requeue 结果返回，
不写数据库。get_url_states.last_error_kind 因此改为 GetUrlErrorKind nullable SMALLINT adapter，初始
21 个 code 冻结且只能追加、不得重排或复用；列 CHECK 只接受 NULL 或这 21 个 code，raw SQL 非法值
fail closed；API/wire 继续输出原字符串。suppression_reason 不改。

这项变更已纳入本轮聚合实现与回归，不阻塞 Capture 核心改造。

### 14.3 物理参数

CI 快档已经足以选择 hot/cold 与三个高吞吐 sequence cache，但不足以选择 fillfactor、全局/列级 LZ4、
autovacuum 或 BRIN。这些选项保持数据库默认或不存在，而不是“忘记实施”。

## 15. 已执行验收记录

以下只登记 Artifact locator 本轮开始前实际运行的结果。它们是回归基线，不是当前未经重跑
的 schema、initializer、storage 或 wire 改动的通过证明：

| 命令/检查 | 结果 | 证据边界 |
|---|---|---|
| `rtk proxy pytest -q tests/integration/db/test_models.py` | 27 passed | ORM/migration结构与不分区静态契约 |
| `rtk proxy pytest -q tests/integration/db/test_schema_status.py` | 13 passed | 真实 PG18 隔离随机 test DB；含 reentrant reset/function/width/error-code drift；不是 live reset |
| Capture/ProjectSecond/config 定向 pytest 组 | 122 passed, 2 deselected | 默认选择；两个 integration marker 不计通过 |
| `pytest -q -m integration tests/integration/capture/test_id_persistence.py` | 2 passed | 真实 PostgreSQL Capture persistence integration |
| replay/archive/domain/search/artifact/human-label/smoke 定向组 | 129 passed | public-wire 最终 patch 前的 subsystem 记录；最终覆盖由下方全量回归给出 |
| `tests/unit/api/routes/test_capture_id_public_wire.py` 与相关后端 wire 回归 | passed，含 9 项新增 | 公开字段、path/query/filter/body 与 OpenAPI；纯后端，不含真实 PG |
| `rtk make test` | 5,981 collected；exit 0 | 最终全量 unit suite；Public Capture wire 聚合回归包含在内 |
| disposable PG18 integration suite | 18 passed，8 skipped | 7 项是需显式授权的 live-network smoke；1 项缺 Playwright Firefox binary，均已审计 |
| live app DSN schema/readiness integration | 2 passed | 使用正式 app credential 验证实时 schema/readiness |
| frontend Capture wire 全量 | 7 files / 36 tests passed；TypeScript + Vite production build passed | 最终合并树验证；Capture ID 不经 JS number |
| `rtk python3 -m compileall`（排除默认 Site-AI package 目录） | passed | 语法检查；刻意不在 package contract 禁止 cache 的目录生成 `.pyc` |
| `rtk git diff --check` | passed | 最终合并树 whitespace/error 检查 |
| `local-reset-schema ... BOOTSTRAP=true` | passed | live 直接重建为 `0001_fresh_schema`；内置 drift 全 ready，default package 0 |
| reset 后 live drift + catalog 核对 | passed | 23 张 public table、owner/relkind/constraint/index/cache、无 Capture FK/分区均符合 baseline |
| control latch 跨物理连接回归 | passed | reset 期间 poison 可见，成功后恢复且 epoch 增长；无遗留 advisory lock |
| data-role catalog proof + 恶意 wrapper canary | passed | membership options、`rolinherit` 与可执行函数面 fail closed；live data credential 通过同一证明 |
| `local-readiness` + `local-gate` | ready | schema/readiness summary 与 productization checks 全部通过 |
| `pg_lsclusters` | passed | PG18.6/5432 online；PG16/5433 down 且保留 |
| 新 dump checksum/TOC + 隔离 restore drill | passed | 26 张旧表、10 行、`0099_final_schema`；隔离库已删除 |
| PG18 CI benchmark | completed, scratch residue 0 | 报告路径与 SHA 已固化；仅为 CI 快档 |

Capture/ProjectSecond 默认选择的精确命令为：

```text
rtk python3 -m pytest -q \
  tests/unit/capture/test_identity.py \
  tests/unit/foundations/test_time.py \
  tests/integration/db/test_project_second.py \
  tests/unit/application/platform/test_config_validation.py \
  tests/integration/application/platform/test_runtime_settings.py \
  tests/integration/capture/test_id_persistence.py
```

## 16. 最终回归与尚待规模验证

上一阶段结果保留在第 15 节作为历史基线。本轮合并树已经重新完成定向、5,936 项
non-integration 全量、真实 PG18 integration、frontend test/build、live drift/readiness/gate 和
Artifact 三方哨兵验收，精确新结果见第 19.6 节。integration 的 8 个 skip 已逐项审计，未把它们
计为通过。

以下容量/运维验证尚待真实规模环境执行，不是本次 fresh schema 与代码功能发布门：

- 10M 人工 benchmark；
- 数据集超过 shared_buffers 的 lookup/update 对照；
- 真实 cookies/evidence TOAST 与 LZ4 对照；
- autovacuum/freeze/REINDEX 档；
- TB 级未分区表维护和恢复演练；
- TB 级或大数据量 restore drill（本轮只证明小型旧库备份可恢复）。

## 17. 已执行 Reset 与回退边界

用户确认 live 开发数据可丢失后，实际执行顺序为：

1. 再次核对目标为 PG18.6/5432 的 `aichiver`、零普通连接、零 advisory lock，并复核两份备份 SHA；
2. provision 共同 `NOLOGIN` owner、独立 app/data/control LOGIN、私有 control schema/latch 和 `0600`
   `.env.local`，凭据未写入提交或命令输出；
3. 在全局 exclusive advisory lease 与 data transaction fence 下执行显式 `local-reset-schema`；
4. bootstrap default package 0，验证 schema drift/readiness/productization gate；
5. 实时核对 owner、ACL、relkind、constraint、index、ProjectSecond、Capture storage 和 sequence cache；
6. 修复 SQLAlchemy raw control connection 未将 autocommit 传给 psycopg driver 的问题，增加跨物理连接回归，
   再次执行 fresh reset，证明 durable latch 从 `false → true → false` 且 epoch 严格增长。

Artifact packed locator 本轮又在同样的显式授权下执行了一次独立、可审计的发布序列：精确核对
`aichiver/public`、0 普通连接、0 advisory lock、0 prepared transaction 和新 whole-database dump；
先不带 bootstrap reset，证明 latch `false/5 → true/6` 且三个哨兵/pack 0 均不存在、readiness 因
maintenance 拒绝；随后单独 bootstrap，证明 ArtifactFile/Artifact/package 都为 0、latch 重开为
`false/7`。再次运行 bootstrap 只使维护 epoch 到 9，Artifact 0 `created_at`、三行、sequence 状态、
pack 0 mtime/内容/SHA 均未改变。

Fresh baseline 没有 downgrade。首写前代码回退仍要求销毁并重建 fresh 开发库；首写后 epoch、Capture ID、
Artifact 23/40 locator、Artifact/File 0、删除的列与无 FK graph 都不能靠普通 downgrade 恢复。
Artifact ID 就是物理位置，所以现有 Artifact 不得就地 relocation/repack；未来要增加该功能时
必须重新设计间接层和升级路径。PG16 回退是另一个需停写、核对端口和处理 PG18 新写入的
运维事件，不能自动执行。

## 18. 最终验收清单

### 18.1 上一阶段已实施并有定向证据

- [x] `PROJECT_EPOCH_UTC = 2026-08-01T00:00:00Z` 已冻结；
- [x] PG18 migration/readiness version gate；
- [x] ProjectSecond Python/SQL golden vectors与边界；
- [x] Capture 31/8/24 layout、duration++、回退、溢出与 46h timeout；
- [x] Capture 无 sequence、时间列、软删除列和 FK；
- [x] Proxy SMALLINT 全链路；
- [x] XXH3-128 UUID、完整 path 复核与 `original_url` 重建；
- [x] ORM/migration 平台时间点使用 ProjectSecond；
- [x] `get_urls/get_url_states` 热冷拆分与 21-code error adapter；
- [x] 当前 pure-ID Sweep 的 fast lane/marker/round 删除、lazy safe cursor；
- [x] nearest 有界双 probe、graph fail closed、Timemap keyset；
- [x] Capture 表未分区；
- [x] 上一阶段 Identity `CACHE 1024` 用于 artifacts/get_urls/post_urls；本轮删除 Artifact sequence；
- [x] 上一阶段曾暂缓 Artifact locator；该决定已被本轮 owner 指令取代；fillfactor/LZ4/BRIN/
  autovacuum 仍明确暂缓；
- [x] fresh-baseline 前 custom dump 已生成，SHA 与 TOC 已核对；
- [x] Public Capture decimal-string wire 已通过最终 API/frontend 聚合回归；
- [x] 最终全量 unit suite：5,981 collected，exit 0；
- [x] 最终 disposable PG18 integration：18 passed、8 skipped，skip 已逐项审计；
- [x] live app DSN schema/readiness integration：2 passed；
- [x] frontend 最终 7 files/36 tests 与 TypeScript/Vite production build 通过；
- [x] live local readiness/productization gate 与 reset 后 schema/catalog 核对通过；
- [x] 用户授权并完成 live `aichiver` fresh reset/bootstrap；
- [x] 新 custom dump restore drill（26 表、10 行、旧 revision，隔离库已清理）；
- [x] data-role membership/function-surface proof、恶意 wrapper canary 与 live credential proof 通过；
- [x] benchmark CI JSON 的最终路径与 SHA 已固化；
- [x] 最终 compileall、旧字段静态扫描与 `git diff --check` 通过。

### 18.2 尚待规模与运维证据

- [ ] 10M、超 shared_buffers、真实 TOAST、autovacuum 与大表运维 benchmark；

## 19. Artifact locator 本轮详细执行计划

本节是当前实施与验收 checklist。不提供旧 Artifact layout 的 migration/backfill/dual-read；项目未投产，
直接修改唯一 fresh baseline。某项只有在代码完成且对应证据实际通过后才能从 `[ ]` 改为
`[x]`。

### 19.1 Codec、schema 与约束

- [x] 增加中央 Artifact locator codec 与常量：`FILE_BITS=23`、`OFFSET_BITS=40`、
  `OFFSET_MASK=(1 << 40) - 1`；覆盖 ID 0、file 0/offset 1、file 1/offset 0 和 `2^63-1`
  golden vectors。
- [x] ORM 与 `0001_fresh_schema` 把 `artifacts` 收缩为
  `id BIGINT PK, created_at INTEGER NOT NULL, content_key UUID NOT NULL UNIQUE`；删除 `file_id`、
  `offset`、Artifact Identity/sequence 和 ArtifactFile FK。
- [x] 删除 GET/POST Capture `id > 0`、Proxy ID `1..32767`、Artifact `created_at >= 0`、
  `get_url_states.last_attempted_at >= 0` 和 `last_success_at >= 0` CHECK；不注册通用
  `_positive_id` 之类的主键校验。
- [x] 删除 `get_urls.full_domain_id`、`get_url_states.url_id`、`post_urls.full_domain_id`、
  `post_urls.request_content_type_code` 外键；保留它们的必要列、PK/identity UNIQUE 与查询索引。
- [x] 用 metadata/migration/catalog 定向测试证明上述列、sequence、FK 和 CHECK 精确存在/不存在，
  同时证明 PK、`content_key`/URL/domain/code UNIQUE、NOT NULL、Sweep singleton/cursor、
  error-code、rate-limit window 等实际语义约束没有被误删。

### 19.2 一次性、幂等且 durable 的项目初始化

- [x] standalone storage-aware bootstrap 在 exclusive maintenance scope 内运行，并用空内容
  advisory lock 串行化哨兵建立；安全解析 Artifact root 与 packfile 目录。reset 后未 bootstrap
  时 execution latch 保持关闭，只有完整成功后才 reopen，因此普通 writer 不能在初始化
  未闭合时进入。
- [x] 首次运行用 exclusive create 创建 `00000000000000000000.pack`，写入固定 NUL 字节，
  fsync 文件和父目录；随后在一个 DB 事务中建立
  `artifact_files(id=0,written_bytes=1)`、`artifacts(id=0,created_at=<DB ProjectSecond-now>,empty_content_key)` 以及现有
  default package 0。
- [x] 无 DB 哨兵时，崩溃重试可把 O_EXCL 后留下的 0-byte file 0 继续写成 NUL，或对
  精确 1-byte NUL file 0 继续完成尚未 commit 的 DB 阶段。已有 DB 哨兵时文件只读验证；
  哨兵却缺文件、首字节非 NUL、物理长度小于已 commit `written_bytes`、非普通文件、
  行内容不同或其他不一致状态均 fail closed；不覆盖、truncate 或修复性重写已初始化 pack 0。
- [x] 以 Artifact 0 首次 INSERT 的 `created_at` 记录 operational initialization time，但验证 Python
  codec、SQL function、migration 与 schema drift 仍全部使用固定 `2026-08-01T00:00:00Z`
  epoch。重跑 initializer 不更新 Artifact 0，因此不改写初始化时间。
- [x] 覆盖全新、成功重入、FS durable/DB commit 之间崩溃、并发初始化、文件丢失、
  字节/长度篡改和数据库行篡改的故障矩阵。

### 19.3 存储写入、读取与不变性

- [x] 在 Settings 配置加载以及所有 backend/writer 构造边界强制
  `0 < packfile_soft_limit < 2^40`；该设置在 runtime overlay 中只读，不存在运行时修改入口；
  不增加数据库 offset CHECK 或每次 append 的重复位宽分支。
- [x] 把 allocator 与 Artifact INSERT 改为直接以 `(file_id << 40) | offset` 产生 PK；file 0
  是普通当前 packfile；payload 能装入剩余 soft limit 时，第一个非空内容从 offset 1 写入，
  否则按普通 rollover 写入 file 1/offset 0；不为空内容执行 `reserved_bytes=max(1, logical_size)`，
  也不增加“首个非空 ID 必须为 1”的特殊分支。
- [x] 空 bytes 的常规 persistence 不执行 pack I/O，稳定命中 `content_key` 唯一行并返回
  Artifact 0；读取 Artifact 0 返回 `b""`，不把 padding byte 当成内容。
- [x] 所有存储、inventory、readiness、cleanup、replay 和 graph verifier 都允许
  ArtifactFile/Artifact 0，从 Artifact ID 解码 file/offset，不再读已删列或假定 ID 大于 0。
- [x] 不对 Artifact locator 提供 UPDATE/relocation/repack 路径；代码注释和存储契约明确指向
  未来的格式重设计，不预留当前写路径分支。
- [x] 23-bit file 空间只作为文档不变量：可编码 `0..2^23-1`、最多 `2^23` 个 ID；
  不增加 DB CHECK 或常规 allocator 上限分支。

### 19.4 消费者与 public wire

- [x] 修改 Capture persistence/reconciliation、Replay、archive/search/domain/manifest、Site-AI transaction/
  helper/RPC/tool schema、production oracle/ledger 和所有 fixture，使 Artifact 引用只依赖 packed ID。
- [x] 通用 ID validator 不再校验“大于 0”。只保留真正的位布局、参数范围、字节长度、
  timeout/容量和算法语义校验；不得顺手删除非 ID 的严格正值契约。
- [x] Capture public wire 改为严格 canonical nonnegative decimal string，覆盖 `"0"` 接受和
  `"00"`/符号/空白拒绝；Artifact public wire 与前端类型也改为不经 JavaScript `number` 的
  canonical nonnegative decimal string。

### 19.5 验收门与发布顺序

- [x] 定向 unit：locator 边界、ID 0、content-key dedupe、容量允许时首个非空 Artifact=1、
  soft-limit 触发 rollover 到 file 1/offset 0、不变位置、strict wire 和旧列/正数假设静态扫描通过。
- [x] 真实 PostgreSQL 定向集成：fresh migration/metadata/catalog、initializer 幂等与崩溃矩阵、
  并发空/非空 persistence、Capture graph/reconciliation 和 dangling-reference fail-closed 通过。
- [x] 重跑受影响的 replay/archive/search/domain/Site-AI/API 定向回归、全量 unit、disposable PG18
  integration 与 frontend test/build；记录实际 pass/fail/skip，不继承第 15 节的旧数字。
- [x] 运行 `git diff --check`、旧 `artifacts.file_id/offset`/Artifact sequence/正-ID 契约定向静态扫描、
  schema drift、local readiness 和 productization gate。
- [x] 只在精确核对 live 目标、连接数、备份与破坏性授权后重建 live fresh schema；然后在
  writer 启动前运行一次性 storage-aware initializer，并以 catalog + DB sentinel + pack 0 实体三方
  证据闭合最终 readiness。

### 19.6 本轮最终实测证据

| 验收面 | 2026-08-15 最终结果 |
|---|---|
| 定向 Artifact/schema/bootstrap | `test_db_bootstrap.py` 22 passed；`test_db_models.py` 27 passed；`test_schema_status.py` 28 passed；`test_sequence_policy.py` 3 passed；initializer 故障矩阵、locator/public-wire/consumer 定向组均 exit 0 |
| 普通实体 signed-ID 静态与边界回归 | URL/Domain/Apex/Job/Plan/Label/Proxy 接受对应 signed 全范围；package 0 仅作默认值、非默认流程排除 0；Capture/Artifact 0 合法；最终全文扫描只剩 locator、singleton、epoch、PID、容量等必要领域约束 |
| 全量 non-integration | 5,936 collected，单进程、exit 0；其中两个退休占位测试后来连同对应入口一并删除，本行仅记录当时运行快照 |
| 真实 PostgreSQL 18 integration | 29 collected：21 passed、8 skipped、exit 0；7 skip 为未授权 live-network，1 skip 为本机缺 Playwright Firefox binary。migrated `wa_test_*` base 与空 maintenance `wa_test_*` base 分离，避免 broker function-surface 测试继承 baseline 函数；全部 child/base DB、临时 role 和 broker role 已核对并删除 |
| Frontend | 7 files / 38 tests passed；TypeScript 与 Vite production build passed；Capture/Artifact 不经 JS number，普通 URL subject 支持 signed ID |
| 静态门 | 源码树外 `compileall`（排除默认 package 0）passed；`git diff --check` passed；旧 Artifact 分列/sequence、Capture 正数 CHECK 与普通实体正-ID 扫描无残余 |
| reset 前备份 | exact custom dump 68,191 bytes，SHA-256 `1d479748838138e81203343adad2e2c7225ca14f3a948a6b3bab1012c40f60f5`；TOC 含 control latch，隔离 restore 得到 23 张 public 表并核对旧 Artifact/latch 后清理 |
| reset 后 schema | PostgreSQL 18.6；`0001_fresh_schema`；fingerprint `e3adf9f09a7e40039f8da165e3a106b2e54905126ef837ff63a8c8a906e82076`；`artifacts` 只有 `id/created_at/content_key`；Artifact/Capture sequence 不存在；目标高频 FK/CHECK 不存在 |
| DB sentinel | `artifact_files(0,1)`、空 `artifacts.id=0`、active package 0 各恰好一行；empty content key 为 `00000000-0099-aa06-d301-4798d86001c3`；Artifact 0 `created_at=1273784`，幂等重入未改写 |
| pack 0 | 普通单链接 1-byte 文件，首字节 `00`，无 tail/orphan/invalid path；SHA-256 `6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d` |
| Live readiness | schema drift `ready`；`artifact_bootstrap.status=ready`；`storage.status=healthy`；`production_secret_configured=true`；productization gate status `ready` 且所有 checks 为 true |

唯一仍未完成的是第 18.2 节的真实规模/长期运维证据；它不改变本轮 fresh schema 与功能发布门的
通过结论。
