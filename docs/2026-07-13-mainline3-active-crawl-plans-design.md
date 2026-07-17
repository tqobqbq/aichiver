# 主线三 v2:控制反转 + 主动爬取计划(active crawl plans)

日期:2026-07-13。状态:计划执行、可选网关、首次/重写晋升主路径、单 scheduler 长期轮转与多子进程监督、
独立子进程硬超时和主动计划 selection barrier 已接线;计划本身未独立试跑验证、跨进程全局限速与
跨 scheduler claim 仍待完成(见 §11)。
前置:docs/script-runtime.md、docs/script-authoring.md、2026-07-10 GET/POST split + sweep 设计。

## 0. 一句话

平台从"规定流程的框架"变成"提供原语的库 + 受治理的运行内核":脚本用平台原语自由组合自己的爬取逻辑;
新增**主动入口**——LLM 为站点生成全量/增量计划,按各自周期被调度进内存执行,不依赖主 url 表和友链。

## 1. 用户已拍板的决策(不再讨论)

| # | 决策 |
|---|---|
| D1 | 双入口并存:被动(URL→router.py→N.py,保持现状)+ 主动(调度器到期直接调包内入口函数) |
| D2 | 持久化控制反转,**硬切换**:删除 CapturePipeline 固定流程 / SaveResult / storage_kind;脚本显式调用原语 |
| D3 | **无证据自动记录**。主动 plan 入口只按"正常返回=成功,抛异常=失败"结算;返回值自由。被动 capture 的存储身份由 runtime 通道提供,不是解析任意返回 dict |
| D4 | 主动计划的生成约定首选 gateway fetch,通常不建 get_urls;脚本仍可显式选择完整 routed capture 或 submit_url,平台不强制默认行为 |
| D5 | 提供自动计切片预算的可选 network gateway + 显式 `reserve_rate_limit` 礼貌原语;主动 fetch 不自动限速,也不禁止脚本使用其他网络方式 |
| D6 | 调度事实 = crawl_plans + **按 id 轮转的有界 ready pool + 切片预算/自动续跑**;支持常驻等待,手动 tick 仍保留 |
| D7 | 逻辑 assert = 脚本里的普通 Python 代码(LLM 探索得出),平台零机制;失败不 freeze_apex |
| D8 | 规模准备目标 10^5~10^6 个域名计划:模块缓存加 LRU 上界,包目录路径收口备分片;端到端吞吐尚未证明 |

## 2. 原语(script_api 扩展后的全集)

平台为脚本提供常用接口,全部经 `current_runtime()` 绑定。它们是便捷能力,不是脚本安全沙箱。

```
network_gateway() -> NetworkGateway                          # 自动计 plan budget;限速需显式 reserve
fetch_http(url, *, method="GET", body=None, json=..., ...) -> FetchResponse
fetch_playwright(url, *, storage_state=None, ...) -> FetchResponse # 显式 transport;不产生 URL/capture 行
reserve_rate_limit(url, *, windows=None, cost=None) -> RateLimitDecision
plan_progress(kind="explicit")                              # 长 CPU/DB 循环真实推进后的显式进度边
store_artifact(data, content_type) -> artifact_id             # 显式保存,仍不产生 URL 行
table_ensure(name, columns)                                  # 已有(ensure_custom_table)
table_insert(name, rows)                                     # 已有(write_custom_rows)
table_select(name, where=..., limit=...) -> rows             # 新增
table_update(name, values, where=...)                        # 新增
table_delete(name, where=...)                                # 新增
capture_routed_url(url, **kw) -> 脚本自由返回值               # 显式进入 routed capture;默认 ScriptBase 会建立 URL/capture 身份
render_routed_url(url)                                       # 已有
submit_url(url) / submit_urls(...)                           # 已有;主动脚本可选择性投喂主 frontier
lookup_url(url) -> UrlState | None                           # 已有
ScriptBase.standard_capture(url, *, script_id=...) -> RecordedCapture # 编号脚本的完整捕获便捷层
```

- 两种 fetch 返回同一个 `FetchResponse`。`content`（别名 `body`）始终是 bytes，同时提供
  `status_code`、`content_type` 和规范化 `cookies`；不把完整 response headers 暴露给脚本。
- 自定义表 CRUD 的 where/values 走**参数化白名单**(列名校验 + 绑定参数),不接受脚本拼 SQL 串。
- 当前自定义表名仍处于数据库全局命名空间,`script_id` 只参与 DDL 授权,不提供表 ownership/隔离;
  CRUD 也不限制为已声明表名,可信脚本可触达同 schema 的其他表。多个计划/域名可以有意识地共享同一张表,
  通过 `domain_id`/`plan_id` 等键区分状态；若 schema 不同再使用不同表名。平台不解决误用同名表造成的冲突。
  用户已明确本期不做脚本安全边界或自动命名空间。百万计划场景应优先让 schema 相同的计划共享少量
  `plan_state`/KV 风格表并用域名/计划键分区；若每个计划各建一张表,PostgreSQL catalog/DDL 规模会不可接受。
