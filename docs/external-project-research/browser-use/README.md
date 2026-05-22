# browser-use

## 基本信息

- 类型：开源 AI browser agent / browser automation framework
- 主线归属：主线 3，兼顾主线 2 的执行反馈
- GitHub：<https://github.com/browser-use/browser-use>
- 官方文档：<https://docs.browser-use.com/>
- GitHub stars：94,203（截至 2026-05-17，通过 GitHub API 查询）
- 最近活跃：`2026-05-15T00:09:18Z` pushed_at（截至 2026-05-17，通过 GitHub API 查询）

## 公开资料里的实现框架细节

- 核心定位是把 LLM 与浏览器操作连接起来，让 agent 能读取页面状态、点击、输入、截图、保持浏览器会话，并完成多步骤网页任务。
- README 的 open-source / cloud 对比明确区分了本地 agent、cloud browser、proxy/stealth、scaling 和 custom tools 等部署边界。
- open-source agent 支持 custom tools：开发者可以把站点特化动作、外部 API、文件或数据库操作注册成受控工具，再交给 agent 调用。
- 文档与示例暴露了结构化输出能力，适合把自然语言任务的结果约束成 schema，而不是只拿到自由文本。
- CLI 支持 `open`、`state`、`click`、`type`、`screenshot` 等低层动作，说明 browser-use 既有 agent 层，也保留可审计的动作层。
- 示例目录包含 custom-functions、features、observability、sandbox、use-cases 等分类，表明项目把动作扩展、运行观察和隔离执行作为一等开发面。

## 与 WebArchiver 的相同点

- 都希望让 AI 不只是抽取文本，而是能在复杂站点上执行多步骤操作。
- 都需要把“浏览器动作”与“最终结构化结果”区分开。
- 都需要 custom tools / capability policy 这类边界，避免 AI 直接获得无限制运行能力。
- 都面对长任务中的可观测性、失败重试、会话状态和结构化输出问题。

## 与 WebArchiver 的关键差异

- browser-use 的核心是通用浏览器 agent，不负责网页归档证据、回放、frontier 调度和长期 URL 状态。
- browser-use 可以让 agent 直接执行任务；WebArchiver 更强调 generated script / route package 的 trial、review、activation 和 worker 隔离。
- browser-use 的 custom tools 更偏开发者扩展；WebArchiver 需要把工具调用映射到审计、capability policy、DDL governance 和保存决策。
- browser-use 的结构化输出是任务结果约束；WebArchiver 还要把结构化输出落入 script-owned table、search index 和 capture lineage。

## 对本项目的启发

- AI 生成脚本不应只生成 Python 文件；更稳的中间层是 action plan / browser action IR / tool invocation graph。
- generated workflow 应继续把 requested capabilities 扩展成可审查工具清单，例如 browser navigation、click/type、screenshot、download、structured write。
- 对复杂站点，先让 AI 生成受限动作计划，再由平台编译到 route package 或 worker runtime，比直接开放浏览器自动化更容易审计。
- structured output 应成为 trial acceptance 的一部分：不仅看脚本是否成功，还要看输出是否符合 schema、是否包含目标信息、是否避免保存模板噪声。
- observability / sandbox 目录说明 AI 浏览器执行需要独立的 trace、截图、动作日志和隔离环境；WebArchiver 的 worker log / capture manifest 可以继续向这个方向收敛。

## 建议优先借鉴

1. 把 browser action plan 作为 Generated Spec v1 之后的下一层 IR，而不是让 generated script 直接承载全部浏览器逻辑。
2. 借鉴 custom tools 边界，把站点特化保存、结构化写入、下载、截图等能力做成可审查工具；当前 WebArchiver 已在 Generated Spec v1 的 `browser_action.tool_name` 中把 `browser.navigate` / `browser.click` / `browser.type` / `browser.wait` / `browser.scroll` / `browser.screenshot` 作为可审计工具名。
3. 把 structured output schema 纳入 trial scoring 和 route package acceptance。
4. 把每一步浏览器动作、截图、DOM state 摘要写入可回放证据，而不是只记录最终成功/失败。

## 参考资料

- <https://github.com/browser-use/browser-use>
- <https://docs.browser-use.com/>
- <https://docs.browser-use.com/customize/tools/basics>
- <https://docs.browser-use.com/customize/output-format>
