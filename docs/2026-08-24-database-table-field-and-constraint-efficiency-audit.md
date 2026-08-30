# Aichiver 数据库表、字段与约束极致效率审计

> **后续权威结论**：本审计是 2026-08-24 的设计证据与候选分析；最终取舍、用户覆盖决策和 2026-08-29 执行结果见
> [2026-08-27-maximal-schema-and-code-deletion-decisions.md](2026-08-27-maximal-schema-and-code-deletion-decisions.md) 与
> [2026-08-27-maximal-schema-and-code-deletion-execution-plan.md](2026-08-27-maximal-schema-and-code-deletion-execution-plan.md)。
> 其中 blacklist 已改为 apex-only FK 表，WP13 expression identity 因吞吐门失败已整项回滚；本文旧候选不得覆盖这些最终结论。
>
> 状态：设计审计完成；本轮只修改文档，不修改 fresh schema 或运行时代码  
> 基线日期：2026-08-24 JST  
> 审计对象：当前 dirty working tree  
> 数据库基线：PostgreSQL 18，唯一 `0001_fresh_schema`  
> 产品权威：`docs/requirements-and-framework.md`

本文从计算效率、存储效率、写放大、索引放大和并发正确性五个维度，逐表审查当前 24 张 public 表、13 个外键、60 个 CHECK、10 个显式 UNIQUE 和 14 个显式普通索引。

项目尚未投入运行，因此后续可以直接修改唯一 fresh schema，不需要 upgrade、backfill、双写或兼容读取。本轮只形成结论和实施顺序，避免与当前大规模 dirty-tree 重构交叉修改。

---

## 1. 结论摘要

### 1.1 不应把“删除全部外键和 constraint”当作主要优化

可以在 PostgreSQL 中物理删除全部外键，但在当前产品模型下，**不能再声称业务代码能保证全库逻辑准确**：

- Authoring LLM 获得正式项目数据库的完整 SQL、DML 和 DDL；
- accepted package 是 fully trusted code，可绕过标准 `ctx.db` 和业务 service；
- 运维人员也可以直接执行 SQL；
- 因而应用层只能保证“官方写路径”，不能约束所有合法的数据写入入口。

更重要的是：

- `FOREIGN KEY`、`CHECK` 和 `NOT NULL` 不在每行额外保存一份数据；删除它们基本不缩小 heap；
- `PRIMARY KEY` 和 `UNIQUE` 通常对应真实 B-tree，才会产生明显存储和写放大；
- 当前 GET/POST URL、Capture、Artifact 等最高频事实表上的大部分外键本来就已经删除；
- 剩余外键主要位于低频治理、workflow、frontend、plan 和 label 表，删除后的收益很小；
- 用显式父行锁、存在性检查、删除排序、周期完整性扫描来替代数据库外键，通常代码更多、CPU 更多、竞态面更大。

因此推荐的原则是：

1. 先删除没有查询消费者的巨大索引；
2. 再删除热表中的冗余缓存字段和额外 UPDATE；
3. 再删除没有运行时消费者的整张表；
4. 再压缩高基数事实表的字段宽度；
5. 最后才考虑低频外键和 CHECK 的微小 CPU 成本。

### 1.2 推荐表数量

当前为 24 张表。第一轮推荐直接收敛到 20 张：

- 删除 `proxy_endpoints`；
- 删除 `apex_sessions`；
- 将 `site_ai_frontend_registrations` 合并进 `site_ai_packages`；
- 将 `site_ai_frontend_release_retentions` 合并进 `site_ai_frontend_release_manifests`。

若确认 blacklist 不需要数据库运行时修改，可进一步把规则放入 Package 0 source/config，并删除 `url_blacklist_rules`，收敛到 19 张表。这是产品能力取舍，不应仅为减少表数自动执行。

若标签量足够大，后文建议可选新增一张极小的 `topic_label_provenances` codebook，把每条 label 重复的 provider/model/prompt 文本改成 2 字节 ID。采用它时表数会回升到 21 张（blacklist 也移入 source 时为 20 张），但总存储反而更小。**表数量不是优化目标；总 bytes、写放大、查询次数与并发正确性才是。**

### 1.3 最高收益项

按优先级排序：

1. 删除 `ix_get_captures_artifact_id_id`；
2. 删除 `ix_post_captures_response_artifact_id_id`；
3. 在持久数据库 benchmark 通过后，删除 GET/POST URL heap 中派生的 `path_digest`，改用表达式 UNIQUE 索引，每 URL 约省 16 字节；
4. 删除 `artifacts.created_at`；
5. 删除 `get_url_states.last_complete_get_capture_id`，但以统一状态行锁协议保留标签/Capture 并发语义；
6. 删除未接入运行流程的集中代理池和 apex session 两张表；
7. 删除 Capture 的 `proxy_endpoint_id`；
8. 将 Content-Type code 收缩为 `SMALLINT`，或把 response Content-Type/status 打包进一个 `INTEGER`，使 GET/POST Capture 行各缩小约 8 字节；
9. 删除 label blob 内重复的 schema version、可推导的 sample weight，并把 source 改成 SMALLINT code；标签量大时增加 provenance codebook；
10. 删除控制面通用时间和死统计、合并两张 frontend 附属表；
11. 只有真实 benchmark 证明值得时，才删除热表上由中央 codec/settlement 已保证的重复 CHECK；PK、UNIQUE、CAS 和 fail-closed 读取必须保留。

---

## 2. 审计方法与 PostgreSQL 18.6 实测

### 2.1 代码审计范围

主要核对：

- `migrations/versions/0001_fresh_schema.py`；
- `src/aichiver/db/models/**`；
- `src/aichiver/storage/shared.py`；
- `src/aichiver/capture/persistence/**`；
- `src/aichiver/replay/capture_lookup/**`；
- `src/aichiver/application/learning/**`；
- `src/aichiver/capture/escalation/**`；
- `src/aichiver/application/archive/**`；
- `src/aichiver/site_ai/runtime/frontend/**`；
- `src/aichiver/site_ai/runtime/settlement/**`；
- `src/aichiver/site_ai/workflow/**`；
- `src/aichiver/site_ai/extensions/blacklist.py`；
- 现行需求、持久化和重构文档。

字段不能只按“有没有直接属性读取”判断：某些字段虽然不展示，却参与 CAS、锁顺序、重启恢复、身份唯一性或 COMMIT unknown readback。本文将“可推导缓存”“持久同步事实”“纯诊断字段”分开处理。

