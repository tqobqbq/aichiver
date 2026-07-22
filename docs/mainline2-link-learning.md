# 主线二：链接主题相关性、页型预测与在线学习设计

> **2026-07-20 整体取代**：本文是早期设计草案，其中的 URL token、
> path/query、host/site 模板记忆、page-role/site-type 多头以及
> `title`/`aria-label` 等通道不再采用。当前实现只以链接可见文本、可见
> 上下文和有限 DOM 布局判断相关性，term mining 只对正文做无 host 对比
> 统计；现行设计见 `docs/2026-07-20-visible-dom-topic-learning-design.md`。
> 本文仅作历史记录，不是施工依据。

> 状态：设计草案  
> 目标模块：WebArchiver 主线二  
> 建议项目路径：`docs/design/mainline2-link-learning.md`

## 1. 背景与目标

主线二负责判断页面内链接的重要程度与主题相关性，从而决定：

- 链接是否抓取；
- 链接抓取优先级；
- 链接目标更可能是主题内容页、搜索页、列表/导航页、跳转/阻断页还是噪音页；
- 某些自身内容价值较低的页面，是否仍因“链接扩展价值”而值得抓取；
- 系统如何随抓取过程持续学习新主题词、页型词、站点模板和未知页型。

设计目标是在不逐页调用 LLM 的前提下，建立一个可在线增量学习、容量有界、可解释、可回滚的闭环。LLM 只作为极低频的冷启动、弱标注、规则生成和未知类型命名工具。

---

## 2. 核心决策

### 2.1 不把“专有名词准入模型”作为第一阶段前置条件

系统确实需要控制显式词表规模，因此需要“词条准入机制”；但第一阶段没有必要专门训练复杂的专有名词识别模型。

初期采用有界的统计评分与状态机即可：

```text
candidate -> probation/hot -> core
                    |
                    +-> rejected/blocked
```

准入信号包括：

- 跨页面文档频率，而不是页面内纯词频；
- 跨站点、跨模板覆盖；
- 标题、H1、锚文本、结构化字段中的出现；
- 无空格语言候选的内部凝聚度与左右边界自由度；
- 对主题分类的区分度；
- 对页型分类的区分度；
- 该词对应链接抓取后的真实收益；
- 时间稳定性；
- 单站点贡献上限与模板噪声惩罚。

只有当积累了足够的“接受、拒绝、淘汰”历史样本，而且规则评分的误准入率或词表抖动明显时，再训练轻量级词条晋升模型，例如逻辑回归或 LightGBM。

### 2.2 模型的隐式特征空间与显式词表分离

新词不必先进入显式词表才能影响分类。

模型可以直接使用固定维度的特征：

- 字符 n-gram；
- URL token n-gram；
- 锚文本 n-gram；
- 锚文本周围上下文；
- DOM 路径与区域；
- Feature Hashing。

因此：

- **隐式特征空间**：固定维度、持续接收新字符串、无需准入；
- **显式词表**：仅保存高价值、高稳定性、可解释的主题词和页型词，严格限制容量。

这能避免词表无限扩张，也降低专有名词学习系统的复杂度。

### 2.3 主题、页型、噪声和抓取价值分开学习

以下问题必须分开：

1. 页面在讲什么：主题相关性；
2. 页面起什么作用：页型/页面角色；
3. 页面是否低质、重复、阻断或垃圾：噪声与状态；
4. 抓取该页面是否值得：自身内容价值和链接扩展价值。

不应把它们组合成“主题 × 页型”的单一大类别，否则标签数会迅速膨胀。

推荐共享特征，使用多个独立输出：

```text
SharedFeatureExtractor
    ├── TopicScorer
    ├── PageRoleClassifier
    ├── PageStateClassifier
    ├── NoiseRiskClassifier
    └── CrawlUtilityPredictor
```

### 2.4 已抓页面分类与抓取前链接目标预测分开

这是两个不同任务。

#### FetchedPageClassifier

页面已抓取后，使用完整信息判断：

- 实际主题；
- 页面角色；
- 页面状态；
- 噪声风险；
- 自身内容价值；
- 链接扩展价值。

可用特征包括：

- 最终 URL；
- HTTP 状态码；
- 重定向链；
- 标题、正文和 DOM；
- 表单；
- 链接密度；
- 正文占比；
- JSON-LD / OpenGraph；
- 页面结构；
- 出链质量与数量；
- 站点模板指纹。

#### LinkTargetPredictor

链接尚未抓取时，只使用源页面可见信息预测目标：

- `href`；
- 锚文本；
- 锚文本周围文本；
- `title` / `aria-label`；
- DOM 路径与区域；
- 源页面主题和页型；
- URL 模板；
- 同站类似链接的历史结果。

