# 可见 DOM 与文本学习：讨论结论及执行方案

日期：2026-07-22
适用项目：`webarchiver`

本文把此前关于主题相关性、链接调度、文本表示、多语言词表、冷启动置信度和
多模型协同的讨论收敛为一个可执行的工程契约。它同时区分当前代码已经具备的
能力、仍存在的实现缺口，以及后续重构的验收条件。

---

## 1. 最终结论

### 1.1 只学习最终有用的目标，不增加中间分类器

项目不建立以下独立模型或核心聚类链路：

- `content-state`（登录页、错误页、空页等）；
- 显式 `page-role`（列表页、详情页、正文页等）；
- `site-type`；
- 同一站点长期自适应画像；
- 以页面聚类作为主题评分的前置步骤。

原因不是这些概念在理论上不可行，而是它们在当前约束下不是最终目标。无用页
可以有很多种，给它们命名并不会直接提高“是否值得抓取”的判断；而极少标签时，
多个中间模型会互相复制错误。只要错误页、登录页、模板页的 DOM/text 特征稳定地
对应低收益，直接目标模型可以学习它们的共同统计信号，不需要先产生一个状态标签。

聚类同样不是必需组件。聚类只能表示页面相似性，不能保证相似页面具有相同主题
价值；它还可能按语言、主题词或文本长度聚类，偏离页面结构用途。除非将来明确需要
模板去重、相似页采样或人工审查分层，否则不把聚类放进生产评分路径。

### 1.2 保留两个不同的预测对象

“当前网页的价值”和“当前网页中的链接价值”不是同一时刻、也不是同一对象：

```text
当前网页已经抓取
    ├─ 使用网页正文计算 page_topic_score（当前实现是规则评分）
    └─ 提取每个可见 <a> 链接
          └─ 对每个 link occurrence 计算规则分和预期收益（在线 FTRL）
                └─ URL 安全/身份门独立决定是否进入 get_urls 调度

链接被抓取并产生新网页
    └─ 新网页的 page_topic_score / 质量 / 可见子链接反馈
          └─ 形成该链接的弱监督 reward，更新 FTRL
```

因此：

- 在线模型的预测结果是**链接级**结果，回答“这个链接是否值得优先抓取”；
- `page_topic_score` 是**当前网页级**结果，回答“这个已抓取网页与主题的规则相关度”；
- term mining 是**语料级**离线统计，回答“哪些字符串可能是可解释主题词”；
- 页面级规则分目前既是冷启动判断，也是链接模型的训练教师，不应被误称为已训练
  的页面神经模型。

### 1.3 文本表示和可解释词表必须分离

最优雅的边界是：

```text
可见文本
  └─ 统一 Unicode 预处理
       ├─ 预测表示：word/grapheme subword → feature hashing → FTRL
       └─ 词表学习：候选字符串 → 正负对比统计 → 人工审批
```

在线模型不维护一个需要同步更新的“模型词表”，也不要求先训练一个通用分词器。
哈希特征天然支持未登录词和新语言；词表则保留真实字符串、匹配方式和证据，供人
审核、规则评分和 term mining 递归使用。FTRL 的哈希桶永远不能直接晋升为 APPROVED
主题词。

---

## 2. 输入边界与不变性

### 2.1 允许使用的证据

所有主题相关性、链接价值和词表学习证据都来自当前 HTML 的静态 DOM 及其文本：

- `<a>` 节点的文本节点；
- 最近有意义容器及兄弟节点中的可见上下文文本；
- 简单 DOM 结构：有限祖先标签路径、容器标签、链接位置、容器链接数和文本长度；
- 简单区域桶：`main`、`article`、`nav`、`aside`、`footer`、`comment`、`related` 等；
- 抓取后当前网页的 readable text；
- 来源网页已经计算出的 `page_topic_score`，仅作为链接模型的页面先验。

“可见”采用低成本近似，而不是浏览器级可见性：跳过 `script`、`style`、`noscript`、
`template` 以及 `head/title`；不检查 CSS、`hidden`、`display`、`visibility` 或
`aria-hidden`。普通 DOM 文本保留。

### 2.2 明确禁止的证据

以下信息可以继续用于 URL 解析、规范化、安全硬门、请求发送和存储身份，但不得
进入主题分、FTRL 特征、reward 或 term mining：

