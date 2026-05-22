# OpenWayback

## 基本信息

- 类型：Wayback replay / access stack
- 主线归属：主线 1
- GitHub：<https://github.com/iipc/openwayback>
- IIPC 项目页：<https://netpreserve.org/projects/openwayback/>

## 为什么纳入

WebArchiver 已经有 Memento TimeMap / TimeGate、CDXJ-like lookup 和 replay render endpoint，但这些能力还偏 API primitive。OpenWayback 代表传统 Wayback access stack：重点不在 capture，而在 URL-time lookup、replay rewriting、access control 和面向用户的时间访问体验。

它提醒本项目：保存系统不能只证明“有 capture”，还要让 operator 能按 URL 和时间找到正确 memento，并理解为什么某些 capture 不可访问。

## 公开资料里的实现框架细节

- OpenWayback 以归档访问和回放为核心，而不是 crawler。
- access 层围绕 URL-time lookup、capture index、replay rewrite 和 UI navigation 组织。
- Wayback-like 系统通常需要 access control / exclusion policy，避免所有保存结果都默认公开回放。
- Memento / TimeMap / TimeGate 语义适合把 UI 和 API 的时间访问边界统一起来。

## 与 WebArchiver 的相同点

- 都需要把 original URL、capture datetime、memento URL 和 replay render 连接起来。
- 都需要把 replay rewrite 与 capture evidence 分层。
- 都需要让 URL-time lookup 不依赖某个 UI 页面。

## 与 WebArchiver 的关键差异

- OpenWayback 是归档访问层；WebArchiver 还要做 AI generated script、topic frontier 和结构化保存。
- WebArchiver 当前保存决策由站点脚本 / route package 决定，不是传统“尽量镜像整个网页”。
- WebArchiver 的 replay 还在最小互操作阶段，不是完整 Wayback UI。

## 对本项目的启发

- `GET /api/replay/timemap?url=...` 和 `GET /api/replay/timegate?url=...` 应继续作为 Wayback-like access boundary，而不是只提供 capture-id render。
- URL-time lookup 的结果应暴露为什么某些 capture 缺失 replay readiness，例如 artifact missing、timestamp missing、access policy blocked。
- URL-time lookup 还需要 compact profile，帮助 operator 看当前 URL 的 capture count、datetime range、nearest/latest memento 和 CDX-style lookup key，而不是只返回某个 capture-id render。
- 后续应把 access control / exclusion policy 作为 replay 层概念，而不是混进 capture storage。
- capture manifest 中的 `replay.memento` descriptor 是正确方向：它把 original URL、memento URL、timegate URL、timemap URL、headers 和缺失原因放在同一处。

## 本轮落地

- `GET /api/replay/lookup-profile` 返回 `openwayback-outbackcdx-inspired-replay-lookup-profile-v1`，复用 TimeMap/Memento lookup，并优先读取 `replay_urlkey_capture_index` 最小持久 URL-time capture index，输出 compact URL-time replay readiness profile。
- `GET /api/replay/timegate-preview?url=...&datetime=...` 返回 `memento-pywb-openwayback-inspired-replay-timegate-preview-v1`，在不 redirect 的情况下预览 TimeGate 将选择的 `selected_memento`，并明确 `selection_policy=nearest_datetime`、`read_only_timegate_preview`、`not_redirect_response`、`raw_url_not_returned` 和 `payload_bytes_not_returned`。
- `GET /api/replay/timemap?url=...&limit=1000&cursor=...` 现在返回 bounded TimeMap page。JSON `page` 会说明 `has_more`、`next_cursor`、`index_source` 和 `cursor_uses_urlkey_timestamp_capture_id`；`not_full_timemap_when_has_more` 明确它不是完整 Wayback/CDX 历史列表。
- profile 包含 `urlkey`、`urlkey_hash_prefix`、requested timestamp、capture count、capture kind counts、datetime range、nearest/latest memento 和 memento lookup key。
- profile 明确 `raw_url_persisted=false`、`payload_bytes_returned=false`，并用 `index_source` 区分 `persisted_urlkey_index` 与 `capture_table_scan` fallback。limitations 包含 `not_global_cdx_server`、`not_warc_record_locator`、`raw_url_not_returned` 和 `payload_bytes_not_returned`；持久索引命中时还包含 `persisted_urlkey_index_metadata_only`，fallback 时包含 `capture_table_scan_fallback`。

## 建议优先借鉴

1. 把 URL-time lookup 作为一等 API。
2. 把 replay rewrite、capture index 和 access control 分层。
3. 对每个 replay miss 返回可解释原因。
4. 让 Memento / TimeMap / TimeGate 成为 UI 和 API 的共同语义。

## 参考资料

- <https://github.com/iipc/openwayback>
- <https://netpreserve.org/projects/openwayback/>
