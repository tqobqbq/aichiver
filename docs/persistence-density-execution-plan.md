# 持久化密度改造执行方案

状态：详细实施计划，尚未执行 WebArchiver schema/code 改造。

目标决策见 [persistence-density-decisions.md](persistence-density-decisions.md)。本计划按依赖顺序把
已批准设计导通到 codec、fresh schema、写入、sweep、replay、测试、benchmark 和现行权威文档。

## 1. 交付结果

完成后应同时满足：

- 支持的数据库基线是 PostgreSQL 18，运行环境跟随最新 18.x 修复版本；
- get_captures/post_captures 是未分区普通表；
- 所有平台持久时间点使用同一个 ProjectSecond INTEGER codec；
- Capture ID 使用 31-bit finished second + 8-bit slot + 24-bit duration tick；
- Capture 正常写入不取 sequence，PK 冲突仅 duration tick 自增；
- URL path_digest 使用完整 XXH3-128 UUID；
- Proxy ID 全链路为 SMALLINT；
- Capture 无 FK，但应用 graph verifier fail closed；
- 平台通用软删除语义已删除；
- Sweep 只持久 cursor + sweep_started_at；
- nearest replay 在一个 SQL round trip 内最多返回左右两条 Capture 候选；
- fresh 0001 schema、ORM metadata、raw SQL、测试 fixture、API 和文档一致；
- PG18 基准给出真实 heap/index/WAL/HOT/replay 数据，不沿用未经验证的 TB 估算。

不在本计划默认交付：

- PostgreSQL 分区、分库分表或 global index；
- Artifact locator 打包；
- 删除 original_url；
- get_urls 热冷拆表；
- 默认 BRIN；
- 未经基准固定 fillfactor、autovacuum、LZ4 或 sequence CACHE 数值。

这些条件项有独立决策门，不能和无条件改造混在一次机械 schema rewrite 中。

## 2. 当前基线与操作边界

### 2.1 已完成的环境阶段

本机 PG16 → PG18.6 dump/restore 升级、扩展恢复、事务读写和 sub2api 重新连接已经完成。18/main 在
5432 online；16/main 在 5433 down 并保留。实施期间不得删除旧集群或现有备份。

### 2.2 Dirty tree

当前工作树有大量既有 staged/unstaged/untracked 修改，它们均属于当前事实基线。实施者必须：

1. 先保存 git status、git diff --stat 和任务相关文件 diff 清单；
2. 不 reset、checkout、clean 或覆盖无关修改；
3. 每个阶段只编辑清单内文件；
4. 每阶段结束分别审查新增 diff 与预先存在的 diff；
5. 发现同一代码块存在不明用户修改时先停在该文件，不用整文件重写绕过冲突。

### 2.3 Fresh schema

项目尚未投入运行，只修改 migrations/versions/0001_fresh_schema.py，不新增 0002、不写 backfill、
双写、兼容读或 downgrade。现有本地 WebArchiver 数据库只有在明确核对 DSN、数据库名和备份后，才可运行
破坏性的 fresh reset。

不要把系统 PG18 升级与 WebArchiver fresh schema reset 混为一件事：前者已经完成，后者尚未授权执行。

## 3. 阶段与硬门

| 阶段 | 内容 | 进入下一阶段的硬门 |
|---|---|---|
| 0 | 冻结格式常量、盘点引用面 | owner 冻结 epoch；golden vector 评审通过 |
| 1 | ProjectSecond 与 Capture ID codec | 全部边界/属性测试通过 |
| 2 | XXH3-128 URL codec | Python/UUID golden vector 与碰撞复核测试通过 |
| 3 | ORM 与 0001 fresh schema rewrite | metadata、migration、schema inventory 一致 |
| 4 | 时间点与 raw SQL 全链路转换 | 无平台 TIMESTAMPTZ 遗留；语义测试通过 |
| 5 | Capture 写入、无 FK verifier | 并发、冲突、时钟回退、commit unknown 测试通过 |
| 6 | 删除通用软删除 | 静态搜索和 API/业务回归通过 |
| 7 | Sweep 简化 | crash/cursor 故障矩阵通过 |
| 8 | SQL nearest replay 与 identity JOIN | EXPLAIN 只做两个 index probe |
| 9 | timeout、可选 enum、物理 benchmark | 性能报告与条件项决策完成 |
| 10 | fresh reset、全量验收、权威文档同步 | drift/readiness/integration/frontend 全绿 |

PROJECT_EPOCH_UTC、Capture bit layout 和数据库首写是不可逆边界。阶段 0 未完成时不得先改 migration
产生可写 schema。

## 4. 阶段 0：冻结常量与引用盘点

### 4.1 冻结常量

建议初值：

    PROJECT_EPOCH_UTC = 2026-08-01T00:00:00Z
    PROJECT_SECOND_MAX = 2_147_483_647
    CAPTURE_SLOT = 0
    CAPTURE_DURATION_TICK_NS = 10_000_000
    CAPTURE_DURATION_MAX = 0xFFFFFF
    HTTP_TIMEOUT_MAX_SECONDS = 165_600

