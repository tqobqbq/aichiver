# ScrapeGraphAI

## 基本信息

- 类型：开源 LLM-driven scraping pipeline library
- 主线归属：主线 3
- GitHub：<https://github.com/ScrapeGraphAI/Scrapegraph-ai>
- 官方文档：<https://docs.scrapegraphai.com/>
- GitHub stars：25,257（截至 2026-05-14）
- 最近活跃：`2026-05-13T12:17:49Z`

## 公开资料里的实现框架细节

- 它把抓取逻辑组织成不同“Graph / Pipeline”：
  - `SmartScraperGraph`
  - `SearchGraph`
  - `SmartScraperMultiGraph`
  - `ScriptCreatorGraph`
  - `ScriptCreatorMultiGraph`
- 这意味着它不是只做单次 prompt 提取，而是把多阶段流程显式对象化。
- 支持单页、多页、搜索结果、多源并行。
- 已经明确暴露“生成 Python script”这一类能力。

## 与 WebArchiver 的相同点

- 都在探索 AI 生成脚本/提取逻辑。
- 都希望从 prompt 直接得到结构化结果。
- 都不仅处理单页，也处理多页/多源场景。

## 与 WebArchiver 的关键差异

- ScrapeGraphAI 的重点是快速构建 LLM scraping pipeline，不是归档、回放、治理。
- 它的脚本生成更偏“快速工作”，WebArchiver 需要“可审核、可晋升、可回滚”。
- WebArchiver 的 artifact/store/render 目标要重得多。

## 对本项目的启发

- “graph/pipeline object” 这一层很有价值。
- WebArchiver 可以把生成流程从“生成脚本文件”升级成：
  - page understanding graph
  - traversal graph
  - extraction graph
  - promotion graph
- 这样更容易插入 benchmark、审计、人工 review 和受限 runtime。
- 本轮映射为 Generated Spec review summary 中的 `workflow_graph`：它把 action plan 统计成 fetch / browser / extraction / link / emit step counts，例如 `browser_step_count`、`extraction_step_count`，让 reviewer 先看流程结构，再看底层脚本或动作细节。

## 建议优先借鉴

1. 多阶段 pipeline/graph 的表达方式。
2. 单页/多页/搜索发现/脚本生成的模式分化。
3. 让生成结果首先是“流程对象”，其次才是代码。
4. 在 review summary 中暴露 pipeline graph / workflow_graph 的阶段计数，降低审核成本。

## 本轮映射到 WebArchiver 的改动

- `GeneratedSpecV1.review_summary()` 新增 `workflow_graph`。
- `workflow_graph` 会输出 `step_count`、`fetch_step_count`、`browser_step_count`、`extraction_step_count`、`link_step_count`、`emit_step_count` 和 `fallback_strategy`。
- 该摘要不改变 runtime，只让 generated spec 的 pipeline graph 形态可审查、可比较。

## 参考资料

- <https://github.com/ScrapeGraphAI/Scrapegraph-ai>
- <https://docs.scrapegraphai.com/introduction>
