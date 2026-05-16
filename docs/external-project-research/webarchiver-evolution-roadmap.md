# WebArchiver 三条主线演进路线图

日期：2026-05-14

更新：2026-05-16 已确认下一阶段先做 Frontier 调度成熟化；落盘保存的信息由 AI 生成脚本或路由包决定；低风险调度学习可以自动生效，但必须保留可追加审查的事件记录。详见 `docs/2026-05-16-external-research-synthesis-and-decisions.md`。

关联调研目录：

- `docs/external-project-research/archivebox/`
- `docs/external-project-research/browsertrix-crawler/`
- `docs/external-project-research/heritrix3/`
- `docs/external-project-research/pywb/`
- `docs/external-project-research/scrapy/`
- `docs/external-project-research/apache-nutch/`
- `docs/external-project-research/apache-stormcrawler/`
- `docs/external-project-research/crawlee/`
- `docs/external-project-research/apify-platform/`
- `docs/external-project-research/crawl4ai/`
- `docs/external-project-research/firecrawl/`
- `docs/external-project-research/stagehand/`
- `docs/external-project-research/scrapegraphai/`
- `docs/external-project-research/airbyte/`
- `docs/external-project-research/zyte-api/`

## 1. 先说结论

WebArchiver 不应该收敛成下列任何一种单一路线：

- 纯 Wayback / WARC 工具
- 纯搜索引擎 crawler
- 纯 LLM 抓取平台
- 纯 agent 自动化框架

它真正有价值的地方，是把三条主线接成一个系统：

1. 先有可审计的归档证据。
2. 再有持续迭代、主题感知的 frontier。
3. 最后让 AI 在受控边界内生成和改进站点特化逻辑。

所以路线图的核心不是“补几个功能”，而是把这三条线之间的边界做硬。

## 2. 不变的架构立场

这份路线图默认继续遵守仓库主文档已经确定的方向：

- 继续保留 `render_view(capture_id)` 作为唯一渲染面。
- 继续保留 script-first / route-package-first 的站点特化能力。
- 继续保留 trial、review、promotion、rollback 这套治理链路。
- 不把所有领域抓取逻辑吸进平台内核。
- 不直接把平台改成“完全声明式、完全无代码”的系统。

真正要变的是三件事：

- 归档证据层要更强。
- frontier 调度层要更成熟。
- AI 生成物要从“Python 文件”逐步升级成“声明式 spec + 受控动作 IR + runtime”。

## 3. 总体优先级

建议按四个阶段推进，而不是三条线完全并行平均铺开。

### Phase 0：先补平台硬边界

这是全局最高优先级。

目标：

- 明确 URL state / attempt / crawl job 三层。
- 明确 raw evidence / replay interpretation / structured extraction 三层。
- 明确 generated spec / action plan / executable runtime 三层。

如果这三组边界不先立起来，后续继续加功能只会把复杂度埋得更深。

### Phase 1：把主线 2 先做扎实

第二优先级是 frontier。2026-05-16 已进一步确认：下一阶段实现优先级就是 Frontier 调度成熟化。

原因：

- 没有成熟 frontier，主线 1 的归档会变成无差别囤积。
- 没有成熟 frontier，主线 3 的学习也没有稳定反馈回路。
- 主题命中、优先级、recrawl、trap suppression，本质都依赖调度层。

### Phase 2：把主线 3 从“代码生成”升级到“受控生成”

第三优先级是 AI specialization。

原因：

- 当前仓库在这条线上已经有试跑、benchmark、capability policy，是很好的起点。
- 但如果继续以 unrestricted Python 为主要生成物，后面只会越来越难治理。

### Phase 3：把主线 1 做成真正可迁移、可回放、可验证的归档层

第四优先级不是“不重要”，而是它应建立在前两层已经稳定之后。

原因：

- 高保真 replay/export 很重要，但它更依赖清晰的 evidence model。
- 如果 frontier 和 generated specialization 不稳定，先把 replay 做满会浪费很多精力。

## 4. Phase 0：平台硬边界

### 4.1 URL 生命周期分层

参考来源：

- `apache-nutch/`
- `scrapy/`
- `apache-stormcrawler/`
- `apify-platform/`

目标边界：

- `urls`：规范化后的 URL 身份对象
- `topic_frontier_states`：当前单 topic frontier 的持久调度状态对象
- `frontier_attempt`：一次可调度尝试对象
- `crawl_job`：一次 crawl 运行/批次/策略对象

要解决的问题：

- 已完成第一步：`urls` 表保留 URL 身份与最新抓取摘要，单 topic frontier 的状态拆到 `topic_frontier_states`。
- 仍需继续把 topic scoring、active learning、host budget snapshot 和 crawl-job 级策略做成熟。

建议最先补的字段/概念：

