# Apache Lucene

## 基本信息

- 类型：开源 search engine library / information retrieval toolkit
- 主线归属：主线 1 的保存证据检索层，兼顾主线 2 的 topic-aware ranking 和主线 3 的结构化保存结果检索
- 官网：<https://lucene.apache.org/>
- GitHub：<https://github.com/apache/lucene>
- GitHub stars：3,431（截至 2026-05-17，通过 GitHub API 查询）
- 最近活跃：`2026-05-15T16:57:56Z` pushed_at（截至 2026-05-17，通过 GitHub API 查询）

## 公开资料里的实现框架细节

- Lucene 定位是 high-performance、full-featured search engine library，核心是 information retrieval library，而不是 crawler、archive runtime 或 AI extractor。
- Lucene API 把 analyzer、query parser、index/searcher、similarity/scoring、stored fields/highlighter 拆成独立边界。
- `QueryParser` 用 `Analyzer` 解析输入 query，并支持 field、term、phrase、range、boolean operator 等查询语法。
- `BM25Similarity` 是 Lucene 的主流相关性模型之一，公开 API 暴露 `k1`、`b` 等参数和 scorer，说明 ranking 不应只是捕获时间排序。
- `UnifiedHighlighter` 把原文切成 passages，按 passage score 选择并格式化 highlighted snippets，说明 snippet 应该是搜索解释的一部分，而不是随机截断正文。

## 与 WebArchiver 的相同点

- 都需要把保存下来的网页、正文派生、结构化字段和主题 metadata 变成可查询对象。
- 都需要区分字段权重：URL、title、structured field、readable text、topic evidence 对搜索结果的重要性不同。
- 都需要给用户返回可解释结果，包括 matched fields、rank diagnostics 和 snippet。

## 与 WebArchiver 的关键差异

- Lucene 是通用搜索库，不负责 WebArchiver 的 capture manifest、WARC/WACZ、topic frontier、AI 生成脚本、DDL 治理或 trial workflow。
- Lucene 使用真正的倒排索引、term statistics 和 scoring model；WebArchiver 当前仍是 `capture_search_documents.document` + JSON fields 的轻量索引。
- Lucene query syntax 很丰富；WebArchiver 目前不应直接暴露完整 Lucene-style grammar，以免在没有倒排索引和安全解析边界时制造复杂语义。

## 对本项目的启发

- Search / Indexing v2 不应长期停留在整段 substring 匹配；即使暂不引入 Lucene，也应该先把 query analysis、fielded matching、field weights、topic bonus 和 snippet evidence 明确分层。
- `CaptureSearchDocument.indexed_fields_json` 适合继续承载 readable text、structured fields、topics、script version 和 topic relevance，但查询执行应逐步从“整段 document contains query”升级为 analyzed terms。
- 多词 query 应支持跨 indexed fields 命中，例如 `solar battery` 可以由 readable text 命中 `solar`、structured title 命中 `battery`，再按字段权重排序。
- 当前 lightweight analyzer 只做 Unicode word term 分解和 AND semantics；后续才考虑 phrase query、field query、language analyzer、BM25-like score 或数据库 native full-text index。
- Snippet 后续应从“第一个命中字段周边窗口”升级成 passage-based snippet，记录 snippet source field 和 matched terms。

## 建议优先借鉴

1. 保留当前轻量索引表，但把 query analysis 和 fielded matching 作为 service 层显式概念。
2. 让多词 query 用 analyzed terms 匹配，先要求所有 terms 在 document 中出现，再用字段命中解释 rank。
3. 保留 `rank_diagnostics`，继续把 field score、topic bonus、matched fields 和后续 BM25-like signal 写清楚。
4. 后续若接入 SQLite/Postgres full-text 或外部 search backend，保持 `CaptureSearchDocument` 作为可重建的索引源，而不是让搜索后端成为唯一真相。

## 本轮已落地

- `src/webarchiver/search/service.py` 增加轻量 query analyzer，把 indexed search 的 query 拆成 terms。
- indexed search 的数据库预过滤不再只检查整段 query substring，而是要求每个 analyzed term 至少在 `document` 中出现。
- `_serialize_indexed_search_result()` 使用同一套 terms 判断结果是否有效，并允许 terms 分散在 readable text、structured fields 等 indexed fields 中。
- indexed search 结果新增 `snippet_diagnostics`，记录 snippet 的 `source_field` 和该字段命中的 analyzed terms，先把 UnifiedHighlighter 式 snippet evidence 落成兼容字段。
- `snippet_diagnostics.term_field_matches` 现在会列出每个 analyzed term 分别命中的 indexed fields，让跨字段多词 query 的解释不只停留在最终 snippet 来源字段。
- indexed snippet 仍优先围绕完整 query phrase；当多词 query 分散在不同字段、source field 中不存在完整 phrase 时，会回退到该字段实际命中的 analyzed term 定位片段。
- 纯标点 query 不会因为 analyzer 产出空 terms 而退化成 match-all。
- `GET /api/search/index-capacity-plan` 现在输出 `lucene-tantivy-inspired-search-inverted-index-plan-v1`，按 document count、unique terms、postings bytes、term dictionary、bounded stored preview、doc values 和 shard count 估算 future inverted index 容量。该响应保留 `not_runtime_search_backend`、`not_lucene_index_writer` 和 `not_full_bm25_statistics`，因此只是容量和 schema boundary 诊断，不是 Lucene runtime。
- `GET /api/search/segment-merge-plan` 现在输出 `lucene-tantivy-inspired-search-segment-merge-plan-v1`，把 future search index 建模为 `immutable_segments_with_background_merges`，估算 flush segment 数、target segment 数、merge levels、segment fanout 和 per-shard merge pressure。该响应保留 `capacity_plan_only`、`not_runtime_search_backend`、`not_lucene_index_writer`、`not_tantivy_index_writer`、`not_merge_scheduler` 和 `not_raw_artifact_store`，因此只是 segment merge capacity diagnostic，不是 Lucene writer 或 merge scheduler。

## 参考资料

- <https://lucene.apache.org/>
- <https://github.com/apache/lucene>
- <https://lucene.apache.org/core/10_3_1/queryparser/org/apache/lucene/queryparser/classic/QueryParser.html>
- <https://lucene.apache.org/core/10_3_1/core/org/apache/lucene/search/similarities/BM25Similarity.html>
- <https://lucene.apache.org/core/10_3_1/highlighter/org/apache/lucene/search/uhighlight/UnifiedHighlighter.html>
