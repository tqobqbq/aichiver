# G2 链接重要性与主题相关性改进清单（2026-07-12）

> **2026-07-20 取代注**：本文是 visible-DOM 重构前的历史施工记录。
> P1 中的 `title`/`aria-label`/path token、P3 apex/host 记忆、P5 跨 host
> coverage，以及任何 URL-derived relevance 信号均已删除；不建立 site-type、
> page-role 或长期站点自适应模型。现行方案见
> `docs/2026-07-20-visible-dom-topic-learning-design.md`，下文保留用于说明
> 决策演进，不再是待恢复功能清单。

> **2026-07-26 最终范围决定**：页面内容去重不实施，正文 SHA/SimHash、
> `content_signature` 持久列、duplicate reward gate 和相关 stub 已全部删除。下文 P2
> 中关于重复内容的设计与容量估算仅保留为历史提案，不是未完成工作；Artifact
> `(size_bytes, content_hash)` 仍是唯一字节内容身份。

> **实施状态（2026-07-12 当日；2026-07-26 修订）**：P1+A、P1′、P2 中的 **quality_factor / hub_credit**、P3、P4、P5（含 B）已实现并通过测试；P2 的页面重复分支已否决并删除。P6 仍按计划挂起。下文各节的"现状/复杂度"保留评估时的措辞作为决策记录；以本注为准。
> 落地位置：P1/P3 = `candidate_discovery/features.py` + `parsing/links.py`（title/aria）；P1′ = `topic_link_scorer.py` trap_penalty=-25；P2 quality/hub = `application/frontier_feedback.py`（shaped_training_reward）+ `frontier.py::_train_if_pending` + `baseline_script_base.py`（page_quality / relevant_child_count）+ `extract/readable_text.py::page_quality_evidence`；P4 = `fast_feedback.py::fast_feedback_weight` + policy 键 `fast_feedback_uncertainty_weighting`（默认 false）；P5+B = `scoring/term_mining.py`（纯核心）+ `application/topic_term_mining.py`（作业）+ CLI `mine-topic-terms-content`。
>
来源：对 `docs/Optimizing Webarchiver Link Importance and Topical Relevance Without Per-Page LLMs.md`（外部调研文档）的逐条嫁接评估，全部现状描述以当日代码核查为准（file:line 均已验证）。**同日增补**：并入对 `docs/mainline2-link-learning.md`（零引文设计草案，三成已建成/四成与定稿冲突，评估结论见 §6）的四条净新增——A（title/aria 通道，并入 P1）、B（词条准入判据，并入 P5）、C（expander credit，列为 P2 子项 3）、D（站点局部页型原则，见 §3 注）。本文是 `docs/g2-topic-frontier-loop.md` 的增量改进提案，不取代任何既有定稿；与 2026-07-10 GET/POST 分离 + 轮转扫描架构完全兼容——**所有"重要性"只作用于三个合法杠杆：准入概率、fast lane、reward，不引入选取时排序**。

## 0. 优先级总表

| 优先级 | 方法 | 一句话 | 代码复杂度 | 运行时增量成本 |
|---|---|---|---|---|
| P1 | 锚文本/上下文/title/aria token 进 FTRL 特征（含 A） | 让模型从锚词汇泛化，而不只认静态词表命中；特征前缀=通道 | 低（~50 行 + 测试） | CPU 可忽略；内存实际 +2–20MB，上限 ~840MB（2^22 封顶） |
| P1′ | trap_penalty 死权重接线（顺手修） | `looks_like_trap` 算了却乘 0 | 极低（1 行权重 + 测试） | 0 |
| P2 | 奖励去混淆（质量因子 + 重复零奖励 + C: expander credit） | 阻止"塞满主题词的搜索页/镜像页"拿满额 reward；hub 页拿有界 credit，修复"模型学会回避 hub"缺陷 | 中低（~180 行） | 每训练页 +1 次 HTML 解析（可合并为 0）；+6MB LRU |
| P3 | apex 域名特征 = host 记忆 | 每个站点学出自己的先验偏置 | 极低（~5 行 + 测试） | CPU 微秒级 PSL 查询；内存 +apex 数×~200B |
| P4 | fast-feedback 按不确定度加权采样 | 训练样本花在模型最不确定处（主动学习） | 极低（1 行公式 + 配置开关） | 0 |
| P5 | 内容级对比词表挖掘（离线作业，含 B 准入判据） | 补上"从种子词表越学越好"闭环的强挖掘源；跨站覆盖/单站上限防污染 | 中（~250–450 行，纯离线） | 爬取路径 0；离线作业内存可限 ≤500MB |
| P6 | 页面功能维（规则版 hub/搜索页识别） | 主题分 ⊥ 功能分分离，P2 不够时再上 | 中（~150 行） | 每 HTML 页少量 DOM 统计（可搭现有解析树） |
| 拒绝 | best-first 队列 / 外部 ML 依赖栈 / context-graph 多跳信用 / per-page LLM / 独立 URL-only 模型 / 五轴页型体系 / 全量链接延迟监督 | 见 §3 | — | — |

