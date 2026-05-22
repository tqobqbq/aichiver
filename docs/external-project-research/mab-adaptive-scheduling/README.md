# MAB 自适应抓取调度

## 基本信息

- 类型：算法范式（Multi-Armed Bandit）
- 主线归属：主线 2
- 代表算法：Thompson Sampling、UCB1、Exp3（对抗性 bandit）
- 相关文献：Chapelle & Li, "An Empirical Evaluation of Thompson Sampling", NIPS 2011

## 公开资料里的实现框架细节

- Multi-Armed Bandit（MAB）把资源分配问题建模为：每个"臂"（arm）代表一个策略或 URL 段，每次拉动臂获得奖励（reward），目标是最大化累积奖励。
- 核心权衡：exploitation（选择当前已知最优臂）vs exploration（尝试未充分探索的臂）。
- 主要算法：
  - Thompson Sampling：对每个臂维护 Beta 分布，按后验采样选择臂，自然平衡探索与利用。
  - UCB1（Upper Confidence Bound）：选择置信区间上界最大的臂，理论保证对数遗憾。
  - Exp3：对抗性 bandit，适合奖励分布非平稳的场景。
- 在 web crawling 中，arm 可以是域名、路径前缀、内容类型或抓取策略；reward 可以是 yield（新 URL 发现率）、topic relevance score 或 capture 成功率。
- Python 实现：`river` 库包含在线 MAB 算法；`vowpal-wabbit` 支持 contextual bandit。

## 与 WebArchiver 的相同点

- 都需要在有限抓取预算下最大化有价值内容的覆盖率。
- 都需要在线更新策略，而不是离线批量优化。
- 都需要对不同域名或路径段分配不同的抓取频率。

## 与 WebArchiver 的关键差异

- MAB 是算法框架，不处理 frontier 状态持久化、WARC 写入和归档证据。
- MAB 的 reward 信号需要明确定义，WebArchiver 当前的 learning loop 已有 yield 和 topic score，但尚未形式化为 bandit reward。
- Contextual bandit 需要特征工程，增加了实现复杂度。

## 对本项目的启发

- WebArchiver 的 online learning loop 可以把 domain/path 选择形式化为 MAB 问题，用 Thompson Sampling 替换当前的静态优先级公式。
- `LearningEvent` 的 yield 和 topic score 可以直接作为 bandit reward 信号，无需额外标注。
- 每个 domain 或 path prefix 作为一个 arm，bandit 算法决定下一轮分配给该 arm 的抓取配额。
- Exp3 适合处理 reward 分布随时间变化的场景（如季节性内容、新闻站点）。
- `river` 库的在线 MAB 实现可以直接集成到 WebArchiver 的 learning loop 中。

## 建议优先借鉴

1. 把当前 priority 公式的输出视为 bandit 的初始 prior，逐步引入 Thompson Sampling 更新。
2. 用 `LearningEvent.yield_score` 作为 reward，在每次 `record_attempt()` 后更新 arm 的后验分布。
3. 先在单个 domain 级别验证 MAB 调度效果，再推广到 path prefix 级别。
4. 记录每个 arm 的 exploration/exploitation 决策，用于后续策略版本比较。

## 参考资料

- Chapelle & Li, NIPS 2011: <https://papers.nips.cc/paper/2011/hash/e53a0a2978c28872a4505bdb51db06dc-Abstract.html>
- `river` MAB 实现：<https://riverml.xyz/latest/api/bandit/>
- `vowpal-wabbit` contextual bandit：<https://vowpalwabbit.org/docs/vowpal_wabbit/python/latest/tutorials/contextual_bandits.html>
