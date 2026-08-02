# 未决事项与已接受未实现目标

本文只保留三类内容：需要 owner 决定的问题、已经接受但代码尚未满足的目标，以及明确推迟且未来必须重新评审的事项。已落地决定见 `docs/review-decisions.md`；实现差距见 `docs/current-state-and-architecture-debt.md`。

## 待 Owner 决定

### 候选发现的后续研究

以下方向尚未被批准为产品需求；只有真实数据证明收益后才应逐项决定：

- 文本不相关但能通向高价值页面的 bridge/tunneling 信号。
- 日历、无限 query 组合等 crawl trap 的系统性检测。
- domain/template 历史产出率等聚合信号。它们当前不进入 FTRL，现有模型只使用静态结构型页面文本和有限 DOM 结构。

## 明确推迟

### Trial URL 数量配额

owner 已决定当前不做 trial URL 数量配额，因此它不是待实现债务。`blocked_trial_quota` / `trial_quota_exhausted` 只是沿用的结果名，不表示代码存在计数门。未来若重新提出配额，必须作为新需求评审配额归属、原子计数、并发结算和耗尽后的 non-durable frontier 行为。

## 已接受但尚未实现

### 调度与重抓

- WebSub、IndexNow、sitemap `lastmod` 等 recrawl signals 尚未接入；当前重访完全依赖 sweep 轮次。
- 多 scheduler/多进程主动计划尚无 claim/lease、leader election 或百万计划容量实测。现有共享 filesystem gate 只覆盖同 script id 的主动 plan，不覆盖被动 capture/render/API frame。

### 学习与发布门

- 缺 opt-in、TTL 有界的 deterministic admission replay trace，用于回答同一候选集在不同参数/模型下的准入差异；production rollout gate 不能在没有该证据时冒充已完成。
- codec `DriftItem` 仍缺稳定的 JSON-Pointer 式 DOM 路径；当前只有洞路径、种类和原因。
- `run-topic` 的 Site-AI 触发仍未选择代表性 HTML 样本；`analyze_html` 也是必需 hook，但平台没有批量调用方。

### Package 治理

- 没有带版本、范围、限额和失败阈值的 rollout record，也没有指标越阈后的自动质量熔断。
- 异构双模型交叉审查尚未实现；当前 production review 只有一个注入 runner。

owner 已明确不要求 package predecessor/content hash/version chain 或通用 rollback，也不要求把
manifest 升级为数据库 reviewed artifact；这些不是待实现缺口。若未来重新提出，必须作为新需求
评审，不能从旧实现恢复。
