# Candidate Discovery Learning

最后更新：2026-07-08

## 目标

本文定义 WebArchiver 在抽取到候选链接后，如何高效、准确地判断链接是否要进入 topic frontier 并被调度抓取。

核心问题不是“这个 URL 看起来是否像主题页”，而是：在当前抓取预算、站点礼貌性、重复风险和探索需求下，抓取该 URL 的预期长期收益是否高于成本。

```text
should_crawl(url) =
  allowed_by_policy(url)
  AND not_obvious_duplicate(url)
  AND not_obvious_trap(url)
  AND (
       P_topic_content(url) 高
       OR P_bridge(url) 高
       OR exploration_value(url) 高
  )
  AND priority(url) 在当前 frontier 批次中足够高
```

其中：

* `P_topic_content`：目标页面本身是主题相关内容页的概率。
* `P_bridge`：目标页面虽然不是最终内容页，但能导向相关内容的概率，例如检索页、列表页、标签页、专题页、分页页。
* `P_noise`：噪声页、陷阱页、动作页、低价值页的概率。
* `P_duplicate`：重复或近重复内容的概率。
* `exploration_value`：在模型不确定、新站点、新路径模板、新 DOM 区域时，为防止局部最优而保留的小比例探索价值。

## 原则

候选 URL 发现不保存 source-target 关系，也不保存 compact feature snapshot。系统只持久化现有 URL 身份、`topic_frontier_states`、`frontier_attempts` 和 scorer/model state。模型训练需要的 `x` 只在进程内 pending cache 中短暂停留。

链接判断采用“硬过滤 + 归一化去重 + 多目标打分 + 分层 frontier + 在线反馈学习”的组合，而不是单一二分类器。

* 明显不该抓的链接由规则快速拒绝，避免浪费模型和抓取预算。
* 不只判断内容相关性，还单独判断探索页/桥接页价值，避免误杀必要中间页面。
* 所有候选 URL 都按预期收益排序，而不是只给出 yes/no。
* 抓取结果必须回流到 domain、path template、link context 和 online model，使判断随运行不断变准。

## 决策结论类型

候选 URL 进入 pipeline 后应被归入四类之一：

| 类型 | 含义 | 处理 |
| --- | --- | --- |
| `content` | 高概率主题内容页 | 高优先级进入 frontier，抓取后抽取、归档、索引 |
| `bridge` | 检索页、列表页、标签页、专题页、分页页等中间页 | 可抓取，但主要用于继续发现链接，不一定作为最终内容入库 |
| `probe` | 模型不确定但有潜在收益 | 小比例探索，受 source page、domain、template 配额限制 |
| `reject` | 噪声、陷阱、重复、动作链接、策略禁止 | 不进入 frontier，或长期延迟/压制 |

`bridge` 是必需类型。面向主题的完整爬取不能只追逐显然相关的详情页，否则会错过搜索结果页、目录页、标签页等通往相关内容的高价值中间页。

## 硬过滤与 URL 归一化

第一层必须足够便宜，优先使用规则和配置处理明显无效候选。

硬过滤应覆盖：

* `robots.txt`、domain status、workspace policy 禁止的 URL。
* 登录、注册、登出、购物车、收藏、评论提交、删除、编辑、下载动作等 action URL。
* 静态资源：图片、脚本、样式、字体、视频、压缩包等，除非当前 topic 明确需要。
* 高噪声 query 参数：`utm_*`、`fbclid`、`gclid`、`sessionid`、`sid`、`ref`、`spm`、排序、颜色、尺寸、价格筛选等。
* 高风险无限空间：日历、组合筛选、排序页、站内搜索深翻页、无意义分页、随机 ID、会话 URL。
* 已知 soft-404、高错误率、高重复率、高成本路径。

URL identity 写入前必须先做 canonical key：

```text
normalize scheme / host
lowercase host
remove fragment
normalize path dot segments
unify trailing slash policy
sort stable query params
drop tracking/session params
collapse known redirect/canonical aliases after fetch
```