```text
host / apex / domain / same-domain
scheme、完整 URL、path、query、fragment、suffix
href 字符串、URL 中的主题词
title、aria-label、rel、data-* 等属性文本
长期站点画像、站点类型、域名配额
```

`class/id/role` 只能被压缩为有限布局区域事实；原始属性 token 不作为词汇来源，
避免模型记忆站点模板命名。

### 2.3 关键不变性

对于 DOM、anchor 文本和上下文完全相同的链接，仅改变 href 的 host/path/query/
fragment/suffix，必须保持以下结果一致：

```text
visible rule score
hashed feature vector
model confidence
confidence-weighted topic priority
```

安全门可以拒绝其中某个 URL，但安全结论必须与主题判断分离，不能把被安全门拒绝
伪装成主题负例。

---

## 3. 当前架构盘点

### 3.1 当前实际组件

| 组件 | 当前性质 | 作用 | 训练方式 |
| --- | --- | --- | --- |
| `Page Topic Scorer` | 确定性规则 | 对已抓取正文给出 0–100 分 | 不在线训练；词表人工审批演进 |
| `Visible Link Prior` | 确定性规则 | 结合 anchor/context/DOM 给链接先验分 | 不训练 |
| `Hashed FTRL` | 唯一在线可训练模型 | 预测链接 fetch 后 reward | fast-feedback 单样本更新 |
| `Term Miner` | 离线统计学习器 | 从正负正文提出候选词 | 批处理；不自动批准 |

因此当前系统不是三个或四个互相投票的黑盒模型。区域桶是局部结构事实，不是
`page-role` 模型；抓取 `state` 是执行事实，也不是 `content-state` 预测模型。

### 3.2 当前代码的文本链路

- `scoring/text_tokens.py` 已做 NFKC/casefold，并对有空格文本生成词 token；无空格
  run 当前保留完整 run 并补二元组。
- `candidate_discovery/features.py` 将 token 和 DOM 事实哈希到固定维度，再交给 FTRL；
  当前每个文本通道只保留前若干 token，长上下文存在前缀偏差。
- `scoring/term_mining.py` 使用正/背景文档 presence、document rate、lift、weighted
  log-odds 和无空格边界熵；它学习的是主题候选字符串，不是通用分词器。
- `scoring/topic_terms.py`、`topic_page_scorer.py` 仍有普通 substring 匹配语义，需与
  统一词法层对齐，避免有空格语言的短词误命中更长词。

### 3.3 状态矩阵与固定术语

| 名称 | 当前状态 | 本方案中的含义 |
| --- | --- | --- |
| `page_topic_score` | 已实现 | 已抓取当前页的规则分/弱标签，不是概率，也不是页面 ML 准确率 |
| `expected_reward` | 已实现 | 对当前页中一个链接的目标页抓取后预期收益 |
| `confidence` | 已实现但需继续校准 | FTRL 对当前链接特征已有经验的保守可靠性，不等于严格正确概率 |
| `uncertainty` | 已实现 | 约定为 `1 - confidence` 的调度/诊断量 |
| `topic lexicon` | 已实现生命周期，候选算法继续完善 | 可解释、人工治理的字符串词表 |
| `hashed text features` | 已实现，表示层待重构 | 不可逆的模型输入表示，不是词表 |
| DOM region | 已实现 | 有界结构桶，不是 `page-role` 模型 |
| 抓取 `state` | 已实现 | 请求/调度事实，不是 `content-state` 预测 |
| page-role / content-state / site-type / cluster | 未建立 | 本方案明确不进入核心评分链路 |

“分词”在本文中只表示把文本编码为有限特征；对无空格语言，term mining 的边界
发现只承诺主题相关的候选边界，不承诺训练通用语言学 tokenizer。

---

## 4. 文本如何作用于预测模型

### 4.1 不需要语言学意义上的完美分词

FTRL 是稀疏线性模型，不能直接从原始字符串形成深层语义表示，因此必须有确定性
编码；但编码的目标是稳定泛化，而不是输出人类认可的词边界。推荐使用：

1. `NFKC + casefold + whitespace normalization`；
2. 使用符合 UAX #29 的 Unicode extended grapheme cluster 切分，避免泰语、缅甸语、
   高棉语组合附标被拆坏；Python 标准库不提供完整实现，优先采用通用 `regex` 库的
   `\X`（它不是语言专用分词器）；若不引入依赖，必须明确降级为 combining-mark
   近似，不能宣称完整 grapheme 支持；
