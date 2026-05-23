# Mwmbl

## 基本信息

- 类型：开源、社区维护、轻量级 web 搜索引擎（crawler + index + ranker + query API + browser extension）
- 主线归属：主线 2（自建搜索引擎式 crawler + ranker + 用户主题驱动 frontier），兼顾主线 3（不依赖商用 LLM 的轻量抽取）
- GitHub：<https://github.com/mwmbl/mwmbl>
- 官网：<https://mwmbl.org>
- 许可：AGPL-3.0

## 为什么纳入

WebArchiver 的主线 2 期望"类似百度/谷歌的搜索引擎的自动迭代爬取调度"，但目标不是复现 Google 的 1000-亿-URL 索引，而是构造一个 *用户主题驱动的、可审计的、轻量* 搜索引擎。Mwmbl 正好是这条路线上的一个公开实现：~500-1000 万 URL 的社区策展索引、一个 Python 后端、一个 Hacker News 风格的 user-curated UI，没有用 LLM。它给出的不是技术细节而是"在不依赖商用 LLM、不依赖 100M+ 美元基础设施的前提下，一个用户主题驱动的轻量 search engine 应该长什么样"的工程参照。

## 公开资料里的实现框架细节

- **Crawler**：浏览器扩展把用户访问的页面 anonymous 上报到 Mwmbl 后端，所以 *crawl frontier 由用户兴趣推动*，不是平台 push。
- **Index**：一个紧凑的 tiny-pages 倒排索引（公开仓库中可见 SQLite + 自定义 binary index），每个 page 只保留 title、url、extract（摘要）和少量元数据。文档明确目标是 *能在 1 台普通服务器上 host*。
- **Ranker**：基于规则 + user-curated 编辑（任何用户可以通过 UI 提升或降低结果），不是 ML 排序模型。
- **Curation**：用户可以在 search 结果页上 *编辑* title 或摘要，编辑被后端归并；这等价于 user-driven topic review。
- **Query API**：一个简单的 `/search?q=...` JSON 端点，可被浏览器扩展、CLI、第三方前端消费。
- **架构原则**：每一层都是 *可独立运行* 的（crawler、index、ranker、query 不一定要在同一台机器）。
- **资源占用**：公开说明 single-server deployment 主要瓶颈是 disk space（索引 ~50 GB 级别）。

## 与 WebArchiver 的相同点

- 都把 frontier 来源去中心化：用户兴趣 / 主题 review 推动 crawl，而不是无差别遍历。
- 都重视 *可审计 ranker*：Mwmbl 用 user curation，WebArchiver 用 topic review + scorer activation registry。
- 都需要把"页面 raw HTML"和"索引存储"分层，索引只存 compact text + metadata。
- 都强调 single-server / 中小部署可行，而不是 100 节点起步。
- 都倾向不引入 commercial LLM 作为 hard dependency。

## 与 WebArchiver 的关键差异

- Mwmbl 没有归档证据层（无 WARC、无 replay、无 capture_manifest）；WebArchiver 的 Pillar 1 是其核心。
- Mwmbl 没有 AI 站点特化脚本（Pillar 3 缺失）；它只有 *通用 page snippet*。
- Mwmbl frontier 是 user-browser-extension push 模型，没有"主题 frontier state + recrawl interval"概念。
- Mwmbl ranker 是规则 + 编辑，不是 logged-bandit；本项目 12.95am 的 bandit plan 比 Mwmbl 更复杂。
- Mwmbl 不支持十亿级 URL（公开规模是 10^7 级）。

## 对本项目的启发

1. **User curation 通道**：Mwmbl 让任何用户编辑结果。WebArchiver 已经有 topic review，但可以学习 Mwmbl 把"用户对 saved_record 的编辑"做成一个直接的 first-class signal，回灌到 scorer training + frontier 优先级。
2. **Compact index design**：Mwmbl 的 tiny-pages 索引设计可以参考——只存 title / URL / extract，metadata 与正文分开。这与本项目 12.95ag saved_information_yield_plan 的 typed-field 思路一致，但 Mwmbl 表明它在 *搜索路径* 上也成立：search index 不需要正文，只需 compact preview。
3. **不引入大模型作为硬依赖**：Mwmbl 完全用规则 + curation。本项目目前主线 3 强依赖 LLM；这给 fallback 路线（规则/wrapper induction，参考 `autoscraper/`、`portia-slybot/`）一个工程参照。
4. **Frontier 来源去中心化**：Mwmbl 用 browser extension。WebArchiver 可以提供等价的 *user-submitted-URL* + *topic-review-approved-URL* 通道作为 frontier 来源，与现有 sitemap / link discovery 并行。
5. **可独立部署的子系统边界**：Mwmbl 的 crawler / index / ranker / query 都可独立运行；本项目已经按 capture / frontier / generated 切分服务，可以借鉴这种 *single-server-baseline* 部署目标，避免一开始就要求多节点。

## 与已有目录的关系

- 与 `yacy/`（已收录，分布式 search engine + ranker）互补：YaCy 是 P2P 分布式版本；Mwmbl 是 single-server community-curated 版本。
- 与 `hyphe/`（已收录，human-in-the-loop web corpus）互补：Hyphe 是研究侧 corpus 构造；Mwmbl 是消费侧搜索引擎。
- 与 `label-studio/`（已收录）协作：label-studio 是 task export；Mwmbl 的 curation UI 是它的运行时对照面。
- 与本项目 12.95aj `topic_velocity_recrawl_plan` 互补：Mwmbl 的 user push 提供 *crawl 触发* 来源，topic velocity plan 提供 *recrawl 周期* 控制。

## 不在本研究条目范围

- 不在本轮引入 browser extension。
- 不在本轮把 user curation 通道接到 saved_record。
- 不在本轮把 Mwmbl 的索引格式纳入本项目。所有上述都先做研究记录。

## 参考资料

- <https://github.com/mwmbl/mwmbl>
- <https://mwmbl.org>
- <https://github.com/mwmbl/mwmbl/wiki>
- <https://github.com/mwmbl/mwmbl-extension>
