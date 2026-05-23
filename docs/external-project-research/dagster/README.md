# Dagster

## 基本信息

- 类型：data orchestration / asset catalog / automation
- 主线归属：主线 3
- 项目页：<https://dagster.io/>
- 文档：<https://docs.dagster.io/>

## 为什么纳入

Dagster 把数据资产、asset checks、schedules 和 sensors 放在一个可观察的 orchestration 控制面里。WebArchiver 的 generated crawler 目前已经有生成 run、benchmark、validation outcome、repair plan 和 promotion readiness，但还缺一个把 `crawler_scripts` 注册状态与最近 run 质量证据合并的 deployment profile：operator 需要一眼看出哪些 generated crawler 已 active、哪些 trial script 已 ready for review、哪些需要 repair、哪些 disabled。

## 公开资料里的实现框架细节

- Dagster 以 software-defined assets 表达数据应用中的关键实体，并在 UI / catalog 中展示 lineage 与 health。
- asset checks 用于验证资产质量；官方文档强调每个 check 应聚焦单一属性，便于复用和长期跟踪。
- schedules 以 cron / interval 驱动 job 或 asset selection，提供定时 job automation。
- sensors 定期检查内部或外部事件并决定 launch run 或 skip reason；sensor 可以 emit RunRequest with run keys to prevent duplicate runs。
- sensor run key 和 cursor 用于避免重复 run；cursors manage progress for high-volume events。

## 与 WebArchiver 的相同点

- 都需要把生成产物的“可运行状态”和质量检查结果分开记录。
- 都需要 operator 能看到部署/运行 readiness，而不是只看底层 JSON 证据。
- 都需要把定时运行和事件触发作为独立 automation primitive，不能混进 validation summary 里。

## 与 WebArchiver 的关键差异

- Dagster 是通用编排平台；WebArchiver 这里只需要 generated crawler 的紧凑部署控制面。
- WebArchiver 不引入 Dagster asset graph、scheduler daemon、sensor cursor store 或 run launcher。
- 当前 profile 只读，不自动晋升脚本、不执行定时抓取、不触发 crawler run。
- automation plan 只能从 deployment profile 派生建议，不读取 raw crawler script source 或 raw validation payloads。

## 对本项目的启发

- `GET /api/generated-scripts/deployment-profile` 应把 `crawler_scripts` registry state 与最近 `generated_script_runs` 的 promotion readiness 合并为 `dagster-inspired-generated-crawler-deployment-profile-v1` compact deployment profile。
- profile 应只返回 script id、registry status、active flag、latest run id、promotion/deployment status、accepted run count、failed expectation count、saved-information hit rate、low-noise readable rate 和 blockers。
- limitations 应明确 `not_dagster_asset_graph`、`not_schedule_runtime`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned` 和 `raw_script_source_not_returned`。
- `GET /api/generated-scripts/automation-plan?limit=20` 应从 `GET /api/generated-scripts/deployment-profile` 的 bounded deployment view 派生 `generated_crawler_automation_plan.profile=dagster-inspired-generated-crawler-automation-plan-v1`。
- automation plan 应输出 `schedule_candidates`、`sensor_candidates`、`repair_candidates`、`run_key_policy`、`cursor_plan`、`automation_status_counts` 和 bounded input metadata `deployment_profile`。
- default `limit=20`，route 应使用 `limit + 1` probe，并为候选列表暴露 `candidate_limit`、`candidate_count`、`candidate_total_count` 和 `candidate_truncated`。
- `schedule_candidates` 只来自 active scripts，`sensor_candidates` 只来自 `ready_for_review` trial scripts，`repair_candidates` 只来自 `needs_repair` scripts；Disabled/insufficient scripts are skipped except via counts/statuses。
- automation plan limitations 应明确 `compact_automation_plan_only`、`derived_from_deployment_profile`、`not_schedule_runtime`、`not_sensor_daemon`、`not_persistent_cursor_store`、`not_run_launcher`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- `GET /api/generated-scripts/recurring-schedule-readiness-profile?limit=20` 应把 automation plan 的 `schedule_candidates` 与 `generated_crawler_automation_requests` run-key ledger 合并为 `dagster-kubernetes-cronjob-inspired-generated-recurring-schedule-readiness-profile-v1`。
- readiness profile 应输出 `schedule_readiness.status`、ready / queued / blocked counts、`readiness_status_counts`、`request_status_counts`、bounded `schedule_profiles` 和 `activation_gate.profile=dagster-kubernetes-cronjob-inspired-generated-schedule-activation-gate-v1`；已有同 run key request 时标记 `already_queued` 和 `schedule_request_already_recorded`。
- readiness profile limitations 应明确 `read_only_schedule_readiness_profile`、`derived_from_automation_plan`、`bounded_schedule_profiles`、`not_schedule_daemon`、`not_workflow_runtime`、`not_automation_request_creation`、`not_crawler_execution`、`not_persistent_cursor_store`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 后续真正定期爬取某站点主题信息时，应单独实现 schedule / sensor / cursor / run-key primitive，而不是把它混进 deployment readiness 或 automation plan endpoint。
- `GET /api/generated-scripts/recurring-schedule-capacity-plan` 已继续接入 Kubernetes CronJob-style `cronjob_control_plane`，把 `concurrency_policy`、deadline、history limits 和 time zone 作为 recurring schedule evidence，而不是隐藏在 Dagster-style automation plan 后面。

## 建议优先借鉴

1. asset catalog + check result 的 operator review shape。
2. schedules / sensors 与资产质量检查分离。
3. sensor run key / cursor 对高事件量去重和进度管理的边界。

## 参考资料

- <https://docs.dagster.io/dagster-basics-tutorial/asset-checks>
- <https://docs.dagster.io/guides/test/asset-checks>
- <https://docs.dagster.io/guides/automate/schedules>
- <https://docs.dagster.io/guides/automate/sensors>