只有 PROJECT_EPOCH_UTC 尚未由 owner 明确选定。确认后把实际值记录进：

- src/webarchiver/time.py；
- Capture identity module；
- migrations/versions/0001_fresh_schema.py；
- schema/readiness 输出；
- 两份持久化决策文档；
- Python/SQL golden vectors。

不得从配置读取 epoch，也不得允许部署覆盖。

### 4.2 建立全仓 inventory

在修改前运行并保存结果：

    rtk rg -n "DateTime\\(timezone=True\\)|TIMESTAMP|CURRENT_TIMESTAMP|func.now|statement_timestamp|clock_timestamp" src migrations tests
    rtk rg -n "started_at|finished_at|created_at|updated_at|last_attempted_at|last_success_at" src migrations tests
    rtk rg -n "path_digest|sha256|LargeBinary\\(32\\)" src migrations tests
    rtk rg -n "is_deleted|include_deleted|revive" src migrations tests frontend
    rtk rg -n "sweep_completions|SweepCompletion|round_number" src migrations tests frontend docs
    rtk rg -n "GetCapture|PostCapture|capture_id|finished_at" src tests
    rtk rg -n "proxy_endpoint_id|sticky_proxy_id|ProxyEndpoint.id" src migrations tests
    rtk rg -n "original_url" src migrations tests frontend docs

把结果按 model、ORM query、raw SQL、API/wire、frontend、fixture、文档分类。TypeDecorator 不会自动修正
sa.text/raw SQL，因此仅修改 model 不能通过此门。

### 4.3 基准快照

在独立 scratch database 记录旧 baseline：

- 代表性 GetCapture/PostCapture/GetUrl/Artifact 的 pg_column_size；
- heap、PK、URL/replay 索引的 pg_relation_size；
- 每百万 capture INSERT 的吞吐与 WAL；
- 一个 URL 分别有 1、10^3、10^5 capture 时的 nearest p50/p95；
- GetUrl attempt UPDATE 的 WAL/row 和 HOT ratio；
- 当前 EXPLAIN (ANALYZE, BUFFERS, WAL)。

旧数据仅用于对比，不设计 schema 迁移。

## 5. 阶段 1：ProjectSecond 基础层

### 5.1 Python codec

主要文件：

- src/webarchiver/time.py；
- src/webarchiver/db/model_base.py；
- src/webarchiver/integer_limits.py；
- 新建 src/webarchiver/capture_identity.py。

实现：

    encode_project_second(datetime) -> int
    decode_project_second(int) -> aware UTC datetime

规则：

- 只接受 aware datetime；
- 转 UTC 后使用 timedelta 的 days/seconds/microseconds 做整数运算；
- observed time 向下取整到秒；
- 负值、bool、非 int、超 2^31-1 明确失败；
- decode 后必须可再次 encode 为原值；
- 不经过 float timestamp；
- 普通时间点与 Capture 高 32 位只能导入这一实现。

ProjectSecond 只用于内部存储。公开 Unix second/ISO 8601 与 API datetime 在边界转换，不能直接暴露
项目相对秒。为 replay target 另提供范围分类：epoch 前、可编码范围内、horizon 后；前后两类不调用
严格 encoder 报错，而分别选择最早或最新 Capture。

实现 SQLAlchemy ProjectSecond TypeDecorator，使 ORM 边界仍可使用 aware datetime，而 PostgreSQL
物理列为 INTEGER。bind/result 处理器必须保留 NULL，不能把 0 当 false。

### 5.2 SQL companion

在 fresh migration 建立一个 schema-owned immutable input codec，例如：

    webarchiver_project_second(timestamptz) RETURNS integer

数据库 now/default 可再调用该 codec，但不能复制 epoch 算法。函数必须：

- 只用整数/numeric 语义；
- 对 epoch 前和 horizon 后值抛错；
- 与 Python golden vectors 完全一致；
- owner/search_path/权限符合现有共同 NOLOGIN owner 规则。

Base.metadata.create_all 不会自动创建 SQL function。tests/conftest.py 和 scratch schema builder
必须显式安装同一函数，或统一改为只运行 Alembic baseline；不能让 unit/integration schema 不同。

### 5.3 时间语义

- created/observed 时间向下取整；
- expiry/not-before 若由亚秒 duration 推导，向上取整以避免提前到期；
- rate-limit window 只接受 >=1 秒的整秒 duration；
- updated_at 同秒不变不能作为 CAS；
- sweep rollover 必须等待数据库 ProjectSecond 严格大于 previous，不能写未来值。

### 5.4 测试

扩展 tests/unit/test_time.py，覆盖：

