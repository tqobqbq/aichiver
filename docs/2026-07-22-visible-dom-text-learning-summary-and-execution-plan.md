# 可见 DOM 与文本学习：讨论结论及执行方案

日期：2026-07-24
适用项目：`webarchiver`

本文把此前关于主题相关性、链接调度、文本表示、多语言词表、冷启动置信度和
多模型协同的讨论收敛为一个可执行的工程契约。它同时区分当前代码已经具备的
能力、仍未完成的效果验证，以及后续发布的验收条件。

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
                      └─ 以本批 INSERT 前持久历史分为三类：
                           EXISTING_UNFETCHED > NEW > EXISTING_FETCHED
                            └─ 只对最高非空可训练类做一次概率门；失败不降级
                                 └─ 同类内抽样，每页最多一个 fast-feedback ticket

fast-feedback ticket 立即抓取目标并产生新网页
    └─ 新网页的 page_topic_score / 质量 / 可见子链接反馈
          └─ 与 prediction-time attempt snapshot 配对形成 reward，更新 FTRL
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
哈希特征天然支持未登录词和新语言；词表则保留可解释的规范化字符串、匹配方式和
证据，供人审核、规则评分和 term mining 递归使用。FTRL 的哈希桶永远不能直接晋升为 APPROVED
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
| `Fast-Feedback Selector` | 三类硬优先随机策略 | 从已准入链接中选择每页最多一个即时抓取目标 | 不训练；三类概率按 generation 原子热更新 |
| `Term Miner` | 离线统计学习器 | 从正负正文提出候选词 | 批处理；不自动批准 |

因此当前系统不是三个或四个互相投票的黑盒模型。区域桶是局部结构事实，不是
`page-role` 模型；抓取 `state` 是执行事实，也不是 `content-state` 预测模型。

### 3.2 当前代码的文本链路

- `scoring/lexical.py`（`shared-lexical-v1`）统一做 NFKC、casefold、空白规范化、
  UAX #29 extended grapheme 切分、word/phrase 和 no-space n-gram；`regex` 已作为直接
  依赖声明。`scoring/text_tokens.py` 只是兼容入口，不再维护另一套边界规则。
- `candidate_discovery/features.py` 将 DOM 事实、word/phrase 特征和 2–6 grapheme
  n-gram 哈希到固定 2^22 维，并用高位 3 bit 编码 namespace。当前 namespace 包括
  `structure`、`anchor`、`context-left`、`context-right`、generic `context`、
  `lexicon` 和 `interaction`；每个文本 channel/stratum 使用固定盐的 deterministic
  bottom-k 预算，不再按文档开头做前缀截断。
- `scoring/term_mining.py` 已是两遍对比统计器：word unigram、2–3 word phrase、
  2–8 no-space grapheme n-gram，计算 document rate/lift、weighted log-odds、split
  PMI/internal cohesion、边界熵和 deterministic fixed-fold 证据；它学习的是主题候选
  字符串，不是通用分词器。
- `scoring/topic_terms.py` 和 `topic_page_scorer.py` 已通过共享 lexical matcher
  使用 word/phrase 边界与 no-space substring 两种明确语义；当前页面规则版本为
  `topic-page-rule-v2`，不再使用普通 substring 统计有空格短词。

### 3.3 状态矩阵与固定术语

| 名称 | 当前状态 | 本方案中的含义 |
| --- | --- | --- |
| `page_topic_score` | 已实现（`topic-page-rule-v2`） | 已抓取当前页的规则分/弱标签，不是概率，也不是页面 ML 准确率 |
| `expected_reward` | 已实现 | 对当前页中一个链接的目标页抓取后预期收益 |
| `confidence` | 已实现，效果待校准验证 | FTRL 对当前链接特征已有经验的保守可靠性，不等于严格正确概率 |
| `uncertainty` | 已实现 | 约定为 `1 - confidence` 的调度/诊断量 |
| `topic lexicon` | 已实现生命周期和候选报告，线上收益待验证 | 可解释、人工治理的字符串词表 |
| `hashed text features` | 已实现（`FEATURE_SCHEMA_VERSION=4`） | 不可逆的模型输入表示，不是词表 |
| DOM region | 已实现 | 有界结构桶，不是 `page-role` 模型 |
| `FastFeedbackClass` | 已实现 | 本批 INSERT 前持久 URL 历史，只控制采样，不是模型特征 |
| fast-feedback probability generation | 已实现 | 三类概率的不可变运行时快照；一次页面决策只读一个 generation |
| 抓取 `state` | 已实现 | 请求/调度事实，不是 `content-state` 预测 |
| page-role / content-state / site-type / cluster | 未建立 | 本方案明确不进入核心评分链路 |

