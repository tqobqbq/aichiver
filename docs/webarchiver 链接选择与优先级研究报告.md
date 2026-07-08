# webarchiver 链接选择与优先级研究报告

## 执行摘要

`tqobqbq/webarchiver` 已经不是一个“从零开始”的主题爬虫原型，而是一个**已具备单主题 frontier、规则相关性打分、在线 FTRL 优先级修正、人审标注表、fast-feedback 训练通道**的归档爬虫骨架。README 明确写到项目当前的 Stage 1 topic frontier 会读取 `config/topic-profile.json`，按主题相关性对发现的 URL 排序，并通过 `/api/topic-review/queue` 与 `/api/topic-review/labels` 支持人工复核；同时仓库也明确承认“目标态与过渡实现并存”，代码与主文档冲突默认视为实现债务。citeturn42view0turn42view4

从代码看，当前系统对“链接是否值得抓”已经做了两层决策。第一层是**规则打分**：`topic_link_scorer.py` 会对锚文本、周围文本、URL token、DOM 区域、负面词、来源页分数等做加减分；第二层是**在线价值模型**：`candidate_discovery/features.py` 把 URL/DOM/路径/查询参数等结构特征哈希化，`ai/online_model.py` 用哈希 FTRL 逻辑回归估计 expected reward，再将其乘以常数加回 `rule_score`，形成 `priority_score`。`urls` 表也已经落下了 `score`、`topic_score` 和 `uncertainty` 字段，调度策略文档把 `topic_score`、`uncertainty`、`path_priority`、`render_hint` 明确列为 ranking factors。citeturn21view0turn21view3turn22view0turn26view0turn26view1turn40view0turn37view0

但它距离“最佳实践”的差距也非常具体。当前主题相关性本质上仍是**大小写归一化后的词串包含匹配**：`topic_terms.any_term_matches()` 直接做 substring 命中；`topic_page_scorer.py` 也是对 `canonical_name / aliases / transliterations / approved_terms / negative_terms` 做规则数数，没有 TF-IDF/BM25、没有多语分词、没有 dense encoder、没有 cross-encoder、没有主题模型，也没有真正的多语语义对齐。重要性方面，现有 FTRL 特征几乎全是 URL/路径/DOM/查询键的结构信号，缺少图结构、host/site 中心性、站点地图、HTTP 头、真实点击/交互反馈等更强信号。citeturn17view3turn17view8turn21view3turn52view0turn52view1turn52view2turn52view3

就“应该用一个 importance+relevance 联合模型，还是分开做”这个核心问题，我的结论是：**对 webarchiver 当前阶段，不建议直接上单一端到端联合模型；建议采用“分离建模、后端融合、级联推理”的混合架构**。原因有三点。其一，经典 focused crawling 文献本来就是把“链路打分→best-first frontier”作为核心，而不是一次性端到端大黑盒；其二，BEIR 显示 BM25 仍是非常稳健的零监督基线，而高精度 reranker/late interaction 模型虽然更强，但计算成本明显更高；其三，MTEB 直接指出没有任何一种文本嵌入方法能在所有任务上统治性取胜，多语设置下更应把“相关性、重要性、校准、预算”拆开管理。citeturn47search8turn47search14turn51search0turn51search1turn49search0

因此，最稳妥的工程路线不是“一个大模型同时学一切”，而是：**硬过滤 + 词法相关性 + 语义相关性 + 结构重要性 + 在线价值学习 + 概率准入**。词法层负责高召回与低延迟，语义层负责跨语言与近义表达，结构层负责“即使词不命中也可能很重要”的链路价值，在线学习层负责把真实抓取收益反哺 frontier。这个路线既与经典 focused crawler 的 best-first 思路一致，也与现代检索里“BM25 兜底 + dense retrieval + 小范围 rerank”的实践一致。citeturn47search7turn47search8turn47search14turn51search0turn49search0turn48search3

下面这张图把我建议的目标架构和该仓库当前可复用的接入点放在一起：

```mermaid
flowchart LR
    A[抓到 HTML 页面] --> B[extract_links / candidate_discovery.pipeline]
    B --> C[hard filters 与 trap 过滤]
    C --> D[词法相关性<br/>BM25F / TF-IDF / 主题词典]
    C --> E[结构重要性<br/>URL / DOM / host / graph 特征]
    C --> F[语义相关性<br/>mE5 / SBERT 多语编码]
    D --> G[融合层<br/>calibration + policy]
    E --> G
    F --> G
    G --> H[priority_score + uncertainty]
    H --> I[概率准入写入 urls]
    I --> J[fast-feedback / frontier_run_state]
    J --> K[页面级主题打分]
    K --> L[FTRL / bandit 在线更新]
    L --> E
```

