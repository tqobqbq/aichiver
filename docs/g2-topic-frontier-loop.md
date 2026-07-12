# G2 - Pillar 2: Topic Frontier Loop

最后更新：2026-07-12（GET/POST 分离 + 轮转扫描重构后校订）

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
    --max-iterations 25 --max-seconds 300 --progress-every 5

# 3) 打印 frontier 拓扑 + 主题分数分布
python3 -m webarchiver.main topic-summary   # 或 make local-topic-summary
```

`seed-topic --reset` 只把 `get_urls` 的 frontier 列复位（score/topic_score/uncertainty 归默认值、content_signature/suppression_reason 与抓取摘要清空），然后逐个调用 `ArchiveService.capture_url`。URL 身份、domain rows、captures 和 artifact rows 都保留。

`frontier-loop` 默认用 `CrawlPool` 线程池爬取（`--workers`，默认取 `WEBARCHIVER_CRAWL_WORKERS`；同一 apex 串行 + per-apex 最小间隔礼貌层）；`--workers 0` 退化为单线程循环，每轮调用一次 `archive_service.run_next_frontier(db)`。循环退出时攒批刷库并 `save_model()` 把 FTRL 权重落盘一次。连续 3 次拿不到候选则提前退出（`stop_reason=queue_exhausted`）。

## 当前持久化边界

G2 不维护任何持久执行控制表。执行事实整体收敛进 `get_urls` 一张表，**没有 state 列、没有 claim 租约**：

- 身份三元组（full_domain_id, scheme_code, path）+ `score` / `topic_score` / `uncertainty`（准入时写入的分数）。
- `content_signature` / `suppression_reason`（操作员可写）/ seen 时间戳（first_seen_at/last_seen_at）/ 抓取摘要列（last_attempted_at、last_success_at、last_capture_id、last_http_status、last_error_kind、consecutive_failures）。

调度是轮转扫描（sweep，`application/sweep_frontier.py`）。选取只存在于当前进程的内存队列 + fast lane 里，按 id 升序游标（`id > scan_id`）从 `get_urls` 补批，轮次判据是 `last_attempted_at IS NULL OR last_attempted_at < sweep_started_at`——本轮没碰过的行才入队，topic_score 只在发现时准入过滤、不参与选取排序。互斥由进程内锁 + 单爬取进程契约承担，网络前不写任何东西。

完成回写是纯事实攒批：成功清 `last_error_kind`、写 `last_success_at`；失败即完成——写 `last_attempted_at`（+error kind）并自增 `consecutive_failures`，本轮不重试，下轮自然再试。缓冲按条数/时间上限用 executemany 批量刷库（postgres 上 `synchronous_commit=off`），且**与持久化的完成水位 cursor 在同一事务**中推进。cursor 存在单行 meta 表 `sweep_state`（cursor、sweep_started_at、round_number）：它是连续完成水位，仅当其之下所有已选取项都已刷库时才前进；崩溃重启从水位重扫，已刷库的完成项被轮次判据自然过滤，重复上限一个攒批窗口。轮次切换有屏障——扫到表尾后先排空队列、等在飞结束、最终刷库，才单事务写 `cursor=0, sweep_started_at=now()` 开新轮。并发是单进程线程池 + 同一 apex 串行 + per-apex 最小间隔礼貌层（`application/crawl_pool.py`）。FTRL 模型是单一内存副本 + 单个 `data/frontier-model.waft` 二进制文件（tmp+os.replace 原子写，每 N 次更新与循环退出时保存;丢了就从零重训,可承受）。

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
