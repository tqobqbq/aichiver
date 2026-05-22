# Stagehand

## 基本信息

- 类型：AI browser automation framework
- 主线归属：主线 3
- GitHub：<https://github.com/browserbase/stagehand>
- 官方文档：<https://docs.stagehand.dev/>
- GitHub stars：22,639（截至 2026-05-14）
- 最近活跃：`2026-05-14T03:34:05Z`

## 公开资料里的实现框架细节

- Stagehand 最重要的不是“能用自然语言点网页”，而是把自动化能力拆成可组合工具：
  - `act()`
  - `extract()`
  - `observe()`
  - `agent()`
- README 和文档反复强调的核心是：
  - 可以在代码和自然语言之间自由切换
  - 先预览 AI 行为，再进入可复用 workflow
  - auto-caching + self-healing
  - 网站变化时尽量自动修复
- 这本质上是一种“半声明式动作层”：
  - 不是完全手写 Playwright
  - 也不是完全黑箱 agent

## 与 WebArchiver 的相同点

- 都在处理“AI 参与网站特化逻辑”的问题。
- 都不满足于只生成一段自然语言 prompt。
- 都需要在灵活性和可靠性之间找平衡。

## 与 WebArchiver 的关键差异

- Stagehand 主要是浏览器动作自动化，不是归档平台。
- 它不提供 capture evidence、replay、frontier、topic review。
- 它也没有 route package 的 trial/accepted 治理体系。

## 对本项目的启发

- WebArchiver 不应该长期停留在“直接生成 Python 爬虫脚本”这一步。
- 更稳的路线是先生成更高层、可审核的动作 IR：
  - navigate
  - click
  - wait
  - extract with schema
  - paginate
  - collect links
- 再由受控 runtime 把 IR 翻译到 Playwright/requests 执行。
- self-healing 和 cache 的思路也适合做“selector drift”恢复，但必须在 trial 边界里审计。
- Stagehand 的 `observe()` 提醒 WebArchiver：浏览器动作计划里应能表达“动作前要观察/确认什么”，而不是只给出 target 和 success acceptance。

## 本轮已落实到 WebArchiver

- Generated Spec v1 的 `browser_action` 新增可选 `observation` 字段，用作 Stagehand-style observe-before-act 审计说明。
- `compile_generated_spec_to_script_plan()` 会把 `browser_action.observation` 写入 `generated_spec_browser_action_plan`，供 trial template / reviewer 看到动作前的页面状态确认要求。
- `review_summary()` 会在存在 observation 时输出 `browser_observation_count`，便于 generated run 摘要区分“直接动作”和“先观察再动作”的浏览器计划。
- provider prompt 现在会提示模型在需要先验证页面状态的步骤中填写 `observation`。

## 建议优先借鉴

1. 把生成目标从“代码”提升到“动作/提取 IR”。
2. 明确 `act/extract/observe/agent` 这类能力边界。
3. 先预览、试跑、缓存、再晋升。

## 参考资料

- <https://github.com/browserbase/stagehand>
- <https://docs.stagehand.dev/v3/first-steps/introduction>
- <https://docs.stagehand.dev/v3/first-steps/quickstart>