- epoch、epoch 前 1 微秒；
- 1 秒、带微秒、非 UTC offset；
- naive datetime；
- 最大秒、最大秒后 1 秒；
- NULL ORM round trip；
- Python/SQL golden vectors；
- 任意合法 int 的 encode(decode(x)) == x；
- expiry ceil 和 observed floor；
- 同秒 update；
- horizon readiness 报告。

## 6. 阶段 1B：Capture ID codec

在 src/webarchiver/capture_identity.py 实现纯函数：

    pack_capture_id(finished_project_second, slot, duration_tick) -> int
    unpack_capture_id(id) -> fields
    capture_finished_at(id) -> datetime
    capture_duration(id) -> timedelta
    capture_second_boundary(project_second) -> int

校验：

- finished 在 0..0x7FFFFFFF；
- slot 在 0..0xFF，生产配置当前必须等于 0；
- duration 在 0..0xFFFFFF；
- bit 63 恒 0；
- pack/unpack 完全互逆；
- duration 不能向 slot/time carry；
- 非 int 与 bool fail closed。

Capture ID 必须严格大于 0。全零字段组合保留为非法值；allocator 在这一唯一组合把初始 duration tick
提升到 1。普通 ProjectSecond 列仍允许 0。

测试文件 tests/unit/test_capture_identity.py 至少覆盖：

- 全零字段组合被 Capture pack/allocator 拒绝、普通 ProjectSecond 0 仍合法、每字段最大值；
- 9ms/10ms/46h/46h 上限；
- 46h timeout 后的 217,215 tick 余量；
- finished second 相邻边界；
- slot 非零的 codec 正确性和生产配置拒绝；
- 低位溢出、负数、BIGINT 符号位；
- ProjectSecond golden vector 被高 32 位原样复用。

## 7. 阶段 2：XXH3-128 URL identity

主要文件：

- src/webarchiver/storage/shared.py；
- src/webarchiver/url_identity.py 或当前 canonical identity module；
- src/webarchiver/request_identity.py；
- pyproject.toml；
- URL/replay/archive/search 测试。

实现一个唯一函数：

    path_digest(persisted_request_target_identity: str) -> UUID

具体算法：

    payload = persisted_request_target_identity.encode("utf-8")
    digest = xxhash.xxh3_128_digest(payload)
    return UUID(bytes=digest)

不设置 UUID version/variant。为若干 ASCII、Unicode percent-encoded、空 query、保留 escape 和长 path
固定 hex/UUID golden vector。

输入必须是数据库完整 path 身份；非默认端口若由 @port=... sentinel 表达，也必须进入 hash。所有身份
写入和 lookup 必须先得到同一个 canonical_wire_url/path，再调用 digest。唯一冲突或命中后
比较原始 path；强制 digest collision 的测试必须证明不同 path fail closed。

数据库列从 BYTEA(32) 改为 UUID，GET/POST 唯一约束保持原字段语义。检查 Alembic、metadata、fixture、
Pydantic/API 和 mock 中没有 bytes/hex 混用。

## 8. 阶段 3：重写 ORM 与 fresh 0001

### 8.1 支持版本

修改 schema_status/readiness：

- server_version_num 必须 >= 180000；
- 输出实际 18.x patch，不把代码写死为 18.6；
- 明确检查 Capture 表 relkind 是普通 table，不是 partitioned table；
- 不检查或依赖 global index。

### 8.2 Capture schema

修改：

- src/webarchiver/db/model_captures.py；
- src/webarchiver/db/models.py；
- migrations/versions/0001_fresh_schema.py；
- tests/unit/test_db_models.py；
- tests/unit/test_schema_status.py。

动作：

- Capture id 仍为 BIGINT PK，但 autoincrement=False 且无 sequence/default；
- 删除 started_at、finished_at、is_deleted；
- proxy_endpoint_id 改 SMALLINT；
- 删除 GetCapture 的 4 个 FK；
- 删除 PostCapture 的 5 个 FK；
- 添加 GET (url_id,id)；
- 添加 POST (request_artifact_id,url_id,id)；
- 保留 Artifact/reverse lookup 所必需的索引，先用 query inventory 消除真正重复索引；
- 不创建任何 Capture partition、partition bound、DEFAULT partition 或 trigger routing。

按 8-byte → 4-byte → 2-byte → boolean → varlena 排列 heap 列；索引 key 顺序只由查询语义决定。

### 8.3 Proxy SMALLINT

连带修改：

- proxy_endpoints.id；
- get_captures.proxy_endpoint_id；
- post_captures.proxy_endpoint_id；
- apex_sessions.sticky_proxy_id；
- sequence、raw SQL bind、API 输入、fixture、frontend type 假设。

数据库 fresh allocator 的最大值和应用 validation 均为 32,767。达到上限 fail closed。不要给 proxy
sequence 设置大 CACHE。

### 8.4 Sweep schema

