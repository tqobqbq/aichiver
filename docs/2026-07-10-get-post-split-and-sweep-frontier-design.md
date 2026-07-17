# GET/POST 分离 + 轮转扫描调度 + 进程内缓存 —— 设计定稿(2026-07-10)

状态:**已决策,待实施**。本文记录 2026-07-10 关于"内存缓存 / 多核并发 / url 表去 state 化 / GET-POST 分离"的完整讨论结论,是下一轮简化手术的规格说明。

---

## 0. 背景与动机

三条线索汇合成这次重构:

1. **内存缓存诉求**:探索发现最热的重复读是编码本逐次 SELECT(每条 URL 落库 2~3 次)、
   scorer 版本每批一查、升级链路 per-apex 重复读;而 codec 模板编译已有内容寻址缓存
   (`site_ai/template_tree/plan.py`),无需再动。
2. **写路径诉求**:希望"写表不立即写,内存攒批异步写"。阻碍是 `urls.state` 既当队列指针
   又当跨进程互斥锁(claim 租约),锁不可缓冲。
3. **简化 mandate 延续**:scorer 版本机制、POST retry-safe/人工兜底链路属于企业味残留,
   与三支柱目标(论坛/博客/个人站只读存档)不匹配。

结论:把"谁该被抓"的协调从数据库挪进程序内存,url 表退化为追加日志 + 事实记录;
GET 与 POST 在 schema 层面彻底分离。此后写路径缓冲、进程内缓存全部变为安全操作。

## 1. 现状盘点(2026-07-10 核对代码)

**已经建成的部分**(无需改动,方案的一半已存在):

| 组件 | 现状 |
|---|---|
| capture 分离 | `get_captures` / `post_captures` 已是两张表(`db/model_captures.py:70,94`) |
| post_capture 请求体 | `post_captures.request_body_id` 已存在(非空),响应挂 `response_artifact_id` |
| request_body 内容寻址 | `request_bodies` = `artifact_id` + `request_content_type_code`(`model_captures.py:52-67`),即请求体本体已复用 artifact 去重存储 |
| 回放索引 | `replay_urlkey_capture_index.capture_kind` 已区分 get/post |
| codec 计划缓存 | `template_tree/plan.py`:sha256 内容键 + LRU + 锁 + info/clear,范式良好 |
| 在线模型落盘 | FTRL 模型纯内存训练,每 `frontier_model_save_every_updates` 次更新才写盘一次,loop 退出兜底(`ai/online_model.py:130-142`)——"训练固定间隔落盘"已实现 |

**要动手术的部分**:

- `urls` 单表混装 GET/POST:`method_code`、`request_body_id`、`request_retry_safe`、
  `idempotency_key`,三个条件唯一索引实现 POST 身份(`db/model_frontier.py:18-60`)。
- `urls.state` 六态状态机(queued/inflight/fetched/failed/pending_human/post_completed)
  + `claim_url` 原子租约(`application/frontier_repository.py:66-100`)
  + `park_expired_unsafe_post_claims`。约 20 个文件引用 state/pending_human,
  约 10 个文件引用 retry_safe/idempotency_key。
- `topic_scorer_versions` 表 + `topic_scorer_training.py` 训练/激活链路 +
  `active_topic_scorer_version` 每批查询盖章(`frontier_projection_service.py:69-81`)。
- 编码本 `BidirectionalCodebook.get_or_create` 每次调用发 SELECT,零缓存
  (`db/codebooks.py:17-32`)。

## 2. 决策清单

