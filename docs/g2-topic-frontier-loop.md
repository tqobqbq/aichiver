# G2：Topic Frontier Loop

G2把显式提交的GET URL扩展成持续sweep。它只持久化URL身份、准入/结果事实、完成水位和本轮固定的
scheduler facts，不维护持久执行队列、URL state machine、claim lease或评分优先队列。

主线二机制已接入 fresh runtime：public X/Y、只读 worker RPC、coordinator model/checkpoint、完整 discovery helper、
bounded fast-feedback lane 和 adaptive ordinary gate 均有实现。当前版本化 policy 仍为 `mode: disabled`，因此不构造模型/lane，
ordinary lane 使用 pure-ID high-recall fallback；F0 与 Gate A–E 尚未评估，不能宣称 learning 已 rollout。

## 持久事实

`get_urls`只保存冷身份：

- `(full_domain_id, is_https, path_digest)`身份，其中`path_digest`是完整XXH3-128 UUID，原始`path`用于
  摘要命中后的碰撞复核和回放。

一对一的`get_url_states(url_id)`保存热状态：

- score/topic_score/uncertainty、`score_version`与suppression；
- processing attempted/success/error和consecutive failures；
- committed standard-fetch attempted/success、HTTP status 与 fetch error 列；latest GET Capture 不落 state 列，按需由 `get_captures(url_id,id)` 的 `MAX(id)` 推导。

创建GET identity时同transaction建立state行；sweep明确join两表。这样每轮更新attempt摘要不会重写带
完整path的身份tuple。processing/fetch error kind 在库内是 nullable SMALLINT code，代码和API边界使用稳定的
字符串枚举；已发布code只能追加，不能重排或复用。

standard fetch success 随 completed/skipped root transaction 提交，写 attempted/success/status 并清 error。默认
`fetch-url` 的 selected canonical GET 失败会在 root rollback 后通过独立短事务写 attempted/error、清 status 并保留上一次
success；若 operation 同时异常，processing/fetch failure 在同一短事务原子提交。caught failure 后 deferred 只写 fetch
failure，不写 processing fact。四个 fetch 字段使用 selection 时冻结的 baseline CAS，竞争写入不静默覆盖。

`sweep_state` 保存 singleton `id`、完成水位 `cursor`、本轮起点 `sweep_started_at`、固定尾部 `fixed_tail`、
`threshold_round` 和 `urgency_policy_version`。轮次开始时这些值与 cursor/start 同事务写入；同一 policy version 的项目重启
复用完整 round facts，rollover COMMIT-unknown readback 也把它们全部纳入匹配。数据库仍不增加 `sweep_completions`、durable
round number、逐 URL claim、outcome、fast ticket 或 round counter；scan position、in-flight、完成前缀和
considered/selected 计数继续只在单 coordinator 进程内。

普通Site-AI process operation默认不创建capture、Artifact或record。frontier已有的URL/domain和调度事实不属于
隐式内容写入；package只有显式调用archive capture或其他持久化接口才保存内容。

## Sweep

每轮只按 `get_urls.id` 升序扫描，并以 round fact 中的 `fixed_tail` 限定普通 lane。任何模式都不按 score 重排，也没有持久
优先队列。启用 training 及以上模式时可有 bounded process-local fast lane；它不改变 durable ID order，不写 fast ticket/queue。
`get_urls.id` 的 Identity 使用 `CACHE 1024`，所以 ID 允许有 gap；cursor 是水位，不是连续行号或已处理数量。

当 policy mode 为 `active` 或 `expansion_active` 时，`_scan()` 对每个 hard-eligible URL 用 `score/uncertainty`、成功完成次数、
最近 processing/fetch 时间和本轮固定 `sweep_started_at` 计算 deterministic urgency；网络/处理失败次数不进入公式。urgency
低于持久 `threshold_round` 的 URL 只在本轮软跳过：不写 attempt、不 suppress、不进入 durable queue，scan/safe cursor 正常
推进，下个 sweep 重新计算。完整且未恢复的轮次结束时根据 ordinary considered/selected ratio 有界调整下一轮 threshold；重启
恢复过的轮次因内存统计不完整，rollover 保持 threshold 不变一次。当前 disabled policy 使用 urgency max、threshold 0 的
pure-ID policy，因此不产生软跳过。

completed/skipped把package effects和URL terminal摘要放在同一个root transaction；异常先rollback root，再以独立短事务
提交URL failure摘要；deferred和waiting/updating取消不写attempt/result。对应durable outcome已经
确定后，coordinator才从in-flight移除URL，并按`min(scan_id, min(queue ∪ in-flight)-1)`推进安全前缀。
多worker乱序完成不能越过更早的pending项。

cursor不逐项写盘：默认累计约1,024次结算或约30秒后批量flush，barrier、rollover和正常shutdown也会
尝试flush。重启从持久cursor之后重扫，并以`last_processing_attempted_at IS NULL OR last_processing_attempted_at <
sweep_started_at`过滤本轮已经提交的attempt。落盘水位可能滞后，crash因此可能重复扫描或让没有attempt
时间的取消项再次经过gate；设计不声称exactly-once。批准目标的重启复用持久 fixed tail，不把重启期间新插入 URL 扩进
当前 round；正常 rollover 在一个 transaction 内写新 cursor/start/fixed-tail/threshold/policy-version。

## 运行归属与 Leadership

API runtime只提供frontier查询、retry和suppress等管理接口，不取得coordinator leadership，也没有
`POST /api/frontier/run-next`。URL选择只能由coordinator CLI runtime执行。

