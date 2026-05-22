# AutoScraper

调研日期：2026-05-21

官方资料：

- https://github.com/alirezamika/autoscraper

## 与 WebArchiver 的关系

AutoScraper 的 README 描述了一个轻量 wrapper-induction 模型：输入 URL 或 HTML，加上一组想要抽取的样例值，系统学习 scraping rules，并在新 URL 上返回相似元素或 exact element。它还支持保存和加载 learned model。

这给 WebArchiver 的第三条主线提供一个朴素但重要的参照：AI 生成站点爬虫不应只输出 Python；也可以输出“样例值 -> 规则 -> 可复用抽取对象”的中间层。

## 可直接借鉴的设计

- benchmark dataset 不只保存 expected field value，也可以保存用于诱导 selector/rule 的 wanted examples。
- generated spec 中的 field evidence selector 应记录它来自样例诱导、LLM 推断、人工审查还是 runtime relocation。
- learned extraction object 需要版本号、样例覆盖、字段名、selector hash、trial pass rate。
- 保存 learned object 时不保存 raw page text，只保存 selector/rule/fingerprint 和 digest。

## 本项目当前差距

WebArchiver 已有 Generated Spec v1、field quality expectations、benchmark quality、repair feedback 和 selector relocation summary。本轮新增的 `selector_relocation_summary` 是后续 wrapper-induction runtime 的观测面，但还不是真正的 learned selector model。后续又把 benchmark dataset 的 `metadata.wanted_examples` / `metadata.negative_examples` / `metadata.field_examples` 接入 scoring 与 evaluation repair feedback，但当前仍只生成 compact digest/profile，不保存 raw page text，也不训练 AutoScraper-style learned rule。

## 后续改进

- 将 selector relocation evidence 聚合为 candidate selector model，并经过 benchmark/trial 后再 promotion。
- 对样例诱导规则增加 stale / drift 指标，避免站点改版后静默抽错。

## 2026-05-21 追加落地：selector artifact contract

Generated Spec v1 现在支持 `extraction_spec.selector_artifacts`，为后续 wanted examples -> learned rule 提供稳定落点。当前 artifact 还不是 AutoScraper-style learned model，但已经能记录字段、主 selector、fallback selectors、selector fingerprint、confidence threshold 和 relocation strategy，避免样例诱导或 LLM 推断结果只藏在 Python 字符串里。

## 2026-05-21 追加落地：benchmark wanted examples repair feedback

Benchmark dataset case 的 `metadata` 现在可携带 `wanted_examples`、`negative_examples` 和 `field_examples`。`score_evaluation_against_benchmark_cases()` 会把这些样例转成 `benchmark_expectation.example_expectations.profile=autoscraper-inspired-benchmark-example-expectations-v1`，只保留字段名、样例 digest prefix 和 source，不复制 raw example value；`build_evaluation_repair_feedback()` 会在失败 benchmark trial 中聚合这些 compact profiles，输出 `example_repair_directives.profile=autoscraper-inspired-generated-example-repair-v1`，供下一轮 `generate_spec(..., previous_evaluation_failures=[...])` 修正 selector artifact / save policy。

这一步借鉴 AutoScraper 的 wanted-list 思路，但仍不是 learned selector model：repair payload 只包含 bounded fingerprints/counts/fields，limitations 明确 `not_raw_example_values`、`not_raw_urls` 和 `not_selector_model`。
