# G4 — 整合入口：`webarchiver run-topic`

最后更新：2026-05-26（G4 完成，三支柱端到端跑通）

## 目的

一条命令把支柱 1（归档）、支柱 2（主题 frontier 调度）、支柱 3（AI 抽取脚本生成）
串成一个 daemon-shaped 子命令。运维只需要：

1. 配置 `.env.local`
2. 在 `config/topic-profile.json` 写主题画像
3. 运行 `webarchiver run-topic`

## 入口

```bash
set -a && source .env.local && set +a
python3 -m webarchiver.main run-topic \
    --max-iterations 15 \
    --max-seconds 240 \
    --extractor-top-apex 2 \
    --extractor-min-captures 2
```

参数：

| flag | 默认 | 含义 |
|---|---|---|
| `--max-seconds` | 600 | frontier loop 阶段的时间预算（秒） |
| `--max-iterations` | 100 | frontier loop 阶段的成功迭代数上限 |
| `--reset` | off | 进 seed 之前先 `DELETE FROM topic_frontier_states / frontier_ready_queue / frontier_attempts` |
| `--no-seed` | off | 跳过 seed-topic 阶段（假定 topic_frontier_states 已经有数据） |
| `--no-extractor` | off | 跳过 AI 抽取脚本生成阶段 |
| `--extractor-top-apex` | 2 | frontier loop 后对前 K 个 apex 自动跑 generate-extractor |
| `--extractor-min-captures` | 2 | apex 必须有 ≥N 个 200 状态 capture 才会被自动生成抽取 |

## 三阶段流水线

```
Phase 1  seed                 (可选 --reset 重置 frontier_* 表)
  └─ 对每个 topic.seed_urls 调 ArchiveService.capture_url
     └─ 写 urls / get_captures / get_artifacts / topic_frontier_states

Phase 2  frontier_loop
  └─ archive_service.run_next_frontier(db)  循环：
     ├─ 从 frontier_ready_queue claim 下一项（topic_score_bucket DESC 优先）
     ├─ 调 ScriptExecutionService.execute_url 抓页 + 抽链
     └─ UPSERT topic_frontier_states
  └─ 任一终止条件触发后退出：
     stop_reason ∈ {max_seconds, max_iterations, queue_exhausted}

Phase 3  extractor_generation  (可选 --no-extractor)
  └─ 查 codex provider 是否可用（resolve_codex_ai_config）
  └─ SELECT 前 K 个 apex_domain（按 capture_count DESC）
  └─ 每个 apex 取最早的 2xx capture 当 sample
     └─ GeneratedScriptWorkflow.create_and_optionally_trial
        ├─ provider.profile + provider.generate（gpt-5.5 via codex aixj_vip1）
        ├─ 写本机 scripts/generated/auto_<apex>_extractor.py（生成物不入库）
        ├─ INSERT crawler_scripts (status='trial')
        ├─ provider.evaluate（trial_url = 该 sample 的 final_url）
        └─ INSERT generated_script_runs (provider, acceptance_status, ...)
```

## 端到端 demo（2026-05-26）

```bash
python3 -m webarchiver.main run-topic --no-seed \
    --max-iterations 15 --max-seconds 240 \
    --extractor-top-apex 2 --extractor-min-captures 2
```

总耗时 101.9 秒。

**Phase 2 frontier_loop**

| metric | value |
|---|---|
| iterations | 15 |
| status_counts | captured: 15 |
| elapsed | 29.4 s |
| stop_reason | max_iterations |

**Phase 3 extractor_generation（历史运行记录；生成脚本为本机产物，不作为源码保留）**

| apex | capture_count | sample_capture_id | script | run_id | acceptance |
|---|---|---|---|---|---|
| fc2.com | 7 | 7 | auto_fc2_com_extractor (id=7) | 3 | **accepted** (all_trials_succeeded) |
| wato.skr.jp | 6 | 10 | auto_wato_skr_jp_extractor (id=8) | 4 | **accepted** (all_trials_succeeded) |

**整体 totals**