- sweep_state 只保留 id SMALLINT、cursor INTEGER、sweep_started_at ProjectSecond；
- 删除 round_number；
- 删除 SweepCompletion model、sweep_completions 表、索引、bootstrap 与 readiness 检查；
- 不建立替代 marker/event/history 表。

### 8.5 Soft-delete schema

从下列表中删除 is_deleted：

- apex_domains；
- full_domains；
- get_urls；
- post_urls；
- proxy_endpoints；
- artifacts；
- get_captures；
- post_captures。

不建立删除侧表。保留业务上的 enabled、health、suppression、is_active、waiting 和 nullable tri-state。

### 8.6 所有时间点

将已知平台 DateTime 列改为 ProjectSecond INTEGER：

- runtime_settings.created_at/updated_at；
- llm_jobs.claim_expires_at/created_at/updated_at；
- human_labels.created_at；
- apex_domains.created_at/updated_at；
- apex_rate_limit_windows.window_started_at/window_ends_at；
- site_ai_packages.created_at/updated_at；
- proxy_endpoints.last_used_at/last_failed_at/cooldown_until/created_at/updated_at；
- apex_sessions.cookies_updated_at/last_login_at/created_at/updated_at；
- apex_credentials.created_at/updated_at；
- get_urls.last_attempted_at/last_success_at；
- sweep_state.sweep_started_at；
- crawl_plans.next_run_at/last_run_at；
- topic_page_labels.created_at；
- topic_term_candidates.created_at；
- artifacts.created_at。

这是当前已知 inventory，不是跳过重跑 rg 的许可。若 dirty tree 新增平台时间点，也必须按“时间点还是
duration/counter”分类后处理。

Artifact.created_at 保留。content_key 保持现行 UUID 打包。Artifact locator 不在本阶段修改。

### 8.7 Schema 完成检查

在空 scratch database 执行 0001 后自动核对：

- migration head 唯一；
- metadata 与数据库 drift 为零；
- 所有目标列类型和 NULL 语义正确；
- Capture 无 sequence/default/FK；
- 非 Capture FK 未被误删；
- Proxy 引用全为 SMALLINT；
- Capture 索引顺序正确；
- path_digest 为 UUID；
- 不存在通用 is_deleted、sweep_completions、round_number；
- 不存在 Capture partition；
- ProjectSecond SQL function 存在且 golden vector 正确。

## 9. 阶段 4：时间点消费者与 raw SQL

重点文件：

- src/webarchiver/application/frontier.py；
- src/webarchiver/application/crawl_plans.py；
- src/webarchiver/application/plan_scheduler.py；
- src/webarchiver/application/readiness.py；
- src/webarchiver/capture/global_politeness.py；
- src/webarchiver/site_ai/production_workflow.py；
- src/webarchiver/site_ai/transaction_helper_store.py；
- src/webarchiver/db/bootstrap.py；
- 所有 sa.text/exec_driver_sql。

逐个替换：

- CURRENT_TIMESTAMP/now/statement_timestamp 与 INTEGER 列的直接比较；
- raw SQL 中 datetime 参数绑定；
- order/filter/range 运算；
- JSON/API 序列化；
- frontend 显示；
- test double 中直接 datetime 值。

ORM 对外仍可返回 datetime，但 raw SQL 明确使用 ProjectSecond int。数据库窗口/claim 比较必须在同一
单位完成，不能把 Unix seconds 与 ProjectSecond 混用。

为 API 添加边界测试，确认公开 Unix seconds 与内部 ProjectSecond 的转换只发生在明确边界。

## 10. 阶段 5：Capture 写入与 graph verifier

### 10.1 采集计时

重点文件：

- src/webarchiver/capture/base.py；
- src/webarchiver/capture/requests_capture.py；
- src/webarchiver/capture/playwright_capture.py；
- src/webarchiver/application/archive_capture.py；
- src/webarchiver/capture/persistence.py；
- src/webarchiver/site_ai/platform_helpers.py；
- src/webarchiver/site_ai/transaction_helper_store.py。

每个真正网络 attempt：

1. dispatch 前记录 monotonic_ns start；
2. 完成时读取 monotonic_ns elapsed；
3. 读取 aware UTC wall-clock finished；
4. finished 通过 ProjectSecond 编码；
5. elapsed // 10ms 得初始 duration tick；
6. 如果三个字段全零，仅把初始 tick 提升到 1，保持 Capture ID 为正；
7. timeout/elapsed 超范围在写 Artifact/Capture 前 fail closed。

不能用 finished-started wall clock 计算 duration；时钟回退只会使 finished second 非单调，不影响 elapsed。

### 10.2 高效插入

使用 PostgreSQL dialect INSERT：

    INSERT INTO ... VALUES (...)
    ON CONFLICT (id) DO NOTHING
    RETURNING id

若 RETURNING 无行，只递增 tick 并重新 pack。不要捕获泛化 IntegrityError 后递增，因为那会吞掉非 PK
问题并让 transaction 进入错误状态。

