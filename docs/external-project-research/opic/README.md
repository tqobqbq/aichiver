# OPIC（Online Page Importance Computation）

## 基本信息

- 类型：学术算法 + Apache Nutch 实现（OPICScoringFilter）
- 主线归属：主线 2
- 论文：Abiteboul et al., "Adaptive On-Line Page Importance Computation", WWW 2003
- Nutch 实现：`org.apache.nutch.scoring.opic.OPICScoringFilter`
- 官方文档：Nutch 源码和原始论文

## 公开资料里的实现框架细节

- 核心思想：每个页面持有一定量的"现金"（cash），初始值由入链权重决定。
- 当页面被抓取时，它的现金均匀分配给所有出链页面，自身现金归零。
- 未被抓取的页面持续积累入链分配的现金，积累越多说明越重要。
- frontier 按 cash 值排序，优先抓取积累现金最多的页面。
- 不需要存储完整链接矩阵，只需维护每个 URL 的当前 cash 值。
- 在线算法：每次抓取后立即更新出链 cash，无需全局迭代。
- Apache Nutch 的 `OPICScoringFilter` 把 OPIC 分数接入 CrawlDatum score / inlink update / generate sort boundary；对 WebArchiver 的启发是先定义 compact cash state 和 outlink propagation contract，而不是直接引入 Nutch runtime。

## 与 WebArchiver 的相同点

- 都需要对 URL 进行重要性排序，优先抓取高价值页面。
- 都需要在线更新优先级，而不是离线批量计算。
- 都需要利用链接结构推断页面重要性。

## 与 WebArchiver 的关键差异

- OPIC 是纯排序算法，不处理归档证据、WARC 写入和结构化保存。
- OPIC 不包含 WebArchiver 的 topic scoring、AI 生成脚本和 learning loop。
- WebArchiver 当前优先级基于 topic relevance 和 branch yield；OPIC 基于链接入度权重。

## 对本项目的启发

- OPIC cash 值可以作为 WebArchiver frontier priority 的一个权重分量，与 topic score 和 branch yield 组合。
- 在线 cash 传播机制可以在 `record_attempt()` 时触发，把出链 URL 的 priority 按 OPIC 规则更新。
- 不需要存储完整链接矩阵的特性使 OPIC 适合 WebArchiver 的大规模场景（10^9 URLs）。
- OPIC 提供了 PageRank 语义的近似，而不需要全局迭代，适合增量式 frontier 更新。

## 建议优先借鉴

1. 先用 `GET /api/frontier/opic-cash-capacity-plan` 约束 future OPIC cash state、outlink propagation events 和 priority bucket rows 的容量。
2. 再考虑把 `opic_cash_bucket` 作为 manual strategy descriptor 的 additive priority feature，与 topic score / branch yield 组合。
3. 最后才实现 runtime cash propagation job；它必须不覆盖 topic suppression、host budget、worker lease 和 strategy activation gate。

## 本轮落地

- 新增 `scheduler.url_identity.frontier_opic_cash_capacity_plan()` 和 `GET /api/frontier/opic-cash-capacity-plan`。
- profile 为 `opic-nutch-inspired-frontier-cash-capacity-plan-v1`，`importance_model=online_page_importance_cash_state_without_link_matrix`。
- plan 按 URL count、daily fetch count、average outlinks、cash / propagation row bytes、event retention days、cash priority bucket count 和 shard count 估算 `estimated_daily_propagation_event_count`、`estimated_retained_propagation_event_count`、OPIC cash state rows、outlink cash propagation events、priority bucket rows、总 GiB 和 per-shard update pressure。
- `cash_state_row_shape` 只保留 URL id、OPIC shard、fixed-point cash、cash bucket、last update/distributed fetch id、incoming update count bucket、topic score bucket 和 priority score bucket；`propagation_event_shape` 只保留 source fetch day、target URL id、source URL id hash prefix、cash delta、source outlink count bucket、source topic score bucket 和 source capture status bucket。
- `scheduling_contract` 明确 future importance signal 是 `opic_cash_bucket_as_additive_priority_feature`，且 `topic_score_boundary=opic_cash_never_overrides_topic_suppression_or_host_budget`。
- runtime mapping 当前只指向 `topic_link_edges`、`topic_link_observations`、`frontier_attempts`、`topic_frontier_states` 和 `frontier_ready_queue`；gaps 明确 `opic_cash_not_persisted`、`outlink_cash_delta_not_materialized`、`priority_formula_does_not_include_opic_cash` 和 `no_adaptive_opic_window_runtime`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_opic_scoring_filter`、`not_cash_propagation_job`、`not_priority_mutation`、`not_full_link_matrix_store`、`not_pagerank_batch_job`、`not_frontier_claim`、`not_crawler_execution`、`not_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `outlink_lists_not_returned`。

## 参考资料

- Abiteboul et al., WWW 2003: <https://dl.acm.org/doi/10.1145/775152.775192>
- Nutch OPIC scoring filter API: <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/scoring/opic/OPICScoringFilter.html>
- Apache Nutch OPICScoringFilter: <https://github.com/apache/nutch/blob/master/src/plugin/scoring-opic/>
