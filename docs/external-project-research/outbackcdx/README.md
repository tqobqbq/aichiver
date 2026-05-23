# OutbackCDX

## 基本信息

- 类型：开源 web archive CDX index server
- 主线归属：主线 1
- GitHub：<https://github.com/nla/outbackcdx>
- 相关规范：WACZ `indexes/index.cdxj` / CDXJ package 结构

## 为什么纳入

- WebArchiver 已能从 capture manifest 生成 WARC records descriptor 和实际 WARC stream，但 WACZ descriptor 里过去仍把 CDXJ 标记为 `cdxj_index_not_generated`。
- 类 Wayback replay 不只需要 WARC bytes，还需要按 URL key 和 timestamp 查询 capture 的索引面。
- OutbackCDX 专注 CDX index 服务，适合提醒本项目把 “归档记录” 和 “可查询 capture index” 分开建模。

## 公开资料里的实现框架细节

- OutbackCDX 是 National Library of Australia 发布的 CDX server，用于 web archive capture index。
- 它面向 CDX/CDXJ 风格的 capture lookup，而不是负责浏览器抓取、WARC 写入或 WACZ 打包。
- WACZ package 结构中，CDXJ index 通常位于 `indexes/index.cdxj`，与 WARC records、`pages/pages.jsonl` 和 `datapackage.json` 分工明确。
- CDXJ 行以 canonicalized url key 和 timestamp 作为查询前缀，后接 JSON metadata，用于把原始 URL、mime、status、digest、length、filename 等事实连接到归档 record。

## 与 WebArchiver 的相同点

- 都需要把归档证据变成可查询、可排序、可回放的 capture index。
- 都需要区分 record payload、record metadata 和 replay lookup。
- 都需要 URL canonicalization 与 capture timestamp 作为稳定索引维度。

## 与 WebArchiver 的关键差异

- OutbackCDX 是专门的 index server，不保存 WebArchiver 的 capture manifest、artifact lineage、topic relevance、AI save policy 或 route package evidence。
- WebArchiver 当前只生成单 capture export package 的最小 CDXJ descriptor，不是全局 CDX service。
- WebArchiver 的内部事实仍是 capture/artifact/manifest；CDXJ 只是 export / interchange layer 的派生索引。

## 对本项目的启发

- WACZ descriptor 不能长期只有 WARC records；至少要能派生最小 CDXJ 行，说明每个 response record 如何被 replay lookup 找到。
- CDXJ index 只应索引 response records；request records 是证据，不应当成可回放页面 capture。
- `urlkey`、`timestamp`、`mime`、`status`、`digest`、`length`、`filename`、source artifact id 和 `source_artifact_storage_path` 都应保留在 descriptor 里，便于后续生成真实 `indexes/index.cdxj`；其中 `filename` 应指向 WACZ 包内 WARC 路径，而不是 WebArchiver 内部 artifact storage key。
- 当前的单 capture descriptor 已进入单 capture WACZ zip；后续可演进为 package-level multi-capture CDXJ builder，并和 `pages/pages.jsonl` 一起接入多 capture `datapackage.json`。
- 对十亿 URL / 千亿 capture 的内部 replay lookup，单个 WACZ package index 还不够；需要先规划独立 urlkey/timestamp capture index 的 key shape、shard sizing 和 latest-pointer index，避免 TimeMap 查询长期依赖 `final_url` 精确扫描或导出包文件。

## 本轮落地