该图中的 `candidate_discovery.pipeline`、`rule_scorer.py`、`scoring/topic_link_scorer.py`、`scoring/topic_page_scorer.py`、`ai/online_model.py`、`application/frontier_run_state.py`、`db/model_frontier.py` 都是仓库中已经存在、且最适合落点改造的位置。citeturn19view0turn21view0turn17view3turn52view0turn26view0turn45view0turn41view0

## 项目现状与问题建模

从源码看，当前仓库对“链接选择”和“抓取优先级”其实已经做了相当清晰的分层。`LinkFeatures` 里已经有 `same_domain`、`likely_content_path`、`looks_like_trap`、`anchor_text`、`surrounding_text`、`target_url_text`、`dom_region`、`source_page_score`；`score_candidate()` 先把这些特征送进 topic rule scorer，拿到 `relevance_score`、`uncertainty_score`、`discovery_score` 和 `cost_penalty`，形成 `rule_score`；随后 `pipeline.py` 再调用 `predict_expected_reward(feature_vector)`，把 `ml_score * 20` 加回规则分，形成最终 `priority_score`。这说明项目目前不是“纯规则”或“纯模型”，而是一个**规则相关性 + 结构型在线价值模型**的组合。citeturn16view4turn16view6turn21view0turn22view0turn22view1

更具体地说，当前相关性打分几乎完全依赖**词项命中**。`topic_link_scorer.py` 会把 `canonical_name / aliases / transliterations / approved_terms` 作为 topic terms，命中锚文本、周围文本、URL token 就加分；命中 `negative_terms` 就扣分；`main` DOM 区域加分，`footer` 和 boilerplate 区域减分；来源页的 `source_page_score` 会转成 capped bonus。默认权重也都写死在 `topic_scorer_versions.py`：如 `anchor_match=40`、`surrounding_text_match=25`、`url_token_match=20`、`negative_term_penalty=-35`、`strong=70/weak=35/irrelevant=20`。citeturn17view3turn18view0turn18view1turn18view5

页面级主题分也同样是规则化的。`topic_page_scorer.py` 对抓回 HTML 的 `readable_text_preview()` 做归一化，然后统计 primary terms、approved terms 与 negative terms 的 distinct occurrences，再用固定常数 `_PRIMARY_HIT=25`、`_APPROVED_HIT=10`、`_DENSITY_BONUS=20`、`_NEGATIVE_HIT=-25` 折算到 0–100 的 `page_topic_score`。换句话说，当前仓库还没有真正意义上的页面语义模型；它的页面奖励依旧是基于可读文本里是否出现关键词。citeturn52view0turn52view1turn52view2turn52view3

在线学习部分则明显偏向“重要性/价值”而不是“主题语义”。`candidate_discovery/features.py` 的哈希特征包括 `scheme`、`dom_region`、`source_attr`、`path_depth`、`query_key_count`、`source_topic_bucket`、`suffix`、`path_token`、`query_key`、`penalty`、`matched_signals`；`ai/online_model.py` 使用哈希空间 `2**22` 的 FTRL-proximal logistic 模型，`predict_expected_reward()` 做推断，`update_expected_reward()` 做在线更新，并以单文件二进制格式持久化权重。这类模型非常适合近实时、在线、低内存更新，但也意味着它目前更像一个**轻量结构 bandit / CTR 样式模型**，而不是语义理解器。citeturn21view3turn26view0turn26view1turn26view3turn26view5

这一点与项目的主线文档也是一致的。`g2-fast-feedback-frontier-plan.md` 明确把目标流程写成“抽链 → hard gate → 规则分 + FTRL 分 → 概率准入 → fast-feedback → 页面主题分 → reward → FTRL 原地更新”，并把“不要 URL-only 模型”“训练只认 HTML”“reward 来自页面主题分”写成设计决策。文档还特别指出：当前真实差距包括“准入仍是截断而非概率准入”“页面级主题打分器需要补强”“pending 命名/训练门/持久化等还有工程差距”。citeturn46view2turn46view3turn46view4turn46view5

对你的研究问题，可以把当前系统抽象成两个变量：**link topical relevance** 与 **link importance / expected reward**。前者回答“这条链接抓回来的页面是否属于目标主题”；后者回答“在预算有限时，这条链接是否值得优先花资源”。在归档爬虫里，这两个变量高度相关，但并不相同：一个论坛 index page 可能与主题高度相关，却未必马上值得抓；一个作者页、标签页或聚合页可能主题词很少，却通向大量高价值主题页；一个 trap URL 可能词项密度很高，但不值得花预算。经典 focused crawler 之所以强调“对链接打分并 best-first 出队”，就是在做这种“相关性 × 价值”的预算最优化。citeturn47search8turn47search14turn21view0

