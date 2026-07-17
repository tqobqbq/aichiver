# G3 外部方案调研：AI 生成站点专用爬虫

调研日期：2026-06-01

## 调研目标

主线三的目标不是做一个通用网页 Agent，而是让 AI 针对每个网站生成、试跑、修复并长期运行一个站点专用 crawler：

- 只保存主题所需的有用信息，不把导航、页脚、广告、重复模板框架当成长期内容保存。
- 运行中根据 trial、字段质量、selector drift、主题命中率持续变准。
- 最终每个重要网站都有自己的小型爬虫系统：入口、路由、翻页、搜索、抽取 schema、保存策略、定期重跑策略都可以不同。

## 结论

最优雅、最稳的方向是：

1. **AI 负责生成和修复可复放程序，不负责每次运行的热路径决策。**
   成熟方案普遍把 LLM/AI 用在抽取策略、schema、selector、动作计划或修复上；日常执行仍依赖确定性的 crawler runtime、队列、去重、调度和指标。
2. **保存策略必须 schema-first。**
   先定义 record type、字段、key fields、useful information、template noise，再让脚本按这个契约保存结构化 artifact。原始 HTML 只作为 capture evidence 存在，不作为“有用内容”重复保存。
3. **站点专用 crawler 应是 package，而不是一次性生成的裸 Python 文件。**
   每个站点最终应拥有一个以 `script_id` 命名的 route package，其中包含编号 `<n>.py`、同号 codec、`router.py`、`manifest.json`，并逐步增加站点 profile、抽取 schema、selector evidence、benchmark cases、recrawl policy 等治理资料。
4. **持续变准依赖闭环证据，不依赖单纯“让模型再想想”。**
   需要记录字段覆盖率、selector 命中、模板噪声比例、重复率、主题命中率、失败页面类型、成本和耗时；修复 prompt 只吃这些 compact evidence。
5. **短期最值得借鉴 Crawl4AI / Firecrawl / Diffbot / Zyte 的“干净内容 + 结构化抽取”层，Crawlee / Apify / Scrapy 的“运行时治理”层，WebLists / BardeenAgent 的“Agent 先探索，之后固化成程序”范式。**

## 强相关方案对照

