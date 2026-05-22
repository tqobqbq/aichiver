# Guardrails AI

## 基本信息

- 类型：LLM output validation / structured generation guardrails
- 主线归属：主线 3
- GitHub：<https://github.com/guardrails-ai/guardrails>
- 文档：<https://www.guardrailsai.com/docs>

## 为什么纳入

WebArchiver 的 Generated Spec v1 已经使用 Pydantic / JSON Schema 约束模型输出，但失败路径原本只暴露第一条校验错误。Guardrails AI 的核心价值不是“再包一层 LLM”，而是把 schema、validator、validation failure repair 和 re-ask loop 做成一等流程。

这正对应 WebArchiver 的目标：AI 可以生成站点画像、动作计划、抽取 schema 和保存策略，但每一步都必须可校验、可修复、可审查。

## 公开资料里的实现框架细节

- Guardrails 围绕受控输出 schema 和 validators 组织 LLM 输出验证。
- 当模型输出不符合规则时，系统可以把失败原因整理成可操作反馈，再触发 re-ask / repair。
- validator 可以组合，既可以做结构校验，也可以做内容质量、格式、安全或业务规则校验。
- 校验结果是运行证据，而不是只在 prompt 里用自然语言提醒模型。

## 与 WebArchiver 的相同点

- 都需要 structured output，不接受任意文本或 raw Python 作为唯一真相。
- 都需要把 validation failure 转成模型和 reviewer 都能理解的修复信息。
- 都需要把 schema 约束、业务约束和 promotion gate 连起来。

## 与 WebArchiver 的关键差异

- Guardrails AI 是通用 LLM output guardrail 框架；WebArchiver 只需要围绕 crawler spec、browser action plan、save policy、extraction schema 做窄域校验。
- WebArchiver 的 trial / benchmark / review 还要连接真实网页执行结果，而不只是 LLM 输出本身。
- WebArchiver 目前不需要引入完整 Guardrails runtime；Pydantic schema + targeted repair feedback 已足够做第一层治理。

## 对本项目的启发

- Generated Spec 校验失败不应只抛第一条 Pydantic error；应返回 path、message、type 和 repair instructions，便于下一次模型调用修复。
- repair instruction 应尽量绑定到字段路径，例如 `save_policy.useful_information`、`action_plan.steps.*.browser_action`、`field_quality_expectations.field`。
- 后续 provider 可以把 validation feedback 纳入 prompt retry，而不是让 operator 手工复制错误。
- generated-script benchmark 的 quality expectations 可以继续作为 validator suite 扩展，而不是散落在 trial 代码中；run summary 中的失败 metric 应输出稳定 `repair_hint`，把 metric 绑定到 evidence target 和可回传模型的修复 instruction。

## 本轮落地

- 新增 `generated_spec_validation_feedback()`，把 Pydantic `ValidationError` 转成稳定 JSON-like feedback。
- feedback 包含 `errors[].path`、`errors[].message`、`errors[].type` 和 `repair_instructions`。
- 这相当于 Generated Spec v1 的最小 validation failure repair primitive，为后续 re-ask loop 做准备。
- generated run 列表摘要和详情响应的 `benchmark_quality_summary.metric_results[*]` 在 metric 失败时会输出 `repair_hint.profile=guardrails-inspired-benchmark-quality-repair-v1`，把 `min_readability_score`、`require_probably_readable`、`max_template_noise_ratio` 等质量失败绑定到对应 evidence target 和修复 instruction；该 hint 只用于 review / retry 反馈，不改变 benchmark scoring。
- generated run 列表摘要和详情响应的 `validation_outcome_summary.profile=great-expectations-guardrails-inspired-generated-validation-outcomes-v1` 会把 validation failures 压缩成 failed metrics、failed schema fields、confidence/provenance failure counts 和 repair targets，并声明 `not_raw_validation_store`、`not_prompt_retry` 和 `not_auto_activation_decision`；它为后续 re-ask / repair loop 保留 compact outcome evidence，但当前不自动触发重试。
- `GET /api/generated-scripts/repair-readiness-scorecard` 返回 `guardrails-instructor-inspired-generated-repair-readiness-profile-v1`，跨最近 generated runs 聚合 needs-repair / passed run counts、`reask_candidate_count`、failed metric / field profiles、runtime failure profiles、repair target profiles、confidence failure count 和 provenance failure count；limitations 包含 `not_raw_validation_store`、`not_prompt_retry`、`not_auto_runtime_repair_execution` 和 `not_auto_script_promotion`，因此它只是 repair readiness profile，不是自动 runtime repair。
- `GET /api/generated-scripts/repair-plan` 返回 `guardrails-instructor-inspired-generated-repair-plan-v1`，把 readiness scorecard 的 failed metric / save policy / runtime failure / field / target profiles 排成 compact repair batches，并输出 `prompt_context_policy`。它借鉴 Guardrails re-ask 的修复反馈方向，但仍只产出 plan，不复制 raw validation payload、raw URLs、raw error text、raw field values、raw prompt/completion，也不执行 prompt retry 或 runtime repair。

## 建议优先借鉴

1. 先保留轻量 Pydantic validator，不急于引入完整外部 runtime。
2. 每个 validation failure 都转成可回传模型的结构化 repair hint。
3. 将 repair feedback 存入 generated run prompt / audit，便于比较模型改进前后。
4. 后续把 trial benchmark failures 也转成同一类 repair hints。

## 参考资料

- <https://github.com/guardrails-ai/guardrails>
- <https://www.guardrailsai.com/docs>
