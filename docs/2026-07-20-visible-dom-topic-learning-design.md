# 可见 DOM 与上下文驱动的主题学习设计

日期：2026-07-20

## 1. 决策摘要

候选链接的主题相关性、优先级学习和词表扩展只使用网页中可观察到的
DOM 结构、链接可见文本及其可见上下文。域名、apex、完整 URL、URL path、
query、suffix、scheme、同域关系和隐藏属性不得进入相关性判断。

这是一项目标架构切换，不保留旧的 URL-aware 相关性分支，也不为旧模型权重
增加兼容层。旧 WAFT 权重的特征语义已经失效，部署时必须重置并重新训练。

URL 仍是抓取系统的必要身份和安全输入，只允许用于：

- URL 解析、规范化和 canonical 去重；
- 协议、本地地址、凭据、控制字符等安全硬门；
- tracking/session 参数剥离；
- robots、限速、路由、请求发送、artifact/capture 归属；
- 资产类型的传输处理。

这些用途不得给主题相关性或学习优先级加减分。

## 2. 明确不做

- 不建立 site-type 模型；
- 不做同一站点长期自适应调度；
- 不把 host/apex/domain 作为模型特征、词表证据或 term promotion 门；
- 不从 href、path、query 或域名中提取主题词；
- 不用 `title`、`aria-label`、`rel`、`data-*` 等不可见属性补充链接文本；
- 不运行浏览器 computed-style 可见性检查；
- 不检查 `hidden`、`aria-hidden`、`display:none`、`visibility:hidden`；
- 不增加按语言路由的第三方分词器或运行时逐页 LLM；
- 不保留 URL-aware scorer 作为兼容模式。

## 3. 核心不变性

对任意两个候选链接，只要来源页 DOM 布局、链接节点可见文本及上下文相同，
改变 href、域名、path、query、fragment、title、aria-label 或 rel 后，相关性
规则分、在线模型特征向量和最终主题优先级必须保持相同。

形式化地：

```text
visible_topic_features(DOM, link_node, href=A)
  == visible_topic_features(DOM, link_node, href=B)
```

URL 安全门可能对 A/B 给出不同的“能否抓取”结论，但安全结论必须与主题分数
分离，不能以 penalty 或 feature 的形式渗入模型。

在候选均通过安全门且主题分数相同的情况下，页面安全上限、概率带和基准 seed
选择也不得用 URL 字符串、path 深度或域名打破平局；应保留 DOM 发现顺序或使用
与 URL 语法无关的显式随机顺序。

## 4. 可使用的候选链接证据

### 4.1 文本证据

- `<a>` 节点的文本节点，经 Unicode casefold 和空白规范化；
- 最近有意义 DOM 容器中的前后文本；
- 同一上下文窗口内的标题、段落、列表项等真实文本节点；
- 来源页面用可读正文得到的 topic score，仅作为页面级上下文先验。

文本提取采用最简单的静态 DOM 近似：排除 `script`、`style`、`noscript`、
`template` 以及不属于页面正文的 `head/title` 标签。其余 DOM 中存在的文本即使实际 CSS 隐藏，
也允许进入特征；这是刻意接受的低成本近似。

### 4.2 结构证据

- 语义区域：`main`、`article`、`nav`、`aside`、`footer`、`comment`、`related`；
- 有界祖先标签路径；
- 最近上下文容器的标签；
- 链接在容器中的位置桶；
- 容器内链接数量桶、文本长度桶和链接密度桶；
- 是否位于列表项、表格单元、标题或正文段落；
- DOM source tag/attribute 类型仅作为结构事实，不作为词汇来源。

class/id/role 只允许归纳为有限的布局区域标签，原始 token 不进入主题词或
哈希特征，避免模型记忆站点模板命名。

### 4.3 明确禁止的特征

```text
scheme, host, apex, same_domain,
path, path_token, path_depth, suffix,
query, query_key, query_shape,
target_url_text, likely_content_path,
href text, title text, aria-label text,
nofollow/search/query-heavy/repeated-path relevance penalties
```

`nofollow`、query trap 等可以继续作为独立抓取策略事实，但不得训练主题模型，
也不得改变 topic/relevance score。

## 5. 链接评分架构

### 5.0 系统中有几个模型

严格区分“可训练模型”和“确定性/统计组件”后，目标系统包含一个在线模型、两个
规则评分器和一个离线统计学习器，而不是多个互相投票的黑盒模型：

