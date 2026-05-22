# Instructor

## 基本信息

- 类型：LLM structured output / Pydantic validation / retry feedback loop
- 主线归属：主线 3
- GitHub：<https://github.com/instructor-ai/instructor>
- 文档：<https://python.useinstructor.com/>

## 为什么纳入

Instructor 把 LLM 输出绑定到 Pydantic response model，并把 validation error 转成可回传模型的 retry feedback。它对 WebArchiver 的价值不在于替换现有 provider，而是给 Generated Spec / generated crawler repair loop 一个清楚边界：先保留 compact validation evidence，再由显式 retry runtime 消费。

## 公开资料里的实现框架细节

- retry flow 会捕获 validation errors、格式化成 feedback、加入 prompt context，然后让 LLM 重新生成。
- retry failure 会保留 attempt count、failed attempts、exception、raw completion 等调试信息；这提醒 WebArchiver 不应把 raw completion 放进普通列表 profile。
- retry 有 token/time budget 和 persistent error 限制，复杂场景需要 custom / field-level validators 或 progressive validation。

## 与 WebArchiver 的相同点

- 都用 schema / typed model 把 LLM 输出从自由文本收束成可验证结构。
- 都需要把失败原因变成 path / metric / field / target 级别的 repair evidence。
- 都需要区分“可重试候选”和“已经自动重试”。

## 与 WebArchiver 的关键差异

- Instructor 主要治理单次 structured output；WebArchiver 还要把真实网页 trial、benchmark quality gate、字段 provenance 和 saved-information evidence 纳入判断。
- Instructor retry failure 可以包含 raw completion；WebArchiver 的 scorecard 只应返回 compact aggregate，不复制 raw prompt、raw completion、raw validation payload、raw URL 或 raw field value。
- WebArchiver 当前仍不自动触发 retry / reask；operator 或后续 workflow 必须显式消费 readiness profile。

## 对本项目的启发

- generated run 的 validation / runtime failure aggregate 应输出 `reask_candidate_count`，但 limitations 必须说明 `not_prompt_retry` 和 `not_auto_runtime_repair_execution`。
- repair readiness 应从已有 `validation_outcome_summary` 聚合，不新增 raw validation store。
- failed quality metric、failed schema field 和 repair target 应保持 bounded profile 形态，便于后续 prompt repair loop 使用。

## 本轮落地

- 新增 `GET /api/generated-scripts/repair-readiness-scorecard`，返回 `guardrails-instructor-inspired-generated-repair-readiness-profile-v1`。
- 该 endpoint 从最近 generated runs 的 `validation_outcome_summary` 和 `runtime_failure_summary` 聚合 input/profiled/unprofiled run counts、needs-repair / passed run counts、`reask_candidate_count`、failed quality metric profiles、failed schema field profiles、runtime failure profiles、repair target profiles、confidence failure count 和 provenance failure count。
- limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_runtime_repair_execution` 和 `not_auto_script_promotion`。
- 新增 `GET /api/generated-scripts/repair-plan`，返回 `guardrails-instructor-inspired-generated-repair-plan-v1`。
- 该 endpoint 把 failed metric / runtime failure / field / repair target profiles 转成 compact `repair_batches` 和 `prompt_context_policy`，为后续 Instructor-style retry context 排序；但 limitations 继续包含 `not_prompt_retry`、`not_auto_runtime_repair_execution`、`raw_urls_not_returned` 和 `raw_field_values_not_returned`，说明它不是自动 retry runner 或 runtime repair runner。

## 参考资料

- <https://python.useinstructor.com/learning/validation/retry_mechanisms/>
- <https://github.com/instructor-ai/instructor>