3. 有空格脚本的 word unigram，必要时补 word bigram；
4. 所有语言都生成有界 grapheme/字符 n-gram；
5. 无空格语言以 2–6（必要时扩到 8）长度的 subword 为主；
6. 短 anchor 可保留完整规范化字符串；长 context 不保留无限长整段。

FTRL 也不会自行学习 embedding、分词边界或 DOM×文本交互；所谓“隐式吸收页面形态”
是指它学习预先生成的结构、文本和少量交叉特征权重。复杂关系必须由有界 cross
feature 显式提供，并通过消融确认有效，不能假设线性模型会自动发现隐藏类别。

建议每个特征带明确 channel 前缀，再哈希：

```text
anchor_word=climate
anchor_char3=cli
context_word=research
context_char4=气候变化
dom_region=main
```

这样模型可以分别学习 anchor、上下文和结构信号，也不会因为同一字符串出现在不同
位置而错误共享权重。

### 4.2 有界预算和位置偏差控制

文本特征必须有上限，防止一个长页面产生无法控制的哈希集合，但不能简单取开头
八个 token。执行方案：

- anchor 通常较短，保留全部 token/n-gram（设置总上限）；
- context 以 anchor 为中心保留左右最近窗口，并加入 `left/right` 方向；
- 超出预算的 token 用稳定 bottom-k hash 采样，而不是按出现顺序截断；
- 显式已批准词命中始终保留，不能被普通 token 预算挤掉；
- 使用 binary presence；如需频次，只使用小型饱和桶，不使用无限原始计数；
- 结构与文本组合特征只增加少量高价值交叉项，例如 `main × context_char4`、
  `nav × link_count_high`，不引入大型笛卡尔积。

### 4.3 冷启动和泛化

哈希表示不需要先建立词表。未见过的 n-gram 权重为零，模型输出中性：

```text
expected_reward = 0.5
confidence = 0
ml_adjustment = 0
```

真正让系统在零训练时产生作用的是可解释规则和初始主题词；FTRL 只在成功抓取并
取得有效页面 reward 后更新。这样“模型没有经验”和“规则有先验”不会混为一谈。

置信度必须同时考虑当前特征覆盖率、特征观测次数、prequential 准确率和 MAE；常见
DOM 特征被见过，不能让完全陌生的文本获得高置信度。任何 normalization、n-gram
范围、通道名、预算或 hash 算法变化，都必须提升 feature schema version 并废弃旧
权重/pending vector。

当前 `SparseFeatureVector=tuple[int, ...]` 在哈希后已经丢失 channel 身份，不能直接
计算可靠的分通道覆盖率。目标数据结构应改为类似：

```text
GroupedFeatureVector
  structure -> indices
  anchor    -> indices
  context   -> indices
  lexicon   -> indices
  flattened -> FTRL 训练/预测使用的去重并集
```

pending cache 必须保存相同分组语义，或使用可逆的 hash namespace 分区；仅修改置信度
公式而不迁移 feature/pending/schema，无法实现“结构特征不能掩盖陌生文本”。

当前 `estimated_accuracy` 只能解释为“当前特征支持度与历史 prequential 二分类
表现的保守代理”。reward 本身可取 0、0.4、1，而 `correct_count` 使用 0.5 方向阈值，
因此它不是单个样本严格正确概率；`page_topic_score`、term miner 的统计证据和
FTRL `confidence` 也不能合并成一个总置信度。数据足够后应按 confidence 分桶报告
reliability diagram、ECE/Brier/MAE，再决定是否引入 held-out isotonic 或 Platt 校准。

---

## 5. 词表如何学习

### 5.1 词表的职责

词表是可解释的主题知识，不是 FTRL 参数。它用于：

- `page_topic_score` 的冷启动和可审计规则；
- 链接 rule score 的 anchor/context 命中；
- term mining 的 blocked/approved 生命周期；
- 人工 review、证据展示和跨运行稳定性判断。

词表项至少需要保存：规范化字符串、原始显示形式、语言/script（可选统计字段）、
匹配模式（spaced word/phrase 或 no-space substring）、来源 seed、证据摘要、
generation、状态（`PENDING/APPROVED/REJECTED`）。

