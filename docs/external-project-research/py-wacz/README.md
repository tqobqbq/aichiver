# py-wacz

## 基本信息

- 类型：Webrecorder WACZ package tooling / validation helper
- 主线归属：主线 1
- GitHub：<https://github.com/webrecorder/py-wacz>
- WACZ 规范：<https://specs.webrecorder.net/wacz/1.1.1/>

## 为什么纳入

- WebArchiver 已能生成单 capture WACZ，但仅有“可以导出”的 descriptor 不等于导出的 zip 可被校验。
- py-wacz 代表 Webrecorder 生态中对 WACZ package 的构建 / validate 边界：组件存在性、`datapackage.json`、`datapackage-digest.json`、resource hash 和索引文件都应进入校验面。
- 对十亿级 URL / 千亿次 capture，校验面不能返回 payload bytes；它应该返回 compact integrity profile，供 operator 和自动化检查快速判断 package 是否可交付。

## 公开资料里的实现框架细节

- py-wacz 围绕 WACZ package 的创建、读取和 validate 工作流组织。
- WACZ 1.1.1 package 由 `archive/` WARC、`indexes/` CDXJ、`pages/pages.jsonl`、`datapackage.json` 和 `datapackage-digest.json` 等组件组成。
- `datapackage.json` 的 resources 和 `datapackage-digest.json` 的 hash / bytes 是 package fixity 的关键检查点。

## 与 WebArchiver 的相同点

- 都需要把 WARC、CDXJ、pages manifest、datapackage manifest 和 digest 放在一个可移植 package 边界中。
- 都需要在 package 交付前验证组件存在性和 hash / digest 证据。
- 都需要把 replay/export readiness 与内部 capture/artifact lineage 分开。

## 与 WebArchiver 的关键差异

- py-wacz 是 WACZ package 工具；WebArchiver 还负责 capture、frontier、search、topic learning 和 AI generated crawler governance。
- py-wacz 可以做更完整的 package validation；WebArchiver 当前先提供 compact profile，不做 full WACZ schema validation 或 replay runtime validation。
- WebArchiver 的 endpoint 从内部单 capture export 生成 WACZ 后再 profile，不是通用上传文件 validator。

## 对本项目的启发

- 单 capture WACZ export 应有独立 integrity profile，而不是让 operator 下载 zip 后自行排查。
- profile 应检查 required components、`datapackage.json` resources、resource hash、`datapackage-digest.json`、CDXJ 行数、pages 行数和 WARC record locator / payload digest counts。
- profile 不应返回 WARC payload、HTML body 或完整 package JSON；只返回 counts、status、failure codes 和 limitations。

## 本轮落地

- `capture_wacz_integrity_profile()` 新增 `py-wacz-inspired-wacz-integrity-profile-v1`。
- `GET /api/captures/{capture_kind}/{capture_id}/wacz-integrity-profile` 会构建当前单 capture WACZ 后返回 compact validation profile。
- profile 输出 required component presence、`datapackage_resource_hash_checked_count`、resource hash failure count、`datapackage_digest_checked` / passed、CDXJ record count、pages record count、WARC record locator count、WARC payload digest count 和 failure codes。
- limitations 包含 `compact_profile_only`、`not_full_wacz_schema_validation`、`not_replay_runtime_validation`、`not_access_control_decision` 和 `payload_bytes_not_returned`。

## 建议优先借鉴

1. 把 WACZ export 的“可生成”和“可校验”分成两个证据面。
2. 对外只暴露 fixity / locator / record-count profile，不暴露 payload bytes。
3. 后续多 capture WACZ builder 应复用同一 integrity profile，再补 ZIP64 / multi-index validation。

## 参考资料

- <https://github.com/webrecorder/py-wacz>
- <https://specs.webrecorder.net/wacz/1.1.1/>