| # | 决策 | 关键理由 |
|---|---|---|
| D1 | urls 拆成 `get_urls` / `post_urls` 两张表 | get_urls 是巨表(目标 10^9 行),保持最窄;POST 列不再污染 GET 行;三个条件唯一索引消失 |
| D2 | 删除 `state` 状态机与 `claim_url` 租约 | 单爬取进程 + 内存队列后互斥由线程锁承担;DB 只记事实 |
| D3 | 调度 = 轮转游标扫描(sweep),仅作用于 get_urls | 发现序爬取,支持无限轮次重访(10^11 captures ≈ 每 URL 百轮);topic_score 只在准入时过滤,不参与排序 |
| D4 | POST 一次性执行(fire-once),永不排队、永不框架级自动重试 | 消除"结果未知需人工裁决"的前提;retry-safe 校验、pending_human、人工兜底链路整体删除。注意:端点级不保证只调一次(见 §5) |
| D5 | POST 身份 = 端点级;请求体只记录在 post_capture 上 | `post_urls` 不含 request_body_id;同一端点多次不同体的调用是多条 post_captures |
| D6 | 删除 scorer 版本机制 | 权重/阈值回归代码常量;顺带消灭"缓存点②" |
| D7 | 并发 = 单进程 + 线程池；实施时改为 per-apex fixed-window LRU | I/O 主导 + C 扩展释放 GIL；不换语言、不上 asyncio。当前不承诺同 apex 单在飞或完成后最小间隔 |
| D8 | 编码本改为启动全量装入的进程内双 dict,write-through | 每 URL 消除 2~3 次 SELECT;追加式无需 TTL;需 trial-schema 分桶 + 线程锁 |
| D9 | 完成回写(last_attempted_at 等)内存攒批异步刷库 | state 删除后它是纯事实记录,不再承担互斥,缓冲安全 |
| D10 | 不引入 Redis / cachetools;缓存工具 = 手写轻量模块 | 正确性在 Postgres,读缓存容忍每进程陈旧;仿 plan.py 模式(锁+LRU/TTL+info/clear),零新依赖 |
| D11 | 所有 id 列迁移 BIGINT(get_urls/post_urls/两张 captures/artifacts/replay 索引及全部引用列) | 现状全是 int4(`Mapped[int]` 默认 Integer,如 `model_captures.py:73`),≈21 亿耗尽;10^11 captures 目标必须 int8。趁表重建一次到位 |

## 3. 目标 schema

### 3.1 get_urls(轮转扫描的唯一对象)

- 身份:`(full_domain_id, scheme_code, path)` 唯一(现 `uq_urls_without_request_body`
  去掉 method_code 后的形态)。
- 不再有:`method_code`、`request_body_id`、`request_retry_safe`、`idempotency_key`、`state`。
- 保留/沿用:`last_attempted_at`(轮次判据,失败也更新)、`last_error_kind`(失败诊断,
  成功时清空)、`topic_score`(准入过滤用)、`is_deleted`、时间戳列。
- 删除 `request_method_codes` 码表(方法信息由表名承载)。

### 3.2 post_urls(端点注册表,无调度语义)

- 身份:`(full_domain_id, scheme_code, path, request_content_type_id)` 唯一。
  比 get_urls 多的一列 `request_content_type_id` 表示端点方言(form vs JSON);
  实际发送的请求体的内容类型仍由 `request_bodies.request_content_type_code` 记录,
  两者层次不同(端点级 vs 请求级)。
- 无 `last_attempted_at`/轮转列:POST 由站点脚本在 capture 会话中显式发起,不进队列。

### 3.3 captures 与 request_body(已建成,仅确认)

- `get_captures`:响应 `artifact_id`;`post_captures`:`request_body_id` + `response_artifact_id`。
- `request_bodies` = artifact 引用 + 内容类型,天然去重(同一表单体千次复用一行)。
- 迁移:现有 `urls` 按 `method_code` 拆到两张新表;沿用既有 DDL 重建管线(无 .py 迁移)。

## 4. 调度:轮转游标扫描(sweep)

程序内存维护一个锁保护的 FIFO `deque`。调度分两阶段：第一阶段按固定 round-tail/id 从
`get_urls` 分批补入队列；主线二 fast-feedback lane 在普通补批前优先出队，语义等价于对该 FIFO
前插。第二阶段从队首派发，实际 routed script 在 transport 前做权威限速判断；若返回
`RateLimitDeferred`，该 URL 不写 `last_attempted_at`，而是原子回到同一 FIFO 队尾。位置状态分两层,
**语义不同,不可混用**:

- 内存 `scan_id` —— 补充批的扫描前沿,领先推进,不持久化;
- 持久化 `cursor` —— **连续完成水位**:仅当某 id 之前所有已选取项的结果都已刷库时才推进,
  且**与完成攒批在同一事务中更新**(单行 meta 表,同时持久化 `sweep_started_at`)。
  绝不能在批次选取时就推进持久化 cursor——那样崩溃后批内未执行的 URL 会被跳过本轮
  (变成"每轮可能漏一批"),而不是宣称的"至少一次"。

