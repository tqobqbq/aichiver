# Norconex Web Crawler

调研日期：2026-05-18

## 主要来源

- Norconex Web Crawler Manual: https://opensource.norconex.com/docs/crawlers/web/
- Norconex Crawlers GitHub: https://github.com/Norconex/crawlers

## 为什么值得看

Norconex Web Crawler 是企业级 Java Web crawler / collector。它对 WebArchiver 的价值不是替代当前 Python runtime，而是提供一组清楚的生产边界：

- crawl session / collector 配置是可复现的运行单元；官方文档把 Collector 描述为包含一个或多个 Crawler 的父级运行单元。
- URL discovery、document processing、metadata mutation 和 committer 分层；官方 manual 把主流程拆为 Collect、Import 和 Commit，接近 ETL。
- incremental crawling 依赖 URL 级状态、checksum、last-modified / etag 等证据，而不是只靠队列顺序。
- 提交到外部 search/index/storage backend 通过 committer 抽象完成，crawler 不应把索引、保存和抓取细节混成一个步骤。

## 对 WebArchiver 的启发

- `frontier_attempts` 应继续成为抓取事实；HTTP validator（`etag`、`last_modified`）、content checksum、not-modified outcome 和 conditional request evidence 应分阶段接入 adaptive refetch。当前 capture 层已能只读观察这些证据的覆盖率，但还不执行 conditional request。
- `capture_search_documents` 和未来 script-owned structured tables 更像 Norconex committer 的目标；保存/索引应是抓取事实上的派生提交，而不是 runner 内部隐式副作用。
- sitemap / robots / topic scorer / branch yield 可以继续作为 scheduler evidence，但是否重新抓取某个 URL 应逐步加入 HTTP cache validator 和 content signature。
- 生成脚本保存什么由脚本决定，但平台仍应记录 committer lineage：输入 capture、处理器版本、输出表/索引、质量门禁结果。

## 本轮落地记录

- 本轮没有引入 Java collector 或 connector runtime。
- 本轮把 Norconex 的 incremental crawling / committer 思路记录为后续 `evaluation_policy`、adaptive refetch 和保存 lineage 的参考。
- `GET /api/captures/http-validator-coverage-profile` 已新增 `norconex-nutch-inspired-capture-http-validator-coverage-profile-v1`，从 bounded recent GET/POST captures 的 `response_headers_json` 和 response artifact digest metadata 统计 ETag、Last-Modified、Cache-Control、HTTP 304/not-modified 和 payload digest coverage。bounded `capture_profiles` 只返回 capture kind/id、time、status bucket、validator booleans、payload digest prefix 和 readiness status，不返回 raw URL、raw header values、artifact path 或 payload bytes。limitations 明确 `not_conditional_fetch_runtime`、`not_http_validator_store`、`not_adaptive_fetchschedule_runtime`、`not_ready_queue_mutation`、`not_content_change_detector`、`raw_header_values_not_returned` 和 `payload_bytes_not_read`，因此它只是 incremental crawling evidence observation，不是 runtime conditional fetch 或 scheduler mutation。
- `FrontierStrategyDescriptor` 新增 `evaluation_policy`，先把历史 attempt shadow replay、baseline strategy、lookback window、minimum labeled outcomes 和指标集合放入可审计策略描述符。
- `POST /api/frontier/strategy-scorecard` 已能基于最近 `frontier_attempts` 输出最小 historical outcome scorecard、`discovery_hit_rate`、`mean_discovered_url_count`、`saved_information_hit_rate`、`mean_saved_record_count`、`mean_structured_field_count`、`search_index_hit_rate`、`mean_search_index_document_count`、`readable_search_index_hit_rate`、`mean_readable_search_index_document_count`、`low_noise_search_index_hit_rate`、`mean_low_noise_search_index_document_count` 和 `shadow_replay` selected-only score comparison，也会基于 run-next `decision_json.candidate_snapshot` 输出带 `skipped_reasons` / `truncated_snapshots` 诊断的 `candidate_snapshot_replay` bounded snapshot comparison；discovery-yield metrics 来自 attempt `discovered_count`，saved-information yield metrics 来自 attempt `saved_information_summary`，search-index yield metrics 来自 `capture_search_documents`，readable search-index yield 进一步要求 indexed `readability_signal.is_probably_readable=true`，low-noise search-index yield 进一步要求 `readability_signal.template_noise_ratio <= 0.25`，并用 `quality_yield_policy.low_noise_template_noise_ratio_max=0.25` 暴露阈值；yield evidence coverage counts 会输出 `discovery_evidence_attempts`、`saved_information_summary_attempts` 和 `search_index_matchable_attempts`，`evidence_coverage.profile=frontier-strategy-scorecard-evidence-coverage-v1` 会输出 covered/missing attempts 与 coverage_rate，`evidence_gaps` 会列出缺口 reason，三者都与 Norconex discovery / committer / useful output lineage 的边界一致；完整 candidate-set counterfactual decision replay 仍是后续工作。
