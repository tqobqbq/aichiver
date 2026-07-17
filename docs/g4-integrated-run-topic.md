# G4 — 整合入口：`webarchiver run-topic`

最后更新：2026-05-26（G4 完成，三支柱端到端跑通）

## 目的

一条命令把支柱 1（归档）、支柱 2（主题 frontier 调度）、支柱 3（AI 抽取脚本生成）
串成一个 daemon-shaped 子命令。运维只需要：

1. 配置 `.env.local`
2. 在 `config/topic-profile.json` 写主题画像
3. 运行 `webarchiver run-topic`

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 一条本机命令串起 seed、frontier、site-ai generation | `run-topic` 三阶段、seed metadata 输出、frontier loop、site-ai trigger policy 已接通；`test_run_topic_local_smoke_runs_seed_and_frontier_loop` 覆盖本机入口，site-ai dry-run 由独立 smoke 覆盖 | 真实 LLM + 第三方站点的完整长链路仍需 operator 验证 |
| topic 仍是单 profile、单 active topic | `validate-config` 拒绝 `profiles/topics` registry；seed URL 已有证据字段 | 不支持多 topic 并行是当前产品边界，不应被误补 |
| Phase 3 只在证据足够时生成脚本 | site-ai fixed thresholds、route_script_id 跳过、useful payload policy 已存在 | representative sample selection 仍需改进 |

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
| `--reset` | off | 进 seed 之前先把 `get_urls` 的 frontier 列复位（分数归默认值、抓取摘要清空；无 state 列） |
| `--no-seed` | off | 跳过 seed-topic 阶段（假定 `get_urls` 已经有待跑数据） |
| `--no-extractor` | off | 跳过 AI 抽取脚本生成阶段 |
| `--extractor-top-apex` | 2 | frontier loop 后最多扫描前 K 个 apex 的 site_ai 生成条件 |
| `--extractor-min-captures` | 2 | 旧参数；当前自动生成以 site_ai 固定阈值为准 |

## 三阶段流水线

```
Phase 1  seed                 (可选 --reset 复位 get_urls 的 frontier 列)
  └─ 对每个 topic.seed_urls[].url 调 ArchiveService.capture_url
     └─ 写 get_urls / get_captures / artifacts,链接经概率准入直接落在 get_urls 行上

Phase 2  frontier_loop
  └─ archive_service.run_next_frontier(db)  循环：
     ├─ fast lane 优先,不足时轮转扫描（sweep）按 id 升序游标从 get_urls 补批
     │  （轮次判据 last_attempted_at < sweep_started_at,无投影、无排序）
     ├─ 从进程内队列 pop 一条 SweepItem（纯值,fast lane 项按相同门槛重新校验）
     ├─ 调 ScriptExecutionService.execute_url 抓页;HTML 才抽链/打分/训练
     └─ 完成事实进攒批缓冲,批量刷回 get_urls 行（与完成水位 cursor 同事务）
  └─ 任一终止条件触发后退出（退出时攒批刷库 + FTRL 权重落盘一次）：
     stop_reason ∈ {max_seconds, max_iterations, queue_exhausted}

Phase 3  extractor_generation  (可选 --no-extractor)
  └─ 查 codex provider 是否可用（resolve_codex_ai_config）
  └─ site_ai 扫描 apex_domain
     ├─ 已存在 approved/autonomous/finalized 的生产 SiteAiPackage 时跳过，避免重复生成（不把数字 0 当哨兵）
     ├─ 触发条件为 apex 计数加权分随尝试次数升级：success_count*10 + failure_count*1 > (attempt_count+1)*100
     │  （site_ai/policy.py；首轮约需 11 次成功或 101 次失败，每多试一轮门槛翻倍）
     ├─ SiteAiCrawlerGenerationService.maybe_generate_for_apex_id（CLI agent loop 生成）
     ├─ 在 review staging 中写 <script_id>/<n>.py + <n>.codec.html + router.py + manifest.json，审核后晋升到 scripts/site_packages/<script_id>/
     ├─ 审核晋升时 UPDATE apex_domains.route_script_id = script_id
     └─ 生成脚本默认只保存 useful artifact JSON，不重复保存网页模板框架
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

| apex | capture_count | sample_capture_id | script | acceptance |
|---|---|---|---|---|
| fc2.com | 7 | 7 | auto_fc2_com_extractor (id=7) | **accepted** (all_trials_succeeded) |
| wato.skr.jp | 6 | 10 | auto_wato_skr_jp_extractor (id=8) | **accepted** (all_trials_succeeded) |

**整体 totals（历史运行记录,当时还存在 topic_frontier_states/frontier_attempts 表;现 totals 输出 urls/fetched_urls/get_captures/crawler_scripts）**

| 表 | 数 |
|---|---|
| urls | 2 804 |
| get_captures | 57 |
| crawler_scripts | 8 |

## 与三个文档的对应

- 支柱 1：见 `docs/g1-single-url-archive.md`
- 支柱 2：见 `docs/g2-topic-frontier-loop.md`
- 支柱 3：见 `docs/g3-site-ai-cli-agent-permission-lease-design.md`（生成/权限权威设计）
- 整合：本文

## 已知遗留 / 不在 G4 范围

- Phase 3 用第一条 2xx capture 当 sample，没做"挑代表性 sample" — 对 baka-tsuki 这种
  又长又复杂的 wiki 是个隐患（被 zentan/wato 这类轻量首页覆盖）。生产用要选 sample
  时考虑 HTML 体量、`topic_score`、链接密度等。
- 编号站点脚本统一继承 `SiteScript`，默认走平台 `CaptureOrchestrator`；普通请求先走 requests，检测到挑战后可经 provider 升级到 browser、Cloudflare/captcha、login 或 proxy。POST 是 fire-once：框架永不自动重试单次调用，transport 失败即 `UnsafePostReplayError`、遇挑战保留首个响应并阻塞（不静默降级成 GET，也无人工兜底队列）。
- 没有 daemon 模式 — run-topic 退出就结束。下一步要做长跑：在外层用 systemd / supervisor
  或者 `while true; do webarchiver run-topic --no-seed; sleep N; done` 包一层。
- frontier_attempts=46 / get_captures=57：iter 数和 attempts 数对不上，因为旧 G1/G2
  里的 capture 也被算进 captures 总数。如果要严格审计本次 run，需要按 created_at >=
  run_started 过滤。
- `0` 是可执行、可修改的默认 route package，不表示“未路由”。site_ai 候选先进入 trial/review；审核晋升为生产包时才更新 `apex_domains.route_script_id`，重复生成判断依据显式生产包状态。

## 下次跑

```bash
make local-db-status                              # 确保 PG 在
make local-migrate                                # 新库执行 0099+0100；旧 0099 库执行索引删除
make local-schema-drift-check                     # 必须确认 revision=0100_drop_crawl_plans_due_index 且 status=ready
python3 -m webarchiver.main run-topic --reset \
    --max-iterations 80 --max-seconds 1200