**补充批查询**(队列低水位时,从 `scan_id` 前沿读):

```sql
SELECT ... FROM get_urls
WHERE id > :scan_id
  AND (last_attempted_at IS NULL OR last_attempted_at < :sweep_started_at)
  AND is_deleted = false
ORDER BY id ASC LIMIT :N
```

- "本轮没碰过"的判据是 `last_attempted_at < sweep_started_at`;
- 重启:从持久化 `cursor`(水位)重扫。已刷库的完成项被轮次判据自然过滤;
  真正重跑的只有"已执行但完成标记未刷库"的项(上限 = 攒批缓冲窗口)和未执行项。
  这才是"至少一次、重复有界"的成立方式;
- 失败即完成:失败同样写 `last_attempted_at`(+error kind),本轮不重试,下轮自然再试。
  普通失败不做进程内重试；限速拒绝不是 URL outcome，只在第二阶段 FIFO 内回尾。
  coordinator 以本圈 attempted-id 集合保证同一 URL 每圈最多派发一次；等待所有异步 worker
  结果归类后，只有完整一圈全部是限速拒绝才等最早 `retry_after`。任一非限速结果都会开启下一圈。

**轮次切换必须有屏障**。`scan_id` 扫到表尾时不能立即开新轮——此刻队列里还有旧轮排队项、
在飞请求和未刷库结果;若直接翻转 `sweep_started_at`,在飞项完成后的时间戳会大于新轮起点,
被新轮误判为"已做",且新轮补批会把仍在队列/在飞的项再次选入(并发重复)。正确顺序:

1. 停止补批,排空队列并等待全部在飞请求结束;
2. 最终刷库(完成攒批 + meta);
3. 单事务写入 `cursor = 0, sweep_started_at = now()`,开新轮。

**语义**:每轮对每条 URL "至少尝试一次";重复上限 = 一个攒批窗口。仍有意接受的偏差:

1. 序列空窗:id 的分配序 ≠ 提交可见序(先拿小 id 的事务可能后提交),扫描前沿
   可能本轮漏掉一条刚提交的小 id 行——**下一轮必然扫到**,危害仅为"晚一轮"。

**旋钮**(实施时给默认值即可):轮次最短间隔(一轮快于阈值则 sleep)、批大小/低水位、
回写攒批的条数与时间上限、per-apex fixed-window defaults(§6)。

**准入**:g2 的概率准入继续在发现时用 topic_score 过滤入口;选取端不再排序。
现 `RuntimeFrontierQueue` 的角色被新队列取代(改造或替换均可)。

## 5. POST 通路(fire-once)

- 触发:仅由站点脚本在处理 GET 页面的会话中显式发起(翻页、搜索表单)。
- 流程:`get_or_create post_url`(端点)→ `get_or_create request_body`(内容寻址)→
  发请求 → 写 `post_captures` 一行。全程不涉及队列、租约、状态。
- **"不会重复"的准确边界**:框架保证的只是"单次 invocation 永不自动重试"。
  端点级不存在只调一次的保证——父 GET 页面每轮重访,脚本完全可能每轮重发同一个 POST。
  需要端点级去重的脚本应自行查询既有 post_captures(url_id + request_body_id 索引已备)。
- 崩溃语义:发出后崩溃 = 无 post_capture 行,该次调用无声消失;因框架不重试,
  不存在框架侧副作用重复。**使用契约:只对读语义的 POST 端点使用**(见 §8)——
  这一契约因"每轮可能重发"而更加必要。
- 删除:`request_retry_safe`、`idempotency_key`、`pending_human` 状态、
  `park_expired_unsafe_post_claims`、review dashboard 中的人工兜底队列及其 API 面、
  `WEBARCHIVER_HUMAN_HANDOFF_CLAIM_TTL_SECONDS`。

## 6. 并发模型:单进程 + 线程池

- GIL 影响评估:网络等待不持 GIL;selectolax/zstd/brotli/xxhash/DB 驱动等 C 扩展
  干重活时释放 GIL 真并行。单进程可吃 2~4 核等效算力,瓶颈预期先到礼貌性限速。
- 结构:内存队列(线程锁保护)→ 线程池 worker 各持独立 Session(sessionmaker 线程安全)
  → 完成结果进回写缓冲,由专职 flusher(或补批时顺带)批量 UPDATE。