输出：

- 目标主题命中概率；
- 目标页型概率；
- 噪声/死路概率；
- 预计相关子链接数量；
- 预计抓取成本。

二者形成延迟监督闭环：

```text
保存抓取前 link_features
        ↓
调度并抓取
        ↓
FetchedPageClassifier 生成实际结果
        ↓
回填 link outcome
        ↓
训练/更新 LinkTargetPredictor
```

---

## 3. 页型体系

### 3.1 不采用单一互斥枚举

页面可能同时具有多个属性：

- 搜索页也是列表页；
- 分类页也是导航页；
- 论坛主题页既是内容详情页，也是讨论页；
- 登录页既是表单页，也是阻断页；
- CAPTCHA 页面可能同时经历跳转；
- 列表页也可能是 SEO 垃圾页。

因此页型应采用分层、多标签和开放集结构。

### 3.2 推荐的多轴分类

#### 页面形态 `shape`

```text
detail
list
search
hub
form
resource
```

#### 语义子型 `subtype`

```text
article
product
thread
profile
documentation
media
download
```

#### 页面状态 `state`

```text
normal
redirect
login_required
captcha
consent
error
empty
```

#### 质量与风险 `quality`

```text
clean
duplicate
thin
spam
advertising
tracking
```

#### 抓取角色 `crawl_role`

```text
self_content
expander
dead_end
```

示例：

```text
论坛主题页：
  shape      = detail
  subtype    = thread
  state      = normal
  quality    = clean
  crawl_role = self_content + expander

搜索结果页：
  shape      = search + list
  state      = normal
  crawl_role = expander

登录页：
  shape      = form
  state      = login_required
  crawl_role = dead_end
```

### 3.3 第一阶段的最小页型集合

MVP 可先使用：

```text
detail
list
search
hub
action
interstitial
noise
unknown
```

并独立输出三个直接影响调度的值：

```text
P(self_content_hit)
P(expansion_value)
P(noise_or_dead_end)
```

页型是调度的中间信号，不应直接等价为“抓”或“不抓”。

---

## 4. 主题词与页型词的学习

### 4.1 共享词条表，分开记录信号

不需要维护两套重复的字符串词表。建议全局词条只存一次：

```text
term
  id
  normalized_text
  language
  first_seen
  last_seen
```

词条对不同任务的关联单独存储：

```text
term_signal
  term_id
  signal_kind       # topic / page_type / state / noise / action
  label_id
  channel
  score
  document_frequency
  host_frequency
  updated_at
```

同一词可以同时具有多个属性：

```text
“下一页”
  topic_score[*]          ≈ 0
  page_type[list]         = high
  action[pagination]      = high

“商品详情”
  topic[ecommerce]        = medium
  page_type[detail]       = high
  subtype[product]        = high

“TensorFlow”
  topic[machine_learning] = high
  page_type[*]            ≈ 0

“搜索”
  page_type[search]       = high
  action[search]          = high
```

### 4.2 必须保留出现通道

同一词在不同位置意义不同：

```text
title
body
url
anchor
around_anchor
form_label
aria_label
dom_attribute
```

例如“搜索”：

- 在页面标题中：当前页面很可能是搜索结果页；
- 在链接锚文本中：链接可能指向搜索功能；
- 在正文“搜索算法”中：可能只是主题词；
- 在 URL `/search?q=` 中：是极强的目标页型信号。

因此应学习：

\[
score(term, label, channel)
\]

而不是只维护一个普通词频。

### 4.3 页型词学习应结合结构特征

页型不能只靠关键词。页面结构通常更稳定，应共同使用：

- URL path 与 query 参数；
- DOM 标签分布；
- 表单类型；
- 正文文本比例；
- 链接密度；
- 重复卡片结构；
- 分页控件；
- 重定向历史；
- HTTP 状态；
- 同站 URL 模板；
- 页面模板指纹。

页型词可用类别相对其他类别的平滑 log-odds 或信息增益估计，并按通道分别统计。

---

## 5. 有界词表与分词学习

### 5.1 推荐结构

```text
固定 Base Tokenizer
    +
有界全局实体词典
    +
有界主题核心词典
    +
有界页型/状态词典
    +
小容量热词词典（TTL）
```

Base Tokenizer 可以使用：

- Unicode 字符；
- 字符 n-gram；
- 固定 SentencePiece；
- 英文、数字、URL 规则 token。

不应在每发现一个专有名词时就修改 Base Tokenizer。

### 5.2 无空格语言候选发现

中文、日文、泰文等语言可从标题、H1、锚文本和主体正文中枚举有限长度字符 n-gram，再结合：