| 组件 | 类型 | 输入 | 输出 | 是否在线训练 |
| --- | --- | --- | --- | --- |
| Page Topic Scorer | 可解释规则评分器 | 抓取后正文与已批准词表 | `page_topic_score` 0-100 | 否；词表经人工审批演进 |
| Visible-Link Prior | 可解释规则评分器 | anchor、上下文、DOM 结构、来源页分 | `rule_score` 0-100 | 否；代码常量 |
| Hashed FTRL | 在线逻辑模型 | 同一组可见文本/DOM 哈希特征 | `expected_reward`、`confidence` | 是；fast-feedback 单样本更新 |
| Term Miner | 对比统计学习器 | 正负正文语料 | 待审主题词及统计证据 | 离线批处理，不自动批准 |

`page-role/state/site-type` 模型本次均不建立。`state` 仍可作为抓取执行事实存在，
但不能参与主题相关性。这样避免多个弱模型在标签极少时互相复制错误，也完全
符合“不看域名、不做长期站点自适应”的约束。

### 5.1 规则评分

规则评分只表达可解释的高精度先验：

```text
relevance =
    visible anchor topic matches
  + visible surrounding-text topic matches
  + approved-term matches
  + main/article context bonus
  - nav/footer/aside/related/comment context penalty
  - visible negative-term matches
```

发现价值只使用 DOM 结构，如主区域链接、小型语义列表、正文段落中的链接。
不得再通过 `/thread/`、`/article/`、`/tag/` 等 URL token 推断发现价值。

### 5.2 在线模型

保留单个 hashed FTRL expected-reward 模型，输入仅包含：

```text
anchor_token=...
context_token=...
dom_region=...
ancestor_path=...
container_tag=...
container_link_count_bucket=...
container_text_length_bucket=...
link_position_bucket=...
source_topic_bucket=...
matched_visible_signal=...
```

模型预测 `expected_reward` 和独立的 `confidence`，使用以 0.5 为中性点、再按
置信度收缩的融合：

```text
ml_adjustment = (expected_reward - 0.5) * confidence * scale
priority = clamp(rule_score + ml_adjustment)
```

冷启动权重为零时输出：

```text
expected_reward = 0.5
confidence = 0
evidence_count = 0
feature_coverage = 0
estimated_accuracy = 0
ml_adjustment = 0
```

因此没有训练时真正起作用的是可解释规则先验，而不是伪装成已训练的模型。
没有 anchor/context 文本时仍可使用结构特征，但必须保持低置信度；不能偷看
URL 填补证据。

置信度不是预测值离 0.5 的距离，也不是随训练次数盲目上升。模型在每次更新前
记录 prequential（先预测、后见标签）结果：

- `update_count`：收到的有效弱标签数；
- `correct_count`：更新前二分类方向正确的次数；
- `absolute_error_sum`：更新前预测与 reward 的累计绝对误差；
- `feature_observations[index]`：每个哈希特征真正参与训练的次数。

推理时计算当前特征的保守中位观测数 `evidence_count`、非零观测比例
`feature_coverage`，再计算：

```text
per_feature_support_i = 1 - exp(-feature_observation_i / 8)
feature_support = mean(per_feature_support_i) * feature_coverage
update_support = 1 - exp(-update_count / 32)
estimated_accuracy = 0                                      if update_count = 0
                    else feature_support
                         * (correct_count + 1) / (update_count + 2)
mae_reliability = 1 - mean_absolute_error
confidence = feature_support * update_support
             * (global_smoothed_accuracy + mae_reliability) / 2
```

所有分量夹到 `[0,1]`。当前特征全部未见时 `feature_coverage=0`，置信度严格为
0；仅少数结构特征见过而大部分文本特征未见时，覆盖率会把置信度压到接近 0。
这比单纯报告全局准确率更符合“模型知道自己没见过”的需求。
它是一个轻量、可审计的可靠性估计，不声称是严格的贝叶斯后验。后续若有足够
人工标签，可再用 held-out isotonic/Platt calibration 替换可靠性项。

`get_urls.uncertainty`、候选诊断和主动学习队列统一保存模型不确定度，而不是
规则分数的反值：

```text
uncertainty_score = round((1 - confidence) * 100)
```

因此冷启动时即使可见主题词让规则分达到 100，模型不确定度仍是 100；规则先验
负责立即产生作用，模型置信度只陈述“这个可训练模型对当前特征是否有经验”。

### 5.3 标签与训练

训练仍来自抓取后弱监督：成功 HTML 页的 `page_topic_score`、可读性折扣和
有界 hub credit。失败、challenge、非 HTML 不作为主题负例，避免把传输状态
误写成主题标签。

