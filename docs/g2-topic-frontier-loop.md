# G2 - Pillar 2: Topic Frontier Loop

最后更新：2026-05-30

## 目的

支柱 2 把 topic profile 的 seed URL 扩展成一个可持续的主题 frontier：脚本发现链接，评分器给链接打 topic score，frontier runner 按当前投影选择下一条 URL 执行。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| seed → candidate → run-next → attempt 形成可复盘 frontier | seed URL 对象元数据、runtime projection、in-memory queue、frontier attempts audit、topic state 已存在；`tests/integration/test_frontier_local_crawl_smoke.py` 覆盖本机 small crawl fixture | 真实 robots / third-party target 行为仍需继续验证 |
| 发现、评分、学习不依赖持久执行队列表 | candidate discovery pipeline、topic scorer、pending probe features、FTRL update 已存在；discovery diagnostics 已输出到候选流水线 | scorer activation gate 和分析视图仍可继续产品化 |
| frontier 是本机循环入口，不承诺分布式 worker | `seed-topic`、`frontier-loop`、`topic-summary` 已提供；integration smoke 与默认单元测试已分离 | 分布式 worker 不在当前产品边界内 |

## 入口

```bash
# 1) 按 topic profile 的 seed_urls[].url 重新归档，可选重置 topic frontier 状态和 attempts
make seed-topic
# 或: python3 -m webarchiver.main seed-topic --reset

# 2) 用 FrontierRunner.run_next() 循环展开
make frontier-loop ITER=25 SECONDS=300
# 或: python3 -m webarchiver.main frontier-loop \
#       --max-iterations 25 --max-seconds 300 --progress-every 5

# 3) 打印 frontier 拓扑 + 主题分数分布
python3 -m webarchiver.main topic-summary
```

`seed-topic --reset` 只清空 `topic_frontier_states` 和 `frontier_attempts`，然后逐个调用 `ArchiveService.capture_url`。`urls`、domain rows、captures 和 artifact rows 都保留。

`frontier-loop` 每轮调用一次 `archive_service.run_next_frontier(db)`：

- 需要时从 `urls`、domain rows 和 `topic_frontier_states` 批量计算 runtime projection，补充进程内 URL id 队列
- 从进程内队列取 URL id，在当前 DB session 重新解析并重算可执行性
- 走 `ScriptExecutionService.execute_url` 抓页
- baseline script 抽链，用 topic profile 打分，并 upsert 到 `topic_frontier_states`
- 写 `frontier_attempts` 事实和内嵌 decision audit

连续 3 次拿不到候选则提前退出（`stop_reason=queue_exhausted`）。

## 当前持久化边界

G2 不再维护持久执行控制表。短期执行选择只存在于当前进程的 URL id 队列和 projection 结果里；队列可从 durable facts 重新填充。

保留落盘的是：

- URL 身份与最新抓取摘要
- topic frontier scoring state
- frontier attempts 和内嵌 decision audit
- captures、artifacts 和 replay URLKEY index
- scorer/model state 和 bounded topic feature metadata

这与 `docs/persistence-principles.md` 的原则一致：只有需要复盘、回放、审核或学习的事实落盘；“下一步该谁跑”这类瞬时协调不落盘。

## 关键路径

```text
FrontierRunner.run_next(db)
 ├─ refill_runtime_frontier_queue(db) when the process-local queue is low
 │   ├─ keyset query urls + domains + topic_frontier_states
 │   ├─ apply path heuristics, robots policy and strategy ordering
 │   └─ enqueue executable URL ids in memory
 ├─ pop one URL id and re-resolve RuntimeFrontierItem in the current session
 ├─ ScriptExecutionService.execute_url(...)
 │   └─ scripts/domain/requests_baseline.py or governed package
 ├─ record/update topic frontier state and URL summary
 ├─ append frontier_attempts row with decision audit
 └─ upsert replay_urlkey_capture_index for non-trial captures
```

## 已知遗留

- robots.txt 抓取与缓存仍需继续补强；当前 policy evidence 可以表达 missing-body 状态。
- 候选发现已迁入 `candidate_discovery` pipeline；在线学习目前使用进程内 pending probe features 和轻量 FTRL 更新，模型持久化边界仍需继续收敛。
- `frontier-loop` 是本机循环入口，不是分布式 worker 集群。