### 2.2 临时表实测方法

在本机 PostgreSQL `18.6` 上建立只存在于测试会话中的临时表。大多数布局写入 500,000 行；包含较宽 feature/evidence varlena 的 label 布局写入 200,000 行；部分交替吞吐实验使用 300,000 行。随后读取 relation size 或执行多轮交替写入。数字包含 PostgreSQL heap page、line pointer、tuple header 和对齐开销，不包含 replica、备份和真实生产 TOAST/WAL 分布。

这些数字用于判断数量级和对齐台阶，不是对任意真实数据分布的精确预测。长 `path`、非 NULL `final_url_override`、NULL 比例、fillfactor 和索引页利用率都会改变绝对值。

### 2.3 代表性 heap 实测

| 布局 | 平均 relation bytes/row | 相对变化 |
|---|---:|---:|
| 当前 `artifacts(id, created_at, content_key)` | 60.244 | 基线 |
| 删除 `artifacts.created_at` | 52.183 | -8.061 |
| 当前代表性 `get_url_states` | 84.460 | 基线 |
| 删除 `last_complete_get_capture_id` | 76.562 | -7.898 |
| 再删除 `last_processing_success_at` | 76.562 | 无进一步对齐收益 |
| 当前代表性 GET Capture | 60.244 | 基线 |
| 只删除 `proxy_endpoint_id` | 60.244 | 无对齐收益 |
| `content_type_code SMALLINT` 且删除 proxy ID | 52.183 | -8.061 |
| packed `INTEGER response_meta` 且删除 proxy ID | 52.183 | -8.061 |
| 当前代表性 POST Capture | 68.272 | 基线 |
| `content_type_code SMALLINT` 且删除 proxy ID | 60.244 | -8.028 |
| packed `INTEGER response_meta` 且删除 proxy ID | 60.244 | -8.028 |
| 当前代表性 `post_urls` | 93.094 | 基线 |
| 只把 request Content-Type code 改为 SMALLINT | 93.094 | 无 heap 对齐收益 |
| POST URL 删除落库 digest，改表达式 identity（SMALLINT CT） | 76.562 | -16.532 |
| 当前 GET URL identity | 84.460 | 基线 |
| GET URL 删除落库 digest，改表达式 identity | 68.272 | -16.188 |
| 把 scheme 移入单独 origin identity | 84.460 | 无收益 |
| 当前代表性 `topic_page_labels` | 303.432 | 基线 |
| 无损删除重复字段并将 source 改 SMALLINT | 292.577 | -10.855 |
| 再使用 provenance codebook | 248.259 | -55.173 |
| 再将 confidence 量化为 SMALLINT | 240.968 | -62.464 |

结论：字段删除必须按真实 tuple 对齐实测。删除 2 字节字段不一定减少任何 page；而删除一个 4 字节字段可能跨越 8 字节对齐台阶。

### 2.4 代表性 B-tree 实测

| 索引布局 | 平均 relation bytes/row |
|---|---:|
| `(artifact_id, id)` | 31.539 |
| `(url_id, id)` | 31.572 |
| `(request_artifact_id, url_id, id)` | 40.616 |
| `(response_artifact_id, id)` | 31.539 |
| POST URL identity，Content-Type code 为 INTEGER | 49.709 |
| POST URL identity，Content-Type code 为 SMALLINT | 40.665 |
| GET URL combined-hash expression identity | 40.665 |
| POST URL combined-hash expression identity + SMALLINT CT | 40.665 |
| label authority，`source_kind VARCHAR` | 36.061 |
| label authority，`source_code SMALLINT` | 31.572 |

因此，对 100,000,000,000 行 Capture 而言，一个没有查询消费者的 `(artifact_id, id)` B-tree 约为 3.15 TB 量级，还不包括 replica 和备份。它远比删除全部低频外键更值得优先处理。

### 2.5 代表性计算开销实测

- URL combined-hash 表达式索引与落库 UUID digest 做 6 轮交替、每轮 300,000 行插入：约 917,687 对 971,361 rows/s，表达式方案在纯内存临时表中约慢 5.5%；其 heap 每行少约 16 字节，持久 I/O 下必须重新测量总吞吐与 WAL。
- 数据库内 SHA-256/128 表达式在一轮 500,000 行测试中约为 475,843 rows/s，而预先提供落库 digest 约为 653,500 rows/s；不作为默认计算/存储折中。
- `get_url_states` 五个简单 CHECK 与无 CHECK 做 8 轮 300,000 行 bulk UPDATE：约 388,768 对 406,029 rows/s，synthetic 差距约 4.3% 且方差较大。这个结果只说明 CHECK 可能有小幅热路径成本，不能证明应删除低频表约束，也不能替代真实 selective-update/WAL benchmark。
- 当前 label authority query 使用 `CASE(source_kind='human')`，现有字符串 authority index不能提供完整排序；500,000 行代表性全量 authority 查询约 130.429 ms。改为有序 `source_code SMALLINT DESC` 与匹配索引后约 99.377 ms，约快 23.8%，同时 index 从 36.061 降为 31.572 bytes/row。

---

## 3. 逐表结论

