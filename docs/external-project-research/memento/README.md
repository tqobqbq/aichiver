# Memento / OpenWayback replay API

## 基本信息

- 类型：web archive replay protocol / API ecosystem
- 主线归属：主线 1
- RFC：<https://www.rfc-editor.org/rfc/rfc7089.html>
- pywb Memento 文档：<https://pywb.readthedocs.io/en/latest/manual/memento.html>
- OpenWayback：<https://github.com/iipc/openwayback>

## 为什么纳入

- 本项目已经有 `render_view(capture_id)`、artifact manifest、WARC/WACZ export 和 replay rewrite，但 replay HTTP surface 仍偏内部 API。
- Memento 给 Wayback-like archive 提供了可互操作的时间访问语言：Original Resource、Memento、TimeGate、TimeMap，以及 `Accept-Datetime` / `Memento-Datetime` / `Link` 这些 HTTP 边界。
- OpenWayback 本身已不再活跃，IIPC 明确建议高保真 replay 转向 pywb；因此这里不把 OpenWayback 当作实现方向，而把它作为 Wayback API 历史背景，把 pywb + RFC 7089 作为更实际的参考。

## 公开资料里的实现框架细节

- RFC 7089 把时间访问拆成四个核心对象：
  - Original Resource：原始 URL / URI-R
  - Memento：某个时间点的冻结状态 / URI-M
  - TimeGate：按时间协商返回 memento 的入口 / URI-G
  - TimeMap：列出某个 original resource 的 memento 列表 / URI-T
- Memento 的 HTTP 表达依赖 `Accept-Datetime`、`Memento-Datetime` 和 `Link` relation type，而不是只在页面 UI 里显示时间。
- pywb 默认支持 Memento API；TimeMap 可返回 `link`、`cdxj` 或 `json` 格式，并且是 CDXJ Server API 的子集。
- pywb 的 URI-M response 会附加 Memento 相关 headers；完整 pywb 语义包含 `original`、`timegate`、`timemap` link relations，并在 non-redirecting TimeGate 模式下包含 `Content-Location`。
- OpenWayback 的仓库说明它已不再 active development；对于新的高保真 replay，IIPC 建议使用 pywb，并提供迁移方向。

## 与 WebArchiver 的相同点

- 都需要把原始保存证据解释成可访问的历史状态。
- 都需要把“原始 URL 是什么”和“当前返回的是哪个已保存状态”放到机器可读的边界里。
- 都需要避免把 replay UI 当作唯一入口；自动化工具、导出器和外部 replay adapter 也需要稳定 metadata。

## 与 WebArchiver 的关键差异

- Memento 是协议，不负责 capture storage、WARC writer、frontier 调度或 AI 生成脚本。
- pywb / OpenWayback 以 archive collection + URL timestamp lookup 为中心；WebArchiver 当前仍以 `capture_kind` + `capture_id` 为中心。
- WebArchiver 现在已有最小 TimeGate、JSON TimeMap、`format=link` / `application/link-format` TimeMap、`format=cdxj` / `application/cdxj+plain` TimeMap 和 `format=ndjson` / `application/x-ndjson` TimeMap 端点，但还没有完整 archive collection + CDX 查询面。

## 对本项目的启发

- replay render response 应先暴露最小 URI-M 语义：capture 时间进入 `Memento-Datetime`，原始 URL 进入 `Link: rel="original"`。
- TimeGate / TimeMap link 只有在对应 endpoint 存在时才应暴露；本轮已有 endpoint 后，URI-M `Link` header 可以包含 original / timegate / timemap relation，但 302-style TimeGate response 不返回 `Memento-Datetime`，该 header 仍属于被选中的 URI-M。
- URL + datetime negotiation 应继续对齐 Memento 的 TimeGate / TimeMap 术语，而不是发明一套平行 API。
- WACZ / CDXJ / pages manifest 的 URL + timestamp 数据可以作为继续扩展 TimeMap endpoint 的数据基础。

## 本轮已落实到 WebArchiver

- `GET /api/replay/{capture_kind}/{capture_id}/render` 现在会在 capture 有 `final_url` 且有 `finished_at` 或 `started_at` 时返回：
  - `Memento-Datetime`
  - `Link: <original-url>; rel="original"`，并附带 `timegate` / `timemap` relation
