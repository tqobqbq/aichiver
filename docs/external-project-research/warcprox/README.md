# warcprox

## 基本信息

- 类型：WARC-writing MITM HTTP/S proxy
- 主线归属：主线 1
- GitHub：<https://github.com/internetarchive/warcprox>
- PyPI：<https://pypi.org/project/warcprox/>

## 为什么纳入

WebArchiver 当前已经能导出基于已保存 artifact 的 WARC / WACZ readiness 和 package，但还没有 browser-native archive proxy capture。warcprox 是 Brozzler 生态里的关键边界：浏览器或 crawler 负责产生网络请求，proxy 负责把 HTTP traffic 写入 WARC。

这对 WebArchiver 很重要，因为项目不应让 browser driver、AI action plan、capture artifact storage 和 WARC writer 混成一个不可审查的执行单元。

## 公开资料里的实现框架细节

- warcprox 作为 HTTP/S proxy 运行，可以通过 MITM 方式捕获浏览器或 crawler 的请求 / 响应。
- 它把请求响应流写成 WARC records，并支持 warcinfo、response、request、revisit 等归档记录边界。
- Brozzler 这类 browser-based crawler 可以通过 warcprox 写 WARC，而不是在浏览器控制代码里直接序列化 WARC。
- proxy 层还能集中处理 digest、dedup / revisit、capture statistics 和写入失败边界。

## 与 WebArchiver 的相同点

- 都需要把真实 HTTP traffic 保存为长期可回放、可迁移的证据。
- 都需要 digest、record metadata、capture source 和 writer profile，避免导出产物变成不可解释的二进制包。
- 都需要把浏览器动态加载的依赖资源纳入归档证据，而不是只保存主 HTML。

## 与 WebArchiver 的关键差异

- warcprox 是 proxy / writer，不提供 topic frontier、AI generated spec、trial governance、operator review 或结构化保存策略。
- WebArchiver 的项目决策是由站点特化脚本决定保存什么；warcprox 更适合作为可选 archive_proxy_capture 后端，而不是唯一保存路径。
- WebArchiver 当前 WARC export 来源是 persisted capture artifacts，不是 live browser traffic proxy。

## 对本项目的启发

- `archive_proxy_capture` 应继续显式记录 `status=not_configured` / `warcprox_not_configured`，避免把 artifact-based WARC export 误称为 browser-native WARC capture。
- 后续如果接入 warcprox，应把 browser driver 与 WARC writer 解耦：browser action plan 只声明动作和目标，proxy capture 只声明 traffic capture、writer profile、digest 和 WARC record policy。
- `FrontierStrategyDescriptor.rendering_policy.archive_proxy` 可以从 `not_configured` 演进为 `warcprox`，并把该选择写入 decision audit / attempt result。
- capture manifest 应区分两类证据：`source=persisted_capture_artifacts` 和 `source=archive_proxy_capture`。
- 对动态网页，browser dependency QA 可以从“重写时检查 artifact dependency”升级为“proxy 侧实际捕获 resource graph”。

## 本轮落地

- 当前代码仍保持 `archive_proxy=not_configured`，并在文档中明确 `warcprox_not_configured`。
- 下一步可把 warcprox 接入设计限定为可选 capture capability，而不是改变现有 artifact-first 保存模型。

## 建议优先借鉴

1. browser driver 与 WARC writer 解耦。
2. 用 proxy-owned WARC writing 记录真实 browser network traffic。
3. 把 digest、revisit/dedupe、writer profile 和 capture statistics 作为 export evidence。
4. 在策略和审计中明确 archive proxy 是否启用。

## 参考资料

- <https://github.com/internetarchive/warcprox>
- <https://pypi.org/project/warcprox/>
