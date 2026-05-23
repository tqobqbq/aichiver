# Delta Lake Change Data Feed

调研日期：2026-05-21

官方资料：

- https://docs.delta.io/delta-change-data-feed/

## 与 WebArchiver 的关系

Delta Lake Change Data Feed 在 table 启用后记录 row-level insert/delete/update change events，并支持 batch/streaming 读取。官方文档也强调：change feed 不是默认开启，且只记录启用后的变化；change data 会受表 retention / vacuum 策略影响。

这对 WebArchiver 的第二条主线很重要：十亿 URL 和千亿次抓取下，不能把每次 frontier state 变化都永久塞进热表或把 raw decision JSON 当作唯一真相。更合理的边界是：

- hot state：只保存 latest frontier state、ready queue row、active lease。
- change feed：保存 compact state update / attempt outcome / learning signal。
- cold export：把长期分析需要的 change feed 转为 columnar partition。
- retention：明确哪些 audit 是 bounded sample，哪些是可恢复 replay tail，哪些才是长期审计。

## 可直接借鉴的设计

- change feed 要显式启用，避免默认把所有状态变化都永久保存。
- checkpoint / version / timestamp 是 replay state update 的边界，不是无限扫描热表。
- retention policy 必须进入 operator documentation，否则“可追溯”会被误解成“永远存所有 raw event”。

## 本轮对本项目的启发

本轮代码没有直接实现 frontier CDF runtime，但把 generated run 的 pipeline lineage summary 做成 compact dataset I/O 边界，为后续把 generated-script outputs、frontier state updates、topic learning runs 都纳入同一种 lineage/change-feed vocabulary 打基础。

## 2026-05-23 追加落地：frontier recovery replay tail readiness

承接 checkpoint / version / timestamp 是 replay state update 边界这一点，本轮新增 `FrontierRunner.frontier_checkpoint_recovery_readiness_profile()` 和 `GET /api/frontier/checkpoint-recovery-readiness-profile`。它不是 Delta CDF runtime，也不 materialize change table；它只把当前 `frontier_ready_queue` hot state sample 与 recent `frontier_attempts` replay tail 合成 bounded readiness evidence。

- profile 为 `flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1`，source 为 `frontier_ready_queue_and_frontier_attempts`。
- `checkpoint_recovery_contract.reference_model=flink_checkpoint_plus_delta_change_feed_replay_tail`。
- 输出 `recovery_readiness.status`、recovery blockers、event-time coverage、result-commit coverage、frontier-state/lease link coverage 和 bounded row profiles。
- limitations 包含 `bounded_hot_state_rows_only`、`bounded_recent_attempts_only`、`not_runtime_checkpoint`、`not_checkpoint_writer`、`not_recovery_executor`、`not_point_in_time_correct_replay`、`not_worker_lease`、`not_exactly_once_guarantee`、`not_failure_detector`、`raw_urls_not_returned`、`raw_error_text_not_returned` 和 `raw_worker_identity_not_returned`。

## 后续改进

- 为 `frontier_result_commits` / `frontier_attempts` 增加 compact change-feed export plan。
- 把 `frontier_state_log_compaction_plan()` 和 `frontier_checkpoint_recovery_plan()` 的 docs 统一到 “hot state + CDF + cold export” 三层。
- 追加 `retention_policy` 字段到 operator-facing summaries，明确 raw URL / raw field / raw prompt 不进入 compact lineage。
