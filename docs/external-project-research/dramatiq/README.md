# Dramatiq

## 基本信息

- 类型：Python task queue
- 主线归属：主线 2（fetch worker / scheduler）+ 主线 3（trial worker / generated-script run）
- 官网：<https://github.com/Bogdanp/dramatiq>
- 文档：<https://dramatiq.io/>

## 为什么纳入

WebArchiver 现在的 worker 模型是 `ProcessPoolExecutor`（trusted capture / apply_schema）和 `subprocess.Popen`（trial capture），都是同步、单机、无 retry / backoff / rate-limiting 机制。当 frontier 走向多 worker concurrency 后，需要：

- 跨进程 / 跨主机的 work queue 派发
- per-actor concurrency limit
- per-host rate limit（与 host_budget_states 协同）
- 指数退避 retry，区分 transient / permanent failure
- broker 故障恢复

Dramatiq 是比 Celery 更现代、API 更简洁的 Python task queue，支持 Redis / RabbitMQ broker，内置 RateLimiter / WindowRateLimiter / ConcurrentRateLimiter 中间件，retry 语义比 Celery 更可预测。

## 可借鉴点

- **Actor 模型**：`@dramatiq.actor(queue_name="fetch", max_retries=3, time_limit=60_000)` 装饰任何 Python 函数为 worker actor；调用方 `fetch.send(url, attempt_id)` 入队，worker 自动消费。语义比 Celery 的 `delay()` / `apply_async()` 简洁。
- **Middleware 栈**：Dramatiq 通过 middleware 实现 Prometheus 指标、retry、age limit、time limit、callbacks 等；middleware API 比 Celery 的 signal API 稳定得多。
- **RateLimiter**：`ConcurrentRateLimiter(backend, "fetch:host:{host}", limit=4)` 实现"同 host 最多 4 个并发 worker"，与 WebArchiver 的 `host_budget_states.allowed_concurrency` 直接对齐。
- **WindowRateLimiter**：`WindowRateLimiter(backend, "fetch:host:{host}", limit=10, window=60)` 实现"同 host 60 秒内最多 10 次请求"，与 robots `Crawl-delay` / `Request-rate` evidence 对齐。
- **Results backend**：可选 result backend (Redis / Memcached) 存任务返回值；WebArchiver 的 attempt result 可以直接走 Postgres，但 Dramatiq 提供 backend 抽象供以后扩展。
- **Generic broker**：可以同时接 Redis 和 RabbitMQ；Redis broker 简单、轻量；RabbitMQ broker 提供 AMQP exchange / routing。
- **Pause / resume**：dramatiq-cli 支持 stop / reload worker，便于 ops 控制。

## 与 WebArchiver 的差异

- WebArchiver 当前的 trial worker 边界是 OS subprocess + restricted DB role（参见 `docs/architecture.md`）。Dramatiq actor 本身是同进程线程或独立 worker 进程；与 trial DB role isolation 模型相比，Dramatiq 不提供原生 DB role 限制。
- WebArchiver 的 host budget 是数据库状态；Dramatiq RateLimiter 默认用 Redis backend。要让 Dramatiq RateLimiter 与 host budget 同步，需要 custom backend（基于 Postgres）或把 host budget 镜像到 Redis。
- WebArchiver 的 trial run 需要 result 写入 `frontier_attempts`、artifact storage、capture_search_documents 等多张表；Dramatiq actor 必须自己组合这些写入，不能完全替代 application-layer service。
- Dramatiq 不支持 Python <3.8 的 cooperative scheduling；它是抢占式 worker process。

## 本轮落地

- 写入 `docs/external-project-research/dramatiq/README.md`。
- 不在本轮引入 Dramatiq；继续使用 ProcessPoolExecutor + subprocess。
- 在 `docs/architecture.md` 与 `docs/superpowers/specs/` 后续 worker concurrency design 时，把 Dramatiq 列为 default Python task queue 候选，与 Celery / RQ / Huey / NATS JetStream 做权衡。

## 后续建议

1. 设计 worker concurrency v1 时，把 broker (Redis) + Dramatiq actor + middleware 作为 baseline；评估自定义 Postgres-backed RateLimiter backend，与 `host_budget_states` 在同一 transaction 里更新。
2. 把当前 `ProcessPoolExecutor` 包成 Dramatiq actor 的 "in-process backend"，让 single-host 部署不需要 Redis broker 也能运行；多 host 部署只需要切换 broker。
3. 评估 Dramatiq + NATS JetStream broker (`dramatiq-jetstream`) 作为跨区 worker 路径，避免 Redis 集中点。
4. Trial worker 由于 DB role isolation 要求，保持独立 subprocess 入口；Dramatiq 只用于 trusted execution path。

## 参考资料

- <https://dramatiq.io/guide.html>
- <https://dramatiq.io/reference/rate_limits.html>
- <https://gist.github.com/Bogdanp/9bf6c54f9c1ef9c91f4a8e0c1f5b8e8b>