```

如果数据库显示 `0099_final_schema`，`local-migrate` 会应用 0100 并物理删除
`ix_crawl_plans_due`。如果已到 0100 但 drift check 仍不是 `ready`，则需先备份，再用
`make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true` 重建或进行人工 schema 修复。

或者放 cron / 一行 wrapper 让它每小时跑一次：

```bash
while true; do
  python3 -m webarchiver.main run-topic --no-seed \
      --max-iterations 50 --max-seconds 1200
  sleep 60
done
```

## 2026-05-26 本机运行补充

（2026-07-06 注：本节是当日运行日志。其中 `topic_frontier_states`/`frontier_attempts` 两表与 robots 机制已在 2026-07 fast-feedback 重构中删除，见 `docs/g2-fast-feedback-frontier-plan.md` §7/§8。）

- 当时 Alembic history 已压缩为单个全量基线 `0099_final_schema`；
  当前 head 已另有用于物理删除 due 索引的 `0100_drop_crawl_plans_due_index`。
- 搜索为 metadata-only，不维护内容正文索引表，也没有本地内容搜索重建任务。
- `make local-run-topic ARGS="--no-seed --no-extractor --max-iterations 1 --max-seconds 30"`
  已验证 frontier loop 可完成 1 次 capture，耗时约 4 秒；本机 totals 到
  `urls=2838`、`topic_frontier_states=2718`、`frontier_attempts=47`、`get_captures=58`。
- `make local-run-topic ARGS="--max-iterations 3 --max-seconds 180 --extractor-top-apex 1 --extractor-min-captures 2"`
  已完整跑通 seed + frontier + extractor 三阶段；结果：
  `seed_count=3`、`frontier_loop.iterations=3`、`extractor_generation.count=1`，
  `auto_fc2_com_extractor` 以 `all_trials_succeeded` 被接受。
- 本次 seed 产生的 `capture_id=62` 已通过 `make replay-capture ID=62 OUTPUT=.artifacts/full-run-capture-62.html`
  回放验证，可从存储重新渲染出 9406 字节 HTML。
- （已失效）robots.txt 获取当时落在 `scheduler.robots.fetch_robots_txt()`；该模块连同
  robots/sitemaps/rate_limits 已于 2026-07 fast-feedback 重构整体删除，
  礼貌层待真实需求出现再建。