| 表 | 结论 | 推荐变化 | 原因 |
|---|---|---|---|
| `apex_rate_limit_windows` | 保留并压缩 | 删除 `window_started_at`；`duration_ns BIGINT` 改为 `duration_seconds INTEGER` | PostgreSQL backend 已强制整秒；start 可由 end-duration 推导 |
| `artifact_files` | 保留 | 不变 | 保存数据库已提交的 packfile tail，是多写者和 crash recovery 的必要事实 |
| `content_type_codes` | 保留并压缩引用 | 可选 SMALLINT ID；若不接受 32,767 上限则保留 INTEGER并打包 Capture response metadata | codebook 避免 Capture 重复长文本；唯一约束负责并发 get-or-create |
| `proxy_endpoints` | 推荐整表删除 | 保留显式 `proxy_url`，删除集中池 DB 状态 | 当前 working tree 无 `ProxyPool` 运行时实例，表只被 readiness 自我诊断读取 |
| `site_ai_packages` | 保留并合并 frontend | 删除通用时间；加入 nullable current frontend name/root | package current commit/activity 是核心治理事实；合并可少一表一 join |
| `url_blacklist_rules` | 精简或条件删除 | 至少删除 enabled/时间；避免每次 route 全表查询 | supported adapter 只有 add/remove，没有 disable；当前查询路径计算低效 |
| `site_ai_frontend_registrations` | 删除并合并 | 字段进入 `site_ai_packages` | 一 package 最多一个 current registration，天然一对一 |
| `site_ai_frontend_release_manifests` | 保留并吸收 retention | 增加 nullable `superseded_until` | revision identity 和保留截止可在同一行读取/清理 |
| `site_ai_frontend_release_retentions` | 删除并合并 | 字段进入 manifest | 当前是一对一可选附属行，额外 PK/FK/join 不划算 |
| `sweep_state` | 保留 | 不变 | cursor、tail、round、policy 是 coordinator restart 的完整 durable baseline |
| `topic_term_candidates` | 保留并精简 | 删除 `created_at`，最新排序改为 `id DESC` | candidate/approval/evidence 有消费者；时间本身不返回，sequence ID 已给稳定顺序 |
| `topic_keyword_matcher_state` | 保留 | 不与 sweep 合并 | 独立 generation 避免 matcher 更新和高频 sweep checkpoint 假冲突 |
| `apex_domains` | 大幅精简 | 删除死统计、seen scheme、通用时间 | 保留 hostname/status/current/pending/waiting；后者是 workflow/delete fence |
| `artifacts` | 保留并压缩 | 删除 `created_at` | 生产代码只使用 id/content_key；实测约省 8.061 bytes/Artifact |
| `apex_sessions` | 推荐整表删除 | 删除旧 store/session 机制 | 当前无生产调用者；package 可直接管理 cookie/browser/resource 状态 |
| `crawl_plans` | 保留并精简 | 删除通用时间；last_run/error 为可选诊断 | identity、due time、version、token、failure count 是调度/CAS 必要事实 |
| `full_domains` | 保留 | 不变 | 避免每 URL 重复 hostname；identity UNIQUE 必须保留 |
| `llm_jobs` | 保留并精简 | 删除通用时间，保留其余状态/claim/activation 字段 | durable workflow、claim epoch、publication predecessor 均不可推导 |
| `get_urls` | 保留并压缩 | 不拆 origin；持久 benchmark 通过后删除 heap `path_digest`，改表达式 UNIQUE identity | `path_digest` 完全由 path 派生；代表性 heap 约省 16.188 bytes/URL |
| `get_url_states` | 保留并消除缓存写放大 | 删除 latest Capture pointer；热 CHECK 可定向简化 | URL/state split 仍合理；pointer 可由 Capture index 推导 |
| `post_urls` | 保留并压缩 | 同样删除 heap digest；按 CT 方案确定 request code 宽度 | POST endpoint/request dialect identity 必须持久化；表达式索引仍需支持“不带 request CT 的 path 查询” |
| `get_captures` | 保留并压缩 | 删 proxy ID、收缩 CT code、删无用 Artifact 反向索引 | Capture 本体必要，但当前有明显行和索引放大 |
| `post_captures` | 保留并压缩 | 同上；保留 request-Artifact 查询索引 | request body identity 参与 POST replay；response 反向索引没有消费者 |
| `topic_page_labels` | 保留并压缩 | 删除重复 schema/sample；source 改 SMALLINT；大规模时增加 provenance codebook | immutable X、人工/LLM provenance、history/authority 保留，但当前物理表示有重复 |

---

## 4. 高优先级结构优化

### 4.1 删除两个无在线消费者的 Capture 反向索引

删除：

```text
ix_get_captures_artifact_id_id
ix_post_captures_response_artifact_id_id
```

代码当前从以下方向查询 Capture：

- capture ID；
- URL ID + Capture ID；
- POST request Artifact + URL + Capture ID；
- 然后通过 Capture 中的 Artifact ID join `artifacts` 主键。

没有运行时查询从 GET response Artifact 反查所有 Capture，也没有从 POST response Artifact 反查所有 Capture。graph verifier 可以批量收集引用并按 Artifact PK 检查，不需要这两个索引。

保留：

```text
ix_get_captures_url_id
ix_post_captures_url_id
ix_post_captures_request_artifact_url
```

其中 POST request composite index服务：

- 同 URL、同 request body 的最近 Capture 查找；
- nearest POST replay；
- 相同请求的 archive no-op 判断。

不能把所有 Artifact 相关索引一起删除。

### 4.2 删除 `artifacts.created_at`

`store_artifact()` 只写：

```text
id
content_key
```

Artifact 的物理位置由 packed ID 表示；创建时间没有查询、回放、清理、排序、恢复或审计消费者。Capture ID 已编码完成时间，Artifact 自身也可能被多次复用，因此单一 created time 没有可靠业务语义。

实测删除后 heap 约从 60.244 降为 52.183 bytes/row。

### 4.3 删除 `get_url_states.last_complete_get_capture_id`

该字段当前保存：

```sql
MAX(get_captures.id) WHERE url_id = ?
```

数据库已有：

```text
get_captures(url_id, id)
```

因此读取可改为：

```sql
SELECT id
FROM get_captures
WHERE url_id = :url_id
ORDER BY id DESC
LIMIT 1
```

批量 review/term-mining 使用 `DISTINCT ON (url_id)`、lateral join 或先选 URL ID 集合再聚合。

主要收益不只是约 7.9 bytes/URL，而是删除每次 GET Capture 后对 `get_url_states` 的额外 UPDATE：

- 少一次索引查找和 heap update；
- 少一份 WAL；
- 少一个 dead tuple；
- 降低 state row 锁竞争；
- 减少 autovacuum 压力；
- Capture append 不再改写 URL 热状态。

#### 必须保留的并发语义

当前页面标签路径会锁 `get_url_states`，再比较 observed Capture ID，防止用户基于旧页面证据写标签。直接删除 pointer 而不替换锁协议会产生竞态。

推荐协议：

```text
GET Capture writer
  -> SELECT get_url_states row FOR UPDATE
  -> INSERT Capture
  -> 不更新任何 latest pointer
  -> COMMIT

Page label writer
  -> SELECT get_url_states row FOR UPDATE
  -> SELECT latest Capture ID FROM get_captures(url_id,id)
  -> 与 observed Capture ID 比较
  -> 不一致则拒绝
  -> 写 label / score projection
  -> COMMIT
```

两条路径锁同一 state row，因此先获得锁者定义事务顺序；既保留 stale-evidence CAS，又消除缓存字段和持续改写。

### 4.4 删除集中代理池和 apex session

当前 working tree 中：