每个来源页最多选择一个 fast-feedback 候选；pending cache 只保留 URL id、时间戳
和新的可见 DOM 特征向量，并且只按全局容量与 TTL 淘汰。不得记录 apex，也不得
用每域名配额改变训练样本留存。特征 schema 改变后旧 WAFT 文件必须被拒绝并将
内存模型清零，或显式删除后重建。

训练标签的完整来源为：

```text
抓取成功且 Content-Type 为 HTML
  -> 从正文计算 page_topic_score
  -> 可选页面质量折扣
  -> 有界 relevant-child / hub credit
  -> shaped reward [0,1]
  -> 使用抓取前缓存的同一条 link feature vector 更新 FTRL
```

失败、超时、challenge、非 HTML、pending miss/过期都只丢弃训练样本，不能被
解释为主题负例。人工页面标签用于评估和主动学习治理；当前在线主路径不会在
没有明确接线的情况下偷偷混入人工标签。

## 6. Page Topic Score

页面级评分继续只使用可读正文与词表：canonical name、aliases、
transliterations、approved terms 和 negative terms。它不得读取页面 URL、域名或
capture 所属 apex。

当前固定权重规则可以作为冷启动标签生成器，但后续应把衍生词的统计置信度
作为 bounded weight，而不是永久把所有 approved term 视为同权。该升级不在
本次最小重构的阻塞路径中，term candidate evidence 必须先保留足够信息。

当前计算方式为：

```text
25 * distinct(primary term hits, cap=2)
+ 10 * distinct(approved term hits, cap=3)
+ 20 if primary-term total occurrences >= 5
- 25 * distinct(negative term hits, cap=2)
```

结果夹到 0-100。`primary` 包含 canonical name、aliases、transliterations；
输入先通过 readable-text 提取和 Unicode 归一化。没有主题画像时返回中性 50，
有画像但没有可读正文时返回 0。该分数不是神经网络概率，而是透明、稳定、可在
零数据时立即运行的弱监督标签生成器。

## 6.1 极少监督下如何协同而不自我强化

采用“有向教师链”而不是多个模型互相打伪标签：

```text
人工定义初始主题词
  -> Page Topic Scorer 产生高精度弱标签
  -> FTRL 学习哪些可见链接上下文会导向高 reward 页面
  -> Term Miner 对比高分正文与低分正文，提出新词
  -> 人工 APPROVED 后才回流 Page Topic Scorer
```

关键控制是单向门：FTRL 预测不能直接批准词；PENDING term 不能进入运行时词表；
同一 mining run 不能重复累计；至少两个稳定 run 才标记 `review_ready`；被拒词
不会被自动复活。少量人工时间应优先花在边界页面和 `review_ready` 词，而不是
随机标注。这样可以协同学习，但不会形成“模型 A 的猜测被模型 B 当真，再反过来
证明模型 A 正确”的闭环。

## 7. 无 host 的多语言 Term Mining

### 7.1 语料划分

每次离线运行从确定性 capture 窗口加载可读正文，现场执行
`score_topic_page()`：

```text
score >= positive_threshold   -> positive corpus
score < background_threshold  -> background corpus
otherwise                     -> grey band, ignored
```

不得查询或记录 apex/host 作为候选条件。输入 digest 只由 capture/url id、
profile、scorer version、参数和正文集合身份构成。

### 7.2 候选生成

- 有空格/拉丁文本：Unicode/ASCII word candidate；
- 中日韩、泰语、老挝语、高棉语、缅甸语及其他连续 run：有界 2-4 字符
  n-gram；先做 NFKC 归一化，支持 CJK 扩展字符；
- 保留完整字符序列的 occurrence/document frequency；
- 使用左右边界熵过滤固定上下文中的子串，run 首尾作为真实边界；
- 不增加外部分词依赖。

### 7.3 对比统计

候选必须满足：

- positive document frequency 下限；
- positive document rate 达到下限，background document rate 不超过上限，
  平滑 document-rate lift 达到下限；
- 以每页 presence 计算 weighted log-odds，occurrence 只作为证据，不让重复
  模板放大统计量；
- no-space boundary entropy 达到下限；
- 没有足够 background 文档时不产出候选；
- 完全相同的 readable content 只贡献一票；
- 多次低重叠 capture 窗口中方向一致且幅度稳定，窗口高度重叠不算独立 run；
- human `STRONG`/`IRRELEVANT` 页面标签优先于弱规则，`WEAK` 保持灰区；
- 已知 profile、APPROVED、REJECTED 词不重复创建或复活。

host_count、min_hosts、max_host_fraction 及其 evidence 字段全部删除。

### 7.4 模板污染控制

