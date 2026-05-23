# MLflow Model Registry

## 基本信息

- 类型：model registry / model lifecycle metadata
- 主线归属：主线 2
- 项目页：<https://mlflow.org/>
- 文档：<https://www.mlflow.org/docs/latest/ml/model-registry/workflow/>

## 为什么纳入

MLflow Model Registry 把 registered model、model version、aliases、tags 和 deployment workflow 放在一个可审查的模型生命周期控制面里。WebArchiver 的 topic scorer 已经有 `topic_scorer_versions`、evaluation report、activation decision 和人工 activation endpoint，但 operator 仍需要一个更紧凑的 registry-style 视图，快速看清哪个 scorer 是 active，哪些版本是 candidate / rejected，以及它们是否满足部署前检查。

## 公开资料里的实现框架细节

- registered model 是带唯一名称的模型容器，包含多个 model version、aliases、tags 和 metadata。
- model version 表示同一 registered model 下的一个具体版本，可携带 tags，用于记录 validation / deployment 状态。
- aliases 是可变的命名引用，可指向特定 model version，用于表示类似 champion / production 的当前部署目标。
- registry workflow 支持用 UI 和 API 注册模型、查找版本、设置 aliases/tags，并按环境组织 deployment。

## 与 WebArchiver 的相同点

- 都需要把 scorer/model 的当前 active 版本和候选版本变成清晰的运维状态。
- 都需要用 compact metadata 表达 validation evidence、人工 review 和 promotion readiness。
- 都需要避免 operator 为了判断部署状态而解析完整训练报告。

## 与 WebArchiver 的关键差异

- MLflow 是通用模型 artifact / registry 平台；WebArchiver 当前只需要 topic scorer metadata control plane。
- WebArchiver 不保存 MLflow model artifact、signature、source run 或 serving endpoint。
- WebArchiver 的 scorer activation 仍是人工或受控 service 行为，deployment profile 只是只读摘要。

## 对本项目的启发

- `TopicLearningService.scorer_deployment_profile()` 应把 `topic_scorer_versions` 汇总成 registry-style `scorer_deployment_profile`。
- profile 应直接返回 active scorer version、status counts、deployment status counts 和 bounded per-version deployment summaries。
- per-version summary 应只暴露 scorer version id、version、status、deployment status、base version、example count、feature-log coverage、activation reason、validation holdout status 和 activation time。
- limitations 应明确 `not_model_artifact_registry`、`not_online_ab_test`、`not_automatic_scorer_activation`、`raw_training_examples_not_returned` 和 `raw_urls_not_returned`。

## 建议优先借鉴

1. registered model / model version 的分层状态视图。
2. aliases / tags 风格的 active version 和 validation status 摘要。
3. deployment workflow 的人工 review 边界。

## 2026-05-23 追加落地：generated learning export readiness

MLflow registry 的启发不只适用于 topic scorer active/candidate 摘要，也适用于 generated crawler 的离线学习 evidence：在真正导出、训练或注册模型前，先提供 registry-style readiness metadata，让 operator 看清 recent runs 是否具备 validation、saved-information、learning signal 和 review label requirements。

本轮新增 `GeneratedScriptRunService.learning_export_readiness_profile()` 和 `GET /api/generated-scripts/learning-export-readiness-profile`：

- profile 为 `label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1`。
- 输出 `export_readiness_counts`、`export_ready_run_count`、`learning_priority_counts`、`learning_signal_counts`、`evidence_coverage` 和 bounded `export_row_profiles`。
- `export_partition_contract.evidence_schema_version=generated-learning-export-row-v1`，partition key 为 `script_id_hash_plus_run_id_bucket`。
- limitations 保持 registry 边界：`bounded_export_row_profiles`、`not_training_job`、`not_model_registry`、`not_runtime_export_job`、`not_snapshot_writer`、`not_auto_script_promotion`，且不返回 raw URL、raw text、raw field value、script source、prompt 或 completion；对应限制包含 `raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。

## 参考资料

- <https://www.mlflow.org/docs/latest/ml/model-registry/workflow/>
- <https://mlflow.org/docs/3.0.1/model-registry/>
