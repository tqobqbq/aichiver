# 持久化密度与查询路径决策

状态：除本文明确标出的 PROJECT_EPOCH_UTC 和条件项外，均为 owner 已批准的目标设计；尚未在
WebArchiver schema 与代码中实施。

记录日期：2026-08-14。

本文汇总围绕超大规模 URL/capture 持久化的最终讨论结果。它描述目标，不把当前实现伪装成已经落地：
当前代码仍包含 PostgreSQL 15+ 基线、TIMESTAMPTZ、BIGSERIAL capture ID、SHA-256 path digest、
sweep marker、通用软删除和 Python 全量最近邻选择。实施顺序与验收门见
[persistence-density-execution-plan.md](persistence-density-execution-plan.md)。

本文记录的是现行高权威文档之后的 owner 明确指令；按 requirements-and-framework.md 自身的规则，
用户明确指令优先。requirements-and-framework.md、persistence-principles.md 和 review-decisions.md
仍需同步这些目标，architecture.md 则继续描述 as-built，直到实现与验证完成。无论权威同步进度如何，
都不能把本文目标宣称成已经存在的生产能力。

## 1. 已完成的本机 PostgreSQL 升级

本机系统环境已经从 PostgreSQL 16.14 升级到当前稳定主版本 PostgreSQL 18：

| 项目 | 结果 |
|---|---|
| 新集群 | PostgreSQL 18.6，18/main，端口 5432，online |
| 数据页校验和 | on |
| 旧集群 | PostgreSQL 16，16/main，端口 5433，down；保留作回退副本 |
| 数据迁移 | pg_upgradecluster 的 dump/restore 方法成功 |
| 扩展 | postgres.pageinspect 1.13、sub2api.pg_trgm 1.6 已恢复 |
| 验证 | 数据库、角色、事务内读写均通过 |
| 业务服务 | sub2api.service 已恢复 active，并已连接 PG18 |

升级前备份保留在：

- /var/backups/postgresql/pre-pg18-final-2026-08-14.sql
  - SHA-256：a5ebe50c76d014b5aa8c2533823b9ef30de31592b2a7a0ac35346df987fc9b20
- /var/backups/postgresql/pre-pg18-2026-08-14.sql
- /var/backups/postgresql/pg16-config-2026-08-14.tar.gz

本轮不删除 PG16 集群、不 purge PG16 包，也不运行 apt autoremove。观察期结束后的旧集群清理是另一项
需要显式授权的破坏性操作。

项目基线目标为 PostgreSQL 18，并跟随最新 18.x 修复版本。不要依赖无版本的 PostgreSQL meta package
自动跨主版本升级；PG19 发布后也必须单独评审和迁移。

PostgreSQL 18 core 没有 native 跨分区 global index。升级带来的 AIO、VACUUM、ANALYZE 和 WAL 等改进有价值，
但不会把时间分区上的多个局部索引变成一个全局 B-tree，也不保证普通 B-tree 点查自动变快。

## 2. 总体选择

- PostgreSQL 继续只保存身份、关系、调度、协调及 package 显式选择的最小事实。
- 只有显式持久化的响应正文才进入 Artifact/packfile，不把正文搬回 PostgreSQL。
- 容量规划仍以约 10^9 URL、10^11 capture 为上界假设。
- get_captures 和 post_captures 使用普通单表，不使用 PostgreSQL 分区。
- 不建设分区 manager、默认分区、分区兼容主键或未来占位分区。
- 本 baseline 不引入分库分表；本决定中的“不分区”也不等于分库分表。未来容量变化可另立决策。

选择单表的直接原因是 replay 的主查询是已知 URL 身份上的左右最近邻探测。单表可使用一个覆盖整张
普通表的复合 B-tree（不是 partition global-index 功能），每个方向只做一次树下降；时间分区会引入
规划、加锁、子计划初始化以及跨空分区探测。分区额外的 catalog/root-page 空间在 10^11 叶项面前通常
可忽略，不是主要理由。

