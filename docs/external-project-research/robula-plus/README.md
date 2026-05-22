# Robula+

调研日期：2026-05-21

官方 / 高质量资料：

- https://portal.fis.tum.de/en/publications/robula-an-algorithm-for-generating-robust-xpath-locators-for-web-/
- https://sepl.dibris.unige.it/ROBULA.php
- https://sepl.dibris.unige.it/publications/2016-leotta-JSEP.pdf

## 与 WebArchiver 的关系

Robula+ 来自 web testing 领域，目标是自动生成更不容易在页面演进后失效的 XPath locator。它的核心提醒是：长期运行的自动化脚本维护成本经常不是业务逻辑本身，而是 DOM locator 随前端改版失效。

这与 WebArchiver 的第三条主线直接对应：AI 生成的站点特化爬虫如果只把 selector 当作 Python 字符串写死，运行几周后很容易因为 class、层级或容器变化而丢字段。Robula+ 的启发不是要求本项目改用 XPath，而是要求 selector 成为可审查、可评分、可修复的 artifact。

## 可直接借鉴的设计

- selector artifact 应记录字段名、selector family、稳定属性线索、fallback selector、fingerprint 和 confidence threshold，而不是只保存一个 CSS/XPath 字符串。
- repair plan 应把 locator/selector drift 与 schema failure、runtime failure、save-policy failure 分开，否则 AI 修复容易泛化重写整个脚本。
- 生成修复 prompt 时应使用 compact field-level drift profile：字段、relocation run count、候选数量、相似度 bucket 和 decision counts；不要复制 raw DOM、raw selector 或 raw URL。
- Robust locator 是降低维护成本的前置设计；self-healing runtime 只是后续能力，不能替代可审查 artifact 和人工 review gate。

## 本项目当前落地

WebArchiver 已有 `selector_artifact_summary`、`selector_relocation_summary` 和 `GET /api/generated-scripts/selector-drift-scorecard`。本轮进一步让 `GET /api/generated-scripts/repair-plan` 读取 selector drift scorecard：当 relocation decision 出现 `needs_review` 或 `rejected` 时，输出 `batch_type=selector_drift`、`instruction_kind=repair_selector_artifact` 的 compact repair batch。

该 batch 只包含字段名、run count 和优先级，不返回 raw selector、raw DOM、raw URL 或 raw field value；它用于后续 Generated Spec / prompt repair 的方向，不自动采用 relocated selector，也不自动晋升脚本。

## 2026-05-21 追加落地：Generated Spec selector drift repair feedback

`build_evaluation_repair_feedback()` 现在也会把 trial-level selector relocation evidence 送入 Generated Spec repair loop：只有 `needs_review` / `rejected` decision 会产生 `selector_drift_failed_trial_count` 和 `selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1`，`accepted` relocation 只保留为观察信号。

该 feedback 只包含字段名、decision counts、similarity buckets、candidate count total 和 field profiles，供下一轮 `generate_spec(..., previous_evaluation_failures=[...])` 修复 selector artifacts。它不复制 raw selector、raw DOM、raw URL 或 raw field value，也不是 Robula+ runtime locator generator、selector relocation runtime、auto-promotion 或自动采用 relocated selector。

## 2026-05-22 追加落地：selector robustness scorecard

`GET /api/generated-scripts/selector-robustness-scorecard` 现在会在 selector drift 出现前，对 Generated Spec selector artifacts 做 Robula+ inspired compact lint。它读取 raw generation artifact，但响应只返回 count / risk label / field profile，不返回 raw selector、raw DOM、raw URL 或 raw field value。

profile 为 `robula-scrapling-inspired-generated-selector-robustness-profile-v1`，检查 missing primary selector、missing fingerprint、missing fallback selector、missing DOM region、missing/low confidence threshold、absolute XPath、positional selector 和疑似 dynamic token selector。该 scorecard 是 heuristic lint / review surface，不生成 Robula+ XPath，不执行 Scrapling automatch，不自动采用 selector 或晋升脚本。

## 后续改进

- 在 Generated Spec selector artifact 中增加 locator robustness features，例如 attribute stability class、selector specificity score 和 dynamic-token hint。
- 在 trial evaluation 中把 `selector_missing`、`low_similarity_relocation` 和 `ambiguous_relocation_candidates` 明确映射为 selector-drift repair directives。
- 后续可把 robustness scorecard 的 risk label 接入 Generated Spec prompt / promotion gate，让模型在生成阶段减少 fragile selector，而不是只在失败后修复。