| 方案 | 类型 | 强相关点 | 对 WebArchiver G3 的启发 |
|---|---|---|---|
| [Crawl4AI](https://docs.crawl4ai.com/) | 开源 LLM-friendly crawler/scraper | 提供 markdown 生成、content filtering、CSS/LLM extraction、adaptive crawling 等能力 | G3 可以借鉴“先把网页压成 LLM/抽取友好表示，再结构化抽取”的分层；`site_structure` 应继续往可评估的 content filter / fit markdown 方向演进 |
| [Firecrawl](https://docs.firecrawl.dev/) / [GitHub](https://github.com/mendableai/firecrawl) | 开源 + 托管产品 | 把网页 crawl/scrape/map/extract 成 LLM-ready markdown 或结构化 JSON | 适合作为“有用信息保存层”的产品参照：原始网页不是最终价值，最终价值是干净 markdown、结构化字段和可追溯 metadata |
| [ScrapeGraphAI](https://docs.scrapegraphai.com/introduction) | 开源 AI scraping | 用 LLM 和 graph pipeline 按自然语言/schema 抽取网页数据 | 可借鉴 graph/pipeline 组合，但 G3 应避免每次运行都走 LLM；更适合 bootstrap 和 repair 阶段 |
| [AutoScraper](https://arxiv.org/abs/2404.12753) | 研究 + 开源资源 | 明确提出用 LLM 生成 web scraper，利用 HTML 层级结构和相似页面提升可复用性 | 支持 G3 的“生成爬虫，而不是每次让 Agent 临场操作”路线；可参考 executability metric |
| [WebLists / BardeenAgent](https://arxiv.org/abs/2504.12682) | 研究 / 产品化方向 | Agent 从交互网页抽取列表，并生成可复放程序处理相似页面 | 与 G3 高度一致：AI 探索一次，固化成可重复执行的站点程序；trial/evaluation 决定是否接受 |
| [Diffbot Extract](https://docs.diffbot.com/reference/extract-introduction) | 成熟商业 AI extraction | 自动把网页抽成 article/product/discussion/event/image/video 等结构化对象 | 证明“AI 自动抽取 + 类型化输出”是成熟产品路径；G3 可保留自有脚本以获得可控性和审计性 |
| [Zyte API extract usage](https://docs.zyte.com/zyte-api/usage/extract/index.html) | 成熟商业 scraping API | 集成 browser rendering、反爬处理和结构化抽取 | 可借鉴“获取层 + 抽取层 + 成本控制”一体化；G3 应把 browser escalation 当作显式 capability |
| [Crawlee](https://crawlee.dev/) | 开源 crawler runtime | RequestQueue、Dataset、SessionPool、AutoscaledPool、Playwright/Cheerio crawler | G3 生成的站点脚本需要类似运行时概念：队列、会话、代理、去重、并发和失败恢复不应该散落在 generated Python 里 |
| [Apify Actors](https://docs.apify.com/platform/actors) / [Schedules](https://docs.apify.com/platform/schedules) | 成熟托管 crawler 平台 | Actor 是可部署爬虫单元，配套 schedule、storage、dataset、run 管理 | “每站点一个 crawler 系统”的形态很接近 Actor；WebArchiver 可用 route package/script folder 做本地版 Actor |
| [Algolia Crawler](https://www.algolia.com/doc/tools/crawler/getting-started/overview/) | 成熟站点 crawler 产品 | 通过 `recordExtractor`、`linkExtractor`、actions、paths/exclusions 控制抓取和入索引记录 | 强化两个接口：页面返回哪些 records、页面返回哪些 links；G3 的 crawler package 也应把这两件事显式化 |
| [Scrapy](https://docs.scrapy.org/) | 成熟开源 crawler framework | spider、selector、item pipeline、AutoThrottle、scheduler/downloader middleware | 不负责 AI，但代表“长期可靠 crawler”的底座：抽取 item、pipeline 清洗、throttle 和 middleware 都应是 runtime 责任 |
| [Trafilatura](https://trafilatura.readthedocs.io/) | 开源文本抽取/boilerplate removal | 从网页抽主文本、metadata、links，过滤 boilerplate | 可作为非 AI baseline：先用确定性算法去模板，再让 AI 只处理压缩后的正文和 DOM evidence |

## 可借鉴的优雅模式

### 1. AI-ready content layer：先压缩网页，再让 AI 或 schema 抽取

Crawl4AI、Firecrawl 和 Trafilatura 都强调把网页转换为更干净的正文、markdown 或结构化片段。G3 现在已有 `site_structure`，下一步应明确分成：

- `raw_capture`：归档证据，必要时可 replay，不等于有用内容。
- `content_view`：去模板后的正文/markdown/可见文本块，供 LLM 和评估使用。
- `structure_view`：DOM 统计、重复 selector、表单、分页、auth wall、article/time/schema.org 等 evidence。
- `record_view`：按 extraction schema 产出的结构化记录。

保存长期业务价值时优先保存 `record_view`，必要时保存 `content_view` 摘要；不要把重复导航、页脚、站点模板和广告作为“抽取结果”保存。

### 2. Schema-first extraction：先定义要什么，再写 crawler

Diffbot、Zyte、Firecrawl 的成熟产品形态都不是“保存整页再说”，而是直接输出类型化对象。WebArchiver 应继续强化 Generated Spec v1：

- `site_profile`：站点类型、页面类型、URL pattern、列表/详情关系。
- `route_spec`：哪些 URL 用哪个抽取路径。
- `extraction_spec`：record type、fields、key fields、字段质量要求。
- `save_policy`：useful information、template noise、raw capture policy。
- `selector_artifacts`：primary selector、fallback selector、DOM region、fingerprint、evidence selectors。
- `action_plan`：必要 browser 操作及 acceptance。

这样生成脚本时，AI 的输出是可审查 spec；Python 只是 spec 的可执行编译产物。

### 3. Agent-to-program：AI 探索，程序复放

WebLists / BardeenAgent 的核心启发是：Agent 可以处理复杂交互网页，但最终要生成可复放程序。对 G3 来说：

- bootstrap 阶段可以让 AI 看样本、推断页面结构、写动作计划。
- trial 阶段用真实 runtime 执行生成脚本，收集 compact evidence。
- active 阶段只运行确定性脚本，避免每次都让 LLM 浏览网页。
- repair 阶段才把失败 evidence、selector artifacts、字段缺失情况交给 AI 重新生成或局部修复。

这比“每次抓取都调用通用浏览器 Agent”更便宜、更可审计，也更容易按站点长期演进。

### 4. Crawler runtime 与 AI 生成逻辑分离

Crawlee、Apify、Scrapy 的经验是：可靠 crawler 的难点在运行时，而不是单页抽取函数。G3 生成脚本不应该自己重新实现这些能力：

- request queue / frontier
- URL normalization / dedupe
- session / proxy / retry
- browser escalation
- politeness / throttle
- dataset/artifact sink
- scheduled run
- run metrics

生成脚本应该只声明能力和站点策略，调用 WebArchiver runtime 提供的稳定接口。

### 5. `recordExtractor` + `linkExtractor` 是站点 crawler 的核心接口

Algolia Crawler 把“从页面产生 records”和“从页面产生后续 links”作为核心扩展点。G3 的 crawler package 也应收敛成两个明确输出：

- `extract_records(page) -> list[record]`
- `discover_links(page, topic_profile, site_profile) -> list[candidate_url]`

当前 `capture_url` 可以继续保留，但生成脚本内部应逐步把“保存什么”和“继续抓什么”分开。这样后续才能进化为“定期搜索该网站中我需要的主题信息”。

## 推荐的 G3 目标架构

```text
capture samples
  -> content_view + structure_view
  -> Generated Spec v1
      site_profile
      route_spec
      extraction_spec
      save_policy
      selector_artifacts
      action_plan
      crawl_strategy
  -> compile to site package
      scripts/.site_ai_staging/<script_id>/manifest.json
      scripts/.site_ai_staging/<script_id>/router.py
      scripts/.site_ai_staging/<script_id>/<n>.py
      scripts/.site_ai_staging/<script_id>/<n>.codec.html
      optional package-local spec/evidence files
  -> trial run
      field coverage
      usefulness score
      template-noise score
      selector hit/fingerprint evidence
      topic precision
  -> materialize route_script_id
  -> scheduled / frontier-driven runs
  -> drift or low-quality evidence
  -> AI repair / regenerate
```

### 站点 package 建议内容

不要新增独立的“AI crawler registry / payload store”表；可以把站点专用治理资料放在 route package/script folder 里，长期事实仍落在现有 script rows、trial/capture/artifact/route package governance。

| 文件 | 作用 |
|---|---|
| `manifest.json` | 站点、entrypoint、capability、版本、生成来源、治理状态 |
| `router.py` | URL 到 crawler entrypoint 的站点路由 |
| `<n>.py` + `<n>.codec.html` | append-only 的可执行站点 crawler 与同号抽取 codec；`router.py` 返回编号脚本路径 |
| `generated_spec.json` | 可审查的 Generated Spec v1，作为 Python 的源设计 |
| `quality_cases.jsonl` | 小规模 benchmark / expected fields / useful-content examples |
| `selector_evidence.json` | selector artifact、fingerprint、fallback、漂移判断依据 |
| `crawl_strategy.json` | 站点入口、搜索 URL、列表/详情翻页、recrawl policy、topic filter |

这些文件应受大小限制；运行日志和大 payload 不应塞进 package。

## “只保存有用信息”的具体策略

| 应保存 | 不应作为抽取结果保存 |
|---|---|
| 结构化 record：标题、作者、时间、正文、主题标签、URL、key fields | 整页 HTML 副本 |
| 去模板后的正文/markdown 摘要 | 页眉、导航、页脚、侧栏、广告、登录框重复文本 |
| 字段级 source evidence：selector、text span hash、附近 heading | CSS/JS、通用站点 chrome、重复模板片段 |
| 与主题 frontier 相关的候选 links | 全站所有 links 的长期边表 |
| crawl/evaluation 指标摘要 | 大量 AI prompt/response 运行日志 |
| 必要 raw capture artifact，作为归档/replay 证据 | 把 raw capture 当成“已抽取的有用信息”重复入库 |

可计算的质量指标：

- `field_coverage`：必填字段覆盖率。
- `useful_content_ratio`：有用正文字符 / 输出字符。
- `template_noise_ratio`：命中模板噪声 selector 或重复文本的比例。
- `duplicate_record_rate`：key fields 去重后的重复率。
- `selector_hit_rate`：selector artifacts 命中率。
- `selector_fingerprint_match`：DOM 区域是否仍像生成时。
- `topic_precision`：输出记录与主题画像的命中率。
- `cost_per_useful_record`：抓取/渲染/AI 成本除以有效记录数。

## 持续变准闭环

### 状态机

```text
bootstrap
  -> trial
  -> validated
  -> active
  -> monitored
  -> repair_pending
  -> trial
```

触发 repair 的条件：

- 连续 N 次没有产出 record。
- 必填字段覆盖率低于阈值。
- `template_noise_ratio` 升高。
- selector fingerprint 明显漂移。
- 主题命中率下降。
- browser escalation 成本异常升高。
- 新页面类型出现，但当前 route_spec 无法解释。

repair prompt 应输入 compact evidence：

- 失败 URL、页面类型、HTTP/render 状态。
- 缺失字段和失败 selector。
- 成功/失败 DOM region 对比。
- 当前 Generated Spec v1。
- 小样本 benchmark cases。
- 期望 save_policy。

AI 输出不应直接覆盖 active crawler；必须重新生成 spec/script，进入 trial，再由治理流程接受。

## 进化为“每站点自己的搜索爬虫系统”

当某个 apex domain 进入 active 后，G3 可以逐步从“会抽这个网站”进化为“会定期在这个网站找我关心的新信息”：

1. `crawl_strategy.entrypoints`：站点首页、列表页、RSS、sitemap、搜索页。
2. `crawl_strategy.search_templates`：站内搜索 URL 模板和 query 编码方式。
3. `crawl_strategy.list_detail_rules`：列表页如何发现详情页。
4. `crawl_strategy.pagination_rules`：next、older、page number、cursor。
5. `crawl_strategy.topic_filter`：基于 topic profile 的 include/exclude terms。
6. `crawl_strategy.recrawl_policy`：高价值列表页更频繁，低价值详情页少回访。
7. `crawl_strategy.stop_rules`：连续低主题命中、旧内容、重复 key 后停止扩展。

这部分应复用主线二 frontier 的候选学习，不要在 G3 里重新造全局调度器。

## 对当前 WebArchiver 的落地建议

### 近期

1. 继续把主线三实现集中在 `src/webarchiver/site_ai/`。
2. `GeneratedSpecV1` 保持为 AI 输出真相源；Python script 是编译结果。
3. 在 generated spec 中强化 `save_policy` 的模板噪声约束，并让 evaluation 计算 `template_noise_ratio`。
4. trial output 增加字段级 evidence：字段值、selector、source text hash、DOM region。
5. `site_structure` 增加 content-view 产物：clean text / markdown / repeated-block suppression。

### 中期

1. 在 `scripts/.site_ai_staging/<script_id>/` 物化 `generated_spec.json`、`quality_cases.jsonl`、`crawl_strategy.json`，审核后与编号脚本一同晋升到 `scripts/site_packages/<script_id>/`。
2. 将生成脚本内部接口拆清楚：`extract_records` 与 `discover_links`。
3. repair loop 只读取 compact evidence，不读取全量历史日志。
4. active crawler 的定期运行由 `crawl_plans` 和现有 frontier 进程承载：scheduler 在固定 round-tail 内按 active id 轮转，SQL 绑定 Python UTC cutoff 过滤 due 行。用户明确选择不建 `(status,next_run_at)` 索引，接受 due 稀疏扫描与完整空轮后最早唤醒查询可能遍历/排序大量 active 行的代价；不为每个 site-ai 包新增独立 daemon 表，长期唤醒/claim 模型见主动计划设计文档。
5. 对每个站点维护小规模 benchmark cases，优先覆盖高价值页面类型和主题。

### 暂不建议

1. 不建议每次抓取都调用通用浏览器 Agent；成本、延迟和可审计性都差。
2. 不建议新增站点级 payload store；有用输出应走 artifact/record，原始证据走 capture。
3. 不建议维护庞大的 selector patch 控制面；selector 修复应通过 Generated Spec + trial 重新进入治理。
4. 不建议让 AI 直接写任意能力脚本；capability policy 必须继续限制 transport、browser、emit、schema 等能力。

## 第二轮深入调研：更多强相关方案与优雅机制（2026-06-01 扩展）

> 第一轮已覆盖 Crawl4AI / Firecrawl / ScrapeGraphAI / AutoScraper / WebLists / Diffbot /
> Zyte / Crawlee / Apify / Algolia Crawler / Scrapy / Trafilatura。本轮按“能力分层”补充
> 更多强相关方案，并把可以直接借鉴的机制写细。所有 URL 与维护状态在 2026-06-01 核实，
> 已停滞/已弃用项见末尾“维护状态与排除项”。

### 术语校正

- **“AutoCrawler”不是另一篇论文。** “A Progressive Understanding Web Agent for Web Crawler
  Generation” 是 arXiv 2404.12753 的 v1 标题，v2 改名为 “AutoScraper”；二者是同一篇，
  第一轮已收录，不要重复计入。

### 本轮关键结论

1. **“探索一次→编译成确定性程序→漂移时自愈”已经有人做成了产品/开源件**（workflow-use、
   Stagehand、Kadoa），不是构想；它们给出了可直接照搬的缓存键、复用前校验门和“重新生成后
   再验证才接受”的接受契约。
2. **“只存变化、不存模板”有严格的学术根基**（RoadRunner、EXALG、DEPTA、FiVaTech）：同一
   模板生成的同类页面里，跨页恒定者必为模板、变化者必为数据。这把保存策略从启发式升级为可证明的判据。
3. **内容层应当三档级联**：确定性去模板（Resiliparse / Readability）→ 本地小模型
   （ReaderLM-v2）→ 永不在热路径每页上大模型。去模板的两次调用顺手就能算出
   `useful_content_ratio` / `template_noise_ratio`。
4. **运行时契约已有中立蓝本**（URLFrontier 的 gRPC API），生成脚本该“声明能力 + 调用运行时”，
   而不是自己实现队列/礼貌/限速。
5. **“定期找该站点的新信息”应走最便宜优先的变更信号级联**（WebSub/IndexNow/RSS/Atom → sitemap
   `lastmod` → 整站回爬兜底），并复用主线二 frontier，不新增 site-ai 调度器。

---

### A. Agent 探索一次 → 固化为可复放程序 → 漂移时自愈（与主线三最贴合）

| 方案 | 类型 | URL | 强相关能力 | 对 G3 的启发 |
|---|---|---|---|---|
| **workflow-use**（Browser Use 团队） | OSS（AGPL-3.0），alpha，活跃 | <https://github.com/browser-use/workflow-use> | LLM agent 录制/按自然语言探索**一次**，产出**变量化的确定性 workflow**（JSON/YAML），之后**零 LLM** 复放；步骤失败时回退到 agent 自愈并**改写 workflow 文件** | 这就是 G1+G3 闭环的成品参照：探索一次→编译成站点程序→确定性复放→漂移时 agent 重写程序。最近的可照搬先例 |
| **Stagehand**（Browserbase） | OSS（MIT），很活跃 | <https://github.com/browserbase/stagehand> | `act`/`observe`/`extract` 自然语言原语 + **动作缓存**：以 `sha256(method+归一化URL+DOM哈希+scope)` 为键；命中前先做**复用校验/漂移检查**，确认仍指向正确元素才跳过 LLM，否则重解析、必要时升级到完整 agent | 给出 G3 自愈的具体设计：缓存键 + 复用前置信度门，让确定性复放“知道自己什么时候过期”，只重生成坏掉的那一个动作 |
| **Skyvern** | OSS（AGPL-3.0），很活跃 | <https://github.com/Skyvern-AI/skyvern> | **视觉-LLM grounding**（看渲染视口而非 DOM/XPath）+ 可复用 Workflow blocks（task / extract / `validate` / 循环 / 分支） | 当基于 selector 的复放被 DOM 重写打断时，视觉重定位是**最后兜底**；`validate` block 兼作漂移信号与“只存有用信息”的过滤器。代价是每步视觉推理较贵 |
| **browser-use**（核心库） | OSS（MIT），很活跃 | <https://github.com/browser-use/browser-use> | 可控 LLM 浏览器 agent + **Pydantic 结构化输出**（`output_model_schema`） | 流水线里“实时探索 + 类型化抽取”的那一半；workflow-use 正是从它的轨迹编译出确定性程序。本身不是站点程序 |
| **Mind2Web** / **WebVoyager** / **SeeAct** | 研究 | <https://github.com/OSU-NLP-Group/Mind2Web> · <https://arxiv.org/abs/2401.13919> · <https://github.com/OSU-NLP-Group/SeeAct> | 通用 Web agent 基准与方法：离线“黄金轨迹”评测；Set-of-Mark 截图标注 + LLM-as-judge 在线评测；**动作生成→元素 grounding 两段式** | bootstrap/评测参照：用 LLM-judge 给真实跑分（可用于 G3 漂移/自愈验证）；“先决定意图、再绑定具体元素”的两段式正是让复放可确定、漂移时可重绑的关键拆分 |

**A.1 workflow-use — “RPA 2.0”两段式编译器。** 昂贵的 LLM agent 只探索站点一次（来自录制或一句自然语言目标），
`DeterministicWorkflowConverter` 把这条轨迹降级成语义化、变量化的 workflow 文件，此后零模型调用执行。元素用人类可读
锚点（可见文本、ARIA 标签）寻址，并带优先级排序的 `selectorStrategies` 兜底列表，逐个尝试再放弃。当所有策略失败时
升级到完整 agent 完成该步，**并由 agent 重写 workflow 文件**，闭环成立。这与三大支柱一一对应：探索一次→产出站点
crawler **程序**（G1）、确定性廉价复放、漂移时由 agent 驱动**自愈并重新生成程序**（G3）；其 extract 步骤配一个 schema
即满足 G2。

**A.2 Stagehand — 动作缓存 + 复用前校验门。** Stagehand 保留 agent 的易用性（自然语言 `act`/`observe`/`extract`），
但通过缓存**已解析的动作**让重复执行变廉价，键只取语义相关输入的 `sha256`（method、归一化 URL、DOM 哈希、项目 scope）。
非显然的一招是**复用前的校验门**：信任缓存命中前先问“这条缓存 selector 是否仍高置信地指向正确目标”，仅在确认后才跳过
LLM——把漂移检测做成一等的廉价检查，而非 try/catch。未命中或校验失败则重解析，逐级升级到完整 agent（“多维自愈”）。
对我们而言这正是 G3 的精确机制：内容/DOM 哈希缓存键 + 置信度门 = 既能确定性复放、又**知道自己何时过期**、只重生成坏掉的动作。
（建议把第 8 节状态机里的 repair 触发与接受门用本机制具体化。）

**A.3 Skyvern — 视觉 grounding 作为最后兜底。** Skyvern 押注“元素的持久地址是它长什么样，而非它在 DOM 里的位置”，
用视觉-LLM 在渲染视口上 grounding，并组合可复用 Workflow blocks。因为 grounding 是视觉的，打碎 selector 复放的
布局/CSS/shadow-DOM 重写会优雅降级而非直接失效。在我们的架构里这是 G3 的**最后一道自愈兜底**：当 workflow-use /
Stagehand 风格的 selector 程序失效，视觉重定位仍能恢复动作。

> 本簇最优雅且最强相关的一条：**workflow-use 的 “RPA 2.0” 循环**——让 LLM agent 跑一次去*生成*确定性、变量化的
> 站点 workflow，此后零推理复放，agent 仅在失败时介入自愈并重写该文件。这就是我们要的“探索一次→确定性复放→
> 漂移时自愈”（G1+G3），已经被实现出来。

---

### B. schema-first + 自愈 + 定期监控（自愈机制的核心参照，G3/G4）

| 方案 | 类型 | URL | 强相关能力 | 对 G3 的启发 |
|---|---|---|---|---|
| **Kadoa** | 商业 | <https://www.kadoa.com> | 你只定义一份输出 schema，多模态 LLM 把任意布局映射上去；agent 产出**确定性抽取代码**（非每次调 LLM）；漂移时重新生成代码，并**用先前已抽取数据做置信度 diff 验证**通过后才接受 | **G3 自愈的参照模型**：自愈 = 重生成确定性代码 + 用历史数据 diff 验证后接受。schema-once/map-many 直接服务 G1+G2 |
| **Browse AI** | 商业 | <https://www.browse.ai> | “robots” 在不重训前提下适配站点变化 + 定时监控（小时→月），每次跑都与上次快照 **diff 并分类 green/yellow/red** | **G4 最佳参照**（定期新内容监控 + 变更分类）。教训：它监测的是*字段值*变化，不是抽取健康度——selector 全断会返回空而**不报警** |
| **Bright Data**（Web Scraper IDE / 预制爬虫） | 商业 | <https://brightdata.com/products/web-scraper> | 大量闭源预制爬虫，由厂商**工程团队**盯目标站、布局变了就更新 parser | “托管维护即服务”：自愈是*厂商人肉闭环*，非自治。作为 G3 的对照（人工维护 vs AI 自愈） |
| **import.io** | 商业 | <https://www.import.io> | 自动识别结构→映射干净 schema；2026 版增加布局变化时 ML 重映射 + 流水线**异常检测、漂移告警、新鲜度/覆盖率质量评分** | 把重映射与*可观测性*绑定：自愈不只是重映射，还要有触发它、并确认其生效的监控层 |
| **autoscraper**（alirezamika，库） | OSS（Python） | <https://github.com/alirezamika/autoscraper> | 从 `wanted_list`（**示例值**）学抽取规则，`save()`/`load()` 复用到新 URL | 学习-by-example→可复用的站点规则对象（库形态的 G1+G2）。**已停滞**（v1.1.14, 2022），无自愈 |
| **GPT-Crawler**（BuilderIO） | OSS（Node/TS） | <https://github.com/BuilderIO/gpt-crawler> | 按 `url`/`match`/`selector`/`maxPagesToCrawl` 把站点爬成单个 `output.json` 知识文件 | G2 参照（站点→蒸馏知识产物）。选择器静态、无 schema 映射、无自愈 |
| **Octoparse** / **ParseHub** | 商业（freemium） | <https://www.octoparse.com> · <https://www.parsehub.com> | AI **自动识别**列表/记录字段；Octoparse 在布局变化时**自动重扫**结构 | 自动重扫是自愈的轻量端；点选学习服务 G1/G2。翻页常需手工声明（静默停止失败模式） |

**B.1 Kadoa — “重新生成确定性代码 + 历史数据 diff 验证后才接受”的自愈契约。** 真正优雅之处是把*要什么*与*在哪*解耦：
用户只定义一次输出 schema，多模态 LLM 在每个（可能已改版的）页面上解析出哪块区域满足哪个字段——语义/视觉锚定而非脆弱
的 CSS 选择器。关键在于 Kadoa **不在每次请求时跑 LLM**；agent 产出*确定性*抽取代码，稳态运行因此廉价且无幻觉。自愈只在
漂移时触发：“我们重新生成所需代码，并用先前抽取的数据验证它，确保高准确度下一切仍然成立”，接受前对新旧 diff 做置信度评分。
这条“AI 修复、确定性代码运行、用历史数据 diff 把关修复”的循环是 G3 最干净的蓝本——而且因为接受门是“验证通过”而非“没抛
异常”，天然绕开了静默失败陷阱。

**B.2 Browse AI — 快照-diff-分类作为监控原语（G4），及一个尖锐教训。** Browse AI 的监控最直接对应 G4：robot 按 cron 式
计划运行（小时→月），每次抽取当前数据并**与上次快照 diff**，把每个变化分类为 green（新增）/ yellow（变更）/ red（删除），
列表项还按位移追踪。这套“快照-diff-分类”正是“只浮现*新匹配*内容”的站点定期主题爬虫的形态。对我们设计的警示性失败模式：
它的漂移检测盯的是*已训练字段的值*，不是抽取健康度——布局一变把所有 selector 打断，结果是*返回空*而非红色告警。
**结论：在 G3/G4 里，“发现新内容”与“我已失明”必须是两个独立信号**（Kadoa 的历史数据验证就是拿到第二个信号的一种办法）。

**B.3 import.io — 把重映射与流水线可观测性绑定。** import.io 2026 的表述点明了自愈常被忽略的另一半：仅靠 ML 把改版布局
重映射到 schema 不够，还要给每条流水线装上异常检测、漂移告警、新鲜度追踪、按字段质量评分，“让你在团队之前就知道覆盖率
变了”。对我们这是 Kadoa 修复循环的运营对应物——*触发*自愈并*确认*其生效的监控层，而不是假定静默成功。

> **证据（为什么坚持“编译成确定性代码”而非每页上 LLM）：** 一篇 McGill 工作论文（Cohen & Hage-Youssef, 2025,
> *Generative AI for Data Scraping*）在 3000 个 Amazon/Cars.com/Upwork 页面上报告：视觉/代码生成法在结构变化下
> 保持约 **98.4–100%** 准确率、约 **$0.0004/页**；而*朴素*的 LLM 直接抽取在重复运行下 **0–75%** 不稳定。这正是
> “生成一次确定性代码、之后零 LLM 复放”相对“每页都让模型现读”的依据。（该论文为第三方/厂商引用的工作论文，直链未独立核实。）

> 本簇最优雅且最强相关的一条：**Kadoa 的“漂移时重新生成*确定性*抽取代码、并以与历史数据置信度 diff 通过为接受门”**
> ——schema 定义一次 + 视觉/语义字段锚定 + 验证把关的修复循环，是 G3 目标最完整、最可直接迁移的范式。

---

### C. 内容层：先确定性压模板，按需升级到小模型，绝不每页上大模型（G2）

| 工具 | 类型 | AI/确定性 | URL | 强相关能力 | 对 G3 的启发 |
|---|---|---|---|---|---|
| **Resiliparse**（HTML2Text） | OSS（Webis/ChatNoir，活跃，1.0.3） | 确定性（Lexbor DOM） | <https://github.com/chatnoir-eu/chatnoir-resiliparse> | `extract_plain_text(main_content=True/False)` 去 nav/sidebar/footer/ads；~1150 docs/s，为 WARC 规模而生 | **最契合我们的规模**：同一份 capture 跑两次即可免费算 `useful_content_ratio` 与 `template_noise_ratio`；能跑过 10^9 量级 |
| **ReaderLM-v2**（Jina） | OSS 开放权重（1.5B，基于 Qwen2.5-1.5B） | AI/ML | <https://huggingface.co/jinaai/ReaderLM-v2> | 把原始 HTML 直接转干净 markdown **或** 按给定 schema 转 JSON；当作“翻译”，能处理表格/代码/嵌套列表 | 廉价可重复抽取的那一档：用本地 1.5B 模型逐页跑，而不是付前沿 LLM 单价；HTML→JSON-schema 免去 markdown 中转 |
| **Jina Reader**（r.jina.ai） | 商业 API（OSS 引擎可自托管） | 混合 | <https://github.com/jina-ai/reader> · <https://r.jina.ai/> | URL→LLM 友好 markdown（前缀即用），OSS 分支可本地无状态运行 | `content_view` 生产者的设计参照；自托管分支可脱离其 SaaS |
| **Mozilla Readability** | OSS（活跃，`@mozilla/readability` 0.6.0） | 确定性（链接密度/文本图片比启发式） | <https://github.com/mozilla/readability> | Firefox 阅读视图引擎，久经实战的正文抽取；`isProbablyReaderable()` 适用性预检 | 最强确定性基线；`isProbablyReaderable()` 是近免费的“此页有无正文”信号（喂入第 7 节质量分桶） |
| **Microsoft MarkItDown** | OSS（微软，活跃，0.1.6，插件化、内存内） | 确定性（结构忠实转换） | <https://github.com/microsoft/markitdown> | 任意格式（HTML/PDF/Office/…）→ 保结构 markdown | **格式归一器，不是去模板器**——忠实转换全结构。用在内容抽取*之后*，或用于非 HTML capture（PDF/Office） |
| **newspaper4k** | OSS（活跃，替代已死的 newspaper3k） | 确定性（启发式 + schema.org） | <https://github.com/AndyTheFactory/newspaper4k> | 新闻文章：正文 + 作者/发布时间/首图/摘要/关键词 | 当你同时要正文与文章*元数据*（时间/作者）时合适；用 newspaper4k，**不要**用 newspaper3k（2020 已停） |
| **Goose3** | OSS（活跃，v3.1.21） | 确定性（启发式 + schema.org） | <https://github.com/goose3/goose3> | `article.cleaned_text` + 顶节点原始 HTML + 元数据 + 最佳图 | 备选确定性正文抽取器；`top_node_raw_html` 便于做噪声比 diff |
| **boilerpipe** / **dragnet** / **web2text** | 经典/研究（多已休眠） | 块特征 / sklearn / CNN+Viterbi | <https://github.com/kohlschutter/boilerpipe> · <https://github.com/dragnet-org/dragnet> · <https://github.com/dalab/web2text> | 块级 content-vs-boilerplate 分类（Chrome DOM Distiller 即源于 boilerpipe）；dragnet 带标准 benchmark 数据集；web2text F1≈0.96 | 概念/数据集参照：**不建议作依赖**（boilerpipe/dragnet 已停滞）；dragnet 数据集可用于评测我们的抽取器，web2text 证明学习法上限高于启发式 |

**C.1 Resiliparse — 适配规模的确定性 `content_view` 与比率引擎。** Resiliparse 正好坐在我们想要的 pre-LLM 位置：
一次 `extract_plain_text(html, main_content=False)` 得到全部可见文本，同一调用 `main_content=True` 在快速 Lexbor DOM 上
按规则去掉 nav/sidebar/footer/ads。在同一 capture 上跑两次，就免费拿到我们要的分子/分母：
`useful_content_ratio = len(main_content) / len(full_text)`、`template_noise_ratio = 1 - useful_content_ratio`，无需任何模型调用。
它为 WARC/web-archive 处理而生（~1150 docs/s），是本簇里唯一可能真正跑过我们 10^9-URL/10^11-capture 目标的工具。

**C.2 三档级联 content_view。** 确定性档（Readability / Resiliparse 主内容，顺手算噪声比）→ 本地小模型档（ReaderLM-v2，
仅在确定性档 `useful_content_ratio` 偏低或结构损坏时升级）→ 前沿 LLM **永不在热路径每页调用**。ReaderLM-v2 是 1.5B、开放
权重、可在自有硬件跑，给出固定低成本的逐页抽取，且 HTML→JSON-schema 直通免去 markdown 中转。

**C.3 `isProbablyReaderable()` 作为近免费门控。** 它本就是为“避免在明显无正文的页面上跑完整抽取”而设计的廉价预检：
通不过的页大概率是纯模板/索引页（高噪声），通过的页才进干净抽取，从而在花任何更重的抽取或 LLM 预算之前先把 capture 分桶。
（注意 `parse()` 会改 DOM，喂克隆体。）

> 本簇最优雅且最强相关的一条：**在快速确定性抽取器（Resiliparse 主内容 + Readability）之后挂一个*本地*小模型
> （ReaderLM-v2）作为升级档**——确定性档近免费地算出模板噪声/有用内容比率，只有低比率或结构损坏的页才升级到廉价本地模型，
> 永不升级到前沿 LLM。

---

### D. 模板 vs 数据的学术根基（把“只存变化、不存模板”从启发式变成定理）

| 方法 | 年份 | 引用 / URL | 核心技术 | 对 G3 的启发 |
|---|---|---|---|---|
| **Kushmerick 包装器归纳**（WIEN, LR/HLRT） | 2000 | *Wrapper induction: Efficiency and expressiveness*, Artificial Intelligence 118(1–2):15–68. <https://www.sciencedirect.com/science/article/pii/S0004370299001009> | 从**有标注样本**学每个字段左右两侧最长公共定界串；HLRT 加 head/tail 定界。PAC 样本复杂度界 | 奠基性的“抽取器=定界串”思想：恒定定界串=模板，串间跨度=数据。需要人工标注→促成转向无监督多页方法 |
| **RoadRunner** | 2001 | VLDB 2001, pp.109–118. <https://www.vldb.org/conf/2001/P109.pdf>（期刊扩展 JACM 2004 51(5):731–773） | **无监督**：取≥2 个同类页，一页对另一页匹配，由**失配**驱动正则文法泛化（串失配→数据字段；标签失配→可选/迭代器） | “恒定=模板、变化=数据”的标准实现，无标注、无 LLM。最易落地的版本；生成的文法即可复用抽取器 |
| **EXALG** | 2003 | ACM SIGMOD 2003. DOI 10.1145/872757.872799 · <https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/extract.pdf> | 从**一组**模板生成页里找**等价类**=占用向量相同（在每个页里出现频次一致）的最大 token 集；大而频繁的等价类=模板，余下=数据 | 模板检测**最严格的形式化**：“在每个页都同样出现的 token 即模板，其余即数据”几乎就是我们的设计命题，被表述成定理。schema 是推导出来的，不是 LLM 猜的 |
| **MDR**（Mining Data Records） | 2003 | ACM SIGKDD 2003. DOI 10.1145/956750.956826 | **单页内**找数据区=结构高度相似的相邻兄弟子树，揭示同一行模板生成的**重复记录** | 页内版原理：重复子模板（如商品行）是噪声结构，行间差异才是数据。可把 N 个相同记录骨架压成 1 模板 + N 值元组 |
| **DEPTA**（即 MDR-2） | 2005 | WWW 2005, pp.76–85. DOI 10.1145/1060745.1060761 · <https://www.cs.uic.edu/~liub/publications/www05-p516.pdf> | 两步：(1) MDR 切分记录；(2) **部分树对齐**——取种子记录树，把其余对齐进去；对齐上的节点=模板槽，未匹配但存在的子树=可选数据 | 最干净的“对齐重复结构、读出槽位”算法。对齐结果直接告诉你*哪些 DOM 位置是稳定模板、哪些承载变化数据*——正好是“确认某 selector 是数据槽而非 chrome”的验证步 |
| **FiVaTech** | 2010 | IEEE TKDE 22(2):249–263. <https://ieeexplore.ieee.org/document/4815243/> | 把多页 DOM 合并成一棵**固定/可变模式树**（树匹配+对齐+挖掘），节点标记 fixed=模板、variable=数据；页级推导完整 schema | 把 EXALG/DEPTA 推广成单棵合并结构，**显式给每个节点打 fixed/variable 标签**——“只持久化 variable 节点”的现成数据模型 |
| **CETR / CETD** | 2010 / 2011 | WWW 2010 DOI 10.1145/1772690.1772789 · SIGIR 2011 DOI 10.1145/2009916.2009952 | 单页**去噪**：按标签比（CETR）或文本密度（CETD）保留正文节点、丢导航/外围节点 | *正文去噪*，不是模板-vs-数据。作对齐前的廉价预过滤；它按密度去 chrome，**不**识别跨同类页“哪些字段在变” |
| **XPath Agent** | 2024 | arXiv:2502.15688 | LLM agent 用**一句自然语言**在**一组样本页**上自动生成 XPath，之后确定性复放，“显著降低 token 用量、提升时钟效率” | 我们目标的**现代化身**：LLM 仅在样本页上跑一次→可复用 XPath 抽取器→抓取期零 LLM。2024–26 最贴近 RoadRunner 思想的 LLM 版（区别于 AutoScraper/2404.12753） |
| **NEXT-EVAL**（评测法，非抽取器） | 2025 | arXiv:2505.17125 | XPath 监督、结构感知的指标，比较传统启发式 vs LLM 抽取 | 若 G3 需要 benchmarking/打分方法学，可借鉴 |

**D.1 多页对齐原理（核心）。** 同类型服务端渲染页由一个模板 `T` 填入每条记录的值 `v` 生成：`page = T(v)`。在一组这样的
样本页里，模板 token/DOM 节点是**不变的**——在每页同一位置、同一周围结构出现；而数据恰是**变化**的那部分。于是可以**无标注、
无语义**地恢复模板/数据划分：**对齐多个样本页、按恒定性分割**——跨所有样本恒定的节点=模板（丢弃），变化的节点=数据（保留）。
这是 RoadRunner（失配驱动文法）、EXALG（占用向量相等⇒模板）、MDR/DEPTA（对齐重复记录子树，差异槽=字段）、FiVaTech
（合并成固定/可变模式树）共同的数学内核，也是“存差异、不存框架”的严格依据：模板可被证明是冗余部分，故只持久化变化槽位对数据
是无损的，同时丢掉了恒定脚手架。

**D.2 LLM 与对齐的优雅融合（提案/验证分离）。** 把 LLM 当**语义预言机**，**每站点只跑一次**：给一个渲染样本页 + 目标 schema，
让它提出候选 selector（XPath/CSS）和人类可读字段名——这是对齐本身给不了的（“这个变化的 span 是 `price`”）。再用经典**对齐在
若干额外样本页上确定性验证**每个提案：解析到*跨样本恒定*节点的 selector→模板（拒，是 chrome/标签）；解析到*恒在但变化*节点的→
真数据字段（纳）；只在部分页出现的→可选/重复字段——这正是把 DEPTA 的部分树对齐 / EXALG 的占用向量检验复用成验证器。验证过的
selector 集合编译成**无 LLM 的可复用抽取器**（XPath Agent / RoadRunner 文法），在余下 10^9 页上零 token 复放，仅在验证失败
（模板漂移）时才重新唤起 LLM。语义靠 LLM（只付一次）、正确性与“恒定 vs 变化”判定靠确定性对齐、规模靠确定性复放，三者兼得。

> 本簇最优雅且最强相关的一条：**EXALG 的占用向量/等价类检验**——在某类页面上“每页出现次数都相同的 token，必是模板，其余必是
> 数据”，把“别存模板、只存变化”从启发式变成定理。（RoadRunner 的失配驱动推断是更易直接实现的近亲。）

---

### E. 运行时 / 归档证据 / frontier / 变更发现（生成脚本只声明能力，运行时担难点）

| 系统/标准 | 类型 | URL | 强相关能力 | 对 G3 的启发 |
|---|---|---|---|---|
| **URLFrontier** | crawler 中立 gRPC **API 规范** + 参考实现（crawler-commons） | <https://github.com/crawler-commons/url-frontier> | 语言中立地定义正是 G3 要的队列操作：GetURLs/PutURLs、按队列 `SetDelay`、`BlockQueueUntil`（尊重 Retry-After）、`SetActive`、stats | **G3 运行时契约的最佳蓝本**：它已枚举生成脚本该“调用”而非“实现”的队列/礼貌/限速操作 |
| **StormCrawler**（Apache TLP，2025-06 毕业） | 流式分布式 crawler SDK | <https://stormcrawler.apache.org/> | 干净拆分：**URL frontier=中心协调**（调度/优先级/礼貌/重试）vs 内容处理 bolts；`FrontierSpout` + host-keyed `URLPartitioner` | 最干净的 frontier-as-a-service 分离：fetch/parse 从不拥有调度，只消费/回报 |
| **Apache Nutch** | Hadoop 上批式 web 规模 crawler | <https://github.com/apache/nutch> | **插件架构**：fetch/parse(Tika)/index 是固定爬环周围的可换插件；驱动 Common Crawl 的 CCBot | “固定运行时 + 可插拔分关注点”：生成脚本=插件，队列/抓取/去重=宿主 |
| **Frontera** | 分布式 crawl-frontier 框架（Scrapinghub） | <https://github.com/scrapinghub/frontera> | 把**爬取*策略***（BFS/DFS/**带 robots+sitemap 的 Discovery**）与可插拔后端（SQL/Redis/HBase）+ Kafka/ZeroMQ 总线分离 | 命名了 G3 要的抽象：独立于存储/传输的“爬取策略”对象；内置 Discovery 策略是 sitemap 驱动发现的直接先例 |
| **Colly** | Go 抓取/爬取库 | <https://github.com/gocolly/colly> | 进程内礼貌原语：按域 delay + 最大并发 `LimitRule`、cookie/session、robots.txt——都在 Collector 上声明 | “小运行时”参照：限速/会话/去重作为 collector 上的规则，站点逻辑在 `OnHTML` 回调里 |
| **Browsertrix Crawler** | 浏览器式归档 crawler（Webrecorder） | <https://github.com/webrecorder/browsertrix-crawler> | 单容器、浏览器驱动高保真爬取，产出 **WACZ**（`--generateWACZ`）；自定义 behaviors（autoscroll/video）是*声明*的 | 这就是“浏览器升级 + artifact sink”运行时。生成脚本应*请求*浏览器 profile/behavior，而非自己驱动 Playwright |
| **WACZ + WARC + pywb** | 开放归档打包规范 + 回放 | <https://specs.webrecorder.net/wacz/1.1.1/> · <https://github.com/webrecorder/pywb> | WACZ=zip 包住 WARC + CDX 索引 + `pages/pages.jsonl`，支持 HTTP 随机访问回放、签名验真；pywb 独立回放 | `raw_capture=归档证据`的标准编码；`pages.jsonl` 是“逐页索引指回不可变 WARC 字节”的桥。证明抓取与回放可分离 |
| **Heritrix 3** | Internet Archive 归档 crawler | <https://github.com/internetarchive/heritrix3> | 归档级、**礼貌优先**广爬；默认写 WARC；robots.txt + crawl-delay + 联系 UA 作为一等配置 | “礼貌/限速作为运行时配置而非脚本代码”的参照 |
| **ArchiveBox** + **SingleFile** | 自托管归档编排 + 单文件快照 | <https://github.com/ArchiveBox/ArchiveBox> · <https://github.com/gildas-lormeau/SingleFile> | 一个 URL 跑**多抽取器**（wget+WARC、SingleFile、截图、PDF、readability、yt-dlp）产出冗余格式 + JSON 元数据 | **多产物 sink**模式：一次 capture → {raw WARC 证据} + {派生的结构化/可读记录}。直接建模 raw vs 有用信息之分 |
| **Common Crawl** | 非营利 PB 级开放 web 语料 | <https://commoncrawl.org/> | 10+PB、约 2.4B 页/月，WARC（+WAT 元数据、WET 文本、CDX 索引），基于 Nutch 的 CCBot | 在极端规模上验证“WARC=证据、WET/WAT=派生视图”模型；“raw vs 有用”的标准先例 |
| **变更发现标准**：Sitemaps+`lastmod` / RSS / Atom / WebSub / IndexNow | 发现标准 | <https://www.sitemaps.org/protocol.html> · <https://www.rssboard.org/rss-specification> · <https://www.rfc-editor.org/rfc/rfc4287.html> · <https://www.w3.org/TR/websub/> · <https://www.indexnow.org/documentation> | sitemap `<lastmod>`=服务端声明的每 URL 最后修改；RSS/Atom=新/更新条目流（Atom `atom:id` 稳定）；WebSub=hub 主动 push；IndexNow=源 push 变更 URL（密钥文件验权） | **定期主题搜索的便宜信号源**：能 push 就 push（WebSub/IndexNow/RSS/Atom），否则拉一个小文件 diff `lastmod`，整站回爬作兜底 |

**E.1 运行时 / 生成逻辑分离——成熟系统一致地把线画在同一处。** StormCrawler 把 **frontier 放在中心**（调度/优先级/礼貌/重试），
fetch/parse 降为只消费、只回报的流 bolt；Nutch 把 fetch/parse/index 做成固定爬环周围的**插件**；Frontera 把“爬取*策略*”对象
与可插拔存储/传输后端分离；Colly 把礼貌收敛成 collector 上的声明式 `LimitRule`，站点逻辑留在回调里。决定性的成品是
**URLFrontier**：它已发布*crawler 中立的 gRPC API*，恰好覆盖生成脚本不该自己实现的操作——`GetURLs`/`PutURLs`、按队列
`SetDelay`、`BlockQueueUntil`（尊重 `Retry-After`）、`SetActive`、stats。所以 G3 的“生成脚本声明能力 + 调用运行时”不是空想，
而是这一领域的收敛设计，URLFrontier 就是队列/去重/礼貌/限速那一片的现成契约。脚本声明*做什么*（一个 behavior、一次 parse、
一组目标能力），运行时拥有*怎么做*（队列、归一/去重、会话/代理/重试、限速、浏览器升级、artifact sink、调度、指标）。

**E.2 raw_capture=证据，以及便宜的新内容发现。** 归档侧给出另一半：**WARC**（不可变字节）裹进 **WACZ**（zip + CDX 索引 +
`pages/pages.jsonl`），由*独立*服务（**pywb**）回放，并与派生视图并存——正是 **ArchiveBox** 所做（一个 URL → WARC +
SingleFile + readability 文本 + JSON），也是 **Common Crawl** 在 PB 规模所做（WARC=证据；WET/WAT=派生的结构化/文本记录）。
G3 的模式：artifact sink 把 `raw_capture` *一次性*写成防篡改归档证据（WARC/WACZ 或 SingleFile 快照），“有用信息”是**另一条、
可重新派生的结构化记录**且指回该证据——绝不反过来。对**定期主题搜索**的演进，正确的 recrawl 策略是*最便宜优先的变更信号级联*
而非整站回爬：能 push 就订阅 **WebSub** hub、摄入 **IndexNow**/RSS/Atom（零延迟、近零成本）；否则*只拉一个小文件* sitemap，
diff `<lastmod>`（及 Atom `atom:updated`/`atom:id`）对比上次状态；只有信号变化的 URL 才归一、去重、入 frontier 抓取。整站回爬
退化为对“什么信号都不发布”的源的罕见兜底。**复用主线二 frontier 的候选学习与调度，不在 G3 新增 site-ai 调度器。**

> 本簇最优雅且最强相关的一条：**URLFrontier**——一个已发布、crawler 中立的 API，已枚举生成的站点脚本应当“调用运行时”而非
> 自己实现的队列/去重/礼貌/限速操作，是 G3 运行时契约最接近现成的蓝本。

---

### F. 与当前代码的对账（保持诚实 + 简化纪律）

下表对照 `src/webarchiver/site_ai/` 现状（2026-06-01 核），**同时校正前文“落地建议·近期”**——其中若干项其实已经落地。

> **2026-07 失效声明**：本表核对的是 GeneratedSpecV1 时代的代码，mainline-3 CLI-agent 重构后 `GeneratedSpecV1`、`ExtractionSpec.selector_artifacts`、`build_evaluation_repair_feedback()` 等符号已全部删除，下表“已存在”的判断随之失效，仅作历史保留。本研究对代码的两处**已验证落地影响**是：Kadoa 的“重生成 + 历史数据 diff 验收”→ `site_ai/kadoa_gate.py`；D 簇多页对齐理论（RoadRunner/EXALG 等）→ `site_ai/template_tree/` 归纳引擎。`discover_urls`/`receive_url` 分离在脚本层面已存在（`scripts/system/site_script_base.py`）。

| 概念 | 现状 | 说明（符号/位置） |
|---|---|---|
| `save_policy.useful_information` / `template_noise` / `evidence_requirements` / `raw_capture_policy` | **已存在** | `GeneratedSpecV1.save_policy`（`ai/generated_spec.py`），即第 7 节“只保存有用信息”的契约字段 |
| evaluation 计算模板噪声 / 可读性 | **已存在** | `benchmark_quality` 含 `max_template_noise_ratio`、`require_probably_readable`、`min_readability_score`、`expected_useful_text_digest`（`generated_workflow.py`） |
| `selector_artifacts`（primary/fallback/relocation_strategy/confidence_threshold/fingerprint） | **已存在** | `ExtractionSpec.selector_artifacts`（`generated_spec.py`） |
| `field_quality_expectations` / `incremental_cursor_field` | **已存在** | 字段级质量期望 + evidence_selectors；增量游标字段 |
| selector 漂移证据 + 三层 repair（spec / eval / drift） | **已存在但为“反馈式”** | `selector_relocation_evidence`（decision/field/similarity）+ `build_evaluation_repair_feedback()`；均为 compact feedback，**未自动 relocate/promote** |
| `content_view` 作为真正的管线产物 | **缺口（仅修复指令文本）** | 目前只在 `_save_policy_repair_directives()` 以 “reader-like main content” 文本出现；建议落成确定性 stage（见 C.1，用 Resiliparse 两次调用算比率） |
| `extract_records` vs `discover_links` 声明式分离 | **缺口** | 有 `collect_links` 能力，但 spec 未把“保存什么”和“继续抓什么”分成两个声明式产物（见第 5 节优雅模式） |
| `topic_profile` / approved_terms 注入 prompt | **缺口（留给 G4）** | `site_profile.capture_goals[]` 可放目标文本，但未把主题词过滤接进抽取/发现 |
| recrawl policy 状态机 | **缺口** | 无 recrawl 触发/状态机；建议按 E.2 信号级联实现，且复用主线二 frontier |
| 自动 selector 晋升/relocation | **缺口（有意保守）** | 漂移只产证据 + 喂修复，不自动改 active；符合“AI 修复须重进 trial 治理”的纪律 |

**据此修订“近期下一步”**（2026-07 注：第 1–3 条引用的 GeneratedSpecV1/selector_artifacts 结构已删除，作废；第 4 条 recrawl 信号级联**保留为明确远期目标**——利用 WebSub/IndexNow/sitemap lastmod 等站方信号驱动重抓，作为主线二 frontier 的候选来源，当前重访由 sweep 轮次语义承担——每轮对每条 `get_urls` 至少尝试一次，无信号驱动的定向重抓，`frontier_revisit_policy.py` 已删除，见 `docs/2026-07-10-get-post-split-and-sweep-frontier-design.md` §4）：

1. 把 `content_view` 落成确定性 stage（C.1）：对样本/试跑 capture 跑 Resiliparse 主内容 + `isProbablyReaderable()`，把
   `useful_content_ratio` / `template_noise_ratio` 作为真实计算值喂给已有的 `benchmark_quality` 评分，而不只当修复文本。
2. 在 `GeneratedSpecV1` 里把“保存什么 / 继续抓什么”显式拆成 `extract_records` 与 `discover_links` 两个声明（编译到现有
   `extract_structured` / `collect_links` 能力），为“定期主题搜索”铺路。
3. 用 D.2 的“LLM 提案 + 多页对齐验证”强化 `selector_artifacts` 的接受：用 2–3 个同类样本页对齐，判定候选 selector 命中的是
   恒定模板还是变化数据，再决定 primary/fallback；漂移仍只产证据、重进 trial。
4. recrawl/定期主题搜索按 E.2 的信号级联设计，作为主线二 frontier 的候选来源，G3 不自建调度。

---

### 维护状态与排除项（2026-06-01 核实）

- **活跃（可作实现/依赖参照）**：workflow-use、Stagehand、Skyvern、browser-use、Kadoa、Browse AI、import.io、
  GPT-Crawler、Octoparse、ParseHub、Resiliparse(1.0.3)、ReaderLM-v2、Jina Reader、Mozilla Readability、
  MarkItDown(0.1.6)、newspaper4k、Goose3、Browsertrix Crawler(v1.22)、pywb、Heritrix3、Nutch、
  StormCrawler(Apache TLP，2025-06 毕业)、URLFrontier、Colly、ArchiveBox、SingleFile、Common Crawl(CC-MAIN-2026-21)。
- **已停滞/不建议直接依赖（仅作概念或数据集参照）**：LaVague(2025-01 起停)、reworkd/tarsier(2024-11 起停)、
  autoscraper 库(2022)、boilerpipe/BoilerPy3(休眠)、dragnet(2019，仅作 benchmark 数据集)、web2text(研究代码)、
  newspaper3k(2020，用 newspaper4k 取代)、Frontera(成熟但低活跃，仅设计参照)、Portia(已弃用)。
- **排除（与 G1“生成程序而非每次实时 agent”路线冲突，或闭源无借鉴）**：Nimble（每次运行的实时浏览器 agent，正是主线三
  要避免的形态）、MultiOn（转 AGI-0 闭源）、Induced AI（无可靠 2026 信号）。

## 来源索引

- Crawl4AI docs: <https://docs.crawl4ai.com/>
- Firecrawl docs: <https://docs.firecrawl.dev/>
- Firecrawl GitHub: <https://github.com/mendableai/firecrawl>
- ScrapeGraphAI docs: <https://docs.scrapegraphai.com/introduction>
- AutoScraper paper: <https://arxiv.org/abs/2404.12753>
- WebLists / BardeenAgent paper: <https://arxiv.org/abs/2504.12682>
- Diffbot Extract docs: <https://docs.diffbot.com/reference/extract-introduction>
- Zyte API extract usage: <https://docs.zyte.com/zyte-api/usage/extract/index.html>
- Crawlee docs: <https://crawlee.dev/>
- Apify Actors docs: <https://docs.apify.com/platform/actors>
- Apify Schedules docs: <https://docs.apify.com/platform/schedules>
- Algolia Crawler overview: <https://www.algolia.com/doc/tools/crawler/getting-started/overview/>
- Scrapy docs: <https://docs.scrapy.org/>
- Trafilatura docs: <https://trafilatura.readthedocs.io/>

### 第二轮新增来源（2026-06-01 核实）

Agent 探索→程序→自愈：
- workflow-use (Browser Use 团队): <https://github.com/browser-use/workflow-use>
- Stagehand (Browserbase): <https://github.com/browserbase/stagehand> · 缓存说明 <https://www.browserbase.com/blog/stagehand-caching>
- Skyvern: <https://github.com/Skyvern-AI/skyvern>
- browser-use: <https://github.com/browser-use/browser-use>
- Mind2Web: <https://github.com/OSU-NLP-Group/Mind2Web>
- WebVoyager (arXiv 2401.13919): <https://arxiv.org/abs/2401.13919>
- SeeAct: <https://github.com/OSU-NLP-Group/SeeAct>

schema-first / 自愈 / 监控：
- Kadoa: <https://www.kadoa.com>
- Browse AI: <https://www.browse.ai>
- Bright Data Web Scraper: <https://brightdata.com/products/web-scraper>
- import.io: <https://www.import.io>
- autoscraper (库): <https://github.com/alirezamika/autoscraper>
- GPT-Crawler (BuilderIO): <https://github.com/BuilderIO/gpt-crawler>
- Octoparse: <https://www.octoparse.com> · ParseHub: <https://www.parsehub.com>
- McGill 工作论文 (Cohen & Hage-Youssef, 2025, *Generative AI for Data Scraping*)：直链未独立核实，来自 Kadoa 簇引用

内容层 / 去模板：
- Resiliparse: <https://github.com/chatnoir-eu/chatnoir-resiliparse> · <https://resiliparse.chatnoir.eu>
- ReaderLM-v2: <https://huggingface.co/jinaai/ReaderLM-v2> · <https://jina.ai/models/ReaderLM-v2/>
- Jina Reader: <https://github.com/jina-ai/reader> · <https://r.jina.ai/>
- Mozilla Readability: <https://github.com/mozilla/readability>
- Microsoft MarkItDown: <https://github.com/microsoft/markitdown>
- newspaper4k: <https://github.com/AndyTheFactory/newspaper4k>
- Goose3: <https://github.com/goose3/goose3>
- boilerpipe: <https://github.com/kohlschutter/boilerpipe> · dragnet: <https://github.com/dragnet-org/dragnet> · web2text: <https://github.com/dalab/web2text>

模板 vs 数据（学术）：
- Kushmerick 包装器归纳 (AIJ 2000): <https://www.sciencedirect.com/science/article/pii/S0004370299001009>
- RoadRunner (VLDB 2001): <https://www.vldb.org/conf/2001/P109.pdf>
- EXALG (SIGMOD 2003): <https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/extract.pdf> (DOI 10.1145/872757.872799)
- MDR (KDD 2003): DOI 10.1145/956750.956826
- DEPTA (WWW 2005): <https://www.cs.uic.edu/~liub/publications/www05-p516.pdf> (DOI 10.1145/1060745.1060761)
- FiVaTech (IEEE TKDE 2010): <https://ieeexplore.ieee.org/document/4815243/>
- CETR (WWW 2010, DOI 10.1145/1772690.1772789) · CETD (SIGIR 2011, DOI 10.1145/2009916.2009952)
- XPath Agent (arXiv 2502.15688): <https://arxiv.org/abs/2502.15688>
- NEXT-EVAL (arXiv 2505.17125): <https://arxiv.org/abs/2505.17125>

运行时 / 归档 / frontier / 变更发现：
- URLFrontier: <https://github.com/crawler-commons/url-frontier>
- StormCrawler (Apache): <https://stormcrawler.apache.org/>
- Apache Nutch: <https://github.com/apache/nutch>
- Frontera: <https://github.com/scrapinghub/frontera>
- Colly: <https://github.com/gocolly/colly>
- Browsertrix Crawler: <https://github.com/webrecorder/browsertrix-crawler>
- WACZ 1.1.1: <https://specs.webrecorder.net/wacz/1.1.1/> · pywb: <https://github.com/webrecorder/pywb>
- Heritrix 3: <https://github.com/internetarchive/heritrix3>
- ArchiveBox: <https://github.com/ArchiveBox/ArchiveBox> · SingleFile: <https://github.com/gildas-lormeau/SingleFile>
- Common Crawl: <https://commoncrawl.org/>
- Sitemaps: <https://www.sitemaps.org/protocol.html> · RSS: <https://www.rssboard.org/rss-specification> · Atom (RFC 4287): <https://www.rfc-editor.org/rfc/rfc4287.html> · WebSub: <https://www.w3.org/TR/websub/> · IndexNow: <https://www.indexnow.org/documentation>