- 授权链:编号脚本生产 DDL 仍走 10 次试跑 + 评审 + 环境开关;plans.py 以 package approve 激活门
  替代独立预运行试跑。approve 只做 plans.py 语法/顶层函数预检,不验证真实网络、分页逻辑或游标推进。
- 逻辑 assert 无原语:`assert 时间有序`、`if 标题不一致: raise` 就是普通代码(D7)。

## 3. 删除项与消费者迁移(D2/D3)

删除:`SaveResult`、`storage_kind`(2 基类 + site_ai/execution.py + 3 个测试文件)、
CapturePipeline 的固定 fetch→save_data→discover_urls 时序（保留 `CapturePipeline`/`standard_capture`
作为兼容便捷层）、`execute_with_script` 对返回
dict(capture_kind/capture_id)的强制校验。

这里的“返回值自由”主要指主动 plan 入口的成败只看异常。被动 capture 仍要向应用层报告
平台刚存下的 capture 身份,正常路径从 runtime 的 `RecordedCapture` 通道读取;旧 dict 返回只作兼容 fallback。

原则:**主动 plan 的调度成败只看异常语义,不解析任意返回 dict。**被动 `receive_url`、capture runtime 通道和
render 仍保留各自的结构化边界,不能把“异常语义”外推成所有脚本入口的统一契约。

| 今天靠脚本返回值 | 去向 |
|---|---|
| run_selected 判成败(status/escalation) | 异常与否;challenge/blocked 由 fetch 内部升级结果直接落平台状态 |
| 回放 urlkey 索引更新(capture_kind/id) | 移进 store_capture 原语(数据出生地) |
| 奖励模型特征(page_topic_score 等) | 留在被动 sweep 路径,由 standard_capture 内部计算;主动路径不喂奖励模型 |
| site_ai record 持久化(record_view) | ScriptBase 默认 capture_url 内部完成(见 §4),不再经返回值转运 |
| record_trial 的 validation_report | standard_capture 在同一事务内写入;试跑 harness 仍负责外层成功/异常与 codec 验收 |

## 4. ScriptBase 的去留

保留,但降级为**便捷层而非契约层**:`ScriptBase.capture_url` 的默认实现就是
`standard_capture`(内含 codec assert_extract + record 持久化 + 链接发现),简单被动站点的 N.py
仍然五行写完;任何脚本可整体覆写,平台不假设覆写后做了什么。
路由、注册(crawler_scripts 表)、AST 合同校验(必须导出 receive_url/capture_url/render_url/render_capture)全部不变。

## 5. 主动计划:plans.py + crawl_plans 表(D1/D6)

### 包内形态

`scripts/site_packages/<id>/plans.py`(顶替删除的 autonomous_daemon.py 存根),LLM 生成,
导出自由函数,如 `full(ctx)` / `incremental(ctx)`。plans.py 与 N.py 一样注册进 crawler_scripts,
运行时以其 script_id 绑定,自定义表授权沿用现有链。计划的游标/水位线约定存于脚本选择的自定义表;
表名是全局命名空间,但不要求每个域名一张表:可共享同 schema 表并用域名/计划键分区,也可按需分表。

manifest 新增节(materialize 时持久化,approve/promote 时同步到 DB):

```json
"plans": [
  {"entry": "plans.py:full",        "interval_seconds": null},
  {"entry": "plans.py:incremental", "interval_seconds": 86400,
   "max_run_seconds": 900, "no_progress_seconds": 120}
]
```

两个 watchdog 字段可省略,省略时使用平台 settings 默认值;approve 与执行时都会按平台 min/max
边界校验。它们持久化在已批准 package manifest,不重复写进 `crawl_plans` 调度行。

### crawl_plans 表(仿 SweepState 的小状态表风格)

```sql
CREATE TABLE crawl_plans (
    id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    route_script_id      BIGINT      NOT NULL,          -- site_packages/<id>
    entrypoint           VARCHAR(200) NOT NULL,          -- "plans.py:incremental"
    interval_seconds     BIGINT,                         -- NULL = 一次性(全量)
    status               VARCHAR(20) NOT NULL DEFAULT 'active',  -- active|paused|degraded|done
    next_run_at          TIMESTAMPTZ NOT NULL,           -- 注册时加抖动错峰
    last_run_at          TIMESTAMPTZ,
    consecutive_failures INT         NOT NULL DEFAULT 0,
    last_error           VARCHAR(500),
    UNIQUE (route_script_id, entrypoint)
);
```

上面是逻辑 schema；当前 SQLAlchemy `CrawlPlan` 模型负责实际建表（不同数据库的自增/DEFAULT
语法可能显示为 `BIGSERIAL` 等），不要把示例 DDL 当作迁移文件。用户明确选择物理删除
`ix_crawl_plans_due(status,next_run_at)`，当前 ORM metadata 不再声明任何 due-time 索引。仓库保留
squashed `0099_final_schema` 作为全量基线，并新增 `0100_drop_crawl_plans_due_index` 增量 revision：
新建库在 0099 阶段已因当前 ORM metadata 而不创建该索引，0100 的 `DROP INDEX IF EXISTS` 是 no-op；
已执行旧版 0099、物理上仍有该索引的数据库执行 `alembic upgrade head` 时会真正删除它。schema readiness
的期望 head 也已更新到 0100，所以只 stamp 在 0099 的数据库会保持 not-ready，直到完成升级。