- `ApexSessionStore` 没有生产调用者；
- `ProxyPool` 没有运行时实例化；
- `proxy_endpoints` 只被自身 pool 模块和 readiness status 读取；
- readiness 只能证明表中有行，不能证明请求实际使用这些 endpoint；
- public archive API 支持直接传 `proxy_url`，但不传数据库 endpoint ID；
- package 本来就是 fully trusted，可自行保存 cookie、浏览器状态和代理配置。

因此推荐删除：

```text
proxy_endpoints
apex_sessions
GetCapture.proxy_endpoint_id
PostCapture.proxy_endpoint_id
集中 ProxyPool/ApexSessionStore/readiness 代码
```

保留：

```text
ArchiveService/HTTP transport 的显式 proxy_url
```

若未来确实实现集中代理池，再按真实运行流程建立最小 schema，而不是保留一套未接入的数据模型。

若暂时决定保留 `proxy_endpoints`，最小字段应只有：

```text
id
proxy_url
enabled
health
weight
cooldown_until
last_used_at
```

仍可直接删除：

```text
label
success_count
failure_count
created_at
updated_at
```

`success_count/failure_count` 仅累加统计，不参与选择或 readiness；`label` 没有生产消费者。

### 4.5 Content-Type code 收缩

当前 codebook、POST URL 和 Capture 的 Content-Type code 都是 `INTEGER`。有两个互斥方案。

#### 方案 A：全库 SMALLINT code

把 `content_type_codes.id` 及所有引用改为 `SMALLINT`，最多保存 32,767 个 canonical identity。

与删除 `proxy_endpoint_id` 组合后：

- GET Capture 约省 8.061 bytes/row；
- POST Capture 约省 8.028 bytes/row；
- `post_urls` heap 因 tuple 对齐没有缩小；
- 但 POST URL identity UNIQUE index 实测由 49.709 降到 40.665 bytes/row，约省 9.044 bytes/POST URL。

这个上限也能防止远端通过不断变化的 Content-Type 参数无限放大 codebook。达到上限时必须 fail closed，并要求 operator 扩容或修正规范化策略，不能循环复用 code。

#### 方案 B：保留 INTEGER codebook，打包 Capture response metadata

若产品不接受 32,767 上限，保留 `INTEGER` codebook ID 和 `post_urls.request_content_type_code`，只把 Capture 的 response Content-Type code 与 HTTP status 打包成一个 signed `INTEGER`：

- 低 10 bit 保存 `0/100..599` status；
- 高 21 bit 保存 Content-Type code；
- code 上限约 2,097,151；
- GET/POST Capture 的代表性 heap 与方案 A 相同，分别为 52.183 和 60.244 bytes/row。

代价是统一 bit codec、bit-shift join、row decode 和更多边界测试；POST URL identity index也得不到 SMALLINT 的约 9 bytes/row 收益。

纯存储和实现简单性上，方案 A 更优；只有在 32,767 个 canonical identity 被证明是实质产品限制时才采用方案 B。

### 4.6 删除 URL heap 中派生的 `path_digest`

当前 GET/POST URL 每行同时保存：

```text
path_digest = XXH3-128(path UTF-8)
path = exact canonical request target
```

所有 identity lookup 在摘要命中后仍比较 exact `path`，因此 digest 不是独立业务事实，而是固定宽度索引加速器。此前 persistence benchmark 只比较了“落库 XXH3-128 UUID”与“落库 SHA-256 BYTEA”，所以正确选择了较小更快的 XXH3；本轮增加的是第三种布局：**摘要不落 heap，只在 UNIQUE expression index 中计算。**

PostgreSQL 18 的 virtual generated column 不能建立索引，因此不能用“virtual digest column + UNIQUE”。可定义一个 schema-owned immutable helper：

```text
aichiver_url_path_digest(path)
  = int8send(hashtextextended(path, 0))
    || int8send(hashtextextended(path, 1))
```

然后建立：

```text
GET  UNIQUE(full_domain_id, is_https, aichiver_url_path_digest(path))
POST UNIQUE(full_domain_id, is_https, aichiver_url_path_digest(path),
            request_content_type_code)
```

把 request Content-Type 放在 digest 之后很重要：`post_urls_for_identity()` 会按 host/scheme/path 枚举全部 POST request dialect，不能要求查询先知道 request Content-Type。合并成一个 16-byte expression 还能避免两个 BIGINT expression 后追加 SMALLINT 时的 B-tree 对齐膨胀。

所有读取、冲突 readback 和 graph verification 仍必须同时检查：

```text
path = :exact_path
```

两次 seeded `hashtextextended` 只是数据库本地的非密码学摘要，不应被宣传为外部稳定 ID或密码学承诺。不同 exact path 若发生摘要碰撞，应 fail closed；这与当前 XXH3-128 UNIQUE accelerator 的碰撞行为相同。该表达式还必须纳入 schema fingerprint；PostgreSQL major-version 变化时按不稳定内部 hash 处理并重建索引，不能把结果写入外部协议。

代表性结果：

- GET URL heap：84.460 → 68.272 bytes/row，约省 16.188；identity index 仍约 40.665 bytes/row；
- POST URL heap：93.094 → 76.562 bytes/row，约省 16.532；combined expression + SMALLINT CT index 仍约 40.665 bytes/row；
- combined expression 与落库 UUID digest 做 6 轮交替插入：917,687 对 971,361 rows/s，临时内存表约慢 5.5%；
- SHA-256/128 expression 在代表性单轮测试约慢 27%，不作为默认折中。

因此该项是**强存储候选但不是无条件 P0**。持久数据库中更窄的 heap、cache footprint 和 WAL 可能抵消 expression CPU；只有在相同真实 path 分布、索引、并发和 durable WAL 下 benchmark 后实施。若目标明确偏向纯 CPU 且 URL 总量有限，保留当前落库 XXH3 UUID 更合理。

删除后可移除 URL identity 专用的 `path_digest()`/UUID 字段与相关测试，但 `xxhash` 依赖仍由 Artifact content identity 使用，不能从项目依赖中整体删除。

### 4.7 无损压缩 `topic_page_labels`

label 表必须保留 append-only X/Y、authority history、人工/LLM provenance 与真实创建时间；但当前行中有两个可严格推导字段：

1. `feature_schema_version` 已存在于 `feature_blob` header，decoder 已解析并验证；删除独立列和等值 CHECK，API 从 decoded vector 返回版本。
2. `sample_weight` 当前严格等于：

