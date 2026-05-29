# Kubernetes Leases

## 基本信息

- 类型：distributed coordination / lightweight heartbeat API
- 主线归属：主线 2
- 官方文档：<https://kubernetes.io/docs/concepts/architecture/leases/>
- API reference：<https://kubernetes.io/docs/reference/kubernetes-api/cluster-resources/lease-v1/>
- client-go leader election：<https://pkg.go.dev/k8s.io/client-go/tools/leaderelection>

## 为什么纳入

WebArchiver 现在已有 per-attempt claim marker，用于单个 URL claim 的 visibility timeout、renewal 和 result commit evidence；旧 `frontier_leases` 表已删除，claim evidence 嵌入 ready queue / attempt / result commit。这个 per-attempt claim marker 还不是 worker liveness：如果未来有很多 worker 按 shard / host partition 消费 `frontier_ready_queue`，系统需要知道哪个 worker generation 仍活着，而不是只在每条 URL claim 上堆 heartbeat。

Kubernetes Lease API 正好提供这个分层参照：Lease 是轻量 coordination object，可用于 node heartbeat 和 leader election；其 spec 暴露 `holderIdentity`、`acquireTime`、`renewTime`、`leaseDurationSeconds`、`leaseTransitions` 等字段。WebArchiver 可以借鉴这种“小对象 + 周期 renew + generation/transition evidence”的模型，把 worker/shard ownership 与 URL attempt lease 分开。

## 可借鉴点

- Worker liveness 不应等同于 URL attempt lease。一个 worker 可以持有 shard / host partition lease，并在该 ownership 下 claim 多条 ready rows。
- Lease record 应包含 holder identity、renew time、duration 和 transition/version。ready row claim 只需要记录 `worker_id` / generation evidence，不需要复制完整 heartbeat history。
- Reclaim 可以先基于 worker lease 过期判断一批 owner rows 是否可回收，再用 per-attempt claim marker / result commit key 校验具体 result commit，避免单 worker crash 后只能逐条盲扫。
- Leader-election style lease 不等于 exactly-once。即使 worker lease 过期，late result 仍可能到达；WebArchiver 仍需要 attempt id、lease token 和 result commit key 做幂等/拒绝 evidence。

## 与 WebArchiver 的差异

- Kubernetes Lease 是 API server 中的 coordination resource；WebArchiver 当前是 PostgreSQL 应用表，不需要引入 Kubernetes API 作为依赖。
- Kubernetes node heartbeat 关注节点活性；WebArchiver 的 worker lease 还必须绑定 frontier shard、host partition、crawl job、strategy version 和 ready queue claim semantics。
- Kubernetes leader election 常用于少量 contenders；WebArchiver 的目标是十亿级 URL / 千亿 crawl，worker lease value 必须小，claim scan 必须继续走 compact ready key。

## 本轮落地

- 本轮已新增最小 `frontier_worker_leases` runtime 表和 worker/shard acquire / renew primitive。
- 当前 per-attempt claim evidence 仍来自 ready queue row claim marker、attempt 和 result commit ledger，manual stale-lease reclaim 不查询旧 `frontier_leases` 表。
- `run_next_from_frontier_ready_queue()` 已补齐 trial terminal result paths；worker tick 现在可以把 worker lease renewal 与一次 worker-bound ready queue run-next 串起来，但仍不是完整分布式 worker fleet。

## 后续建议

1. 继续完善 `frontier_worker_leases` 或同等轻量 ownership 层，字段围绕 `worker_id`、`shard_id` / host partition、`lease_generation`、`acquired_at`、`renewed_at`、`expires_at`、`transition_count` 和 compact policy snapshot。
2. ready-queue claim result 记录 `worker_id` 和 `worker_lease_generation`，但不要把 heartbeat token 或完整 liveness history 写入 hot row。
3. stale reclaim 先能按 expired worker generation 找到 candidate rows，再逐条用 ready-row claim marker、attempt id、claim token hash / expiry 做 result safety check。
4. 保持 ready-row claim marker / attempt / result commit ledger 作为 per-attempt commit evidence；worker lease 只解释 worker liveness 和 partition ownership，不替代 result commit contract。

## 参考资料

- <https://kubernetes.io/docs/concepts/architecture/leases/>
- <https://kubernetes.io/docs/reference/kubernetes-api/cluster-resources/lease-v1/>
- <https://pkg.go.dev/k8s.io/client-go/tools/leaderelection>
