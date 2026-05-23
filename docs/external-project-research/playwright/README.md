# Playwright

## 基本信息

- 类型：跨浏览器自动化框架 (Chromium, Firefox, WebKit)
- 主线归属：主线 1 / 主线 2 / 主线 3
- GitHub：<https://github.com/microsoft/playwright>
- 官方文档：<https://playwright.dev/>
- GitHub stars：~88,900（截至 2026-05-18）
- 许可证：Apache 2.0
- 维护方：Microsoft

## 公开资料里的实现框架细节

- Playwright 提供多个独立使用面：
  - Test framework（内建断言、并行、trace）
  - Library API（脚本/程序化调用）
  - MCP server（AI agent 可用的 accessibility-snapshot 接口）
  - CLI / codegen（录制用户操作并生成脚本）
- 核心架构特点：
  - Per-context 浏览器隔离：每个测试/任务在独立 BrowserContext 中运行，互不干扰
  - `storageState` 支持跨 context 复用认证状态（cookies、localStorage）
  - Locator 模式：`getByRole`、`getByLabel`、`getByTestId` — 基于 accessibility tree 的语义定位，而非 CSS/XPath
  - Auto-waiting：所有操作自动等待元素可操作性（visible、enabled、stable），无需显式 sleep
  - Network interception：`route()` 可拦截、修改、阻断请求，用于 mock auth、block analytics、enforce policy
  - Tracing：捕获每一步的 DOM snapshot、网络请求、console 输出、action log，可事后回放
- 语言绑定：Python、TypeScript、.NET、Java
- 内建 trace viewer 支持每步 DOM snapshot 重放

## 与 WebArchiver 的相同点

- 都需要可靠、可审计的浏览器自动化。
- 都需要处理跨站点的认证、cookie、session 复用。
- 都需要在"发现/提取"和"执行/捕获"之间分层。

## 与 WebArchiver 的关键差异

- Playwright 是通用浏览器自动化库，不是归档平台。
- 不提供 capture evidence、WARC 输出、replay、frontier 管理、topic review。
- 不提供 AI 生成脚本、trial worker、route package governance。
- 不提供归档策略层（如 dedup、scheduling、capture policy）。

## 对本项目的启发

### 主线 1（归档）

- Browser context isolation + tracing 直接映射到 per-capture render evidence。
- `storageState` 是跨 capture 复用 auth session 的成熟模式。
- Trace viewer-style 的每步回放与 WebArchiver 的 "evidence layer" 目标高度吻合。

### 主线 2（调度）

- Network `route()` interception 是 archive-proxy capture 的正确挂载点。
- 可用于 block analytics、mock auth、enforce declarative capture-policy。
- 平台层应控制网络拦截策略，而非交给站点脚本自行处理。

### 主线 3（AI 生成）

- Semantic locators（基于 accessibility tree）是 AI 生成提取动作的合适原语：
  - 跨布局变化稳定
  - 可审计
  - 歧义低
- Auto-waiting 和 retry-until-actionable 应是 AI action layer 的默认行为。
- `sleep N seconds` 不应作为 AI 生成脚本的可行原语。
- Accessibility-snapshot-based 接口比纯视觉方案更稳定，适合 AI agent 交互。

### 落地建议

- AI 生成的浏览器动作应使用 semantic locators，而非 CSS selectors。
- `GeneratedSpecV1` 的 `browser_action` 字段应以 accessibility roles/labels 表达动作目标。
- Auto-waiting 应内建于受控 runtime，不应在脚本中显式表达。
- Network interception 应由平台控制，用于 capture policy enforcement。
- Trace-based auditing：每个浏览器动作都应产出 DOM snapshot 作为证据。
- 采用 `storageState` 模式实现同域名跨 capture 的 auth session 复用。

## 本轮已落实到 WebArchiver

- 研究完成，部分通过 Stagehand 研究影响已间接落地。
- `GeneratedSpecV1` 的 `browser_action` 已支持 observation 字段（受 Stagehand 启发，底层依赖 Playwright locator 语义）。
- generated benchmark 的 `quality_expectations.min_browser_trace_steps` 会读取 trial result 中的 `browser_action_trace` / `browser_trace` / `trace` step 数，要求浏览器动作运行保留最小 trace evidence。
- `browser_action_trace` 目前是 lightweight evidence payload，不是完整 Playwright trace zip；run 列表/详情的 `browser_trace_summary` 使用 `playwright-stagehand-inspired-browser-action-trace-summary-v1` profile 汇总 action count、failed action preview、tool/action names 和 digest，并声明 `not_playwright_trace_zip`、`raw_dom_snapshot_persisted=false`。后续可把 DOM snapshot、network、console 和 screenshot evidence 接到 artifact storage。
- `GET /api/generated-scripts/browser-trace-readiness-profile` 已新增 `playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1`，跨 recent generated runs 聚合 `browser_trace_summary` coverage、traced trial coverage、tool/action profiles、failed-action totals 和 bounded run profiles。run profile 只返回 run/script id、trace readiness status、trial/action counts、failed action preview count 和 trace digest prefix，不返回 raw URL、raw target selector、raw trace、DOM snapshot、screenshot 或 script source；limitations 明确 `not_playwright_trace_zip_store`、`not_dom_snapshot_store`、`not_screenshot_store`、`not_artifact_writer`、`raw_trace_not_returned`、`not_functional_correctness_decision`、`not_crawler_execution` 和 `not_auto_script_promotion`。
- 后续关键采纳路径：
  1. 基于 Playwright locator 语义形式化 browser-action IR 词汇表
  2. 在 browser runtime 中增加 trace-based evidence capture

## 建议优先借鉴

1. 形式化 browser-action IR，使用 Playwright 的 locator 语义（role、label、testId）。
2. 在受控 runtime 中内建 auto-waiting，消除 AI 生成脚本中的显式等待。
3. 利用 `storageState` 实现 auth session 跨 capture 复用。
4. 利用 `route()` 实现 platform-controlled network interception for capture policy。
5. 每步产出 DOM snapshot trace 作为 capture evidence。

## 参考资料

- <https://github.com/microsoft/playwright>
- <https://playwright.dev/docs/intro>
- <https://playwright.dev/docs/locators>
- <https://playwright.dev/docs/trace-viewer>
- <https://playwright.dev/docs/network>
- <https://playwright.dev/docs/auth>
- <https://playwright.dev/docs/mcp>
