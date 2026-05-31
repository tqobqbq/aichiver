# Candidate Discovery Learning

最后更新：2026-05-31

## 原则

候选 URL 发现不保存 source-target 关系，也不保存 compact feature snapshot。系统只持久化现有 URL 身份、`topic_frontier_states`、`frontier_attempts` 和 scorer/model state。模型训练需要的 `x` 只在进程内 pending cache 中短暂停留。

## 流程

```text
source page captured
  -> extract URL candidates
  -> hard filters from config/url-filter-policy.json
  -> rule scorer: relevance + discovery - cost
  -> hashed FTRL expected reward
  -> accepted top candidates
  -> weighted sample at most one probe with probability probe_probability
  -> dedupe accepted + probe
  -> write URL identity under existing urls semantics
  -> apply domain/robots admission before topic_frontier_states
  -> if probe admitted, keep only model input x in memory
  -> on fetch success, compute reward and update FTRL
  -> on fetch failure/abandon/TTL/capacity eviction, drop x
```

## 组件

- `config/url-filter-policy.json`：LLM 可后续编辑的 hard-filter 和 probe 参数。
- `candidate_discovery/hard_filters.py`：normalize、tracking/session 参数处理、asset/auth/search/trap/repetition 过滤。
- `candidate_discovery/frontier_gate.py`：domain status 和 cached robots policy admission。
- `candidate_discovery/rule_scorer.py`：主题相关分、发现分、成本惩罚。
- `candidate_discovery/features.py`：固定维度 hashed sparse feature vector。
- `candidate_discovery/online_model.py`：Hashed logistic/FTRL，模型大小不随 URL 数增长。
- `candidate_discovery/exploration.py`：Structural Thompson sampling 和 risk-aware epsilon/probe weighting。
- `candidate_discovery/pending.py`：只存 probe 的 `x`，受 `max_pending_probe_features`、`max_pending_per_domain`、`pending_ttl_seconds` 限制。
- `candidate_discovery/pipeline.py`：baseline 抽链 admission path。

## 约束

- 每个 source page 最多抽 1 个 probe。
- Probe 可以来自 accepted、soft-rejected 或 hard-rejected，按分数加权，并用配置控制 rejected/hard-rejected pool 和倍率。
- 不新建 fast-feedback queue；probe 通过现有 priority frontier 排队。
- URL 表按现有语义保留；frontier admission 被 domain/robots 拒绝时只是不写 `topic_frontier_states`。
- 失败样本直接丢弃，不训练。
- pending `x` 可以在 URL 仍排队时留在内存中；确定失败、放弃、TTL 到期或容量超限时丢弃。
