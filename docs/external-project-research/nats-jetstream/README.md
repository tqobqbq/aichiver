# NATS JetStream

## 基本信息

- 类型：persistent streaming + KV / object store / work queue
- 主线归属：主线 2（跨区 frontier handoff）+ 主线 3（trial worker 派发）
- 官网：<https://github.com/nats-io/nats-server>
- 文档：<https://docs.nats.io/nats-concepts/jetstream>

## 为什么纳入

WebArchiver 的 frontier 在十亿级 URL / 多 worker / 多区域部署后，需要：

- 跨进程 / 跨区域的可靠 message 派发（不是只在单 Postgres 实例内）
- 持久 stream（worker crash 不丢消息）
- Work queue 语义（一条消息只交付一个 consumer，处理成功后删除）
- KV store（worker 状态 / shard lease）
- Object store（artifact 临时缓冲）

JetStream 是 NATS 内置的 streaming subsystem，单二进制即可提供 Kafka-like stream、KV、object store 和 work queue。比 Kafka 轻量得多（单节点 ~20MB binary），比 Redis Stream 持久化更强，比 RabbitMQ 在 cross-region 上更简洁。

## 可借鉴点

- **Work queue stream**：`STREAM frontier-fetch RETENTION workqueue` 中的消息被任一 consumer ack 后立即删除；这是 SQS / pgmq 语义在 NATS 里的实现。
- **Stream subjects**：消息按 subject 路由（`frontier.fetch.host.<apex_id>`）；不同 subject 可以走不同 consumer group。WebArchiver 可以按 apex 分发 fetch 任务，让 per-host consumer 自然成为 owner。
- **Ack wait + max deliver**：消费者必须在 `AckWait`（visibility timeout）内 ack；超时消息自动重发，达到 `MaxDeliver` 后进入 DLQ stream。和 WebArchiver ready-row claim marker 的 visibility timeout 模型一致。
- **Consumer pending / lag view**：JetStream consumer 视角会把 ack pending、redelivery 和待消费 backlog 作为 operator 观察面。WebArchiver 可借鉴这个 shape，为 Postgres hot queue 暴露 compact lag profile，但不把它误报成精确 queue depth 或 worker liveness。
- **KV store**：`nats kv add frontier-host-state --history=10 --ttl=24h` 提供版本化、TTL、watch 的 KV；适合 worker shard lease、robots cache、host token bucket。
- **Object store**：`nats object add capture-staging --max-bytes=10gb` 提供 chunked 大 blob 存储；适合 trial run artifact 临时 buffer。
- **Cluster + super-cluster**：JetStream 支持跨区 super-cluster，stream 可以选择 mirror / source 复制策略，远比 Redis Sentinel / Cluster 更直接。
- **Leaf node**：边缘节点轻量连接到中心，适合 region-local worker 通过 leaf node 与中心 frontier 通信。

## 与 WebArchiver 的差异

- WebArchiver 当前 frontier state、lease、attempt 都在 Postgres 中；JetStream 是事件流，不能替代 SQL state machine。引入 JetStream 应作为"派发层"，state truth 仍在 Postgres。
- JetStream 是 at-least-once；exactly-once 需要应用层 idempotency key。WebArchiver 已经有 `claim_marker_attempt_url` 作为 commit key，可以直接用作 JetStream message dedup key (`Nats-Msg-Id` header)。
- JetStream 的 KV store 不支持复杂查询（只有 get/put/delete/watch）；不能替代 `host_budget_states`、`topic_frontier_states` 这种需要范围扫描 / 条件 update 的表。
- JetStream binary 是 Go；运维需要单独学习 NATS CLI / monitor。

## 本轮落地

- 写入 `docs/external-project-research/nats-jetstream/README.md`。
- 不在本轮引入 NATS；继续保持 Postgres-centric。
- 在 worker concurrency v1 design 时，把 JetStream 列为跨区 / 多机派发候选，与 Dramatiq + Redis 比较。
- 当前落地为 Postgres ready queue 的只读 lag profile：`FrontierRunner.frontier_ready_queue_lag_profile()` 和 `GET /api/frontier/ready-queue/lag-profile` 返回 `nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1`，在 bounded ready rows 上聚合 `oldest_ready_lag_seconds`、`shard_profiles` 和 `ready_bucket_profiles`。limitations 包含 `bounded_ready_rows_only`、`not_exact_queue_depth`、`not_throughput_metric`、`not_worker_lease` 和 `raw_urls_not_returned`；它是 backlog evidence，不是 JetStream runtime、精确 queue depth 或 worker lease。

## 后续建议

1. 多机部署评估：JetStream 作为 fetch task 派发，consumer 仍把结果写回 Postgres；与 Dramatiq + Redis 比较的关键是 cross-region 与持久 stream 需求。
2. 评估 KV store 作为 robots.txt cache 与 host_budget_states 的快速 read-only mirror，避免 Postgres hot-row 竞争。
3. 评估 Object store 作为 trial run artifact 临时存储，10 min TTL 后转入正式 artifact storage，避免 trial 失败时 artifact 占用 production storage quota。
4. 使用 JetStream 跨区 super-cluster 部署 region-local crawler；leaf node + per-region consumer group 提供本地化抓取，最终 attempt result 仍汇总到中心 Postgres。

## 参考资料

- <https://docs.nats.io/nats-concepts/jetstream>
- <https://docs.nats.io/nats-concepts/jetstream/streams#retention-policies>
- <https://docs.nats.io/running-a-nats-service/configuration/leafnodes>
