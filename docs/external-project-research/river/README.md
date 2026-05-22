# River

## 基本信息

- 类型：开源 online / streaming machine learning library
- 主线归属：主线 2
- GitHub：<https://github.com/online-ml/river>
- 论文：<https://jmlr.org/papers/v22/20-1380.html>
- GitHub stars：5.8k（截至 2026-05-17）

## 为什么纳入

- WebArchiver 的第二条主线不是一次性训练分类器，而是在持续爬取、持续反馈、持续复审中改进链接主题命中判断。
- River 面向 dynamic data streams、continual learning 和 online learning，公开模型接口和评估方式正好对应“每次观察都可能更新判断”的 crawler learning loop。

## 公开资料里的实现框架细节

- River 的 JMLR 论文把它定位为 dynamic data streams 和 continual learning 的 Python library。
- GitHub topic 和项目说明强调 online-learning、streaming-data、concept-drift、incremental-learning、real-time-processing。
- River 的模型 API 以单样本增量更新为核心：学习和预测分别对应 `learn_one`、`predict_one` / `predict_proba_one` 等接口。
- 它还包含 stream metrics、evaluators、drift detection、anomaly detection、forecasting 等围绕长跑数据流的工具。

## 与 WebArchiver 的相同点

- 都需要把每次运行产生的观察和人工标签变成可复用学习信号。
- 都不能假设历史分布永久稳定；主题、站点结构、模板噪声和链接形态都会漂移。
- 都需要把模型/参数版本、评估报告和激活决策持久化，避免“自动学习”变成不可审计状态突变。

## 与 WebArchiver 的关键差异

- River 是通用 online ML library，不提供 crawl frontier、host budget、URL queue、artifact capture 或 replay。
- River 的核心是模型训练和流式评估；WebArchiver 当前仍是 rule-weighted scorer + 人工标签 + 版本化参数，不是完整 online classifier。

## 对本项目的启发

- Topic scorer 自动激活需要 drift guard。即使候选在当前小样本上没有 false-positive regression，也不能允许 thresholds/weights 相对 active scorer 大幅跳变后直接生效。
- 学习运行应显式记录 parameter drift，包括最大 threshold delta、最大 weight delta 和允许阈值；auto-activation 应把 `parameter_drift_too_large` 作为可审计拒绝原因。
- 学习运行应显式记录 `training_validation_split`，先用 deterministic URL-id holdout 暴露可复现 validation evidence，并清楚标记它还不是 time-based backtest 或 online A/B。
- 运行时还需要 label stream 的 compact monitoring surface：`GET /api/frontier/topic-calibration-drift-profile` 现在输出 `evidently-river-inspired-topic-calibration-drift-profile-v1`，按最近人工 label 汇总 scorer version、score buckets、50 分阈值 confusion/precision/recall 和 recent-half vs older-half drift delta；它明确标注 `raw_urls_not_returned`，避免把 drift profile 变成 raw URL / feature log export。
- 长期方向应从批量 recompute 演进为 append-only observation stream + incremental metrics + candidate scorer audit，而不是只在人工触发 learning run 时回扫。

## 建议优先借鉴

1. 单观察增量更新接口，而不是只做批量重算。
2. stream metrics 和 drift detection 作为 auto-activation gate。
3. 持久化每轮模型参数、评估报告和激活理由。
4. 区分“可以创建候选”和“可以自动生效”，让大幅参数漂移进入人工复审。

## 参考资料

- <https://github.com/online-ml/river>
- <https://jmlr.org/papers/v22/20-1380.html>