“分词”在本文中只表示把文本编码为有限特征；对无空格语言，term mining 的边界
发现只承诺主题相关的候选边界，不承诺训练通用语言学 tokenizer。代码完成度和效果
验证必须分开记录：单元/集成测试通过不等于跨语言线上准确度已经证明。

---

## 4. 文本如何作用于预测模型

### 4.1 不需要语言学意义上的完美分词

FTRL 是稀疏线性模型，不能直接从原始字符串形成深层语义表示，因此必须有确定性
编码；但编码的目标是稳定泛化，而不是输出人类认可的词边界。当前实现使用：

1. `NFKC + casefold + whitespace normalization`；
2. 使用 `regex` 的 UAX #29 Unicode extended grapheme cluster（`\X`）切分，避免泰语、
   缅甸语、高棉语组合附标被拆坏；`regex>=2024.11,<2027` 已在项目依赖中显式声明，
   它只是稳定边界实现，不是语言专用分词器；
3. 有空格脚本的 word unigram 和 2–3 word phrase；
4. 所有语言都生成有界 grapheme n-gram，在线链接特征固定为 2–6；
5. term miner 对 no-space 语言单独使用 2–8 grapheme n-gram；这不是在线特征范围；
6. anchor/context 都采用有界预算，短文本自然保留，长文本不保留无限长整段。

grapheme n-gram 使用 punctuation-safe compact run：`第2章` 这类 CJK/数字混合串保持
连续，`foo-bar` 在连字符处断开。`no_space_only` 和 term miner 都按候选 gram 自身是否
含 no-space grapheme 过滤，不能因为父 run 含 CJK 就把其中纯 ASCII 子串错误标成
`no_space`。

FTRL 也不会自行学习 embedding、分词边界或 DOM×文本交互；所谓“隐式吸收页面形态”
是指它学习预先生成的结构、文本和少量交叉特征权重。复杂关系必须由有界 cross
feature 显式提供，并通过消融确认有效，不能假设线性模型会自动发现隐藏类别。

当前每个特征带明确 channel 前缀，再哈希：

```text
anchor_word=climate
anchor_ngram=cli
context_word=research
context_ngram=气候变化
dom_region=main
```

这样模型可以分别学习 anchor、上下文和结构信号，也不会因为同一字符串出现在不同
位置而错误共享权重。

### 4.2 有界预算和位置偏差控制

文本特征必须有上限，防止一个长页面产生无法控制的哈希集合，但不能简单取开头
八个 token。当前实现的预算和采样规则是：

- anchor、context-left/right 和 generic context 分别计算 word、phrase、ngram strata；
  每个文本 channel 的预算为 word 8、phrase 8、ngram 48；lexicon 命中特征另有 32
  项预算，interaction 另有 16 项预算；
- `extract_links` 提供 anchor 中心的左右上下文时，特征进入 `context-left`/
  `context-right`；无法可靠定位 anchor 时进入 generic `context`，不伪造方向；
- 超出各 stratum 预算的候选通过固定 channel/stratum salt 的 deterministic bottom-k
  采样选择，而不是按出现顺序截断；
- approved-term 命中走独立 lexicon channel，不与普通文本 token 争用同一预算；
- 使用 binary presence；如需频次，只使用小型饱和桶，不使用无限原始计数；
- 结构与文本组合特征只增加少量高价值交叉项，例如 `main × context_ngram`、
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
DOM 特征被见过，不能让完全陌生的文本获得高置信度。当前 coverage 以 structure、
anchor、context-left/right/generic 等主要输入 namespace 的几何组合为主，lexicon 和
interaction 仍是预测特征但不单独制造“已见过文本”的证据。任何 normalization、n-gram
范围、通道名、预算或 hash 算法变化，都必须提升 feature schema version 并废弃旧
权重/pending vector。

当前 `SparseFeatureVector=tuple[int, ...]` 仍保持整数 tuple，但 channel 身份已经通过
固定 hash namespace 可逆恢复；不新增另一种向量类型：

```text
namespace_bits = 3              # 8 个固定 namespace，保留少量空位
index = (namespace << 19) | low_hash_bits
channel_of(index) = index >> 19
```