### 调度循环(已选:单 scheduler id 轮转 + 最早闹钟等待)

`ActivePlanScheduler` 是进程内调度前沿,持久事实仍只在 `crawl_plans`。一轮的行为是:

1. 轮开始时记住当前 active 最大 id,按 `id ASC` 分批扫描到该尾部;本轮中途新增的计划下一轮可见。
2. SQL 以 Python UTC `due_cutoff` 绑定 `next_run_at <= :due_cutoff`,返回的 plan id 进入有界 ready pool
   (默认容量 `2 * plan_workers`);池未满就从当前
   scan id 继续查,池满则先让 worker 消费,之后从原位置续扫。
3. `CrawlPool` 的计划槽有空时从 ready pool 取 id,提交到现有线程池;每个计划槽里的 supervisor 再为该次执行
   启动一个全新的独立 subprocess,子进程自己打开 Session。**一个 scheduler 不等于一个子进程**:
   同时在飞的主动 plan 子进程上限是 `plan_workers`,默认 1 只是保守配置;设为 4 就可同时监督最多 4 个
   plan 子进程。每个子进程只执行一个 slice,结束后立即 reap,不是常驻进程池。持续 due 的
   `BudgetExhausted` 计划必须等 id 游标走完本轮,下一轮才能再入队,因而不会越过同轮后面的其他 due 计划。
4. 完整一轮没有可派发 due（未到期，或 due id 已在 ready/in-flight）时,查询最早可派发
   active `next_run_at` 并休眠;
   `plan_poll_seconds` 是休眠期间复查最早闹钟的上限,用于发现其他 Session 新注册的更早计划,复查时
   不会重复做应用层整轮 id 轮转，但因物理删除 due-time 索引，这条 SQL 可能扫描所有 active 行并为
   `ORDER BY next_run_at,id LIMIT 1` 做排序/top-N；周期复查会重复支付该读取 CPU/I/O 代价。ready id
   真正启动前还会在父进程和子进程各复核一次
   `status='active' AND next_run_at <= now`;若 package re-arm 已把它推到未来,本次返回 `cancelled`,
   不会提前执行新计划。

挂载点仍是 `CrawlPool.crawl`:sweep worker 与 plan worker 使用各自槽位。`crawl()` 本身没有 wall-clock
截止时间,是 daemon/service 的常驻入口;即使暂时没有 URL 或 active plan 也会低成本等待后续注册。
CLI `frontier-loop` 默认同样常驻,不再提供 `--max-seconds`;可选 `--max-iterations` 只是测试/诊断用的
非时间边界,并且合计 sweep dispatch 与 plan slice。`run-topic` 是独立的批处理工作流,仍保留自己的
`--max-seconds`。`--workers 0` 单线程路径也可常驻,但它与
`webarchiver plan-run [--plan-id N [--force]]` 仍是简单轮换/tick 实现,不是上述有界 ready-pool 调度器。

这套方案保持“固定本轮成员、due 行按注册 id 轮转”的公平语义。所有自动、单线程和手动 tick 都使用同形查询:

```sql
WHERE status = 'active'
  AND id > :scan_id
  AND id <= :round_tail
  AND next_run_at <= :due_cutoff
ORDER BY id ASC
LIMIT :batch
```

`:due_cutoff` 是调用方绑定的 Python UTC 时间,不用 PostgreSQL `now()`；后者在长事务内是 transaction-stable,
可能让常驻 Session 一直看到旧时间。SQL 只返回 due 行,应用每批最多物化 `batch` 个 id。游标沿已返回的
due id 前进；若查询为空,就证明在当前 cutoff 下 `(scan_id, round_tail]` 没有剩余 due 行,可以完成本轮。
未来行无需逐条搬到 Python,本轮中途新增且 id 大于 `round_tail` 的计划仍留到下一轮。

当前只有主键 id 可为这条轮转查询提供有序 range scan；数据库在 `(scan_id,round_tail]` 内边扫 id
边过滤 `status/next_run_at`。`LIMIT` 只约束返回量，不保证只检查 `batch` 行：例如区间内 100 万行只最后
2 行 due，一次查询就可能检查接近 100 万个主键条目/表版本后才返回 2 行。最早闹钟查询又是另一次
无 due-time 索引的 active 集合扫描/排序。这些是用户为了避免频繁 `next_run_at` 索引维护、WAL 和降低
HOT update 机会而明确接受的读路径代价，百万计划/due 极稀疏时必须用真实 PostgreSQL 实测。
只有 due 计划已经在 ready/in-flight 集合中时,调度器按“最早可派发计划”停车；计划槽全满时
`CrawlPool` 也不再触发 refill。
当前仍沿用“一个数据库只有一个 plan scheduler 进程”的契约,没有跨进程 claim/lease。