实施顺序建议：P1+P1′ 同一批（同触及 scorer/features）；P2 先于 P3（reward 干净之前，host 权重学到的是脏信号）；P4 单独开关做 A/B；P5 独立离线排期；P6 挂起待 P2 效果评估。

## 1. 评估基线（已建成、无需动的部分）

- 抓取前 URL 门控**已完成且优于调研文档的建议**：hard gate（`candidate_discovery/hard_filters.py`）→ 规则分 + FTRL 分（`pipeline.py:175-176`，`priority = clamp(rule + ml×20)`）→ 概率准入（`pipeline.py:30-36`：≥60 必入、[20,60) 线性概率 + 每页配额 2、<20 丢弃）。
- 训练闭环骨架已完成：k=1 加权蓄水池选样（`fast_feedback.py:13-38`）→ fast lane → pending 命中 + HTML 才训练（`frontier.py:279-303`）→ FTRL 单文件 WAFT 持久化（`ai/online_model.py`，记录 12B/特征）。
- 规则层已用锚文本/周边文本/DOM 区域（`scoring/topic_link_scorer.py:75-95`）。
- 词表闭环**骨架已建**：`topic_review.py:162 mine_term_candidates`（从人工标注页的 URL path 挖词）→ `topic_term_candidates` 表 pending/approved/rejected → `baseline_script_base.py:511` 把 approved 词合并进运行时 profile。缺的是强挖掘源（见 P5）。

## 2. 方法逐条

### P1 — 锚文本/上下文/title/aria token 进 FTRL 特征向量（含 A）

**方案**：`candidate_discovery/features.py:14-37` 的 `hashed_feature_vector` 现只哈希 URL 侧特征（path_token/query_key/suffix/深度桶）加 `matched=anchor_match` 这类**二元**词表命中信号。增加：

```python
names.update(f"anchor_token={t}" for t in _text_tokens(candidate.anchor_text)[:8])
names.update(f"context_token={t}" for t in _text_tokens(candidate.surrounding_text)[:8])
names.update(f"title_token={t}" for t in _text_tokens(candidate.title_text)[:8])
```

`anchor_text`/`surrounding_text` 已由 `parsing/links.py:235-237` 抽好并躺在 `UrlCandidate` 上，纯粹是没进特征。`_text_tokens` 复用 `_path_tokens` 的 `re.split(r"[\W_]+")` 即可；中文锚文本退化为整串/短 n-gram 也可先不处理（词表命中信号仍在）。

**A（增补，来自 mainline2-link-learning §4.2）**：`parsing/links.py` 现**不抽** `title`/`aria-label` 属性（已核实）；它们是"出现通道"清单里唯一缺失且廉价的通道——`node.attributes` 就在手边（~10 行），进 `LinkFeatures`/`UrlCandidate` 后作为 `title_token=` 通道进哈希空间。**特征名前缀即通道**（`anchor_token=`/`context_token=`/`title_token=`/`path_token=` 在哈希空间天然分离），这正是该文档 `score(term, label, channel)` 思想在 FTRL 下的隐式实现，无需 term_signal 表。

**收益**：这是调研文档最强的可落地论点（子页由入边锚上下文描述最准，Qi & Davison 综述）。现状下模型无法从未见过的锚词泛化——例如学不会"下一页/更多/阅读全文"类锚指向 hub、"登录/购物车"类锚指向噪声；加入后 FTRL 自动学出这些词的正负权重，直接改善准入概率的排序质量。是特征侧性价比最高的一刀。

