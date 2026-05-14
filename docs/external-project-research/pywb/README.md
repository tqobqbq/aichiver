# pywb

## 基本信息

- 类型：开源 web archive replay toolkit
- 主线归属：主线 1
- GitHub：<https://github.com/webrecorder/pywb>
- 官方文档：<https://pywb.readthedocs.io/>
- GitHub stars：1,657（截至 2026-05-14）
- 最近活跃：`2026-04-10T22:52:02Z`

## 公开资料里的实现框架细节

- 文档直接把系统拆成 3 个独立组件：
  - Warcserver
  - Recorder
  - Rewriter
- Warcserver：
  - 独立 HTTP server
  - 从本地 WARC、远端 archive、live web 取记录
  - 依赖 index lookup + resource fetch
  - 暴露 CDX Server API
- Recorder：
  - 代理式记录组件
  - 将请求/响应拦截后写入 WARC
  - 支持 multi-file WARC writer
  - 支持 rollover
  - 支持 write-time CDXJ indexing
  - 支持 Redis dedupe / revisit 记录
- Rewriter：
  - 做回放时 URL / 内容重写
  - 按 content-type 选择 rewriter
  - 有可配置、可扩展的 rewriting system
- 还有 client-side rewriting（`wombat.js`）处理现代站点回放问题。

## 与 WebArchiver 的相同点

- 都需要把“存储下来的证据”解释成最终可回看的页面。
- 都不适合把 replay 和 raw evidence 混为一层。
- 都要面对现代网页重写与回放准确性问题。

## 与 WebArchiver 的关键差异

- pywb 是 replay toolkit，不负责 topic frontier 或 AI script generation。
- WebArchiver 当前中心是 `capture_id`，pywb 的中心更接近 collection + WARC/CDX。
- WebArchiver 还需要脚本化领域提取和 route governance，pywb 不覆盖这些。

## 对本项目的启发

- `render_view(capture_id)` 背后最好也像 pywb 一样有明确分层：
  - evidence retrieval
  - index / lookup
  - replay rewrite
  - UI layer
- 当前 `render_interpretation.py` 是好开头，但还可以继续拆得更明确。
- content-type-aware rewriting 和 rules-based rewriting 值得引入。
- 记录模式和回放模式可以共用一套 archive/index 语义，而不是各搞一套。

## 建议优先借鉴

1. Warcserver / Recorder / Rewriter 的三层拆法。
2. 以索引驱动 replay，而不是直接从零散 artifact 拼页面。
3. content-type rewriter 体系。

## 参考资料

- <https://github.com/webrecorder/pywb>
- <https://pywb.readthedocs.io/en/master/manual/architecture.html>
- <https://pywb.readthedocs.io/en/master/manual/warcserver.html>
- <https://pywb.readthedocs.io/en/latest/manual/recorder.html>
- <https://pywb.readthedocs.io/en/master/manual/rewriter.html>
