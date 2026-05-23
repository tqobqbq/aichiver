# Marginalia Search

## 基本信息

- 类型：单人维护的小开源 web 搜索引擎，强调"非商业、非工业、small-web、quality-first"
- 主线归属：主线 2（自建搜索引擎式 crawler + ranker），兼顾 Pillar 1 边界（小规模归档式 crawler）
- GitHub：<https://github.com/MarginaliaSearch/MarginaliaSearch>
- 官网：<https://search.marginalia.nu>
- 公开演讲 / blog："Marginalia Search: an exploration of the small web"
- 许可：AGPL-3.0

## 为什么纳入

WebArchiver 主线 2 在外部研究里已经有大公司 / 学术系统（Common Crawl、Heritrix、Apache Nutch、Bubing、IRLbot、Mercator 等），但 *单人/小团队场景下、不靠 LLM、不靠搜索广告变现、强调长尾质量* 的现代搜索引擎工程案例较少。Marginalia Search 是这条路线上罕见的 *production-running* 实例：单人在自家服务器上跑、~5 亿页面索引、Java + 自写存储引擎、明确把 PageRank / domain authority 的工业化权重 *反过来* 用（降低 SEO 化页面排名、提升小站排名）。它对本项目的启发是 *如何在不强依赖 Big Tech 信号的前提下定义 ranker*。

## 公开资料里的实现框架细节

- **规模**：~500M URL 索引，部署在 home server（Ryzen + ~64 GB RAM + SSDs，公开说明）。
- **Crawler**：Java 自写，HTTP 直拉 + 简单 JS 检测；不做 headless browser。crawl frontier 中加入 *random seeded* + *user-suggested seeds*。
- **Index**：自写 indexer + 自写 binary format（公开仓库中可见 `index-construction`、`index-service` 子模块）；不依赖 Lucene/Solr/Elastic。
- **Ranker**：手写多信号（topic, language, domain quality, JS-heaviness penalty, ad-density penalty）；明确把 SEO 优化页面排名 *降低*。
- **Quality gates**：在 indexer 层就过滤 *too many JS / too many ads / login walls / referral spam*。
- **Domain authority**：与 Google PageRank 反向 — Marginalia 优先 small domain、长尾 personal site、wiki 风格内容。
- **Browser-facing UI**：极简、明确指出"这不是为商业搜索优化"。
- **Reproducibility**：作者公开博客记录了几乎所有架构决策；index format 变更、crawler 限速调整都有公开 changelog。

## 与 WebArchiver 的相同点

- 都明确：不复现工业级 search index，而是构建 *用户主题驱动的 quality-first* 搜索引擎。
- 都希望 frontier 不被 SEO 优化牵着走（本项目主线 2 的 trap suppression 同样如此）。
- 都需要 *可审计 ranker*：Marginalia 公开了 ranker 的全部信号定义；本项目用 topic review + scorer activation registry 达到同样目标。
- 都强调 *可在中小硬件上部署*。
- 都倾向于 hand-rolled crawler/index，避免大型框架带来的不可审计性。

## 与 WebArchiver 的关键差异

- Marginalia 完全没有归档证据层；本项目主线 1 必须存 WARC / capture manifest。
- Marginalia 完全没有 AI 站点特化脚本；本项目主线 3 是其核心。
- Marginalia 用 Java + 自写存储；本项目用 Python + Postgres，技术栈差异大。
- Marginalia 在 frontier 中没有"主题命中 score"概念；本项目 12.79z 的 global topic claim order 比 Marginalia 复杂。
- Marginalia 不支持十亿级 URL（公开规模 5 ×10^8 级）。

## 对本项目的启发

1. **Reverse-engineered ranker 信号**：Marginalia 公开了 *JS-heaviness penalty*、*ad-density penalty*、*referral spam penalty* 这些"反 SEO"信号。本项目主线 2 在 frontier ranking feedback (12.95ab) 之上可以借鉴这些 *negative quality signals*，作为 topic_score 之外的另一层。当前 topic scoring 是 *positive*（命中主题），缺乏 *negative*（低质惩罚）。
2. **Single-operator deploy 可行性**：Marginalia 表明一台 home server 能 host 5×10^8 URL 索引；本项目 10^9 URL 至少应保留 *single-machine baseline* 选项，避免一开始就要求 K8s 多节点。
3. **Hand-rolled binary index 选项**：Marginalia 不用 Lucene/Solr/Elastic，自写 binary index format。本项目当前用 Postgres 全文 + planned search index。Marginalia 给出"在中小规模下，自写 binary index 比通用搜索引擎更紧凑"的工程证据，可作为 Pillar 2 search index 的 cold-tier 选项参照（不是替换 Postgres 索引）。
4. **Domain authority 反向化**：Marginalia 主动降低 high-PageRank domain 的排名。本项目 frontier 已经有 host quality / branch yield 信号；可以借鉴 Marginalia *主动惩罚* high-traffic + high-SEO 域的策略，与 topic_score 正交叠加。
5. **可审计 changelog**：Marginalia 把 index format 变更全部 changelog 化。本项目主线 1 capture_manifest 的 versioning 已经类似；主线 2 frontier ranking feedback 应该补 *公开 changelog* 渠道，让 operator 看到信号权重历史。
6. **小站优先 vs 主题命中**：Marginalia 优先小站；本项目主线 2 优先主题命中。两者目标不同但 *都是 anti-SEO*；可以把"小站偏好"做成 *optional* exploration arm，与 12.95am bandit plan 的 strategy descriptor 体系对齐。

## 与已有目录的关系

- 与 `yacy/`、`mwmbl/`（新增）一起构成"非工业 / 用户主题驱动 / 单 / 中小团队" 开源搜索引擎对照组。
- 与 `ache/`（focused crawler）互补：ACHE 提供 topic relevance 信号；Marginalia 提供 anti-SEO 质量信号。
- 与 12.95am `frontier_exploration_bandit_plan` 互补：Marginalia 的 reverse-domain-authority 是 *additional arm* 候选。
- 与 12.95aj `topic_velocity_recrawl_plan` 互补：Marginalia 的 *small-domain priority* 可以作为 *band 选择的 prior*。

## 不在本研究条目范围

- 不在本轮引入 Java、不在本轮自写 binary index。
- 不在本轮把 Marginalia 的 reverse-PageRank 算法照抄。
- 不在本轮把 small-web 偏好硬编码到 ranker；所有上述都先做研究记录。

## 参考资料

- <https://github.com/MarginaliaSearch/MarginaliaSearch>
- <https://search.marginalia.nu>
- <https://search.marginalia.nu/help/about>
- <https://www.marginalia.nu/log/>（作者技术 blog）
- <https://www.marginalia.nu/log/19-website-discoverability/>