`SparseFeatureVector`、pending 中的整数 tuple 和 WAFT record 已保持相同形状；当前
namespace 表、每 channel/stratum 桶预算和 schema 已一次性切换到
`FEATURE_SCHEMA_VERSION=4`。WAFT 读入旧 schema 会 fail closed；pending 是进程内易失
缓存，进程重启或切换期间必须 drain，不能让新旧 index 混用。

当前 `estimated_accuracy` 只能解释为“当前特征支持度与历史 prequential 二分类
表现的保守代理”。基础 `training_reward` 只有 `{0, 0.4, 1}`；最终
`shaped_training_reward` 为：

```text
duplicate ? 0 : max(training_reward * quality_factor, hub_credit)
```

当前非重复样本可取 `{0, 0.16, 0.2, 0.24, 0.4, 0.6, 1}`。它是连续弱效用标签，
不是主题概率；`correct_count` 仍用 `reward >= 0.5` 的方向阈值，因此
`estimated_accuracy` 只能叫 threshold-direction accuracy proxy。`page_topic_score`、
term miner 统计证据和 FTRL `confidence` 不能合并成一个总置信度。

校准分为两条独立曲线：

- `expected_reward` 对连续 shaped reward：报告按 prediction 分桶的均值、MAE/MSE；
- `confidence` 对方向是否正确：报告按 confidence 分桶的 reliability/ECE/Brier。

必须保存 prediction-time 的 `expected_reward`、`confidence` 和最终 outcome；不能在
模型已经更新后重新预测来冒充服务时的值。当前 pending snapshot 用 attempt id 防止
同一 URL 的旧结果串配，并与 fast-feedback 发布原子绑定；calibration sidecar 则同时
绑定 `FEATURE_SCHEMA_VERSION`、`model_update_count` 和具体 WAFT 文件的 SHA-256 digest。
sidecar 自己有 `FORMAT_VERSION=2`，因此按 confidence 分桶的计数、ECE/Brier 和 reward
MAE/MSE 不依赖 WAFT 全局计数，也不要求为了校准立刻提升 WAFT `_FORMAT_VERSION`。

### 4.4 Fast-feedback 硬优先级与运行时快照

链接入表时，URL pool 在本批持久 INSERT 之前保存 canonical identity 的历史快照：

```text
EXISTING_UNFETCHED  (持久行已存在，last_success_at 为空)
        > NEW       (本批 INSERT 前没有持久行)
        > EXISTING_FETCHED (持久行已存在，last_success_at 非空)
```

仅已准入、普通 `a[href]`、具有正数持久 URL id 且 feature vector 非空的候选进入
可训练池。选择器先取最高非空类，再读取一份三类概率的不可变 generation snapshot，
只对该类做一次概率门；门失败立即结束当前页面的 fast-feedback 决策，不向下一类
降级。同类候选才使用加权蓄水池，且每个来源页面最多发布一个 ticket。历史类只
影响调度，不进入 rule score、FTRL 特征、reward 或 calibration 标签。

三类概率通过 `/api/frontier/fast-feedback-policy` 的 PATCH 原子替换：controller
在锁内校验并合并完整配置、递增 `generation`，然后一次性发布不可变 snapshot。并发
读取者只能看到完整旧代或完整新代；一个页面及其诊断始终绑定同一 generation。热更新
只改变后续采样门，不重建模型、不追补 pending，也不改变已经发布 ticket 的服务快照。
当前控制面是单进程易失状态，API 明确返回 `scope=single_process_memory`、
`persistent=false`；不承诺跨进程广播或重启保留，多进程部署需更新实际 crawler 进程。

---

## 5. 词表如何学习

### 5.1 词表的职责

词表是可解释的主题知识，不是 FTRL 参数。它用于：

- `page_topic_score` 的冷启动和可审计规则；
- 链接 rule score 的 anchor/context 命中；
- term mining 的 blocked/approved 生命周期；
- 人工 review、证据展示和跨运行稳定性判断。

逻辑词表项至少需要可恢复：规范化字符串、匹配模式、generation、统计证据和状态
（`PENDING/APPROVED/REJECTED`）。当前 `TopicTermCandidate` 用 `term/status` 列和
`evidence_json` 保存 kind、snapshot generation/digest、运行版本与证据；matcher 会从
规范化 term 确定 word/phrase/no-space/literal 模式。原始显示形式和 language/script
尚未独立持久化，只是未来 review UI 需要时的可选展示字段，不能写成已经建成的 schema。