`frontier-loop`、`periodic-run`和`run-topic`共用一个专用PostgreSQL session上的同一把advisory lock；同一数据库
一次只能有一个这样的命令。Frontier和periodic在每次选择或recovery前都确认该session仍持锁，连接/锁状态不确定就停止
新dispatch。`frontier-loop`默认常驻，并在frontier与due periodic work之间轮转；有界`run-topic`和诊断用
`periodic-run`也遵守相同互斥边界。

## 路由准入与 Cursor

Coordinator必须持有leadership，再选择工作。完整决策如下：

| 情况 | 是否运行 package | 是否推进 cursor | 是否写 attempt/result |
|---|---:|---:|---:|
| leadership缺失、丢失或无法确认 | 否，且不取项 | 否 | 否 |
| 可靠确认apex waiting | 否，直接取消 | 是 | 否 |
| 可靠确认current package非active或current commit/export无效 | 否，直接取消 | 是 | 否 |
| DB读取、取消结算或COMMIT结果不确定 | 否 | 否 | 否 |
| 正常package handler执行成功/失败/timeout | 是 | 是 | 写本轮attempt/result |

取消不延后、不重新排队、不fallback到package `0`、不运行pending。数据库恢复后，未推进项重试相同
数据库流程。已pin source的operation可以按其baseline完成，但失去leadership的coordinator不能继续选择或recovery。

## Package 调用

```text
assert coordinator leadership on its dedicated PostgreSQL session
→ selection Session按ID选择URL并冻结sweep/processing/suppression baseline
→ disposable worker重读URL、apex、current package和DB指定的commit export
→ router.route(ctx, url).process_url(ctx, ProcessUrlRequest(...))
→ validate exact typed result
→ COMMIT package effects + URL settlement, or ROLLBACK
→ coordinator在recovery/settlement前再次确认leadership
→ settle process-local selection并只推进safe completion prefix
→ lazily flush the singleton cursor
```

默认current是package `0`，不是NULL哨兵。路由不使用旧script ID、编号crawler或manifest。pending从不参与
执行。handler只能返回typed `ProcessUrlResult`；平台不从任意dict猜测capture、discovery或其他持久事实。

## 发现与 Learning 边界

package 可用低层 `ctx.urls.submit/submit_many(UrlCandidate)` 自定义 discovery，也可把整页 HTML references 一次性交给
`ctx.urls.submit_discovered_html`。完整 helper 先 canonicalize/去重并执行 target package admission，再按 operation-frozen
learning policy 做 batch prediction、normal admission、至多一个 fast override，最终全部走同一 persist；资产由确定性 scorer
分流后走普通提交。disabled mode 直接保持 target-admitted high-recall baseline，不调用模型、不抽样、不创建 ticket。

页面直接价值、HTML link direct/一跳 expansion 和资产评分已经分开。一跳 expansion 只聚合目标页面直接 HTML 子页面的
直接 `D`，不递归使用 child expansion。coordinator 主进程拥有唯一可变 model singleton；package 通过只读 `ctx.learning`
batch RPC预测。默认完整 helper 在**一次调用**中只做一次 uniform-vs-history 分支判定；history 分支从
`EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 的最高非空类别等概率选一项，整个调用至多选择一个。custom package 多次调用
不由平台全局强制合并。普通分数未过门但被选中的新 URL 与普通高分 URL 共用相同 `DirectUrls` persist；易失 one-hop frame
在 child feedback 的所有 terminal 路径释放。实现细节以正式 learning design 为准。

## 限速

平台`ctx.http`/`ctx.browser` helper按规范apex hostname共用PostgreSQL fixed-window policy：数据库时钟、
per-apex advisory transaction lock和全窗口原子upsert定义准入；不确定故障在transport前fail closed。
package只能对helper加严或添加AND window。

标准helper会执行canonical URL/apex policy，但package也能直接联网；这是fully trusted runtime，不是网络边界。

## 验证重点

- waiting/updating取消推进cursor但不改变attempt/result/限速计数；
- maintenance和DB indeterminate不推进；
- pending永不运行；
- 更新共享package期间每个operation只pin一个commit，不混读新旧revision；
- 普通fetch前后内容表/object bytes不增长，除非package显式保存；
- crash重启从持久水位恢复，已提交attempt由本轮时间过滤，允许水位滞后造成的有界重复；
- 多worker乱序完成时，水位只越过连续已结算前缀，绝不越过未结算项；
- schema中没有completion marker或round number，单数据库只运行一个拥有该易失完成前缀的coordinator；
- readiness 与 UI 必须按当前 policy 报告 disabled；机制已接线不等于 F0 或 rollout gate 已通过；
- fixed-tail/threshold/policy-version 的初始轮、正常 rollover、重启续接和 COMMIT unknown readback 已有聚焦测试，仍需真实
  PostgreSQL/进程恢复证据；
- 软跳过不能阻塞 safe cursor，fast lane 不能饥饿普通 lane，learning failure 不能破坏 ID fallback、settlement 或 recovery；
- 默认 helper 单次最多一个 ticket、最高历史类别、一次概率、不回退、one-hop parent frame 和全部 terminal release 路径必须有测试；
- custom package 多次调用 helper 不被平台全局强制合并，文档和 runtime status 不得把该约定夸大为强制 invariant。
- F0、Gate A–E 与 sealed replay 仍未评估；缺真实数据时 benchmark 只能报告 unavailable/not-evaluated，不能产生假 pass。

当前本机CLI名称和参数以`python3 -m aichiver.main --help`为准；不要从历史命令或测试文件推断
mounted运行面。
