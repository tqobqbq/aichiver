# YaCy

调研日期：2026-05-18

## 主要来源

- YaCy documentation: https://yacy.net/docs/
- YaCy Crawler API: https://yacy.net/api/crawler/
- YaCy Search Server GitHub: https://github.com/yacy/yacy_search_server

## 为什么值得看

YaCy 是开源去中心化搜索引擎，包含 crawler、URL queue、document indexing、ranking 和 peer-to-peer index sharing。其 GitHub README 明确把它描述为带 search index、search UI、index creation 和 scheduler 的完整 search engine application。它对 WebArchiver 的价值在于展示“搜索引擎式 crawler”不是单个 fetch loop，而是 crawl profile、URL 状态、索引提交、ranking 和 operator 控制的组合系统。

## 对 WebArchiver 的启发

- 主线 2 的 frontier 应持续向“可解释的搜索引擎调度面”收敛：URL demand、host capacity、topic relevance、duplicate/trap suppression 和 search index yield 分开记录。
- 搜索结果质量不只取决于抓取数量；ranking、snippet、field diagnostics 和 topic relevance metadata 必须进入可审计结果。
- YaCy 的 crawler + index 一体化提醒本项目要避免另一个极端：WebArchiver 仍应保持 archive evidence、frontier decision、search document 和 AI structured save 的边界清楚。
- 去中心化 peer index 不适合作为当前目标；本项目更需要单实例内的 strategy comparison、历史 attempt replay 和 operator review。

## 本轮落地记录

- 本轮没有引入 P2P 或 YaCy 式分布式 index。
- 本轮将 YaCy 作为主线 2 的完整 crawler/search 系统参考，补充到外部项目索引。
- `evaluation_policy` 的指标集合包含 topic hit、capture success、priority、host budget blocking、`duplicate_suppression_rate`、`discovery_hit_rate`、`mean_discovered_url_count`、`saved_information_hit_rate`、`mean_saved_record_count`、`mean_structured_field_count`、`search_index_hit_rate`、`mean_search_index_document_count`、`readable_search_index_hit_rate`、`mean_readable_search_index_document_count`、`low_noise_search_index_hit_rate` 和 `mean_low_noise_search_index_document_count`，`POST /api/frontier/strategy-scorecard` 会输出 `shadow_replay` selected-only score comparison、discovery-yield metrics、saved-information yield metrics、search index yield、readable search index yield、low-noise search index yield、`quality_yield_policy.low_noise_template_noise_ratio_max=0.25`、yield evidence coverage counts（`discovery_evidence_attempts`、`saved_information_summary_attempts`、`search_index_matchable_attempts`）、`evidence_coverage.profile=frontier-strategy-scorecard-evidence-coverage-v1`、`evidence_gaps` 和带 `skipped_reasons` / `truncated_snapshots` 诊断的 `candidate_snapshot_replay` bounded snapshot comparison；后续仍需扩展为完整 candidate-set replay 和更深的 ranking / index quality diagnostics。
