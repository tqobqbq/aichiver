# Candidate Discovery Learning

最后更新：2026-07-05

## 原则

候选 URL 发现不保存 source-target 关系，也不保存 compact feature snapshot。系统只持久化 `get_urls` 行（身份 + score/topic_score/uncertainty，无 state 列）和 FTRL 模型单文件（WAFT）。模型训练需要的 `x` 只在进程内 pending cache 中短暂停留。

## 流程

```text
source page captured (仅 HTML 响应)
  -> score_topic_page 给源页打 0-100 topic 分
  -> extract URL candidates
  -> hard filters from config/url-filter-policy.json
     (安全门: local-address / credentials / control-chars / malformed;
      软惩罚: search-results / nofollow / query-heavy / repeated-path)
  -> rule scorer: relevance + discovery - penalty; 资产 = 源页分 - asset_cost_penalty
  -> 概率准入: >=admit_threshold 全收; [admit_floor, threshold) 线性概率、
     每页配额 probabilistic_admit_per_page; <floor 丢弃; 每页上限 page_admit_safety_limit
  -> canonical 去重后写 get_urls 行, 分数直接落在 url 行上
  -> 已准入的 HTML 链接里用 k=1 加权蓄水池(权重下限 1.0, 无最低分门槛)
     以 fast_feedback_probability 选出至多 1 条 fast-feedback URL
  -> push 进程内 fast lane + pending cache 只留模型输入 x
  -> run_next 优先消费 fast lane(重新校验 get_urls 行与 apex 状态门后直接执行)
  -> 抓取成功且响应是 HTML 时: page_topic_score -> reward(>=70→1.0, >=40→0.4, 否则 0)
     -> FTRL update(单内存副本, 每 N 次更新原子落盘一次)
  -> 失败/parked/非 HTML/TTL/容量淘汰: 丢弃 x, 不训练
```

## 组件

- `config/url-filter-policy.json`：hard-filter、准入带、ML 融合 scale 与 fast-feedback 参数（url-filter-policy-v3）。
- `candidate_discovery/hard_filters.py`：normalize、tracking/session 参数剔除、安全硬门与软惩罚、`is_asset_url` 后缀启发。
- `candidate_discovery/frontier_gate.py`：domain status（banned/paused）admission。
- `candidate_discovery/rule_scorer.py`：主题相关分 + 发现分 − 惩罚，`clamp_score` 收敛到 0-100。
- `candidate_discovery/features.py`：固定维度 hashed sparse feature vector（`SparseFeatureVector` 类型定义在 `candidate_discovery/types.py`）。
- `ai/online_model.py`：Hashed FTRL 单内存副本；`save`/`load` 走 WAFT 二进制单文件，超参不匹配即弃用重训。
- `candidate_discovery/fast_feedback.py`：k=1 加权蓄水池选样 + 进程内 `FAST_LANE`。
- `candidate_discovery/pending.py`：只存 fast-feedback 的 `x`，受 `max_pending_training_features`、`pending_training_per_domain`、`pending_training_ttl_seconds` 限制。
- `candidate_discovery/pipeline.py`：抽链 → 过滤 → 打分 → 概率准入 → fast-feedback 选样的完整 admission path。
- `candidate_discovery/types.py::HtmlDiscoveryContext`：同一来源页共享的原始 HTML、惰性 DOM、主题画像和页面分；避免把整页证据复制到每个候选。
- 默认脚本扩展点：`extract_url_candidates(context)` 负责抽取，`evaluate_url_candidate(candidate, context)` 负责逐候选判断；`discover_urls(...)` 保留整页去重、配额和写入编排。
- `scoring/topic_page_scorer.py`：页面级 0-100 规则评分，是唯一的 reward 来源。

## 约束

- 每个 source page 最多选 1 条 fast-feedback URL，且只从已准入的 HTML 链接里选（资产不参与）。
- fast lane 是进程内 deque，不落盘；崩溃即失，队列语义可从 get_urls 重建。
- 没有 `kind` 列：抓取前用后缀启发算资产成本，抓取后由响应 content-type 决定处理路径（非 HTML 只存 bytes）。
- 训练门是单一字段：payload 带整型 `page_topic_score` ⟺ 响应是 HTML 且已评分；pending 命中但无此字段时静默丢弃。
- 所有分数经 `scoring/scale.py::clamp_score` 收敛到 0-100。
