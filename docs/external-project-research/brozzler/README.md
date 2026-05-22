# Brozzler

## 基本信息

- 类型：开源 distributed browser-based web crawler
- 主线归属：主线 1，强关联主线 2
- GitHub：<https://github.com/internetarchive/brozzler>
- Archive-It 说明：<https://support.archive-it.org/hc/en-us/articles/360000343186-What-is-Brozzler>
- 关联项目：warcprox <https://github.com/internetarchive/warcprox>

## 为什么纳入

- Brozzler 是 Internet Archive 生态里把 browser 和 crawler 合在一起的高质量参考，适合补 WebArchiver 在“何时使用真实浏览器捕获”上的策略边界。
- 它明确把 Chrome / Chromium 页面加载、embedded URL、link extraction、crawl state、job 配置和 WARC 写入拆成不同关注点。
- WebArchiver 已经有 `should_render` hint、capture artifact、WARC readiness 和 replay descriptor，但浏览器捕获策略还没有进入 frontier strategy 的可审计 policy snapshot。

## 公开资料里的实现框架细节

- Brozzler 使用真实浏览器 Chrome / Chromium 抓取页面、嵌入资源并抽取链接。
- 项目 README 明确要求 RethinkDB 管理 crawl state，并用 worker 运行 crawl job。
- Brozzler 设计上会配合 warcprox 做 web archiving；warcprox 作为 HTTP(S) proxy 负责把流量写入 WARC。
- job 可用 YAML 描述，包含 seeds、time limit、robots 相关配置和 warcprox metadata。
- Archive-It 说明强调 Brozzler 与 Heritrix/Umbra 的差异在于先用真实浏览器渲染和交互，再把内容索引和归档到 WARC。

## 与 WebArchiver 的相同点

- 都需要处理现代网页里 JavaScript、embedded resources 和动态链接发现。
- 都需要把 crawl job、worker 执行、抓取证据和 replay/archive 产物分开。
- 都需要把 robots / scope / time limit 这类 policy 与 capture 产物一起审计。

## 与 WebArchiver 的关键差异

- Brozzler 是通用 browser crawler；WebArchiver 还要结合 topic relevance、AI 生成脚本、结构化保存和去模板噪声。
- Brozzler 的 WARC 写入依赖 warcprox 代理；WebArchiver 当前只有 WARC readiness / export descriptor 和内部 artifact manifest，还没有把浏览器网络流量接入 WARC writer。
- Brozzler 使用 RethinkDB 管理 crawl state；WebArchiver 当前调度事实在 SQLAlchemy ORM / PostgreSQL 模型里。

## 对本项目的启发

- browser capture 不是单个 `should_render` 布尔值，而应是 frontier strategy 的可审计 policy：默认可由 path heuristic 触发，也应能被 operator 设成 always / never。
- 浏览器捕获策略应记录 engine、capture mode 和 archive proxy readiness，避免把“会渲染页面”误写成“已完整 browser-native WARC capture”。
- 后续真正接入 WARC 时，应把 browser network capture 与 artifact manifest、WARC/WACZ descriptor 和 replay QA 串起来。
- crawl job 的 seeds、time limit、robots policy、browser policy 和 archive proxy metadata 应作为 run policy snapshot，而不是散在脚本里。

## 本轮已落实到 WebArchiver

- `FrontierStrategyDescriptor` 新增 `rendering_policy`，默认从 `path_heuristics.should_render` 决定是否使用浏览器执行，并记录 `browser_capture_mode=conditional`、`browser_engine=playwright` 和 `archive_proxy=not_configured`。
- `rendering_policy` 会进入 policy snapshot / decision audit；当 operator 设置 `browser_capture_mode=always` 或 `browser_capture_mode=never` 时，frontier projection 会覆盖 `should_render`，并分别写入 `rendering-policy-always` / `rendering-policy-never` reason tag。
- `run-next` 的 selected attempt / decision result 会记录 `rendering_policy_evidence`，包含 `selected_for_browser` / `not_selected_for_browser`、最终 `should_render`、reason tags 和生效 policy。
- 当前这仍明确不是 Brozzler + warcprox 式完整 browser-native WARC capture。

## 建议优先借鉴

1. 把 browser capture mode 做成 strategy descriptor 字段。
2. 后续把 archive proxy / WARC writer readiness 从文档 descriptor 接到运行时 capture pipeline。
3. 为 browser-rendered crawl 增加 job-level time limit、profile、network capture 和 replay QA 证据。

## 参考资料

- <https://github.com/internetarchive/brozzler>
- <https://support.archive-it.org/hc/en-us/articles/360000343186-What-is-Brozzler>
- <https://support.archive-it.org/hc/en-us/articles/115001081186-Archive-It-Crawling-Technology>
- <https://github.com/internetarchive/warcprox>
