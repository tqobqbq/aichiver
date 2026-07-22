# URL Discovery Filtering and Topic Frontier Ranking

最后更新：2026-05-31

> **2026-07 取代注**：本报告是 g2 fast-feedback 定稿方案的思想前身；核心建议（入库前过滤、双目标规则分、hashed FTRL、每页一条加权训练样本、0-100 钳制、不建边表）均已落地。与 `docs/g2-fast-feedback-frontier-plan.md` 冲突处**以后者为准**，主要包括：`topic_frontier_states`/`frontier_attempts` 两表已删除（现由 `get_urls` 单表承载 frontier 事实，模型持久化为单个 WAFT 文件而非 `topic_scorer_versions.weights_json`）；robots/politeness 准入门已删除；每页 top-K 桶准入被概率带准入取代；结构化 Thompson 探索与 propensity/off-policy 评估未建、被概率准入取代。**2026-07-11 追加**：scorer 版本机制整体删除（`topic_scorer_versions` 表 + `topic_scorer_training.py` 训练/激活链路 + `/api/topic-review/scorer-versions*` 路由），规则权重/阈值回归代码常量；`urls` 单表进一步拆为 `get_urls`/`post_urls` 并去除 `state` 状态机（`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md`）。下文相关表述按写作原样保留。

> **2026-07-20 追加取代注**：文中的 URL lexical、path signature、
> domain/path prior、apex/host arm 和 URL-derived hard/soft relevance 建议
> 不再属于主题学习契约。现行相关性及 term mining 均只使用可见 DOM/文本
> 与页面正文，详见 `docs/2026-07-20-visible-dom-topic-learning-design.md`；
> 下文相关内容仅用于追溯早期方案。

## 目的

本文记录外部成熟爬虫、搜索产品和 focused crawling 研究中，如何从一个网页发现的大量 URL 中过滤无用 URL，并优先筛选主题相关或有助于发现更多主题相关页面的 URL。结论面向 WebArchiver 当时架构：避免保存全量 URL 边，优先在发现阶段过滤和评分，只把值得进入 frontier 的候选 URL 落库（写作时为 `topic_frontier_states`，现为 `urls` 单表）。

本文中的“无用 URL”包括：

- 明显不可抓取或低价值：非 HTTP、静态资源、登录/登出、搜索结果页、日历陷阱、无限参数组合、空结果页。
- 重复或近似重复：fragment、跟踪参数、排序/筛选参数、session id、canonical 变体、分页陷阱。
- 对主题无贡献：锚文本、周边文本、URL token、来源页主题信号都弱，且不是高价值导航/桥接页。
- 成本过高：需要渲染、请求失败率高、域名预算已满、robots/politeness 限制、重复内容率高。

## 外部成熟方案速览

