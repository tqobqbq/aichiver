# Common Crawl Web Graphs

调研日期：2026-05-21

官方资料：

- https://commoncrawl.org/web-graphs
- https://index.commoncrawl.org/web-graphs-index.html
- https://commoncrawl.github.io/cc-webgraph-statistics/

## 与 WebArchiver 的关系

Common Crawl 除了 WARC/WAT/WET，也定期发布 host-level 和 domain-level web graph。官方 web graphs 页面说明这些图用于可视化 crawl data，host 使用 reverse domain notation，并包含各种链接类型；statistics 页面展示了 web graph release 的结构和连接性统计，并将 host-level 数据聚合到 pay-level domain。

这对 WebArchiver 的第二条主线很直接：十亿级 URL / 千亿次抓取下，link graph 不应只作为“发现过哪些 URL”的日志，而应变成可离线计算、可版本化、可审计的调度特征来源。

## 可直接借鉴的设计

- 把 URL-level edge stream 与 host/domain-level aggregate graph 分开。
- 保留 source -> target integer ids，避免在 graph snapshot / feature export 中复制 raw URL。
- 先做 bounded graph-feature snapshot：in-degree、out-degree、observation count、max topic score。
- 后续再做离线 PageRank / harmonic centrality / component detection，不进入 live `run_next()` 热路径。
- graph feature 要有版本号和覆盖率，frontier ranking 只能消费 compact feature，不做 raw graph traversal。

## 本轮落地

`src/webarchiver/graph/topic_link_edges.py` 新增：

- `build_topic_graph_feature_snapshot()`
- profile: `graphx-inspired-topic-link-graph-feature-snapshot-v1`
- API: `GET /api/topic-review/topic-graph-feature-snapshot`

该 helper 对 `topic_link_edges` 做 bounded `limit + 1` 读取，返回：

- edge / vertex / source / target count
- observation total 和 max topic score
- bounded `target_fan_in`
- bounded `source_fan_out`
- feature output schema

limitations 明确当前不是 Spark/GraphX runtime、不是 PageRank、不是 connected components、不是 live frontier ranking，并且不返回 raw URL。

随后 `score_topic_link_with_parameters(..., graph_features=...)` 增加 precomputed graph feature input：

- 默认 `graph_inlink_bonus_cap=0`，所以现有 live scorer 不受影响。
- 只有策略显式设置 cap 且调用方传入 compact graph features 时，才会产生 `graph_inlink_bonus`。
- `feature_log.graph_priority_adjustment` 只记录 graph feature version、target URL id、in-degree、observation count、max topic score、bonus 和 cap。
- 不读取 graph table，不做 raw graph traversal，不返回 raw URL。

## 后续改进

- 将 host/domain-level aggregate graph feature profile 晋升为持久 versioned snapshot table。
- 将 graph feature version 接入 topic learning run 和 frontier strategy scorecard。
- 给 frontier decision audit 接入 `graph_feature_version` / `graph_priority_adjustment` evidence，前提是 ready queue / scorer 调用方已经能提供 versioned compact graph features。

## 2026-05-21 追加落地：frontier graph feature audit summary

`FrontierRunner._serialize_decision_item()` 现在会在 `frontier_state.metadata_json.topic_feature_log` 已包含 graph priority adjustment 时，输出 `graph_feature_audit_summary`：

- profile: `graphx-inspired-frontier-graph-feature-audit-summary-v1`
- 来源：已有 precomputed graph feature evidence，不读取 `topic_link_edges`
- 字段：graph feature version、target URL id、in-degree、observation count、max topic score、bonus、cap、matched graph signal
- raw URL 即使存在于内部 scorer evidence，也不会返回
- limitations 明确 `precomputed_feature_only`、`no_live_graph_traversal`、`raw_url_not_returned`

## 2026-05-23 追加落地：host/domain aggregate graph feature profile

新增 `build_topic_graph_host_domain_feature_profile()` 和 HTTP `GET /api/topic-review/topic-graph-host-domain-feature-profile`：

- profile: `commoncrawl-inspired-topic-link-host-domain-feature-profile-v1`
- 来源：bounded `topic_link_edges` URL-ID arcs 加当前 `urls` / `full_domains` / `apex_domains` metadata
- 输出 host/domain vertex count、usable/missing edge count、observation total、max topic score、host/domain target fan-in 和 source fan-out preview
- preview row 只返回 `host_hash_prefix` 或 `domain_hash_prefix`、in/out degree、observation count 和 max topic score
- 不返回 raw URL、raw host、raw domain、anchor 或 surrounding text
- `frontier_learning_contract.hot_path_graph_traversal=false`，后续 ranking 只能消费 precomputed compact host/domain graph features
- limitations 明确 `bounded_snapshot_only`、`not_persisted_host_domain_graph_table`、`not_pagerank`、`not_harmonic_centrality`、`not_connected_components`、`not_live_frontier_ranking` 和 `not_strategy_activation`

这一步仍不是 Common Crawl 式完整 host/domain graph release，也不是 PageRank / harmonic centrality batch job；它只是把 URL-level edge aggregate 向可版本化的 host/domain graph feature export 推进一步。
