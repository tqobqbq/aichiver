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

## 后续改进

- 为 `frontier_result_commits` / `frontier_attempts` 增加 compact change-feed export plan。
- 把 `frontier_state_log_compaction_plan()` 和 `frontier_checkpoint_recovery_plan()` 的 docs 统一到 “hot state + CDF + cold export” 三层。
- 追加 `retention_policy` 字段到 operator-facing summaries，明确 raw URL / raw field / raw prompt 不进入 compact lineage。
