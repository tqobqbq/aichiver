# SolrWayback

## 基本信息

- 类型：WARC-derived archive search / playback application
- 主线归属：主线 1 + 主线 2
- GitHub：<https://github.com/netarchivesuite/solrwayback>
- 文档：<https://github.com/netarchivesuite/solrwayback/wiki>

## 为什么纳入

WebArchiver 已有 `capture_search_documents`、lightweight query analyzer、fielded ranking、snippet diagnostics 和 replay / WACZ export。SolrWayback 的价值是展示归档搜索不只是普通全文搜索：它应能从 WARC-derived search index 搜到 URL、文本、图片、链接、截图等归档对象，并通过 facets 帮 operator 快速缩小范围，再跳转到 replay。

这对 WebArchiver 的下一步很直接：搜索 API 可以先提供轻量 `include_facets`，按 capture kind、HTTP status 和 matched fields 聚合结果。

## 公开资料里的实现框架细节

- SolrWayback 使用 Solr 索引 WARC-derived metadata 和文本，提供归档搜索与回放导航。
- 常见能力包括 URL / domain / date / content 维度查询、facets、image / link / screenshot 相关搜索和 replay 入口。
- 它把 archive search 与 replay 结合，而不是只返回数据库行。

## 与 WebArchiver 的相同点

- 都需要让保存结果变成可检索 corpus。
- 都需要把搜索结果连接到 replay URL 或 capture manifest。
- 都需要保留 WARC / capture lineage，避免搜索结果脱离归档证据。

## 与 WebArchiver 的关键差异

- SolrWayback 依赖成熟 Solr index；WebArchiver 当前使用数据库内 `capture_search_documents` 和轻量 analyzer。
- SolrWayback 更偏归档检索产品；WebArchiver 还要把搜索质量反馈给 frontier 和 AI generated script。
- WebArchiver 目前还没有 image/link/screenshot 专用索引。

## 对本项目的启发

- 搜索结果应支持 facets，至少按 `capture_kind`、`http_status`、`matched_fields` 统计，帮助 operator 从归档 corpus 中缩小范围。
- 搜索结果应长期包含 replay URL / manifest URL / capture identity，形成 search-to-replay navigation。
- `snippet_diagnostics.term_field_matches` 已经是 fielded search 的好基础；facets 可以复用 `matched_fields`。
- `include_facets` 应作为 opt-in 参数，避免改变默认 API 响应形状。

## 本轮落地方向

- 新增轻量 search facets helper。
- `/api/search?include_facets=true` 返回 `facets`，默认仍只返回 `items`，保持兼容。

## 建议优先借鉴

1. archive-native search 应直接连接 replay。
2. facets 是 operator review 和 corpus exploration 的基础能力。
3. 先做数据库内轻量 facets，再考虑外部搜索引擎。
4. 后续扩展 image/link/screenshot/document type facets。

## 参考资料

- <https://github.com/netarchivesuite/solrwayback>
- <https://github.com/netarchivesuite/solrwayback/wiki>
