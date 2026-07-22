# G2 - Pillar 2: Topic Frontier Loop

最后更新：2026-07-12（GET/POST 分离 + 轮转扫描重构后校订）

> **2026-07-20 相关性契约**：候选主题判断与在线学习只使用链接可见文本、
> 可见上下文和有限 DOM 布局。URL/host/apex/path/query、same-domain、
> `title`/`aria-label` 等不可见属性不进入规则分、FTRL 特征或 term mining；
> 现行细节见 `docs/candidate-discovery-learning1.md`。

## 目的

支柱 2 把 topic profile 的 seed URL 扩展成一个可持续的主题 frontier：脚本发现链接，评分器给链接打 topic score（发现时概率准入），frontier runner 按轮转扫描顺序选择下一条 URL 执行。执行反馈只走一条通道：页面级 topic 评分驱动 FTRL 在线模型。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| seed → candidate → run-next 形成可持续 frontier | seed URL 对象元数据、轮转扫描调度（SweepFrontier）、进程内队列 + fast lane、`get_urls` 单表事实（无 state 状态机）；`tests/integration/test_frontier_local_crawl_smoke.py` 覆盖本机 small crawl fixture | 真实 third-party target 行为仍需继续验证 |
| 发现、评分、学习不依赖持久执行队列表 | candidate discovery pipeline（含逐候选 discovery diagnostics 输出）、概率准入、topic link/page scorer、pending training features、FTRL 单文件持久化（WAFT）已落地 | scorer activation gate 和分析视图仍可继续产品化 |
| frontier 是本机循环入口，不承诺分布式 worker | `seed-topic`、`frontier-loop`、`topic-summary`、`run-topic` 已提供；integration smoke 与默认单元测试已分离 | 分布式 worker 不在当前产品边界内 |

## 入口

```bash
# 1) 按 topic profile 的 seed_urls[].url 重新归档,可选重置 get_urls 的 frontier 列
python3 -m webarchiver.main seed-topic --reset

# 2) 用 FrontierRunner.run_next() 循环展开
python3 -m webarchiver.main frontier-loop \
    --max-iterations 25 --progress-every 5

# 3) 打印 frontier 拓扑 + 主题分数分布
python3 -m webarchiver.main topic-summary   # 或 make local-topic-summary
```

`seed-topic --reset` 只把 `get_urls` 的 frontier 列复位（score/topic_score/uncertainty 归默认值、content_signature/suppression_reason 与抓取摘要清空），然后逐个调用 `ArchiveService.capture_url`。URL 身份、domain rows、captures 和 artifact rows 都保留。

`frontier-loop` 默认用 `CrawlPool` 线程池爬取（`--workers`，默认取 `WEBARCHIVER_CRAWL_WORKERS`）；当前礼貌层是按 apex id 的进程内多 fixed-window LRU，不再保证同 apex 串行或完成后最小间隔。命令默认常驻且不提供 `--max-seconds`；`--max-iterations` 只是测试/诊断边界。`--workers 0` 退化为单线程循环，每轮调用一次 `archive_service.run_next_frontier(db)`。循环退出时攒批刷库并 `save_model()` 把 FTRL 权重落盘一次。

## 当前持久化边界

G2 不维护任何持久执行控制表。执行事实整体收敛进 `get_urls` 一张表，**没有 state 列、没有 claim 租约**：

- 身份三元组（full_domain_id, scheme_code, path）+ `score` / `topic_score` / `uncertainty`（准入时写入的分数）。
- `content_signature` / `suppression_reason`（操作员可写）/ seen 时间戳（first_seen_at/last_seen_at）/ 抓取摘要列（last_attempted_at、last_success_at、last_capture_id、last_http_status、last_error_kind、consecutive_failures）。

调度是轮转扫描（sweep，`application/sweep_frontier.py`）。选取只存在于当前进程的内存队列 + fast lane 里，按 id 升序游标（`id > scan_id`）从 `get_urls` 补批，轮次判据是 `last_attempted_at IS NULL OR last_attempted_at < sweep_started_at`——本轮没碰过的行才入队，topic_score 只在发现时准入过滤、不参与选取排序。互斥由进程内锁 + 单爬取进程契约承担，网络前不写任何东西。

完成回写是纯事实攒批：成功清 `last_error_kind`、写 `last_success_at`；失败即完成——写 `last_attempted_at`（+error kind）并自增 `consecutive_failures`，本轮不重试，下轮自然再试。限速拒绝是例外：实际 routed script 的发送前 reserve 是权威判断，协调器不做全局 policy peek；拒绝项以 non-durable outcome 原子回到普通 FIFO 队尾，不写失败事实。同一 admission cycle 每个 URL 最多派发一次，所有异步 worker 完成归类后只有整圈全拒才等最早 retry。限速 policy 是一组 `(duration_seconds, capacity)` windows；document/未知意图 cost=10，明确 CSS/asset cost=1。拒绝只阻止下一次 ladder attempt；GET 的前一 tier 可能已经发出，回尾后可能重复首个 GET，POST 则不会进入第二次发送。缓冲按条数/时间上限用 executemany 批量刷库（postgres 上 `synchronous_commit=off`），且**与持久化的完成水位 cursor 在同一事务**中推进。cursor 存在单行 meta 表 `sweep_state`（cursor、sweep_started_at、round_number）：它是连续完成水位，仅当其之下所有已选取项都已刷库时才前进。并发是单进程线程池 + routed-script per-apex fixed-window reserve。FTRL 模型是单一内存副本 + 单个 `data/frontier-visible-dom-v1.waft` 二进制文件。

这与 `docs/persistence-principles.md` 的原则一致：不新增持久队列表；`get_urls` 只记事实，调度协调整体在进程内存。

## 关键路径

```text
FrontierRunner.run_next(db)
 ├─ select_next(db)
 │   ├─ fast lane first: pop 上一页刚准入的 URL id(与 sweep 补批相同门槛重新校验)
 │   └─ SweepFrontier.next_url: 队列空则按 id 升序补批
 │       (id > scan_id, last_attempted_at 早于 sweep_started_at, 未 suppress),pop 一条 SweepItem
 ├─ ScriptExecutionService.execute_url(...)   (SweepItem 是纯值,可跨线程/会话)
 │   └─ apex `route_script_id` 对应 package（默认 `site_packages/0`）
 │       ├─ 响应是 HTML: score_topic_page 打页面分 → 抽链 → 概率准入 → 资产按 源页分-10 入队
 │       └─ 响应非 HTML: 只存 bytes artifact + capture 行,不解析不训练
 ├─ record_outcome: 完成事实进攒批缓冲(成功/失败/非 durable 释放)
 │   └─ train_if_pending: pending 命中且 payload 带 page_topic_score 才训练 FTRL
 ├─ flush: executemany 批量 UPDATE get_urls + 同事务推进完成水位 cursor
 └─ upsert replay_urlkey_capture_index for non-trial captures
```

## 已知遗留

- 候选发现在 `candidate_discovery` pipeline 内闭环；训练通道见 `docs/candidate-discovery-learning1.md`。
- `frontier-loop` 是本机循环入口，不是分布式 worker 集群。
