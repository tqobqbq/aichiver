# Rendezvous Hashing

## 基本信息

- 类型：distributed assignment / highest random weight hashing algorithm
- 主线归属：主线 2
- 论文：David Thaler、Chinya V. Ravishankar, "Using Name-Based Mappings to Increase Hit Rates", IEEE/ACM Transactions on Networking, 1998
- 技术报告：David Thaler, "A Name-Based Mapping Scheme for Rendezvous", University of Michigan CSE-TR-316-96

## 为什么纳入

UbiCrawler 说明 crawler worker ownership 需要 agent membership 和 consistent assignment。WebArchiver 目前还没有分布式 frontier worker lease，但已经有 `frontier_host_partition()` 这种 host-level diagnostic partition evidence。Rendezvous / highest random weight hashing 提供了一个更接近 membership-aware assignment 的轻量算法边界：给定 key 和 worker set，各节点可以独立算出同一个 owner，不需要把完整 URL 队列复制到每个 worker。

## 公开资料里的实现框架细节

- Rendezvous hashing 也叫 highest random weight hashing。
- 输入是对象名 / key 与一组候选 server / worker。
- 对每个候选计算权重，选择最高权重的候选作为 owner。
- 该方法适合让多个 client 对对象到 server 的映射达成一致。
- worker set 变化时，只需要重算 assignment；相对 naive modulo hash，membership 变化时的重分配边界更清晰。

## 与 WebArchiver 的相同点

- 都需要把 host / URL key 映射到执行者或 shard。
- 都需要让 assignment 可复现、可审计，并且不要依赖 database offset scan。
- 都需要在 worker membership 变化时保留版本证据，避免 operator 无法解释为什么某个 host 被分配给不同 worker。

## 与 WebArchiver 的关键差异

- Rendezvous hashing 只是 assignment algorithm；WebArchiver 还需要 frontier queue state、robots/politeness、host budget、lease、failure detector 和 capture/replay evidence。
- `frontier_worker_assignment()` 当前只输出 diagnostic evidence，不会 claim frontier row、不会创建 worker lease，也不会改变 `run_next()` live selection。

## 对本项目的启发

- frontier worker assignment evidence 应包含 `ring_version`、`worker_set_hash`、`replica_count` 和 `assigned_worker_id`，否则无法审计 membership 变化。
- 每个 item 只保留 compact `worker_set_hash` 和 assigned worker，不重复保存完整 worker list，避免 bounded frontier export 在十亿级 URL 下膨胀。
- assignment helper 应集中在 `scheduler.url_identity`，与 canonical host normalization、modulo partition 和 locality key 使用同一套 URL identity 边界。
- payload 必须继续标记 `not_worker_lease`、`not_frontier_claim` 和 `no_failure_detector`，避免把 diagnostic assignment 误当成分布式 worker ownership。

## 本轮落地

- 新增 `scheduler.url_identity.frontier_worker_assignment()`，输出 `ubicrawler-inspired-frontier-worker-assignment-v1`。
- `GET /api/frontier/page?worker_ids=worker-a,worker-b&ring_version=...&replica_count=3` 会为 bounded page item 附加 `frontier_worker_assignment`，并在 page 顶层返回 `worker_assignment` 摘要。
- assignment 使用 normalized host 作为 partition key，算法标记为 `highest-random-weight`，并记录 `worker_set_hash`、`assignment_score_hash_prefix`、`ring_version` 和 `replica_count`。

## 建议优先借鉴

1. 后续真正的 distributed frontier worker lease 应把该 diagnostic assignment 与 worker heartbeat / failure detector / lease claim 拆开治理。
2. ring version 应来自独立 worker membership 控制面，而不是由 API 调用方自由传入。
3. 如果需要多副本 owner，可在同一 HRW 排序基础上输出 top-k，但仍要保持 payload compact。

## 参考资料

- <https://www.eecs.umich.edu/techreports/cse/96/CSE-TR-316-96.pdf>
- <https://www.sciweavers.org/publications/using-name-based-mappings-increase-hit-rates>