**现状/复杂度**：未实现。改动集中在 `features.py`（~20 行）+ `parsing/links.py`（title/aria 抽取 ~10 行）+ `candidate_discovery/types.py`（透传字段）+ 单元测试。无 schema 变更、无新依赖、WAFT 格式不变（哈希维度 2^22 不动）。

**运行时成本**：
- CPU：每候选链接一次 ≤200 字符的正则切分 + ≤16 次 blake2b 哈希，相对已有的两遍 HTML 解析可忽略；特征向量从 ~30 个索引涨到 ~45 个，`predict` 是 O(len(x)) 字典查找，微秒级。
- 内存：FTRL 字典按见过的特征增长，每特征两个 dict 条目（z,n）≈ 200B。主题爬取的实际锚词表 10^4–10^5 量级 → **+2–20MB**；绝对上限 = 2^22 全满 ≈ 840MB（现有架构固有上限，不是本改动引入；如需收紧可启用 l1>0 稀疏化，现为 `l1=0.0`）。
- 磁盘：WAFT 文件 12B/特征，10^5 新特征 ≈ +1.2MB；上限 2^22×12B ≈ 50MB。

### P1′ — trap_penalty 接线（顺手修）

**方案**：`topic_link_scorer.py:39` 的 `"trap_penalty": 0` 是死权重——`link_features.py:37-41` 认真计算了 `looks_like_trap`（calendar/search/print 路径、>200 字符 query、query 值爆炸），scorer 也进了 breakdown（`:96-97`），但乘数为 0，完全不起作用。改为 -25（与 negative_term_penalty -35 同档略轻），或删除该信号二选一；建议接线，因为 hard_filters 的 `query-heavy` 软惩罚（-10）覆盖面比 `_looks_like_query_trap` 窄。

**收益**：分面导航/日历陷阱是调研文档强调的爬取预算头号杀手（Google faceted-navigation 指南）；现在这类链接只要锚文本蹭到主题词就能拿高分入表。

**现状/复杂度**：未接线。1 行常量 + 既有测试参数化（~10 行）。**运行时成本**：0（该布尔已在算）。

### P2 — 奖励去混淆：页面质量因子 + 重复内容零奖励 + expander credit（C）

**方案**：现 reward 只看词频（`application/frontier_feedback.py:11-17`：page_topic_score ≥70→1.0、≥40→0.4、否则 0），而 `score_topic_page`（`scoring/topic_page_scorer.py:18-33`）是纯词表计数——一个塞满主题词的搜索结果页、tag 聚合页或镜像页拿满额 reward，把 FTRL 往陷阱方向训练。三个子改动：

1. **质量因子**：baseline 脚本在组装 result 时（`baseline_script_base.py:312-313` 附近）额外附 `page_quality` 字段，取自 `readability_signal`（`extract/readable_text.py`——已实现，含 `template_noise_ratio`、`content_block_count`、`is_probably_readable`；现只在 `save_useful_information_only` 路径算，`baseline_script_base.py:109`）。`_train_if_pending`（`frontier.py:279`）改为 `reward = training_reward(score) × quality_factor`，其中噪声占比高/不可读页 factor 压到 0.3–0.5。
2. **重复零奖励**：训练前查该页 `content_signature` 是否近期见过——用**进程内有界 LRU**（10^5 条 × 64B ≈ 6MB），命中则 reward=0（照常训练，重复内容就是负信号）。不建 DB 索引、不加表，符合 persistence-principles。**2026-07-24 现码**：`frontier_content_signature.py` 仍是 stub（未算）；`_record_success` 不写 `SweepOutcome.content_signature`；`_train_if_pending` 不传 `duplicate`——本子项未接线，施工见 W1。
3. **C: expander credit（来自 mainline2-link-learning §7，修复真实缺陷）**：现行 reward 下纯 hub/目录页几乎必然 <40 → reward 0，**FTRL 正在被系统性训练成"回避 hub"**，长期饿死发现能力。修法（不存边）：训练 payload 已带 `discovered_count` 与本页准入候选分数（`frontier.py:166` 合并 `capture_result_evidence`）；`_train_if_pending` 改为 `reward = max(topic_reward, hub_credit) × quality × dup_gate`，`hub_credit` 由"本页准入子链中**规则相关分**（relevance_score，非 ml_score）≥阈值的条数"分档并**封顶 0.4**（永远低于真主题命中的 1.0）。风险与缓解（诚实声明）：用自己打的链接分奖励源页存在自证回路——只认规则分量（锚/URL 词表命中，模型影响不到）、封顶 0.4、且质量因子/重复门在乘法链上压制刷链接农场。

