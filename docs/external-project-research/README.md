# 外部项目调研总索引

调研日期：2026-05-14

本目录按“每个外部项目一个文件夹”组织，目标不是做泛泛的竞品列表，而是围绕 WebArchiver 的三条主线，拆出可直接借鉴的实现边界、运行时模型和治理思路。

补充路线图文档：

- `webarchiver-evolution-roadmap.md`：把这些项目压缩成面向本仓库自己的分阶段演进路线图

## 本仓库三条主线的当前锚点

### 1. 类 Wayback Machine 的网页保存 / 回放

当前代码锚点：

- `src/webarchiver/capture/`
- `src/webarchiver/replay/`
- `src/webarchiver/application/capture_manifest.py`
- `src/webarchiver/render_context.py`
- `src/webarchiver/render_interpretation.py`
- `docs/architecture.md`

当前特征：

- 以 artifact 作为归档证据。
- 以 `render_view(capture_id)` 作为统一渲染面。
- 已有 export manifest、轻量 replay QA、WARC readiness 描述，但还不是完整 WACZ / replay runtime。

### 2. 类搜索引擎的自动迭代爬取调度

当前代码锚点：

- `src/webarchiver/application/frontier.py`
- `src/webarchiver/scheduler/`
- `src/webarchiver/scoring/`
- `src/webarchiver/topic_review.py`
- `config/topic-profile.json`

当前特征：

- `urls` 表承载调度状态。
- 已有 topic frontier、topic review、link/topic scorer、lease/audit、domain cooldown。
- 还缺更成熟的 URL 生命周期、host budget、自适应 recrawl、streaming stage 拆分。

### 3. AI 生成站点特化抓取脚本 / 只保存有用信息

当前代码锚点：

- `src/webarchiver/application/generated_workflow.py`
- `src/webarchiver/application/generated_benchmarks.py`
- `src/webarchiver/ai/`
- `src/webarchiver/extract/`
- `src/webarchiver/route_packages/`
- `src/webarchiver/worker/`

当前特征：

- 已有 summarize/profile/generate/register/evaluate 串联流程。
- 已有 typed `extraction_schema`、benchmark dataset、trial worker 边界、capability policy。
- 目前仍以“生成 Python 脚本”作为主输出，规则/DSL/IR 边界还不够强。

## 项目筛选原则

- 以高质量开源项目为主体。
- 只有在公开资料足够具体时，才纳入大厂或成熟商业产品。
- “值得调研”至少满足一条：
  - 架构边界清楚。
  - 调度、回放、提取、治理等运行机制公开得足够具体。
  - 能为 WebArchiver 的某条主线提供明确启发，而不是只给营销口号。

## 项目目录

### 主线 1：网页保存 / 回放 / 归档证据

- `archivebox/`
- `browsertrix-crawler/`
- `heritrix3/`
- `pywb/`

### 主线 2：frontier / 调度 / 迭代抓取

- `scrapy/`
- `apache-nutch/`
- `apache-stormcrawler/`
- `crawlee/`
- `apify-platform/`

### 主线 3：AI 提取 / 站点特化 / 受控自动化

- `crawl4ai/`
- `firecrawl/`
- `stagehand/`
- `scrapegraphai/`
- `airbyte/`
- `zyte-api/`

## 优先阅读顺序

如果只想先看最有价值的参考：

1. `browsertrix-crawler/`：最接近高保真浏览器归档。
2. `pywb/`：最接近“证据层”和“回放层”解耦。
3. `scrapy/`：最适合给 Python 侧调度边界定型。
4. `crawlee/`：最适合给现代深爬、会话、请求队列补齐模型。
5. `crawl4ai/`：最接近“深爬 + 结构化提取 + LLM”一体化。
6. `stagehand/`：最适合给“AI 生成脚本”改造成“动作 IR”。
7. `airbyte/`：最适合给“生成代码”升级成“声明式 spec + runtime”。

## 总体结论

从外部项目看，WebArchiver 最有潜力的方向不是做成另一个通用爬虫框架，而是把三条线真正接起来：

- 用 Browsertrix / pywb / Heritrix 的思路，把“归档证据”和“回放解释”分层做实。
- 用 Scrapy / Crawlee / Nutch / StormCrawler 的思路，把 frontier、host budget、URL state、worker stage 拆清楚。
- 用 Crawl4AI / Stagehand / Airbyte / Zyte API 的思路，把“AI 生成 Python 脚本”逐步演进成“声明式规则 + 受控动作 + 受限 runtime + 审核晋升”。

这也是本目录所有单项目文档的主线。