这个选择不以“分区能省大量索引空间”为前提。在索引定义和页利用率相近时，分区中的每行只进入一个
局部索引，全部局部叶项总和通常接近单表索引；真正差异主要是查询 fan-out、写入局部性和运维粒度。

明确接受单表代价：

- 10^11 行上的全局 (url_id, id) B-tree 可能达到数 TB；
- REINDEX、freeze、ANALYZE、逻辑导出和部分损坏处置的最小维护单元更大；物理 base backup/PITR
  通常仍是 cluster 级，分区本身不提供独立物理恢复；
- 不能按时间 detach 老数据；
- 后期再改分区会是重写级变更。

若未来这些运维风险超过 replay 点查收益，应重新做容量与故障演练后另立决定，不能在本 baseline
里悄悄加入分区。

## 3. 统一 ProjectSecond 时间点

所有平台持久化的“时间点”统一使用同一个 ProjectSecond codec：

| 属性 | 契约 |
|---|---|
| PostgreSQL 类型 | INTEGER，有符号 32 位 |
| 合法业务范围 | 0 到 2,147,483,647 |
| 精度 | UTC 整秒 |
| 0 的含义 | PROJECT_EPOCH_UTC |
| 负值、越界 | fail closed，不截断、不 wrap |
| NULL | 仍表示缺失，不与 0 混用 |

ProjectSecond 的高位符号位恒为 0，剩余 31 bit 提供约 68.05 年范围。Python、raw SQL、数据库默认值、
Capture ID 打包和 API 边界必须调用同一语义，不能各写一套换算。

ProjectSecond 只是内部持久格式。公开 /render/{unix_seconds}、ISO 8601 字段和 API 时间继续使用
UTC/Unix 语义，在明确边界通过 codec 转换；不得把项目相对秒直接暴露成 Unix 秒。

PROJECT_EPOCH_UTC 是一旦写入数据就不可修改的格式常量。对话已确定要使用固定项目 epoch，但尚未明确
具体 UTC 秒。建议采用 2026-08-01T00:00:00Z；正式实现的第一个不可越过门是由 owner 冻结这个值，
并把它同时写入代码、migration、文档和 golden vectors。不得使用首次启动时间、环境变量或数据库创建时间。

编码规则：

    encode_project_second(value):
        要求 value 是 aware datetime
        转为 UTC
        delta = value - PROJECT_EPOCH_UTC
        向下取整到整秒
        校验 0 <= result <= 2_147_483_647
        返回 INTEGER

    decode_project_second(value):
        校验整数范围
        返回 PROJECT_EPOCH_UTC + value 秒

换算不得经过 binary float Unix timestamp。数据库侧 companion function 与 Python codec 必须用相同
golden vectors 验证。

所有当前 TIMESTAMPTZ 平台时间点均在范围内转换，包括 created/updated、claim expiry、proxy 使用/失败/
cooldown、session、crawl-plan、frontier attempt/success、sweep start、rate-limit window 和 Artifact
created_at。Capture 的 started_at/finished_at 按下一节删除。

以下不是时间点，不做 ProjectSecond 转换：

- duration、timeout、interval；
- monotonic elapsed；
- duration_ns；
- packfile offset/written bytes；
- counter、epoch/fencing counter、sequence number。

整秒时间点带来两条派生规则：

- deadline/expiry 不能因向下取整而提前发生；从细粒度 duration 推导时应向上取整，或只接受整秒 duration；
- 持久 fixed-window rate limit 至少 1 秒并采用整秒窗口。当前 duration_ns 若保留，只能接受正的整秒倍数。

同一秒内多次 updated_at 相同是允许的；时间点不能被当作唯一 revision 或并发 fencing token。

## 4. Capture ID

### 4.1 位布局