### 5.2 候选生成

从确定性的 capture 窗口中生成候选：

- 有空格语言：word unigram 与 2–3 word phrase；
- 无空格语言：在共享 lexical run 内生成 2–8 grapheme n-gram；
- 数字、标点、大小写和兼容字符先归一化；
- 记录每页 presence 与 occurrence 两套证据；
- 不从 URL、host、属性文本生成候选。

这不是训练一个通用 tokenizer，而是学习“在当前主题正例里哪些字符串具有稳定
主题边界”。如果语料中两个字符串始终完全共现，纯相关性无法识别哪个才是真正
主题词，必须依靠 hard negative、人工标签或额外结构证据。

### 5.3 对比统计、证据和审核门

单次 miner report 的统计资格由以下门控决定：

- 正例最小文档数/文档率、背景文档率上限和平滑 document-rate lift；
- 每文档 presence 一票的 document statistics，以及 occurrence 作为次级证据的
  weighted log-odds；
- 无空格候选左右边界熵达到阈值；
- phrase/no-space 候选的内部凝聚度（split PMI）达到阈值；
- deterministic fixed-fold 统计会记录 `qualified_fold_count`、`eligible_fold_count`
  和 `fixed_fold_stable`，但不会把单次 `outside_top_k` 当成负证据。

语料治理和运行证据已经在 `application/topic_term_mining.py` 落地：

- 人工 `STRONG/IRRELEVANT` 优先于规则分，`WEAK` 和中间分数进入灰区；
- 每个不可变 URL/capture 关系独立进入语料，不做跨 capture 正文去重；人工标签只约束
  对应 URL；`corpus_ready=false` 时显式返回且不追加 pending run；
- run identity 同时摘要 lexicon snapshot、capture identity、正/背景 bucket、标签来源、
  scorer/generator 版本、完整参数和 `per_corpus_limit`；相同 URL/capture 在人工重标后
  不会误复用旧 run；
- 每个 pending 候选在可运行的窗口中记录 selected、qualified、not-observed/缺席、
  overlap、成员采样和失败 reason；窗口独立性是最多 32 个样本的近似 Jaccard，阈值
  为 overlap `<= 0.8`；
- 最近两次 `qualified && independent` run 的正向 log-odds 达到稳定条件后才标记
  `independent_windows` review-ready；当窗口重叠过高但 deterministic fixed folds
  稳定时，才使用显式 `fixed_folds` fallback；overlap、稳定性和 fallback 只能读取相同
  `contract_digest` 的历史，不能把不同词表代次或参数的 run 混成独立证据；
- 页面正文 SHA/SimHash、跨 capture exact/near-duplicate 分组和 duplicate reward gate
  均已按范围决定删除；它们不是后续 rollout 待办。

`MiningReport` 为既有和新候选返回 reason-coded outcome（包括 `not_observed`、
`corpus_not_ready`、DF/rate/lift/boundary/cohesion/log-odds 拒绝及 `outside_top_k`），
因此审核队列不会把“没进 top-k”误写成负证据。`PENDING` 词不能回流运行时 profile；
只有人工 `APPROVED` 才能影响下一代 page score，`REJECTED` 不能自动复活。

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
  -> fast-feedback 立即抓取目标的真实结果生成 LinkReward FTRL reward
  -> Term Miner 对比正文提出候选词
  -> 人工 APPROVED
  -> 新词进入下一代规则 profile