## 方法分析与技术取舍

### 单一联合模型还是分离模型

如果把任务形式化，联合模型就是直接学习 `P(未来抓取收益 | 当前页, 链接, DOM, 站点状态, topic)`，一次输出最终 priority；分离模型则拆成 `relevance(link)` 与 `importance(link)`，最后再用加权、校准、门控或 bandit 策略融合。经典 focused crawling 文献更接近“分离后排序”：它们通常先估计页面/链接的 topical promise，再用 best-first frontier 追逐高分路径；而现代检索文献则进一步表明，词法稀疏模型、dense encoder、late interaction、reranker 在不同任务上各擅胜场，没有单一方案通杀。citeturn47search8turn47search14turn51search0turn51search1

在工程上，**分离模型**的优点更适合当前 webarchiver。第一，标签更容易做：你已经有 `topic_page_labels`、`topic_term_candidates`、`TopicScorerVersion`、`evaluation_report_json` 这些面向主题相关性的治理表，而 importance/value 更适合从抓取收益、重复率、trap 率、后续发现增益这类运行时反馈里在线学。第二，在线更新更稳：FTRL 这类线性模型非常适合持续吸收 fast-feedback；而 dense encoder 或 cross-encoder 的在线更新成本远高于它。第三，推理链更容易做级联：先用词法与结构做高召回，再把少量候选送给语义模型。citeturn41view0turn41view3turn26view0turn26view1turn45view0

**联合模型**也有明显优点。它能直接针对“有限预算下的累计收益”优化，不必手工决定 relevance 与 importance 的融合权重；而且它可以学习“相关但低价值”“不明显相关但高桥接价值”的交互模式。问题在于，这要求你有更统一、更稳定的 training signal，还要求较强的可解释与校准机制，否则线上 variance 很大。以当前仓库的标注与反馈设施来看，直接一步跳到端到端联合模型，风险会高于收益。这个判断是基于项目现状与经典 focused crawling / BEIR / MTEB 的综合工程推断。citeturn42view0turn21view0turn47search8turn47search14turn51search0turn51search1

我的建议是采用**“分离建模、融合决策”的折中方案**：  
相关性模型输出 `p_rel`，重要性模型输出 `p_gain` 或 `expected_reward`，再做
`priority = calibrate( w1 * p_rel + w2 * p_gain + w3 * bridge_bonus - penalties )`。  
其中 `bridge_bonus` 可以给“低相关但高结构价值”的 hub/list/author/tag 页面保留一条活路，`uncertainty` 则继续保留做探索。这个方向与仓库当前已经存在的 `relevance_score`、`uncertainty_score`、`priority_score` 三元分离天然兼容。citeturn21view0turn22view1turn37view0turn40view0

### 主题相关性方法

从方法谱系看，**词法方法**依然非常有价值。BM25/PRF 仍是检索中的强基线；BEIR 甚至直接指出 BM25 是 robust baseline，而更强的 reranker/late interaction 虽然平均更好，但成本更高。对 crawler 来说，这意味着：在 near-real-time 预算下，词法层最适合放在 first-pass。对于中文/多语页面，最低限度需要更合理的 tokenization；北大 `pkuseg` 强调多领域中文分词，清华 `THULAC` 强调速度与分词/词性能力，这类工具非常适合在 CJK 页面上先解决基本切词问题，再做 TF-IDF/BM25、词典扩展、class-specific TF-IDF 或 log-odds term mining。citeturn47search7turn51search0turn49search2turn49search7

词法路线里，你特别提到的“迭代学习领域词表/高频判别词”，我认为非常适合这个项目。仓库已经有 `topic_term_candidates`、`topic_page_labels` 与 `TopicScorerVersion` 这些治理对象，完全可以把“页面人审阳性/阴性标签 → 统计判别词 → 进入 candidate term queue → 审核后加入 approved/negative terms”做成闭环。当前代码里 `approved_terms` 与 `negative_terms` 已经是打分器的一等公民，因此这条路线的代码侵入最小。citeturn17view3turn17view5turn41view0turn41view3

**现代语义方法**则主要解决三类问题：跨语言、同义表达、低词面重合。`SentenceTransformers` 官方文档明确把 bi-encoder、cross-encoder、sparse encoder 三类都纳入框架；`Multilingual E5` 技术报告则给出了 small/base/large 三个多语 embedding 版本，并明确强调它们是在质量与推理效率之间做 trade-off；MTEB 说明没有一种 embedding 方法可在所有任务上占优；MIRACL 提供了 18 种语言的大规模检索基准。这组证据很适合支持一个现实结论：**多语网页的主题相关性不应只靠词典，至少要补上一个多语 bi-encoder 层。**citeturn48search3turn48search19turn49search0turn51search1turn49search1turn49search9