**收益**：reward 正确性 gate 住模型学到的一切——特征再好，奖励被搜索页污染就全白搭。1+2 落实调研文档"主题相关 ≠ 好抓取目标"和"重复簇惩罚传播"；3 是"自身价值低但扩展价值高的页面仍值得抓"在 sweep 架构下唯一合法落点（作用于 reward 而非队列排序）。合并为训练侧优先级最高的修正。

**现状/复杂度（2026-07-24）**：**quality_factor / hub_credit 已接线**；**content_signature + LRU + `duplicate` 未接线**（API/列/reward 分支原料在，生产提取与传参断路）。剩余改动量仍约：`baseline_script_base.py`（挂 digest）、`frontier_content_signature.py`+LRU、`frontier.py` 写库与 `duplicate=`、测试——见 W1。

**运行时成本**：
- CPU：`readability_signal` 是独立一遍 `html.parser` 扫描；非 save_useful 路径每**训练候选页**（每页 ≤1 个，fast_feedback_probability=0.9 → 实际每源页 ≤1 次）+1 次解析。若嫌多，可重构 `score_topic_page` 与 readability 共用一遍解析（+30 行），净增 CPU → 0。
- 内存：签名 LRU ~6MB 封顶。磁盘：0。
- 限制（诚实声明）：进程内 LRU 只抓"近期"重复，跨轮长程镜像抓不到；要全量需 get_urls.content_signature 建索引（10^9 行时 ~30GB+ 索引），当前规模不值得，挂起。

### P3 — apex 域名特征（host 记忆的最小实现）

**方案**：`features.py` 增加一个特征：

```python
names.add(f"apex={extract_apex_domain(candidate.url)}")
```

**注意实现细节**：必须用 `scheduler/domain_identity.py:11 extract_apex_domain`（纯内存 PSL 查询），**不要**用 `frontier_gate.apex_domain_id`——后者 `_resolve` 走 `get_or_create_apex_domain`（`frontier_gate.py:75`），在打分时机调用会为从未准入的 URL 创建 apex 行（写放大 + 脏数据）。

**收益**：调研文档第四级"host 记忆"（站点先验：这个站通常产出什么）蒸馏成一个哈希特征——FTRL 自动为每个 apex 学出偏置权重，好站的边际候选被抬升、垃圾站被压低。比文档建议的显式 host 统计表（命中率/深度/重复率列）轻一个数量级，零 schema、零新持久化。命中率类显式统计留待此特征证明不足时再议。

**现状/复杂度**：未实现。~5 行 + 测试 ~15 行。

**运行时成本**：CPU 每候选一次 PSL 查询（内存字典，µs 级）；内存 FTRL 字典 +（见过的 apex 数 × ~200B），10^5 apex ≈ 20MB；磁盘 WAFT +12B/apex。

### P4 — fast-feedback 采样按不确定度加权（主动学习）

**方案**：`fast_feedback.py:34` 现为 `weight = max(1.0, priority_score)`——纯利用型：分越高越可能被选去训练，模型最不确定的中低分带反而少见训练样本。改为：

```python
weight = max(1.0, priority_score) * (1.0 + uncertainty_score / 100.0)
```

`uncertainty_score` 已在 `CandidateScore` 上。经 `config/url-filter-policy.json` 加可选字段（默认关闭）做 A/B，观测口径见 §4。

**收益**：同样的训练预算（每页 ≤1 条）获得更高信息量的标签，加速 FTRL 收敛，尤其冷启动阶段。调研文档 River/VW 主动学习一节的最小化落地。

**现状/复杂度**：未实现。1 行公式 + config 解析 ~10 行 + 测试 ~20 行。**运行时成本**：0。

**风险**：uncertainty 现定义为 `100 - hit_score`（`topic_link_scorer.py:100`），与 priority 强负相关，乘子实际近似"往中分带倾斜"；这正是想要的，但意味着效果依赖准入带参数，务必带指标开关上线。

### P5 — 内容级对比词表挖掘（离线作业，含 B 准入判据）

