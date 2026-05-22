# changedetection.io / urlwatch

## 基本信息

- 类型：开源网站变化监控 / notification 工具
- 主线归属：主线 3，辅助主线 2
- changedetection.io：<https://github.com/dgtlmoon/changedetection.io>
- urlwatch：<https://github.com/thp/urlwatch>

## 为什么纳入

- WebArchiver 的 AI generated crawler 最终要演进成站点/主题定期监控：持续运行、判断是否出现新信息、只保存有用变化，并把失败/漂移反馈给生成脚本和调度。
- changedetection.io 的 watch / selector / filter / notification 边界提醒本项目：监控不应等于整页重复保存；应先规范化、过滤模板噪声，再记录变化证据。
- urlwatch 的 filter chain 更轻量，适合提醒本项目把 CSS/XPath/JQ/regex/sort/unique 等归一化步骤当成可审查配置，而不是把所有逻辑藏进生成脚本源码。

## 公开资料里的实现框架细节

- changedetection.io 面向网页变化检测，支持目标内容选择、过滤器、通知，以及在需要时用浏览器抓取动态页面。
- urlwatch 以 job + filter 方式监控 URL 输出变化，过滤器可以在 diff 前做 HTML/文本/JSON 选择、排序、去重或格式化。
- 两者都不是 web-scale crawler、WARC replay server、topic frontier 或 AI 脚本治理系统；它们的启发点是“变化检测前的归一化边界”和“变化证据不要退化成整页副本”。

## 与 WebArchiver 的相同点

- 都需要反复访问站点并判断内容是否值得保存或通知。
- 都需要把模板、导航、时间戳、广告、随机 ID 等噪声排除在有效变化之外。
- 都需要在长期运行中保存足够证据，让 operator 知道为什么某次变化被认为重要。

## 与 WebArchiver 的关键差异

- changedetection.io / urlwatch 关注单用户 watch 和通知；WebArchiver 还要把变化证据接入 generated crawler 学习、topic relevance、frontier 调度和归档保存。
- WebArchiver 的规模目标是十亿级 URL / 千亿级 crawl，不能为每个 monitoring window 长期保存 raw page text、raw field values 或整页 diff。
- WebArchiver 的 generated crawler 还要记录 schema validation、selector drift、near-duplicate pressure、saved-information delta 和 review action，而不只是文本 diff。

## 对本项目的启发

- 站点/主题监控应拆成两层：due window 只负责哪些 site/topic 需要检查；change evidence 只负责检查后保存哪些 compact 变化信号。
- monitoring change evidence row 应使用 `site_id`、`topic_bucket`、`monitoring_window`、`script_id` 和 spec version 作为 key，value 只保留 change / drift / quality bucket。
- raw URL、raw page text、raw field value、raw script source、prompt 和 completion 都不应进入长期 change evidence hot path。
- drift review candidate 应按 compact rate 估算和抽样进入 manual review / learning backlog，而不是把所有 window result 都变成训练样本。

## 本轮落地

- `GeneratedScriptRunService.monitoring_change_evidence_plan()` 新增 `evidently-whylogs-inspired-generated-monitoring-change-evidence-plan-v1`。
- `GET /api/generated-scripts/monitoring-change-evidence-plan` 暴露只读 capacity plan，按 expected site count、topics per site、retained monitoring windows、average runs per window、drift candidate rate、row bytes 和 shard count 估算 retained compact change evidence rows、总 GiB 和 per-shard sizing。
- plan 的 `change_evidence_row_shape` 只保留 content change bucket、saved-information delta bucket、schema validation delta bucket、selector drift bucket、near-duplicate rate bucket、quality gate status 和 recommended review action。
- limitations 明确它不是 runtime drift detector、schedule daemon、due-window scanner、automation request creator、repair job、crawler executor、trainer 或 auto promotion，也不返回 raw URL / page text / field values / script source / prompt / completion。
- `GeneratedScriptRunService.monitoring_change_evidence_profile()` 新增 `changedetection-urlwatch-inspired-generated-monitoring-change-evidence-profile-v1`。
- `GET /api/generated-scripts/monitoring-change-evidence-profile` 从最近 generated runs 的 compact summaries 派生 bounded evidence profiles：按 script 比较 baseline/latest 的 useful text digest count、saved-information hit rate、schema validation failures、selector drift 和 near-duplicate pressure，再输出低基数 bucket 与 `recommended_review_action`。
- profile 明确 `change_evidence_policy.normalization_reference=changedetection-urlwatch-filter-before-diff`，只返回 bucket counts 和 bounded script profiles，不返回 raw diff、raw URL、raw page text、raw field values 或 script source。

## 建议优先借鉴

1. 把 selector/filter/normalization 变成 generated spec 的可审查 artifact。
2. 先保存 compact change evidence，再把少量 drift candidates 送进 review / learning backlog。
3. 对高频监控结果只保留 bucket、count、digest 和 bounded action，不长期保留 raw diff。

## 参考资料

- <https://github.com/dgtlmoon/changedetection.io>
- <https://github.com/thp/urlwatch>
- <https://urlwatch.readthedocs.io/en/latest/filters.html>