- **当前实施修正**:不再保证同 apex 单在飞或完成后最小间隔。policy 取决于实际 routed script：类变量可
  完整替换默认 windows、用 `()` 禁用，也可 override reserve 函数直接允许，因此 coordinator 不做全局
  policy peek。transport 前的脚本 reserve 是唯一权威结果；达到额度的项回 FIFO 队尾，一整圈 worker
  结果全部拒绝才等最早 retry。淘汰/重启会重置额度,没有跨进程保证。
- 不做:asyncio 化(全链路同步,改造代价大)、换语言(瓶颈不在解释器,生态在 Python)。
- 扩展路径(现在不做):CPU 真打满后按 `hash(apex) % N` 分片起多进程,分片间零共享、
  零协调,限速边界与分片边界天然重合。**不需要跨进程共享队列池**(进程地址空间隔离;
  若真要共享,形态是"调度进程 + multiprocessing.Queue + 工人进程",目前无必要)。

## 7. 进程内缓存与写优化

| 项 | 做法 | 失效 |
|---|---|---|
| 编码本(scheme/content-type) | `BidirectionalCodebook` 内建 `_by_name`/`_by_id` 两个 dict,首用全量 SELECT 装入(只装已提交数据) | 追加式,无需 TTL;**必须按 `current_trial_schema()` 分桶**(trial staging 会复制码表);线程锁保护;**发布必须以已提交为准**(见下) |

**编码本缓存的事务安全**(关键约束):`add_or_get_on_conflict` 只做 savepoint + flush
(`db/concurrency.py:14-16`),**不提交外层事务**。若新插入的码值 id 直接 write-through
进缓存,外层事务随后 rollback 会留下数据库中不存在的幽灵 id,后续引用它写 captures/urls
将触发 FK 违约。因此:miss 时照常经 `add_or_get_on_conflict` 拿 id 返回给调用方,
但**缓存发布延迟**,二选一(实施时定):

- (a) 挂 Session `after_commit` 事件发布 pending 条目,`after_rollback` 丢弃;
- (b) miss 时先用独立短会话查已提交数据,查到才入缓存;查不到则走插入路径、
  返回 id 但**不入缓存**——提交后下次 miss 自然经 (b) 路径入缓存。
  (独立会话须继承 trial search_path,实施时验证 TrialAwareSession 行为。)

| 项 | 做法 | 失效 |
|---|---|---|
| apex 只读数据 | apex 域名→id 解析、`ProxyEndpoint` 列表按 apex 缓存,短 TTL | TTL(如 60s);`ApexSessionState` 永不缓存 |
| codec 计划 | 已有(plan.py),不动 | — |
| 完成回写 | last_attempted_at/last_error_kind 攒批,`UPDATE ... FROM (VALUES ...)` 或 executemany | 条数/时间双上限触发刷库,退出兜底 |
| 发现链接入库 | 每页批量 `INSERT ... ON CONFLICT DO NOTHING` | — |
| Postgres 层 | 可选 `synchronous_commit=off`(事实记录会话):commit 不等 WAL 刷盘,崩溃丢最后几毫秒事务、不破坏一致性 | — |

缓存实现统一仿 `plan.py` 范式:模块内 `_CACHE` + `_LOCK` + `*_cache_info()`(profile +
有界计数,符合 compact-diagnostic-evidence 惯例)+ `clear_*()`(测试用)。
只缓存普通值(int id/str/tuple),**绝不缓存 ORM 实例**。默认常开,不加 env 开关。

**明确不缓存**:get_urls 行本身(队列即缓存)、ApexSessionState、capture 写路径。
**不引入 Redis**:典型场景是多进程/多机共享易变状态(分布式限速、共享去重、跨机队列);
本项目单机、正确性在 Postgres、可缓存数据读多写少且容忍每进程陈旧。重新评估的触发条件:
跨多机爬取需要共享礼貌性状态时(届时先考虑 Postgres `SKIP LOCKED`)。

## 8. 运行契约(降级为约定的原保障)

1. **同一数据库同时只跑一个爬取进程**。违反不损坏数据,但会重复抓取浪费带宽
   (互斥已从 DB 租约移到进程内存)。
