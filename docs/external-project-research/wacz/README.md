# WACZ specification

## 基本信息

- 类型：Webrecorder 生态的 Web Archive Collection Zipped 归档交换格式
- 主线归属：主线 1
- 规范：<https://specs.webrecorder.net/wacz/1.1.1/>
- 维护仓库：<https://github.com/webrecorder/specs>
- GitHub stars：139（截至 2026-05-17，通过 GitHub API 查询）
- 最近活跃：`2025-10-16T15:18:29Z` pushed_at（截至 2026-05-17，通过 GitHub API 查询）

## 公开资料里的实现框架细节

- WACZ 是用于分发和网页 replay 的 ZIP package，把 WARC data 和 metadata 打包成可移植归档。
- 规范示例目录包含：
  - `archive/`：一个或多个 WARC 文件。
  - `indexes/`：一个或多个 CDXJ index，用于按 URL、时间和 WARC offset 查找记录。
  - `pages/pages.jsonl`：页面级 manifest，列出 Page objects。
  - `datapackage.json`：包级技术和描述 metadata，包含 resources 清单、路径、大小和 fixity。
  - `datapackage-digest.json`：用于验证 `datapackage.json` 的 hash。
- `indexes/` 必须包含 CDXJ data，CDXJ 可以 gzip 压缩。
- `pages/pages.jsonl` 必须存在，并包含页面对象列表；其它 JSONL 页面列表也可作为附加文件存在。
- replay 侧的核心路径是：读取 `datapackage.json`，加载 `pages.jsonl`，用 CDXJ 查 URL，再按 offset/length/location 读取 WARC chunk。

## 与 WebArchiver 的相同点

- 都需要把原始 HTTP 证据、页面级 manifest、依赖索引和 replay 入口分层。
- 都需要让大包 replay 支持按需定位资源，而不是全量扫描。
- 都需要把外部交换格式和内部证据模型解耦。

## 与 WebArchiver 的关键差异

- WACZ 是 package specification，不负责 capture scheduling、AI generated scripts、topic learning、DDL governance 或 operator API。
- WACZ 以 WARC/CDXJ/pages/datapackage 为外部事实结构；WebArchiver 内部仍以 `capture_id`、artifact lineage、manifest 和 route/script evidence 为事实结构。
- WebArchiver 当前已能生成单 capture WACZ zip，但还不是 package-level 多 capture WACZ builder 或完整 replay runtime；CDXJ、pages manifest、datapackage 和 digest 目前都是从单个 capture 派生的最小产物。

## 对本项目的启发

- `portable_formats.wacz` 不应只写一个粗粒度状态；它还应列出 package 组件级状态：WARC records、CDXJ index、pages manifest、datapackage manifest 和 datapackage digest。
- 当前 WARC records 已可由 `portable_formats.warc.records` 描述，CDXJ index 已有从 response record 派生的 `minimal-cdxj-descriptor`；`pages/pages.jsonl` 现在也已有 `minimal-wacz-pages-jsonl-descriptor`，从 manifest capture 的 URL、时间戳和 render URL 派生单行 Page object，并在 search index 已有 readable-text `derived_metadata.document_title` / `derived_metadata.leading_heading` 时复用为 Page title。
- `replay_interpretation.dependency_indexes` 可以作为后续 `pages.jsonl` 和 dependency QA 的输入，但不能替代 CDXJ。
- 单 capture WACZ export 应把 `datapackage.json`、`datapackage-digest.json`、CDXJ 和 pages manifest 作为一组可测试产物，而不是只 zip WARC；后续再扩展到多 capture package-level index。package-level multi-capture 容量应先作为诊断计划出现，估算 `archive/` WARC 文件数量、`indexes/index.cdxj`、`pages/pages.jsonl`、`datapackage.json` resources 和 `datapackage-digest.json`，避免把单 capture builder 直接扩大成不可审计的巨型 zip。
- 真正走向多 capture WACZ builder 前，还需要一个比容量估算更接近执行计划的 metadata-only build manifest plan：枚举最近 capture window、每条 capture 将进入哪个 `archive/*.warc.gz` part、CDXJ/pages planned record count，以及 BagIt-inspired `manifest-sha256.txt` / `tagmanifest-sha256.txt` fixity 边界；该计划仍不能读取 payload bytes，也不能返回 raw URL 或 artifact path。

## 建议优先借鉴

1. 在 `portable_formats.wacz.component_descriptors` 中记录 `warc_records`、`cdxj_index`、`pages_manifest`、`datapackage_manifest` 和 `datapackage_digest` 当前生成状态。
2. 保持 `capture_id` 内部模型不变；WACZ 只作为 export / interchange package。
3. 先把当前单 capture CDXJ、`pages/pages.jsonl`、`datapackage.json` 和 digest 做成可测试 WACZ zip，再扩展到多 capture package。

## 本轮已落地

