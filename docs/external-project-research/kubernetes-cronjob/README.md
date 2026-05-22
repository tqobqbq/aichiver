# Kubernetes CronJob

## 基本信息

- 类型：Kubernetes batch scheduling controller
- 主线归属：主线 3
- 官方文档：<https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/>

## 为什么纳入

WebArchiver 的 generated crawler 已经有 deployment profile、automation plan 和 automation request ledger，但站点/主题定期爬取还需要一个清楚的 schedule control-plane contract。Kubernetes CronJob 的价值不在于让本项目直接依赖 Kubernetes，而在于它把定时触发、重叠运行、错过调度、时区和历史保留拆成稳定字段，适合作为 WebArchiver 后续 schedule daemon 之前的容量和边界参照。

## 公开资料里的实现框架细节

- CronJob 用 cron schedule 周期性创建 Job；Job template 是新 Job 的模板，已启动的 Job 不会因为 CronJob template 修改而自动变更。
- `.spec.concurrencyPolicy` 只在同一个 CronJob 创建的 Jobs 之间生效，常见策略是 `Allow`、`Forbid` 和 `Replace`。
- `.spec.startingDeadlineSeconds` 给错过调度时间的 Job 设置启动截止时间；超过截止时间的运行会被跳过并按失败处理。
- `.spec.successfulJobsHistoryLimit` 和 `.spec.failedJobsHistoryLimit` 控制成功/失败 Job 历史保留数量。
- `.spec.timeZone` 用显式时区解释 schedule；在 schedule 字符串中使用 `TZ` 或 `CRON_TZ` 不是官方支持路径。
- CronJob job creation 不是 exactly-once，文档提醒任务本身应具备幂等性。

## 对本项目的启发

- `GET /api/generated-scripts/recurring-schedule-capacity-plan` 应暴露 `cronjob_control_plane.profile=kubernetes-cronjob-inspired-generated-schedule-control-plane-v1`。
- generated crawler recurring schedule 的 control plane 应记录 `concurrency_policy`、`starting_deadline_seconds`、`successful_history_limit`、`failed_history_limit` 和 `time_zone`，避免把这些关键行为藏在未来 daemon 实现里。
- `Forbid` 是当前默认建议：同一 site/topic 前一次运行未完成时跳过本次 due tick，减少模板站点上重复保存和 worker 压力；是否改成 `Allow` 或 `Replace` 应由 operator 显式选择。
- schedule history retention 应进入容量估算，避免十万站点、多主题、长期运行后把 Job history 误当成免费 metadata。
- `due_at_bucket` / run key / automation request id 应形成幂等边界；CronJob 风格 schedule 只能触发 intent，真正执行仍需要 generated crawler automation request claim / heartbeat / completion protocol。

## 已落实到 WebArchiver

- `GeneratedScriptRunService.recurring_schedule_capacity_plan()` 现在接受 `concurrency_policy`、`starting_deadline_seconds`、`successful_history_limit`、`failed_history_limit` 和 `time_zone` 参数。
- `GET /api/generated-scripts/recurring-schedule-capacity-plan` 会把这些字段透传到 plan，并在 `cronjob_control_plane` 中输出 overlap policy、missed-run policy、retained history rows/bytes 和 `scheduled_timestamp_field=due_at_bucket`。
- limitations 新增 `cronjob_control_plane_only`，明确当前仍不是 schedule daemon、workflow runtime、run launcher 或 crawler executor。

## 建议优先借鉴

1. 先把 schedule control-plane 参数作为计划和审计证据固定，再实现 daemon。
2. 对定期站点/主题爬虫默认采用非重叠运行，避免同一 site/topic 重复执行扩大存储和 worker 压力。
3. 用 starting deadline 和 history limits 控制错过调度后的补跑窗口与 metadata 保留量。

## 参考资料

- <https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/>