抓取后再用内容层去重补充 URL 层去重：

```text
exact hash       -> 完全重复
simhash/minhash  -> 近重复正文
canonical tag    -> 站点声明规范页
embedding ANN    -> 语义重复或模板重复候选
```

## 综合优先级模型

候选 URL 不直接按“是否相关”排序，而按预期长期收益排序：

```text
priority(url) =
  hard_gate(url) * (
      0.35 * P_topic_content(url)
    + 0.20 * P_bridge(url)
    + 0.15 * P_quality(url)
    + 0.10 * P_unique(url)
    + 0.10 * P_fresh(url)
    + 0.10 * authority(url)
    - 0.25 * P_noise(url)
    - 0.20 * P_duplicate(url)
    - 0.15 * crawl_cost(url)
  )
```

权重是启动默认值，不是长期常量。线上应由离线评估和在线 reward 逐步校准。对于 WebArchiver 当前阶段，`P_topic_content`、`P_bridge`、`P_noise`、`P_duplicate` 和 `crawl_cost` 优先级最高。

## 特征集合

### URL 特征

* domain、subdomain、public suffix、host reputation。
* path token、path depth、slug、日期、数字 ID、随机串比例。
* query 参数名和值、参数数量、参数稳定性、是否排序/筛选/分页/search。
* 文件扩展名、content type 先验、是否疑似 action endpoint。
* URL template：例如 `/article/{id}`、`/tag/{name}/page/{n}`、`/search?q={term}&page={n}`。

### 链接上下文特征

* anchor text、title、alt、aria label。
* 链接周围文本窗口。
* 上级标题、breadcrumb、列表标题。
* DOM 区域：正文、相关推荐、目录、导航、侧栏、页脚、评论区。
* 链接位置、重复次数、是否全站模板链接。
* source page 的 topic score、quality score、page type、历史 child yield。

### Domain / template 历史特征

按 `domain + path_template + query_template + link_area` 聚合统计：

* fetch success rate、HTTP 错误率、soft-404 率。
* 主题命中率、内容质量均值、正文长度分布。
* exact/near duplicate rate。
* 平均导出链接数、平均相关子链接数。
* 平均抓取成本、渲染升级比例、反爬失败率。
* 前 N 页收益衰减曲线，用于限制深翻页。

这些历史特征比单个 URL token 更稳定，应该作为在线学习和规则更新的主要依据。

## 分层 frontier 调度

不要用一个全局优先队列直接取 Top-1。推荐分层队列：

```text
Topic Queue
  -> Host Queue        # politeness / robots / domain budget
  -> Template Queue    # 防止某类 URL 爆炸
  -> Priority Queue    # 桶内按 priority 排序
  -> Delay Queue       # 重试、刷新、host crawl delay
```

调度时先满足 domain/robots admission，再在 host 和 template 层做配额控制，最后取桶内最高分 URL。

建议初始抓取预算：

```text
80% exploit: 当前预测收益最高的 URL
15% explore: 不确定但有潜力的 URL
5% probe: 新 domain、新 template、新 link area、被规则压制但仍有少量可能收益的样本
```

具体比例由 `config/url-filter-policy.json` 控制，并受每个 source page 最多一个 probe、每个 domain/template pending 上限约束。

## 在线反馈学习

每次 fetch 结束都必须生成 reward，并更新 domain/template/scorer/model state。

抓取后记录：

```text
fetch_status
final_url
canonical_url
redirect_chain
content_type
page_type
topic_score
quality_score
duplicate_score
main_text_length
outlink_count
relevant_outlink_count
indexed_or_not
child_yield_1hop
child_yield_2hop
fetch_cost
```

推荐 reward：

```text
reward(url) =
  1.0 * relevant_content
+ 0.7 * high_quality
+ 0.5 * unique_content
+ 0.3 * log(1 + relevant_children)
+ 0.2 * bridge_success
- 0.8 * duplicate
- 0.6 * irrelevant
- 0.5 * soft404
- 0.4 * trap_or_action
- 0.3 * fetch_cost
```

