# G3 — Pillar 3: AI 生成站点抽取脚本

最后更新：2026-05-26（G3 完成）

## 目的

让支柱 3（AI 针对站点定制的抽取脚本）从"有 prompt、有 spec 模型、没人触发"
变成一条命令就能 "拉 capture → 调 LLM → 落到本机 scripts/generated → trial → 评分 → 入库"。
当前自动主线已经前移到 `src/webarchiver/site_ai/`：它按 apex 域名的运行证据决定是否生成，
生成后把脚本物化到 `scripts/<crawler_scripts.id>/crawler.py`，并把
`apex_domains.route_script_id` 从 `0` 更新为该脚本 id；`0` 表示继续走默认路由。

外部开源项目和成熟产品方案调研见
[`docs/g3-external-ai-crawler-research.md`](g3-external-ai-crawler-research.md)。该文档记录了
Crawl4AI、Firecrawl、Diffbot、Zyte、Crawlee、Apify、Algolia Crawler、Scrapy 等方案对
“AI 生成站点专用爬虫、只保存有用信息、运行中持续变准”的可借鉴设计。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| AI 从真实 capture 样本生成站点脚本并物化到本机 | provider profile/generate/evaluate、site structure、materialize、script registry、route script binding 已存在；`tests/integration/test_site_ai_dry_run_smoke.py` 覆盖 draft lease、materialize、trial、approval、freeze/rewrite | 真实 LLM 长链路和第三方站点仍需 operator 验证 |
| 生成脚本只保存 useful payload，不重复保存模板噪声 | generated spec、save policy、benchmark score summary、useful artifact JSON 路径已存在；Operator Dashboard 已集中展示 package 状态 | 更细的 selector/quality drift dashboard 仍可继续扩展 |
| LLM 调用显式配置和 smoke，不假装离线可用 | AI provider status、AI smoke、response cache TTL 和维护命令已存在 | 成本/配额策略仍主要依赖 provider/API key 层 |

## 入口

```bash
# 1) 给一两个已经归档的 capture 当样本，让 AI 生成针对该站点的脚本
make ai-status   # 确认 codex provider 配置无误（status=configured）
make ai-smoke    # 真实调一次，验证可用

set -a && source .env.local && set +a
python3 -m webarchiver.main generate-extractor \
    --apex baka-tsuki.org \
    --capture-id 13 \
    --trial-url "https://www.baka-tsuki.org/project/index.php?title=Maria-sama_ga_Miteru:Format" \
    --script-name baka_tsuki_marimite_extractor_v2
```

参数：

| flag | 用途 |
|---|---|
| `--apex` | 该 extractor 绑定的 apex 域名（router 用） |
| `--capture-id` | 已经归档过的 `get_captures.id`；可重复，多 sample 更稳 |
| `--trial-url` | 试跑 URL；不传则只生成不评估（acceptance=not_evaluated） |
| `--script-name` | 期望的 snake_case 脚本名 |
| `--use-generated-spec` | 用 Generated Spec v1 流水线（结构化 schema + repair） |
| `--summarize-samples` | 让 AI 先做 page summary（多用一次 LLM 调用换 prompt 上下文） |

## 运行时路径

```
GeneratedScriptWorkflow.create_and_optionally_trial(db, samples, …)
                                            (site_ai/generated_workflow.py)
 ├─ samples 加上 site_structure                          (ai/site_structure.py)
 ├─ provider.profile(samples)                            (ai/providers/claude.py)
 │    └─ codex aixj_vip1 / gpt-5.5 → SITE_PROFILE_PROMPT
 ├─ provider.generate(profile, samples)                  (ai/providers/claude.py)
 │    └─ codex aixj_vip1 / gpt-5.5 → SCRIPT_GENERATION_PROMPT
 ├─ site_ai 根据 AI plan 写本机 scripts/generated/<name>.py（中间产物）
 ├─ register_generated_script(db, script_path)
 │    └─ INSERT crawler_scripts (status='trial')
 ├─ provider.evaluate(archive_service, db, script_id, trial_urls)
 │    └─ 对每个 trial_url：
 │       ArchiveService.capture_url_with_script → script.capture_url
 │       打分（acceptance ∈ {accepted, needs_review, not_evaluated, …}）
 ├─ site_ai materialize
 │    └─ 写 scripts/<script_id>/crawler.py + router.py + manifest.json
 │    └─ UPDATE apex_domains.route_script_id = script_id
 └─ 返回即时 workflow result
       └─ profile / generation / evaluation / repair / registration evidence
```