- `build_capture_export_package()` 的 `portable_formats.wacz` 增加 `component_descriptors`。
- `warc_records` 会记录来源和 record count。
- `cdxj_index` 会从 response WARC records 派生 `minimal-cdxj-descriptor`，目标路径为 `indexes/index.cdxj`，记录 CDXJ `line`、`urlkey`、`timestamp`、URL、mime、status、digest、length、filename、source artifact id 和 `source_artifact_storage_path`。当前 `filename` 指向 WACZ 包内 WARC 路径，例如 `archive/capture-get-7.warc`，内部 artifact storage key 只保留在 `source_artifact_storage_path`。
- 实际 `.wacz` 中的 `indexes/index.cdxj` 会在 WARC bytes 生成后写入真实 WARC record `offset`，并把 `length` 更新为该 WARC record 的 byte length；同一条 CDXJ 的 `digest` 会复用实际 WARC record 的 `WARC-Payload-Digest`，也就是导出时读取到的 payload bytes 的 sha256。`export-package` descriptor 不会在缺少实际 WARC bytes 时伪造 offset 或改写 digest。
- `pages_manifest` 会生成 `minimal-wacz-pages-jsonl-descriptor`，目标路径为 `pages/pages.jsonl`，记录 JSONL `line`、URL、RFC3339 `ts`、title、source capture 和 replay URL；title 优先来自 `search.readable_text_extraction` 的 `derived_metadata.document_title`，其次来自 `derived_metadata.leading_heading`，缺失时为空字符串；只有缺少 capture URL 时才以 `pages_jsonl_not_generated` 标记未生成。
- `datapackage_manifest` 会生成 `minimal-wacz-datapackage-descriptor`，并在 `.wacz` 中写入 `datapackage.json`。
- `.wacz` 中的 `datapackage.json` 会记录规范要求的 `wacz_version = "1.1.1"`，并补充 WACZ contextual metadata：`created`、`modified`、`software`、`mainPageUrl` 和 `mainPageDate`；`portable_formats.wacz.component_descriptors.datapackage_manifest` 也保留同一版本和上下文字段，避免包内 metadata 与 readiness descriptor 脱节。
- WARC `WARC-Date`、CDXJ `timestamp`、`pages/pages.jsonl` 的 `ts` 和 datapackage contextual timestamps 会使用 capture timestamp：优先 `finished_at`，缺失时回退到 `started_at`，避免外部 package 时间戳漂到导出时刻。
- `datapackage_digest` 会生成 `minimal-wacz-datapackage-digest-descriptor`，并在 `.wacz` 中写入 `datapackage-digest.json`。
- 新增 `build_capture_wacz()` 和 `GET /api/captures/{capture_kind}/{capture_id}/export.wacz`，生成单 capture WACZ zip，包含 WARC、CDXJ、pages JSONL、datapackage 和 digest。
- 新增 `capture_wacz_integrity_profile()` 和 `GET /api/captures/{capture_kind}/{capture_id}/wacz-integrity-profile`，返回 `py-wacz-inspired-wacz-integrity-profile-v1`，检查 required components、`datapackage_resource_hash_checked_count`、datapackage digest、CDXJ/pages 行数和 WARC locator / payload digest counts；limitations 包含 `not_full_wacz_schema_validation` 和 `payload_bytes_not_returned`。
- 新增 `capture_wacz_package_index_plan()` 和 `GET /api/captures/wacz-package-index-plan`，输出 `wacz-multi-capture-package-index-plan-v1`，用 `multi_capture_wacz_archive_plus_cdxj_pages_datapackage` 模型估算 package-level multi-capture 的 archive WARC file count、CDXJ index bytes、pages manifest bytes、datapackage resource count 和 digest boundary。
- 该 plan 的 limitations 包含 `not_multi_capture_wacz_builder`、`not_global_cdx_server`、`not_zip64_validation` 和 `not_access_control_decision`，因此它只是容量诊断，不生成多 capture WACZ package。
- 新增 `capture_wacz_multi_capture_build_manifest_plan()` 和 `GET /api/captures/wacz-multi-capture-build-manifest-plan`，输出 `bagit-wacz-inspired-multi-capture-build-manifest-plan-v1`，从最近 GET / POST response capture metadata 生成 bounded capture window，按 `captures_per_warc_file` 分配 `archive_part_id`，并声明 `component_manifest.profile=bagit-inspired-wacz-component-manifest-v1`。
- 该 build manifest plan 会列出 `archive/*.warc.gz`、`indexes/index.cdxj`、`pages/pages.jsonl`、`datapackage.json` 和 `datapackage-digest.json` 组件，使用 `manifest-sha256.txt` 作为 payload manifest 命名参考、`tagmanifest-sha256.txt` 作为 tag manifest 命名参考；传入 `max_warc_file_payload_bytes` 时，会按 artifact `size_bytes` 估算 WARC part payload，并返回 `archive_files.partition_policy=capture_count_or_estimated_payload_bytes`、`archive_files.max_warc_file_payload_bytes` 和 `archive_part_profiles.estimated_payload_bytes`。limitations 包含 `metadata_only`、`payload_bytes_not_read`、`estimated_payload_bytes_only`、`not_multi_capture_wacz_builder`、`not_zip64_validation`、`not_replay_runtime_validation`、`not_access_control_decision`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`。

## 参考资料

- <https://specs.webrecorder.net/wacz/1.1.1/>
- <https://github.com/webrecorder/specs>
