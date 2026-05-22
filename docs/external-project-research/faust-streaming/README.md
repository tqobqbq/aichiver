# Faust-streaming (Kafka stream processing in Python)

## 基本信息

- 类型：Python 流处理库（Robinhood Faust 维护分支）
- 主线归属：主线 2（frontier state stream / topic learning event stream）
- 项目：<https://github.com/faust-streaming/faust>
- 文档：<https://faust-streaming.github.io/faust/>

## 为什么纳入

WebArchiver 的 `frontier_learning_events` 已经是事件账本，但消费方式仍是 SQL `SELECT ... ORDER BY created_at` 批量重算。Faust 给出一个不同的设计：

- 事件 stream 是真相源（compacted Kafka topic）
- 本地 RocksDB 维护 stream 的 materialized view（Faust `Table`）
- 消费者可以从 latest offset 续传，crash 后自动 recover

`frontier_learning_events` + `branch_yield_metrics` + `topic_scorer_versions` 是天然的 "compacted log + materialized table" 组合。Faust 给出了如何把这个 pattern 做对（exactly-once semantics、changelog topic、rebalance protocol）。

## 可借鉴点

- **App + agent + table**：`app = faust.App('webarchiver', broker='kafka://...')`、`@app.agent(topic)` 把消费者函数注册成 agent、`table = app.Table('host-budget', default=int)` 自动 backing changelog topic。
- **Table = compacted-topic + local RocksDB**：table 写入会同步 publish 到 changelog topic；agent restart 后 table 从 changelog topic replay 恢复，不依赖外部状态。WebArchiver 的 `HostBudgetState` 是同样形态：当前状态 = compacted state，update event 进 log。
- **Windowed table**：`table = app.Table('latency').tumbling(60.0)` 自动按时间窗口聚合；适合 rolling latency / rolling success rate 的精确实现，比 EWMA 更可解释。
- **Stream join**：两个 stream 按 key join，输出新 stream。WebArchiver 的 `frontier_attempts` + `topic_review_labels` 可以按 url_id join，输出 `labeled_attempts` 流用于 scorer 训练。
- **Exactly-once semantics**：Kafka transactions + idempotent producer。WebArchiver 的 result commit 想要 exactly-once 时，Faust 是参考实现。

## 与 WebArchiver 的差异

- Faust 需要 Kafka cluster；WebArchiver 想保持 Postgres-only 时不直接采用。
- Faust 1.x 已 EOL；faust-streaming fork 维护，但社区比 Kafka Streams (JVM) 小得多。
- Faust 不是 async-first；与 FastAPI 协同需要谨慎管理 event loop。
- Faust 的 RocksDB 依赖在 Linux/macOS 之外不稳。

## 本轮落地

- 写入 `docs/external-project-research/faust-streaming/README.md`。
- 不引入 Faust；继续把 frontier_learning_events 作为 Postgres 事件表。
- 在 topic learning loop v2 设计时，把 Faust 的 "compacted log + materialized table + windowed aggregate" 作为概念参照，决定是否引入 Kafka。

## 后续建议

1. 评估 PG `LISTEN/NOTIFY` 模拟 changelog topic：写入 frontier_learning_events 后 NOTIFY，订阅方维护内存 table；这是 single-node 上的轻量 Faust 替代。
2. 如果引入 Kafka（参见 `apache-kafka/`），把 frontier_learning_events 实现为 compacted topic，host_budget_states / branch_yield_metrics 作为 Faust-style materialized table。
3. windowed latency aggregation：把当前 `_apply_adaptive_throttling` 的 EWMA 改为 60s tumbling window with explicit p95 metric，提供更可解释的 host 健康信号。

## 参考资料

- <https://faust-streaming.github.io/faust/userguide/tables.html>
- <https://faust-streaming.github.io/faust/userguide/streams.html>