**方案**：现有 `mine_term_candidates`（`topic_review.py:162`）挖掘源太弱：仅取**人工标注页**（TopicPageLabelRecord STRONG/IRRELEVANT）的 **URL path 串**（`topic_review_payloads.py:199-205`），进候选判据仅 `strong_count > irrelevant_count`。新增一个离线 CLI 作业 `mine-topic-terms-content`：

1. 正语料 = page_topic_score ≥70 的已捕获页 readable text（从 artifacts 读，useful-artifact JSON 已带 `useful_text`）；背景语料 = <20 的页。**不依赖人工标注**，用页面分自举，但候选仍进既有 pending→人工 review→approved 闸门（`_merge_database_approved_terms` 已把 approved 合并进运行时 profile），杜绝词表自我污染——这正是调研文档"词表增长必须在标注置信度下游"原则，闸门已天然满足。
2. 打分：带 Dirichlet 先验的加权对数几率（正 vs 背景），~40 行纯 Python，无新依赖。
3. 中文/无空格语言：字符 n-gram（2–6）+ 左右邻接熵（accessor variety）过滤成词边界，~80 行；**不引入 jieba/pkuseg**——匹配端是子串匹配（`topic_terms.py:8-13 normalize→in`），根本不需要分词器。
4. **B（增补，来自 mainline2-link-learning §2.1）**：进候选判据从"strong>irrelevant"升级为组合门——跨站 host 覆盖数（≥2 站出现才可进候选）、单站贡献上限（防单站模板词污染）、正/背景文档频对比；全部证据（host 集合有界采样、按通道计数）塞进已有 `evidence_json`（零 schema 变更）。probation 状态机即现成 pending/approved/rejected。**不引入** Space-Saving/CMS 草图——离线批处理用普通字典 + min-count 剪枝即可，草图是在线流式才值得。
5. 可选：批量候选先过本地 codex 预筛（LLM-as-teacher、离线、产出仍是词表条目走 review），与项目"LLM 只离线"决策一致；不引入 Snorkel 框架，只取其"启发式蒸馏"模式。

**收益**：补上"从种子词表出发越学越好"的核心增长回路。词表质量同时抬升三处：链接分（anchor/url_token match）、页面分（reward 源头）、review 命中率。是长期上限最高的一项。

**现状/复杂度**：闭环骨架已完成（挖掘→review 表→approved 合并三段都在），本项只是替换/增强挖掘源。新离线模块 ~250–450 行 + CLI 子命令 + 测试。触点：新文件为主，`topic_review.py` 复用其 upsert 逻辑。

**运行时成本**：**爬取路径 0**（纯离线）。作业本身：10^4 页 × 5KB 文本 ≈ 50MB 语料，n-gram 计数字典用 min-count 周期剪枝限制在 ≤500MB、单次运行分钟级；磁盘仅 `topic_term_candidates` 行增长（每词一行 + evidence JSONB，~1KB/词，千词级 ≈ 1MB，可忽略）。

### P6 — 页面功能维（规则版，挂起待 P2 评估）

**方案**：调研文档第二级主张"主题相关性 ⊥ 页面功能"双模型融合。全分类器不建；最小规则版：在发现管线里给源页算功能信号（表单数、重复卡片块占比、分页控件、`readability_signal.template_noise_ratio`），产出 `page_function ∈ {content, hub, search, noise}`，用于两处——hub 页出链的 discovery 加成、search/noise 页出链整体降档 + reward 折扣。DOM 统计可搭 `pipeline.py:131` 已建的 selectolax 树，不加解析遍数。

**收益**：比 P2 的质量因子更进一步区分"好 hub"（该抓它的出链）与"坏聚合页"（出链全是陷阱）。

**现状/复杂度**：未实现；~150 行 + 测试。**成本**：每 HTML 页若干次 CSS 选择器计数（已解析树上，ms 级以下）；内存/磁盘 0。**挂起理由**：与 P2 的 readability 折扣功能重叠约六成，先看 P2 上线后 reward 分布再决定。

## 3. 明确拒绝项

