# BagIt / RFC 8493

## 基本信息

- 类型：文件包 fixity / manifest 格式
- 主线归属：主线 1
- 规范：RFC 8493, The BagIt File Packaging Format (V1.0)
- 参考：<https://datatracker.ietf.org/doc/html/rfc8493>

## 公开资料里的实现框架细节

- BagIt 把一个包分成 payload files 和 tag files；payload 是实际数据，tag files 是描述、manifest、fetch metadata 等包级文件。
- 每个 bag 至少有一个 payload manifest，文件名形如 `manifest-<algorithm>.txt`，常见 SHA-256 形式是 `manifest-sha256.txt`。
- payload manifest 逐行记录 checksum 和 payload file path，用来给 payload 文件建立 fixity 边界。
- tag manifest 文件名形如 `tagmanifest-<algorithm>.txt`，常见 SHA-256 形式是 `tagmanifest-sha256.txt`。
- tag manifest 校验 tag files，必须列出 payload manifest，但不能把 payload files 当作 tag manifest 条目。
- BagIt 只定义文件包和 checksum 结构，不定义网页 replay、CDXJ lookup、WARC record locator 或访问控制策略。

## 与 WebArchiver 的相同点

- 都需要把 payload-like data 和 package metadata 分开审计。
- 都需要在生成大包前先定义 checksum/fixity 边界，避免后续 builder 把 payload 和 metadata 混成不可复核的单个 blob。
- 都适合用 metadata-only manifest plan 先枚举组件、路径和算法，再由真正 builder 读取 payload bytes 并写入最终 fixity manifest。

## 与 WebArchiver 的关键差异

- BagIt 的标准 payload 目录是 `data/`；WACZ 的实际外部形状使用 `archive/`、`indexes/`、`pages/`、`datapackage.json` 和 `datapackage-digest.json`。
- BagIt 不理解 WACZ package model，也不负责 CDXJ `urlkey`、WARC offset/length、Page object title 或 replay service worker。
- WebArchiver 当前新增的是 BagIt-inspired WACZ build manifest plan，不是完整 BagIt bag writer，也不把 WACZ 强行改成 BagIt layout。

## 对本项目的启发

- 多 capture WACZ builder 需要先声明 component manifest，而不是直接读全部 artifact payload 并生成 zip。
- `manifest-sha256.txt` 可作为 payload/component manifest 命名参考，用于表达 `archive/*.warc.gz`、`indexes/index.cdxj`、`pages/pages.jsonl`、`datapackage.json` 和 `datapackage-digest.json` 的未来 checksum 边界。
- `tagmanifest-sha256.txt` 可作为 tag manifest 命名参考，用于表达 manifest / metadata 文件自身的 checksum 边界。
- 这类 endpoint 应明确 `payload_bytes_not_read`，并且不返回 raw URL、artifact path 或 payload bytes。
- Fixity sample profile 应先输出 compact work preview：digest prefix、size/type bucket、sample reason 和 future verifier status；真正读取 payload 并校验 sha256 必须由单独 worker 执行并写入结果 evidence。

## 本轮已落地

- 新增 `capture_wacz_multi_capture_build_manifest_plan()` 和 `GET /api/captures/wacz-multi-capture-build-manifest-plan`。
- 返回 profile 为 `bagit-wacz-inspired-multi-capture-build-manifest-plan-v1`。
- plan 从最近 GET / POST response capture metadata 生成 bounded capture window，按 `captures_per_warc_file` 分配 `archive_part_id`，但不读取 artifact payload bytes。
- `component_manifest.profile=bagit-inspired-wacz-component-manifest-v1`，记录 `manifest_algorithm=sha256`、`payload_manifest=manifest-sha256.txt`、`tag_manifest=tagmanifest-sha256.txt` 和 WACZ 组件资源清单。
- limitations 包含 `metadata_only`、`payload_bytes_not_read`、`not_multi_capture_wacz_builder`、`not_zip64_validation`、`not_replay_runtime_validation`、`not_access_control_decision`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`。
- 新增 `artifact_storage_payload_fixity_sample_profile()` 和 `GET /api/captures/payload-fixity-sample-profile`，返回 `bagit-warcio-inspired-payload-fixity-sample-profile-v1`。
- profile 只读取 active GET / POST artifact metadata，按 deterministic daily sample + rolling rescan window 选择 bounded `sample_rows`，不调用 storage listing、不读取 payload bytes、不返回 raw URL、artifact path 或完整 storage key。
- 每行只包含 artifact kind、payload digest prefix、content length/type bucket、storage backend、sample score bucket、sample reasons 和 `fixity_status=selected_for_future_payload_read`，作为未来 payload verifier worker 的 compact preview，而不是 runtime verifier。

## 参考资料

- <https://datatracker.ietf.org/doc/html/rfc8493>
