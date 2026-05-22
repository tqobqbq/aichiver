# OpenTelemetry / Prometheus

调研日期：2026-05-21

## 关注点

- OpenTelemetry semantic conventions 强调清晰、命名空间化、可复用的 attribute / metric / event 名称，并已有 `error.type` 这类跨信号错误类型字段。
- Prometheus metric / label guidance 明确每组 label values 都会形成独立 time series，并要求避免 user id、email 或其他无界集合这类高基数 label；instrumentation guidance 也建议大多数 metric 不带 label，超过高基数阈值时应减少维度或转到通用处理系统。
- 对 WebArchiver 来说，十亿级 URL / 千亿级 attempt 下的 `/health` 不能把 raw URL、worker id、advisory lock key、stack trace 或完整 error text 直接变成监控维度。

## 可借鉴边界

- 运营 profile 应把“可告警”的字段压缩成固定枚举、计数和 bounded map，而把 raw 诊断材料留给人工 drill-down。
- 错误维度优先记录低基数 error type，而不是 raw error text。
- lock / worker / URL 相关字段要暴露为 skip/acquired/status counts，而不是 key、worker identity 或 URL list。
- `/health` 可以继续保留详细 `background_maintenance` snapshot 给人工排障，但 monitoring / alerting 应优先消费 compact profile。

## WebArchiver 当前落地

`GET /health` 新增 `operations_profile.profile=opentelemetry-prometheus-inspired-api-health-operations-profile-v1`，来源为 `api.app.health`。它聚合后台维护任务的 `task_status_counts`、`current_error_task_count`、`error_type_counts`、`advisory_lock_enabled_task_count`、`advisory_lock_skipped_total` 和 `advisory_lock_last_acquired_counts`，并保留顶层 `service_status` 与 `background_maintenance_enabled`。

该 profile 的 `limitations` 固定包含：

- `compact_health_profile_only`
- `low_cardinality_fields_only`
- `not_raw_error_text`
- `not_raw_advisory_lock_keys`
- `not_worker_identity`
- `not_raw_urls`

这不是 Prometheus scrape endpoint，也不是 OpenTelemetry exporter；它是一个低基数 health contract，后续如果导出 metrics，应从该 contract 映射到 Prometheus/OpenTelemetry，而不是从 raw runtime snapshot 派生高基数 labels。

## 参考资料

- OpenTelemetry semantic conventions naming: https://opentelemetry.io/docs/specs/semconv/general/naming/
- Prometheus metric and label naming: https://prometheus.io/docs/practices/naming/
- Prometheus instrumentation practices: https://prometheus.io/docs/practices/instrumentation/