- `GET /api/replay/timemap?url=...` 现在提供最小 JSON TimeMap、link-format TimeMap、CDXJ TimeMap 和 NDJSON TimeMap；默认 JSON，`format=link` 返回 `application/link-format`，`format=cdxj` 返回 `application/cdxj+plain`，`format=ndjson` 返回 `application/x-ndjson`，这些格式都会列出同一 original URL 下有 capture datetime 的 mementos。
- JSON TimeMap 现在显式返回 `timegate_url` 和 `timemap_urls`，列出 JSON、link-format、CDXJ 和 NDJSON 四种表示的稳定 URL，避免客户端只能从 `Link` header 或文档推导 alternate representation。
- JSON TimeMap 现在也是 bounded page：`limit` 默认 1000、硬上限 5000，`cursor` 使用 `timestamp:capture_kind:capture_id`，`page` 返回 `returned_count`、`has_more`、`next_cursor`、`index_source` 和 limitations。`index_source` 会区分 `replay_urlkey_capture_index` 与 `capture_table_scan_fallback`；`bounded_timemap_page`、`cursor_uses_urlkey_timestamp_capture_id` 和 `not_full_timemap_when_has_more` 明确说明 `has_more=true` 时不是完整 TimeMap。
- 没有 `format=` 时，TimeMap 可通过 Accept header 选择 link-format、CDXJ 或 NDJSON 表示，按 `q=` quality values 选择最高优先级；显式 `format=` 参数优先于 `Accept`。
- URI-M 和 TimeGate `Link` headers 会同时暴露 JSON、link-format、CDXJ 和 NDJSON TimeMap relation。
- `GET /api/replay/timegate?url=...` 现在提供最小 302-style TimeGate；它支持 `Accept-Datetime` header 或 `datetime=...` query 参数，从 URL 历史中选择最接近的 memento，并返回 `Location`、`Vary: accept-datetime` 和包含 original / timemap / selected memento 的 `Link`。
- `GET /api/replay/timegate-preview?url=...&datetime=...` 返回 `memento-pywb-openwayback-inspired-replay-timegate-preview-v1`，用同一 nearest_datetime selection_policy 给 operator 只读预览 `selected_memento`，但不 redirect、不返回 payload bytes；limitations 包含 `read_only_timegate_preview`、`not_redirect_response`、`raw_url_not_returned` 和 `payload_bytes_not_returned`。
- JSON / link-format / CDXJ / NDJSON TimeMap 都会按 capture datetime 升序排列 mementos，避免内部 get/post 查询顺序泄漏到时间访问 API。
- capture manifest 的 `replay.memento` descriptor 会记录 `memento_url`、`timegate_url`、`timemap_url`、`timemap_urls`、original URL、可实际返回的 headers，以及缺失 `final_url` 或 capture datetime 时的 `missing` 原因。
- 时间优先使用 `finished_at`，缺失时回退到 `started_at`，并以 GMT HTTP-date 形式输出。
- TimeGate 302 response 不返回 `Memento-Datetime`；该 header 仍由被重定向到的 URI-M `/render` 返回。当前 TimeMap 仍不是完整 pywb replay API 或完整 CDX 查询面。

## 建议优先借鉴

1. URI-M response headers：继续让 replay render 有机器可读 capture datetime、original URL、TimeGate 和 TimeMap link。
2. TimeMap：当前先提供 JSON、link-format、最小 CDXJ 和最小 NDJSON；后续可补完整 CDX 查询面。
3. TimeGate：当前已支持 `Accept-Datetime` 或显式 datetime 参数，从 URL 历史中选择最接近的 capture；后续可补 non-redirecting TimeGate / 200-style negotiation。
4. 不继续投资 OpenWayback 式 legacy stack；以 pywb/Memento 语义给 WebArchiver 自己的 replay API 定边界。

## 参考资料

- <https://www.rfc-editor.org/rfc/rfc7089.html>
- <https://pywb.readthedocs.io/en/latest/manual/memento.html>
- <https://github.com/iipc/openwayback>