get_captures.id 与 post_captures.id 均为正 BIGINT，关闭 autoincrement/sequence，布局固定为：

    bit 63       : 0，保证 PostgreSQL BIGINT 为非负
    bits 62..32  : 31-bit finished ProjectSecond
    bits 31..24  : 8-bit generator slot，当前固定为 0
    bits 23..0   : 24-bit duration tick，1 tick = 10 ms

编码：

    capture_id =
        (encode_project_second(finished_at) << 32)
        | (generator_slot << 24)
        | duration_tick

高 32 位必须直接复用普通时间点的 encode_project_second；不允许出现第二个 epoch、不同舍入或不同
时钟回退策略。

全零组合会编码为 0，与现有正 ID 契约冲突，因此保留为非法值。allocator 遇到
finished_project_second=0、slot=0、duration_tick=0 时把初始 tick 提升为 1；正常项目首写也必须晚于
PROJECT_EPOCH_UTC。ProjectSecond 的 0 对普通时间列仍然合法。

容量：

- duration_tick 最大值：16,777,215；
- 可表示持续时间：46h36m12.15s；
- HTTP/Playwright 允许的 timeout 上限：165,600s，即 46h；
- timeout 上限对应 16,560,000 tick；
- 最坏仍保留 217,215 tick，即 36m12.15s 的冲突递增余量。

finished time 只有秒精度，duration 只有 10ms 精度。冲突递增还会使解码后的 duration 比真实值略大。
这些误差、ID 非严格单调以及时钟回退造成的时间倒序均已明确接受。

### 4.2 生成与冲突

开始请求时记录 monotonic_ns，结束时读取 UTC wall clock 并编码 ProjectSecond；初始 duration_tick
由 monotonic elapsed 向下取整得到。插入算法只有数据库主键是最终协调点：

    candidate_tick = monotonic_elapsed_ns // 10_000_000

    loop:
        校验 candidate_tick <= 0xFFFFFF
        candidate_id = pack(finished_second, slot=0, candidate_tick)
        INSERT ... ON CONFLICT (id) DO NOTHING RETURNING id
        有返回：成功
        无返回：candidate_tick += 1

要求：

- 不在 INSERT 前 SELECT；
- 不维护跨进程锁、逻辑时钟、机器租约或 sequence；
- 不因 wall clock 回退等待；
- 冲突只增加低 24 位，不向 slot 或 finished second 进位；
- 低 24 位溢出时明确失败，绝不 wrap；
- ON CONFLICT target 只指向主键 id，不能把其他约束错误吞成 ID 冲突；
- 正常极低冲突路径只有一次 INSERT。

事务 COMMIT 结果不确定是唯一特殊分支。恢复连接后先查询最后一个候选 ID，并核对完整 capture graph：

- graph 与本次意图一致：按已经提交处理；
- ID 不存在：可以重试原候选；
- ID 存在但 graph 不同：把它当真实冲突，再从下一 tick 继续；
- 在无法判定前不得直接换 ID 插入，否则可能把一次 capture 写成两行。

当前 slot 固定 0，不配置机器 ID。未来只有确认单数据库冲突重试已经成为瓶颈时才分配 slot；届时必须定义
slot 所有权、历史回填和跨进程协调，不能仅靠配置约定。

唯一性由每张 Capture 表的主键保证。GET 和 POST 的公开身份仍是 (capture_kind, capture_id)，因此两张表
理论上可以出现相同数值 ID。若未来要求跨 GET/POST 的数值全局唯一，必须先从 slot 划出 kind bit 或合并
唯一性域；“slot 当前全 0”与“跨两表数值全局唯一”不能同时成立。

### 4.3 Capture 列

删除两张 Capture 表的 started_at、finished_at 和 is_deleted。finished time 从 ID 高 32 位解码，
近似 start time 由 finished time 减去 duration_tick × 10ms 得到。