在具体模型层级上，我建议按成本分三挡。第一挡是**多语 bi-encoder**，例如 mE5 或 SentenceTransformers 生态中的轻量模型，用于对“来源页文本、锚文本、周围文本、URL token 拼接串、目标主题描述”做向量相似度。第二挡是**小范围 cross-encoder / reranker**，只对 lexical+dense 初筛后的 top-N 链接做重排；BEIR 强调 reranking/late interaction 的平均效果更强，但代价更高，所以不应对每条链接都跑。第三挡是**zero-shot 分类器**，例如基于 `bart-large-mnli` 的 NLI 方式，把“这条链接/页面是否关于 X”转成 entailment 任务，用于冷启动或审查环节，而不是主干线上主判决。citeturn51search0turn51search2turn48search3turn49search0

**主题模型**在这里更适合做“词表发现”和“簇分析”，不太适合线上每链接主决策。BERTopic 的核心是 transformer embeddings 加 c-TF-IDF，用来从文档集合中生成可解释主题；这很适合拿你们已经抓回来的页面做离线聚类、发现领域词、识别 topic drift，但不太适合直接替代 frontier 的毫秒级打分器。citeturn51search3turn51search7

### 链接重要性方法

经典 focused crawling 论文强调，对链接“promise”的估计可以来自**可见上下文与连通结构**。在当前仓库里，已经落地的结构信号包括 DOM 区域、路径 token、查询键数量、后缀、来源属性、来源页主题桶、trap penalty 等；这很好，但还远不够。对于“重要性”，建议把信号分成四层：页面内结构、站点结构、运行时反馈、资源成本。页面内结构是锚文本、周围文本、DOM 深度、main/footer/nav region；站点结构是 host/apex domain 的成功率、URL 深度、路径模式、父页分布、近似 PageRank/host centrality；运行时反馈是某类链接过去是否更常产出高 `page_topic_score` 或更多新主题页；资源成本则是 render 需求、内容类型、重试历史、疑似 trap 风险。经典 focused crawling 与 context graph 都支持“路径上下文”是有意义的，而 webarchiver 自身也已经在文档里接受“规则分 + FTRL 分 + 概率准入”的思路。citeturn47search8turn47search14turn46view2turn21view0turn21view3

真正重要的是：**importance 模型不要与 relevance 模型抢语义工作，而要专注捕获“预算价值”**。一个经验公式是：  
`importance ≈ expected_reward(next page) + expected_discovery_gain(next frontier) - fetch_cost - trap_risk`。  
这与项目当前的 `discovery_score - cost_penalty + ml_score` 非常一致，只是还缺少更丰富的结构和历史反馈特征。也就是说，webarchiver 不需要推翻 FTRL 这条线，而应当给它更好的特征、更好的 reward、更好的校准目标。citeturn21view0turn22view0turn26view1turn46view5

### 混合策略、持续学习与延迟预算

如果预算有限且要求 near-real-time，最合适的不是“所有链接都跑最强模型”，而是**级联混合策略**。第一层做 hard filters 和 trap 规则；第二层做词法打分与轻量结构打分；第三层只对前若干候选做 dense encoder；第四层仅在非常小的 shortlist 上做 cross-encoder 或 zero-shot 审核。BEIR 对 reranker 与 dense/lexical 的成本-效果差异、mE5 对 small/base/large 的效率-质量权衡，都支持这种设计。citeturn51search0turn49search0

在线/持续学习方面，仓库现有的 fast-feedback 机制已经非常接近可用工程闭环：`choose_fast_feedback()` 从 admitted HTML 中做加权抽样，`frontier_run_state.train_if_pending()` 在 pending 命中且返回 `page_topic_score` 时更新 FTRL。这个机制最适合先用于**importance 模型**；而主题相关性模型的持续学习更适合从 `topic_page_labels` 与 `topic_term_candidates` 做每日/每周小批量再训练与词表更新。也就是说，importance 走在线，relevance 走微批/离线，是比“两者都在线”更稳妥的拆分。citeturn30view0turn30view1turn45view0turn41view0

## 候选系统与资料清单

先给出一个你要求的“候选算法/系统简表”。这里我把**论文方法、开源系统、商业产品**混在一张表里，但按“是否适合 webarchiver 的核心问题”来比较，而不是按市场定位来比较。

