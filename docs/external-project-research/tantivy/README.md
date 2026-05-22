# Tantivy

## 基本信息

- 类型：开源 Rust full-text search engine library
- 主线归属：主线 2 的搜索索引 / ranking 基础设施，兼顾主线 1 的 archive search 与主线 3 的结构化抽取结果检索
- 官网：<https://tantivy-search.github.io/>
- GitHub：<https://github.com/quickwit-oss/tantivy>
- 官方文档：<https://docs.rs/tantivy/latest/tantivy/schema/>

## 公开资料里的实现框架细节

- Tantivy 使用严格 schema；字段需要预先定义名称、类型，以及 indexed / stored field 行为。
- schema 文档把搜索结果生成拆成两阶段：先用索引找到 doc ids，再读取生成结果页需要的 stored fields。
- `TextOptions` 独立暴露 indexing options 与 stored flag；一个 text field 可以用于检索，但不必完整作为 stored field 返回。
- `STORED` 字段可按 doc id 取回，但 stored field 读取不是倒排检索本身；这给“大文本可检索、小文本可展示”的边界提供了清晰参考。

## 与 WebArchiver 的相同点

- 都需要把网页正文、URL、结构化字段、topic metadata 和脚本版本组织成可检索字段。
- 都需要区分 retrieval surface 与 result display surface：检索可以依赖更多文本，结果页只需要展示 URL、标题、少量 snippet 与诊断证据。
- 都需要控制索引体积；WebArchiver 预期十亿级 URL / 千亿次 crawl，不能把长正文在 artifact、JSON metadata、document 字段里无限重复保存。

## 与 WebArchiver 的关键差异

- Tantivy 是独立倒排索引库；WebArchiver 当前仍以 Postgres / SQLite 兼容的 `capture_search_documents` 作为可重建轻量索引源。
- Tantivy 的 schema 是搜索引擎内部 schema；WebArchiver 还要保留 capture manifest、WARC/WACZ、frontier、topic learning 和 AI-generated crawler lineage。
- Tantivy stored fields 可以由引擎直接取回；WebArchiver 的完整正文真相仍应来自 artifact / derived corpus，而不是把搜索表变成第二份全文仓库。

## 对本项目的启发

- `capture_search_documents.document` 不应长期承担“完整可检索全文”和“完整可展示 stored field”两个职责；应先拆成 indexed text source 与 bounded stored preview 的逻辑边界。
- `indexed_fields_json` 可以保留 result/snippet 所需的 bounded preview、quality metadata、topic evidence 和 structured fields；大正文仍由 artifact / readable derived text 负责持久保存。
- 当某些词只存在于 indexed-but-not-fully-stored text 时，search result 仍应保留命中，并在 `snippet_diagnostics` 标明 stored text truncated，而不是把 FTS 命中误删。

## 本轮已落地

- `build_capture_search_document()` 现在会先构造完整 `_search_vector_document`，再把长文本字段压缩为 bounded stored preview。
- `indexed_fields_json.search_document_storage` 记录 `profile=tantivy-inspired-indexed-vs-stored-text-v1`、`max_stored_text_chars`、`stored_text_truncated` 和被截断字段的 original/stored chars。
- `_upsert_capture_search_document()` 使用 `_search_vector_document` 构建 `search_vector`，但不会把这个私有字段持久化到 ORM row。
- indexed search 序列化时，如果命中来自 truncated stored text，不再用 bounded `document` 的 contains check 丢弃结果，并在 `snippet_diagnostics.stored_text_truncated=true` 中暴露诊断。
- `GET /api/search/index-capacity-plan` 会把 future index 拆成 postings、term dictionary、bounded stored fields 和 doc values / fast fields 的容量估算，继续强调完整正文真相来自 capture artifacts 或 derived corpus，而不是 stored field。
- `GET /api/search/segment-merge-plan` 会输出 `lucene-tantivy-inspired-search-segment-merge-plan-v1`，把 future index 建模为 `immutable_segments_with_background_merges`，估算 flush segment fanout、target segments、merge levels 和 per-shard merge pressure。limitations 包含 `not_tantivy_index_writer` 和 `not_merge_scheduler`，因此它不是 Tantivy writer、segment merge policy runtime 或 artifact store。

## 参考资料

- <https://docs.rs/tantivy/latest/tantivy/schema/>
- <https://docs.rs/tantivy/latest/tantivy/schema/struct.TextOptions.html>