```text
human -> 1.0
llm   -> confidence
```

应由一个共享 helper 在训练、payload 和 reward projection 时推导，删除独立 DOUBLE PRECISION 和 CHECK。

同时把 `source_kind VARCHAR(8)` 改为现有 coded-enum 风格的 `SMALLINT`，分配可直接表达 authority 的顺序，例如 `human=2, llm=1`。authority query 随之从：

```text
ORDER BY CASE WHEN source_kind='human' THEN 1 ELSE 0 END DESC,
         created_at DESC, id DESC
```

改为：

```text
ORDER BY source_code DESC, created_at DESC, id DESC
```

对应索引改为：

```text
(url_id, source_code DESC, created_at DESC, id DESC)
```

当前字符串索引不能满足 CASE 排序：500,000 行代表性全量 authority query 会使用 history index再 incremental sort，约 130.429 ms。匹配的 SMALLINT authority index 直接提供顺序，约 99.377 ms，约快 23.8%；index 同时从 36.061 降到 31.572 bytes/row。

若 label 数量大，再增加极小 codebook：

```text
topic_label_provenances(
  id SMALLINT PRIMARY KEY,
  source_code SMALLINT,
  provider,
  model,
  prompt_version,
  UNIQUE(source_code, provider, model, prompt_version)
)
```

label row 保留 `source_code` 以让 human-first authority query 无 join 排序，同时保存 `provenance_id` 用于展示与审计；decoder/graph verifier检查两者一致。该低频 FK/UNIQUE 应保留，因为它把重复宽文本变成真实共享 identity，而不是为了减少 constraint 数量重写并发 get-or-create。

代表性 200,000 行、相同 feature/evidence 数据：

| 布局 | bytes/label | 相对当前 |
|---|---:|---:|
| 当前 | 303.432 | 基线 |
| 删除重复 schema/sample，source 改 SMALLINT | 292.577 | -10.855 |
| 再使用 provenance codebook ID | 248.259 | -55.173 |
| 再把 confidence 量化为 SMALLINT | 240.968 | -62.464 |

前三行是语义无损方案；codebook 自身的少量 rows/index 未计入表格，真实验收必须一并计算。最后一行会把 confidence 量化，例如 scale 10,000，属于模型输入精度的产品取舍，不能在没有质量评估时自动实施。

`reason_codes_json/evidence_json` 当前只整体写入和整体读取，理论上还可合并为 versioned bounded binary decision blob，进一步消除 JSONB key 重复；但这会增加 codec、迁移可读性和调试成本，先保留，只有真实 label 规模证明它成为主要空间项时再做。

### 4.8 其余显式索引审计

索引结论分三类：

1. 第 4.1 节两个 response-Artifact 反向索引没有在线查询消费者，直接删除。
2. 当前 label authority index有 `url_id` 前缀过滤价值，但不能满足 `CASE(human-first)` 的排序；它应按第 4.7 节被有序 SMALLINT authority index替换，而不是原样保留。
3. 其余显式索引均有实际查询或删除/fence 消费者：frontend manifest package lookup/prune、approved term matcher、apex current/pending package usage、LLM job apex/target workflow、Capture URL history、POST exact request-body replay、label history/recent。

不要按“看起来重复”批量删除第三类索引。URL digest 改造是替换 identity UNIQUE index 的表达式，不是再新增一份索引。

---

## 5. 可直接删除的字段

### 5.1 高置信度删除

| 表 | 字段 | 当前作用 | 结论 |
|---|---|---|---|
| `artifacts` | `created_at` | 无生产读取 | 删除，P0 |
| `apex_domains` | `crawl_count` | 没有写入者，API 展示默认值 | 删除 |
| `apex_domains` | `success_count` | 没有写入者，API 展示默认值 | 删除 |
| `apex_domains` | `failure_count` | 没有写入者，API 展示默认值 | 删除 |
| `apex_domains` | `seen_http` | 只在 URL 创建时置位并由 API 展示 | 删除或查询时推导 |
| `apex_domains` | `seen_https` | 同上 | 删除或查询时推导 |
| `apex_domains` | `created_at/updated_at` | 无调度/恢复语义 | 删除 |
| `site_ai_packages` | `created_at/updated_at` | console 展示 | 删除 |
| `llm_jobs` | `created_at/updated_at` | console 展示；状态/ID 已足够 | 删除 |
| `url_blacklist_rules` | `created_at/updated_at` | 无读取 | 删除 |
| `url_blacklist_rules` | `enabled` | supported adapter 从不设 False，remove 为硬删除 | 删除，除非要保留直接 SQL 临时禁用 |
| `crawl_plans` | `created_at/updated_at` | operator 展示 | 删除 |
| `topic_term_candidates` | `created_at` | 只用于候选列表排序，不出现在 payload | 删除并改用 `id DESC`；代表性 varlena 行实测 heap 几乎不变，主要收益是简化 |
| `topic_page_labels` | `feature_schema_version` | 与 `feature_blob` header 重复 | 删除，由 decoder 返回版本 |
| `topic_page_labels` | `sample_weight` | 可由 source/confidence 精确推导 | 删除，用共享 helper 计算 |
| `get_url_states` | `last_complete_get_capture_id` | 可推导缓存和写放大 | 按第 4.3 节协议删除 |
| `get_captures` | `proxy_endpoint_id` | 当前生产入口不生成有效 endpoint provenance | 随集中代理池删除 |
| `post_captures` | `proxy_endpoint_id` | 同上 | 删除 |
| `apex_rate_limit_windows` | `window_started_at` | 可由 end-duration 推导 | 删除 |

整表删除后自然消失：

- `proxy_endpoints` 的所有字段；
- `apex_sessions` 的所有字段；
- frontend registration/retention 两表的独立 identity、时间和 FK。

### 5.2 `apex_sessions.flags_json` 即使保留表也应删除

该字段只在 `ApexSessionStore.load()` 中读取到内存，再在 `save()` 中原样写回。当前没有任何代码根据 flag 做选择，也没有任何写入逻辑建立 flag。它是纯 pass-through 死字段。

### 5.3 可选删除，但不是首轮存储收益

