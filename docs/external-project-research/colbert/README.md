# ColBERT v2 / PLAID

## 基本信息

- 类型：late-interaction neural retrieval
- 主线归属：主线 2（topic relevance）+ 主线 3（cross-capture retrieval）
- 论文：<https://arxiv.org/abs/2112.01488>
- 实现：<https://github.com/stanford-futuredata/ColBERT>

## 为什么纳入

WebArchiver 的 topic relevance 与 search 如果走 dense embedding，单 vector mean-pool 是 baseline；ColBERT 提供 late-interaction 提升：

- 每个 token 输出 128 维 embedding（而不是 sentence -> 单 vector）
- 查询 token × 文档 token 的 MaxSim 求和作为相关性分数
- 比 mean-pool 的 dense retrieval 准确率高 10-30%，比 cross-encoder 快 100x
- PLAID 索引用 product quantization 压缩 token embedding，10^9 文档可以 1TB 内放下

对 WebArchiver 这种 "判断一个链接与主题是否相关" 的任务，token-level 信号比 sentence-level 更可靠：长 page 的某段与主题强相关、其他段无关时，mean-pool 会被稀释，MaxSim 不会。

## 可借鉴点

- **MaxSim**：`relevance(Q, D) = sum_i max_j (Q_i · D_j)` 让每个 query token 找到最相关的 doc token；这是把 mean-pool 升级为 token-level retrieval 的关键。
- **Centroid + PQ**：PLAID 用 k-means 聚类把 token embedding 量化为 centroid ID + 残差，索引大小从 128 dim × 4 bytes/token 降到 ~1.5 bytes/token。
- **多阶段检索**：先用 centroid lookup 做 candidate 召回（O(k) per query token），再对 candidate 做精确 MaxSim 重排。WebArchiver 的 topic frontier 可以借鉴：先用 host/path 规则筛 candidate，再用 token-level 相似度精排。
- **离线索引**：ColBERT 的 indexer 把 corpus 分 chunk 编码，结果可以增量 merge；与 WebArchiver 的 capture stream 自然 align。

## 与 WebArchiver 的差异

- ColBERT 需要 GPU 训练 / 大规模索引；WebArchiver 没有这种推理基础设施。
- ColBERT 用 BERT-base，模型大、token 编码慢；WebArchiver 后续应考虑更小的 ColBERTv2-distilled 或 PLAID-Lite 变种。
- ColBERT 与 pgvector / FAISS 等 dense 向量库不直接兼容；它有自己的索引格式。把 ColBERT score 作为另一个 candidate scorer，与 dense + rule-based 一起 fusion，更现实。
- ColBERT 训练数据是 MS MARCO；中文 / 多语言场景需要 fine-tune。

## 本轮落地

- 写入 `docs/external-project-research/colbert/README.md`。
- 不在本轮引入 ColBERT；保留 rule-based + 可选 dense embedding 路线。
- 在 topic relevance v3 设计时把 ColBERT MaxSim 与单 vector cosine、cross-encoder reranker 三路比较。

## 后续建议

1. 评估 PLAID-Lite 或 colbert-ir/colbertv2.0 distilled 在 WebArchiver 当前 topic 数据集上的 P@10 / R@50；如果对 long pages 有显著提升，作为 candidate scorer 加入。
2. 如果引入 ColBERT，把 token embedding 保存在 pgvector half-precision 列；MaxSim 通过自定义 SQL function 或 Python 层计算。
3. 把 ColBERT 作为 rerank 阶段：dense retrieval / FTS 召回 top-100，ColBERT MaxSim 精排到 top-10。

## 参考资料

- <https://github.com/stanford-futuredata/ColBERT>
- <https://arxiv.org/abs/2112.01488>
- <https://arxiv.org/abs/2205.09707> (PLAID)