- `build_capture_export_package()` 的 `portable_formats.wacz.component_descriptors.cdxj_index` 现在会从 `portable_formats.warc.records` 派生最小 CDXJ descriptor。
- descriptor 使用 `profile = minimal-cdxj-descriptor`，目标路径为 `indexes/index.cdxj`。
- response record 会生成 CDXJ `line`，并暴露结构化 `urlkey`、`timestamp`、`url`、`mime`、`status`、`digest`、`length`、`filename`、`source_artifact_storage_path`、`source` 和 `artifact_id`。
- 实际 `.wacz` 包内的 `indexes/index.cdxj` 会在 WARC bytes 生成后补入 WARC record `offset`，并把 `length` 写成该 WARC record 的 byte length；同一条 CDXJ 的 `digest` 会复用实际 WARC record 的 `WARC-Payload-Digest`，也就是导出 payload bytes 的 sha256。普通 export-package descriptor 仍只保留最小 CDXJ metadata，不伪造尚未生成的 byte locator 或改写 digest。
- CDXJ `timestamp` 使用 capture timestamp：优先 `finished_at`，缺失时回退到 `started_at`，避免查询索引因导出时刻不同而不稳定。
- 如果没有 response WARC records，仍保留 `cdxj_index_not_generated` 作为明确阻断原因。
- 本轮生成的是单 capture WACZ zip，CDXJ、pages JSONL、datapackage 和 digest 都是最小产物；尚不是 package-level multi-capture CDXJ service。
- `GET /api/replay/urlkey-index-plan` 现在输出 `pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1`，估算持久 urlkey/timestamp capture lookup index 与 future latest-pointer index 的总量和 per-shard sizing。最小持久 capture index 已由 `replay_urlkey_capture_index` 落地；URL key canonicalization 使用 `scheduler.url_identity.surt_canonical_key`，与 CDXJ/WACZ lookup 共用 IDN punycode、非默认端口、query 排序和 common tracking/session param dropper。limitations 现在明确包含 `minimal_persisted_index_exists`、`not_latest_pointer_index`、`not_global_cdx_server`、`not_warc_record_locator_source_of_truth` 和 `surt_lookup_key_runtime`。
- `GET /api/replay/lookup-profile` 现在输出 `openwayback-outbackcdx-inspired-replay-lookup-profile-v1`，对单个 original URL 做 compact URL-time lookup profile：优先读取 `replay_urlkey_capture_index`，索引无命中时回退当前 capture 表扫描，并返回 `index_source`。它不返回 raw URL、artifact path、WARC byte locator 或 payload bytes，limitations 会区分 `persisted_urlkey_index_metadata_only` 与 `capture_table_scan_fallback`，并始终保留 `not_global_cdx_server`、`not_warc_record_locator` 和 `raw_url_not_returned`。
- `replay_urlkey_index_nearest_entry()` 现在提供 OutbackCDX/pywb 风格的 compact nearest-memento lookup：用 canonical `urlkey`、16 字节 hash prefix 和 CDXJ timestamp 分别查目标时间之前最近一条与之后最近一条，再按时间距离选出 TimeGate memento；距离相同时偏向较早 capture，保持 Memento negotiation 可预测。
- `/api/replay/timemap` 现在使用同一 `replay_urlkey_capture_index` 做 bounded URL-key/time keyset page：sort/cursor 为 `timestamp ASC, capture_kind ASC, capture_id ASC`，JSON `page` 暴露 `limit`、`has_more`、`next_cursor` 和 `index_source=replay_urlkey_capture_index`。索引缺失时才回退 `capture_table_scan_fallback`；`bounded_timemap_page` 和 `not_full_timemap_when_has_more` 避免把一页结果误报为完整 OutbackCDX/CDX range response。
- `/api/replay/timegate` 会先尝试上述持久索引 nearest lookup，命中时直接生成 302 memento redirect，不再为了单次 TimeGate 查询读取该 URL 的完整 TimeMap；索引表缺失、查询失败或无命中时仍回退原来的 indexed TimeMap / capture table scan 路径。
- nearest lookup 的 evidence 只返回 `urlkey`、`urlkey_hash_prefix`、requested/selected timestamp、selected side 和距离秒数，不返回 raw URL、artifact path、WARC byte locator 或 payload bytes。它仍是 metadata-only replay selector，不替代 future global CDX server 或 WARC record locator。
- `GET /api/replay/urlkey-index-coverage-profile?limit=100` 现在输出 `outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1`，用 bounded recent capture sample 与 bounded recent `replay_urlkey_capture_index` sample 检查 missing / stale / current URL-key rows。profile 返回 `coverage_status`、`coverage_status_counts`、`coverage_rates`、`freshness.index_lag_seconds` 和 compact `capture_profiles`，不返回 raw URL、artifact path、WARC byte locator 或 payload bytes；limitations 包含 `read_only_coverage_profile`、`not_full_index_scan` 和 `not_index_repair_job`，因此它只是 coverage observability，不是 OutbackCDX global service、index repair worker 或 WARC locator。

## 建议优先借鉴

1. 把 CDXJ 作为 replay lookup 的派生索引，不替代内部 capture manifest。
2. 先实现 single-capture descriptor，再扩展到多 capture package index。
3. 让 WACZ package 生成前置检查明确区分 WARC records、CDXJ、pages manifest、datapackage manifest 和 digest。
4. 后续若需要全局 Wayback-like replay，再引入独立 capture index service，而不是让 export package 代码承担全局查询。

## 参考资料

- <https://github.com/nla/outbackcdx>
- <https://specs.webrecorder.net/wacz/latest/>