```

FTRL 不能自动批准词；term miner 的候选不能影响生成同一代正负标签；同一个 capture
window 不能重复计为独立证据。这样可以协同利用页面结果、链接上下文和词表，但不会
形成自我证明的闭环。

fast-feedback 的 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 只是一条硬调度顺序，
不是额外监督信号。历史 capture reward 不回放到新的链接上下文，旧/新预测也不平均
成伪标签；没有立即目标抓取结果就没有 FTRL update，也没有 calibration evidence。

这里的“协同”不是多个同目标模型投票，也不保证准确度必然上升。它的可验证收益是
让不同来源的证据互补：规则提供高精度冷启动先验，FTRL 学习链接上下文与实际抓取
结果之间的偏差，term miner 提供可解释的新词。必须通过规则-only、FTRL-only 和
联合方案的消融实验确认是否真的改善，而不能凭模型数量推断准确度提升。

### 6.2 在线链接训练

训练样本只在以下条件全部满足时产生：

1. 候选是从可见 `<a>` 提取的链接；
2. 它属于本批最高非空的可训练历史类，并通过该类唯一一次概率门；
3. 被 fast-feedback 发布，且 pending 中有该 attempt 的抓取前 feature vector 与 served snapshot；
4. 该 ticket 立即抓取成功并得到 HTML；
5. 目标页面有可计算的 readable text/page score；
6. reward 由这次目标结果的 page score、可读性和可见子链接 hub credit 组成，并限制在 `[0,1]`。

失败、超时、challenge、非 HTML、pending miss 或过期样本丢弃，不自动转成主题负例。
这避免把网络传输失败错误地教给相关性模型；历史 reward replay 和预测伪标签也不在
训练路径中。

### 6.3 是否需要页面级可训练模型

第一阶段不增加独立 `PageTopicModel`：规则 `page_topic_score` 已经承担冷启动教师和
term mining 分桶职责，额外页面模型在没有可靠标签时只会复制规则偏差。只有当项目
积累了独立人工页面标签、明确 held-out 评估集，并证明规则分成为瓶颈，才考虑增加
页面级模型；即使增加，也应与链接 FTRL 分开校准，不能把两个输出混成一个标签。

---

## 7. 分阶段状态与剩余执行

核心代码链路已经完成 Phase 1–5 的实现切换；下面的“已完成”指代码和针对性测试
已经存在，不表示跨语言效果、线上收益或发布安全已经证明。剩余工作集中在
benchmark、消融、replay 和 rollout gate，不应再次施工已列出的模块。

### Phase 0：契约和基线（契约已落地，基线仍待完成）

已落地 visible-DOM-only 输入边界、链接/页面/语料三个预测对象的命名、URL 不变性
测试，以及 URL 安全/身份与主题特征的分离。仍需完成一次全依赖图审计，并记录可复现
的冷启动、旧模型迁移和 URL-aware 对照基线；不能只靠字符串搜索证明没有泄漏。

交付物状态：契约测试已存在；benchmark baseline、replay trace 和最终迁移清单未完成。

### Phase 1：共享 Unicode lexical 基础层（已实现）

`scoring/lexical.py` 已提供 `shared-lexical-v1`：NFKC/casefold/空白规范化、`regex`
UAX #29 `\X`、word/phrase/no-space n-gram 和明确的 matcher mode；`regex` 已在
`pyproject.toml` 显式声明。针对性测试覆盖组合字符、ZWJ、泰文、老挝文、高棉文、
缅甸文和 CJK Extension B 等边界。完整的跨脚本真实网页召回、成本和混合脚本行为仍
需 benchmark 验证。

### Phase 2：链接模型文本特征（已实现，效果待验证）

当前 `candidate_discovery/features.py` 使用 2–6 grapheme 在线范围、word/phrase
strata、generic context 和固定 namespace bottom-k；`SparseFeatureVector`、pending
cache、WAFT record 保持整数 tuple。Phase 1–3 的特征切换已经合并为一次
`FEATURE_SCHEMA_VERSION=4` bump，旧 WAFT 会 fail closed。仍需通过 benchmark 测量
通道覆盖、hash collision、固定采样的语言/位置偏差和长期 replay 表现。

### Phase 3：运行时词表匹配（已实现）

page scorer、link rule scorer 和 term matcher 已共享 lexical boundary 语义：word/phrase
按 token/span 匹配，no-space term 按 substring 匹配；`TOPIC_PAGE_SCORER_VERSION` 为
`topic-page-rule-v2`。profile 目前从规范化 term 推导匹配模式，`LexiconSnapshot` 记录
normalization/matcher/candidate-generator 版本；没有另建 `GroupedFeatureVector` 或
要求数据库新增 match-mode 列。剩余工作是对短词、连字符、组合字符和重叠词做跨数据集
误报评估。

### Phase 4：多语言 term mining（实现已完成，晋升效果待验证）

以下能力都已经在 `scoring/term_mining.py` 与 `application/topic_term_mining.py`
实现：

- word unigram、2–3 word phrase、2–8 no-space grapheme n-gram；
- 两遍候选流程、DF/rate/lift/log-odds、split PMI/internal cohesion、边界熵和
  reason-coded `MiningReport`；
- STRONG/IRRELEVANT 优先、WEAK/灰区抑制和 `corpus_ready=false`；每个 URL/capture
  identity 独立投票，不做正文签名分组；
- 每个 pending term 的 selected/qualified/缺席 run、窗口样本/overlap、最近两条
  独立 qualified run 的 log-odds 稳定性，以及高重叠时的 deterministic fixed-fold
  fallback；
- content-addressed `LexiconSnapshot`（generation、digest、版本字段）。

未完成的是效果和策略决策：评估 2–8 的内存/CPU、重复 capture 对语料分布的影响，
以及真实 review/promotion 后的词表增益。页面内容去重不在本轮范围内。

### Phase 5：置信度和主动学习（启发式与 sidecar 已实现，校准仍待验证）

已实现先预测后更新、namespace coverage、冷启动 `confidence=0`、prequential 方向
统计、attempt-id 防串配、原子 fast-feedback/pending 发布、绑定 WAFT SHA-256 digest 的
连续 reward/confidence 两条 prediction-time calibration sidecar 曲线，以及可选的
uncertainty-weighted fast-feedback。当前 `confidence` 仍是保守 reliability proxy，
不是 held-out 概率校准；below-floor admission exploration、样本量阈值和主动学习策略
要在 replay/消融后单独决定。

fast-feedback 已实现三类持久历史 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 的
硬优先选择：只对最高非空可训练类使用该类概率，单次失败不降级，每页最多一个。
`FastFeedbackProbabilityController` 用不可变 generation snapshot 原子热更新三类概率，
页面决策诊断记录 class counts、命中类、概率、reason 和 generation；该控制面不产生
训练标签。在线更新仍只接受 ticket 立即抓取后的真实 HTML reward，不执行历史 reward
回放或预测自蒸馏。

fast-feedback 队列项携带不可复用的 attempt token；普通 sweep 不从全局 pending 自动
认领 token。exclude、抑制/删除、ghost 超时、重排失败、抓取终止和 runtime queue clear
都会按 token 删除对应 snapshot；rate-limit defer 则在同一个 `SweepItem` 中保留 token，
直到后续一次成功或终止。queue clear 与 poll/publication 有短临界区协调，但它只清待选
状态和易失 snapshot，不承担取消正在执行 worker 的职责。

### Phase 6：验证、迁移和发布（未完成）

- 运行 targeted tests、全量测试（区分已有无关失败）、`compileall` 和 `git diff --check`；
- 在 WebKB/本地多语言 fixture 上报告 visible-DOM-only 的规则-only、FTRL-only、联合
  消融，并按 script、anchor/context、页面位置分层；
- 建立 deterministic replay，检查 schema v4、calibration sidecar、pending miss、三类
  hard-priority/generation 决策和 reward 采样的可重放性；replay 只重放评估轨迹，不能
  把历史 outcome 再写成在线训练更新；
- 评估碰撞、bottom-k 固定采样偏差和采集成功偏差后，设置 production rollout gate；
- 清理旧 WAFT/pending 运行状态并验证 review API 不泄露 URL 主题证据。

### 阶段与文件映射

| 阶段 | 实现状态 | 主要生产模块 | 主要测试落点 |
| --- | --- | --- | --- |
| Phase 0 | 契约已实现，基线待补 | `parsing/links.py`、`candidate_discovery/pipeline.py`、运行契约文档 | `test_candidate_discovery.py`、`test_link_extraction_context.py` |
| Phase 1 | 已实现 | `scoring/lexical.py`、`scoring/text_tokens.py`、`scoring/unicode_scripts.py` | `test_lexical.py`、`test_text_tokens.py` |
| Phase 2 | 已实现，效果待验证 | `candidate_discovery/features.py`、`ai/online_model.py`、`candidate_discovery/pending.py` | `test_candidate_discovery.py`、`test_online_model_persistence.py` |
| Phase 3 | 已实现，误报待评估 | `scoring/topic_terms.py`、`topic_page_scorer.py`、`topic_link_scorer.py` | `test_topic_page_scorer.py`、`test_topic_link_scorer.py` |
| Phase 4 | 已实现，晋升效果待验证 | `scoring/term_mining.py`、`application/topic_term_mining.py`、review payload/routes | `test_term_mining.py`、`test_topic_term_mining_job.py`、review route tests |
| Phase 5 | 启发式/sidecar 已实现，校准待验证 | `ai/online_model.py`、`candidate_discovery/pending.py`、`ai/calibration.py` | online persistence、calibration、active-learning tests |
| Phase 6 | 未完成 | 配置、benchmark、replay、发布脚本和运行契约文档 | 全量 suite、compileall、diff-check、visible-DOM benchmark |

`LexiconSnapshot` 已经是由当前 profile、批准词、generation、normalization/matcher/
candidate-generator 版本计算出的不可变运行时对象及 digest，并写入 mining run evidence；
当前不新增独立生产表。只有 JSON/evidence 无法可靠表达生命周期时，才评估独立持久化
结构。

### 与 2026-07-18 计划的归并关系

- 旧计划 P3 的 CJK run+bigram、P4 的 post-fetch 标签和 PENDING evidence，以及本计划的
  grapheme、namespace/预算、phrase/2–8/PMI、fixed-fold 和 snapshot 均已
  在当前代码落地；旧计划中的对应施工段落不再作为待办；
- 旧计划 P0/P1 的 benchmark parity、replay trace 仍是 rollout 前置，不被本计划替代；
- 旧计划的 below-floor admission exploration 与现有 uncertainty weighting 分开，前者
  在 replay/消融之前不启用；
- 本文档是后续 visible-DOM topic-learning 的执行主文档，旧计划中的重复施工段落只保留
  历史记录，不再作为独立待办队列。

---

## 8. 数据、版本和可审计性

### 8.1 持久化边界

- `get_urls` 只保存 URL 身份和抓取/评分事实；
- pending cache 保存短期 URL id、时间和 feature vector，不保存 host 画像或源目标
  主题边；
- WAFT 保存权重、优化器状态、feature observation、prequential 统计；
- `TopicTermCandidate.evidence_json` 保存文档率、occurrence、log-odds、边界/凝聚度、
  window history 和 review 状态；
- `LexiconSnapshot` 以 generation/digest、规范化/匹配/候选生成版本和批准词集合标识
  当前不可变 profile；具体候选 kind/match mode 与统计写在 mining evidence 中。

### 8.2 必须版本化的内容

以下任一变化都要提升相应版本，并使受影响的模型经验或 mining evidence 失效：

```text
normalization / grapheme iterator
candidate generator / n-gram range
feature channel naming / sampling budget
hash algorithm / HASH_DIM
matcher semantics / page scorer weights
```

当前实际版本为：`FEATURE_SCHEMA_VERSION=4`、WAFT `_FORMAT_VERSION=3`、
`TOPIC_PAGE_SCORER_VERSION="topic-page-rule-v2"`、`_EVIDENCE_PROFILE="content-term-mining-v5"`、
`_LEXICAL_VERSION="shared-lexical-v1"`、`_CANDIDATE_GENERATOR_VERSION="contrastive-miner-v5"`，
以及 calibration sidecar `FORMAT_VERSION=2`。Phase 1–3 的特征变化已经合并成一次 v4
cutover；未来若同时改多个特征维度，也只做一次 schema bump，不按历史 phase 重复清零。
页面 reward 语义和 miner 语义使用各自的 scorer/evidence/candidate-generator 版本字段
标识（当前代码没有另一个未使用的 `REWARD_SCHEMA_VERSION` 或 `MINER_SCHEMA_VERSION`
常量）。旧模型不能静默加载；人工批准词表和 FTRL 权重生命周期分离，模型重置不能丢失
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
- 长 context 的后段证据不会因固定前缀截断而系统性丢失；固定 bottom-k 的抽样偏差仍需
  单独测量；
- spaced 短词不会误命中更长词；no-space term 仍可按子串匹配；
- 特征数量有界，hash schema 变更可检测。

### 9.3 训练与置信度

- 零更新时 `expected_reward=0.5`、`confidence=0`、`estimated_accuracy=0`、
  `uncertainty=100`；
- 三类齐全时 `EXISTING_UNFETCHED` 胜出，缺少它时 `NEW` 胜
  `EXISTING_FETCHED`；跨类 priority weight 不能越级；
- 只对最高非空可训练类使用一次概率门，失败后不选择低类；每页最多发布一个 ticket；
- 三类概率热更新时 reader 只能观察完整旧/新 generation，一次页面决策不能混代；
- 失败/超时/非 HTML 不会生成主题负例；
- 训练前缓存的链接特征与训练更新使用同一向量；
- 历史 capture reward 不会被重新训练，旧/新预测不会生成伪标签；只有 ticket 立即抓取
  目标的真实 reward 调用 FTRL update；
- 置信度随有效证据和 prequential 可靠性增长，而不是随规则分增长；
- 连续 reward 和 confidence 使用不同的 prediction-time 事件与指标；按 confidence
  分桶的 ECE/Brier 不能由现有全局计数恢复；没有足够样本时明确标注“启发式可靠性
  估计”而非概率校准；
- FTRL 预测不能直接批准词表候选。

### 9.4 词表学习

- 正例高频但背景高频的词被拒绝；
- 每个 URL/capture identity 独立投票，不按正文相同与否合并；
- 没有足够正负语料时不产生高置信候选；
- 独立窗口、缺席、reason-coded 失败和负向结果都可审计，`outside_top_k` 不被当成负
  证据；高重叠窗口只有 fixed-fold 稳定时才可走显式 fallback；
- 只有人工 APPROVED 词进入下一代 runtime profile；
- 多语言候选保留规范化 term、候选 kind/match mode 和统计证据；当前未单独保存原始
  显示形式或 language/script。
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
  标签级排除、document presence 和正负对比缓解；
- 只从成功 HTML 生成 reward 会产生采集成功偏差，benchmark 必须分别报告“未获得
  标签”和“得到低 reward”，不能把两者混合；链接模型只能学习成功抓取页面中的
  主题收益，无法学习超时、challenge 或不可达原因，这些继续由安全/调度事实处理；
- feature hashing 存在碰撞，多语言 n-gram 增多后要监控活跃桶数和碰撞敏感性；
- 固定 channel/stratum salt 的 bottom-k 采样是可复现的，但也意味着同一个 token 在全
  语料中的存活是确定性的；某些高 rank n-gram 可能系统性永远进不了特征。这是为预算
  隔离和 replay 稳定性接受的偏差，必须按 channel 监控 coverage，并在 benchmark 中
  与替代 salt/全量小样本对照；
- miner 的 2–8 n-gram 会放大 CJK 长 run 的候选和邻接内存；当前两遍法先做便宜的
  DF/rate 门控后才为 survivors 分配边界邻接表，但第一遍仍保留候选和 cohesion 计数，
  真实语料的 CPU/内存峰值仍未完成测量；
- 相同正文的不同 capture 会独立进入 term-mining 语料，重复采集可能改变样本分布；
  当前不以页面签名纠正这一偏差，必须在语料采集与 benchmark 中单独观测；
- 弱 page score 不是校准概率，不能直接作为“页面模型准确率”展示；
- fast-feedback 的硬优先级会改变三类样本的观测分布；长期未成功的 URL 可能持续
  占据 `EXISTING_UNFETCHED` 高类。当前用每类独立概率、同类加权随机和每页一个上限
  控制采样，必须按 class/reason/generation 监控并通过消融调参，不能把该分布误当总体；
- URL 安全门、robots 或网络策略变化可能改变哪些样本能被观察到，但不能改变已经
  提取出的主题特征或把未观察结果写成负例。

---

## 11. 当前状态与下一步

已经完成的代码改造包括：DOM/context-only 链接证据、独立 URL 安全门、共享 UAX #29
lexical 层、schema v4 namespace/bottom-k 在线特征、topic-page-rule-v2 matcher、三类
hard-priority fast-feedback 与 generation 热更新、2–8
多语言 term miner 与完整运行证据、content-addressed `LexiconSnapshot`、
WAFT 冷启动置信度与 prediction-time calibration sidecar，以及人工批准词表门控和删除
site-type/旧 URL-aware 主题分支。

下一步优先级是：

1. 完成 WebKB/多语言 benchmark，报告规则-only、FTRL-only、联合方案和按 channel/script
   分层的 precision/recall、ranking 和 coverage；
2. 用 deterministic replay 验证 schema v4、prediction-time calibration、pending
   miss、reward shaping 和 bottom-k 的可重放性；
3. 进行规则-only/FTRL-only/joint、不同 n-gram 范围、固定 folds 和 channel budget
   的消融；
4. 评估重复 capture/采集成功偏差和真实人工 APPROVED 后的词表增益，再设置 production
   rollout gate。

在这些验证完成前，不增加 `content-state`、显式 `page-role`、`site-type` 或生产
聚类模型。这样系统保持少量组件、清晰的预测对象、可解释的词表和可审计的训练闭环，
同时把“代码已实现”和“效果已证明”明确分开。