### 5.2 候选生成

从确定性的 capture 窗口中生成候选：

- 有空格语言：word unigram 与 2–3 word phrase；
- 无空格语言：2–8 grapheme n-gram，按 script 分组统计；
- 数字、标点、大小写和兼容字符先归一化；
- 记录每页 presence 与 occurrence 两套证据；
- 不从 URL、host、属性文本生成候选。

这不是训练一个通用 tokenizer，而是学习“在当前主题正例里哪些字符串具有稳定
主题边界”。如果语料中两个字符串始终完全共现，纯相关性无法识别哪个才是真正
主题词，必须依靠 hard negative、人工标签或额外结构证据。

### 5.3 对比统计和硬门

候选只有同时满足以下条件才进入排序：

- 正例最小文档数和正例文档率下限；
- 背景文档率上限及平滑 document-rate lift；
- 每文档最多一票的 weighted log-odds；重复出现只作为次级证据；
- 无空格候选左右边界熵达到阈值；
- 候选内部凝聚度（例如 split PMI）足够高，避免偶然拼接；
- 至少两个低重叠、成员可审计的 capture window 方向稳定；
- 完全相同或近似重复正文按内容簇限票；
- 人工 `STRONG/IRRELEVANT` 优先于弱 page score，灰区不强行标正负。

语料不足时输出空候选或置信度 0，而不是用少量正例制造确定结论。`PENDING` 词
不能回流运行时 profile；只有人工 `APPROVED` 才能影响下一代 page score。被
`REJECTED` 的词不能自动复活。

### 5.4 多语言边界

预测模型可以用语言无关 subword 立即覆盖新语言；可解释词表则需要该语言出现在
正负对比语料中。没有任何该语言的主题页面或人工 seed 时，系统不能凭空推断翻译，
这是信息不足而不是算法缺陷。可通过人工提供一个新语言 seed 或少量强标签启动该
语言的候选扩展。

---

## 6. 训练与协同方式

### 6.1 单向教师链

不让多个模型互相把预测当真值，采用单向数据流：

```text
人工初始主题词/页面标签
  -> Page Topic Scorer 生成弱标签
  -> 成功抓取结果生成 LinkReward FTRL reward
  -> Term Miner 对比正文提出候选词
  -> 人工 APPROVED
  -> 新词进入下一代规则 profile
```

FTRL 不能自动批准词；term miner 的候选不能影响生成同一代正负标签；同一个 capture
window 不能重复计为独立证据。这样可以协同利用页面结果、链接上下文和词表，但不会
形成自我证明的闭环。

这里的“协同”不是多个同目标模型投票，也不保证准确度必然上升。它的可验证收益是
让不同来源的证据互补：规则提供高精度冷启动先验，FTRL 学习链接上下文与实际抓取
结果之间的偏差，term miner 提供可解释的新词。必须通过规则-only、FTRL-only 和
联合方案的消融实验确认是否真的改善，而不能凭模型数量推断准确度提升。

### 6.2 在线链接训练

训练样本只在以下条件全部满足时产生：

1. 候选是从可见 `<a>` 提取的链接；
2. 被 fast-feedback 选中，且 pending 中有抓取前 feature vector；
3. 抓取成功并得到 HTML；
4. 目标页面有可计算的 readable text/page score；
5. reward 由 page score、可读性和可见子链接 hub credit 组成，并限制在 `[0,1]`。

失败、超时、challenge、非 HTML、pending miss 或过期样本丢弃，不自动转成主题负例。
这避免把网络传输失败错误地教给相关性模型。

### 6.3 是否需要页面级可训练模型

第一阶段不增加独立 `PageTopicModel`：规则 `page_topic_score` 已经承担冷启动教师和
term mining 分桶职责，额外页面模型在没有可靠标签时只会复制规则偏差。只有当项目
积累了独立人工页面标签、明确 held-out 评估集，并证明规则分成为瓶颈，才考虑增加
页面级模型；即使增加，也应与链接 FTRL 分开校准，不能把两个输出混成一个标签。

---

## 7. 分阶段执行方案

### Phase 0：冻结契约和基线

目标：把输入边界、预测对象和禁止泄漏写成可执行测试。

