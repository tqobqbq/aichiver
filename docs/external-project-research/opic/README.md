# OPIC（Online Page Importance Computation）

## 基本信息

- 类型：学术算法 + Apache Nutch 实现（OPICScoringFilter）
- 主线归属：主线 2
- 论文：Abiteboul et al., "Adaptive On-Line Page Importance Computation", WWW 2003
- Nutch 实现：`org.apache.nutch.scoring.opic.OPICScoringFilter`
- 官方文档：Nutch 源码和原始论文

## 公开资料里的实现框架细节

- 核心思想：每个页面持有一定量的"现金"（cash），初始值由入链权重决定。
- 当页面被抓取时，它的现金均匀分配给所有出链页面，自身现金归零。
- 未被抓取的页面持续积累入链分配的现金，积累越多说明越重要。
- frontier 按 cash 值排序，优先抓取积累现金最多的页面。
- 不需要存储完整链接矩阵，只需维护每个 URL 的当前 cash 值。
- 在线算法：每次抓取后立即更新出链 cash，无需全局迭代。
- Apache Nutch 的 `OPICScoringFilter` 实现了完整的 cash 传播逻辑。

## 与 WebArchiver 的相同点

- 都需要对 URL 进行重要性排序，优先抓取高价值页面。
- 都需要在线更新优先级，而不是离线批量计算。
- 都需要利用链接结构推断页面重要性。

## 与 WebArchiver 的关键差异

- OPIC 是纯排序算法，不处理归档证据、WARC 写入和结构化保存。
- OPIC 不包含 WebArchiver 的 topic scoring、AI 生成脚本和 learning loop。
- WebArchiver 当前优先级基于 topic relevance 和 branch yield；OPIC 基于链接入度权重。

## 对本项目的启发

- OPIC cash 值可以作为 WebArchiver frontier priority 的一个权重分量，与 topic score 和 branch yield 组合。
- 在线 cash 传播机制可以在 `record_attempt()` 时触发，把出链 URL 的 priority 按 OPIC 规则更新。
- 不需要存储完整链接矩阵的特性使 OPIC 适合 WebArchiver 的大规模场景（10^9 URLs）。
- OPIC 提供了 PageRank 语义的近似，而不需要全局迭代，适合增量式 frontier 更新。

## 建议优先借鉴

1. 在 `FrontierUrl` 或 `FrontierAttempt` 上增加 `opic_cash` 字段，记录当前积累值。
2. 在 `record_attempt()` 时把 cash 均匀分配给出链 URL，更新其 priority。
3. 把 OPIC cash 作为 priority 公式的一个可调权重，与 topic score 线性组合。

## 参考资料

- Abiteboul et al., WWW 2003: <https://dl.acm.org/doi/10.1145/775152.775192>
- Apache Nutch OPICScoringFilter: <https://github.com/apache/nutch/blob/master/src/plugin/scoring-opic/>