- 内部凝聚度；
- 左右边界熵；
- 文档频率；
- 跨站点覆盖；
- 标题/锚文本加权；
- 主题区分度；
- 页型区分度；
- 抓取收益。

候选集合必须有界，可使用：

- Space-Saving / Misra-Gries 维护 Top-K 候选；
- Count-Min Sketch 近似统计已知候选频率；
- Reservoir Sampling 保存少量上下文样例。

### 5.3 词表容量治理

建议设置：

- 全局实体总上限；
- 每主题核心词上限；
- 每页型核心词上限；
- 每主题/页型热词上限；
- 候选池上限；
- 单站点最大贡献；
- 热词 TTL；
- 进入 core 的稳定窗口数；
- 替换滞回阈值，避免频繁进出。

词条淘汰可综合：

```text
priority
* recency_decay
* log1p(document_frequency)
* cross_host_factor
/ storage_cost
```

新词只有明显优于当前最弱词时才替换，防止词表抖动。

---

## 6. 页型动态追加

### 6.1 必须保留 `unknown`

所有已知类别置信度都低时，标记为：

```text
page_type = unknown
```

不要强行归入最接近的已知类型。

未知样本进入缓冲区，用于后续聚类与新类型发现。

### 6.2 两层动态类型发现

#### 第一层：自动发现站点局部模板类型

按以下特征聚类：

- URL 模板；
- DOM 指纹；
- 标签数量直方图；
- 链接密度；
- 表单结构；
- 主体区域结构；
- 文本/URL 的 hashed n-gram；
- 抓取结果与出链收益。

生成未命名局部类型：

```text
site:example.com/template:17
site:example.com/template:18
```

局部类型不必立即命名，也不会污染全局页型体系。即使不知道语义名称，也能直接用于链接排序。

#### 第二层：受控晋升为全局语义页型

候选模式满足以下条件后再晋升：

- 样本足够；
- 跨时间窗口稳定；
- 与现有类型有明显差异；
- 抓取收益特征不同；
- 最好跨站点或跨模板复现；
- 或者是某站点非常重要且稳定的局部类型。

流程：

```text
unknown / 高损失样本
        ↓
聚类
        ↓
候选页型
        ↓
人工或低频 LLM 命名、合并、选择父类型
        ↓
注册新 type_id
        ↓
训练新分类头
        ↓
历史回放与阈值校准
```

### 6.3 模型采用独立分类头

不建议固定 softmax：

```text
softmax(content, search, navigation, noise)
```

推荐 one-vs-rest / 多标签分类头：

```text
page_role_models = {
    "detail": binary_model,
    "list": binary_model,
    "search": binary_model,
    "hub": binary_model,
    "login": binary_model,
    "captcha": binary_model,
    "noise": binary_model,
}
```

新增类型时增加新分类头，旧模型可保持不变，再统一做概率校准。

### 6.4 类型治理

页型注册表建议包含：

```text
page_type
  type_id
  name
  parent_id
  scope           # global / site-local
  status          # candidate / active / deprecated
  version
  created_at
  sample_count
  confidence
  utility_profile
```

约束：

- 顶层类型尽量稳定；
- 新类型优先成为已有类型的子型；
- 单站特殊模板优先保留为 site-local；
- 样本不足不晋升；
- 长期无样本可废弃；
- 高相似类型定期合并；
- type_id 永不复用；
- 历史标签保留 taxonomy version。

---

## 7. 抓取优先级

搜索页、导航页不能简单过滤。它们自身内容价值可能低，但扩展价值可能高。

推荐优先级：

\[
priority(l)=
P(topic\mid l)
\left[
w_s P(self\_content\mid l)
+
w_e E(relevant\_children\mid l)
\right]
-
w_n P(noise\mid l)
-
fetch\_cost(l)
+
exploration(l)
\]

其中：

- `P(topic | l)`：目标主题命中概率；
- `P(self_content | l)`：目标自身为有效内容页的概率；
- `E(relevant_children | l)`：预计可发现的相关子链接数量；
- `P(noise | l)`：噪声、阻断或死路概率；
- `fetch_cost(l)`：渲染、跳转、登录、重复抓取等成本；
- `exploration(l)`：为避免自学习闭环漂移而保留的探索奖励。

建议保留 5%～10% 探索预算，采样低置信和未知链接。

---

## 8. 最小可落地模块

```text
learning/
    shared_feature_extractor.py
    fetched_page_classifier.py
    link_target_predictor.py
    bounded_term_learner.py
    page_type_registry.py
    unknown_clusterer.py
    priority_policy.py
```

### 8.1 SharedFeatureExtractor