- 固定 visible DOM 近似规则及 URL 不变性测试；
- 固定链接级 prediction、页面级 score、语料级 mining 三种对象的命名；
- 记录当前 benchmark、冷启动输出和 FTRL schema；
- 清点所有 URL/path/host 相关性残留，仅保留安全/身份用途。

交付物：契约测试、基线报告、迁移清单。

### Phase 1：建立共享 Unicode lexical 基础层

目标：让在线特征、term miner 和词表 matcher 使用一致的归一化语义。

- 实现 NFKC、casefold、空白规范化；
- 选择并记录 UAX #29 grapheme 实现；推荐评估通用 `regex` 依赖的 `\X`，若采用近似
  实现则必须在 API/版本名中明确标注；
- 提供 spaced word、phrase、grapheme n-gram 三类有限 API；
- 为每种候选保留 kind/match mode，避免 spaced substring 误命中；
- 增加 Latin/Cyrillic/Greek、中文、日文、韩文、泰文、老挝文、高棉文、缅甸文和
  CJK Extension B 测试，并覆盖 decomposed accent、combining mark 和 ZWJ emoji。

交付物：共享 lexical module、版本号、跨模块一致性测试。

### Phase 2：重构链接模型文本特征

目标：提高多语言泛化，消除当前“只取前 8 个 token”的前缀偏差。

- 保留 DOM/长度/位置特征；
- 增加 channel-aware word/char/grapheme subword 特征；
- 引入 `GroupedFeatureVector` 或等价分区结构，在 flatten 给 FTRL 的同时保留 structure、
  anchor、context、lexicon channel；
- anchor 使用完整但有界预算，context 使用 anchor 中心窗口；
- 对超预算文本采用稳定 bottom-k hash 采样；
- 加入少量结构×文本交叉特征；
- 保留 approved-term 显式命中特征但不让其成为模型词表；
- 提升 `FEATURE_SCHEMA_VERSION`，旧 WAFT 和 pending vectors fail closed。
- 同步迁移 `UrlCandidate` score、pending cache、prediction API 和诊断 payload，避免新旧
  feature vector 混用。

交付物：新的 `hashed_feature_vector`、特征审计工具、冷启动/已训练回归测试。

### Phase 3：统一运行时词表匹配

目标：让 page score、link rule score 和 miner 使用相同边界规则。

- spaced word/phrase 使用 token/span 边界匹配；
- no-space term 使用允许的 substring 模式；
- 词表项明确保存 match mode 和 normalization version；
- 保留 canonical/alias/transliteration/approved/negative 的优先级；
- 对短词、连字符、组合字符和重叠词加入反例测试。

交付物：统一 matcher、profile migration、解释性 breakdown。

### Phase 4：完善多语言 term mining

目标：产生主题内高频、主题外极少出现且可审核的候选词。

- 修正人工 `STRONG/IRRELEVANT` 标签进入语料的优先级和 suppression；
- 建立带 generation 的冻结 `LexiconSnapshot`，同代候选不得改变自己的标签；
- 增加 word phrase、2–8 grapheme n-gram、边界熵和内部凝聚度；
- 使用内容 hash/simhash 去重或相似内容限票，防止共享模板被页面数放大；
- 为每个 pending 候选记录成功、缺席和负向 run，不只记录幸存词；
- 使用不重叠窗口或固定 folds，保存成员、重叠率和最近 `k-of-n` 稳定性；
- 语料不足时显式返回 `corpus_ready=false`、候选置信度 0。

交付物：可重复的 miner report、review-ready 队列、失效/拒绝证据和多语言 fixture。

### Phase 5：校准置信度与主动学习

目标：让模型对自己的经验范围诚实，而不是把分数当概率。

- 继续先预测后更新，统计 prequential accuracy 和 MAE；
- 按结构、anchor、context、lexicon-hit 分通道计算 coverage；
- 置信度同时受特征支持度、样本量和历史可靠性约束；
- 冷启动严格 `confidence=0`、`estimated_accuracy=0`、`uncertainty=100`；
- 低置信度样本进入 fast-feedback/人工 review 的探索预算，但不改变安全硬门；
- 有足够人工数据后，再引入 held-out calibration，并与当前启发式版本并行评估。

交付物：置信度诊断、可靠性曲线、探索/利用指标。

### Phase 6：验证、迁移和发布