把 GET/POST 共用分配器做成小的、无进程共享状态 helper。正常路径一次 round trip；不做预查。

### 10.3 COMMIT indeterminate

Archive transaction 必须保留最后候选 ID 和预期 graph identity。连接/COMMIT 结果不确定时：

1. 返回 indeterminate/quarantine，不立即换 ID；
2. 新连接查询原候选；
3. 逐字段验证 URL、Artifact、Content-Type、proxy、status、override 与 ID 解码；
4. 匹配则恢复为 committed；
5. 不存在才可重试原候选；
6. 不匹配按冲突处理并递增低 24 位。

外部 packfile effect 的恢复仍按现行 Artifact 健康/库存契约处理，不能把 DB 结论替代物理校验。

### 10.4 无 FK verifier

扩充 capture_is_persisted/production acceptance verifier，提交前在同一事务中验证所有非 NULL 引用，
特别补上 proxy existence。ID 检查 finished ProjectSecond 相同、slot=0、decoded tick 不小于初始
measured tick 且不超过 0xFFFFFF，不要求冲突递增后的 tick 精确等于 duration。任何缺失或越界都
rollback/fail closed。

建立故障测试：直接 raw SQL 插入悬空 capture 应被 PostgreSQL 接受，但 verifier 和正式 archive
入口必须拒绝它成为成功结果。这证明“删 FK”没有被误解成“不验证”。

## 11. 阶段 6：删除通用软删除

按阶段 0 inventory 清理 model 以外的全部消费者：

- storage/shared 与 capture persistence；
- replay；
- archive/captures/domains/executions/frontier/overview/replay API；
- frontier/sweep/human labels/topic/capture application；
- search；
- Site-AI broker/workflow/helper/tool；
- frontend wire type；
- fixture 和测试。

删除：

- is_deleted=false；
- include_deleted；
- revive helper 和 revive UPDATE；
- API 返回的通用 deletion flag；
- 基于软删除行复活的唯一冲突分支。

保留：

- Proxy enabled/health；
- URL suppression；
- Site-AI package 显式治理删除；
- 其他表真实的生命周期状态；
- 必要的 ON DELETE RESTRICT FK。

静态门：

    rtk rg -n "is_deleted|include_deleted|_revive_soft_deleted" src migrations frontend

预期平台通用软删除零遗留；如果名称属于另一业务且确实保留，必须在测试和文档列出，不以模糊 allowlist
静默跳过。

## 12. 阶段 7：Sweep 简化

重点文件：

- src/webarchiver/application/sweep_frontier.py；
- src/webarchiver/application/frontier.py；
- src/webarchiver/application/crawl_pool.py；
- src/webarchiver/db/model_frontier.py；
- bootstrap/readiness/status API；
- tests/unit/test_frontier_runner.py。

### 12.1 内存结构

建议最小状态：

    scan_id
    volatile_cursor
    persisted_cursor
    round_tail_id
    sweep_started_project_second
    queue_ids
    in_flight_ids
    last_flush_monotonic
    advances_since_flush

pending = queue_ids ∪ in_flight_ids。只有 outcome 已可靠结算后才从 pending 删除。

安全水位：

    if pending is empty:
        candidate = scan_id
    else:
        candidate = min(scan_id, min(pending) - 1)

    volatile_cursor = max(volatile_cursor, candidate)

URL ID 可以稀疏；cursor 表示扫描边界，不表示每个整数 ID 都存在。

### 12.2 Flush

满足任一条件时在短事务更新 singleton：

- 自上次 flush 后安全推进约 1,024 项；
- 经过约 30 秒；
- graceful shutdown；
- barrier/rollover。

单 coordinator 下只需 UPDATE 当前行，不引入 lease/marker。提交结果不确定时 persisted_cursor 仍按旧值
处理，重启允许重复扫描。任何路径都不能把 volatile cursor 推过 pending 后落盘。

### 12.3 Restart

- 从持久 cursor 之后扫描；
- last_attempted_at >= sweep_started_at 的 URL 跳过；
- round tail 重读 max(get_urls.id)；
- 没有 attempt 的 cancellation 可能重复；
- crash 前未 flush 的已完成项可能重复检查；
- 新插入 URL 是否进入当前轮允许近似。

rollover 必须成功提交一个同时写 cursor=0 与新 sweep_started 的事务。如果数据库当前 ProjectSecond
<= old_started，则等待整秒严格前进，不写未来时间点；严格大于后使用实际数据库值。事务失败维持旧轮
并 fail closed，达到 horizon 也 fail closed。没有 round_number，也不创建隐藏 generation ID。

### 12.4 Crash matrix

至少覆盖：

- 选中后、运行前 crash；
- package outcome COMMIT 前/后 crash；
- pending 移除前/后 crash；
- volatile cursor 推进前/后 crash；
- cursor flush COMMIT 前/结果不确定/后 crash；
- waiting cancellation；
- 同秒 rollover；
- URL 在运行中插入；
- worker out-of-order 完成；
- DB 暂时不可用。