#### 已否决备选:`due-first` 调度主序 + 持久公平游标（仅保留分析记录）

当前 ID 范围查询保留 due predicate，但用户同时明确选择删除 due-time B-tree。下面只保留如果未来
重新选择 due-first 时需要的组件分析，不代表当前 schema 存在这些索引:

- **due-first eligibility scan**只回答“现在谁有资格运行”。典型查询是
  `WHERE status='active' AND next_run_at <= :due_cutoff`,同样绑定 Python UTC cutoff,走
  `(status,next_run_at,id)` 索引,不读取尚未到期的
  绝大多数计划。
- **公平游标**只回答“已有资格的人里下一个轮到谁”。若永远取 due 查询第一页,小 id、相同时间戳或
  不断 `BudgetExhausted` 的计划可能反复出现在前面;游标把 due 集合当成一个环,记住上次检查/派发到的位置。

一种保持现有公平语义的实现如下:

1. 记录一个可持久化的 `fair_cursor_id`,并在一轮开始时记录 Python UTC `due_cutoff`。
2. 先查 `next_run_at <= due_cutoff AND id > fair_cursor_id`,按 `id ASC` 分批填充 ready pool。
3. 扫到当前 due 集合尾部后,从最小 id 回绕,只补 `id <= fair_cursor_id` 的 due 行;完成回绕才算一轮。
4. ready/in-flight id 仍被排除;游标按“已检查”推进,而不是等任务成功后才推进。因此一个计划即使
   `BudgetExhausted` 后立刻再次 due,也要等本轮其他 due plan 得到一次机会后才能再入池。
5. 一轮没有 due 行时,由该备选方案新建的资格辅助索引取最早未来 `next_run_at` 并等待。新注册或刚变 due 的行进入下一轮,
   不要求扫描全部 active id。

例:数据库有 1,000,000 个 active plan,此刻只有 id=23 和 id=900000 到期。当前 SQL 只向 Python 返回这两个
候选,但无 due-time 索引时数据库会按 id 范围扫描并过滤；due-first 方案的价值是通过新的资格索引让
低 due 密度下的访问路径更可预测。若 id=23 每次都预算耗尽并立即续跑,公平游标在派发 23 后继续走到
900000,不会让 23 连续占满 worker。

它的代价也要说清楚:

- 公平对象从“全部注册计划”变成“当前已经 due 的计划”;未到期计划本来就没有执行资格,通常这是更有用的公平定义。
- 查询和游标恢复比纯 id 扫描复杂;若要求进程重启后仍保持轮转位置,需持久化一个很小的 scheduler state,
  否则重启会从头开始,但不会丢计划——所有资格事实仍在 `crawl_plans`。
- 当 due backlog 本身就有几十万行时,仍然必须逐步处理这几十万行;索引只能避免扫描未到期的 N-D 行,
  不能消除真实欠账。
- 当前是单 scheduler,所以游标只负责公平,不负责互斥。若将来允许多个 scheduler,仍必须另加 claim/lease;
  公平游标不能替代执行所有权。

结论:用户最终选择固定 round-tail + id 轮转,不实现 due-first 主序 + 持久公平游标，也不保留
due-time B-tree。下面的成本分析仅作容量评估背景。

#### 物理删除资格/最早唤醒 B-tree 的读写取舍

删除 `(status,next_run_at)` B-tree 后，每次结算修改 `next_run_at` 不再为这棵索引写新 tuple，因而减少索引页
写入、WAL、dead index tuple 和 autovacuum 工作；在其他条件满足时，也不再因修改该索引列而必然阻断
PostgreSQL HOT update。但这不是免费优化：代价转移到 due 稀疏的 id 范围扫描与每次最早唤醒查询。

若未来用实测证明读代价不可接受，候选是重新引入 partial covering index:
`(next_run_at,id) WHERE status='active'`。它更小,可直接支持“最早 due + LIMIT”;但“按 id 环形公平”与
“按 next_run_at 高效范围扫描”不是同一个排序。可以在 due 候选 D 很小时对 D 个 id 排序,或把公平游标改成
`(next_run_at,id)` 复合位置。若坚持全局 id 环,又额外建立 `(status,id,next_run_at)`,会增加一次索引维护且仍
可能扫描大量未到期行。

密度决定胜负:

- N=1,000,000、D=2 时,如果有资格索引，候选路径可接近 `O(log N + D)`；当前无该索引，按 id 扫描过滤的
  最坏读路径接近 `O(N)`，最早唤醒也可能处理全部 active 行。
- D 接近 N 时,严格 id 扫描本身是顺序的；资格索引也必须处理整个 backlog,若还对 D 排 id 顺序,
  可能因排序、随机页访问和低 visibility-map 命中而更慢。
- 1,000,000 个日计划平均约 11.6 次结算更新/秒,小时计划约 278 次/秒；若全部每分钟运行则约
  16,667 次/秒,此时 WAL/VACUUM、实际执行吞吐和持续 `BudgetExhausted` 热行会比选择查询本身更早成为瓶颈。