| 字段 | 判断 |
|---|---|
| `get_url_states.last_processing_success_at` | 仅服务 UI/CLI 的“最后成功”和 ever-processed 统计；不参与调度。删除后代表性 tuple 未进一步缩小，先按产品展示需求决定 |
| `crawl_plans.last_run_at` | 不参与 due selection/CAS；是持久诊断，可改用日志，但表规模很小 |
| `crawl_plans.last_error` | 不参与调度，仅诊断；可改用结构化日志，删除会简化 settlement shape |
| GET/POST URL `path_digest` | 完全可由 path 推导；表达式索引约省 16 bytes/URL，但临时表插入约慢 5.5%，按第 4.6 节通过 durable benchmark 后删除 |
| label `provider/model/prompt_version` | 不丢失 provenance，而是以 `provenance_id` 取代重复文本；label 量足够大时实施 |
| label `confidence DOUBLE PRECISION` | 可量化为 SMALLINT 进一步省约 7.3 bytes/label，但会改变精度，必须做模型质量取舍 |

---

## 6. Frontend 表合并

### 6.1 Current registration 合入 package

在 `site_ai_packages` 增加：

```text
frontend_registered_name NULL
frontend_static_root NULL
```

约束：

```text
两列同时 NULL 或同时非 NULL
非 NULL frontend_registered_name 全局唯一
```

删除：

```text
site_ai_frontend_registrations
```

收益：

- current frontend name lookup 少一次 join；
- package activation/currentness 在同一行结算；
- package delete 不再额外删除一对一 row；
- 去掉一张表、一个 PK、一个 FK 和一个 UNIQUE index owner。

package 行数量很小，增加两个 nullable text 字段的绝对成本可忽略。

### 6.2 Retention 合入 manifest

在 `site_ai_frontend_release_manifests` 增加：

```text
superseded_until NULL
```

删除：

```text
site_ai_frontend_release_retentions
```

immutable identity 仍由：

```text
package_id
package_revision
source_revision
registered_name
static_root
```

组成；只允许更新 `superseded_until`。这会让“identity immutable、retention mutable”从物理分表改成同一行的字段所有权规则，但可删除一次 outer join、附属 PK/FK 和额外 tuple。

这属于低频控制面优化，优先级低于 Capture/index 改造。

---

## 7. Blacklist 的计算效率

Package 0 router 当前对每个 URL 调用 `ctx.url_blacklist.matches(url)`；adapter 每次从数据库读取全部 enabled rules，再在 Python 逐条规范化和匹配。

这比 blacklist 表本身的存储更值得优化。

### 方案 A：保留运行时可变规则

保留精简表：

```text
id
kind
pattern
```

要求：

- add 建立规范化 row；
- remove 硬删除；
- host/coordinator 持有 immutable compiled snapshot；
- mutation 后增加 generation 或显式使缓存失效；
- route 不再每 URL 读取全表和重复 compile glob/normalization。

若增加 generation，应是单行或进程通知事实，不要给每条规则增加 updated_at。

### 方案 B：规则属于 Package 0 source

把规则放在 `scripts/site_packages/0/` 的 source/config 中，随应用部署加载，删除 `url_blacklist_rules` 和数据库调用。

这最省计算和存储，但失去不部署代码即可运行时 add/remove 的能力。只有在确认该能力不属于产品定义时采用。

---

## 8. Rate-limit 表压缩

当前持久行：

```text
apex_hostname
duration_ns
window_started_at
window_ends_at
used_cost
```

PostgreSQL throttle 实现已经拒绝小于一秒或非整秒 duration，因此推荐：

```text
apex_hostname
duration_seconds INTEGER
window_ends_at
used_cost
PRIMARY KEY(apex_hostname, duration_seconds)
```

当前窗口开始时间可由：

```text
window_ends_at - duration_seconds
```

推导；新窗口 start 就是数据库 now，不需要持久化。

更激进的后续方案是每 apex 一行，使用有界数组/紧凑结构保存全部窗口，从而一次 request 只 update 一行而不是三个窗口行。但这会增加编码、CAS、部分更新和可观测复杂度，应先对真实 rate-limit 吞吐做 benchmark，不能仅为减少表行自动实施。

继续使用 `apex_hostname` 而不是强制 apex ID：throttle 支持在 apex 尚未进入平台域名表前直接按 canonical hostname 限速，且 hostname 是真实稳定 identity。

---

## 9. 外键审计

### 9.1 当前事实

当前 fresh migration 有 13 个外键。高频事实表已经主动删除了：

- Capture → URL/Artifact/Content-Type/Proxy；
- GET/POST URL → FullDomain；
- GET state → GET URL；
- POST URL → request Content-Type；
- Artifact → ArtifactFile。

剩余外键集中于：

- frontend current/release/retention；
- apex current/pending package；
- apex session；
- crawl plan；
- full domain；
- LLM job；
- topic page label。

按本文删除/合并四张表后，默认剩余外键约为 9 个。若为大规模 label 新增 provenance codebook，可再增加一条低频 label → provenance FK；它以极小 lookup 表换取每条 label 数十字节的重复文本删除，不能因“外键数回升”而否决。

### 9.2 推荐保留的 9 个外键

1. frontend manifest → package；
2. apex current package → package；
3. apex pending package → package；
4. crawl plan → package；
5. crawl plan optional apex → apex；
6. full domain → apex；
7. LLM job → apex；
8. LLM job target → package；
9. topic page label → GET URL。

理由：

- 它们都不在 Capture/Artifact 的最高频 append path；
- parent identity 本来有 PK index；
- orphan 会破坏 package delete、workflow settlement、scheduler 或 label authority；
- 删除后还要写同等甚至更重的锁和删除验证；
- 不会获得 heap 存储收益。

### 9.3 若坚持删除全部外键

可以实施，但产品语义必须改写为：

> 平台只保证官方 writer path；任意 Authoring/package/direct SQL 可以制造 orphan。读取者发现 orphan 时 fail closed；周期 audit 只报告，不自动猜测修复。

官方写路径至少需要：

1. 插入 child 前按稳定顺序锁定并确认 parent；
2. 删除 parent 前锁定全部受支持 binder，并查询所有 child；
3. 明确 child-before-parent 删除顺序；
4. 禁止依赖 cascade/restrict error 作为遗漏引用的最后保护；
5. graph verifier 覆盖每个跨表引用；
6. 并发插入/删除、rollback、COMMIT unknown、ACK loss 测试；
7. deep audit 报告 orphan；
8. 所有读取路径对缺失 parent fail closed。

这不是“更少 constraint 的更高效实现”，而是把 PostgreSQL 内建机制重写成更复杂的应用协议。除非真实 benchmark 证明某一个具体 FK 成为瓶颈，否则不推荐。

---