验收重点不是 exactly-once，而是持久 cursor 不越过未结算项，且重复/漏项符合已接受的近似边界。

## 13. 阶段 8：SQL nearest replay

重点文件：

- src/webarchiver/replay/capture_lookup.py；
- src/webarchiver/replay/memento.py 及相关服务；
- src/webarchiver/application/capture_manifest.py；
- src/webarchiver/application/capture_revisit_profile.py；
- archive/captures/domains/executions/replay API；
- render/revisit consumers。

### 13.1 Identity lookup

find_get_url_by_identity 合并为 ApexDomain + FullDomain + GetUrl 一条 JOIN，条件包含 canonical apex、
subdomain、scheme、digest 和原始 path 复核。POST 可在同一轮重构为含 Content-Type 的一条 JOIN。

不要为减少 round trip 放弃 path 碰撞复核。

### 13.2 Candidate SQL

GET：

    boundary = target_project_second << 32

    left:
      WHERE url_id = :url_id AND id < :boundary
      ORDER BY id DESC LIMIT 1

    right:
      WHERE url_id = :url_id AND id >= :boundary
      ORDER BY id ASC LIMIT 1

POST 再带 request_artifact_id。用两个独立子查询/CTE/LATERAL 加 UNION ALL，一次发送给 PostgreSQL，
最多返回两条 Capture。必须先只按 Capture 索引在每个方向 LIMIT 1，再在外层 LEFT JOIN response
Artifact 并验证非 NULL；不能把 INNER JOIN 放进 LIMIT 子查询，否则最近 Capture 悬空时会静默扫描并
回退到更远 Capture，而不是 fail closed。

Python 只做：

    abs(candidate_finished_second - target_second)
    tie -> earlier finished second

不再比较同秒 ID。target=None 直接 ORDER BY id DESC LIMIT 1。

### 13.3 完整历史分流

Timemap/明确历史导出可以有独立 get_capture_records，不得让普通 nearest 调用它。删除 nearest 的
全量 candidate_count；诊断值最多为本次探测返回的 0..2。

所有 finished_at range SQL 改为 Capture ID 边界。公开 render Unix second 先分类：epoch 前只探测
最早 Capture，horizon 后只探测最新 Capture，可编码范围内才转换为 ProjectSecond 并做左右探测。

### 13.4 EXPLAIN 门

在每 URL 1、10^3、10^5 capture 三档并加入足够多 distractor rows，ANALYZE 后执行
EXPLAIN (ANALYZE, BUFFERS)：

- 完整 graph 的正常路径中，两个方向各至多一次目标复合索引 search，报告 Index Searches/buffers；
- production-like 数据与统计下命中目标复合索引；极小 fixture 中 planner 合理选择 Seq Scan 不单独判失败；
- 返回不超过两行；
- 不读取该 URL 全历史；
- p95 不随单 URL capture 数线性增长；
- POST 使用 request_artifact_id,url_id,id 索引前缀；
- planner 不出现 partition Append/MergeAppend，因为目标表未分区。

## 14. 阶段 9：Timeout、类别与物理参数

### 14.1 Timeout

修改 settings、runtime_settings、HTTP/Playwright validation 和前端：

- 165,600 秒允许；
- 165,600 秒以上拒绝；
- 默认 timeout 无需因此改成 46h；
- Playwright 转换值 165,600,000ms，仍在 signed int32；
- host-owned monotonic deadline 与 package budget 继续收紧实际执行；
- 超时必须在 duration 低 24 位溢出前终止。

165,600 秒上限只适用于 HTTP/Playwright 单次 fetch 的 requested/effective timeout 及相应 trace
validation，不给 plan budget.max_seconds、invocation、review 或通用进程 timeout 新增全局硬上限。

覆盖 HTTP、browser、archive helper、配置 round trip 和边界测试。

### 14.2 last_error_kind

先 inventory 所有实际字符串，包括 routing_indeterminate、rate_limited、
platform_persistence_failed 等。只有能冻结一份稳定且永不重排/复用的 code 表时才改 SMALLINT adapter。
suppression_reason 不改。

这是阶段内独立提交和独立 benchmark；不应阻塞 Capture 核心改造。

### 14.3 PG18 物理 benchmark

建议新增 scripts/benchmark_persistence_hot_paths.py，在独立 scratch database 跑：

- CI 快档：约 100,000 行；
- 人工容量档：约 10,000,000 行；
- 不实际生成 10^11 行；只有 heap/index bytes/row 和明确稳态条件下的 WAL 量级可以线性外推，并注明
  page density 等假设。延迟、吞吐、cache miss、B-tree 高度、vacuum/freeze/reindex 时间不得线性外推。

测量：