因此应使用真实 PostgreSQL 构造不同 due 比例、active 行数与更新频率,比较删除前后的
`EXPLAIN (ANALYZE,BUFFERS,WAL)`、索引大小、dead tuples 和 autovacuum。低 due 密度通常受益于
`next_run_at` 资格辅助索引，所以这次删除是明确的“降低写放大、接受读放大”选择，不应误写为百万计划
场景下的无条件性能优化。长期高 due 密度意味着系统执行能力不足,索引不能消除真实 backlog。

### 切片与续跑(D6)

- 每次调用给预算(`plan_max_fetches`/`plan_max_seconds`,settings);gateway/capture 入口计数,超限抛
  `BudgetExhausted`。这里的 fetch 次数是逻辑 gateway/capture 调用数,不是升级链路内部每一次物理重试/发包数。
- 脚本契约只有一条:**边跑边把游标写进自己的表,让 BudgetExhausted 直接飞出去。**
- 调度器结算:
  - 正常返回 → 一次性计划 `status='done'`;周期计划 `next_run_at = now + interval + jitter`,failures 清零
  - `BudgetExhausted` → 不算失败,`next_run_at = now`(下个 tick 续跑)
  - 其他异常 → `consecutive_failures += 1`,`last_error` 截断存,`next_run_at` 照常后滚;
    达阈值(`plan_degraded_after`,默认 5)→ `status='degraded'`(= 修复信号,LLM 重写流程消费它);
    **永不 freeze_apex,内容归档照常**(D7)
- 会话事务:正常返回与 BudgetExhausted 提交;其他异常回滚数据库写入(游标同滚,重跑幂等)。这不回滚已发出的
  网络副作用或 artifact 存储后端已经写出的物理字节,脚本仍需自行保证幂等。
- 硬终止:父进程同时监控总 wall-clock 和无进展时限。gateway 开始/完成、成功写入自定义表/Artifact,
  以及脚本在游标或 durable batch 真正推进后调用 `plan_progress()` 才刷新无进展计时;“进程仍活着”不算进展。超时依次对独立进程组发
  SIGTERM、等待 grace、SIGKILL 并 reap,然后用 `(status,next_run_at)` 快照 CAS 记普通 failure/degraded。
  纯 CPU 卡死即使不报告进度也会被总时限终止。被强制诊断运行的 paused/degraded/done 计划超时只返回
  `diagnostic_failed`,不改其生命周期证据。

## 6. 进程内礼貌限速原语 + 可选 gateway(D5)

`ApexThrottle` 是每进程一个 `RLock + OrderedDict` LRU,唯一 key 是 `apex_domain.id`。一个 **policy** 是一组
AND 关系的 windows；每个 **window** 是 `(duration_seconds, capacity)`。一次 `peek/reserve` 带一个正整数
`cost`，只有每个窗口都满足 `count + cost <= capacity` 才允许；`reserve` 允许后在同一把锁内把所有窗口
`count += cost`。同一 apex 的相同 duration 即使由不同脚本给出不同 capacity，也会共享已有 count。过期窗口在判断时逻辑视作 count=0；任一窗口
拒绝时,end/count 全部不变,
只允许 LRU touch 与 denial metrics 变化。拒绝的 `retry_after` 取所有耗尽窗口 end 的最大剩余时间。
若单次 cost 已大于 policy 中任一 window 的 capacity，则无论等多久都不可能准入；`peek/reserve` 会立即
抛 `ValueError` 报配置错误，而不是返回 `retry_after=0` 让 scheduler 忙循环。

平台默认 policy 是 `((30,30),(3600,500),(86400,1500))`。被动发送在发包前按**预知意图**计费：HTML/
document（以及无法确定的类型）cost=10，明确 CSS/asset 等非 document cost=1。`ScriptRequestSpec.request_kind`
可显式覆盖 URL 扩展名分类，`request_cost` 可作为更底层 seam 显式指定。响应回来后才发现 HTML 或非 HTML
不会追补或退款，本次只使用发送前的分类。实际 routed script 的现场 reserve 是权威原子判断；CrawlPool
不能在路由执行前用平台默认 policy 做全局 peek，否则会误拦脚本明确放宽或禁用限速的 URL。

