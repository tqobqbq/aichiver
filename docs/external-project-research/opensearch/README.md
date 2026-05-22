# OpenSearch

## 基本信息

- 类型：分布式搜索、分析和 observability 引擎
- 主线归属：主线 2，同时影响主线 1 的 archive search 和主线 3 的抽取质量审查
- 官网：<https://opensearch.org/>
- GitHub：<https://github.com/opensearch-project/OpenSearch>
- 官方文档：<https://docs.opensearch.org/>

## 为什么纳入

- WebArchiver 已经从 Lucene / SolrWayback 借鉴 query analysis、snippet diagnostics 和 facets；OpenSearch 更适合作为“搜索 API 查询层”参考，尤其是 query、filter 和 aggregations 的边界。
- 本项目的 archive search 已开始暴露 `language`、`readability_status`、`min_readability_score` 和 `max_template_noise_ratio` 等过滤器，需要明确这些 filter 是 narrowing evidence，不应混入全文相关性排序。
- OpenSearch 的 aggregations/facets 思路也提醒本项目：当前 `include_facets=true` 只是结果侧轻量聚合，不是索引侧 doc-values / keyword field aggregations。

## 公开资料里的实现框架细节

- OpenSearch query DSL 的 `bool` query 区分 `must`、`should`、`must_not` 和 `filter`；其中 `bool.filter` 用于必须匹配但不贡献相关性分数的条件。
- Aggregations 用于把搜索结果按字段分桶或计算摘要；这和 UI 上的 facets / refinements 是同一类搜索产品边界。
- 对可聚合字段，OpenSearch 生态通常要求使用 keyword/raw field 这类不分词字段，而不是直接对长文本 analyzer 字段做精确聚合。

## 与 WebArchiver 的相同点

- 都需要把全文 query 和结构化 filter 分开，避免 filter 影响相关性解释。
- 都需要把 facet/aggregation 结果作为搜索探索面，而不是只返回 flat result list。
- 都需要区分 text field 和 keyword/raw field，否则语言、状态、类型等 facets 会变得不稳定。

## 与 WebArchiver 的关键差异

- OpenSearch 是通用分布式搜索引擎；WebArchiver 当前仍使用数据库表和轻量 Python 层结果聚合。
- OpenSearch 的 aggregations 通常在索引层执行；WebArchiver 现在的 `summarize_search_facets()` 是 bounded result set 上的轻量 facet。
- OpenSearch 不解决网页归档证据、replay、frontier learning 或 AI 生成爬虫治理。

## 对本项目的启发

- `SearchFilters` 应继续保持 filter 语义：`capture_kind`、`language`、`readability_status`、`min_readability_score` 和 `max_template_noise_ratio` 是结果约束，不应参与 rank score。
- 当前 `facets` 字段应被文档明确标记为 result-side facets；未来如果迁移到 dedicated search backend，应把 `language`、`readability_status`、`capture_kind` 和 status 类字段作为 keyword/raw field 建模。
- Search API 文档应明确哪些过滤器只能用于 indexed metadata；fallback scanning 没有 readable-text metadata 时不能伪造命中。

## 本轮已借鉴

- `SearchFilters.language`、`SearchFilters.readability_status`、`SearchFilters.min_readability_score` 和 `SearchFilters.max_template_noise_ratio` 都是 filter-only 条件，不贡献 `rank_diagnostics`；`GET /api/search?include_plan=true` 会用 `search_plan.profile=webarchiver-search-query-filter-plan-v1` 显式暴露 `filters_affect_rank=false`。
- `GET /api/search?include_facets=true` 继续暴露 result-side facets，包括 `facets.language` 和 `facets.readability_status`，并通过 `facets_metadata.source=result_side_bounded_items` 标明不是索引侧 aggregation。
- 文档已把这些 facets / aggregations 边界与 OpenSearch 的 `bool.filter` 思路对齐，同时说明当前还不是 OpenSearch 式索引侧 aggregation。
- `GET /api/search/index-capacity-plan` 会单独估算 doc-values / fast-field 风格 facet/filter 字段容量，并用 `not_index_side_aggregation` 明确当前仍不是 OpenSearch 式索引侧 aggregation。

## 建议优先借鉴

1. 后续把 `SearchFilters` 序列化为明确 query/filter plan，便于审计哪些条件参与全文匹配、哪些条件只做过滤。
2. 为 search index 中的 facet 字段保留 keyword/raw field 设计记录，避免未来迁移到 OpenSearch / Elasticsearch / Solr 时重建语义。
3. 给 facets 响应增加来源说明，例如 `source=result_side_bounded_items`，避免 operator 把当前聚合误解为全索引 aggregation。

## 参考资料

- <https://docs.opensearch.org/docs/latest/query-dsl/compound/bool/>
- <https://docs.opensearch.org/docs/latest/aggregations/>
- <https://docs.opensearch.org/docs/latest/field-types/supported-field-types/keyword/>
