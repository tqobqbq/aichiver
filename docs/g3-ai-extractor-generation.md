# G3 — Pillar 3: AI 生成站点抽取脚本

最后更新：2026-05-26（G3 完成）

## 目的

让支柱 3（AI 针对站点定制的抽取脚本）从"有 prompt、有 spec 模型、没人触发"
变成一条命令就能 "拉 capture → 调 LLM → 落到 scripts/generated → trial → 评分 → 入库"。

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
                                            (application/generated_workflow.py:51)
 ├─ samples 加上 site_structure                          (ai/site_structure.py)
 ├─ provider.profile(samples)                            (ai/providers/claude.py:203)
 │    └─ codex aixj_vip1 / gpt-5.5 → SITE_PROFILE_PROMPT
 ├─ provider.generate(profile, samples)                  (ai/providers/claude.py:230)
 │    └─ codex aixj_vip1 / gpt-5.5 → SCRIPT_GENERATION_PROMPT
 │    └─ 写 scripts/generated/<name>.py
 ├─ register_generated_script(db, script_path)
 │    └─ INSERT crawler_scripts (status='trial')
 ├─ provider.evaluate(archive_service, db, script_id, trial_urls)
 │    └─ 对每个 trial_url：
 │       ArchiveService.capture_url_with_script → script.capture_url
 │       打分（acceptance ∈ {accepted, needs_review, not_evaluated, …}）
 └─ record_generated_script_run(db, …)
       └─ INSERT generated_script_runs (provider, acceptance_status, ...)
```

## 端到端验证（2026-05-26）

主题 マリア様がみてる + 三个 seed 的 baka-tsuki capture（id=13）作为 sample：

| run | script_id | trial count | acceptance | reason |
|---|---|---|---|---|
| 1 | 5 (`baka_tsuki_marimite_extractor`) | 0 | not_evaluated | no_trial_urls |
| 2 | 6 (`baka_tsuki_marimite_extractor_v2`) | 1 | **accepted** | all_trials_succeeded |

生成的 `baka_tsuki_marimite_extractor_v2.py` 自带：

- 17 字段的 extraction schema：`source_url`, `wiki_title`, `page_heading`,
  `entry_type` (series_index / volume / chapter / illustrations / cover_image /
  …), `series_title`, `volume_number`, `chapter_number`, `chapter_title`,
  `full_text_url`, `content_text`, `content_html`, `cover_file_url`,
  `cover_image_url`, `is_redlink`, `translation_status`, `parent_section`
- `capability_policy`：声明 http_get / html_parse / link_discovery /
  render_view / structured_extraction 等能力，自动映射到 runtime capability
  集合（requests_fetch / extract_structured / collect_links / browser_navigate）
- `render_view` 注入自定义 banner

LLM 调用走 codex `aixj_vip1` provider，model=gpt-5.5，base_url
`http://127.0.0.1:8317/v1`（本地 codex 代理）。

`generated_script_runs` 持久化：

```
 id | script_id | provider | acceptance_status | acceptance_reason
----+-----------+----------+-------------------+-----------------------
  1 |         5 | claude   | not_evaluated     | no_trial_urls
  2 |         6 | claude   | accepted          | all_trials_succeeded
```

`crawler_scripts` 也记录 `script_path`、初始 `status='trial'`，对应路由可以走治理流程
（route packages / trial / promote）。

## 治理路径（不在 G3 范围）

- 当前 G3 只到 "trial 跑通 + 落到 generated_script_runs"。生成的脚本 status='trial'，
  没自动晋升为 'active'。
- 要让某个 apex 自动走新脚本：通过 `src/webarchiver/route_packages/` 的
  control plane API（POST /api/route-packages/... 一系列 endpoint）从 trial →
  validated → active；也可以直接在 `scripts/router.py` 的 `DOMAIN_SCRIPT_MAP`
  写一行（domain-level fallback）。
- `routes_generated_scripts.py` 还暴露了完整的治理面：approve / review /
  enable-ddl / trial-batch / route-package-promotion / benchmark dataset 等。

## 已知遗留 / 不在 G3 范围

- 评估只看 trial 是否抓到页面，没跑结构化字段填充率 / 召回 / 精度对比。要真正
  评 "脚本到底有没有救出有用字段"，需要 benchmark dataset + 字段级 expected
  values（`POST /api/generated-scripts/benchmark-datasets`）；G3 demo 没有跑
  benchmark。
- `--use-generated-spec` 用 Generated Spec v1（typed extraction_spec + 重试），
  CLI 已经接通但 G3 demo 还没真跑；脚本生成 + 字段重试在
  `src/webarchiver/ai/generated_spec.py` 里。
- LLM 调用没走 cache / quota，每次都打实接口；token quota / circuit breaker
  在 `webarchiver.settings.WEBARCHIVER_AI_*` 里可开。
- 跟主题画像的反馈闭环：当前 generate-extractor 用 capture 作为 sample，但
  没把 topic_profile 的 approved_terms / negative_terms 传进 prompt。这会在
  G4 整合时一起处理。

## 下一步

G4 把 G1 + G2 + G3 串成一条 `webarchiver run-topic <topic> <seed...>` 命令：
seed → frontier loop → 抓到一定数量后自动对每个新 apex 跑 generate-extractor。
