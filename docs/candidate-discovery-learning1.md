# 候选发现与主题学习

本文只定义当前 G2 主线的稳定契约。产品约束以
`docs/requirements-and-framework.md` 为准；算法常量和字段细节以对应代码与测试为准。

## 证据边界

- 主题相关性只使用 anchor 文本、有限周边文本、有限 DOM 结构和来源页主题分。
- URL、host、path、query、fragment、`href` 文本、document title、`title`、
  `aria-label`、`rel` 和任意 `data-*` 不进入规则分、FTRL 特征或词挖掘。
- `id`、`class` 和 `role` 只可映射为有限布局区域；原始属性 token 不进入词表或模型。
- URL 规范化、安全过滤、路由和资源类型判断是独立硬门。改变 URL 身份不得改变同一条
  DOM 证据的主题分或特征；硬门拒绝也不得成为主题负标签。

“页面文本”在本契约中是静态结构规则，而不是浏览器渲染可见性：
`parsing/links.py` 排除 `head/script/style/noscript/template` 及其后代文本，
但不计算 CSS，也不检查 `hidden`、`aria-hidden` 或 computed style。带这些属性的
`<a>` 与其他 `<a>` 使用相同的 anchor/context 行为；这正是已确认的产品边界，
不是待补的可见性过滤。

## 发现与准入

1. 从已抓取 HTML 提取 `a[href]` 和内嵌资源候选；只有 anchor 候选参与主题模型和
   fast feedback，资源候选沿用来源页分数并扣除资源成本。
2. 对 anchor 的规则分与 FTRL 预测只读取上述证据，再独立执行 URL 硬门。
3. 同一发现批次按 `canonical_wire_url` 合并，保留 DOM/评分证据更强的一条。这只是 URL
   身份去重，不是页面正文去重；持久读写也只使用该 identity，不生成 Unicode/percent legacy
   等价候选；不得引入 `content_signature`、SimHash 或 duplicate reward。
4. 通过硬门的候选按分数做确定性或概率准入，随后写入 `get_urls`。`topic_score` 只影响
   发现准入，不改变已入库 URL 的 id-watermark sweep 顺序。

当前优先分融合为：

```text
priority = clamp(rule_score
                 + (expected_reward - 0.5) * confidence * ml_priority_scale)
uncertainty = round((1 - confidence) * 100)
```

冷模型的 `expected_reward=0.5`、`confidence=0`、`uncertainty=100`；规则命中不能伪装成
模型已有统计置信度。

## Fast feedback 与训练

候选写入前，URL pool 按当时的持久历史标记三类：

1. `EXISTING_UNFETCHED`：已有 `get_urls` 行但从未成功；
2. `NEW`：本页批次写入前没有该持久身份；
3. `EXISTING_FETCHED`：已有且曾成功。

选择器只查看最高的非空类别，顺序固定为上述顺序；该类别只抽一次概率，拒绝后不向低类
回退。每个来源页最多发布一条 HTML anchor。pending feature、attempt token 和当时返回的
预测快照先登记，再发布 fast-lane id，避免通知早于训练证据。

唯一在线训练入口要求同时满足：

- fast-lane ticket 与 pending snapshot 的 `attempt_id` 完全匹配；
- 本次 GET capture 成功，且结果有可信 HTML 证据；
- 结果含整数 `page_topic_score`。

reward 由页面主题分、可读性质量和相关子链接数共同塑形。失败、超时、challenge、非 HTML、
过期或 token 不匹配都只丢弃 pending evidence，不训练为负样本。历史 capture 也不用于给新
观察到的 link context 补标签。

`GET/PATCH /api/frontier/fast-feedback-policy` 读取或原子替换三个概率。该 controller、
fast lane 和 pending cache 都是单进程易失状态；重启或另一个爬取进程不会共享它们。
FTRL 权重保存为 `frontier_model_path` 指向的单个 WAFT 文件，calibration sidecar 与
feature schema、update count 和 WAFT digest 绑定。WAFT 格式、feature schema 或超参数
不匹配时从空模型开始；sidecar 不匹配时只清空 calibration 状态，不伪造校准证据。

## 离线词挖掘

- 在有界采样窗口内，每个入选 `get_urls` 只读取当前最新 capture 的可读正文；不读取
  host/path 文本，也不按 apex 聚合证据。
- 每个 URL/capture 身份独立投票。相同正文不得因 hash、SimHash 或相似度被合并；Artifact
  对完全相同字节的复用不改变这一规则。
- 人工 `STRONG` / `IRRELEVANT` 页面标签覆盖规则分桶，`WEAK` 留在灰区；无人工标签时按
  `page_topic_score` 构造正例、背景和灰区。
- miner 使用 document-frequency 对比、weighted log-odds、文档率提升、内部凝聚度和
  no-space 文本的 boundary entropy；具体阈值由 `scoring/term_mining.py` 管理。
- 两个低重叠、同契约的合格窗口通常才能 `review_ready`；高重叠后的固定 fold 稳定性只是
  fallback。重复同一 run 保持幂等，`outside_top_k` 是合格但未入选，不是负证据。
- 只有人工 `APPROVED` 词进入运行时 profile；`REJECTED` 不会被自动复活。

## 代码真相

- 抽取与 DOM 近似：`src/webarchiver/parsing/links.py`
- 过滤、评分、准入：`src/webarchiver/candidate_discovery/`
- 训练入口与 sweep：`src/webarchiver/application/frontier.py`
- 词挖掘：`src/webarchiver/application/topic_term_mining.py`、
  `src/webarchiver/scoring/term_mining.py`
- 核心回归：`tests/unit/test_candidate_discovery.py`、
  `tests/unit/test_link_extraction_context.py`、`tests/unit/test_frontier_feedback.py`、
  `tests/unit/test_topic_term_mining_job.py`