| 方案 | 类型 | 适用性 | 相对准确性 | 延迟 | 资源需求 | 成熟度 | 许可/开放性 | 为什么值得比较 |
|---|---|---:|---:|---:|---:|---:|---|---|
| 当前 webarchiver 规则相关性 + FTRL 价值模型 | 项目现状 | 高 | 中 | 很低 | 很低 | 中 | 仓库内实现 | 已有 best-first frontier 骨架、可解释、可在线更新，但语义能力弱。citeturn21view0turn21view3turn26view0turn37view0 |
| Focused Crawler / Best-first | 学术方法 | 高 | 中 | 低 | 低 | 高 | 论文方法 | focused crawling 的经典范式，本质就是“给链接打分并 best-first 出队”。citeturn47search8turn47search14 |
| Context Graph | 学术方法 | 高 | 中偏高 | 低到中 | 中 | 高 | 论文方法 | 对“桥接页/父上下文”特别有价值，适合解决低词面重合但高发现价值的链接。citeturn47search14 |
| BM25 / BM25F | 词法检索 | 很高 | 中到高 | 低 | 低 | 很高 | 方法实现多样 | BEIR 证实 BM25 是稳健基线；BM25F 可纳入结构字段。citeturn47search7turn51search0 |
| 多语 bi-encoder | 语义检索 | 很高 | 高 | 中 | 中 | 高 | 开源模型生态 | mE5 提供多语 small/base/large 权衡，适合网页多语相关性第一阶段语义补强。citeturn49search0turn49search8turn48search3 |
| Cross-encoder / NLI zero-shot | 语义重排 | 中偏高 | 很高 | 高 | 高 | 高 | 开源模型生态 | 精度最好，但不适合全量逐链调用，适合 shortlist 重排或冷启动审查。citeturn51search0turn51search2turn48search3 |
| Apache Nutch | 开源爬虫 | 中 | 中 | 中 | 中到高 | 很高 | Apache 生态开源 | 官方定位“highly extensible, scalable, production-ready”，适合借鉴插件/控制面设计。citeturn48search8turn48search0 |
| Apache StormCrawler | 开源爬虫 | 高 | 中 | 低 | 中到高 | 高 | Apache-2.0 开源 | 官方强调 low-latency、scalable，和“近实时 frontier 决策”场景最接近。citeturn48search1turn48search17 |
| Heritrix | 开源归档爬虫 | 中 | 中 | 中 | 高 | 很高 | 开源 | archival-quality、web-scale，非常适合对照归档系统的工程治理，但主题 frontier 不是其强项。citeturn48search2 |
| Elastic Open Web Crawler | 商业/开源结合 | 中 | 中 | 中 | 中 | 高 | 开放代码 | 强在工程化接入 Elasticsearch，不强在主题相关性研究。citeturn50search2turn50search6turn50search10 |
| Zyte API / Bright Data Crawl API / Diffbot Crawl | 商业产品 | 中 | 中到高 | 外部依赖 | 外部依赖 | 很高 | 专有 | 适合借鉴“抓取托管+抽取托管”产品边界，但其链接优先级内部机制并不透明。citeturn50search1turn50search5turn50search8turn50search11turn50search20 |

我更推荐重点看的开源项目有六个。`Apache StormCrawler` 最相关，因为它官方直接强调“low-latency, scalable web crawlers”；`Apache Nutch` 的价值在于成熟的插件型 crawler 架构；`Heritrix` 的价值在于归档质量与持久化理念；`SentenceTransformers` 则是把 bi-encoder / cross-encoder / sparse encoder 三种现代检索能力放进一个可训练框架；`pkuseg` 与 `THULAC` 则直接对应你假设中的多语（尤其中文）tokenization 需求。citeturn48search17turn48search8turn48search2turn48search3turn49search2turn49search7

商业产品里，最值得作为“对照物”而不是“直接抄答案”的，有四个。`Elastic Web Crawler / Open Web Crawler` 代表的是“工程化 crawl + index”；`Zyte API` 代表“unblock/render/extract 一体化 SaaS”；`Bright Data Crawl API` 代表“整站映射与抽取 API”；`Diffbot Crawl` 代表“规则最小化、模型主导的整站结构化”。它们都证明工业界非常重视抓取工程与抽取工程的一体化，但公开资料并不披露内部如何联合建模 relevance 与 importance，因此更适合作为产品边界和能力栈参考，而不是作为 frontier 评分算法的唯一来源。citeturn50search2turn50search6turn50search1turn50search5turn50search8turn50search20turn50search3turn50search11