## 10. UNIQUE、PK、NOT NULL 与 CHECK 边界

### 10.1 绝对不能删除的 PK/UNIQUE

保留：

- 所有实体 PK；
- `content_type_codes.name`；
- `artifacts.content_key`；
- `apex_domains.apex_hostname`；
- `full_domains(apex_domain_id, subdomain)`；
- GET URL identity；
- POST URL identity；
- crawl-plan logical identity；
- topic term identity；
- current frontend name；
- proxy URL identity，若 proxy 表被保留；
- topic-label provenance identity，若启用可选 codebook。

这些约束不是普通输入校验，而是并发 identity coordinator。进程内缓存或：

```text
SELECT -> 没有 -> INSERT
```

不能替代它们。正确模式仍是：

```text
INSERT ... ON CONFLICT
```

并由数据库 UNIQUE 决定唯一赢家。

删除 UNIQUE 再用 advisory lock 或 SERIALIZABLE 模拟，通常更慢、更复杂且更容易遗漏调用者。

### 10.2 NOT NULL

必需事实继续使用 NOT NULL。它没有每行额外存储成本，还能：

- 尽早拒绝不完整 row；
- 让查询规划器知道 nullability；
- 减少每个读取者重复判断；
- 防止 arbitrary SQL 写入半成品状态。

不要为了减少“constraint 数量”把 required column 全部改成 nullable。

### 10.3 建议保留的低频跨字段 CHECK

保留能描述 durable state shape、并且任意单字段类型无法表达的约束：

- Package 0/current commit/active shape；
- LLM job operation/state/candidate/claim/activation predecessor shape；
- sweep singleton、cursor/tail/round/policy shape；
- crawl-plan interval/version/failure/token shape；
- frontend pair和 retention shape；
- rate-window duration/end/cost shape；
- topic label blob size、confidence、source/provenance shape；feature schema 与 sample weight 按第 4.7 节删除重复列后由 blob/helper验证；
- blacklist kind，若表保留。

这些表写入频率低，CHECK 的 CPU 成本远小于坏状态进入恢复流程的成本。

### 10.4 可定向删除的热表 CHECK

`get_url_states` 当前重复检查：

```text
last_processing_error_kind BETWEEN 0 AND 20
last_fetch_error_kind BETWEEN 0 AND 20
processing_consecutive_failures >= 0
processing_completed_count >= 0
score_version >= 0
```

这些字段由中央 codec、saturating update 和 settlement SQL 写入。若 benchmark 证明 CHECK 是可见热点，可以删除这些数据库 CHECK，并满足：

- 所有官方写 SQL 只由一个 owner 构造；
- row decode 统一验证范围；
- 发现非法值 fail closed，而不是 clamp/猜测；
- arbitrary SQL 破坏不再由数据库预防；
- fuzz/边界/并发测试覆盖负值和未知 error code。

本机临时表用 300,000 行做 8 轮交替 bulk UPDATE，带这五个 CHECK 约 388,768 rows/s，无 CHECK 约 406,029 rows/s，synthetic 差距约 4.3%且方差较大。它说明热表 CHECK 可能有小幅 CPU 成本，但不构成直接删除证据：真实运行是 selective update，并同时受 WAL、row lock、index、network 和 transaction overhead 影响。

该优化只降低每次 UPDATE 的表达式判断，不缩小每行存储。它应排在无用索引、冗余 UPDATE 和行宽优化之后，并以生产形状 benchmark 决定。

---

## 11. 业务代码中的 constraint 策略

用户输入、模型输出、package return、网络数据、数据库读取和文件系统结果都可能出错；可信模块内部的同一值不应在每一层重复验证。

推荐边界：

### 11.1 只在以下位置做完整校验

- HTTP/API/CLI 参数入口；
- LLM strict terminal JSON；
- trusted package 的 typed return 边界；
- 网络 response 到持久 identity 的规范化边界；
- 数据库 row decode；
- 文件/packfile locator 和读取结果；
- Git commit OID/source export 边界；
- 资源预算和有限整数编码边界。

### 11.2 内部使用 typed immutable value

边界通过后传递：

- dataclass/enum/newtype；
- canonical URL；
- normalized Content-Type；
- `CaptureRef(kind,id)`；
- frozen selection/settlement；
- verified commit OID。

不要在每个 helper 重复：

```text
isinstance
strip
range check
regex
canonicalize
```

只在跨 trust boundary 或反序列化时重新验证。

### 11.3 必须保留的运行时检查

即使输入已经 typed，以下条件会因并发、I/O 或外部状态变化而失败，不能删除：

- CAS rowcount 是否为 1；
- claim owner/epoch/state/token/current revision；
- parent/currentness/ownership fence；
- COMMIT unknown readback；
- Capture/URL/Artifact graph 完整性；
- stale page evidence；
- packfile short write、fsync、locator 和 committed tail；
- Git object/source export 可用性；
- deadline、字节数、行数、并发数和资源上限。

这些不是防御式重复校验，而是运行时真实可能改变的事实。

---

## 12. 不推荐的“极致精简”

### 12.1 不把 HTTP/HTTPS 拆成 origin 表

把 `(full_domain_id, is_https)` 变成单独 origin ID，再让 URL 只存 origin ID，代表性测试中：

- URL heap 没有缩小；
- identity UNIQUE index 没有缩小；
- 反而增加 origin rows、创建流程、join 和唯一约束。

不实施。

### 12.2 不合并 GET URL 与热 state

state 会反复更新，而 path/text 是冷 identity。合并会让每次 score/attempt/failure 更新重写更宽 tuple，增加 WAL 和 bloat。现有 split 应保留。

### 12.3 不合并 GET/POST Capture

统一表会增加 method discriminator、nullable request Artifact 和更复杂的唯一/索引布局，也削弱 typed namespace。当前两个 append table 更紧凑清晰。

### 12.4 不删除 `artifact_files`

从文件大小推导 committed tail 无法区分：

- 已 fsync 并提交的 bytes；
- 已写文件但数据库回滚的 tail；
- crash 中的部分写；
- 多 writer allocation。

该表很小，却承担真实 durability boundary。

### 12.5 不把 Content-Type text 直接写进 Capture

重复 media type/参数文本会远大于 codebook row和 ID；codebook 是正确的压缩方向。应压缩 ID 和限制 cardinality，而不是删除表。

### 12.6 不把 `final_url_override` 拆成稀疏侧表

在已删除 proxy ID并压缩 response metadata 的代表性布局中：