目标列为：

    get_captures
      id                    BIGINT PRIMARY KEY
      artifact_id           BIGINT NOT NULL
      url_id                INTEGER NOT NULL
      content_type_code     INTEGER NOT NULL
      proxy_endpoint_id     SMALLINT NULL
      http_status           SMALLINT NULL
      final_url_override    TEXT NULL

    post_captures
      id                    BIGINT PRIMARY KEY
      request_artifact_id   BIGINT NOT NULL
      response_artifact_id  BIGINT NOT NULL
      url_id                INTEGER NOT NULL
      content_type_code     INTEGER NOT NULL
      proxy_endpoint_id     SMALLINT NULL
      http_status           SMALLINT NULL
      final_url_override    TEXT NULL

## 5. URL identity 与 XXH3-128

保留 path_digest，不使用 80-bit digest，也不删除摘要列。

最终 codec：

    digest_bytes = XXH3-128(完整持久 request-target identity 的 UTF-8 bytes)
    path_digest  = UUID(bytes=digest_bytes)

要求：

- 保存完整 128 bit，不覆写 UUID version/variant bit；
- Python 和 PostgreSQL UUID byte order 必须由 golden vector 固定；
- GET 身份保持 (full_domain_id, is_https, path_digest)；
- POST 再增加 request_content_type_code；
- digest 命中后仍比较原始 path；若不同则 fail closed；
- 不考虑恶意构造碰撞，但仍保留原始 path 复核作为正确性门。

这里的输入就是数据库 path；它通常是 canonical path+query，但当前非默认端口也可能编码在持久
@port=... sentinel 中，不能在 hash 前丢掉该身份部分。

XXH3 没有原生 80-bit 变体；所谓 80 bit 只能是截断其他宽度的输出。既然 PostgreSQL UUID 容器固定为
16 bytes，完整 XXH3-128 在均匀性、CPU 性能、实现简单度和碰撞余量之间更优。

从 BYTEA(32) SHA-256 改为固定 16-byte UUID，粗估每个 URL 在 heap 和唯一索引合计节省约 33～35 bytes；
10^9 URL 是约 33～35 GB 量级。最终数字必须在 PG18 上用真实列序和索引实测。

find_get_url_by_identity 的 apex → full-domain → URL 串行三查改为一条 JOIN，减少 replay 命中路径两次
数据库往返。POST identity lookup 可用相同原则合并，但必须保留 Content-Type 身份条件。

## 6. 删除语义

平台持久化主线不考虑通用数据删除：

- 删除通用 is_deleted 列；
- 删除 is_deleted=false 条件；
- 删除 include_deleted 参数；
- 删除 revive helper/UPDATE；
- 不创建 deleted_captures 或其他删除侧表。

当前需要清理的通用标记包括 apex_domains、full_domains、get_urls、post_urls、proxy_endpoints、
artifacts、get_captures 和 post_captures。

不得误删不同语义的布尔或状态：

- proxy 是否可用仍由 enabled/health 表达；
- URL 停抓仍由 suppression_reason 表达；
- Site-AI package 的 is_active、waiting 和显式治理删除流程不是通用数据软删除；
- nullable boolean 的 unknown/pending 语义继续保留。

项目尚未投入运行，因此直接改 fresh baseline，不建历史 backfill、兼容读、双写或删除迁移链。

## 7. Proxy ID 与 Capture 外键

proxy_endpoints.id 及所有引用改为 SMALLINT：

- get_captures.proxy_endpoint_id；
- post_captures.proxy_endpoint_id；
- apex_sessions.sticky_proxy_id；
- raw SQL、API 校验、fixture 和 sequence。

这是 lifetime 累计最多 32,767 个正 ID，不是“同时启用 32,767 个”。在无删除、ID 不复用的前提下，
达到上限必须先升级 schema，不能 wrap 或复用旧 ID。proxy sequence 不使用大的 CACHE。

删除两张 Capture 表的全部外键，只保留列和查询索引：

