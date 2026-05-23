# Apache Flink

## 基本信息

- 类型：stateful stream processing engine
- 主线归属：主线 2
- 官网：<https://flink.apache.org/>
- 文档：<https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/concepts/stateful-stream-processing/>

## 为什么纳入

WebArchiver 的 frontier 已经有 Kafka-inspired state-log compaction plan、Bigtable/Cassandra-inspired ready bucket plan 和 append-only attempt retention plan，但还缺少“如果 frontier state update runtime 崩溃，如何恢复到一个有界 replay tail”的 checkpoint/recovery 边界。

Flink 的 stateful stream processing 模型适合作为这个边界的参照：周期性 checkpoint 保存 keyed/operator state 与 source position，恢复时从最近完成的 checkpoint 载入状态，再重放 checkpoint 之后的输入。WebArchiver 不需要引入 Flink runtime，但需要把 frontier state snapshot、state update tail、worker lease 和 exactly-once 边界说清楚。

## 公开资料里的实现框架细节

- Flink 面向 bounded / unbounded stream 的 stateful computation。
- Flink checkpoint 机制会对分布式数据流与 operator/keyed state 形成一致快照。
- 对 Kafka 这类 source，checkpoint 也会记录可恢复的 source position / offset。
- 失败恢复时，从最近完成的 checkpoint 恢复 state，并重放后续输入。
- savepoint 是人工触发的状态快照，适合升级、迁移和长期保存。
- incremental checkpoint 用于降低大状态快照成本。

## 与 WebArchiver 的相同点

- 都需要处理持续到来的 state update。
- 都需要把 latest state snapshot 与 update log / source offset 分开。
- 都需要在大规模 state 下限制恢复时需要重放的 tail。
- 都需要明确 exactly-once、lease、failure detector 和 side effect commit 的边界。

## 与 WebArchiver 的关键差异

- Flink 是通用 stream processing runtime；WebArchiver 当前仍是应用内 frontier service，不引入 Flink job manager、barrier alignment 或 state backend。
- Flink 可以给 stateful pipeline 提供 exactly-once state consistency；WebArchiver 当前新增的 checkpoint recovery plan 只是容量/边界诊断，不提供 exactly-once guarantee。
- WebArchiver 还要处理 URL identity、host budget、robots、topic relevance、archive evidence 和 AI script execution，这些不属于 Flink 本身。

## 对本项目的启发

- frontier state-log plan 旁边应有 checkpoint recovery plan，明确 snapshot size、checkpoint delta、replay tail 和 restore path。
- checkpoint payload 应保存 compact latest frontier state 与 source offsets / update sequence，不保存 raw URL。
- replay tail 需要有显式时间窗口和 per-shard size estimate，否则一千亿级 state updates 会让恢复时间不可控。
- limitations 必须包含 `not_runtime_checkpoint`、`not_worker_lease`、`not_exactly_once_guarantee` 和 `not_failure_detector`。

## 本轮落地

- 新增 `scheduler.url_identity.frontier_checkpoint_recovery_plan()`。
- 新增 `GET /api/frontier/checkpoint-recovery-plan`。
- 输出 `flink-kafka-inspired-frontier-checkpoint-recovery-plan-v1`，估算 checkpoint snapshot、per-checkpoint update delta 和 recovery replay tail。

## 2026-05-23 追加落地：checkpoint recovery readiness

容量计划之后还需要一个 current-state evidence surface，避免 operator 只看到理论 checkpoint sizing，却不知道当前 hot state / replay tail 是否具备恢复所需的最小证据。本轮新增 `FrontierRunner.frontier_checkpoint_recovery_readiness_profile()` 和 `GET /api/frontier/checkpoint-recovery-readiness-profile`：

- profile 为 `flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1`。
- source 为 `frontier_ready_queue_and_frontier_attempts`。
- 从 bounded `frontier_ready_queue` hot state sample 和 recent `frontier_attempts` replay tail 汇总 `recovery_readiness.status`、blockers、checkpoint row-key / claim-payload coverage、replay event-time / result-commit / frontier-state / lease coverage，以及 bounded `checkpoint_state_profiles` / `replay_tail_profiles`。
- `checkpoint_recovery_contract.reference_model=flink_checkpoint_plus_delta_change_feed_replay_tail`，restore path 是先加载最新完成 checkpoint，再 replay attempt tail。
- limitations 明确 `bounded_hot_state_rows_only`、`bounded_recent_attempts_only`、`not_runtime_checkpoint`、`not_checkpoint_writer`、`not_recovery_executor`、`not_point_in_time_correct_replay`、`not_worker_lease`、`not_exactly_once_guarantee`、`not_failure_detector`、`raw_urls_not_returned`、`raw_error_text_not_returned` 和 `raw_worker_identity_not_returned`。

## 建议优先借鉴

1. 后续真实 frontier worker runtime 应把 claim/update stage、checkpoint、lease expiry 和 idempotent result commit 拆成显式 contract。
2. checkpoint recovery plan 应和 Kafka-style state update log、Bigtable/Cassandra ready row、Parquet/Iceberg attempt retention 保持分层。
3. 在 exactly-once 能被证明前，所有接口都应明确标记不是 exactly-once guarantee。

## 参考资料

- <https://flink.apache.org/>
- <https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/concepts/stateful-stream-processing/>
- <https://flink.apache.org/2018/01/30/managing-large-state-in-apache-flink-an-intro-to-incremental-checkpointing/>
