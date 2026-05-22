# Apache Spark GraphX

调研日期：2026-05-21

官方资料：

- https://spark.apache.org/docs/latest/graphx-programming-guide.html

## 与 WebArchiver 的关系

GraphX 是 Spark 的图计算组件。官方文档把它描述为面向 graph-parallel computation 的 property graph：顶点和边都有属性，图可分布式、容错地表示，并提供 degree、PageRank、connected components、triangle counting、Pregel API 等图算法。

WebArchiver 已经开始记录 `topic_link_edges` / webgraph / arc stream，但当前重点仍偏“如何存边”。GraphX 直接补齐下一层问题：十亿级 URL 和千亿次抓取后，如何从 link graph 中提取低成本、可复用的调度特征。

## 可直接借鉴的设计

- 顶点：URL id、apex host id、path signature id、topic cluster id。
- 边：discovered link、source DOM region、anchor/context score、capture time bucket、topic scorer version。
- PageRank / personalized PageRank：产生 host authority、topic-neighborhood authority、branch expansion priority。
- connected components / strongly connected components：识别 crawl trap、mirror farm、calendar/param loop、站内重复社区。
- degree / neighborhood aggregation：产生 hub / authority / outlink fanout / inlink support 等轻量特征。
- immutable graph snapshots：从热 frontier 解耦，不在实时 claim 路径上跑图算法。

## 对本项目的具体启发

短期不要引入 Spark runtime。更稳的边界是：

- 保持 `topic_link_edges` 作为 compact source -> target URL-ID 事实流。
- 增加 graph-feature export / capacity plan，用 bounded sample 和 cold export 估算图计算输入规模。
- 将离线图特征写回 compact feature table 或 scorer version metadata，而不是把整张图塞回 frontier hot row。
- 在 frontier ranking 中只消费小型特征：host authority bucket、trap component hint、branch community yield、inlink support count。

## 本轮落地

`build_topic_graph_feature_snapshot()` 先提供 GraphX-inspired bounded feature preview：

- profile: `graphx-inspired-topic-link-graph-feature-snapshot-v1`
- 输入：`topic_link_edges` 的 compact source/target URL-ID arcs
- 输出：edge/vertex count、observation total、target fan-in、source fan-out 和 feature output schema
- 不返回 raw URL，不执行 PageRank / connected components，不进入 live frontier ranking

后续补充的 frontier audit slice 只在 `frontier_state.metadata_json.topic_feature_log` 已存在 `graph_priority_adjustment` 时，把它转成 `graph_feature_audit_summary`。这保持了 GraphX-inspired 的离线/在线边界：图计算仍在离线或预计算层完成，frontier audit 只解释已经进入 scorer evidence 的 compact feature。

## 后续改进

- 为 `src/webarchiver/graph/` 增加真正的 graph analytics plan：partition key、cold export path、PageRank / connected components output schema。
- 在 topic learning run 中记录使用了哪一版 graph feature snapshot。
- 在 frontier strategy scorecard 中单独显示 graph-feature coverage，避免低覆盖图特征自动影响所有 URL。