- GET：Artifact、GET URL、Proxy endpoint、Content-Type；
- POST：Request Artifact、Response Artifact、POST URL、Proxy endpoint、Content-Type。

其他表的外键不因本决定删除。所有 capture graph 应在同一应用事务内建立，并在提交前由
capture_is_persisted 一类 verifier fail closed 检查。移除 FK 后 verifier 必须验证：

- URL/domain 身份存在且匹配；
- request/response Artifact 存在，且 file_id/offset/content identity 有效；若未来另行批准 locator，
  则验证解码后的等价事实；
- Content-Type code 存在；
- 非 NULL proxy_endpoint_id 确实存在；
- Capture ID 的 finished ProjectSecond 与本次相同、slot 为 0，decoded tick 不小于初始 measured tick
  且不超过 0xFFFFFF；冲突递增后的 tick 不要求等于真实 duration。

数据库仍可能被 raw SQL 写出悬空引用，这是用数据库安全网换插入吞吐的明确代价；应用 verifier
不能随后以“没有 FK”为理由删除。

## 8. Sweep

保持 get_urls.id 升序的 id-watermark sweep，不改成优先队列，不增加 claim lease。

持久状态只保留 singleton：

    sweep_state
      id               SMALLINT PRIMARY KEY
      cursor           INTEGER NOT NULL
      sweep_started_at INTEGER NULL   -- ProjectSecond

删除 sweep_completions 和 round_number。round tail、scan cursor、queue、in-flight、选择顺序和完成状态
全部在单 coordinator 进程内。

cursor 表示：在该位置以前已经完成扫描，并且所有真正选中的项都已结算。它不要求 URL ID 连续。
只有 pending 前缀清空后才能推进内存 cursor，绝不能把未结算 URL 越过去后持久化。

简单高效的持久化策略：

- 内存水位每次可安全推进时更新；
- 累积约 1,024 个推进，或距离上次 flush 约 30 秒时，批量写一次 cursor；
- clean shutdown 和普通 barrier 尽力 flush；
- cursor 落盘滞后是允许的，领先未完成项不允许。

重启从持久 cursor 之后重新扫描。若 get_urls.last_attempted_at >= sweep_started_at，则跳过本 sweep
已经提交的 attempt。由于 cursor 可能滞后，crash 主要造成有界重复而非故意漏抓；waiting/cancelled 等
没有 attempt 时间的路径可能重复 gate。用户已经接受非精确恢复和少量重复/漏项，不为消除它们恢复 marker 表。
这不授权 cursor 越过已选但未结算的 URL，也不授权实现主动制造已知漏抓。

round tail 不持久化；重启时重新读取当前 max(id)。因此重启附近新插入 URL 是否进入本轮是近似行为。
换轮时必须在一个成功事务内写 cursor=0 和新的 sweep_started_at；失败就维持旧轮并 fail closed。
如果数据库当前 ProjectSecond <= previous sweep_started_at，则等待数据库整秒严格前进，不得写一个
未来时间点；严格大于 previous 后使用实际数据库值，达到 horizon 时 fail closed。

该设计只覆盖“一个数据库一个 coordinator、进程内多个 worker”。多个独立 coordinator 需要另外的
leader/claim 契约，不能共享这一个易失完成前缀后声称精确。

删除 marker 后，原来的逐 item sweep_completions SELECT 以及“把该查询批量化”的优化都不再适用，
应直接删除相关路径。

## 9. Replay 最近邻

普通 nearest replay 不再把一个 URL 的全部 capture 拉入 Python。

目标索引：

    get_captures (url_id, id)
    post_captures (request_artifact_id, url_id, id)

target=None 时按 id DESC LIMIT 1。存在 target 时，在一个 SQL 往返中执行两个独立 B-tree probe：

    left:
      url identity 相等
      id < (target_project_second << 32)
      ORDER BY id DESC
      LIMIT 1

    right:
      url identity 相等
      id >= (target_project_second << 32)
      ORDER BY id ASC
      LIMIT 1

