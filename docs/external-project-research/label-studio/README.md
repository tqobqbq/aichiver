# Label Studio

调研日期：2026-05-21

官方资料：

- https://labelstud.io/guide/predictions.html
- https://labelstud.io/guide/tasks.html
- https://labelstud.io/guide/ml.html

## 与 WebArchiver 的关系

Label Studio 是通用标注平台。其 pre-annotation 文档要求任务使用 Basic Label Studio JSON format：`data` 对象引用被标注对象，`predictions` 数组携带模型预标注；prediction 包含 `model_version`、`score` 和 `result`，result 的 `from_name` / `to_name` / `type` / `value` 必须匹配 labeling config。任务导入文档也提醒大项目需要控制任务规模，避免把导入当成无界批处理。

这对 WebArchiver 的第二条主线很关键：topic frontier / topic scorer 的运行中学习不能只靠后台自动更新。系统需要把“模型建议标注什么、为什么建议、哪个 scorer version 给出建议、人工是否接受”变成可导出的 review task，再把审查结果追加为 learning event。

## 可直接借鉴的设计

- `data`：WebArchiver 的 review task 只放 URL、URL id、review reason，不放 raw HTML 或 page text。
- `predictions`：把当前 scorer 的 suggested label 作为 preannotation，记录 `model_version` 和 score。
- `meta`：放 compact score evidence，包括 topic score、uncertainty、priority、score breakdown。
- import/export 分离：先导出 task，再通过显式 import endpoint 接收人工 annotation；不直接调用 Label Studio API，也不把外部平台当成 WebArchiver 的事实源。
- bounded task export：大规模 frontier 下每次只导出有限 review window，避免把 review queue 当作完整 URL catalog。

## 本轮落地

`TopicReviewService.export_label_studio_tasks()` 和 `GET /api/topic-review/label-studio/tasks` 返回：

- profile: `label-studio-inspired-topic-review-task-export-v1`
- `label_config`：固定 choice task，choices 为 `strong` / `weak` / `irrelevant`
- `tasks[*].data`：`url_id`、`url`、`review_reason`
- `tasks[*].predictions`：scorer version、score、choice result
- `tasks[*].meta`：compact score evidence

limitations 明确当前不是 Label Studio API sync；annotation import 需要 operator 提交完整 task/annotation payload，不做远程 API pull，也不包含 raw HTML 或 raw page text。

## 2026-05-21 追加落地：annotation import

`TopicReviewService.import_label_studio_annotation()` 和 `POST /api/topic-review/label-studio/annotations/import` 形成 export 的回流路径：

- 从 task `data.url_id` 或 `topic-review-url-<id>` 解析 URL id。
- 从 annotation `result` 解析 `topic_label` choice，映射到 `strong` / `weak` / `irrelevant`。
- 从 `completed_by.email` / `username` / `id` 解析 reviewer identity。
- 从 prediction 提取 `model_version`、`score` 和模型建议 label，计算 `agreed` / `disagreed` / `no_prediction`。
- 复用 `record_page_label()`，所以会追加 `topic_page_labels`，更新 `topic_frontier_states`，并写入 append-only `frontier_learning_events`。
- evidence 只保留 task id、annotation id、review reason、model version/score/label 和 agreement status，不复制 raw URL、raw HTML 或 page text。

## 2026-05-21 追加落地：review QA summary

`TopicReviewService.review_qa_summary()` 和 `GET /api/topic-review/review-qa-summary` 提供 bounded operator QA 窗口：

- `pending_review`：返回待审数量、截断标记、最大待审年龄，以及按 URL id / score / review reason 表示的 high-impact pending 样本。
- `recent_labels`：统计最近 label window 的 label counts 和 reviewer count。
- `annotation_agreement`：统计 `agreed` / `disagreed` / `no_prediction`，并计算模型建议 label 的 acceptance rate。
- 仍不返回 raw URL、raw HTML 或 page text；这是近期窗口 QA，不是完整 label audit。

## 2026-05-21 追加落地：scorer drift summary

`TopicReviewService.scorer_drift_summary()` 和 `GET /api/topic-review/scorer-drift-summary` 提供按 preannotation `model_version` 分组的近期漂移观察：

- 读取 recent `topic_page_labels.evidence_json` 中来自 annotation import 的 `model_version`、`model_label`、`model_score` 和 `agreement_status`。
- 按 scorer/model version 汇总 label count、suggested label count、agreement counts、accepted count、acceptance rate、average model score、human label counts 和 model label counts。
- 输出不包含 raw URL、raw HTML 或 page text，也不会自动 promotion 或创建 learning run；它只帮助 operator 判断某个 scorer version 的近期人工接受率是否下降。

## 2026-05-23 追加落地：generated learning export readiness

Label Studio 的 bounded task export 边界也适用于 generated crawler 学习样本：先把 run-level compact evidence 变成可审查 row profile，再由后续显式 export/snapshot job 消费，而不是直接把 raw validation、正文、字段值、prompt 或 completion 推给学习系统。

本轮新增 `GeneratedScriptRunService.learning_export_readiness_profile()` 和 `GET /api/generated-scripts/learning-export-readiness-profile`：

- profile 为 `label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1`。
- source 为 `generated_script_runs.compact_learning_summaries`。
- 输出 `export_ready_run_count`、`export_readiness_counts`、`learning_priority_counts`、`learning_signal_counts`、`evidence_coverage` 和 bounded `export_row_profiles`。
- `export_partition_contract.evidence_schema_version=generated-learning-export-row-v1`。
- 每个 row profile 只保留 script/run id、acceptance status、readiness status、learning priority/signals、recommended focus、quality counters、saved-information rates 和 label requirement flags。
- limitations 明确 `bounded_export_row_profiles`、`not_runtime_export_job`、`not_snapshot_writer`、`not_training_job`、`not_model_registry`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。

## 后续改进

- 对不确定样本优先排序，支持 active learning review budget。