| 方法（调研文档建议） | 拒绝理由 |
|---|---|
| best-first 优先级队列（Frontera 血统） | 与 2026-07-10 轮转扫描定稿直接冲突：选取端刻意无排序（`sweep_frontier.py:305` 按 id 升序游标），为 10^9 行下热行扫描与饥饿问题付过学费。重要性只作用于准入概率/fast lane/reward 三杠杆。 |
| River / VW / LightGBM / fastText / Snorkel / jieba·pkuseg·THULAC 依赖栈 | FTRL 已覆盖 VW/River 核心能力（在线更新、哈希特征、有界内存）；匹配端子串匹配不需要分词器；Snorkel 只取模式不取框架。与简化令（src −45%）方向相反。 |
| context-graph 多跳信用分配（Diligenti） | 需要持久化 source→target 边，违反 persistence-principles（不存边、不存全量 outlinks）。hub 价值由 P3 apex 特征 + P6 hub 规则做有界近似。 |
| per-page 运行时 LLM | 项目既定决策：运行时确定性，LLM 只做离线（教师/规则生成）。调研文档本身也是这个结论。 |
| 独立 URL-only 预抓取模型 | g2 v2 定稿决策 #1"不要 URL-only 模型"是防回归不变量；准入路径的 FTRL 已消费 URL 特征，单独建模是重复。 |
| get_urls.content_signature 全量索引查重 | 10^9 行时索引 ~30GB+ 且写放大；P2 的进程内 LRU 先覆盖近程重复，长程查重待真实需求。 |
| 五轴页型体系 / OvR 多分类头 / term+term_signal 表 / 页型注册表（mainline2-link-learning §3/§4/§6） | 标签供给差两个数量级（本项目=单 topic profile + 标量 reward + 每页 1 训练样本）；与简化令冲突。MVP 三输出的精神由 P2 的 reward 分解（topic/quality/hub_credit/dup）承接。 |
| 全量链接延迟监督回填（mainline2-link-learning §2.4） | 闭环本身已建成（pending→train），但"全量"在 10^9 规模下 pending 无界（一轮 sweep 可隔数日）；k=1 蓄水池（每页 ≤1）是刻意决策，不回退。 |
| unknown 页型聚类器（mainline2-link-learning §6.2） | **D 原则**：站点局部页型信号将来从主线三取——"URL 被 router 路由到哪个 codec、抽取完整与否"是免费的站点局部模板身份（codec+router 体系已建），不新建聚类器。若 P6 升级时采纳。 |

## 4. 度量与验收

统一口径（沿用 compact-evidence 惯例：profile + 有界计数 + 限制声明）：

- **准入质量**：每 N 页输出一次 `admitted 中后续 page_topic_score ≥70 的比例`（hit-rate@admitted）；P1/P3 上线前后对比。
- **训练健康**：`candidate_learning` payload 已带 reward（`frontier.py:297-302`）；加一个进程内计数器分布（reward 0/0.4/1.0 桶 + quality 折扣触发次数 + dup 命中次数），随 frontier-loop progress 输出。
- **P4 A/B**:开关各跑一轮，比较相同预算下 FTRL `update_count` 与 hit-rate@admitted 的斜率。
- 全部经 `make test` 本地跑（无 GitHub Actions）。

## 5. 引用

- 调研原文：`docs/Optimizing Webarchiver Link Importance and Topical Relevance Without Per-Page LLMs.md`（断言抽查全部与原始来源吻合：Snorkel 2.8×/45.5%/3.60%、GPT-4 标签蒸馏 14 任务中位 F1 差 0.039、Kan & Nguyen URL-only、Frontera 50–60M/天×45 天）。
- 现行架构：`docs/g2-topic-frontier-loop.md`、`docs/candidate-discovery-learning1.md`、`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md`。

## 6. 附：mainline2-link-learning.md 评估结论（2026-07-12）

`docs/mainline2-link-learning.md` 为零引文纯设计草案。判定：架构品味不差（隐式特征空间 ⊥ 显式词表、通道概念、unknown 纪律、"扩展价值"洞察均对），但对 as-built 失明——其第二阶段"link snapshot→回填→LinkTargetPredictor→分数进优先级"闭环已逐字建成（PENDING_TRAINING_FEATURES→_train_if_pending→predict_expected_reward），"5–10% 探索预算"即概率准入带，"同站历史"即 P3；其五分类器/五轴页型/词条双表/页型注册表与简化令和标签供给量级冲突；§7 优先级公式是 best-first（冲突 sweep 定稿）；对训练预算（全量回填在 10^9 规模下 pending 无界）零感知。净新增 = A/B/C/D 四条，已并入上文 P1/P5/P2/§3。最有价值一击：指出现行 reward 使 FTRL 系统性回避 hub（→ C）。