- pg_column_size 与 tuple NULL 组合；
- heap、PK、URL identity、replay B-tree bytes/row；
- pg_stat_wal 或 EXPLAIN WAL bytes；
- 正常 10^6 Capture INSERT 吞吐、p50/p95；
- 强制 1、10、100 次 ID 冲突的额外成本；
- replay 1、10^3、10^5 captures/URL 的 p50/p95 与 buffers；
- GetUrl attempt UPDATE WAL/row；
- n_tup_hot_upd / n_tup_upd；
- ProjectSecond 与 XXH3 CPU；
- JSONB/TEXT 实际 TOAST 命中率；
- sequence cache 的 WAL/争用；
- default_toast_compression 与 PG18 io_method 实际值。

先测再定：

- get_urls fillfactor 80、85、90 与默认值；
- autovacuum threshold/scale factor；
- LZ4 只对真正 TOAST 的列；
- Artifact/高频 URL sequence CACHE 1024～4096 候选；
- 是否需要 get_urls 热冷拆分。

在独立 scratch 环境做一次数据量超过 shared_buffers、URL/capture 分布相同的单表与粗粒度 RANGE(id)
对照，用来量化已经接受的查询/写入/维护取舍。结果不授权改变 owner 的不分区决定；任何分区 DDL 都不能
进入 baseline，除非以后另立决定。

### 14.4 初始相对验收

- nearest 返回行数 <=2，复杂度不随单 URL 历史线性增长；
- Capture 正常无冲突 INSERT 不比旧 baseline 慢 5% 以上；若超过必须分析；
- XXH3 UUID 的 heap+唯一索引小于 SHA-256 BYTEA baseline；
- 所有 TB 数字用 PG18 实测 bytes/row 重算；
- fillfactor 后稳定负载 HOT ratio 以 90% 为探索目标，达不到再评审热冷拆表；
- replay 索引外推分别报告 GET 两列、POST 三列、PK 和其他索引，并同时报告 fillfactor、页利用率、
  GET/POST 行数与十进制 TB/TiB 口径。

这些是工程 gate，不是对硬件无关的永久 SLA。变更阈值必须在 benchmark 报告中给理由。

## 15. 条件项决策门

### 15.1 original_url

只有 property/golden tests 证明以下全部正确才删除：

- 至多一个可规范化终止点；
- leading、interior、multiple-trailing 空 DNS label 拒绝；
- IDNA A-label；
- IPv6 方括号；
- 默认/非默认端口；
- percent escape、query 顺序；
- 唯一 reconstruct_persisted_url；
- search/API/replay/manifest/topic/Site-AI 全部消费者。

否则保留列，并在 benchmark 中报告实际成本。

### 15.2 Artifact locator

当前目标布局预计 locator 前后实际 heap tuple 都约 68 bytes，因此默认不实施。只有 pg_column_size/WAL
实测出现其他净收益时才重新进入以下条件：

- owner 明确接受同时失去 Artifact-file FK；
- 23-bit file ID 与 40-bit offset 容量满足配置上限；
- 写物理文件前验证 file_id、offset、offset+size；
- inventory/health/verifier 全部支持 pack/unpack；
- commit/crash 恢复测试通过。

未通过就保留 file_id INTEGER + offset BIGINT。

### 15.3 GetUrl 热冷拆表

只有相同负载下，拆表的 WAL/HOT/吞吐收益显著超过新增 PK、JOIN 和首次 INSERT 成本才采用。不能用旧
约 200-byte 行宽推导新布局必然 5 倍。

### 15.4 BRIN

仅当真实范围查询证明现有 PK B-tree 访问代价不可接受且 BRIN 有净收益时添加。默认无 BRIN(id)。

## 16. 测试矩阵

### 16.1 单元测试

最低运行集：

    rtk python -m pytest \
      tests/unit/test_time.py \
      tests/unit/test_capture_identity.py \
      tests/unit/test_artifact_identity.py \
      tests/unit/test_db_models.py \
      tests/unit/test_frontier_runner.py \
      tests/unit/test_replay_capture_lookup.py \
      tests/unit/test_apex_rate_limit.py \
      tests/unit/test_runtime_settings.py \
      tests/unit/test_schema_status.py

新增/扩展断言：

- ProjectSecond Python/SQL 一致；
- Capture pack/unpack 与边界；
- 多 worker 相同初始 ID 最终全部唯一；
- wall clock 回退；
- duration tick 强制连续冲突与溢出；
- COMMIT outcome unknown 不产生第二行；
- XXH3 UUID golden vectors 和强制碰撞；
- Proxy 32,767 边界；
- 无 FK 时 verifier 拒绝悬空 graph；
- sweep crash matrix；
- nearest 同秒不承诺 ID，但秒差 tie 取较早；
- target epoch/horizon 边界；
- 46h timeout。

### 16.2 集成与 fresh schema

先确认目标是可销毁的本地开发数据库，才执行：

    rtk make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
    rtk make local-schema-drift-check
    rtk make test-integration