如果只挑最相关论文，我会优先读八篇。  
《Focused Crawling: A new approach to topic-specific Web resource discovery》定义了 focused crawler 的问题与 best-first 实践。citeturn47search8turn47search4  
《Focused Crawling Using Context Graphs》解决“桥接页”与上下文传播。citeturn47search14  
《The Probabilistic Relevance Framework: BM25 and Beyond》是词法检索与结构字段结合的理论底座。citeturn47search7  
《BEIR》告诉你 lexical/dense/rerank 的零样本稳健性与代价关系。citeturn51search0  
《MTEB》告诉你不要幻想一个 embedding 模型一统所有任务。citeturn51search1turn51search21  
《MIRACL》给出多语检索评测集。citeturn49search1turn49search9  
《Multilingual E5》给出多语 dense relevance 的实用基线。citeturn49search0turn49search8  
《BERTopic》适合做离线主题发现、词表扩展与 topic drift 监控。citeturn51search3turn51search7

对“中文与英文并重”的要求，我建议把资料分成两层读：英文主干读 focused crawling、BEIR/MTEB/MIRACL/mE5；中文工程层读 `pkuseg`、`THULAC` 的官方项目说明，把分词、多领域词法和 CJK 处理先打牢。因为 webarchiver 当前的相关性核心仍是 term matching，所以中文切词质量会直接影响你项目早期收益。citeturn49search2turn49search7turn17view8

## 与最佳实践的差距

最核心的差距，是**当前项目在“主题相关性”上仍停留在规则词典时代**。`any_term_matches()` 本质是 casefold 之后做 substring；`topic_link_scorer.py` 和 `topic_page_scorer.py` 都没有 BM25/TF-IDF、没有字段权重学习、没有中文分词、没有多语 embedding、没有语义重排。对英语网页，这会导致近义改写、缩写、实体别名泛化不足；对多语网页，问题更严重，因为 substring 规则几乎无法覆盖跨语言与形态变化。citeturn17view8turn17view3turn52view0

第二个差距，是**当前 importance 模型过于“结构浅层化”**。哈希 FTRL 的特征虽然便宜，但目前主要是 scheme/path/query/dom/suffix/matched_signals，这会让模型学到很多 URL pattern，却不容易学到“这个子域/路径模式虽然词不明显，但高概率通向主题内容”的 richer host/path semantics。更重要的是，特征里几乎没有明确的 page graph 或 host graph 表征。对于 focused crawling，缺少这类桥接与路径价值特征，会让 crawler 更容易做“关键词贪心”，不容易探索通往高价值页的桥页。citeturn21view3turn26view0turn47search14

第三个差距，是**当前系统实际上还没有真正完成 relevance 与 importance 的职责分离**。表面看它有 `relevance_score`、`ml_score` 和 `priority_score`，但 `ml_score` 当前仍依赖规则命中的 `matched_signals` 进入哈希向量，而 `rule_score` 本身又把 `relevance + discovery - cost` 混在一起。换句话说，当前系统既不是纯联合模型，也不是严格分离模型，而是“部分耦合的启发式混合体”。这在冷启动阶段可行，但到了需要认真做实验和模型治理时，会导致解释困难：你很难知道某个提升来自更好的主题理解，还是来自更激进的结构探索。citeturn21view0turn21view3turn22view1

第四个差距，是**多语支持只停留在 topic profile 可配置层，没有进入 NLP 主干**。`TopicProfile` 支持 `canonical_name`、`aliases`、`transliterations`、`language` 等字段，这是很好的设计起点；但它还不是多语相关性模型。真正的多语处理，至少需要：语言识别、分词/标准化策略、跨语言 embedding、以及按语言做阈值/校准。仓库现在的 profile 结构给了接入口，但还没进入建模层。citeturn17view5turn42view0turn49search0turn49search1

第五个差距，是**训练闭环虽已存在，但 reward 过粗、校准不足**。现在 `training_reward()` 把 `page_topic_score >= 70` 映成 1.0，`40–69` 映成 0.4，否则映成 0.0；这足以做最初的 bandit 更新，但对 frontier 来说太粗。它既无法反映“抓回后又发现很多好链接”的 discovery gain，也无法反映“页面有点相关但非常值钱”和“页面非常相关但没有扩展性”的差异。你需要更细粒度 reward，至少拆成直接相关性收益与后继发现收益。citeturn32view2turn45view0

第六个差距是一个非常现实的工程问题：**文档与代码仍有偏差，甚至存在命名不一致的迹象**。例如文档已明确把 `PENDING_PROBES → PENDING_TRAINING_FEATURES` 视为应完成的改名，而代码中 `pipeline.py` 与 `frontier_run_state.py` 也都在导入 `PENDING_TRAINING_FEATURES`；但 `candidate_discovery/pending.py` 展示出来的对象名仍是 `PENDING_PROBES`。这类偏差会直接影响训练闭环是否稳定。README 也明说应把此类冲突视为实现债务。citeturn46view4turn21view6turn28view0turn45view0turn42view4

