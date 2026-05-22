# ACHE

## 基本信息

- 类型：开源 focused web crawler / domain-specific search crawler
- 主线归属：主线 2，兼顾主线 1 的 WARC 输出和主线 3 的分类反馈
- GitHub：<https://github.com/VIDA-NYU/ache>
- 官方文档：<https://ache.readthedocs.io/en/latest/>
- GitHub stars：483（截至 2026-05-17，通过 GitHub API 查询）
- 最近活跃：`2025-08-31T20:48:42Z` pushed_at（截至 2026-05-17，通过 GitHub API 查询）

## 公开资料里的实现框架细节

- ACHE 的定位是 focused crawler：从种子 URL 出发，优先寻找属于某个主题或领域的页面，而不是泛化抓全网。
- focused crawl 需要三类输入：正负样本训练出的分类模型、种子 URL、抓取配置。
- target page classifier 用来判断已抓页面是否 relevant；实现可以是 title/url/body/多字段 regex，也可以是基于 SMILE 的机器学习文本分类器。
- link classifier 决定未抓链接的优先级；公开文档明确说每个 discovered link 会得到 double score，正分链接按分数比例获得更高抓取优先级。
- hard-focus / soft-focus 是重要策略边界：
  - hard-focus 会丢弃 irrelevant 页面上的外链，用已抓页面分类结果剪枝。
  - soft-focus 不直接丢弃 irrelevant 页面外链，而依赖 link classifier 给候选链接排序。
- focused crawl 配置暴露了 `link_storage.online_learning.enabled` 和 `link_storage.online_learning.type`，说明 link classifier 可以在运行中重新学习。
- 抓取配置包含 `link_storage.max_pages_per_domain` 和 `link_storage.scheduler.host_min_access_interval`，分别处理 crawler trap / per-domain 上限和同 host 访问间隔。
- 数据输出支持 filesystem、rolling files、WARC、Elasticsearch、Kafka；Elasticsearch 字段里包含 `isRelevant` 和 `relevance`，WARC 也会写入 `ACHE-IsRelevant` / `ACHE-Relevance` 这类扩展元数据。

## 与 WebArchiver 的相同点

- 都不是只按 FIFO 抓链接，而是需要判断 URL / 页面是否命中主题。
- 都需要把“已抓页面的相关性”反馈回后续 frontier 排序。
- 都需要 host 限速、domain 上限、crawler trap 防护和长期 URL 状态。
- 都面对“保存所有原始网页”与“只保存有价值信息/证据”的取舍。

## 与 WebArchiver 的关键差异

- ACHE 的核心是 focused crawling；WebArchiver 同时要做 capture manifest、replay/export、AI 生成脚本、route package 和 DDL 治理。
- ACHE 的分类模型主要以 page/link relevance 为中心；WebArchiver 还要把 AI 脚本的保存决策、结构化表、trial acceptance 和 operator review 纳入治理。
- ACHE 的 WARC / Elasticsearch / Kafka 是输出格式；WebArchiver 需要把这些输出与 `capture_id`、artifact lineage、search document 和 frontier learning event 连接起来。

## 对本项目的启发

- 主线 2 不应只把 topic score 当成静态 URL 属性；它应拆成 page relevance、link prediction score、branch yield 和 uncertainty 四类证据。
- hard-focus / soft-focus 可以转化成 WebArchiver 的 frontier strategy descriptor：是否允许从低相关页面继续探索，应是可审计策略，而不是写死在 runner 里。
- 正负样本和人工 topic review 不应只改当前 URL；它们应形成可版本化训练集，用来生成新的 `TopicScorerVersion` 或 frontier strategy candidate。
- link classifier 的输入不应只看 URL 和 anchor；DOM context 也应成为 evidence。WebArchiver 已把 `nav`、`aside`、`sidebar`、`related`、`comment` 这类区域映射为 `boilerplate_region_penalty`，降低模板/推荐/评论区链接的 topic hit prediction。
- `BranchYieldMetric` 是对 ACHE link classifier 思路的本地化落点：不是只看当前页面是否 relevant，而是看某个 path/host branch 后续是否持续产出 relevant captures；当前 frontier ranking 已消费 host 与 path-signature branch yield，host pacing 仍只使用 host 级 yield。
- 保存层可以借鉴 ACHE 的 relevance metadata：WARC/export/search document 都应携带相关性判断和分类版本，便于后续 replay、审计和重新训练。

## 建议优先借鉴

1. 把 hard-focus / soft-focus 做成 frontier strategy descriptor 的显式字段，先用于审计和 projection explain，再影响调度。
2. 把 topic review 的正负反馈连接到 scorer candidate creation，而不是停留在单次 URL 标注。
3. 在 capture/export/search metadata 中记录 `topic_relevance_score`、`topic_scorer_version_id` 和判断来源。
4. 继续把 anchor、surrounding text、target URL token、DOM context 和 branch yield 作为 link prediction 的轻量代理；后续再引入更完整的 link classifier。

## 参考资料

- <https://github.com/VIDA-NYU/ache>
- <https://ache.readthedocs.io/en/latest/>
- <https://ache.readthedocs.io/en/latest/tutorial-focused-crawl.html>
- <https://ache.readthedocs.io/en/latest/page-classifiers.html>
- <https://ache.readthedocs.io/en/latest/crawling-strategies.html>
- <https://ache.readthedocs.io/en/latest/data-formats.html>
