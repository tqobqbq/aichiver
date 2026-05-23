# text-dedup

## 项目定位

`text-dedup` 是面向文本数据集去重的工具集，包含 exact hash、suffix array、MinHash + LSH 等多种去重路径。对 WebArchiver 的价值在于把“只保存有用信息、不重复保存网页模板和轻微改写正文”的目标拆成可批处理、可度量、可复查的 dedup pipeline，而不是在生成爬虫运行时直接做不可审计的删除。

## 关键机制

- MinHash + LSH 路径用于发现 near duplicates，而不是只处理字节级完全重复。
- 项目提供统一 CLI，把输入数据集、文本字段、输出路径和去重参数显式化，提醒 WebArchiver 的 generated crawler dedup 也要有 manifest / descriptor，而不是隐式散落在脚本代码里。
- Spark variant 适合大数据集，但小数据集有额外开销；这对应 WebArchiver 的策略：在线 run summary 只记录 compact evidence，真正的大规模候选生成应是独立容量规划和后续批处理。
- LSH near-duplicate 结果仍应保留 candidate / cluster evidence，供 review 或 promotion gate 消费。

## 对 WebArchiver 的启发

- Generated crawler 的 near-duplicate pressure 应从当前 SimHash pair preview 演进为 MinHash signature index + LSH bucket candidates，用于跨 run/window/site 查找相似 useful text。
- 保存策略不能只看 readable text digest 是否相同；轻微模板变化、分页重复和 syndicated content 需要 approximate Jaccard candidate evidence。
- 在十亿级 saved records 下，候选对也必须采样/分桶/分片，避免把 near-duplicate graph 变成全量 raw text join。

## 本轮落地

- `GET /api/generated-scripts/content-near-duplicate-index-plan` 把 text-dedup 的 MinHash+LSH pipeline 约束为只读 capacity / contract plan。
- plan 输出 `estimated_signature_row_count`、`estimated_lsh_bucket_entry_count`、`estimated_candidate_pair_count`、`signature_row_shape`、`lsh_bucket_entry_shape`、`candidate_pair_row_shape` 和 `index_pressure`。
- `dedupe_boundaries` 明确 candidate generation 只发生在 manual storage policy activation 之前；runtime storage-skip、payload deletion、crawler execution、training 和 auto promotion 都不在本轮范围。
- `GET /api/generated-scripts/content-near-duplicate-index-feed-readiness-profile` 把 recent generated run 的 compact signature evidence 映射成 future MinHash/LSH feed readiness：只返回 signature row / LSH bucket candidate counts、partition key、review candidate counts 和 recommended feed action，不写 index、不做 LSH query、不返回 raw text 或 raw field values。

## 参考资料

- MinHash + LSH docs: <https://chenghaomou.github.io/text-dedup/minhash.html>
- API / CLI docs: <https://chenghaomou.github.io/text-dedup/index.html>
- GitHub: <https://github.com/ChenghaoMou/text-dedup>
