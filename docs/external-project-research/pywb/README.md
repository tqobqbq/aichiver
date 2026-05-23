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
- 对照 CDX Server API 后，WebArchiver 新增 `cdxj_lookup_key_evidence` 和 `GET /api/replay/cdxj-lookup-key`，输出 `pywb-cdxj-inspired-replay-lookup-key-v1`，只暴露 compact urlkey + timestamp lookup key 和 hash prefix。
- 该诊断保留 `diagnostic_lookup_key_only`、`not_runtime_lookup`、`not_global_cdx_server`、`not_warc_record_locator` 和 `not_access_control_decision`，避免把最小 URL-time lookup evidence 误报成实际查询执行、完整 pywb/OutbackCDX 查询服务或访问控制。
- 本轮进一步新增 `replay_urlkey_capture_index` 最小持久索引表和 `GET /api/replay/urlkey-index-plan`。索引表保存 compact urlkey/timestamp/capture metadata，TimeMap、TimeGate、timegate preview、lookup profile 和 temporal coverage profile 会优先读该索引；capacity plan 仍按十亿 URL / 千亿 capture 级别估算 capture-index sizing 和 future latest-pointer sizing，并明确 `minimal_persisted_index_exists`、`not_latest_pointer_index`、`not_global_cdx_server` 和 `not_warc_record_locator_source_of_truth`。
- `GET /api/replay/urlkey-index-coverage-profile` 会把 persisted URL-key index 的 recent capture coverage 暴露成 `outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1` metadata-only operator profile，区分 `missing_index_row`、`stale_index_metadata` 和 `indexed_current`，但不扫描完整 CDX、不 repair index、不读取 WARC/payload bytes。
- TimeMap 现在对齐 pywb/CDXJ 的 URL-key/time range scan 思路但保持 bounded：`limit` 默认 1000、硬上限 5000，`cursor=timestamp:capture_kind:capture_id`，JSON `page.index_source` 会区分 `replay_urlkey_capture_index` 与 `capture_table_scan_fallback`。limitations 包含 `bounded_timemap_page`、`cursor_uses_urlkey_timestamp_capture_id` 和 `not_full_timemap_when_has_more`，避免把一页 TimeMap 当成完整 CDX result set。
- `GET /api/replay/timegate-preview?url=...&datetime=...` 输出 `memento-pywb-openwayback-inspired-replay-timegate-preview-v1`，只读展示 nearest_datetime 选择的 `selected_memento`、`selection_policy` 和如果执行 redirect 会使用的 `302` status；limitations 包含 `read_only_timegate_preview`、`not_redirect_response`、`raw_url_not_returned` 和 `payload_bytes_not_returned`。
- 本轮继续新增 `GET /api/replay/{capture_kind}/{capture_id}/readiness-profile`，输出 `replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1`，把 Warcserver/Rewriter 思路压缩成单 capture URI-M replay readiness evidence：Memento header readiness、rewrite mode counts、dependency QA、WARC/WACZ status 和 component status counts；它仍不是 Warcserver/CDX runtime、完整 browser replay、artifact locator API 或 access-control decision，limitations 明确包含 `not_full_browser_replay` 和 `artifact_paths_not_returned`。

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