- canonical url fingerprint
- discovery source / discovery lineage
- content signature
- last_success_at / last_failure_at
- revisit score
- suppress reason
- retire reason
- host budget snapshot
- selected strategy / crawl job id

### 4.2 证据层分层

参考来源：

- `archivebox/`
- `browsertrix-crawler/`
- `pywb/`

目标边界：

- raw evidence
- replay interpretation
- structured extraction
- operator-facing export package

不要再混的东西：

- 原始响应 artifact
- 供 replay 的解释层
- AI/规则提取出的结构化字段
- operator 想下载的便携包

建议：

- 保留现有 `capture_manifest.py` 路线。
- 继续把 `render_interpretation.py` 做成稳定中间层。
- 让 structured extraction 成为挂在证据上的派生层，而不是 capture 的唯一真相。

### 4.3 AI 生成物分层

参考来源：

- `airbyte/`
- `stagehand/`
- `firecrawl/`
- `zyte-api/`

目标边界：

- site profile / site spec
- extraction schema
- browser action IR
- executable adapter/runtime

当前问题：

- 现在虽然已经有 `extraction_schema` 和 `capability_policy`，但主输出仍然是 Python 脚本。

建议方向：

- 先让模型生成 site spec，而不是直接生成完整脚本。
- 再由平台把 spec 编译成：
  - requests capture plan
  - browser action plan
  - extraction plan
- 最后由受控 runtime 执行。

## 5. Phase 1：先把主线 2 做成熟

### 5.1 调度模型升级

参考来源：

- `scrapy/`
- `apache-nutch/`
- `crawlee/`
- `apify-platform/`

P0 目标：

- single-topic durable frontier state（已落地为 `topic_frontier_states`）
- durable frontier attempts（后续需要，不能和当前 state table 混为一个队列表）
- host/domain budget object
- retry / recrawl / revisit state
- duplicate / trap suppression
- BFS / DFS / best-first 作为显式策略对象

P1 目标：

- pause / resume crawl job
- stale lease reclaim
- strategy-specific queue projections
- branch yield metrics

P2 目标：

- learned scoring
- active learning
- cross-domain fairness / portfolio-level quotas

### 5.2 topic frontier 升级

参考来源：

- `crawl4ai/`
- `crawlee/`
- 搜索引擎公开 crawl-budget 资料

建议分三层做：

1. 规则层：
   - path heuristics
   - anchor/context features
   - site/category priors
   - trap penalties
2. 统计层：
   - host quality
   - branch yield
   - change likelihood
   - content duplication
3. 学习层：
   - 人工 topic review label
   - positive/negative term mining
   - uncertainty sampling
   - 重新训练 link/page relevance scorer

短期不要直接上大模型做每个链接判断。

更稳的路线是：

- 先让 topic review 提供高质量标签。
- 再把标签回灌到可解释 scorer。
- 最后再让模型只处理高不确定样本。

### 5.3 browser escalation

参考来源：

- Google JavaScript crawl 两阶段公开说明
- `browsertrix-crawler/`
- `crawlee/`

建议明确三种抓取层级：

1. requests-only
2. requests + selective render
3. browser-first

进入更贵层级的条件应由平台决定，不应由站点脚本随意决定：

- raw HTML 缺正文
- raw HTML 缺可发现链接
- JS-heavy 模式已命中
- topic gain 预期高
- 页面重要度高

## 6. Phase 2：把主线 3 从代码生成升级成受控生成

### 6.1 生成目标改造

参考来源：

- `airbyte/`
- `stagehand/`
- `firecrawl/`

建议把生成目标拆成四层：

1. site profile
   - 站点类型
   - 常见页面类型
   - 列表页/详情页模式
   - 分页和登录特征
2. route spec
   - 哪些 URL 模式进入哪类处理器
3. extraction spec
   - typed fields
   - key fields
   - required fields
   - quality expectations
4. action plan
   - navigate
   - click
   - wait
   - paginate
   - extract
   - enqueue

只有在这些层都不足以表达时，才退回到人工脚本。

### 6.2 运行时改造

参考来源：

- `stagehand/`
- `zyte-api/`
- `browsertrix-crawler/`

建议把 runtime capability 集合显式化：

- `requests_fetch`
- `browser_navigate`
- `browser_click`
- `browser_wait`
- `browser_scroll`
- `extract_text`
- `extract_structured`
- `collect_links`
- `emit_capture`
- `emit_discovered_url`

这样做的好处：

- capability policy 变得真正有意义。
- review 对象不再是大段 Python。
- benchmark 能对 capability 使用情况做审计。

### 6.3 学习闭环

参考来源：

- `crawl4ai/`
- `scrapegraphai/`
- 当前仓库已有 `generated_benchmarks`

建议把 learning loop 划成三段：

1. 生成前学习：
   - sample summaries
   - site structure signals
   - 历史 accepted spec
