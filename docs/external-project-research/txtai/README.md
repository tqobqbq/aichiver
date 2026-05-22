# txtai (embeddings database + RAG toolkit)

## 基本信息

- 类型：Python embeddings database + hybrid search + RAG pipelines
- 主线归属：主线 2（topic relevance v2）+ 主线 3（capture-corpus retrieval）
- 官网：<https://github.com/neuml/txtai>

## 为什么纳入

WebArchiver 当前的 topic relevance 是 rule-based + branch yield；search 是 PostgreSQL FTS。两者都不利用语义。txtai 给出一个 Postgres/SQLite-friendly 的方式把 dense embedding + BM25 + 结构化 filter 组合在一个查询里：

- Embedding index（FAISS / HNSW / IVFFlat）
- BM25 sparse index（与 dense 同时维护）
- Metadata SQL filter（与 retrieval 在同一查询）
- 增量索引（不需要重建）
- 与 sentence-transformers / Hugging Face 模型自然集成

它是 "把向量与全文索引留在数据库" 路线的成熟参照，避免 Qdrant / Weaviate 等独立向量服务。

## 可借鉴点

- **Hybrid search**：`embeddings.search('query', limit=10, weights={"hybrid": 0.6})` 同时跑 sparse + dense，输出加权 fusion；topic relevance v2 应直接借鉴。
- **Metadata index**：`embeddings.search("query", filter="apex_domain_id = 123 AND topic_score > 0.5")` 让向量召回与结构化 filter 在同一 query；与 pgvector + SQL filter 路线对齐。
- **Indexing pipeline**：`embeddings = txtai.Embeddings(path="sentence-transformers/all-MiniLM-L6-v2")`、`embeddings.index([(id, text, metadata)])`；增量 `embeddings.upsert()` 与 reindex 都不需要重建整张表。
- **Sparse + dense + RRF fusion**：原生支持 Reciprocal Rank Fusion，是当前 dense-only 召回的明显升级。
- **RAG pipeline**：`embeddings.search` 后接 LLM extractor，把 capture 内容作为 retrieval context 喂给 generated-spec evaluator；可用于 trial run 自动建议哪个 capture 与目标主题最相关。
- **Persistence**：SQLite / DuckDB / Postgres backend；与 pgvector 配合直接落 PG。

## 与 WebArchiver 的差异

- txtai 默认用 FAISS 文件作为 vector store；与 pgvector + Postgres FTS 的组合更适合 WebArchiver。
- txtai 的 BM25 实现不及 Lucene / Tantivy 成熟；如果走 Postgres FTS + pgvector，可以省去 txtai 的 BM25 层。
- txtai 强调 "embedded database" 模式（与应用同进程）；多节点部署需要外部 vector store（pgvector）。
- txtai 与 sentence-transformers 紧耦合；如果走 ONNX runtime + 小 embedding model，需要自己写 encode 层。

## 本轮落地

- 写入 `docs/external-project-research/txtai/README.md`。
- 不在本轮引入 txtai；保留 rule-based topic scorer 与 PostgreSQL FTS。
- topic relevance v2 / search v2 design 时把 txtai 的 hybrid retrieval API surface 作为参考接口。

## 后续建议

1. 引入小 embedding model（bge-small-en-v1.5 或 multilingual-e5-small）作为本地 ONNX runtime；评分接口对外不变，增加 candidate scorer "embedding-cosine-v1"。
2. 把 `topic_link_scorer` 升级为 hybrid：rule-based score + dense cosine score + RRF fusion。
3. 把 `/api/search` 升级为 hybrid：FTS BM25 rank + dense cosine 与 RRF fusion；返回的 `rank_diagnostics` 同时记录两路 score。
4. 评估 txtai 作为 capture-corpus retrieval CLI（操作员快速找出 "与主题相关的 capture"）；不替代正式 search service。

## 参考资料

- <https://neuml.github.io/txtai/embeddings/>
- <https://neuml.github.io/txtai/embeddings/configuration/>
- <https://github.com/neuml/txtai/blob/master/examples/01_Introducing_txtai.ipynb>