本方案接受不使用域名带来的统计代价，改用与需求一致的低成本约束：

- 先做 readable-text/模板噪声清理；
- document frequency 每页每词只计一次；
- occurrence 和 document frequency 分开记录；
- exact duplicate readable content 按内容簇去重；
- 相同输入窗口不重复累计；
- 单初始主题词可通过 primary-term bootstrap 进入正例，避免固定 70 分阈值
  导致冷启动无正例；
- 至少两次 run 稳定后才 `review_ready`；
- 最终进入运行时词表仍需人工 APPROVED。

不引入 host 的替代身份，也不构造隐式 site-type/template-site 模型。

## 8. 数据与持久化

不新增生产表：

- `get_urls` 继续保存 URL 身份和最新评分事实；
- FTRL 继续使用单个 WAFT 文件，同时保存权重、优化器状态、特征观测计数和
  prequential 可靠性统计；
- `TopicTermCandidate.evidence_json` 保存 document/occurrence frequency、
  log-odds、boundary entropy、run history 和 review readiness；
- 不保存 source-target 边，不保存域名学习画像，不保存 site-type 状态。

## 9. 迁移策略

本次不提供旧语义兼容层：

1. 删除 URL/domain/title/aria 相关主题特征及规则权重；
2. 删除 term mining host 字段和参数；
3. 更新生产和 WebKB benchmark，共用同一 scorer/feature 语义；
4. 更新文档，废止 URL-only/host-coverage 指标；
5. 提升在线模型 feature schema/WAFT format version，旧文件 fail closed；
6. 发布前重新生成基准，不能沿用旧 URL-aware 数字。

## 10. 测试契约

必须覆盖：

1. 相同 DOM/可见文本只更换域名，规则分与特征完全相等；
2. 只更换 path/query/fragment，规则分与特征完全相等；
3. href 中加入主题词不会提高分数；
4. title/aria-label 中加入主题词不会提高分数；
5. 可见 anchor/context 改变会改变词特征和规则分；
6. CJK anchor/context 继续保留完整 run 与 bigram；
7. nav/footer/aside 与 main/article 的结构差异可影响分数；
8. term mining 输入不含 host，重排文档不改变结果；
9. background 高频词不能进入候选；
10. CJK 自由边界词保留、固定边界子串拒绝；
11. APPROVED/REJECTED 生命周期和 run 幂等性不变；
12. 旧 WAFT 特征 schema 被拒绝，不静默复用。

## 11. 验收标准

- 全仓库搜索确认相关性路径没有 apex/domain/path/query/title/aria/url-text 特征；
- URL 改写不变性测试通过；
- targeted tests、完整 `pytest`、`compileall`、`git diff --check` 全绿；
- WebKB benchmark 能运行且报告明确标记 visible-text/DOM-only profile；
- 新模型冷启动调整为零；
- term mining report/evidence 不再出现 host coverage；
- 代码中不存在 legacy/compatibility scorer 分支。

## 12. 已实现映射

本轮已按上述目标完成破坏性迁移，生产链路不保留旧语义分支：

- `parsing/links.py` 与 `scoring/link_context.py` 负责 anchor、有限上下文和 DOM
  布局事实；不可见 link attribute 不进入文本证据；
- `candidate_discovery/rule_scorer.py`、`features.py` 与 `pipeline.py` 共享同一套
  DOM-only 规则/哈希特征，URL 安全门在评分后独立执行；
- `ai/online_model.py` 使用 WAFT v3 / feature schema v3，持久化 feature observation
  与 prequential 可靠性统计，冷启动 confidence/estimated accuracy 均为 0；
- `scripts/system/baseline_script_base.py` 从原始可见链接证据计算 bounded hub credit，
  不再从 URL gate、domain gate 或最终 admitted 列表反推训练标签；
- `extract/readable_text.py` 不检查 CSS、`hidden` 或 ARIA 可见性；正文只按标签排除
  非正文节点，class/id/role/aria 不再删除主题文本；
- `scoring/term_mining.py` 与 `application/topic_term_mining.py` 使用文档 presence、
  正负文档率、lift、weighted log-odds、无空格字符边界熵和低重叠 run 稳定性；
  每个 URL/capture identity 独立投票，人工 APPROVED 后才回流运行时词表；
- `parsing/page_classifier.py`、site-type 字段、URL/path term miner、host evidence 和
  旧 asset suffix relevance 分支已删除。

发布前验证命令：

```bash
rtk proxy python3 -m pytest -q
rtk proxy python3 -m compileall -q src scripts tests
rtk git diff --check
```