| 系统或来源 | 强相关机制 | 对 WebArchiver 的启发 |
| --- | --- | --- |
| Scrapy `LinkExtractor` | 支持 `allow`、`deny`、`allow_domains`、`deny_domains`、`deny_extensions`、`restrict_xpaths`、`restrict_css`、`restrict_text`、`process_value` 和 `unique`。它把“从页面提取哪些链接”作为第一层过滤。来源：[Scrapy Link Extractors](https://docs.scrapy.org/en/master/topics/link-extractors.html)。 | 在 HTML 抽链后立即按域、路径、扩展名、DOM 区域、锚文本过滤；不要先把所有链接入库。 |
| Heritrix 3 | 用 `DecideRules` 组合 crawl scope，每条规则返回 `ACCEPT`、`REJECT` 或 `PASS`；前线还包含 politeness、retry、bandwidth、是否从 404 页抽链等配置。来源：[Heritrix configuring jobs](https://heritrix.readthedocs.io/en/latest/configuring-jobs.html)。 | 把硬过滤做成可解释的规则链，记录每个候选 URL 被接受或拒绝的原因；域级礼貌和重试策略不需要边表。 |
| Apache Nutch | `regex-urlfilter.txt` 负责限制要抓取的 URL；`ScoringFilter` 可以在注入、生成 fetchlist、索引等阶段调整分数；`Generator` 选择 top scoring pages；`dedup` 可按 digest 标记重复，并用 score、fetchTime、HTTPS、URL 长度等启发式保留代表页。来源：[Nutch tutorial](https://cwiki.apache.org/confluence/display/NUTCH/NutchTutorial)、[Nutch scoring](https://cwiki.apache.org/confluence/display/NUTCH/NutchScoring)。 | URL 过滤、URL 状态、调度评分、内容去重应分层；最终 fetchlist 只取 top N，而不是保存所有发现关系。 |
| Apache StormCrawler | URL Filters 在调度前接受、拒绝或修改 URL，用来防止 frontier explosion；内置 basic filters 处理 URL 长度、重复 path segments、anchor removal、query cleanup；状态流将 `DISCOVERED`、`FETCH_ERROR`、`ERROR`、`FETCHED` 等反馈给持久层，Scheduler 计算下一次抓取时间。来源：[StormCrawler docs](https://stormcrawler.apache.org/docs/3.5.1/index.html)。 | 发现 URL 应先经过 normalization/filter，再进入 frontier；fetch/parse 结果通过状态流更新 URL 状态即可。 |
| Frontera | 把 crawl frontier 明确定义为决定“下一步抓什么、优先级、重访频率”的组件；自定义 crawling strategy 可以在 `links_extracted` 中过滤链接并 `schedule(request, score)`；分布式模式由 strategy workers 评分，DB workers 存 metadata/scores/states，queue 是 priority queue。来源：[Frontera overview](https://frontera.readthedocs.io/en/latest/topics/overview.html)、[custom strategy](https://frontera.readthedocs.io/en/latest/topics/custom_crawling_strategy.html)、[architecture](https://frontera.readthedocs.io/en/latest/topics/architecture.html)、[backends](https://frontera.readthedocs.io/en/latest/topics/frontier-backends.html)。 | 把调度策略做成独立、可替换、可 shadow-evaluate 的 scorer；只存 URL state 和 score，不存所有 source-target 边。 |
| Algolia Crawler | 默认按 `pathsToMatch`、`fileTypesToMatch`、`exclusionPatterns` 入队；也允许自定义 `linkExtractor`，在每个抓过的页面返回要入队的 URL 列表。来源：[Algolia linkExtractor](https://www.algolia.com/doc/tools/crawler/apis/configuration/link-extractor)。 | 商业产品也把“从页面返回哪些待抓链接”暴露为首要扩展点；WebArchiver 应把候选过滤做成正式接口。 |
| Google Search Central | 对大站强调 crawl budget；faceted navigation 会制造几乎无限 URL 空间并拖慢有用 URL 发现；建议阻止无价值 facet URL crawling，或保证参数顺序、无重复 filters、空结果返回 404。来源：[crawl budget](https://developers.google.com/crawling/docs/crawl-budget)、[faceted navigation](https://developers.google.com/crawling/docs/faceted-navigation)、[URL structure](https://developers.google.com/search/docs/crawling-indexing/url-structure)。 | 查询参数、facet、排序、session、重复路径是首要陷阱；这些应硬过滤或降权，且在入库前处理。 |
| Mercator | 大规模爬虫使用 pluggable URL filter，在 URL 加入 frontier 之前判断是否 crawl；内置过滤可按 domain、prefix、protocol 组合；frontier 用 per-worker FIFO subqueues 和 canonical host 分配来保持 politeness。来源：[Google Research: Mercator](https://research.google/pubs/mercator-a-scalable-extensible-web-crawler/)。 | 可插拔 URL filter 是经典大规模 crawler 组件；politeness 用 host 分区解决，不依赖边表。 |
| BUbiNG | 开源分布式 crawler，强调高吞吐、严格 host/IP politeness、线性扩展。来源：[BUbiNG paper](https://arxiv.org/abs/1601.06919)。 | 大规模抓取的核心是 frontier、去重、分片、礼貌和吞吐，而不是保存全量链接图。 |
| Focused Crawler 研究 | Chakrabarti 等提出 focused crawler：用示例文档定义主题，选择性寻找相关页面；早期 Fish/Shark 类策略使用相关性信号优先扩展链接。来源：[IBM Research focused crawling](https://research.ibm.com/publications/focused-crawling-a-new-approach-to-topic-specific-web-resource-discovery)、[paper PDF](https://www.cse.iitb.ac.in/~soumen/doc/www1999f/pdf/prelim.pdf)。 | 主题 frontier 应优先学习“哪些链接值得抓”，不需要先抓完整站点。 |
| Context Graphs | 通过学习目标页面附近的上下文图，找到距离目标页若干跳的“桥接页”。来源：[Focused Crawling Using Context Graphs](https://vldb.org/conf/2000/P527.pdf)。 | 只靠当前链接锚文本可能错过桥接页；应给 listing/tag/author/archive/home 等“可能导向主题页”的页面保留探索预算。 |
| Microsoft quality focused crawling | 在 depression 主题实验中，link anchor context 可以预测主题相关性；结合 source-page relevance feedback 进一步改善；质量信号不能仅靠 anchor context，需从少量训练数据学高质量内容词。来源：[Microsoft Research CIKM 2005 PDF](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/tang_cikm05.pdf)。 | 用“主题相关 + 信息质量/结构化产出”作为 reward，比只看 topic keyword 更适合 WebArchiver。 |
| Vowpal Wabbit / contextual bandits | Contextual bandit 反复观察 context、选择 action，只观察被选 action 的 reward；适合动态环境和探索/利用权衡。VW 支持 `--cb`、`--cb_explore`、`--cb_explore_adf`，并用 feature hashing 把任意字符串特征映射到固定大小权重向量。来源：[VW contextual bandits](https://vowpalwabbit.org/docs/vowpal_wabbit/python/latest/tutorials/python_Contextual_bandits_and_Vowpal_Wabbit.html)、[Vowpal Wabbit GitHub](https://github.com/VowpalWabbit/vowpal_wabbit)、[Microsoft Research blog](https://www.microsoft.com/en-us/research/blog/real-world-interactive-learning-cusp-enabling-new-class-applications/)。 | 从每页发现的一批 URL 中选 top K 抓取，本质上适合 contextual bandit 或在线 learning-to-rank；feature hashing 使模型大小由 `2^b` 决定，而不是由 URL/host/token 数决定。 |
| River | Python 在线机器学习库，支持 incremental `learn_one` / `predict_one`、在线 preprocessing、线性模型、bandit/metrics；适合流式数据逐条更新。来源：[River docs](https://riverml.xyz/)。 | 如果不想引入 VW 二进制依赖，River 可实现纯 Python/轻依赖在线 logistic/FTRL/Passive-Aggressive；训练样本来自 `frontier_attempts`，模型序列化到 `topic_scorer_versions`。 |
| Google canonicalization / duplicate clustering | Google 把 canonical 选择视为多信号判断：redirect、sitemap、`rel=canonical`、协议偏好、内容相似性；重点是把重复内容聚成 canonical 代表，而不是追踪所有 URL 变体边。来源：[Google canonicalization](https://developers.google.com/search/docs/crawling-indexing/canonicalization)。 | 先用内容 fingerprint / canonical key collapse 重复 URL，降低 frontier 基数；`rel=canonical` 是 hint，不是硬规则。 |
| Bing crawl control / update frequency | Bing 强调根据页面/页面类别的实际变更频率调整重抓，而不是固定间隔；可区分有意义变更和模板/版权年等无意义变更。来源：[Bing crawl control](https://www.bing.com/webmasters/help/crawl-control-55a30303)。 | 重访调度可只保存 per-URL 或 per-class 指数平滑变更率，不保存完整历史；对静态类页面大幅降频，节省 crawl budget。 |
| Common Crawl CDX / columnar index / SURT | Common Crawl 暴露 CDX URL index 和 columnar index，用 URL 规范化排序(SURT 风格)支持前缀/范围查询和批量过滤；分析优先查索引而不是扫 WARC。来源：[Common Crawl index](https://index.commoncrawl.org/)。 | 对 WebArchiver 来说，URL/metadata 索引比边表重要；如果未来做大规模分析，应构建紧凑列式 URL-state 导出，而不是 materialized link graph。 |

## 非机器学习方法

### 1. 分层过滤流水线

成熟系统都避免“一发现就全量入库”。推荐流水线：

```text
HTML response
  -> extract raw links
  -> URL normalization
  -> hard reject rules
  -> duplicate/canonical check
  -> feature extraction
  -> rule score / ML score
  -> per-page top K + exploration sample
  -> upsert URL + topic_frontier_state
```

关键点是：在 `ingest_discovered_url()` 之前就做过滤。对于 10^11 URL 和可能 10^14 发现关系，任何“先入库再清理”的设计都会把存储、索引、WAL、VACUUM 和备份成本推爆。

### 2. URL normalization 和 canonical key

推荐规则：

- 只接受 `http` 和 `https`。
- 移除 fragment。
- host lowercase，默认端口归一化。
- 对 query 参数排序，并删除明显 tracking 参数：`utm_*`、`fbclid`、`gclid`、`yclid`、`mc_cid`、`ref`、`spm` 等。
- 对 session 参数降权或删除：`sid`、`session`、`phpsessid`、`jsessionid`。
- 对重复 path segments、超长 URL、超多 query values 直接拒绝。
- 对 canonical URL 做 duplicate cluster key。若已存在同 canonical key 的候选，只更新更高分和更好 evidence。

Google 对 canonical 的建议是把重复页面信号集中到代表 URL，并避免把 crawl time 浪费在重复版本上；这和 WebArchiver 的 `canonical_frontier_key` 思路一致。

### 3. 硬拒绝规则

建议默认拒绝：

- 非 HTML 资源：图片、字体、CSS、JS、压缩包、视频、常见二进制扩展。PDF 可按 topic profile 单独配置，不应默认进入页面发现 frontier。
- 登录/账号/购物车/会话：`/login`、`/logout`、`/signin`、`/signup`、`/account`、`/cart`、`/checkout`、`/auth`。
- 搜索和无限参数：`/search`、`?q=`、`?query=`、`?sort=`、`?filter=`、多 facet 参数组合。
- 日历和时间陷阱：`/calendar`、`/date/`、大量年月日路径组合。
- 打印/分享/嵌入副本：`/print`、`/share`、`/embed`，除非 topic profile 明确需要。
- 空结果组合：发现页面自身或历史抓取显示该 path/query pattern 高频 404、soft 404、重复内容。
- `rel=nofollow`：默认降权；在 hard-focus 模式下可拒绝。

这些规则要输出结构化 reason，例如：

```json
{
  "decision": "reject",
  "reason": "query-trap",
  "url_hash": "..."
}
```

不要记录原始被拒 URL 的全量列表。只保留计数、reason 分布、少量采样用于调试。

### 4. DOM 区域和链接上下文

Scrapy 的 `restrict_xpaths` / `restrict_css` 和 WebArchiver 当前 `dom_region` 思路一致。推荐按区域赋权：

| 区域 | 默认处理 |
| --- | --- |
| `main`, `article` | 加权，尤其 anchor/surrounding text 命中主题时。 |
| `nav`, `menu`, `breadcrumb` | 保留少量桥接预算，避免整站导航爆炸。 |
| `footer`, `aside`, `sidebar`, `related` | 降权；若 anchor 明确命中主题可进入。 |
| `comment`, `ugc` | 默认降权；可通过 topic profile 允许论坛/评论场景。 |
| hidden/script-generated | 默认拒绝，除非 Playwright network policy 标记为 crawl candidate。 |

### 5. 主题相关规则评分

非 ML 的 score 可以先使用可解释线性加权：

```text
topic_score =
  anchor_topic_match
  + surrounding_text_match
  + url_token_match
  + approved_term_match
  + source_page_topic_bonus
  + main_region_bonus
  + likely_content_path_bonus
  - boilerplate_penalty
  - negative_term_penalty
  - trap_penalty
```

这已经接近当前 `topic_link_scorer`。建议扩展两类分数：

- `relevance_score`：目标 URL 本身很可能主题相关。
- `discovery_score`：目标 URL 可能不是最终主题页，但可能发现更多主题页，例如 topic/listing/tag/author/archive/home/forum index。

最终调度分数：

```text
priority_score =
  0.55 * relevance_score
  + 0.20 * discovery_score
  + 0.10 * source_page_topic_score
  + 0.10 * novelty_or_uncertainty
  + 0.05 * freshness_hint
  - cost_penalty
  - duplicate_penalty
  - failure_penalty
```

### 6. 桥接页保留策略

Focused crawling 的难点是：有些主题页要经过一两跳“弱相关页面”才能到达。Context Graphs 的启发是保留有限桥接预算。

建议按每个 source page 分桶选择：

```text
selected = top_relevance_links[:R]
         + top_discovery_links[:D]
         + uncertain_reservoir_sample[:E]
```

默认可以是：

- `R = 300`：强相关候选。
- `D = 100`：listing/tag/author/archive/home 等桥接候选。
- `E = 20`：高不确定但成本低的探索候选。

总上限不要超过当前页面发现候选的硬上限，例如 500。这个上限应在入库前执行。

### 7. 聚合统计替代边表

如果需要“哪个 host/path 产出高”这类图信号，不需要保存 `source_url_id -> target_url_id` 边。可使用小得多的聚合：

```text
host_key -> observed_count, selected_count, relevant_hit_count, saved_record_count, duplicate_count
path_signature -> same counters
domain + link_region -> same counters
```

这些聚合可从 `frontier_attempts.result_json`、`topic_frontier_states.metadata_json` 和已有 domain counters 重建或周期性生成。对于 10^14 边规模，**首选 SpaceSaving / Misra-Gries heavy hitters、per-domain/path running counters、HyperLogLog distinct estimates 和离线抽样**；Count-Min Sketch 只适合已明确误差预算的粗粒度桶。原因是 Count-Min 的误差上界是 `ε * stream_total`，如果 stream_total 近 10^14，`ε=0.001` 的加性误差就是 10^11，远大于大多数 URL 的真实入度。不要用一个小 Count-Min Sketch 假装可以精确替代 per-URL link graph。

## 机器学习方法

### 1. 离线监督分类器

目标：在抓取前预测候选 URL 抓取后是否会产生主题相关页面或有价值信息。

标签来源：

- 人工 `topic_page_labels`。
- 抓取后内容分类结果：主题命中、结构化字段命中、保存记录数、身份摘要数。
- 负例：终端 HTTP、重复内容、低内容、trap、抓取后无主题信号。

特征：

| 类别 | 示例 |
| --- | --- |
| URL lexical | path tokens、query keys、URL length、path depth、file extension、数字比例、重复 segment。 |
| Link context | anchor text、surrounding text、DOM region、rel、link tag/attr。 |
| Source page | source topic score、source page type、source saved records、source success/failure history。 |
| Domain/path | host prior yield、path_signature yield、domain status、robots/politeness cost。 |
| Crawl cost | render required、historical latency、failure rate、MIME expectation。 |
| Novelty | canonical duplicate cluster、seen count、last success age。 |

模型优先级：

1. Logistic Regression / FTRL：可解释、在线更新、存储小。
2. Linear SVM 或 Passive-Aggressive：适合高维稀疏文本特征。
3. GBDT / LightGBM：离线效果强，但在线更新弱，模型解释和部署稍重。
4. Tiny neural model：不推荐作为第一版，除非已有大量标签和严格评估。

落地建议：先做线性模型。每个特征都能进入 `score_breakdown_json` 或 `metadata_json.topic_feature_log`，便于审计。

### 1.1 轻量在线模型的存储边界

高质量、低存储、推理快的第一优先级不是深度模型，而是**稀疏线性模型 + 特征哈希 + 在线更新**：

```text
x = hash_features(candidate_url, anchor, surrounding_text, source_page, domain, path_signature)
score = sigmoid(w · x)
w <- online_update(w, x, reward)
```

关键性质：

- **固定模型大小**：Vowpal Wabbit 的 feature hashing 将任意字符串特征用 hash 映射到 `2^b` 槽位；模型大小由 `b` 决定，而不是由 URL、host、path token 的数量决定。例如 `b=22` 约 419 万维，float32 权重约 16 MB；即使再加 AdaGrad/FTRL 辅助状态，也通常是几十 MB 级，而不是随 10^11 URL 增长。
- **不需要词表**：不保存 `token -> feature_id` 字典；URL token、query key、DOM region、path_signature、domain bucket 都可以直接 hash。
- **单条样本更新**：训练样本从 `frontier_attempts` 流式读出，处理后丢弃；只保留当前权重向量和少量评估摘要。
- **推理很快**：每个候选只提取几十到几百个稀疏特征，计算 `w·x` 是 O(nnz)，适合在 `ingest_discovered_url()` 前对每页几百到几千候选做 top-K。

推荐第一版模型：

| 模型 | 适用 | 存储 | 推理 | 备注 |
| --- | --- | --- | --- | --- |
| Logistic Regression + hashing | URL 是否主题相关/有价值 | `2^b` 权重 | O(nnz) | 最推荐；可解释、稳、易部署。 |
| FTRL-Proximal | 稀疏高维、类别特征多 | 权重 + 累积梯度 | O(nnz) | 适合在线广告/CTR 类场景；可自然产生稀疏权重。 |
| Passive-Aggressive | 快速适应 drift | 权重 | O(nnz) | 对新 topic profile 或站点变化响应快，但需保守学习率。 |
| LinUCB / Linear Thompson | 需要不确定性驱动探索 | `d×d` 或低秩统计量 | O(d²) 或 O(dr) | 只有当 d 很小或低秩化后才适合热路径。 |
| GBDT/LightGBM | 离线高精度 rerank | 树模型 MB 级 | O(num_trees × depth) | 不适合频繁在线增量学习，可作为慢速 shadow evaluator。 |
| Tiny transformer/embedding | 语义强但成本高 | MB-百 MB | 慢 | 不建议热路径；可离线给少量候选或人工标注候选打辅助分。 |

**存储原则**：模型参数可以持久化到 `topic_scorer_versions.weights_json` / `metadata_json` 或一个紧凑二进制 artifact；不要引入训练事件表、候选表或词表表。训练数据从已有 `frontier_attempts`、`topic_page_labels` 和 `topic_frontier_states` 派生。

### 2. 在线 learning-to-rank

目标：每次从候选集合里排序，不只预测单个 URL 是否相关。

训练样本：

```text
query/context = source page + topic profile + crawl run state
documents/actions = discovered candidate URLs
label/reward = fetched result quality
```

reward 建议：

```text
reward =
  1.0 * topic_relevant
  + 0.5 * saved_information_hit
  + 0.3 * structured_field_count_bucket
  + 0.2 * discovered_relevant_children
  - 0.4 * duplicate
  - 0.3 * fetch_failure
  - 0.2 * high_cost_render_without_value
```

这比“页面是否包含关键词”更贴合 WebArchiver，因为项目目标不只是抓到相关文本，还包括归档、可回放、结构化提取和继续发现。

在线 LTR 文献给出的关键启发不是“存更多日志”，而是**把历史压缩成充分统计量**：

- LinUCB / Linear Thompson Sampling 类方法只需要保存协方差矩阵 `V` 和 reward 加权向量 `b`，每次反馈做增量更新；不需要保存完整交互历史。
- 对排序场景，Position-Based Model 可以把观测反馈分解成 `examination(position) × relevance(candidate)`，避免把“排在前面所以更容易被选/点击”误当成候选更好。
- PDGD / IPW / DLA 等 unbiased online LTR 方法都依赖 propensity 或 position-bias 估计。映射到 crawler 时，必须记录每次选择策略的 `selection_probability`、候选在候选集中的 rank、候选集摘要和行为策略版本；否则只能做 supervised replay，不能宣称 off-policy/counterfactual 评估。

对 WebArchiver 的约束：

- 第一版不要做复杂 listwise neural LTR。因为当前 `frontier_decision_audit` 的 action probability 语义若不完整，off-policy 评价会偏。
- 可以做**pointwise expected reward scorer**：每个候选预测 `expected_reward`，再按 score 排序。它简单、推理快、能从已有 attempts/labels 训练。
- 如果后续要做 unbiased LTR，先补日志字段：`behavior_policy_id`、`selection_probability`、`candidate_set_hash_prefix`、`candidate_rank`、`candidate_feature_hashes`，且只记录被选候选和候选集摘要，不持久化完整未选集合。

### 3. Contextual bandit

适合场景：每页发现很多 URL，但只抓其中少量；未抓 URL 的真实 reward 不可见。

VW 的 contextual bandit 定义与本问题高度匹配：系统观察 context，选择 action，只收到被选 action 的 reward。对于候选 URL 数量变化的场景，`--cb_explore_adf` 这类 action-dependent features 模式更贴近“每页候选集合不同”的现实。

WebArchiver 中的映射：

| Bandit 概念 | WebArchiver |
| --- | --- |
| context | topic profile、source page features、domain state、crawl budget。 |
| action | 某个候选 URL 或候选 URL 分桶。 |
| probability | 探索策略选择该 URL 的概率。 |
| reward | 抓取后的主题命中、结构化产出、发现收益、失败/重复惩罚。 |

注意事项：

- 必须记录选择概率，否则后续 off-policy 评估不可靠。
- 初期用 epsilon-greedy 或 Thompson sampling，探索比例保守，例如 2%-5%。
- 不要把每个未选 URL 都持久化；只记录候选集合的摘要和被选 URL 的训练事件。

轻量可选策略：

| 策略 | 优点 | 缺点 | WebArchiver 建议 |
| --- | --- | --- | --- |
| ε-greedy | 实现最简单；只需随机把少量候选放入探索桶。 | 固定 ε 会在高风险页面浪费预算。 | Phase 1 可用，ε=0.02-0.05。 |
| Risk-aware ε-greedy | ε 随上下文风险变化；低风险页面多探索，高风险/高成本页面少探索。 | 需要定义 risk，例如渲染成本、域预算、历史失败率。 | 很适合 crawler：`risk = cost_penalty + failure_rate + domain_budget_pressure`。 |
| Thompson Sampling | 探索自然来自后验不确定性；实现可用 Beta/Gaussian running stats。 | 若按 URL 建 arm 会爆炸。 | 按结构 arm：`apex_domain_hash + path_class + topic_bucket`，不是按 URL。 |
| LinUCB | 有理论保证，可显式使用 feature uncertainty。 | 标准实现要 `d×d` 矩阵；d 大时热路径重。 | 只适合小维手工特征或低秩近似，不作为第一版。 |
| VW `--cb_explore_adf` | 适合每页候选集合大小变化；工业级在线学习。 | 引入额外依赖，日志必须严格包含 probability/reward。 | 当本地纯 Python 方案稳定后再考虑。 |

**推荐的在线学习形态**：先用规则 + ε 探索收集 unbiased-ish 数据；再升级为结构化 Thompson bandit。arm 不要是 URL，而是有限结构桶：

```text
arm = hash(apex_domain_id, path_class, topic_bucket, dom_region_bucket)
state[arm] = alpha, beta, last_updated_at
sampled_yield = Beta(alpha, beta).sample()
priority_score = rule_score + exploration_weight * sampled_yield
```

这样模型随系统运行持续学习，但存储是 O(number_of_active_arms)，远小于 URL 数，更远小于 URL pair 数。

### 4. 主动学习

WebArchiver 已有 `TopicLearningService.select_topic_active_learning_candidates()` 的方向。建议主动学习优先选：

- 高不确定、高潜在收益的 frontier candidates。
- 规则模型和 ML 模型分歧大的候选。
- 高频 path_signature 但标签稀少的候选。
- 对当前 topic profile 负词/正词边界有帮助的候选。

主动学习不需要 review queue 表。候选可以从 `topic_frontier_states` 实时查询，人工标签写入 `topic_page_labels`。

### 5. 桥接页模型

普通相关性分类器会偏向直接主题页，可能错过“下一跳才命中”的页面。可以单独训练 `discovery_yield_score`：

```text
label = 1 if crawling this URL later discovered relevant descendants
features = URL/path/source/link-region/domain/path-signature
```

这类模型适合识别：

- forum board -> thread
- tag page -> article
- author page -> posts
- archive page -> historical content
- search/listing page -> item pages

### 6. 语义模型和 embedding 的位置

语义模型可以提高召回，但不适合作为发现阶段热路径的第一判断。原因：

- 从 URL/anchor/surrounding text 到 embedding 的成本明显高于规则/线性模型。
- 热路径每页可能有数百到数千候选，全部跑 embedding 会把 CPU/GPU 成本推高。
- 大模型 embedding 会引入模型 artifact、版本、批处理和缓存复杂度，不符合当前简化目标。

合理位置：

1. **离线/低频**：对人工 active learning 候选、模型分歧候选、重要 seed 周边页面做 embedding 辅助。
2. **小模型 rerank**：只对规则/线性模型筛出的 top 50 或 top 100 做语义 rerank。
3. **topic profile 扩展**：用 embedding 找 approved_terms/aliases 的候选，再人工审核写入 topic profile；不要把 embedding 向量按 URL 大规模落库。

若必须在线使用，建议只把 embedding 作为**短期进程内缓存**或小批量异步特征，不进入 `topic_frontier_states` 大 JSON，不建向量表。

### 7. 轻量模型对比和推荐顺序

| 优先级 | 方法 | 是否机器学习 | 推理速度 | 持续学习 | 存储增长 | 推荐用途 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Hard filters + canonical dedupe | 否 | 极快 | 规则迭代 | O(规则) | 必做第一层；挡掉 60%-95% 噪声。 |
| 2 | Rule relevance/discovery scorer | 否 | 极快 | 人工调权 | O(规则) | 初始高精度、可解释 baseline。 |
| 3 | Hashed online logistic/FTRL | 是 | 快 O(nnz) | 是 | O(2^b) | 第一版 ML；主题相关/价值预测。 |
| 4 | Structural Thompson bandit | 是 | 快 O(1) | 是 | O(active arms) | 探索/发现收益学习；不要按 URL 建 arm。 |
| 5 | Pointwise LTR expected reward | 是 | 快-中 | 批量/在线 | O(model) | 用 attempts/labels 学综合 reward。 |
| 6 | LinUCB/Linear TS | 是 | 中 | 是 | O(d²) 或 O(dr) | 小维特征、需要 uncertainty 时使用。 |
| 7 | Embedding/tiny neural rerank | 是 | 慢 | 批量 | O(model/cache) | 只 rerank top-N 或辅助标注。 |
| 禁用 | 全量 URL-pair graph/PageRank | 可算 ML/图算法 | 慢 | 难 | O(edges) | 不适合本项目；10^14 级别不可接受。 |

**最终推荐**：`hard filter -> rule scorer -> hashed online logistic -> structural Thompson exploration`。这条链路在强相关性、推理速度、存储上最均衡。

### 8. 学习闭环:只存模型和摘要,不存训练流水账

持续学习要让精度随运行变好,但不能新增大量持久化。推荐闭环：

```text
selected_candidate
  -> fetch/capture result
  -> compact reward extraction
  -> streaming training row
  -> update sufficient statistics / model weights
  -> write new TopicScorerVersion
```

reward 组合：

```text
reward =
  + 1.0 * topic_label_positive            # 人工或自动主题判定
  + 0.6 * saved_information_present       # 有结构化/身份/记录产出
  + 0.4 * discovered_high_score_children  # 发现更多高分候选
  + 0.2 * capture_success
  - 0.5 * duplicate_or_canonical_variant
  - 0.4 * fetch_failure
  - 0.3 * high_render_cost_without_value
```

可持久化：

- 当前模型参数:权重向量、bandit posterior、版本、评估报告。
- 每次选择的 compact audit:策略版本、被选 URL id、候选集 hash、选择概率、score breakdown、reward bucket。
- 周期性 summary:按 topic/domain/path_class 的命中率、失败率、探索收益。

不可持久化：

- 每页完整候选集合。
- 每个被拒 URL 明细。
- 每条 source-target edge。
- 未 hash 的 URL token 词表或大文本。

### 9. 最佳最终架构:双门控 + 双目标 + 结构探索

最终高质量方案不是单个模型,而是四层 cascade：

```text
Layer 0  Normalize + canonical key
Layer 1  Hard reject: assets/auth/search/facet/calendar/trap/robots/domain pause
Layer 2  Rule score: relevance_score + discovery_score + cost_penalty
Layer 3  Learned score: hashed online logistic/FTRL expected reward
Layer 4  Exploration: structural Thompson bandit over path/domain/topic arms
Layer 5  Select: per-page top relevance + top discovery + small exploration reservoir
```

各层的职责：

| 层 | 目标 | 为什么不能省 |
| --- | --- | --- |
| hard reject | 保证性能和边界 | ML 不应浪费在明显垃圾 URL 上。 |
| rule score | 高 precision 初始可用 | 标签少时 ML 不可靠；规则给出稳定 baseline。 |
| learned score | 随系统运行改善 | 从真实 capture/reward 学站点和主题特异性。 |
| structural exploration | 避免局部最优 | 给 listing/tag/archive/author 等桥接结构保留发现预算。 |
| top-K admission | 控制存储 | 只有选中的候选进入 `urls` 和 `topic_frontier_states`。 |

这比“先把所有 URL 入库再训练”更优雅：它把计算放在内存热路径,把持久化限制在有价值的 URL state 和模型版本上。

## WebArchiver 推荐架构

### 目标架构

```text
BaselineCrawlerScript._record_discovered_urls
  -> DiscoveredUrlIngestor
  -> hard_filters.normalize/apply
  -> rule_scorer(relevance + discovery - cost)
  -> hashed FTRL expected reward
  -> choose at most one weighted probe per source page
  -> URL table write under existing URL semantics
  -> domain/robots admission before topic_frontier_states
  -> pending probe feature x kept only in memory
```

### 候选对象

建议引入进程内对象，不建表：

```python
@dataclass(slots=True)
class DiscoveredUrlCandidate:
    raw_url: str
    normalized_url: str
    canonical_key: str
    source_url_id: int | None
    source_capture_id: int | None
    tag: str
    attr: str
    anchor_text: str | None
    surrounding_text: str | None
    dom_region: str | None
    rel: str | None
    depth: int
    hard_filter_reason: str | None
    relevance_score: int
    discovery_score: int
    uncertainty_score: int
    cost_score: int
    priority_score: int
    feature_log: dict[str, object]
```

这个对象只存在于抓取当前页面时。被 admission 的候选会调用 `ctx.ingest_discovered_url()`；是否写 `topic_frontier_states` 还要通过 domain/robots gate。

### 候选特征编码建议

热路径特征必须便宜、可 hash、可审计：

| 特征族 | 例子 | 存储方式 |
| --- | --- | --- |
| URL lexical | path token、query key、extension、depth、数字比例、slug 长度 | 只在打分时提取；feature name hash 后进入模型。 |
| Canonical/duplicate | canonical key 是否已见、duplicate_cluster_key、content signature hint | `topic_frontier_states.duplicate_cluster_key` + audit 摘要。 |
| Link context | anchor token、surrounding topic term、DOM region、rel=nofollow | 仅对被选候选保留 bounded feature_log。 |
| Source page | source topic_score、source path_class、source saved info hit | 从当前 source state 读；不建边表。 |
| Domain/path prior | apex_domain bucket、path_class、path_signature yield | 周期性聚合或进程内缓存。 |
| Cost/risk | should_render、robots wait、failure rate、HTTP terminal status | 现有 domain/frontier state。 |
| Exploration | arm hash、posterior mean/variance、selection probability | compact audit。 |

feature log 只记录命中的信号名、分数和 hash 前缀；不要写原始 URL、完整 anchor/surrounding text 或 HTML。

### 持久化边界

保留：

- `urls`：保持现有 URL 身份语义；accepted URL 和被抽中的 probe URL 去重后可入表。
- `topic_frontier_states`：每 URL 的最佳 score、uncertainty、status、suppression、feature log、best source summary。
- `frontier_attempts`：抓取结果和 bounded decision audit。
- `topic_page_labels`：人工标签。
- `topic_scorer_versions` 或紧凑模型 artifact：规则权重或 ML 模型版本/evaluation。
- 进程内 pending probe features：只保存模型输入 `x`，带 TTL、全局上限和 per-domain 上限。

不保留：

- 全量 `source_url_id -> target_url_id` 边。
- 被硬拒绝 URL 的明细表。
- 每轮候选集合明细表。
- 运行时队列表。
- compact feature snapshot、训练样本表和失败样本缓存。

### Score schema

建议将 `score_breakdown_json` 从单一 topic score 扩展为：

```json
{
  "relevance": {
    "anchor_match": 40,
    "surrounding_text_match": 25,
    "url_token_match": 20,
    "source_page_bonus": 8
  },
  "discovery": {
    "listing_path": 12,
    "tag_or_author_path": 10,
    "source_yield_prior": 6
  },
  "cost": {
    "asset_penalty": 0,
    "render_cost_penalty": -5,
    "query_trap_penalty": 0
  },
  "selection": {
    "bucket": "top_relevance",
    "model_version": "topic-candidate-rule-v1",
    "exploration_probability": 0.0
  }
}
```

### Hard filter reason taxonomy

```text
non-http-url
fragment-only
duplicate-canonical-url
non-html-asset
auth-or-account
cart-or-checkout
search-results
query-trap
facet-combination
calendar-trap
path-repetition
url-too-long
tracking-only-variant
robots-disallowed
nofollow-hard-focus
domain-banned
domain-paused
low-topic-low-discovery
per-source-candidate-cap
```

### Selection policy

每个 source page 的候选选择：

```text
hard_filter(raw_candidates)
dedupe_by_canonical_key()
score()
accepted = top accepted candidates up to accepted_per_page_limit
probe = with probability probe_probability sample at most one candidate
        using score-weighted probability and rejected/hard-rejected caps
admitted = dedupe(accepted + probe)
write URLs under current URL identity semantics
write topic_frontier_states only after domain/robots admission
store pending probe x in memory only until fetch succeeds/fails/expires
```

对特别大的页面，例如 sitemap、index、archive，可以降低单页上限并使用 path diversity：

```text
max_per_path_signature = 25
max_per_query_key_set = 10
max_per_external_domain = 5
```

### Runtime ranking

`FrontierRunner` 当前已经从 `Url + domain rows + TopicFrontierState` 做 runtime projection。保留这个方向：

```text
runtime_priority =
  topic_frontier_state.priority_score
  + branch_yield_adjustment
  + uncertainty_bonus
  + path_priority
  + revisit_bonus
  - robots_wait
  - failure_backoff
  - duplicate_suppression
```

如果引入 ML scorer，模型输出只更新 `topic_frontier_states.priority_score` 和 feature log。`FrontierRunner` 不需要读边表。

## 评估方案

每次策略改动必须 shadow-evaluate：

| 指标 | 含义 |
| --- | --- |
| `topic_hit_rate` | 抓取页面主题命中率。 |
| `saved_information_hit_rate` | 抓取后有可保存结构化信息的比例。 |
| `mean_saved_record_count` | 平均结构化产出。 |
| `discovery_hit_rate` | 抓取后发现高分子候选的比例。 |
| `duplicate_suppression_rate` | canonical/内容重复被压制比例。 |
| `trap_rejection_rate` | query/facet/calendar/path repetition 被拒比例。 |
| `fetch_success_rate` | 抓取成功率。 |
| `cost_per_topic_hit` | 每个主题命中消耗的请求数、渲染数、字节数。 |
| `exploration_reward_rate` | 探索候选带来的新增命中率。 |

基线：

1. BFS 或 current rule scorer。
2. Hard-filter + rule score。
3. Hard-filter + online model。
4. Hard-filter + online model + contextual exploration。

自动激活条件应保守：候选策略必须在最近 N 次 frontier attempts 中提升 `topic_hit_rate` 或 `saved_information_hit_rate`，且不显著降低 `fetch_success_rate`。

### 反事实评估和 propensity 陷阱

如果策略 A 选择了某 URL,我们只看到这个 URL 的 reward；未选 URL 的 reward 不可见。因此不能简单拿历史日志说“新策略 B 更好”。成熟 online LTR / contextual bandit 都要求记录 propensity。

必须记录：

```json
{
  "behavior_policy_id": "candidate-filter-v3",
  "candidate_set_hash_prefix": "...",
  "selected_url_id": 123,
  "selected_rank": 4,
  "selection_probability": 0.034,
  "score_breakdown": {"relevance": 72, "discovery": 18},
  "reward_bucket": "positive_saved_information_reward"
}
```

评估层级：

1. **Replay baseline**：只评价新策略在旧日志中也会选中的 URL；保守但偏窄。
2. **IPS**：用 `reward / selection_probability` 校正选择偏差；方差可能很大。
3. **Doubly robust**：结合 reward model + IPS；更稳,但实现更复杂。
4. **小流量在线 A/B 或 interleaving**：最可靠,但本项目本地工具场景可先用保守 shadow-eval。

不要在没有真实 `selection_probability` 的情况下宣称 unbiased/off-policy。若旧日志只有 deterministic best-first 且 probability=1.0,只能做 supervised calibration 和 replay,不能做严肃反事实。

## 实施步骤

### Phase 1: 不引入 ML，先做高质量过滤

1. 把 `scripts/system/baseline_script_base.py` 中的 discovered URL 处理拆成 candidate pipeline。
2. 在 `ctx.ingest_discovered_url()` 前执行 hard filters、canonical dedupe、per-page top K。
3. 删除发现关系持久化，不保留兼容 helper、route 或测试。
4. `TopicFrontierState.metadata_json` 写入 bounded `topic_feature_log`，不写原始 HTML 或大文本。
5. 增加单元测试覆盖 query trap、facet、asset、auth、duplicate、bridge page、per-page cap。

### Phase 2: 规则评分升级为双目标 scorer

1. 增加 `relevance_score` 和 `discovery_score`。
2. 在 `frontier_decision_audit` 中展示 score breakdown。
3. 增加 host/path_signature 产出统计的运行时构建函数，先不落新表。
4. 用 shadow replay 比较 current scorer 和 dual-objective scorer。

### Phase 3: 在线学习

1. 从 `frontier_attempts.result_json` 和 `topic_page_labels` 生成训练样本。
2. 先训练线性模型，参数写入 `topic_scorer_versions`。
3. 引入小比例探索，记录 exploration probability。
4. 如果需要更强的在线 learning-to-rank，再接 VW/River 风格模型；不要先引入深度模型。
5. 增加 `structural_bandit` 纯函数模块：arm = `hash(apex_domain_id, path_class, topic_bucket, dom_region_bucket)`，后验只保存 `alpha/beta/last_updated_at`。
6. 在线模型只更新模型权重或 compact posterior；不要新增训练事件表、候选明细表、URL 发现关系表。

### Phase 4: 近似图信号

1. 对 host/path_signature 维护 yield sketch 或周期性聚合。
2. 用 `source_yield_prior` 和 `path_yield_prior` 做 `discovery_score` 特征。
3. 只保留 heavy hitters 和计数摘要，不恢复全量边表。
4. 若要近似“入链热度”,优先 SpaceSaving heavy hitters 或 per-target scalar aggregate；不要用小 Count-Min Sketch 声称能精确估计 10^14 流量下的每 URL 入度。

### Phase 5: 最终高精度低存储方案

按以下顺序组合,不要跳到重模型：

1. **Admission control**：所有发现 URL 先在进程内过滤、归一化、dedupe、top-K,只有被选候选进入 `urls`。
2. **双目标规则分**：`relevance_score` 负责直接主题命中,`discovery_score` 负责桥接页/列表页/标签页。
3. **Hashed online logistic/FTRL**：预测 expected reward,模型固定大小,用真实抓取反馈持续更新。
4. **Structural Thompson bandit**：按 domain/path/topic 结构 arm 做探索,避免错过能发现更多主题页的桥接结构。
5. **可选 rerank**：只对 top-N 候选做 embedding 或 GBDT rerank,不进入主热路径。

这个组合的存储上界：

```text
URL state:           O(selected_urls)        # 已入 frontier 的 URL,不可避免
rule config:         O(1)
hashed linear model: O(2^b)                  # 通常几十 MB
bandit posterior:    O(active_structural_arms)
reward summaries:    O(topic/domain/path buckets)
edge table:          0
rejected URLs:       0 full rows, only bounded counts
```

这满足“强相关、高性能、推理快、精度随运行提升、不占大量存储”的要求。

## 推荐结论

对 WebArchiver 来说，最优雅且最省存储的设计是：

1. **候选 URL 在入库前过滤**。不要把每个发现 URL 都写入 `urls`，更不要写全量边。
2. **调度以 URL state 为核心**。`topic_frontier_states` 是唯一候选状态表。
3. **使用双目标评分**。同时预测“主题相关”和“发现更多主题页的桥接价值”。
4. **先规则,后轻量在线学习**。规则 scorer 保证初始 precision；hashed logistic/FTRL 用真实 attempts/labels 持续提升；structural Thompson bandit 负责低成本探索。
5. **图信号用聚合/heavy hitters/充分统计量**。不要保存 10^14 级别的 edge rows；不要把 Count-Min Sketch 当成精确 per-URL 入度表。
6. **不把 embedding/大模型放在 admission 热路径**。只用于 top-N rerank、主动学习和 topic profile 扩展。

这个方案与 Heritrix/Nutch/StormCrawler/Frontera/Algolia 的成熟设计一致：URL 过滤和评分是 frontier 前的核心逻辑；持久化的是候选状态、抓取事实、紧凑模型版本和可审计 reward 摘要，而不是每条发现关系。
