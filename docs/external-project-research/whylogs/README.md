# whylogs

## 基本信息

- 类型：开源 data / ML profiling 与 monitoring primitive
- 主线归属：主线 3，辅助主线 2
- GitHub：<https://github.com/whylabs/whylogs>
- 官方文档：<https://docs.whylabs.ai/docs/whylogs-overview>

## 为什么纳入

- WebArchiver 的 AI generated crawler runtime learning 不能把每次 trial 的 raw validation payload 都长期复制到学习面。
- whylogs 的核心思想是记录轻量 data profiles，把数据质量、漂移和异常检测建立在 compact summary 上，而不是把完整样本作为监控输入长期保留。
- 这与 WebArchiver 的目标一致：十亿级 URL、千亿次 crawl 下，运行证据必须小而可合并，review / learning surface 应优先消费 profile、digest、count 和 bounded top-k。

## 公开资料里的实现框架细节

- whylogs 围绕 data profiles 记录数据集特征，并强调 profile 的低开销、可定制和可合并（mergeable）。
- profile 可以用于约束检查、数据质量验证、漂移监控和异常检测。
- whylogs 本身不负责 crawler、网页归档、AI 生成脚本或调度；它提供的是“从原始数据流提炼 compact profile”的边界。

## 与 WebArchiver 的相同点

- 都需要把高频运行事实压缩成小型、可审查、可长期保留的证据。
- 都需要区分 raw payload 和可用于监控/学习的 profile。
- 都需要能按一段窗口汇总多个运行结果，查看失败类型、质量趋势和下一步修复目标。

## 与 WebArchiver 的关键差异

- whylogs 面向通用 tabular / ML 数据 profile；WebArchiver 的 generated crawler validation profile 面向 `benchmark_expectation`、字段证据、readability/template-noise 和 repair target。
- whylogs profile 可用于完整 monitoring pipeline；WebArchiver 当前只落地 read-only compact scorecard，不做自动 drift detection、prompt retry 或脚本晋升。
- whylogs 不处理网页 replay、frontier scheduling、WARC/WACZ 或 generated crawler execution。

## 对本项目的启发

- generated run 的逐 URL validation outcome 应先变成单 run 的 `validation_outcome_summary`，再跨最近 runs 聚合为 scorecard，而不是每次都扫描和暴露 raw trial payload。
- profile 应只保留 counts、status buckets、失败 metric / field / repair target 的 bounded profile，不复制 raw text、raw provenance 或 full validation result。
- endpoint 名称和 limitations 要明确它是 compact runtime learning evidence，不是自动重试器、自动晋升决策或漂移检测器。

## 本轮落地

- `GeneratedScriptRunService.validation_outcome_scorecard()` 新增 whylogs-inspired compact profile 聚合。
- `GET /api/generated-scripts/validation-outcome-scorecard` 返回 `validation_outcome_scorecard.profile=whylogs-inspired-generated-validation-profile-v1`，聚合最近 generated runs 的 `validation_outcome_summary`。
- scorecard 输出 input/profiled/unprofiled run counts、trial / validated trial counts、expectation pass/fail counts、pass rate、`quality_gate_status_counts`、`acceptance_status_counts`、failed quality metric profiles、failed schema field profiles 和 repair target profiles。
- `GET /api/generated-scripts/promotion-readiness-profile` 返回 `great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1`，把 validation outcome profile 和 saved-information profile 合并为 per-script promotion readiness summary，只保留 compact counts、rates、status 和 blockers。
- limitations 明确包含 `compact_profile_only`、`recent_runs_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_script_promotion` 和 `not_drift_detector`。

## 建议优先借鉴

1. 把每个 runtime learning surface 设计为可合并 profile，而不是 raw event dump。
2. 对高频字段保留 count / bucket / digest / bounded top-k，避免把千亿级运行证据变成不可控 JSON blob。
3. 明确 profile 的决策边界：能提示 repair priority，但不能直接代表自动激活、自动重试或完整 drift analysis。

## 参考资料

- <https://github.com/whylabs/whylogs>
- <https://docs.whylabs.ai/docs/whylogs-overview>