状态有显式容量；用户已接受 LRU 淘汰和 scheduler 重启会恢复额度。当前每个新 spawn plan slice 仍从空
LRU 开始，所以尚未满足用户后来确认的“跨进程全局限速”。它不建表、不使用 PostgreSQL advisory lock,
目前不承诺父 sweep、主动子进程或多 Pod 共享；待在父进程 broker 与 Redis 原子实现之间确认共享范围后再接线。
被动路径明确分两阶段：`SweepFrontier` 先按固定 round-tail/id 从 `get_urls` 分批补入进程内 FIFO `deque`；
主线二 fast-feedback lane 在普通队列前优先选取，等价于前插。第二阶段把 URL 派给 worker，脚本 reserve
拒绝时抛 `RateLimitDeferred`，Frontier 在同一把锁内释放 selected、把 item 回普通 FIFO 队尾，再允许 outcome
flush 计算 watermark，因此崩溃不会跨过这个未抓 URL。coordinator 为本圈维护 attempted-id 集合，同一 URL
每圈最多派发一次；并发 worker 全部完成归类后，只有整圈结果全为 `rate_limited` 才等最早 retry。任一 URL
捕获、普通失败或其他非限速结果都会开始下一圈。长 retry 等待以短 idle poll 检查新 fast-lane 前插，也会与
主动计划闹钟取更早唤醒，不隐藏新训练 URL 或 plan。fast id 若早于生产事务 commit 被另一 Session 观察，暂时
查不到的 id 会在 30 秒 monotonic TTL 内放回 lane；rollback/commit failure 留下的永久 ghost 超时淘汰，明确
deleted/suppressed/paused 则立即丢弃。拒绝只阻止**下一次**发送；对可重放 GET,
前一个 tier 可能已经发出，之后回尾重试可能重复首个 GET,属于 at-least-once 网络副作用。
POST 是 fire-once,首响应后不会进入第二次发送,因此不存在该重放路径。

默认 windows 来自 Settings（环境变量可用 JSON 数组配置）；`CapturePipeline.rate_limit_windows=None`
表示继承运维默认。任何显式 class tuple 都**完整替换**默认 policy，可任意加严或放宽；空 tuple `()` 表示该脚本
不使用 fixed-window 限速。脚本还可重写薄 `reserve_rate_limit(apex_id, *, url, cost=...)` wrapper 做逐 URL 决策，
直接返回 `True` 即允许本次发送且不消费 LRU。旧 callback 只接 `apex_id,cost` 仍兼容。因为 policy 取决于实际
routed script，CrawlPool 不能再用全局默认 policy 预检并提前拒绝；权威准入发生在脚本进入
`CaptureOrchestrator` 后，`RateLimitDeferred` 回到第二阶段队列轮转。
裸 OrderedDict 不暴露给脚本,原子 primitive 由 runtime 共享。主动 `fetch_http` / `fetch_playwright` 默认
不消费限速;计划若需要,显式调用 `reserve_rate_limit(url, windows=..., cost=...)` 并根据 decision 自行等待/让出
slice。主动 API 未显式给 cost 时使用与被动路径相同的 URL 发送前分类：document/HTML 或无法判断的类型
cost=10，明确非 HTML 静态资源/数据/压缩包 cost=1；显式正整数 cost 仍可覆盖分类。

这不是强制网络边界。脚本可以选择别的库或自定义 provider;代价是这些请求不进入 gateway 的
plan fetch 预算。两个主动 transport 只负责预算
和请求本身,不会运行 capture escalation,也不会更新 apex/session/proxy 学习事实,更不会写
URL/capture/artifact 行;需要完整升级链路时应显式调用 `capture_routed_url`。
脚本显式 reserve 后即使最终没有发包也不退款;fixed-window 限制的是已开始请求的 cost 总量,没有同 apex 单在飞保证,
也没有平滑最小间隔。HTTP redirect、Playwright 子资源等是否逐项调用 reserve 由具体脚本/provider 决定。

## 7. 规模加固(D8)

- `loader._MODULE_CACHE` 加 LRU 上界(默认 4096 模块);逐出安全——运行中的帧持有模块引用,
  Python GC 保证不被拔地毯,逐出只是允许回收。
- 生产包目录路径构造收口到最低层 `site_package_dir_in(scripts_root, script_id)`；当前平铺不变,
  未来分片(`site_packages/<id%1000>/<id>/`)= 改一个函数 + 一个搬迁脚本,本期不做。
- 注册 10^6 个"每天一次"必须错峰:next_run_at = 注册时刻 + interval × uniform(0,1)。这只是存储/派发准备,
  不是已验证的 10^6/day 执行 SLA。

## 8. 生成侧接线(site_ai)

- WRITE 提示词追加:可选生成 plans.py;效率捷径必须由脚本内持续验证的逻辑 assert 背书
  (例:增量只看第一页 ⇐ 每次运行验证结果按时间降序;失败则本次降级深翻页并抛异常让计划记失败)。
- materialize 只把 `manifest.plans` 和 `plans.py` 注册到 staging; approve/promote 阶段再解析 manifest
  并 upsert `crawl_plans` 行(带抖动);包冻结/重写时 pause 其计划。
- `status='degraded'` 会在显式进入 package rewrite 时加入修复上下文,重写通过后复位 active；当前没有扫描
  degraded plans 并自动选站/触发重写的后台消费者。

## 9. 实施阶段(TDD,每阶段绿灯)

| 阶段 | 内容 |
|---|---|
| P1 | 原语补全(table CRUD 参数化)+ 删 SaveResult/storage_kind + 异常语义接线(execute_with_script/run_selected/site_ai)+ standard_capture 默认实现 |
| P2 | ApexThrottle 显式 reserve 原语 + 可选 NetworkGateway(`fetch_http`/`fetch_playwright`,统一 `FetchResponse`、自动计预算但不自动限速);不把网络绕过治理当作本期安全边界 |
| P3 | crawl_plans 表 + id 轮转 ready pool/长期等待 + 单线程/plan-run tick + BudgetExhausted 切片续跑 |
| P4 | manifest.plans → 注册/晋升/冻结接线 + plans generation guide + degraded 信号进入显式 rewrite context（无自动消费者） |
| P5 | 模块 LRU + 生产 package path 收口 + 错峰抖动 |
| P6 | 每次 plan 独立 subprocess + wall/no-progress watchdog + manifest 超时配置 |

