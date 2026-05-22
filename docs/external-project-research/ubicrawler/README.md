# UbiCrawler

## 基本信息

- 类型：学术 / 研究型 fully distributed web crawler
- 主线归属：主线 2
- 论文：Paolo Boldi、Bruno Codenotti、Massimo Santini、Sebastiano Vigna，"UbiCrawler: a scalable fully distributed Web crawler"，Software: Practice and Experience 34(8):711-726，2004，DOI `10.1002/spe.587`
- 公开资料：University of Milan IRIS 条目、Software: Practice and Experience 论文 PDF、WWW 2002 poster page

## 公开资料里的实现框架细节

- UbiCrawler 的目标是 fully distributed crawler：没有中心 manager 来决定 URL 所属 worker。
- 每个 agent 只用本地可计算的 assignment function 判断某个 host 应由哪个 agent 负责。
- 论文把分配单元建模为 host，而不是单个 URL；同一 host 的抓取由同一 agent / thread 负责，有利于 politeness、DNS 和 robots 处理。
- assignment function 的目标包括 balancing 和 contravariance：新增 agent 时，旧 agent 之间不应大规模互相迁移 host；agent crash / restart 时也不应导致 host assignment 大范围混乱。
- 论文采用 consistent hashing，并进一步描述 identifier-seeded consistent hashing；agent replica 由 agent identifier 派生，让所有 agent 对同一 host 的 owner 得出一致结果。
- 论文明确指出简单 host modulo hash 可本地计算且平衡性不错，但 agent crash / membership 变化时会导致大部分 host assignment 改变，因此不适合作为完整 fault-tolerant distributed assignment。

## 与 WebArchiver 的相同点

- 都需要在十亿级 URL / 千亿次 crawl 下避免中心化、无界 JSON 或完整 URL 字符串成为调度主路径。
- 都把 host 作为 politeness、cooldown、robots 和 crawl pressure 的关键边界。
- WebArchiver 已有 canonical frontier identity、compact duplicate hash、host budget state、frontier lease / attempt evidence 和 bounded frontier page；这些都可以作为未来 distributed assignment 的输入。

## 与 WebArchiver 的关键差异

- UbiCrawler 是 crawler runtime 架构；WebArchiver 还要同时保留归档证据、replay、topic relevance learning、AI generated crawler 和 useful-information save policy。
- UbiCrawler 的 assignment 是 worker ownership 机制；WebArchiver 当前新增的 `frontier_host_partition()` 和 `frontier_worker_assignment()` 都只是 diagnostic assignment evidence，limitations 包含 `not_worker_lease`，不会 claim worker lease，也不会改变 `run_next()` live ordering。
- UbiCrawler 使用 consistent hashing ring 和 agent membership；WebArchiver 的旧 `frontier_host_partition()` 使用 host SHA-256 prefix modulo `partition_count`，limitations 明确包含 `modulo_partition_not_consistent_hash_ring`。本轮新增的 `frontier_worker_assignment()` 改用 `highest-random-weight` 形式的 membership-aware assignment evidence，返回 `ring_version`、`replica_count`、`worker_set_hash` 和 `assigned_worker_id`，但仍不是 worker lease。

## 对本项目的启发

- frontier page / export / offline worker scan 应先带稳定 host partition evidence，避免未来靠 offset scan 或完整 URL 字符串临时分片。
- host-level partition 比 URL-level partition 更适合作为第一层 crawler ownership evidence，因为它天然贴合 robots、crawl-delay、request-rate、DNS 和 host budget。
- 当前 `frontier_host_partition()` 应保持纯函数、由 `scheduler.url_identity` 统一产出，复用 canonical host normalization，避免 sitemap ingest、frontier runner 和 graph export 各自实现不同分片算法。
- `GET /api/frontier/page?partition_count=N` 可以作为 operator/export 级 shard planning evidence：每个 item 返回 `frontier_partition.profile=ubicrawler-inspired-frontier-host-partition-v1`、`partition_id`、`partition_count` 和 hash prefix；这不是 distributed queue ownership。
- `GET /api/frontier/page?worker_ids=worker-a,worker-b&ring_version=...` 会返回 `frontier_worker_assignment.profile=ubicrawler-inspired-frontier-worker-assignment-v1`，用 normalized host、worker membership 和 ring version 生成 HRW assignment evidence；payload 明确包含 `not_frontier_claim`、`not_worker_lease` 和 `no_failure_detector` limitations。
- 后续真正的 distributed frontier worker 应从 modulo partition 迁移到 membership-aware consistent hash ring，并把 agent set、ring version、replica count、lease 和 failure detector evidence 写入独立控制面。

## 建议优先借鉴

1. 把 host assignment 作为 frontier ownership 的第一层边界，而不是按 URL 字符串或 database offset 分片。
2. 把 partition / shard evidence 放进 bounded frontier scan，而不是膨胀 `frontier_attempts.result_json`。
3. 在文档和 payload 里区分 diagnostic modulo partition、consistent hash ring、worker lease 三个层级。
4. 后续做 worker ownership 前，先设计 membership / ring version / failure detector evidence，避免把简单 modulo hash 误用成 fault-tolerant assignment。

## 参考资料

- <https://air.unimi.it/handle/2434/4768>
- <https://ccc.inaoep.mx/~villasen/bib/crawler.pdf>
- <https://www.ra.ethz.ch/CDStore/www2002/poster/162/index.html>
