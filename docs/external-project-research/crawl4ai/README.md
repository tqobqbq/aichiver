# Crawl4AI

## 基本信息

- 类型：开源 LLM-friendly crawler / scraper
- 主线归属：主线 2 和主线 3
- GitHub：<https://github.com/unclecode/crawl4ai>
- 官方文档：<https://docs.crawl4ai.com/>
- GitHub stars：65,502（截至 2026-05-14）
- 最近活跃：`2026-05-13T08:40:39Z`

## 公开资料里的实现框架细节

- 核心定位很直接：把网页变成 LLM-ready Markdown 和 structured output。
- 公开能力拆分已经很成熟：
  - Markdown generation
  - structured data extraction
  - browser/session management
  - deep crawling
  - hooks
  - caching
- 深爬能力不是一句话，而是公开成多个策略：
  - BFS
  - DFS
  - best-first
  - scorers / filters
  - prefetch mode
  - crash recovery
  - `resume_state`
- 提取路径也拆得清楚：
  - no-LLM schema-based extraction
  - LLM-driven extraction
  - chunking strategies
  - CSS/XPath/schema definitions
- 会话层也相对成熟：
  - persistent profiles
  - session reuse
  - cookies / proxies / browser state

## 与 WebArchiver 的相同点

- 都想把 crawl、提取、结构化输出和浏览器会话串起来。
- 都要处理“抓什么页面”和“从页面提什么信息”这两个不同问题。
- 都意识到并不是所有站点都要上 LLM。

## 与 WebArchiver 的关键差异

- Crawl4AI 的产品重心是“给 AI 准备干净内容”，不是“归档证据 + replay + 治理式上线”。
- 它没有 WebArchiver 的 generated script trial、route package activation、render surface。
- WebArchiver 当前更强调审计和上线边界，Crawl4AI 更强调直接可用性。

## 对本项目的启发

- 应该继续把三层拆得更清楚：
  - traversal strategy
  - extraction strategy
  - browser/session strategy
- 对重复结构站点，优先走 schema-based / deterministic extraction，再必要时上 LLM。
- WebArchiver 的 Generated Spec v1 应把 schema-based extraction 进一步落成字段级质量契约：每个关键字段不仅有 field type / required，还应能声明 `field_quality_expectations` 和 `evidence_selectors`，让 reviewer 看到字段值应从哪些 DOM/content 证据来。
- `resume_state` 和 crash recovery 很值得借；topic frontier 一旦长跑就需要这个。
- best-first + scorer/filter 的公开模型很贴合你说的“链接优先级 + 主题命中学习”。

## 建议优先借鉴

1. 深爬策略对象化。
2. no-LLM 与 LLM 提取双栈。
3. 会话、代理、profile 的正式生命周期。
4. crash recovery / resume state。

## 参考资料

- <https://github.com/unclecode/crawl4ai>
- <https://docs.crawl4ai.com/core/deep-crawling/>
- <https://docs.crawl4ai.com/advanced/session-management/>
- <https://docs.crawl4ai.com/extraction/no-llm-strategies/>
- <https://docs.crawl4ai.com/extraction/llm-strategies/>