两个子查询可用 CTE/LATERAL/UNION ALL 组合为一个 round trip，最多返回两行。最终选择只比较：

1. Capture ID 高 32 位解码后的绝对秒差；
2. 秒差相同时选择较早秒。

不再承诺“同一秒内选择最小 ID”。当前索引方向可能自然返回某个较小或较大 ID，但这只是实现副作用，
不能写进 API 契约。Timemap 等确实需要完整历史的入口可以保留独立全量查询，不能让普通 nearest
继续调用它。nearest 的 candidate_count 也不能为了诊断再做全量 COUNT。

公开 target 超出 ProjectSecond 可编码范围时不报内部格式错误：早于 PROJECT_EPOCH_UTC 只探测最早
Capture，晚于 horizon 只探测最新 Capture；范围内才做左右探测。

在 8 KiB page、约 90% leaf density、忽略少量内层/meta page 并用十进制 TB 的粗估下：

- GET (url_id INTEGER, id BIGINT) replay 二级索引约 31 bytes/row，即 3.1 TB/10^11 GET；
- POST (request_artifact_id BIGINT, url_id INTEGER, id BIGINT) 约 40 bytes/row，即
  4.0 TB/10^11 POST；
- PK(id) 本身约 22 bytes/row，即约 2.2 TB/10^11 capture；
- Artifact/reverse lookup 等其他索引另计。

GET/POST 混合总量应按各表行数加权，随机 leaf split 或较低页密度会更大。此前“复合索引只新增约
0.8 TB”的估计明显偏低。取消同秒最小 ID 后，可另行 benchmark
(url_id, ((id >> 32)::integer)) 表达式索引，但它不是默认 baseline。

## 10. Artifact

继续保留现行 content_key：

    UUID = 5-byte size + 11-byte XXH3-128 prefix

size 必须小于 2^40；storage_path 和 size_bytes 继续由持久字段推导，不新增冗余列。

artifacts.created_at 当前被 production acceptance/inventory 消费，因此不删除，也不塞进 Artifact ID；
它按统一规则转换为 ProjectSecond。Artifact ID 继续使用独立身份。

把 file_id + offset 打包成单个 BIGINT locator 当前默认不实施：

    locator = (file_id << 40) | offset
    file_id 使用 23 bit
    offset 使用 40 bit，单 packfile 上限小于 1 TiB

保留 created_at ProjectSecond 时，不打包的固定数据约 40 bytes；打包后约 36 bytes，但 PostgreSQL
MAXALIGN 会使两者的实际 tuple/page 占用都约为 68 bytes（含约 24-byte tuple header 和 4-byte line
pointer）。因此当前布局没有额外 heap page 节省，却会删除 artifacts.file_id → artifact_files.id FK
并把 file ID 压到 23 bit。只有新布局的 pg_column_size/WAL 实测证明另有净收益且 owner 明确接受完整性
取舍时才复议。

## 11. original_url、热冷拆分与类别码

### 11.1 original_url

删除 get_urls/post_urls.original_url 是条件项，不是当前无条件决定。只有以下前置全部完成后才删除：

- canonical hostname 可规范化至多一个终止点，并拒绝 leading、interior 或 multiple-trailing 的其他
  空 DNS label；
- IPv6 重建恢复方括号；
- 非默认端口 sentinel 可无歧义还原；
- 建立唯一 reconstruct_persisted_url helper；
- archive、replay、API、search、manifest、topic 和 Site-AI consumers 全部改用该 helper；
- property/golden tests 证明 canonical URL 可往返。

在这些条件满足前保留 original_url。不能只因理论上可 JOIN 拼接就机械删列。

### 11.2 get_urls 热冷拆分

将 attempt 摘要拆到 1:1 窄状态表可能减少 MVCC/WAL 写放大，但“降低 5 倍”尚未在新行布局和 PG18
HOT 行为上证明。先 benchmark：