## 端到端验证（历史记录，2026-05-26）

主题 マリア様がみてる + 三个 seed 的 baka-tsuki capture（id=13）作为 sample：

| run | script_id | trial count | acceptance | reason |
|---|---|---|---|---|
| 1 | 5 (`baka_tsuki_marimite_extractor`) | 0 | not_evaluated | no_trial_urls |
| 2 | 6 (`baka_tsuki_marimite_extractor_v2`) | 1 | **accepted** | all_trials_succeeded |

当时生成的 `baka_tsuki_marimite_extractor_v2.py` 自带以下能力；生成物是本机运行产物，不作为源码保留：

- 17 字段的 extraction schema：`source_url`, `wiki_title`, `page_heading`,
  `entry_type` (series_index / volume / chapter / illustrations / cover_image /
  …), `series_title`, `volume_number`, `chapter_number`, `chapter_title`,
  `full_text_url`, `content_text`, `content_html`, `cover_file_url`,
  `cover_image_url`, `is_redlink`, `translation_status`, `parent_section`
- `capability_policy`：直接声明 runtime capability，例如 requests_fetch /
  extract_structured / collect_links / browser_navigate；`schema_declaration` 仅作为
  非 runtime schema evidence 保留
- `render_view` 注入自定义 banner

LLM 调用走 codex `aixj_vip1` provider，model=gpt-5.5，base_url
`http://127.0.0.1:8317/v1`（本地 codex 代理）。

当前不再持久化 AI 生成运行摘要表；上述结果是即时 workflow response。长期事实落在 `crawler_scripts.script_path`、初始 `status='trial'`、试跑产生的 capture / trial evidence，以及后续 route package 治理记录。

## 治理路径（不在 G3 范围）

- 当前 G3 只到 "trial 跑通 + 返回即时生成结果"。生成的脚本 status='trial'，
  没自动晋升为 'active'。
- 新的 site_ai 自动主线会直接写 `apex_domains.route_script_id`。值为 `0` 时继续默认行为；
  非 0 时常规抓取直接按该脚本 id 执行。route package 治理路径仍保留给显式受治理包。
- `routes_generated_scripts.py` 保留脚本生成、脚本文件列表、preview 和 diff；不再提供运行历史查询、站点级注册 / 调度 / payload 写入入口。脚本治理继续走 review / enable-ddl / trial-batch / route-package。

## 已知遗留 / 不在 G3 范围

- 评估可以通过 `POST /api/generated-scripts` 的 inline `benchmark_cases` 跑字段级
  expected values / useful-content quality scoring；不再维护持久 benchmark dataset 表或
  `benchmark_dataset_id` 控制面。
- `--use-generated-spec` 用 Generated Spec v1（typed extraction_spec + 重试），
  CLI 已经接通但 G3 demo 还没真跑；脚本生成 + 字段重试在
  `src/webarchiver/ai/generated_spec.py` 里。
- LLM 调用没有本地 cache 或内置成本审批 gate；`POST /api/generated-scripts` 会直接调用配置的
  provider。成本控制应放在 provider/API key 层或后续真实产品需求中实现。
- 跟主题画像的反馈闭环：当前 generate-extractor 用 capture 作为 sample，但
  没把 topic_profile 的 approved_terms / negative_terms 传进 prompt。这会在
  G4 整合时一起处理。

## 下一步

G4 把 G1 + G2 + G3 串成一条 `webarchiver run-topic <topic> <seed...>` 命令：
seed → frontier loop → 抓到一定数量后自动对每个新 apex 跑 generate-extractor。