其中 `bridge_success` 表示该页面自身可能不是内容页，但导出了被后续证实为相关、高质量、唯一内容的链接。该项用于训练系统保留必要探索页。

模型更新原则：

* fetch 成功并完成主题/质量/去重判断后才更新 FTRL。
* fetch failure、abandon、TTL/capacity eviction 直接丢弃 pending `x`，不训练。
* accepted URL 可以用抓取结果更新 domain/template 统计；probe 的 `x` 在 pending cache 中保留，用于成功后的 online update。
* 人工审核标签优先级高于弱标签，可用于校准 topic classifier 和 reward。
* 规则变更、topic profile 变更、模型版本变更都应记录 version，避免新旧 reward 混训不可解释。

## 流程

```text
source page captured
  -> extract URL candidates
  -> normalize URL and compute canonical key
  -> hard filters from config/url-filter-policy.json
  -> dedupe by URL identity and known canonical aliases
  -> extract URL / anchor / DOM / source page / domain / template features
  -> rule scorer: relevance + bridge discovery + quality + uniqueness + freshness - noise - duplicate - cost
  -> hashed FTRL expected reward
  -> classify candidate as content / bridge / probe / reject
  -> accepted top candidates
  -> weighted sample at most one probe with probability probe_probability
  -> apply domain/robots admission before topic_frontier_states
  -> enter layered frontier with topic / host / template / priority constraints
  -> if probe admitted, keep only model input x in memory
  -> on fetch success, compute topic/quality/duplicate/page-type/reward and update FTRL + aggregate stats
  -> on fetch failure/abandon/TTL/capacity eviction, drop x
```

## 组件

* `config/url-filter-policy.json`：LLM 可后续编辑的 hard-filter、normalization、template cap、probe 参数。
* `candidate_discovery/hard_filters.py`：normalize、tracking/session 参数处理、asset/auth/search/trap/repetition/action 过滤。
* `candidate_discovery/frontier_gate.py`：domain status、cached robots policy、host politeness、template budget admission。
* `candidate_discovery/rule_scorer.py`：主题相关分、桥接发现分、质量分、唯一性分、新鲜度分、成本/噪声/重复惩罚。
* `candidate_discovery/features.py`：固定维度 hashed sparse feature vector，覆盖 URL、anchor、DOM、source page、domain/template 历史特征。
* `candidate_discovery/online_model.py`：Hashed logistic/FTRL，模型大小不随 URL 数增长，输出 expected reward 或关键概率。
* `candidate_discovery/exploration.py`：Structural Thompson sampling 和 risk-aware epsilon/probe weighting。
* `candidate_discovery/pending.py`：只存 probe 的 `x`，受 `max_pending_probe_features`、`max_pending_per_domain`、`pending_ttl_seconds` 限制。
* `candidate_discovery/pipeline.py`：baseline 抽链 admission path，把 hard filter、scoring、exploration、frontier gate 串成单一入口。

## 约束

* 每个 source page 最多抽 1 个 probe。
* Probe 可以来自 accepted、soft-rejected 或 hard-rejected，按分数加权，并用配置控制 rejected/hard-rejected pool 和倍率。
* 不新建 fast-feedback queue；probe 通过现有 priority frontier 排队。
* URL 表按现有语义保留；frontier admission 被 domain/robots 拒绝时只是不写 `topic_frontier_states`。
* 失败样本直接丢弃，不训练。
* pending `x` 可以在 URL 仍排队时留在内存中；确定失败、放弃、TTL 到期或容量超限时丢弃。
* 不把 source-target 边作为持久化真相；跨页面收益通过 domain/template/context 聚合统计和模型 state 表达。
* `bridge` 页面可以抓取但不必默认入索引；是否归档取决于 capture policy 和页面证据价值。