- 单表 fillfactor 80～90 的 HOT ratio 与 WAL/attempt；
- 拆表新增 PK、首次 INSERT 和 JOIN 成本；
- 删除软删除、缩短 digest、转换 ProjectSecond、条件性删除 original_url 后的新行宽。

只有实测净收益明显才拆。默认 baseline 先保留单表。

### 11.3 suppression 与错误类别

suppression_reason 保留自由文本，不做 codebook。last_error_kind 已接近有限集合，可在冻结稳定 code
并清点所有现有值后改为 SMALLINT enum adapter；在此之前它只是候选项。不能在未知 NULL 比例时承诺
“节省数十 GB”。

## 12. 物理参数与明确不做项

以下参数只在 PG18 benchmark 后落值：

- 高频更新表的 fillfactor 和更积极 autovacuum；
- 达到 TOAST 阈值的 JSONB/TEXT 使用 LZ4；
- Artifact/高频 URL sequence 的 CACHE；
- get_urls 是否热冷拆分。

不默认添加 BRIN(id)。Capture 已有主键 B-tree，时间范围可转为 ID 边界；额外 BRIN 只有在真实范围
查询证明能替代昂贵访问路径时再加。

明确不做：

- Capture 分区或分库分表；
- 依赖 PostgreSQL global index；
- Capture BIGSERIAL、sequence 或 Snowflake sequence bits；
- 单独 duration_ms/duration_tick 列；
- last_attempted_round；
- sweep_completions 和 durable round_number；
- 删除 path_digest 或使用 80-bit digest；
- 同秒最小 Capture ID 契约；
- 通用删除侧表；
- 将 suppression_reason codebook 化；
- 将 artifacts.created_at 打包进 Artifact ID；
- 删除所有数据库 FK；
- 默认 BRIN、固定季度分区或每 10^9 ID 一个分区。

## 13. 容量口径

所有数字都是规划量级，不是验收结论：

- 删除 Capture 两个 TIMESTAMPTZ、软删除位并收窄 proxy 后，典型行粗估约省 24 bytes；
  10^11 capture 对应约 2.4 TB heap；
- XXH3-128 UUID path digest 在 10^9 URL 的 heap 与唯一索引合计约省 33～35 GB；
- Artifact 不采用 locator，仅把 created_at 从 8-byte 时间戳改为 4-byte ProjectSecond 并删除软删除位，
  典型行粗估约 76→68 bytes；10^11 Artifact 约省 0.8 TB heap；
- locator 在当前目标布局没有额外 heap page 节省；
- original_url、HOT/fillfactor 和热冷拆分收益取决于真实 URL 长度、NULL 分布和更新模式；
- replay 二级 B-tree 粗估 GET 约 3.1 TB/10^11 行、POST 约 4.0 TB/10^11 行，另有 PK 约
  2.2 TB/10^11 行和其他索引；必须与 heap 节省分开报告。

如果 Artifact 数接近 Capture 数，已批准变更的 heap 规划量级约 3.2 TB，再加 URL 侧收益；仍不能
无条件承诺“4～5 TB heap + 5 倍写放大下降”。最终容量结论只能来自 PG18 上的
pg_column_size、pg_relation_size、WAL bytes、HOT ratio 和真实分布基准。

## 14. 主要不可逆约束

- PROJECT_EPOCH_UTC 和 Capture bit layout 一旦首写不可修改；
- ProjectSecond 约 68 年 horizon，readiness 必须报告剩余范围；
- proxy 正 ID lifetime 上限是 32,767；
- duration++ 可能使诊断 duration 偏大；
- GET/POST 数值 ID 可能相同，身份必须带 kind；
- 删除 Capture FK 后 verifier 是提交前硬门；
- 单表数 TB 索引的维护风险是“不分区”的既定代价；
- fresh baseline 不提供旧数据 upgrade/backfill/downgrade。