生成固定维度特征：

- 字符 n-gram；
- 词 n-gram；
- URL token；
- query 参数；
- 锚文本；
- 周围文本；
- DOM 路径；
- DOM 区域；
- `rel` / `title` / `aria-label`；
- 页面结构；
- 站点模板。

### 8.2 FetchedPageClassifier

输出：

```text
topic_scores
page_role_labels
page_state_labels
noise_score
self_content_value
expansion_value
```

### 8.3 LinkTargetPredictor

输出：

```text
target_topic_probability
target_page_roles
target_noise_probability
expected_relevant_children
estimated_fetch_cost
```

### 8.4 BoundedTermLearner

维护：

```text
top topic terms per topic/channel
top page-role terms per role/channel
top state/noise terms
hot terms with TTL
```

### 8.5 PageTypeRegistry

管理：

- 页型层级；
- site-local / global；
- candidate / active / deprecated；
- taxonomy version；
- 新类型晋升和合并。

### 8.6 PriorityPolicy

统一计算链接调度分数，并记录每个分项用于解释和调试。

---

## 9. 分阶段实施顺序

### 第一阶段：粗粒度闭环

- 建立最小多标签页型；
- 建立 `self_content / expander / dead_end` 三个输出；
- 通过高精度规则对已抓页面生成弱标签；
- 训练简单线性模型或 LightGBM；
- 保留 `unknown`。

### 第二阶段：链接延迟监督

- 抓取前保存 link feature snapshot；
- 抓取后回填实际主题、页型、状态、噪声和出链收益；
- 训练 LinkTargetPredictor；
- 将预测分数接入抓取优先级。

### 第三阶段：有界词条学习

- 主题词、页型词和噪声词共享词条表；
- 按 `label + channel` 分开学习权重；
- 显式词表只保留 Top-K；
- 隐式模型继续使用固定维度 hashing。

### 第四阶段：未知页型发现

- 聚类 unknown 和高损失样本；
- 先生成站点局部模板类型；
- 受控晋升为全局子型；
- 新增独立分类头并回放历史样本。

### 第五阶段：按需增加词条准入模型

只有出现以下问题时再增加：

- 规则准入误差持续偏高；
- 候选规模过大；
- 词表 churn 明显；
- 人工/LLM 审核成本过高；
- 已积累足够正负标签。

模型只需预测“是否值得进入活跃显式词表”，不必承担完整 NER。

---

## 10. LLM 的低频辅助位置

LLM 不参与逐页推理，只用于：

- 冷启动时生成高精度页型规则；
- 对 unknown 聚类的少量代表样本命名；
- 判断候选新页型是否与已有类型合并；
- 生成少量弱监督标签；
- 提议关键词、DOM 模式和 URL 模式；
- 审查高影响但低置信的候选词；
- 将成熟经验蒸馏为规则或轻量模型。

随着规则、词表和模型成熟，LLM 调用频率应逐步降低。

---

## 11. 评估指标

### 11.1 链接调度

- 在固定抓取预算下的主题内容命中数；
- 前 K 个调度链接的精确率；
- 首次发现有效内容的抓取成本；
- 相关新页面发现速度；
- 噪声、阻断和重复页面占比。

### 11.2 页面分类

- 各页型/状态的 Precision、Recall、F1；
- 多标签校准误差；
- `unknown` 召回；
- 新类型发现后的聚类纯度；
- 跨站点泛化性能。

### 11.3 词表学习

- 主题词对分类/排序的增益；
- 页型词对目标页型预测的增益；
- 词表 churn；
- 词条平均生命周期；
- 单站点污染率；
- 有界容量下的替换收益。

### 11.4 抓取价值模型

- `self_content` 预测误差；
- `expected_relevant_children` 预测误差；
- 实际抓取收益与预测排序的相关性；
- 同等预算下相对现有策略的增益。

---

## 12. 最终架构原则

1. **共享候选与特征层，主题、页型、状态、噪声和抓取价值分别学习。**
2. **已抓页面分类与抓取前链接目标预测分开，用抓取结果构成延迟监督闭环。**
3. **显式词表有界，模型隐式特征空间固定；新词不依赖词表准入才能生效。**
4. **专有名词准入先用统计规则和容量治理，数据足够后再增加轻量模型。**
5. **页型采用分层、多标签、开放集结构，始终保留 unknown。**
6. **新页型先作为站点局部模板自动学习，再受控晋升为全局语义类型。**
7. **搜索页和导航页按扩展价值评估，而不是简单过滤。**
8. **LLM 仅用于低频冷启动、命名、弱标注和规则蒸馏，成熟后持续降低依赖。**
