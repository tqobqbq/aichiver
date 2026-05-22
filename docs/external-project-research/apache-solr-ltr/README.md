# Apache Solr Learning To Rank

调研日期：2026-05-22

## 基本信息

- 类型：Apache Solr 内置 Learning To Rank / reranking 组件
- 主线归属：主线 2
- 官方文档：<https://solr.apache.org/guide/solr/latest/query-guide/learning-to-rank.html>

## 公开资料里的实现框架细节

- Solr LTR 把 ranking 特征和模型拆成两个显式存储边界：feature store 与 model store。
- Feature store 可以按 store name 管理不同特征集合，模型引用同一个 store 中的 feature names。
- 查询时可以通过 LTR rerank parser 对 top-N 文档重新打分，而不是替换全部一阶段检索。
- 文档说明支持特征 logging transformer，可输出 dense 或 sparse 特征向量，便于离线训练、调试和判断特征覆盖。
- 模型上线不是“隐式替换排序公式”，而是显式上传、命名、引用 feature store，再通过查询参数启用 rerank。

## 与 WebArchiver 的相同点

- WebArchiver frontier ranking 也需要先有稳定、可复现的 feature log，再训练或激活更复杂的 scorer。
- 两者都需要把“特征提取”“人工/行为 judgment”“模型候选”“运行时排序”拆开，避免一个黑盒分数直接控制生产调度。
- 两者都适合用 sparse feature 表达：大多数 URL 只有少数 link context、DOM region、graph 或 topic signal 命中。

## 与 WebArchiver 的关键差异

- Solr LTR 面向搜索结果 reranking；WebArchiver 的排序会改变未来抓取、存储和学习数据分布，错误代价更高。
- Solr 的 judgment 通常来自搜索相关性；WebArchiver 的 judgment 还包括 topic label、capture success、saved information yield、template noise、recrawl value 和 generated crawler output quality。
- WebArchiver 不能把 raw URL、raw page text 或站点私有路径直接塞进长期训练日志；需要 compact buckets / ids / digest evidence。

## 已落地到 WebArchiver

- 新增 `TopicLearningService.frontier_ltr_feature_store_profile()` 和 `GET /api/topic-review/frontier-ltr-feature-store-profile`，返回 `solr-ltr-inspired-frontier-feature-store-profile-v1`。
- 该 profile 从最近 `topic_frontier_states.metadata_json.topic_feature_log` 和 `topic_page_label_records` 生成 bounded feature-store readiness 观察面。
- 响应包含 feature store name、feature schema version、sparse compact JSON format、model store activation boundary、feature log coverage、judgment count、label counts、topic/uncertainty score buckets、feature name counts、graph feature coverage 和 training readiness。
- 对 raw-like feature names（例如 `raw_url`、`raw_page_text`、`raw_html`）只计入 `raw_like_feature_name_count`，不把原始字段名和值作为可消费 feature 输出；响应也不返回 raw URL 或 raw page text。
- `ltr_boundaries` 明确当前只是 feature logging / judgment readiness：不上传 Solr feature store、不训练 LTR 模型、不启用 runtime frontier rerank、不自动激活 scorer。

## 对本项目的启发

1. Frontier scorer 的下一步不应直接“换模型”，而应先稳定 feature store contract：feature name、schema version、sparse encoding、label/judgment join 和 holdout bucket。
2. 运行时优先继续使用当前 topic score / priority score；LTR 风格模型先作为 offline candidate，经 review gate 后再进入 scorer version registry。
3. Feature logging 要保持 compact：URL id、domain id、path pattern bucket、DOM region bucket、graph feature digest、topic score bucket、uncertainty bucket，而不是 raw URL / raw page text。

## 未做

- 还没有真正的 LTR 模型训练、model artifact registry 上传、runtime rerank 或 automatic scorer activation。
- 还没有把 capture success、saved information yield 和 generated crawler quality 全部转成统一 judgment row。
- 还没有跨 scorer version 的 dense/sparse feature export artifact。

## 参考资料

- Apache Solr Learning To Rank: <https://solr.apache.org/guide/solr/latest/query-guide/learning-to-rank.html>
