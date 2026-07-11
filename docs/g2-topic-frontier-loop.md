# G2 - Pillar 2: Topic Frontier Loop

最后更新：2026-07-05

## 目的

支柱 2 把 topic profile 的 seed URL 扩展成一个可持续的主题 frontier：脚本发现链接，评分器给链接打 topic score，frontier runner 按当前投影选择下一条 URL 执行。执行反馈只走一条通道：页面级 topic 评分驱动 FTRL 在线模型。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| seed → candidate → run-next 形成可持续 frontier | seed URL 对象元数据、runtime projection、in-memory queue + fast lane、urls 单表状态机；`tests/integration/test_frontier_local_crawl_smoke.py` 覆盖本机 small crawl fixture | 真实 third-party target 行为仍需继续验证 |
| 发现、评分、学习不依赖持久执行队列表 | candidate discovery pipeline（含逐候选 discovery diagnostics 输出）、概率准入、topic link/page scorer、pending training features、FTRL 单文件持久化（WAFT）已落地 | scorer activation gate 和分析视图仍可继续产品化 |
| frontier 是本机循环入口，不承诺分布式 worker | `seed-topic`、`frontier-loop`、`topic-summary`、`run-topic` 已提供；integration smoke 与默认单元测试已分离 | 分布式 worker 不在当前产品边界内 |

## 入口

```bash
# 1) 按 topic profile 的 seed_urls[].url 重新归档,可选重置 urls 的 frontier 列
python3 -m webarchiver.main seed-topic --reset

# 2) 用 FrontierRunner.run_next() 循环展开
python3 -m webarchiver.main frontier-loop \
    --max-iterations 25 --max-seconds 300 --progress-every 5

# 3) 打印 frontier 拓扑 + 主题分数分布
python3 -m webarchiver.main topic-summary   # 或 make local-topic-summary
```

`seed-topic --reset` 只把 `urls` 的 frontier 列复位（state=queued、score/topic_score/uncertainty 归零、抓取摘要清空），然后逐个调用 `ArchiveService.capture_url`。URL 身份、domain rows、captures 和 artifact rows 都保留。

`frontier-loop` 每轮调用一次 `archive_service.run_next_frontier(db)`，循环退出时 `save_model()` 把 FTRL 权重落盘一次。连续 3 次拿不到候选则提前退出（`stop_reason=queue_exhausted`）。

## 当前持久化边界

G2 不维护任何持久执行控制表。执行状态整体收敛进 `urls` 一张表：

- `state`：`queued`（默认）→ runner 在网络前以 CAS 原子写入并提交 `inflight` lease，完成后写 `fetched`/`failed`/`pending_human`；unsafe POST 成功写 `post_completed`，失败或过期的未知结果写 `pending_human`；trial quota blocked 则释放回 `queued`。操作员可写 `suppressed`/`retired`。`retry`/`revisit` 是投影期从最新抓取摘要推导的状态,不落盘。
- `score` / `topic_score` / `uncertainty`：准入时写入的 0-100 分数。
- `content_signature` / `suppression_reason` / 抓取摘要列（last_*、consecutive_failures）。

短期执行选择只存在于当前进程的 URL id 堆和 fast lane 里；队列可从 durable facts 重新填充。真正发起网络前，runner 通过 `urls.state=inflight + last_attempted_at` 做带旧 state/attempt 时间比较的跨进程 durable claim 并立即 commit。新鲜 claim 不参与投影；超过 `frontier_claim_ttl_seconds`（默认 300 秒）后，GET 与持久化了相同 `retry_safe`/`Idempotency-Key` 的 safe POST 可恢复，unsafe POST 则转 `pending_human`。网络期间不持有 claim transaction 或 claim row lock，但执行读路径可能 autobegin 独立 transaction 并占用连接。多机 worker 必须时钟同步并让 TTL 大于预期偏移；unsafe POST 不做 stale 恢复，安全性不依赖该假设。FTRL 模型是单一内存副本 + 单个 `data/frontier-model.waft` 二进制文件（tmp+os.replace 原子写，每 N 次更新与循环退出时保存;丢了就从零重训,可承受）。

这与 `docs/persistence-principles.md` 的原则一致：不新增持久队列表；只在已有 URL 事实上保留一个可过期、可崩溃恢复的执行 lease。

## 关键路径

```text
FrontierRunner.run_next(db)
 ├─ next_runtime_frontier_item(db)
 │   ├─ fast lane first: pop 上一页刚准入的 URL id(仍走重投影 + is_executable 复查)
 │   ├─ heap 不足时 keyset query urls + domains,按 strategy 排序补充进程内堆
 │   └─ pop 一个 URL id,在当前 DB session 重新解析 RuntimeFrontierItem
 ├─ atomic claim: state=inflight + last_attempted_at, commit before network
 ├─ ScriptExecutionService.execute_url(...)
 │   └─ apex `route_script_id` 对应 package（默认 `site_packages/0`）
 │       ├─ 响应是 HTML: score_topic_page 打页面分 → 抽链 → 概率准入 → 资产按 源页分-10 入队
 │       └─ 响应非 HTML: 只存 bytes artifact + capture 行,不解析不训练
 ├─ record_success/record_failure/record_parked 直接改写 url 行
 │   └─ train_if_pending: pending 命中且 payload 带 page_topic_score 才训练 FTRL
 └─ upsert replay_urlkey_capture_index for non-trial captures
```

## 已知遗留

- 候选发现在 `candidate_discovery` pipeline 内闭环；训练通道见 `docs/candidate-discovery-learning.md`。
- `frontier-loop` 是本机循环入口，不是分布式 worker 集群。
