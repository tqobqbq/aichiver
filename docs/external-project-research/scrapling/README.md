# Scrapling

调研日期：2026-05-21

官方资料：

- https://scrapling.readthedocs.io/en/latest/parsing/adaptive.html
- https://github.com/D4Vinci/Scrapling

## 与 WebArchiver 的关系

Scrapling 的 adaptive scraping / automatch 思路是：第一次选中元素时保存元素属性；后续 selector 失效时，按相似度在页面中重新定位最接近的元素。这不是 AI 生成新脚本，而是把 selector 漂移修复做成可解释的匹配问题。

这对 WebArchiver 第三条主线很关键。AI 生成站点特化脚本后，真实长期运行中最常见的失败不是“模型完全不会写脚本”，而是：

- CSS/XPath selector 因站点改版失效。
- 列表页和详情页 DOM 轻微变化导致字段缺失。
- AI 只能看到失败结果，缺少 selector 指纹、候选元素和相似度证据。
- 修复过程如果直接重写脚本，会丢失为什么修复、修复前后命中什么元素的审计线索。

## 可直接借鉴的设计

- selector artifact 不应只是字符串；应包含 selector、字段名、DOM region、文本/属性指纹、邻近 heading、标签名、class/id token、可见性和相似度阈值。
- runtime 发现 selector miss 时，可以先生成 `selector_relocation_evidence`，再决定是否自动采用 fallback 或进入 repair review。
- benchmark failure 应区分 `selector_missing`、`relocated_low_confidence`、`schema_validation_failed` 和 `save_policy_noise`。
- generated run summary 应只返回 relocation counts / confidence buckets / failed field names，避免复制 raw page text。

## 本项目当前差距

WebArchiver 已有 browser trace、field quality、validation outcome、repair readiness 和 generated repair plan；但 selector drift 仍主要表现为 trial failure 或 schema field missing。缺少一等的 selector artifact / relocation evidence。

## 后续改进

- 在 trial result 中记录 bounded relocation evidence：field、original selector hash、candidate count、best similarity、decision。
- 把 selector drift repair directive 接入 `repair_attempt_summary`，让 AI 修复时优先调整 selector / evidence selector，而不是泛化重写整段脚本。

## 2026-05-21 追加落地：Generated Spec selector artifacts

Generated Spec v1 已在 `extraction_spec.selector_artifacts` 中增加一等 selector artifact：

- 字段：field、primary selector、fallback selectors、DOM region、selector fingerprint、confidence threshold、relocation strategy。
- validator 要求 field 指向 `extraction_spec.fields` 中已声明字段。
- compile step 会把 artifact 原样放入 `template_hints.generated_spec_selector_artifacts`。
- review summary 只返回 artifact count、字段列表、relocation strategies 和平均 confidence threshold，不返回 raw DOM 或页面文本。

后续 generated-run summary 也会读取 `template_hints.generated_spec_selector_artifacts`，输出 compact `selector_artifact_summary`：artifact count、字段数、DOM region、relocation strategy、fallback selector count、fingerprint count 和平均 confidence threshold。该 summary 不返回 raw selector 字符串，避免列表页把具体 DOM 规则或页面文本扩散出去。

## 2026-05-21 追加落地：generated selector drift scorecard

`GET /api/generated-scripts/selector-drift-scorecard` 会把最近 generated runs 的 `selector_artifact_summary` 和 `selector_relocation_summary` 汇总成 `scrapling-inspired-generated-selector-drift-scorecard-v1`。

该 scorecard 用于观察生成爬虫是否有足够 selector artifact 覆盖、哪些字段近期出现 relocation evidence、selector miss 后候选元素数量和相似度分布是否恶化。它返回 artifact / fingerprint / fallback selector 计数、relocation trial / evidence / candidate 计数、accepted / needs_review / rejected decision counts、相似度 bucket，以及 bounded field profiles。

这是 compact observability surface，不是 Scrapling runtime relocation engine：field profile 的 relocation evidence 来自 summary-level 聚合，不返回 raw selector、raw DOM、raw URL 或 raw field value，也不会自动采用 fallback selector 或晋升脚本。

## 2026-05-21 追加落地：Generated Spec selector drift repair feedback

`build_evaluation_repair_feedback()` 现在会读取 trial result 顶层或 `result.selector_relocation_evidence` 中的 selector relocation evidence。当 relocation decision 是 `needs_review` 或 `rejected` 时，workflow 会输出 `selector_drift_failed_trial_count` 和 `selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1`，并把该 compact feedback 传给下一轮 `generate_spec(..., previous_evaluation_failures=[...])`。

该 directive 只保留 field、decision counts、similarity buckets、candidate count total 和 field profiles；`accepted` relocation 仍是 observation-only，不触发 repair。反馈不返回 raw selector、raw DOM、raw URL、raw text 或 raw field value，也不是 runtime relocation engine、selector auto-promotion 或自动采用 fallback selector。

## 2026-05-22 追加落地：selector robustness scorecard

`GET /api/generated-scripts/selector-robustness-scorecard` 会在 selector drift 前检查 Generated Spec selector artifacts 是否具备 Scrapling automatch 所需的 compact evidence：primary selector、fallback selector、selector fingerprint、DOM region 和 confidence threshold。

响应 `robula-scrapling-inspired-generated-selector-robustness-profile-v1`，聚合 selector artifact count、robust artifact rate、risk counts 和 bounded field profiles。risk label 包含 missing fingerprint / fallback / DOM region / confidence threshold、low confidence threshold、absolute XPath、positional selector 和 dynamic-token-heavy selector。该 endpoint 不返回 raw selector、raw DOM、raw URL 或 raw field value，也不执行 runtime relocation、自愈或自动 promotion。
