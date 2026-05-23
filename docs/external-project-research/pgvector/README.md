# pgvector

## 基本信息

- 类型：Postgres extension for vector similarity search
- 主线归属：主线 2（topic relevance）+ 主线 3（AI extraction / page similarity）
- 官网：<https://github.com/pgvector/pgvector>

## 为什么纳入

WebArchiver 当前的 topic relevance 全部基于规则评分（`topic_link_rule_v1`：URL token、anchor、surrounding text、DOM region），没有语义层。规则评分在站内 "/post/:id" vs "/search/:id" 这种 path-level 区分上很有效，但跨站点判断"这个页面与主题相关"时存在天花板：

- 同一意图不同表达：rule scorer 看不到 "深度学习" vs "deep learning" vs "neural networks" 是同主题
- 短 anchor / 模糊 URL token：评分器没有上下文可用
- 跨语言主题判断
- 新增主题不需要重写规则

pgvector 把语义向量保留在 Postgres，让 `urls` / `topic_frontier_states` / `capture_search_documents` 可以直接 join 一个 `embedding vector(768)` 列，做 cosine 相似度比较，不需要拉起 Qdrant / Weaviate 等独立向量服务。这与项目"保持 Postgres 优先"路线一致。

## 可借鉴点

- **类型与索引**：`embedding vector(768) NOT NULL` 列 + `CREATE INDEX ON topic_centroids USING hnsw (embedding vector_cosine_ops)` 提供 HNSW 近邻索引（pgvector 0.5+）。
- **混合查询**：`SELECT id, embedding <=> $1 AS distance FROM urls WHERE apex_domain_id = $2 ORDER BY embedding <=> $1 LIMIT 50` 让 SQL filter（apex_domain_id 等结构化条件）与 vector ANN 在同一 query plan 中执行。
- **多种距离**：`<->` (L2), `<=>` (cosine), `<#>` (inner product)。topic relevance 一般用 cosine（embedding 已归一化）。
- **Sparse vector** (pgvector 0.7+)：`sparsevec(N)` 类型支持 SPLADE / BM25-like 稀疏向量与 dense 向量混合。
- **Quantization**：half-precision (`halfvec`) 和 binary (`bit`) 类型让 10^9 向量在单节点可存。
- **Reindex without downtime**：HNSW 索引可以 `CREATE INDEX CONCURRENTLY` 重建。

## 与 WebArchiver 的差异

- WebArchiver 目前没有 embedding 模型集成；引入 pgvector 之前必须先决定：
  - embedding 模型（BGE-small、E5-small、Sentence-Transformers MiniLM 等都是 384-768 维）
  - embedding 来源（启动时全量计算 vs 按需 / 抓取时计算）
  - embedding 在哪一层注入：`urls`（页面/URL 级）vs `capture_search_documents`（capture 级）vs 全部
- 向量计算如果走 LLM provider 会带来成本与延迟；可以用本地 small model（sentence-transformers 或 ONNX runtime）。
- HNSW 索引在 10^9 行规模需要 10s of GB 内存；这是 Citus / sharding 之前要先解决的容量问题。

## 本轮落地

- 写入 `docs/external-project-research/pgvector/README.md` 作为 topic relevance v2 与 page similarity dedupe 的参照基线。
- 不在本轮安装 pgvector 或引入 embedding 依赖；评分仍走 rule-based + branch yield。
- 在 `docs/superpowers/specs/` 里规划下一轮 embedding 整合时，明确 embedding model、维度、注入层、索引类型。

## 2026-05-23 追加落地

- 新增 `TopicLearningService.topic_embedding_capacity_plan()` 和 `GET /api/topic-review/topic-embedding-capacity-plan`，返回 `pgvector-inspired-topic-embedding-capacity-plan-v1`。
- plan 把 embedding 设计先收敛成 capacity / migration review contract：默认 10 亿 `capture_search_documents`、20% indexed fraction、384 维 halfvec、2 个 embedding version、HNSW overhead 1.5 和 4096 shard，输出 retained vector count、vector storage GiB、HNSW index GiB、总 GiB 和 per-shard sizing。
- `embedding_model_contract` 固定 small local sentence embedding model family、candidate dimensions `[384, 768]`、`distance_metric=cosine`、`vector_type=halfvec`、`embedding_model_version_required=true`；`injection_layer_plan.primary_layer=capture_search_documents`，secondary layer 为 `topic_centroids`，`urls_table_embedding=not_primary_storage_layer`。
- row shape 只保留 `capture_search_document_id`、embedding model/schema version、`embedding_halfvec`、content digest prefix、language bucket、topic centroid version 和 day bucket；limitations 明确 `capacity_plan_only`、`not_pgvector_extension_install`、`not_embedding_model_runtime`、`not_embedding_table_migration`、`not_hnsw_index_creation`、`not_runtime_vector_search`、`not_semantic_deduplication_decision`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。

## 后续建议

1. 评估在 `topic_scorer_versions` 中新增 "embedding-cosine-v1" 评分器，引入小 embedding model（bge-small-en-v1.5 384 维 / multilingual-e5-small）作为本地 ONNX runtime；评分接口对外不变，只增加 candidate scorer。
2. 在 `capture_search_documents` 增加 `embedding halfvec(384)` 列（约 768 bytes/行；10^11 行需要 ~70TB，应在 capture 表分片到位后再考虑）。
3. 用 pgvector 做 near-duplicate page detection：cosine distance < threshold 的 capture 视为重复，把 WARC revisit decision 从 exact digest 扩展到语义重复。
4. embedding 模型版本必须写入 evidence (`embedding_model_version`)，与 scorer version 一样保留 lineage。

## 参考资料

- <https://github.com/pgvector/pgvector>
- <https://www.timescale.com/blog/pgvector-vs-pinecone-cost-and-performance/>
- <https://supabase.com/blog/openai-embeddings-postgres-vector>