## 10. 非目标

- 不做证据/台账/record_check(D3);不做每计划独立 daemon 进程;
- gateway 主动 fetch 不喂奖励模型、不进 get_urls/sweep;脚本显式 capture/submit 时除外;
- 目录分片本期不实施(仅收口)。

## 11. 实现备注(2026-07-14)

落点与设计的少量偏差:

- 自存储爬虫的声明从结果 magic key(`_site_ai_storage_kind`)改为 codec 合约字段
  `record_identity.url_to_record_cardinality == "none"`,平台以 render-back 验收。
- 遗留 dict 返回(带 `capture_id`)在 worker/execute 侧保留为 fallback 通道,
  外部撰写、从不调用存储原语的模块继续可用;平台自己的判定只看 RecordedCapture。
- 生产 package path 收口落在最低层 `paths.py`(`site_package_dir_in`/`site_packages_root_in`),
  routing/worker/bootstrap/agent_targets/site_ai.package_paths 全部经由它;未来分片只改这两个函数。
- 模块缓存 LRU 上限为 `settings.script_module_cache_entries`(默认 4096),
  淘汰同时弹出 `sys.modules`,内存可真正回收。
- crawl_plans 注册发生在晋升(approve)时而非物化时:staging 试跑永远不会排程。
- 主动生成侧首选入口是 `fetch_http` / `fetch_playwright`:两者都返回统一 `FetchResponse`
  (`content`/`body` 是 bytes,另有 `status_code`/`content_type`/`cookies`),带切片计费但不自动限速,也不写 URL/capture;
  `capture_routed_url` 与 `submit_url` 分别是显式完整捕获和显式 frontier 选择。脚本若使用
  `requests/httpx` 等裸网络,请求不会进入 gateway fetch 预算；需要限速时先显式 `reserve_rate_limit`。
- 被动限速是 apex-id fixed-window AND + 进程内 LRU；没有数据库表、serial lock 或跨进程保证。主动 plan
  每个 slice 的 LRU 从空状态开始。该机制也不等于 plan claim:多 scheduler 在 crawl_plans 尚无 claim/lease
  时仍可能重复执行同一计划。
- 嵌套 routed capture 的 ScriptTrial 不再提前 commit,child capture/trial/URL/index 共享 savepoint。
- 新 storage primitive 的 replay index 写入失败会随 capture 事务回滚;旧的 post-commit 调用保持 best-effort,
  可显式要求 strict error。
- freeze 保留 degraded 状态作为 rewrite 证据;approve 对 manifest plans 做集合对账;
  手动运行非 active 计划必须显式 `--force`。此时是一次诊断执行，不是 resume：
  会提交脚本自己的成功写入，但不改变计划的 status/next_run/failure 证据。
- CrawlPool 已接 `ActivePlanScheduler`:按 active id 轮转进入有界 ready pool;完整空轮会睡到最早
  `next_run_at`;`crawl()` 与 `frontier-loop` 默认常驻。`--max-iterations` 仅作为合计 sweep+plan dispatch 的
  显式诊断边界,`run-topic` 才保留独立 wall-clock 边界。
- scheduler 派发的 ready id 以 `require_due=True` 进入 `PlanProcessExecutor`/`PlanRunner`；package re-arm
  后变为 future 的旧 ready id 会在启动子进程前返回 `cancelled`。手动 `plan-run --plan-id` 不设置该标志,
  保留立即执行/诊断语义。
- `BudgetExhausted` 计划在下一轮可立即续跑,但同一轮不会越过游标后面的其他 due plan。
  计划表没有跨进程 claim/lease,因此必须遵守单 scheduler 进程约定,否则可能重复执行。
- 计划 runtime 会托管事务;计划内调用 `ScriptBase.standard_capture` 只落到当前事务/savepoint,
  不会自行提前提交。普通被动脚本仍可沿用独立调用时的提交行为。
- `plan_max_seconds` 仍只是 gateway/capture 入口的合作式切片预算;硬边界由 `PlanProcessExecutor` 的独立
  subprocess 提供。平台默认 `plan_process_timeout_seconds`/`plan_process_no_progress_timeout_seconds`,
  manifest 可按计划覆盖但必须落在 settings min/max 内。gateway 开始/完成、成功的自定义表/Artifact 写入和
  `plan_progress()` 会刷新真实进度；裸网络若卡死不会刷新,最终由 no-progress 或 wall-clock timeout 杀死。
- 超时会回滚子进程尚未提交的数据库事务,但远程请求、对外 POST 和 artifact 后端已经写出的物理字节
  不具备事务回滚能力;计划必须用幂等键/游标处理 at-least-once 外部副作用。