- 运行 targeted tests、全量 `pytest`、`compileall`、`git diff --check`；
- 运行 WebKB/本地 benchmark，报告 visible-DOM-only 口径；
- 清除旧 WAFT、旧 pending cache 和 URL-aware 基准，不做语义兼容；
- 检查生产配置和 review API 不泄露 URL 主题证据；
- 以 shadow mode 对比规则、FTRL 和人工审查结果，再逐步启用新特征。

### 阶段与文件映射

| 阶段 | 主要生产模块 | 主要测试落点 |
| --- | --- | --- |
| Phase 0 | `parsing/links.py`、`candidate_discovery/pipeline.py`、现有设计文档 | `test_candidate_discovery.py`、`test_link_extraction_context.py` |
| Phase 1 | `scoring/text_tokens.py`、`scoring/unicode_scripts.py`，必要时新增共享 lexical 模块 | `test_text_tokens.py`、新增 Unicode/grapheme fixture |
| Phase 2 | `candidate_discovery/features.py`、`ai/online_model.py`、`candidate_discovery/pending.py` | `test_candidate_discovery.py`、`test_online_model_persistence.py` |
| Phase 3 | `scoring/topic_terms.py`、`topic_page_scorer.py`、`topic_link_scorer.py`、`topic_profile.py` | `test_topic_profile.py`、`test_topic_page_scorer.py`、`test_topic_link_scorer.py` |
| Phase 4 | `scoring/term_mining.py`、`application/topic_term_mining.py`、review payload/routes | `test_term_mining.py`、`test_topic_term_mining_job.py`、review route tests |
| Phase 5 | `ai/online_model.py`、`candidate_discovery/fast_feedback.py`、诊断/benchmark 输出 | confidence persistence、active-learning、benchmark tests |
| Phase 6 | 配置、benchmark、发布脚本和运行契约文档 | 全量 test suite、compileall、diff-check、visible-DOM benchmark |

`LexiconSnapshot` 不要求立即新增生产表。第一版可以是由当前 profile、批准词、
generation 和 normalization version 计算出的不可变运行时对象及 digest，并把 digest
写入 mining run evidence。只有现有 JSON/evidence 无法可靠表达生命周期时，才评估
独立持久化结构。

---

## 8. 数据、版本和可审计性

### 8.1 持久化边界

- `get_urls` 只保存 URL 身份和抓取/评分事实；
- pending cache 保存短期 URL id、时间和 feature vector，不保存 host 画像或源目标
  主题边；
- WAFT 保存权重、优化器状态、feature observation、prequential 统计；
- `TopicTermCandidate.evidence_json` 保存文档率、occurrence、log-odds、边界/凝聚度、
  window history 和 review 状态；
- `LexiconSnapshot` 保存 generation、规范化版本、匹配模式和批准词集合。

### 8.2 必须版本化的内容

以下任一变化都要提升相应版本并重新开始模型经验统计：

```text
normalization / grapheme iterator
candidate generator / n-gram range
feature channel naming / sampling budget
hash algorithm / HASH_DIM
matcher semantics / page scorer weights
```

旧模型不能静默加载；人工批准词表和 FTRL 权重生命周期分离，模型重置不能丢失
已批准知识。

---

## 9. 验收标准

### 9.1 输入纯度

- 修改 host/path/query/fragment/suffix 不改变主题规则分、哈希特征和置信度；
- href、title、aria-label、rel、data-* 中加入主题词不改变主题结果；
- URL 只影响安全门、规范化、请求和身份存储；
- 在 topic-learning、candidate-scoring、term-mining 的依赖图中不存在 URL-aware relevance
  compatibility 分支；与主题链路无关的 Site AI 契约可以保留自己的 `page_role`、
  `ApexDomain` 或模板概念，但这些字段不得跨边界进入主题分、FTRL 特征、reward 或
  term evidence；审计需要同时检查 import/data-flow，而不是只做全仓库字符串删除。

### 9.2 文本表示

- 组合字符不被错误拆成孤立附标；
- CJK/日文/韩文/泰文/老挝文/高棉文/缅甸文和 CJK Extension B 有稳定特征；
- 长 context 的后段证据不会因固定前缀截断而永远丢失；
- spaced 短词不会误命中更长词；no-space term 仍可按子串匹配；
- 特征数量有界，hash schema 变更可检测。

### 9.3 训练与置信度

