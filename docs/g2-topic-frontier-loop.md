# G2：Topic Frontier Loop

G2把显式提交的GET URL扩展成持续sweep。它只持久化URL身份、准入/结果事实和完成水位，不维护持久
执行队列、URL state machine、claim lease或评分优先队列。

实施状态：当前 fresh runtime 只有 pure-ID 普通 lane，没有 fast-feedback lane 或 production learning。下述
`FeatureVector(X)`、`page_reward(Y)`、private worker result、概率抽样和 training 都是 WP-06/WP-07 获批后才启用的
可选未来方案；旧 `FastFeedbackLane` 半成品已删除，不作为当前实现。

> 未来 learning activation 的主题相关性只使用静态结构型页面文本和有限DOM结构。`head/script/style/noscript/template`及其后代
> 不贡献文本；不判断CSS、`hidden`、`aria-hidden`或computed style。URL/host/path/query、document
> title和ARIA属性值不进入FTRL特征。

## 持久事实

`get_urls`只保存冷身份：

- `(full_domain_id, is_https, path_digest)`身份，其中`path_digest`是完整XXH3-128 UUID，原始`path`用于
  摘要命中后的碰撞复核和回放。

一对一的`get_url_states(url_id)`保存热状态：

- score/topic_score/uncertainty、`score_version`与suppression；
- processing attempted/success/error和consecutive failures；
- 已提交的standard fetch attempted/success/error、HTTP status与`last_complete_get_capture_id`。

创建GET identity时同transaction建立state行；sweep明确join两表。这样每轮更新attempt摘要不会重写带
完整path的身份tuple。processing/fetch error kind 在库内是 nullable SMALLINT code，代码和API边界使用稳定的
字符串枚举；已发布code只能追加，不能重排或复用。

`sweep_state`只有singleton `id`、完成水位`cursor`和本轮起点`sweep_started_at`。数据库没有
`sweep_completions`、durable round number、逐URL claim或outcome表。scan position、in-flight集合、完成前缀和
round tail都只在单coordinator进程内；当前不存在额外lane。未来可选 fast-feedback lane 也只在该进程内，不增加持久事实。

普通Site-AI process operation默认不创建capture、Artifact或record。frontier已有的URL/domain和调度事实不属于
隐式内容写入；package只有显式调用archive capture或其他持久化接口才保存内容。

## Sweep

当前每轮只按`get_urls.id`升序扫描，并以轮次开始时可见的最大ID作为普通lane fixed tail。`topic_score`不重新排序
已准入URL；当前没有额外lane或持久优先队列。`get_urls.id`的Identity使用`CACHE 1024`，所以ID允许有gap；cursor是水位，
不是连续行号或已处理数量。

WP-07 获批后可增加与普通 fixed-tail/FIFO 分离的 bounded process-local fast-feedback lane，并优先于普通 FIFO poll。默认每
连续 8 个 fast selection 后，只要普通 queue 非空就先选择一个普通 item，防止普通 backlog 饥饿。lane 必须重读相同
hard gate，拒绝 queued/in-flight 重复 ID，并与普通 lane 共用 in-flight、settlement/recovery 和 rollover barrier。fast 项
被选择时，`url_id + X` 一起进入共享 in-flight selection 并保留到结果判定结束，不另建 pending store。
普通 lane 的 DB scan、相对顺序和 durable cursor 始终是 `get_urls.id ASC`；fast lane 不能据自己的完成顺序跳跃或重排 cursor。

completed/skipped把package effects和URL terminal摘要放在同一个root transaction；异常先rollback root，再以独立短事务
提交URL failure摘要；deferred和waiting/updating取消不写attempt/result。对应durable outcome已经
确定后，coordinator才从in-flight移除URL，并按`min(scan_id, min(queue ∪ in-flight)-1)`推进安全前缀。
多worker乱序完成不能越过更早的pending项。

cursor不逐项写盘：默认累计约1,024次结算或约30秒后批量flush，barrier、rollover和正常shutdown也会
尝试flush。重启从持久cursor之后重扫，并以`last_processing_attempted_at IS NULL OR last_processing_attempted_at <
sweep_started_at`过滤本轮已经提交的attempt。落盘水位可能滞后，crash因此可能重复扫描或让没有attempt
时间的取消项再次经过gate；设计不声称exactly-once。rollover在一个transaction内写`cursor=0`和严格递增
的数据库ProjectSecond，round tail在重启时重新读取。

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
| 可靠确认current package非active或snapshot无效 | 否，直接取消 | 是 | 否 |
| DB读取、取消结算或COMMIT结果不确定 | 否 | 否 | 否 |
| 正常package handler执行成功/失败/timeout | 是 | 是 | 写本轮attempt/result |

