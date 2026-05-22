# Jump Consistent Hash

## 基本信息

- 类型：consistent hashing algorithm / distributed assignment method
- 主线归属：主线 2
- 论文：John Lamping、Eric Veach, "A Fast, Minimal Memory, Consistent Hash Algorithm", 2014
- 相关系统参考：Google Maglev 使用 consistent hashing 和 connection tracking 来降低 backend fault / membership 变化对连接的影响。

## 为什么纳入

WebArchiver 已经用 Rendezvous / HRW hashing 为 bounded frontier page 输出 `frontier_worker_assignment` diagnostic evidence。下一步需要回答 operator 更关心的问题：worker membership 变化时，多少 host / URL 会换 owner。

Jump Consistent Hash 的价值不在于替换当前 HRW helper，而在于提供一个高质量对照：分布式 assignment algorithm 应该能解释 memory footprint、membership change、movement rate 和 worker-count assumptions。WebArchiver 当前 worker id 不是连续 bucket index，因此继续用 HRW 更适合，但需要补 rebalance / churn evidence。

## 公开资料里的实现框架细节

- Jump Consistent Hash 目标是 fast、minimal memory、一致性 hash。
- 输入通常是 key 与 bucket 数，输出 bucket id。
- 适合 bucket 编号连续、worker count 变化可由 bucket count 表达的场景。
- 论文强调算法可以用很少状态完成 assignment，因此适合作为 distributed sharding 的轻量参考。
- Google Maglev 的公开论文说明 consistent hashing 在生产 load-balancing 中还要配合 connection tracking、fault handling 和 table / backend membership 管理。

## 与 WebArchiver 的相同点

- 都需要根据稳定 key 把大量对象映射到 worker / shard。
- 都需要在 worker set 变化时估算 movement，而不是只输出当前 owner。
- 都需要避免把完整 URL 列表或完整 host list 长期写入热调度状态。

## 与 WebArchiver 的关键差异

- Jump Consistent Hash 假设 bucket count 是核心输入；WebArchiver 的 worker membership 是 worker id 集合，当前更适合 HRW / Rendezvous hashing。
- Jump / Maglev 只解决 assignment；WebArchiver 还需要 host budget、robots、frontier lease、failure detector、crawl attempt、topic relevance 和 saved evidence lineage。
- 当前 `frontier_worker_rebalance_plan()` 只是 bounded diagnostic profile，不会创建 worker lease，也不会改变 `run_next()` 的 live selection。

## 对本项目的启发

- worker assignment diagnostic 不能只显示 `assigned_worker_id`，还要能回答 membership 变化带来的 host / URL movement。
- movement profile 应按 host 聚合，因为 host 是 politeness、robots、DNS、cooldown 和 budget 的自然边界。
- payload 应返回 worker set hash、ring version、added / removed worker、movement rate 和 bounded moved-host hash samples，而不是 raw URL 或 raw host。
- limitations 必须继续标记 `not_frontier_claim`、`not_worker_lease` 和 `no_failure_detector`，避免 operator 把 rebalance estimate 当成真实分布式 ownership。

## 本轮落地

- 新增 `scheduler.url_identity.frontier_worker_rebalance_plan()`，输入 bounded URL 样本、current worker set、next worker set 和 ring version，输出 host / URL movement summary；bounded moved-host samples 会带 `moved_host_sample_limit`、`moved_host_sample_count` 和 `moved_host_samples_truncated`。
- 新增 `FrontierRunner.frontier_worker_rebalance_plan()`，基于 runtime projection 生成 bounded rebalance diagnostic。
- 新增 `GET /api/frontier/worker-rebalance-plan`，用于 operator 估算 worker membership 变化前后的 owner churn。

## 建议优先借鉴

1. 后续真正的 worker membership control plane 应独立保存 ring version、worker heartbeat 和 failure detector evidence。
2. 如果 worker id 能稳定映射为连续 bucket，可再评估 Jump Consistent Hash；当前 HRW 对任意 worker id 集合更直接。
3. 对大规模 frontier，rebalance profile 应只返回 aggregate count、worker deltas 和 host hash sample，不返回 raw URL。

## 参考资料

- <https://arxiv.org/abs/1406.2294>
- <https://research.google/pubs/maglev-a-fast-and-reliable-software-network-load-balancer/>