2. **POST 只用于读语义端点**(搜索/翻页)。系统不再有"副作用未知→人工裁决"的机制兜底;
   崩溃中的 POST 无声消失且框架不会重试。同时注意:父 GET 每轮重访意味着
   **同一 POST 端点会被脚本每轮重发**——端点级幂等性由"读语义"契约保证,不由框架保证。
3. 每轮对每 URL"至少一次";重复上限 = 一个攒批窗口;接受序列空窗造成的个别"晚一轮"。

## 9. 删除清单汇总

- `urls.state` 状态机及全部消费方(约 20 文件);`OVERRIDE_URL_STATES`;
  `frontier_run_state` 中的状态迁移写法(改写为 last_attempted_at/last_error_kind)。
- `claim_url`、`park_expired_unsafe_post_claims`、claim TTL 相关逻辑
  (`WEBARCHIVER_FRONTIER_CLAIM_TTL_SECONDS`)。
- `request_retry_safe`、`idempotency_key` 及校验(约 10 文件);pending_human 与
  人工兜底 dashboard/API;`WEBARCHIVER_HUMAN_HANDOFF_CLAIM_TTL_SECONDS`。
- `topic_scorer_versions` 表、`topic_scorer_training.py` 训练/激活/评估链路、
  投影中的版本盖章;权重/阈值回归 `DEFAULT_TOPIC_SCORER_PARAMETERS` 常量。
- `request_method_codes` 码表。
- `urls` 上三个条件唯一索引(被两张表的简单唯一约束取代)。

## 10. 实施顺序(TDD,不提交,每步全量测试绿)

1. **编码本双 dict 缓存**(独立小刀,含 trial-schema 分桶 + 线程锁 + **提交后发布**
   + info/clear + 测试,重点测 rollback 不留幽灵 id)。
2. **删 scorer 版本机制**(表 + 训练链路 + 盖章查询 + API 面 + 测试)。
3. **urls 拆分 get_urls/post_urls + 全表 id 迁移 BIGINT**(schema + 迁移 + 身份唯一约束
   + 消费方改造;BIGINT 覆盖 captures/artifacts/replay 索引及全部引用列,趁重建一次到位)。
4. **删 state/claim,落轮转扫描调度**(meta 表 + 水位 cursor 与完成攒批同事务
   + 轮次切换屏障 + sweep 查询 + 队列改造 + 失败即完成语义)。
5. **POST fire-once 化**(删 retry-safe/pending_human/人工兜底)。
6. **线程池 + per-apex fixed-window LRU + 完成回写攒批**。
7. apex 只读缓存、批量 INSERT、synchronous_commit 调优(收尾优化)。

步骤 1、2 与 3-6 相对独立;3-6 存在依赖链应顺序进行。

## 11. 讨论中形成的关键认知(备忘)

- claim_url 的互斥性完全来自"条件 UPDATE 在 Postgres 执行"这一事实;缓冲一把锁等于没有锁。
  删除它的前提是互斥职责有新承担者(内存队列 + 单进程契约)。
- Postgres 热行读基本不碰盘(shared_buffers/OS page cache),进程内读缓存省的是
  round-trip 与解析/规划,不是磁盘时间——收益真实但量级要摆正。
- `fetched_at IS NULL` 型选取只适用一次性爬取;多轮重访必须"游标 + 轮次时间"。
- id 分配序 ≠ 提交可见序:严格前进的游标存在漏行空窗;轮转设计把危害降为"晚一轮"。
- 持久化 cursor 的语义取决于**何时**推进:选批时推进 = 崩溃漏一批;
  完成刷库时推进(连续完成水位)= 至少一次。宣称的语义必须与推进时机一致。
- 轮次边界是屏障:队列/在飞/攒批全部清零后才能翻转 `sweep_started_at`,
  否则旧轮尾巴会被新轮误判或重复选取。
- write-through 缓存必须尊重事务边界:savepoint+flush 拿到的 id 在外层 commit 前
  不是事实,提前发布 = rollback 后的幽灵 id。
- 互斥(并发度 1)和限速(单位时间请求数)是两个正交约束,前者不蕴含后者。
- 规模目标要对照物理上限检查:10^11 行 vs int4 主键(≈2.1×10^9)这类矛盾,
  在表重建型迁移时一并解决最便宜。