取消不延后、不重新排队、不fallback到package `0`、不运行pending。数据库恢复后，未推进项重试相同
数据库流程。已pin source的operation可以按其baseline完成，但失去leadership的coordinator不能继续选择或recovery。

## Package 调用

```text
assert coordinator leadership on its dedicated PostgreSQL session
→ selection Session按ID选择URL并冻结sweep/processing/suppression baseline
→ disposable worker重读URL、apex、current package和immutable snapshot
→ router.route(ctx, url).process_url(ctx, ProcessUrlRequest(...))
→ validate exact typed result
→ COMMIT package effects + URL settlement, or ROLLBACK
→ coordinator在recovery/settlement前再次确认leadership
→ settle process-local selection并只推进safe completion prefix
→ lazily flush the singleton cursor
```

默认current是package `0`，不是NULL哨兵。路由不使用旧script ID、编号crawler或manifest。pending从不参与
执行。handler只能返回typed `ProcessUrlResult`；平台不从任意dict猜测capture、discovery或其他持久事实。

## 发现与学习

当前 package 可显式 `ctx.urls.submit/submit_many(UrlCandidate)` 把发现 URL 加入 GET frontier；平台先建立
`canonical_wire_url` identity，再执行目标 package admission 和持久化。当前默认 discovery 不生成 X，runtime 不 predict、
不概率抽样、不 fast-feedback 前插，也不训练。

WP-06 只增加 dormant `FeatureVector(indices=...)`、`UrlCandidate.feature_vector` 和
`ProcessUrlResult.page_reward(Y)` contract。WP-07 获批后，source worker 的 `DirectUrls` 只为本次真正 `inserted + X`
形成 runtime-private worker result；existing/duplicate/rejected 不形成 fast 项。dispatcher 在 source COMMIT 前验证项目数、
单向量和总字节上限，只有 known COMMIT 后 parent 才接收 URL + X。learning service 随后 predict 并按
`topic-learning-policy` 配置的 `0..1` 概率抽样，抽中项以 `url_id + X` 进入 bounded fast-feedback lane；served
prediction/confidence 第一版不随队列传递。

目标 `process_url` 把现有 `0..100` 页面 topic score 和其他确定性证据转换为最终 finite `0..1`
`page_reward(Y)`。只有 fast-feedback 目标返回 `completed`、目标 root transaction known COMMIT 且 X/Y 都存在时，才调用
`learning.record(X, Y)`；其他 outcome、rollback、COMMIT unknown、缺 X/Y 或 learning degraded 都不训练，也不改变成功的
execution settlement。

原始 DOM、X、lane membership 和 sample ledger 都不持久化，不建立数据库训练事件流或独立 pending feature store。队列满、
进程重启或 learning disabled 只丢快速训练机会，URL 仍由普通 ID lane 执行。checkpoint 先把模型文件通过临时文件和
atomic replace 保存，再以相同方式保存 calibration 文件；calibration 以 model digest/update count 绑定。两次 replace 之间
崩溃时保留有效模型并重置不匹配的 calibration，不提供 bundle-level 原子 checkpoint 或 exactly-once training。

## 限速

平台`ctx.http`/`ctx.browser` helper按规范apex hostname共用PostgreSQL fixed-window policy：数据库时钟、
per-apex advisory transaction lock和全窗口原子upsert定义准入；不确定故障在transport前fail closed。
package只能对helper加严或添加AND window。

标准helper会执行canonical URL/apex policy，但package也能直接联网；这是fully trusted runtime，不是网络边界。

## 验证重点

- waiting/updating取消推进cursor但不改变attempt/result/限速计数；
- maintenance和DB indeterminate不推进；
- pending永不运行；
- 更新共享package期间没有新旧snapshot混跑；
- 普通fetch前后内容表/object bytes不增长，除非package显式保存；
- crash重启从持久水位恢复，已提交attempt由本轮时间过滤，允许水位滞后造成的有界重复；
- 多worker乱序完成时，水位只越过连续已结算前缀，绝不越过未结算项；
- schema中没有completion marker或round number，单数据库只运行一个拥有该易失完成前缀的coordinator；
- WP-07启用前必须证明当前路径没有production X/Y、fast lane或training；启用后必须证明private worker result只发布
  source known COMMIT的`inserted + X`，抽样概率`p=0`与`p=1`的边界、burst/队列上限和重启丢失语义正确；
- WP-07启用后fast lane虽然优先，但与普通lane共享hard gate、去重、in-flight、settlement/recovery和rollover barrier，且
  普通cursor仍只按ID升序推进；
- WP-07启用后只有目标`completed`、known COMMIT且X/Y齐全才调用一次`learning.record`，双文件checkpoint中不匹配的
  calibration必须可重置而不丢弃有效模型。

当前本机CLI名称和参数以`python3 -m aichiver.main --help`为准；不要从历史命令或测试文件推断
mounted运行面。