| 表 | 数 |
|---|---|
| urls | 2 804 |
| topic_frontier_states | 2 684 |
| frontier_ready_queue | 323 |
| frontier_attempts | 46 |
| get_captures | 57 |
| generated_script_runs | 4 |

## 与三个文档的对应

- 支柱 1：见 `docs/g1-single-url-archive.md`
- 支柱 2：见 `docs/g2-topic-frontier-loop.md`
- 支柱 3：见 `docs/g3-ai-extractor-generation.md`
- 整合：本文

## 已知遗留 / 不在 G4 范围

- Phase 3 用第一条 2xx capture 当 sample，没做"挑代表性 sample" — 对 baka-tsuki 这种
  又长又复杂的 wiki 是个隐患（被 zentan/wato 这类轻量首页覆盖）。生产用要选 sample
  时考虑 HTML 体量、`topic_score`、链接密度等。
- generate-extractor 直接走 `requests_baseline` transport；JS 渲染的站点会失真。
  Stagehand-style 升级到 selective_render 已经在 `generated_workflow.py` 的
  browser_escalation_recommendation 路径中标注，但 G4 没自动切换。
- 没有 daemon 模式 — run-topic 退出就结束。下一步要做长跑：在外层用 systemd / supervisor
  或者 `while true; do webarchiver run-topic --no-seed; sleep N; done` 包一层。
- frontier_attempts=46 / get_captures=57：iter 数和 attempts 数对不上，因为旧 G1/G2
  里的 capture 也被算进 captures 总数。如果要严格审计本次 run，需要按 created_at >=
  run_started 过滤。
- 自动生成的 extractor 默认 status='trial'，没自动走治理流程晋升为 'active'。
  长期方案是 trial → inline benchmark cases 评分 → 人工 approve → 写进
  route_packages registry；未治理 apex 继续走已注册 requests baseline。

## 下次跑

```bash
make local-db-status                              # 确保 PG 在
make local-migrate                                # 确保 schema 是 0099 (head)
python3 -m webarchiver.main run-topic --reset \
    --max-iterations 80 --max-seconds 1200
```

或者放 cron / 一行 wrapper 让它每小时跑一次：

```bash
while true; do
  python3 -m webarchiver.main run-topic --no-seed \
      --max-iterations 50 --max-seconds 1200
  sleep 60
done
```

## 2026-05-26 本机运行补充

- Alembic history 已压缩为单个最终 schema migration
  `0099_add_capture_search_document_search_vector`；最终 schema 内已包含 PostgreSQL FTS
  所需的 `capture_search_documents.search_vector`。
- `readiness-snapshot` 对搜索 schema drift 会返回
  `search.schema.status=drift` 和 `action=make local-migrate`，不再因为缺列直接终止。
- `make local-search-indexer ARGS="--max-ticks 1 --batch-size 50"` 已验证可单 tick
  重建 50 条 capture 搜索文档。
- `make local-run-topic ARGS="--no-seed --no-extractor --max-iterations 1 --max-seconds 30"`
  已验证 frontier loop 可完成 1 次 capture，耗时约 4 秒；本机 totals 到
  `urls=2838`、`topic_frontier_states=2718`、`frontier_attempts=47`、`get_captures=58`。
- `make local-run-topic ARGS="--max-iterations 3 --max-seconds 180 --extractor-top-apex 1 --extractor-min-captures 2"`
  已完整跑通 seed + frontier + extractor 三阶段；结果：
  `seed_count=3`、`frontier_loop.iterations=3`、`extractor_generation.count=1`，
  `run_id=5`，`auto_fc2_com_extractor` 以 `all_trials_succeeded` 被接受。
- 本次 seed 产生的 `capture_id=62` 已通过 `make replay-capture ID=62 OUTPUT=.artifacts/full-run-capture-62.html`
  回放验证，可从存储重新渲染出 9406 字节 HTML。
- robots.txt 获取已落到 `scheduler.robots.fetch_robots_txt()`，作为后续 frontier claim
  前缓存与强制 robots policy 的基础；当前已缓存 body 仍由
  `ApexDomain.notes_json["robots_txt_body"]` 驱动。