- 零更新时 `expected_reward=0.5`、`confidence=0`、`estimated_accuracy=0`、
  `uncertainty=100`；
- 失败/超时/非 HTML 不会生成主题负例；
- 训练前缓存的链接特征与训练更新使用同一向量；
- 置信度随有效证据和 prequential 可靠性增长，而不是随规则分增长；
- 按 confidence 分桶可生成可靠性图，并报告 ECE/Brier/MAE；没有足够样本时明确标注
  “启发式可靠性估计”而非概率校准；
- FTRL 预测不能直接批准词表候选。

### 9.4 词表学习

- 正例高频但背景高频的词被拒绝；
- exact/near duplicate 模板不会按页面数重复投票；
- 没有足够正负语料时不产生高置信候选；
- 独立窗口、缺席和负向结果都可审计；
- 只有人工 APPROVED 词进入下一代 runtime profile；
- 多语言候选保留原文、匹配模式和统计证据。
- 消融报告至少比较规则-only、FTRL-only 和联合方案，并按语言/script 和链接位置
  分层，确认协同是否真正改善而不是只增加模型复杂度。

---

## 10. 风险与取舍

### 10.1 为什么不使用 SentencePiece/BPE

它们适合压缩和通用语言建模，但在本项目的早期、偏置抓取语料中，容易把模板和
导航高频片段学成 token；重新训练还会改变全部 token 身份，破坏在线权重稳定性。
固定的 word/grapheme n-gram + hashing 更容易审计、回滚和冷启动。

同样不采用 UTF-8 byte n-gram：它虽然完全不依赖语言，但会把一个非 ASCII 字符拆成
多个缺乏语义的字节片段，降低少样本效率和可解释性。也不按页面语言路由中文、日文、
泰文等专用分词器；共享 Unicode/grapheme 基础层应覆盖所有脚本，避免运行时依赖和
不同语言之间不一致的特征语义。

### 10.2 为什么不依赖隐式 page-role/cluster

模型可以直接学习结构特征与 reward 的关系。只有当出现明确的产品需求（模板去重、
采样分层、人工队列组织）时，才在离线分析层增加聚类；聚类结果不能成为主题硬门，
也不能替代直接 reward 训练。

### 10.3 理论不可识别的情况

如果品牌名、栏目名和主题词在全部可见语料中完全共现，任何只使用这些语料的相关
性方法都无法可靠区分它们。必须增加背景负例、人工标签、结构差异或新的观察窗口；
不能用更复杂的模型伪造缺失信息。

### 10.4 已接受的工程风险

- 简单 DOM 可见性会保留部分 CSS 隐藏或模板文本；当前约束选择接受该误差，并通过
  标签级排除、document presence、内容去重和正负对比缓解；
- 只从成功 HTML 生成 reward 会产生采集成功偏差，benchmark 必须分别报告“未获得
  标签”和“得到低 reward”，不能把两者混合；链接模型只能学习成功抓取页面中的
  主题收益，无法学习超时、challenge 或不可达原因，这些继续由安全/调度事实处理；
- feature hashing 存在碰撞，多语言 n-gram 增多后要监控活跃桶数和碰撞敏感性；
- 弱 page score 不是校准概率，不能直接作为“页面模型准确率”展示；
- fast-feedback 若只探索当前高分链接会形成选择偏差，必须保留有界随机探索和低
  置信度样本预算；
- URL 安全门、robots 或网络策略变化可能改变哪些样本能被观察到，但不能改变已经
  提取出的主题特征或把未观察结果写成负例。

---

## 11. 当前状态与下一步

已经完成的方向性改造包括：DOM/context-only 链接证据、独立 URL 安全门、WAFT 冷启动
置信度、基础多语言 n-gram term miner、人工批准词表门控，以及删除 site-type/旧
URL-aware 主题分支。

下一步优先级是：

1. 共享 Unicode/grapheme lexical 层；
2. 修正在线特征的前缀截断和无空格组合字符处理；
3. 统一词表匹配边界；
4. 修正 term mining 的人工标签、重复语料和独立窗口证据；
5. 完成置信度分通道校准和 benchmark。

在这些步骤完成前，不增加 `content-state`、显式 `page-role`、`site-type` 或生产
聚类模型。这样系统保持少量组件、清晰的预测对象、可解释的词表和可审计的训练闭环，
同时覆盖多语言和无空格语言的实际需求。
