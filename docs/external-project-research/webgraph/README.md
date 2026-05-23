# WebGraph

## 基本信息

- 类型：compressed web graph framework
- 主线归属：主线 2
- 项目页：<https://webgraph.di.unimi.it/>
- Rust 实现文档：<https://docs.rs/webgraph/latest/webgraph/>

## 为什么纳入

WebArchiver 的目标数量级是十亿级 URL 和千亿次抓取。当前 frontier 已经把 URL identity、topic frontier state、attempt、lease、host budget 和 decision audit 拆开，也开始把 canonical duplicate identity 压缩成 SHA-256 digest。WebGraph 提供的是下一层参考：当系统需要持久分析“页面到页面”的 hyperlink graph 时，不能把完整 URL 字符串和完整邻接表作为主路径。

WebGraph 的核心价值是把 web graph 压缩成可以顺序访问或随机访问 successor list 的格式，并用 integer node id / 整数 node id 作为 graph identity。这和 WebArchiver 当前 `urls.id` / `duplicate_cluster_key` / `topic_link_edges` 的方向一致：运行时和审计可以保留可读 URL，但大规模 graph / frontier lookup 应尽量使用紧凑 id 或 digest。

## 公开资料里的实现框架细节

- WebGraph 面向 web graph compression，用 gap compression、differential compression、intervalization 和 ζ codes 等技术压缩 web graph。
- 它支持 lazy access，不需要先完整解压图再访问。
- Rust 实现的 BVGraph 以 `BASENAME.graph`、`BASENAME.properties`、`BASENAME.offsets` 和可选 `BASENAME.ef` 组织压缩图；`offsets` / Elias-Fano representation 用于 successor list random access。
- CLI 可以从 tab-separated arcs 构建 BV graph；大规模标签到整数 node id 的 mapping 可能不适合放在内存里。

## 与 WebArchiver 的相同点

- 都需要处理 web-scale URL / link 数据，且数据结构必须紧凑。
- 都应把可读 URL 与内部 graph identity 分离。
- 都需要支持顺序扫描和局部随机访问，而不是把完整图一次性载入内存。

## 与 WebArchiver 的关键差异

- WebGraph 是 graph compression / graph analysis 基础设施，不负责抓取、robots、host budget、topic relevance、AI 生成脚本或归档证据。
- WebArchiver 现在还没有独立 hyperlink graph store；发现链接主要作为 frontier candidate、topic observation、compact topic link edge aggregate 和 search / capture evidence 存在。
- WebGraph 的 node id mapping 是图构建问题；WebArchiver 需要把它和 `urls.id`、canonical duplicate identity、topic frontier state、capture lineage 对齐。

## 对本项目的启发

- 继续避免把完整 canonical URL 字符串作为大规模去重、graph lookup 或 queue lookup 的主路径；`TopicFrontierState.duplicate_cluster_key` 使用 SHA-256 digest 是正确方向，但仍不是完整 link graph。
- 本轮已新增 `topic_link_edges`，在 source / target URL id 都已知时维护 `source_url_id -> target_url_id` 聚合，记录 observation count、first/last observed、last/max topic score 和 last scorer version；原始 `topic_link_observations` 继续保存 anchor/context 审计 evidence。
- 本轮新增 `webarchiver.graph.topic_link_edges.build_topic_link_arc_stream()`，把现有 aggregate 导出为 `webgraph-inspired-topic-link-arc-stream-v1` bounded compact arc stream；arc 只包含 URL integer ids、observation count、topic score 摘要和 scorer version，不包含可读 URL、anchor、surrounding text 或完整 observation JSON。
- arc stream helper 是现有 `topic_link_edges` aggregate 上的 export primitive，`GET /api/topic-review/topic-link-arc-stream` 把它暴露给 operator / offline analytics；它按 `(source_url_id, target_url_id)` keyset cursor 翻页，默认上限 1000、硬上限 10000，API cursor 必须同时提供 `after_source_url_id` 和 `after_target_url_id`；它不是新的 compressed graph store、random-access offset index 或 live frontier queue。
- 本轮追加 `webarchiver.graph.topic_link_edges.build_topic_graph_host_domain_feature_profile()` 和 `GET /api/topic-review/topic-graph-host-domain-feature-profile`，返回 `commoncrawl-inspired-topic-link-host-domain-feature-profile-v1`；它从 bounded arc stream 对应的 URL-ID edge sample 聚合 host/domain hash prefix 的 in/out degree、observation count 和 max topic score preview，不返回 raw URL、raw host、raw domain、anchor 或 surrounding text。该 profile 只是 host/domain graph feature readiness，不是新的 compressed graph store、PageRank、harmonic centrality、connected components、live frontier ranking 或 strategy activation。
- 后续若新增 hyperlink graph layer，应优先把该 arc stream/shard 接到离线图构建或 analytics，而不是在 JSON audit 或 metadata 字段里累积完整外链列表。
- graph layer 应区分实时 frontier candidate state 和离线/近线 graph analytics；WebGraph 的顺序访问、offset index 和 lazy access 提醒本项目不要把 PageRank / hub discovery 直接塞进同步 `run_next()`。
- sitemap / worker ingest 阶段应尽早写入 compact duplicate identity，避免等 runtime projection 才第一次生成去重键。本轮已把 canonical frontier identity 抽到 `scheduler.url_identity`，让 sitemap-created frontier state 能直接写入 `duplicate_cluster_key`，projection 继续作为旧数据 backfill。

## 建议优先借鉴

1. URL / graph node identity 与可读 URL 分离。
2. 大规模 link graph 用整数 id / arc stream / shard，而不是 JSON 外链数组。
3. 支持顺序扫描优先，再按需要补 offset / random-access index。
4. 将 graph analytics 与 live frontier ordering 解耦，通过版本化特征或学习事件进入调度。

## 参考资料

- <https://webgraph.di.unimi.it/>
- <https://docs.rs/webgraph/latest/webgraph/>
- <https://docs.rs/webgraph/latest/webgraph/graphs/bvgraph/index.html>