## 优先级路线图与实验计划

### 优先级路线图

我建议把路线图拆成四个渐进阶段，而不是一次性重写。

**近期阶段**应该只做“低风险高收益”的增强：  
把 `topic_terms.py` 从 substring 改成**规范化 token 匹配 + n-gram 兜底**；为中文页接入 `pkuseg` 或 `THULAC` 的分词预处理；在 `topic_link_scorer.py` 中加入简单 lexical features，如字段化 BM25/TF-IDF 分；在 `topic_page_scorer.py` 中加入页面标题、主内容、URL、meta 的分字段词法打分。这样做不会破坏现有 frontier 逻辑，却能显著改善多语和词面变体问题。citeturn17view8turn17view3turn52view0turn49search2turn49search7

**中期阶段**应该补上“真正的语义层与模型职责分离”。具体做法是：新增一个多语 bi-encoder relevance service，对每条候选链接构造 `anchor + context + url_tokens + source_page_title` 的描述，与 `topic description`、`approved terms`、`seed pages summary` 做相似度；同时保留现有 FTRL，但把它的目标明确成 importance/value，而不是混合 topic semantics。融合层只负责校准与权重合成，不再让每个子模型同时做所有工作。这个阶段是整个项目收益最大的阶段。citeturn48search3turn49search0turn51search1turn21view0turn26view0

**再下一阶段**才适合引入“小范围高精重排”：对 lexical+dense 合并后的 top-N，使用 cross-encoder 或 NLI zero-shot 做 rerank，专门解决“极像/极难分”的候选。BEIR 的结果已经足够说明：重排能带来明显精度收益，但不适合作为全量第一阶段打分。citeturn51search0turn51search2

**最后阶段**再去做更重的联合建模和图特征。到这时，你已经有了更稳的 relevance 标签、更细的 reward、更多运行日志，才有资格用 LambdaMART、pairwise ranker、contextual bandit 乃至轻量 GNN 去直接优化 frontier value。否则太早做联合模型，既难解释，也难定位问题。这个分阶段判断，是结合项目当前 maturity 与文献/基准的工程推断。citeturn42view4turn51search0turn51search1

下面这张时间线把建议落地顺序画出来：

```mermaid
gantt
    title webarchiver 改进优先级时间线
    dateFormat  YYYY-MM-DD
    section 低风险增强
    词法标准化与多语分词              :a1, 2026-07-10, 14d
    字段化 BM25/TF-IDF                :a2, after a1, 14d
    section 语义与职责分离
    多语 bi-encoder 相关性层          :b1, after a2, 21d
    importance 特征扩展与校准         :b2, after a2, 21d
    section 高精重排
    cross-encoder shortlist 重排      :c1, after b1, 14d
    section 联合优化
    图特征 / bandit / pairwise 排序    :d1, after c1, 21d
```

### 具体改造点、工作量与风险

我把最重要的改造点和预估放在一个表里：

| 改造项 | 主要模块 | 预估工作量 | 风险 | 说明 |
|---|---|---:|---:|---|
| 多语 tokenization 与规范化 | `scoring/topic_terms.py`、`topic_page_scorer.py` | 低 | 低 | 先把 substring 改成 token/field-aware matching，对中文接分词。 |
| 字段化 lexical relevance | `topic_link_scorer.py`、`topic_page_scorer.py` | 中 | 低 | 加 BM25/TF-IDF/字段权重，保留现有规则权重可回退。 |
| relevance / importance 分离 | `rule_scorer.py`、`pipeline.py`、`ai/online_model.py` | 中 | 中 | 将 FTRL 明确定义为 value model，降低职责混叠。 |
| 多语 dense relevance | 新增服务层；接入 `pipeline.py` | 中到高 | 中 | 选 mE5 小/中模型做 page-level 或 batch-level 编码。 |
| short-list reranker | 新增重排层 | 中 | 中到高 | 只对 top-N 调用，避免在线爆延迟。 |
| 在线 reward 细化 | `frontier_feedback.py`、`frontier_run_state.py` | 中 | 中 | 将 reward 扩展为 `relevance + discovery_gain - cost`。 |
| 术语发现闭环 | `topic_term_candidates`、review API、训练脚本 | 中 | 低 | 复用现有人审表和版本表，增量收益很大。 |
| 图/host 级重要性特征 | `candidate_discovery/features.py`、DB/投影层 | 高 | 中到高 | 需要新日志和更多聚合数据，但长期收益大。 |

