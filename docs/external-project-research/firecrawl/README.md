# Firecrawl

## 基本信息

- 类型：成熟商业产品，同时有高星开源仓库
- 主线归属：主线 2 和主线 3
- GitHub：<https://github.com/firecrawl/firecrawl>
- 官方文档：<https://docs.firecrawl.dev/>
- GitHub stars：119,579（截至 2026-05-14）
- 最近活跃：`2026-05-14T07:10:05Z`

## 为什么纳入

- 公开文档足够具体，不只是营销页。
- 它把 AI 向网页抓取产品拆成一套很干净的 API 能力面，这对 WebArchiver 很有参考价值。

## 公开资料里的实现框架细节

- API 面拆得很清楚：
  - `scrape`
  - `crawl`
  - `map`
  - `extract`
  - `interact`
- 这种拆法背后的含义很重要：
  - `map` 负责 URL 发现
  - `crawl` 负责递归遍历
  - `scrape` 负责单页内容抽取
  - `extract` 负责 schema-bound structured output
  - `interact` 负责浏览器动作
- docs 显示 crawl 是异步 job 风格：
  - 创建 crawl
  - 轮询结果
  - webhook / completion 语义
- 文档也给出结构化输出和多格式输出路径。

## 与 WebArchiver 的相同点

- 都不是单页工具，而是从发现到提取的一体化产品方向。
- 都想让浏览器交互、结构化提取、批量 crawl 成为同一体系的一部分。
- 都需要“发现”和“提取”分开。

## 与 WebArchiver 的关键差异

- Firecrawl 更像 API product，不像归档平台。
- 它默认交付 clean content，而不是 artifact evidence + replay。
- WebArchiver 有更强的 site-specific governance 和 capture-centric record 模型。

## 对本项目的启发

- WebArchiver 后续 API 边界可以更明确，不必把一切都塞进 capture/script route：
  - URL map/discovery
  - crawl job
  - single-page scrape
  - structured extract
  - browser interact / session bootstrap
- 这有助于把 route package 和 AI generation 从“全功能脚本”降到“在清晰平台 API 上做特化”。
- schema-bound extraction 的产品化面也值得加强。
- 对 WebArchiver 的 Generated Spec v1 来说，Firecrawl 的 `extract` 边界提醒我们：结构化抽取不应只写 record schema，还应把关键字段的质量规则和 evidence selectors 放进可审查 spec，先让 trial/review 能判断字段证据，再决定是否晋升为站点特化 crawler。

## 建议优先借鉴

1. `map/crawl/scrape/extract/interact` 的产品分层。
2. async job + webhook 模型。
3. structured extraction 单独成能力，而不是嵌在脚本里。

## 参考资料

- <https://github.com/firecrawl/firecrawl>
- <https://docs.firecrawl.dev/features/crawl>
- <https://docs.firecrawl.dev/features/map>
- <https://docs.firecrawl.dev/features/extract>
- <https://docs.firecrawl.dev/features/interact>
