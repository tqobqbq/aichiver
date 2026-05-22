# Ray (distributed Python runtime)

## 基本信息

- 类型：distributed Python actors / tasks / object store
- 主线归属：主线 2（multi-worker fetch / scoring）+ 主线 3（trial worker scaling）
- 官网：<https://github.com/ray-project/ray>
- 文档：<https://docs.ray.io/en/latest/>

## 为什么纳入

WebArchiver 当前 worker 模型是 `ProcessPoolExecutor`（单机进程池），10^9 URL 规模下必然需要跨机器 worker fabric。Ray 提供：

- Stateless task (`@ray.remote def fetch(...)`) 与 stateful actor (`@ray.remote class HostActor:`) 统一模型
- 跨机器 object store（zero-copy in-process passing，跨机器自动 spill 到 plasma）
- Autoscaler（与 Kubernetes/EC2/GCP 集成，按 task 队列长度自动扩缩 worker）
- Placement group（让 render-heavy worker 与 extract-light worker 分别落在 GPU node / CPU node）

最有价值的是 **actor-per-host pattern**：一个长生命周期 actor 固定在一个 host，独占该 host 的 robots cache、cookie jar、rate-limit 桶、connection pool。这正是 WebArchiver 的 `HostBudgetState` 在分布式语义下的对应。

## 可借鉴点

- **Actor-per-host**：`actor = HostActor.options(name=f"host:{apex_id}", lifetime="detached").remote()`；命名 actor 跨进程发现，`get_actor("host:123")` 即取已有 actor。Ray 的 actor lifecycle 与 WebArchiver 的 `FrontierWorkerLease.shard_id` 对应。
- **Placement group**：`pg = placement_group([{"CPU": 4, "memory": 8e9}] * 8, strategy="STRICT_SPREAD")` 强制 worker 跨 node 分布，避免单 node 拖累整组。Render-heavy worker（Playwright）与 extract-light worker（requests-only）应该不同 placement group。
- **Object store**：worker 间传递大 blob（artifact）走 zero-copy plasma store；这是把 trial run artifact 临时缓冲在内存而不是 S3 上传的关键。
- **Ray Data**：streaming dataset pipeline，把 capture batch -> readability extraction -> embedding -> vector index 作为 streaming pipeline 跑；不需要重写 stage 接口。
- **Ray Serve**：把 LLM provider 包成 service，自动 batching；适合 generated-spec evaluator 调用 Claude 时减少 latency 与 cost。
- **Autoscaler**：`ray up cluster.yaml` 与 Kubernetes operator 都支持；按 pending task 数自动扩缩节点。

## 与 WebArchiver 的差异

- Ray 本质是单 cluster；跨区部署需要 multi-cluster federation（复杂）。
- Ray actor 状态在 worker 进程内存中，actor 进程 crash 后状态丢失（除非用 `lifetime="detached"` + 外部 state store）。WebArchiver 的 host_budget_states 必须保持在 Postgres，actor 只是 cache。
- Ray 与 Trial DB role isolation 不直接兼容：actor 进程不是 root subprocess，无法切换 DB role。Trial worker 仍应走 subprocess 路径。
- Ray 内存占用比 raw multiprocessing 高（ray runtime ~200MB/worker）；小规模部署不划算。
- Ray 与 PostgreSQL connection pooling：每个 worker 进程都需要独立 connection；ray autoscaler 扩到 100 worker 时需要 pgbouncer。

## 本轮落地

- 写入 `docs/external-project-research/ray/README.md`。
- 不在本轮引入 Ray；保持 ProcessPoolExecutor。
- 在 worker concurrency v2 design 时把 Ray 列为候选与 Dramatiq / NATS JetStream 比较：Ray 适合 actor-per-host + 大对象传递；Dramatiq + 自定义 backend 适合 simple task queue；NATS JetStream 适合 cross-region。

## 后续建议

1. 把当前 `worker/service.py` 抽象成 `WorkerBackend` 接口，让 ProcessPoolExecutor / Ray / Dramatiq 互换。
2. 用 Ray actor 实现 per-host worker：actor 启动时 load `HostBudgetState` + `RobotsCache`，每次 fetch 在 actor 内做 rate-limit / robots check，结果回传后 commit 到 Postgres。
3. 评估 Ray Serve 作为 LLM provider proxy，给所有 generated-spec evaluator 调用做 prompt batching 与 token budget 控制。

## 参考资料

- <https://docs.ray.io/en/latest/ray-core/actors.html>
- <https://docs.ray.io/en/latest/ray-core/scheduling/placement-group.html>
- <https://docs.ray.io/en/latest/data/data.html>