这些工作量与风险是我基于仓库现有代码边界做的工程估算：因为 `application/`、`candidate_discovery/`、`scoring/`、`ai/`、`db/` 已经明确分层，所以“局部增强、逐步替换”远比“大重构”更合算。citeturn42view4turn19view0turn23view1turn41view0

### 建议实验与评估方案

评估必须拆成**离线 relevance 评估**与**在线/回放式 crawl prioritization 评估**两条线。前者回答“模型会不会挑对链接”，后者回答“在预算固定时，系统是否更快抓到更多高价值页”。经典 focused crawling 文献本质上关注的是 harvest quality 与 frontier best-first 效果；而现代检索基准则更适合检验文本相关性模型本身。citeturn47search8turn47search14turn51search0turn49search1

**离线 relevance 评估**推荐三类数据。第一类是你自己的数据：用当前 review API 与 `topic_page_labels` 形成链接/页面标注集，这是最贴近真实 frontier 的 gold set。第二类是多语通用检索集：MIRACL 非常适合测多语 dense relevance；BEIR 适合测零样本稳健性；MTEB 则适合比较 embedding 模型总体能力。第三类是你仓库内的 seed topic 数据与历史抓取页，做时序切分，避免信息泄漏。citeturn42view0turn41view0turn49search1turn49search9turn51search0turn51search1

**离线指标**我建议用最少但足够解释的一组：  
对相关性排序看 `nDCG@10 / nDCG@50`、`Recall@50`、`MRR`；  
对二分类阈值看 `Precision / Recall / F1`；  
对多语分层看按语言切片报告；  
对模型成本看每千链接 CPU/GPU 时间与内存峰值。  
这组指标与 BEIR/MIRACL/MTEB 的通行评估兼容，也适合比较 lexical、dense 与 rerank 级联。citeturn51search0turn49search1turn51search1

**回放式 crawl prioritization 评估**则要更贴近 frontier。最重要的四个指标是：  
在固定 crawl budget 下抓到的 relevant page 数；  
累计 harvest 曲线下面积；  
抓到前 100 / 500 个 relevant pages 所需请求数；  
trap/重复/无效抓取比例。  
如果要更进一步，再把“抓回页面后新增主题候选的数量”记为 `discovery_gain`。这正好能对应你是否需要 importance 模型，以及 importance 模型到底有没有帮助。经典 focused crawler 的追求，本质上就是在有限预算下提高 relevant harvest。citeturn47search8turn47search14

**基线**至少要有五个。  
随机/原始 FIFO；  
当前仓库规则版；  
规则 + 现有 FTRL；  
词法版 BM25/TF-IDF frontier；  
词法 + dense 级联版。  
如果资源允许，再加一个 dense + rerank 版作为上界参考。BEIR 之所以有价值，正是因为它证明“强模型上界”和“稳健低成本基线”都必须同时看。citeturn21view0turn22view0turn51search0

### 我对最终落地方案的明确建议

如果现在就要给一个最务实的结论，我会建议 webarchiver 采用下面这套默认策略：

- **不用单一联合大模型作为第一版主方案。**  
  先把 relevance 与 importance 分离，再在 policy 层融合。citeturn21view0turn40view0turn51search1

- **主题相关性主干采用“词法 + 多语 dense”的二阶段。**  
  词法层负责高召回与可解释，dense 层负责跨语言和近义表达。citeturn47search7turn49search0turn51search0

- **importance 继续用轻量在线模型，但大幅扩特征。**  
  FTRL 不是问题，问题在当前特征太浅；先补 host/path/history/bridge/context 特征，而不是急着换更重模型。citeturn21view3turn26view0turn46view5

- **cross-encoder 或 zero-shot 只做 shortlist 重排或冷启动审查。**  
  不要让它出现在每链接同步判决路径里。citeturn51search0turn51search2

- **把 `topic_term_candidates + topic_page_labels + TopicScorerVersion` 真正用起来，形成持续学习闭环。**  
  这是这个仓库最被低估、但其实最有潜力的资产。citeturn41view0turn42view0

从研究视角看，webarchiver 最有潜力的方向，不是“再写一堆规则”，也不是“立刻端到端神经化”，而是把它已经有的**治理化 frontier、在线反馈、审查 API、版本表、归档式持久化**这些工程积累，与现代多语检索方法真正接起来。做到这一步，它会从“带 topic 功能的归档爬虫”变成“有研究价值、能持续演化的 focused archival crawler”。citeturn42view0turn41view0turn48search17turn49search0turn51search0