2. 试跑学习：
   - benchmark dataset 得分
   - field fill rate
   - worker failure patterns
   - capability misuse
3. 运行后学习：
   - operator review
   - downstream search quality
   - replay usefulness
   - topic yield

不要让“模型自己在线改脚本并直接生效”。

高风险生成物应该始终经过：

- regenerate spec
- trial
- compare against previous accepted version
- review/promotion

低风险的调度学习、scorer 参数、链接优先级、主题判断阈值、host/branch 质量分可以自动生效，但必须以 append-only 事件记录保留未审查状态，后续允许追加审查；已审查事件也允许再次审查。

## 7. Phase 3：把主线 1 做成真正的归档层

### 7.1 raw evidence 丰富化

参考来源：

- `archivebox/`
- `browsertrix-crawler/`

建议产物层次从当前基础上扩成：

- raw request/response artifacts
- normalized HTML snapshot
- single-file HTML
- screenshot
- PDF
- article text
- extracted structured fields
- WARC package
- 未来 WACZ package

不是每次都全量产出，而是让策略和站点类型决定产物矩阵。

### 7.2 replay / export 升级

参考来源：

- `pywb/`
- `browsertrix-crawler/`

P0：

- 补更强的 replay QA
- 完善 export-package 结构

P1：

- 引入更清晰的 replay rewrite layer
- content-type-aware rewrite

P2：

- 真正的 WACZ package
- bundle dependency tracking
- 可接 pywb/replayweb 风格工具的外部兼容层

### 7.3 归档与提取关系

这是主线 1 最容易走偏的地方。

2026-05-16 决策修正：本项目不强制所有站点默认完整保存原始响应。落盘保存的信息由 AI 生成脚本或受治理路由包决定；AI 可以根据目标结构化信息建立新表。

原则应该是：

- 平台提供保存原始响应、截图、正文、结构化字段、WARC/WACZ 等能力。
- 脚本负责决定当前站点和主题需要保存哪些信息。
- 如果脚本选择保存原始证据，结构化提取失败不能改写原始证据。
- 如果脚本选择只保存结构化信息和必要证明材料，平台仍必须记录脚本版本、schema、lineage、审计事件和复审状态。

## 8. 四个最该立刻启动的子项目

如果现在就要开始下一轮实现，我建议按这个顺序开工。

### 子项目 A：Frontier 状态模型重构

优先级：最高

范围：

- URL state
- frontier attempt
- crawl job
- host budget
- stale lease / resume

借鉴重点：

- `scrapy/`
- `apache-nutch/`
- `crawlee/`
- `apify-platform/`

### 子项目 B：Generated Spec v1

优先级：很高

范围：

- site profile schema
- route spec schema
- extraction spec schema
- capability policy 扩展
- Python 脚本从主生成物降级为 fallback

借鉴重点：

- `airbyte/`
- `stagehand/`
- `firecrawl/`

### 子项目 C：Replay Interpretation v2

优先级：高

范围：

- replay interpretation layer 强化
- replay QA 强化
- export package 完整化

借鉴重点：

- `pywb/`
- `browsertrix-crawler/`
- `archivebox/`

### 子项目 D：Topic Learning Loop

优先级：高

范围：

- topic review label ingestion
- uncertainty queue
- scorer retraining/export
- topic frontier diagnostics

借鉴重点：

- 搜索引擎公开 crawl-budget 思路
- `crawl4ai/`
- `crawlee/`

## 9. 不建议现在就做的事

### 9.1 不建议先做“全站大而全归档格式兼容”

原因：

- 如果 frontier 还不稳，采再多也只是在囤噪声。

### 9.2 不建议先做“完全自动 online self-modifying crawler”

原因：

- 当前仓库最有价值的恰恰是治理边界。
- 直接让模型在线修改可执行代码，会把这个优势抹掉。

### 9.3 不建议把 route package 全部替换成纯 DSL

原因：

- 复杂站点永远会有 DSL 覆盖不到的边角。
- 正确做法是让 DSL/spec 覆盖 80%，手写脚本处理剩余 20%。

## 10. 最终目标形态

如果这条路线走通，WebArchiver 的最终形态应当是：

- 底层是可迁移、可回放、可验证的归档证据层。
- 中层是主题感知、策略可配、可恢复的 frontier 调度层。
- 上层是可审核、可试跑、可晋升的 AI 站点特化层。

换句话说：

- ArchiveBox/Browsertrix/pywb 负责告诉我们证据层应该长什么样。
- Scrapy/Nutch/Crawlee/StormCrawler 负责告诉我们调度层应该长什么样。
- Airbyte/Stagehand/Crawl4AI/Firecrawl 负责告诉我们 AI 特化层应该长什么样。

WebArchiver 的竞争力，不在于复制其中任何一个，而在于把三层真正接起来。
