# Great Expectations

## 基本信息

- 类型：开源 data quality / validation framework
- 主线归属：主线 3
- GitHub：<https://github.com/great-expectations/great_expectations>
- 官方文档：<https://docs.greatexpectations.io/docs/>
- GitHub stars：11.5k（截至 2026-05-17）

## 为什么纳入

- WebArchiver 的 AI generated crawler 不能只看 trial 是否成功；还要判断抽取结果是否达到可复用的数据质量下限。
- Great Expectations 把数据质量要求表达成可复用、可审计的 Expectations，并用 Checkpoints 执行验证，这正好对应 generated-script benchmark acceptance gate。
- 它不是 crawler，但它提供了把“质量判断”从人工直觉提升为声明式 metadata 的成熟边界。

## 公开资料里的实现框架细节

- 官方术语把 Expectation 定义为可验证的数据断言；Expectation Suite 是一组 Expectations。
- Validation Definition 连接 Expectation Suite 和被验证的数据，Validation Result 记录验证结果。
- Checkpoint 会组合 Validation Definitions，带共享参数运行它们，并可触发自动 Actions。
- Data Docs 会从 Expectations 和 Validation Results 生成静态文档，让质量规则和结果可审计。
- GitHub README 强调 GX Core 以 Expectations 作为数据质量测试的核心，并支持自动生成每组 validation results 的文档。

## 与 WebArchiver 的相同点

- 都需要把质量规则从临时人工判断变成可复用、可审计的声明式对象。
- 都需要把验证结果和最终 acceptance decision 放在同一条 evidence 链上。
- 都需要让失败原因可以解释，例如哪个字段或哪条 URL 没达到质量门槛。

## 与 WebArchiver 的关键差异

- Great Expectations 面向表格 / 数据资产验证，不提供 crawling、capture、artifact storage、trial worker 或 AI 生成脚本。
- GX 的 Expectation Suite / Checkpoint 是完整数据质量框架；WebArchiver 当前只需要一个轻量 benchmark scoring primitive，避免把 generated workflow 变成通用数据质量平台。
- GX 验证通常面向批量数据；WebArchiver 这里先按逐 URL trial result 评分。

## 对本项目的启发

- benchmark URL metadata 应支持 `quality_expectations`，让 acceptance 不只依赖 trial success、capture kind、精确字段值或 site structure。
- 第一条可落地的质量规则是 `min_non_empty_structured_fields`：统计 `fields` / `structured_fields` 中非空值数量，低于阈值时该 benchmark case 失败。
- 可读正文质量也适合进入同一套轻量 expectation：`require_probably_readable`、`min_readability_score`、`max_template_noise_ratio` 和 `expected_useful_text_digest` 使用 trial result 的 `readability_signal`，避免 successful trial 只抓到导航或模板文本、可见模板噪声比例过高，或 `useful_text_signature.digest` 与预期正文 digest 不一致时仍被自动接受。
- 逐 URL `benchmark_expectation` 应记录 quality metric、expected、actual 和 passed，便于 reviewer 看到失败来自字段质量而不是 worker execution。
- 后续可以把字段级质量从简单计数扩展到 schema-aware completeness、uniqueness、pattern、range 和 evidence selector coverage，但每个新 metric 都应先进入 benchmark metadata 和测试。

## 本轮落地

- `application/generated_benchmarks.py` 新增 `metadata.quality_expectations.min_non_empty_structured_fields` 评分。
- `application/generated_benchmarks.py` 也支持 `metadata.quality_expectations.require_probably_readable`、`metadata.quality_expectations.min_readability_score`、`metadata.quality_expectations.max_template_noise_ratio` 和 `metadata.quality_expectations.expected_useful_text_digest`，读取 `readability_signal` 或 `readable_text_extraction.readability_signal`，其中 digest gate 比较 `useful_text_signature.digest`。
- 该评分会进入逐 URL `benchmark_expectation.quality_expectations`，并参与 `evaluation.benchmark_score` 与最终 `acceptance`。
- generated run 列表摘要和详情响应会把逐 URL `benchmark_expectation.quality_expectations` 聚合成 `benchmark_quality_summary`，暴露涉及的 quality metrics、失败 metrics、观测值分布、失败 URL、带 expected / actual 的 bounded `failed_examples` 和失败 metric 的 `repair_hint`。
- generated run 列表摘要和详情响应还会把 `evaluation_json.trial_results` 聚合成 `saved_information_summary.profile=generated-crawler-saved-information-summary-v1`，直接汇总 failed quality metrics、structured field counts、readability / low-noise signal 和字段证据失败，作为轻量 Checkpoint review signal。
- generated run 列表摘要和详情响应还会把逐 URL `benchmark_expectation` 聚合成 `validation_outcome_summary.profile=great-expectations-guardrails-inspired-generated-validation-outcomes-v1`，输出 validated trial count、expectation pass/fail counts、`quality_gate_status`、failed quality metrics 和 failed schema fields；它是 compact Checkpoint outcome evidence，不保存 raw validation payload。
- `GET /api/generated-scripts/promotion-readiness-profile` 会把 validation outcome 和 saved-information profile 合并成 `great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1`，按 script 输出 `promotion_status`、failed expectation count、saved-information hit rate、low-noise readable rate、record identity coverage 和 blockers；它是人工 promotion review profile，不是自动 promotion runtime。
- 低于质量阈值的 successful trial 会被标记为 benchmark failure，使 generated run 进入 `needs_review`。

## 建议优先借鉴

1. 把 benchmark metadata 视为轻量 Expectation Suite。
2. 把 generated run evaluation 视为 Checkpoint result：包含 total / passed / failed / reason。
3. 每个质量 metric 都记录 expected / actual / passed，而不是只给一个模糊失败原因。
4. 先做少量稳定 metric，避免一次性引入完整数据质量框架和复杂配置语义。

## 参考资料

- <https://github.com/great-expectations/great_expectations>
- <https://docs.greatexpectations.io/docs/reference/learn/glossary/>
- <https://docs.greatexpectations.io/docs/reference/api/checkpoint_class/>