- package 重写/冻结使用共享 **selection barrier**,不是 execution revocation barrier。gate 保持到外层 root
  transaction commit/rollback；发布期间新的 manifest/router/N.py 和 `plans.py` entrypoint 选择等待，尚未启动
  子进程的 plan dispatch 可以返回 `cancelled` 后由后续轮次重试。已经选完 module/function 的主动 plan、被动
  capture、render/API frame 都保留旧 Python 引用并自然结束；发布不会因 token 变化杀进程，也不会拒绝旧 frame
  的 commit。生产目录 backup 保留到 root transaction 结束，commit 失败会先恢复旧文件再开 gate。
- approve 对 manifest plans 做就地集合对账：未变化的 active `entrypoint + interval_seconds` 保留原
  `next_run_at`/CAS token，因此已选择的旧 frame 可以正常结算；删除、改周期、freeze/pause 等治理变更仍会修改
  plan 行，旧 frame 最终 CAS 失败时其尚未提交的同一事务会回滚。这是“旧代码可自然执行完”与“新治理状态不能被
  旧 schedule 覆盖”的边界。
- watchdog 与 package 发布完全解耦。wall-clock/no-progress 超时仍会硬杀卡死的 plan subprocess。POSIX child
  以独立 process group 运行；父进程在发 SIGTERM 前固定该 PGID，即使 group leader 在 grace 内先退出，只要
  原组仍存在，grace 到期仍会向原 PGID 发 SIGKILL。正常继承该组的后代因此也会被终止；脚本若主动
  `setsid`/double-fork 逃离进程组则不在保证内，这里不是恶意代码沙箱。被动 capture 的
  `ProcessPoolExecutor` 超时仍只取消 Future，运行中的 worker 可能继续完成。
- 新的两级路由决策实时切换：apex → package 直接读取已提交的 `route_script_id`,不使用 TTL cache；package →
  `N.py` 在 publication shared-read guard 内读取 manifest/router/注册行。发布 gate 关闭期间外部新请求等待,
  publisher Session 可读取自己的未提交版本；commit/rollback 开 gate 后下一次路由立即读取对应版本。
  模块 LRU 指纹含 device/inode/mtime/ctime/size,同 size/mtime 的原子 router 替换也会重载,旧 frame 的 module
  引用仍然有效。旧 frame 后续发起的 nested route 是一次新路由决策,因此使用当时最新 generation。
- 同一 `script_id` 已有 `publishing=true` 时,第二个 publisher 在文件锁内 fail-fast,不会覆盖现有 token 或并发
  修改生产目录。publisher 崩溃仍会遗留 fail-closed gate,需要运维确认事务/文件状态后恢复；系统不按 PID
  自动猜测所有权,避免 PID 复用造成错误开 gate。
- selection barrier 要求相关进程看到同一套 package/runtime 文件系统并支持 POSIX `flock`。新选择默认最多等待
  10 秒；被动 route 超时会向调用方报错，主动 plan entrypoint 超时则作为 `cancelled` 返回，不增加 failure/degraded
  证据，后续调度轮可重试。
- `--force` 必须与 `--plan-id` 一起使用；对 paused/degraded/done 计划是一次诊断执行，成功、预算耗尽或失败
  都保留原 status/next_run/failure 证据，不自动恢复 active，结果以 `diagnostic_*` outcome 返回。
  对 active 计划，指定 `--plan-id` 本来就会忽略 `next_run_at` 立即运行，额外加 `--force` 没有更多效果。
- 自定义表的 `migration_id` 目前只是 DDL 预览哈希,没有 schema ALTER/迁移执行;计划游标表的列变更需另行处理。

## 12. 不要求提供调度 SLA:`next_run_at` 只是下限

SLA 是对外承诺“最迟多久开始/完成”,不是启用主动调度所必需的配置。用户已明确本系统不设置调度延迟上限,
因此当前语义是 **best-effort / not-before**:

- `next_run_at` 只表示“这个时间之前不得执行”;达到它以后计划进入可执行集合,但没有“必须在 X 秒内启动”的 deadline。
- `interval_seconds` 当前从上一次正常完成时刻计算下一次最早执行时间,并带抖动;它不是固定墙钟 cron,
  也不会为了补偿一次晚启动而压缩下一周期。
- ready pool 满、worker 全忙、脚本自行选择限速等待、数据库变慢或 backlog 过大时,实际开始时间可以继续后移,
  调度器不会因为“迟到”把计划判失败。
- `max_run_seconds` / `no_progress_seconds` 仍然有意义,但它们限制的是**已经启动的单个 slice**多久后被杀,
  不是从 `next_run_at` 到开始执行的上限。

所以可以完全不提供 p95/p99 调度延迟、完成时限或周期新鲜度 SLA。代价只是:代码可以声明调度正确、超时可控,
却不能声明“100 万个日计划一定在到期后 N 分钟内启动”。容量数据仍值得采集,用于选择 `plan_workers`、
ready pool 大小、评估无 due-time 索引的读放大，但它是调优输入与观测信息,不是用户必须给出的契约。
