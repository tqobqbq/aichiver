# G2 — Pillar 2: 主题调度爬虫循环

最后更新：2026-05-26（G2 完成）

## 目的

让支柱 2（搜索引擎式主题 frontier）从"有 schema 没人跑"变成可以从一个 seed 集合
循环展开、按主题相关性重排队列的命令行流程。

## 入口

### 1. 写主题画像

`config/topic-profile.json` 现在记录的是 マリア様がみてる：

```json
{
  "canonical_name": "マリア様がみてる",
  "aliases": ["Maria-sama ga Miteru", "Marimite", ...],
  "transliterations": ["マリみて", "玛莉亚的凝望", "圣母在上"],
  "approved_terms": ["リリアン女学園", "山百合会", "福沢祐巳", "小笠原祥子", ...],
  "seed_urls": [
    "http://zentan.web.fc2.com/menu.html",
    "https://www.baka-tsuki.org/project/index.php?title=Maria-sama_ga_Miteru",
    "http://wato.skr.jp/marimite-tt/?continueFlag=..."
  ]
}
```

`webarchiver.scoring.topic_profile.load_topic_profile` 读这个文件；baseline 抓取脚本
通过 `webarchiver.scoring.topic_link_scorer.score_topic_link` 对发现的链接打分。

### 2. 三个 CLI 命令

```bash
# 1) 重置 frontier_* 表并按 topic profile 的 seed_urls 重新归档
make seed-topic            # 或: python3 -m webarchiver.main seed-topic --reset

# 2) 用 FrontierRunner.run_next() 循环展开
make frontier-loop ITER=25 SECONDS=300
# 或: python3 -m webarchiver.main frontier-loop \
#       --max-iterations 25 --max-seconds 300 --progress-every 5

# 3) 打印 frontier 拓扑 + 主题分数分布
python3 -m webarchiver.main topic-summary
```

`seed-topic --reset` 会 `DELETE FROM topic_frontier_states / frontier_ready_queue /
frontier_attempts` 然后逐个调 `ArchiveService.capture_url`。`urls` / `apex_domains` /
`full_domains` / `get_captures` 等历史表都保留。

`frontier-loop`：每次循环调一次 `archive_service.run_next_frontier(db)`：
- 从 `frontier_ready_queue` 按 `(ready_bucket, topic_score_bucket DESC, branch_yield_score DESC, ready_at)` claim 下一项
- 走 `ScriptExecutionService.execute_url` 抓页
- baseline script 抽链 + 用 topic profile 打分 + UPSERT 到 `topic_frontier_states`
- sync 新行进 `frontier_ready_queue`
- 写 `frontier_attempts` 审计
连续 3 次拿不到候选则提前退出（`stop_reason=queue_exhausted`）。

`topic-summary` 直接 SQL：
- totals：`urls`, `topic_frontier_states`, `frontier_ready_queue`, `frontier_attempts`, `get_captures`
- crawl_status 计数（`queued` / `captured` / 等）
- topic_score 桶（每 10 分一段）
- 前 10 个 apex 域名按 `topic_frontier_states` 数量

## 端到端验证（2026-05-26）

跑 `seed-topic --reset` + `frontier-loop --max-iterations 25 --max-seconds 300`
+ `topic-summary` 的产出：

**初始状态（seed-topic 之后）**

| metric | value |
|---|---|
| urls | 717 |
| topic_frontier_states | 569 |
| frontier_ready_queue | 0 |
| frontier_attempts | 0 |
| get_captures | 13 |
| top-bucket topic_score | 2 URLs ≥ 90 |
| ≥ 40 | 44 URLs |
| ≥ 20 | 97 URLs |

**25 次循环后**

| metric | value | Δ |
|---|---|---|
| urls | 1591 | +874 |
| topic_frontier_states | 1470 | +901 |
| frontier_ready_queue | 298 | +298 |
| frontier_attempts | 31 | +31 |
| get_captures | 39 | +26 |
| topic_score ≥ 90 | 4 URLs | +2 |
| topic_score ≥ 80 | 11 URLs | +4 |
| topic_score ≥ 40 | 66 URLs | +22 |

5 个 iteration 因为远端 SSL/DNS 超时被算作 exception（不影响 loop 继续）；
loop 总耗时 95 秒 / 25 个成功 capture。

## 关键路径

```
FrontierRunner.run_next(db)                                (application/frontier.py:9342)
 ├─ run_next_from_frontier_ready_queue                     (frontier.py:7828)
 │   └─ claim_frontier_ready_queue_item (FOR UPDATE SKIP LOCKED)
 │       └─ ScriptExecutionService.execute_url
 │           └─ scripts/domain/requests_baseline.py
 │               ├─ httpx GET
 │               ├─ store payload to artifact storage
 │               ├─ write get_captures / get_artifacts
 │               └─ extract_links → topic_link_scorer.score
 │                   └─ ensure_topic_frontier_state(...) UPSERT
 └─ if no row was claimable: sync_frontier_ready_queue(db, limit=100)
     └─ materialize eligible topic_frontier_states rows into frontier_ready_queue,
        then retry ready-queue claim once
```

## 修复的 schema drift（顺手做的事）

G2 起步时发现 `host_budget_states` ORM 模型声明了 `adaptive_delay_ms` 和
`target_latency_ms` 两列，但没有任何 migration 添加过它们，导致 `run_next` 内部
SELECT host_budget_states 立刻报 `column does not exist`，整个 transaction 被
aborted，外层显示成 INSERT host_budget_states 失败的链式错误。

加 `migrations/versions/0098_add_host_budget_state_adaptive_columns.py` 修补，
迁移头部从 0097 提到 0098。

## 已知遗留 / 不在 G2 范围

- robots.txt 还没有真的拉取，frontier 的 `robots_policy_evidence` 永远是
  `status=not_evaluated, missing=[robots_body_not_available]`。对 G2 demo 没影响，
  但生产用前需要补 robots fetch + cache。
- 链接打分用的是 `topic_link_scorer` 的静态特征 (anchor / surrounding / DOM region
  + 关键词命中)。在线学习（`frontier_learning_events` 表）暂没接 trainer，
  topic_score 是一次性打分而非随访问反馈进化。
- frontier_ready_queue 中 298 个 ready item 还在 queue 里；后续循环会继续消费。
- `frontier-worker-daemon` CLI（src/webarchiver/main.py:5031）是更完整的 lease /
  shard / lease_generation 守护进程入口；G2 用的是简化版 `frontier-loop`。

## 下一步

G3 让 AI（codex `aixj_vip1` / gpt-5.5）针对某个具体站点（baka-tsuki 或 zentan）
生成抽取脚本，trial 跑一次，按召回率/精度评分入库到 route package。