- GET Capture 保留或删除 nullable `final_url_override` 都是 52.183 bytes/row；
- POST Capture 两者都是 60.244 bytes/row。

该 nullable varlena column 在常见 NULL 行上没有跨越新的 tuple 对齐台阶。把少量 redirect URL 移到侧表会增加另一条 tuple、PK/index、join 和 graph verification，基础 Capture row 却不变。因此继续内联，只在 final URL 与 requested URL 不同时保存。

### 12.7 不删除 label `created_at`

`topic_term_candidates.created_at` 只用于排序且不对外返回，所以可由 sequence ID 取代；`topic_page_labels.created_at` 不同：它用于 append-only history、API cursor、recent 列表和同 authority source 内的时间优先级，也是真实人工/LLM决策时间。除非产品明确改为“只按 ID 定义权威且不展示事件时间”，否则必须保留。

---

## 13. 推荐实施顺序

### P0：最大确定性收益

1. 删除两个无用 response-Artifact 反向索引；
2. 删除 `artifacts.created_at`；
3. 为 `last_complete_get_capture_id` 替代方案补并发测试；
4. 改为统一 state-row lock + latest Capture index query；
5. 删除 pointer 和每 Capture summary UPDATE；
6. 测量 Capture insert throughput、WAL、state bloat和 label race。

### P1：URL/Capture 高基数行宽与死机制

1. 用真实持久数据库复测落库 XXH3 digest 与 combined-hash expression identity：insert throughput、WAL、buffer writes、relation size 和 point lookup；
2. 只有 expression 方案总成本胜出时才删除 GET/POST URL `path_digest`；所有 lookup 保留 exact path复核；
3. 删除 `proxy_endpoints`、`apex_sessions` 及未接入代码，同时保留显式 `proxy_url`；
4. 删除 Capture proxy ID；
5. 在 SMALLINT code 与 packed response metadata 中选择实现，并建立相应上限；
6. 实测 GET/POST Capture 真实数据分布下的 heap/index/WAL。

### P2：无损字段压缩与低频 schema 简化

1. 删除 label `feature_schema_version/sample_weight`，source 改为有序 SMALLINT，并让 authority query/index 直接按 code 排序；
2. label 量达到阈值时增加 provenance codebook，并把重复文本替换为 ID；
3. 删除 apex 死统计、seen scheme和通用时间；
4. 删除 package/job/plan/blacklist 通用时间；
5. 删除 term candidate `created_at`，排序改用 ID；
6. 合并 current frontend registration；
7. 合并 frontend retention；
8. 精简 blacklist 并增加 compiled snapshot，或确认后移入 source；
9. 压缩 rate-limit window row。

### P3：有语义取舍的进一步压缩与约束微调

1. 评估 label confidence fixed-point 与 decision binary blob，只有模型质量/可维护性合格时实施；
2. 对 `get_url_states` CHECK 做真实 selective UPDATE + WAL benchmark；
3. 只删除证明是热点且由单一 writer/decoder覆盖的 CHECK；
4. 保留所有 identity UNIQUE、PK、必要 NOT NULL；
5. 默认保留剩余 9 个低频外键；
6. 不为追求 schema constraint 数量而重写数据库并发机制。

---

## 14. 验收门

后续实际修改至少验证：

### Schema

- ORM、fresh migration、bootstrap、schema status/fingerprint 完全一致；
- 表、列、索引、constraint 数量符合目标；
- Package 0/bootstrap row 正确；
- 无旧字段、旧 API、兼容 alias 或 dual-read。

### 并发与恢复

- 同 URL 并发 Capture；
- Capture 与页面标签交错提交；
- label 观察旧 Capture 时稳定拒绝；
- Artifact 同 content 并发 dedupe；
- package create/change/delete 和 frontend publication；
- plan CAS、ACK loss、COMMIT unknown；
- full SQL 制造不完整 row 时读取者 fail closed。

### 性能与存储

- Capture insert rows/s；
- 每 Capture WAL bytes；
- 100 次同 URL Capture 后 `get_url_states` dead tuples；
- Artifact/Capture heap bytes/row；
- Capture index bytes/row；
- GET/POST URL heap、identity index、insert rows/s、WAL bytes/row 和 exact-path lookup p50/p95；
- label heap/index bytes/row、全量/定向 authority query p50/p95，并把 provenance codebook 本体计入总量；
- `get_url_states` selective update rows/s、WAL、HOT ratio；
- blacklist route p50/p95；
- rate-limit reservation p50/p95；
- vacuum 压力和 buffer writes。

测试必须比较改造前后相同数据分布，不能只比较空表 DDL 或单行 microbenchmark。

---

## 15. 最终建议

最优目标不是“零外键、零 CHECK、最少表”，而是：

- 高基数 append 表没有无用反向索引；
- 热路径不维护可由有序事实推导的缓存；
- 派生 digest 不在 heap 与 exact source 重复保存，除非它确实换来更高总吞吐；
- 行宽跨过真实 PostgreSQL 对齐台阶；
- 没有未接入运行流程的控制表；
- 低频状态机让数据库直接拒绝坏 shape；
- identity 和并发唯一性继续由 UNIQUE/PK协调；
- 业务代码只在真实 trust/I/O/concurrency boundary 检查；
- 内部不重复做无法失败的装饰性校验。

因此本审计的明确答案是：

1. **可以删除大量表和字段，但最大收益来自无用 Capture 索引、URL 派生 digest、Artifact 时间、latest-Capture 缓存写、Capture metadata 与 label 重复字段，而不是外键数量。**
2. **不建议删除全部外键。** 当前正式能力允许任意 SQL 绕过业务层，且剩余外键主要在低频控制面；删除它们几乎不省存储，业务层重写同等并发协议通常更慢更危险。
3. **可以定向删除热表上重复的 CHECK，但必须保留数据库 identity UNIQUE、PK、必要 NOT NULL、CAS 和读取 fail-closed。** 本机 synthetic bulk UPDATE 只测到约 4.3% 差距，优先级低于索引、冗余 UPDATE 和行宽。
4. **代码中的校验应集中在输入、反序列化、I/O、并发和资源边界，不在可信内部层层重复。**
5. **不是所有可推导字段都应立即删除。** URL digest 的表达式索引存在约 5.5% 临时表 CPU 取舍，必须以 durable total-cost benchmark 决定；`final_url_override` 虽稀疏，但拆表不省基础行，应该继续内联。
