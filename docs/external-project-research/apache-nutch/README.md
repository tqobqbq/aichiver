# Apache Nutch

## 基本信息

- 类型：开源可扩展搜索引擎爬虫
- 主线归属：主线 2
- GitHub：<https://github.com/apache/nutch>
- 官方站点：<https://nutch.apache.org/>
- GitHub stars：约 3.1k 量级，仓库活跃（本次调研时 GitHub API 直取异常，以下架构信息以官方文档为主）

## 公开资料里的实现框架细节

- Nutch 是典型的“搜索引擎 crawl lifecycle”体系。
- 关键对象和阶段都公开得很清楚：
  - Injector：把 seed 注入 CrawlDb
  - CrawlDb：持久化 URL 状态
  - Generate / Fetch / Parse / Update：分阶段处理
  - Segments：每轮 crawl 的批次产物
  - DeduplicationJob：去重
  - IndexingJob：索引输出
- 它的思想不是一张简单 frontier 表，而是：
  - URL 持久状态
  - 批次处理阶段
  - 去重与签名
  - index/export 阶段
- plugin model 很重：
  - parsing
  - scoring
  - protocol
  - url filtering
  - indexing

## 与 WebArchiver 的相同点

- 都不是单次 scrape，而是迭代型 crawl system。
- 都需要发现、调度、抓取、解析、更新状态、再索引。
- 都适合把“URL 状态”提升为一等公民。

## 与 WebArchiver 的关键差异

- Nutch 主要面向搜索索引，不面向高保真归档回放。
- Nutch 偏 batch/segment 文化，WebArchiver 当前更偏在线控制面 + API + route package。
- Nutch 没有 WebArchiver 的 AI specialization 和 capture-centric render surface。

## 对本项目的启发

- `urls` 表不应该只装“当前能不能抓”这点轻状态，后续应该像 CrawlDb 一样承载更完整的 URL lifecycle。
- 可以引入类似 segment 的概念，即便不是完全 batch，也可以有“调度批次 / run cohort / crawl job snapshot”。
- 去重、签名、变更判断应该成为正式模块，不只是 incidental logic。
- scoring/filtering/indexing 最终要插件化，而不是全部写死在 baseline scripts 或应用层。

## 建议优先借鉴

1. URL 持久状态模型。
2. generate/fetch/parse/update 的阶段化。
3. content signature / dedup / recrawl 判断。
4. scoring/filter/indexing 的插件边界。

## 参考资料

- <https://github.com/apache/nutch>
- <https://nutch.apache.org/>
- <https://cwiki.apache.org/confluence/display/NUTCH/NutchTutorial>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/Injector.html>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/CrawlDb.html>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/DeduplicationJob.html>