集成测试必须连接真实 PG18，不允许 SQLite/test double 替代以下证据：

- SQL function/default；
- ON CONFLICT 并发；
- FK 确实不存在；
- UUID/index operator；
- cursor transaction/crash；
- EXPLAIN index probe；
- schema relkind 非 partition；
- server_version_num gate。

### 16.3 全量门

    rtk make test
    rtk make local-readiness
    rtk make local-gate
    rtk make frontend-test
    rtk make frontend-build

任何 skip 必须说明为何不影响本次改造；真实 PostgreSQL、多进程和故障注入测试被 skip 不能算通过。

### 16.4 静态清理

    rtk rg -n "sweep_completions|SweepCompletion|round_number" src migrations tests
    rtk rg -n "is_deleted|include_deleted|_revive_soft_deleted" src migrations frontend
    rtk rg -n "DateTime\\(timezone=True\\)" src/webarchiver/db
    rtk rg -n "LargeBinary\\(32\\).*path|sha256.*path" src migrations
    rtk rg -n "started_at|finished_at" src/webarchiver/db/model_captures.py migrations/versions/0001_fresh_schema.py

期望前两项无平台目标遗留；DateTime 只允许经评审确认不属于平台持久时间点的例外。

## 17. 实施提交顺序

建议保持可审查的小批次：

1. 决策文档与冻结常量；
2. ProjectSecond/capture identity 纯 codec + tests；
3. XXH3 path digest 纯 codec + tests；
4. ORM/0001 schema rewrite；
5. raw SQL 与时间消费者；
6. Capture writer + graph verifier；
7. soft-delete 全链路删除；
8. sweep rewrite；
9. replay SQL 与 identity JOIN；
10. timeout/enum；
11. benchmark 与物理参数；
12. fresh reset/integration/frontend；
13. 权威文档同步。

每批都单独查看 git diff --check 和目标测试。不要把 formatter 对全仓的机械改写混入。

## 18. 文档同步

代码通过验收后再把目标写成当前事实：

- docs/requirements-and-framework.md：
  - PG18；
  - ProjectSecond/Capture identity；
  - XXH3-128 URL identity；
  - 无通用删除；
  - 简化 sweep；
  - 不分区；
- docs/persistence-principles.md：
  - 最终列宽和列序；
  - 时间 codec；
  - Capture FK 例外；
  - replay 索引与容量；
  - 条件项最终结果；
- docs/architecture.md：
  - 只在实现和真实 PG18 测试完成后改为“已落地”；
- docs/current-state-and-architecture-debt.md：
  - 尚未完成的 benchmark、故障注入和单表多 TB 运维演练；
- docs/review-decisions.md：
  - 摘要最终 owner 决策。

删除失效的 SHA-256、PostgreSQL 15+、marker sweep、BIGSERIAL Capture 和软删除描述，不保留相互矛盾的
“旧方案/新方案”并列正文。

## 19. 回滚

### 19.1 代码/schema

Fresh baseline 不提供数据库 downgrade。生产首写前的回滚方式是：

1. 回退本任务代码与 0001 baseline；
2. 核对目标确为可销毁开发库；
3. 删除并重建该开发 schema/database；
4. Alembic upgrade head；
5. bootstrap；
6. drift/readiness/test。

不得对不明确的 DSN 自动 reset。正式产生新格式数据后，ProjectSecond epoch、Capture ID、删除的时间列/
软删除列、Proxy SMALLINT 和无 FK graph 不能靠普通代码回退恢复。

### 19.2 系统 PostgreSQL

PG16 旧集群仍在 5433 且停机，升级前 SQL/config 备份仍在。若 PG18 观察期发现阻断问题，回退必须在
停止写入服务、核对两个 cluster/port 和确认 PG18 新写入处置方案后单独执行。不能同时启动两个集群争用
5432，也不能在未决定新写入去向时直接切回。

## 20. 最终验收清单

- [ ] PROJECT_EPOCH_UTC 已明确冻结；
- [ ] PG18 version/readiness gate；
- [ ] ProjectSecond Python/SQL golden vectors；
- [ ] Capture ID 位布局、冲突、回退、溢出和 commit unknown；
- [ ] Capture 无 sequence、时间列、软删除和 FK；
- [ ] Proxy SMALLINT 全链路；
- [ ] XXH3-128 UUID + path 复核；
- [ ] 所有平台时间点已转换；
- [ ] sweep marker/round 已删除，lazy cursor crash tests；
- [ ] nearest 单 round trip、最多两行、复合索引命中；
- [ ] Capture 表未分区；
- [ ] 46h timeout；
- [ ] fresh reset、drift、unit、integration、frontend 全绿；
- [ ] PG18 heap/index/WAL/HOT/replay benchmark；
- [ ] Artifact locator/original_url/hot-cold 等条件项有明确 yes/no 记录；
- [ ] 权威文档与代码一致；
- [ ] 备份与回退演练记录完整。
