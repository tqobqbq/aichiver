# Robot Framework Browser

## 基本信息

- 类型：基于 Playwright 的 Robot Framework browser automation library
- 主线归属：主线 3
- GitHub：<https://github.com/MarketSquare/robotframework-browser>
- 文档：<https://marketsquare.github.io/robotframework-browser/Browser.html>

## 为什么纳入

WebArchiver 的 AI 生成脚本不应长期只有 raw Python。Robot Framework Browser 展示了另一条路径：把浏览器行为表达成 reviewable browser-action DSL，底层由 Playwright 执行，步骤、locator、截图和 trace 都能成为审查对象。

这与 WebArchiver 的 Generated Spec v1 `action_plan.steps[].browser_action` 高度一致。

## 公开资料里的实现框架细节

- Robot Framework Browser 使用 Playwright 作为底层浏览器自动化能力。
- 测试 / 自动化步骤由关键字组成，天然比任意 Python 更适合人工审查。
- locator、click、type、wait、screenshot 等动作是显式 artifact。
- 失败时可以结合截图、trace、日志和步骤名定位问题。

## 与 WebArchiver 的相同点

- 都需要受控浏览器动作，而不是完全任意的脚本执行。
- 都需要让 locator、动作目标、预期结果和失败证据进入 review。
- 都需要把 browser action 从执行细节提升为可审查计划。

## 与 WebArchiver 的关键差异

- Robot Framework Browser 面向测试自动化；WebArchiver 面向站点特化抓取、结构化保存和归档证据。
- Robot Framework 的 DSL 是人工编写为主；WebArchiver 的 action plan 由 AI 生成并经过 trial / review / promotion。
- WebArchiver 还需要连接 save_policy、extraction_schema、frontier feedback 和 topic relevance learning。

## 对本项目的启发

- `browser_action` 应保留 `tool_name`、`action`、`target`、`observation` 和 `acceptance`，使动作计划接近 reviewable browser-action DSL。
- generated script 文件应保留 `generated_spec_browser_action_plan`，否则 trial/review 阶段看不到 AI 生成的动作计划。
- 浏览器动作执行失败时，后续应记录 screenshot / trace / selected locator / visible text evidence，形成修复循环。
- 对常见站点流程，应优先编译声明式动作计划；raw Python fallback 只作为复杂站点的逃生路径。

## 本轮落地

- generated script template 现在会把 `generated_spec_browser_action_plan` 写成 class-level literal。
- `load_script_review_metadata()` 会读取该列表，让 operator trial summary 能看到动作计划。
- 这一步还没有执行 browser action DSL，只是先防止 AI 生成的动作计划在脚本文件中丢失。

## 建议优先借鉴

1. 把 browser action plan 视为可审查 DSL，而不是 prompt 注释。
2. 每个动作都记录 locator、预期状态和失败证据。
3. 用 Playwright trace / screenshot 作为 trial failure evidence。
4. raw Python fallback 不应吞掉声明式动作计划。

## 参考资料

- <https://github.com/MarketSquare/robotframework-browser>
- <https://marketsquare.github.io/robotframework-browser/Browser.html>
- <https://playwright.dev/>
