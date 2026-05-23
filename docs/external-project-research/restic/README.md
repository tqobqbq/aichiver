# Restic

## 基本信息

- 类型：开源备份工具 / content-addressed repository / content-defined chunking + pack file 编排
- 主线归属：主线 1（artifact storage / payload dedupe / 小对象打包）
- GitHub：<https://github.com/restic/restic>
- 官方设计文档：<https://restic.readthedocs.io/en/stable/100_references.html#design>
- CDC 设计博客：<https://restic.net/blog/2015-09-12/restic-foundation1-cdc/>
- 许可：BSD 2-Clause

## 为什么纳入

WebArchiver 的归档证据层目前已经覆盖 WARC、`warcio/`、`warc-revisit-records/`、`zstandard-dictionary/`、`apache-ozone/`、`seaweedfs/`、`s3-object-lock/`。还有一个直接影响十亿级容量的能力缺口：**当响应只是页面模板局部变化（asset 共用、广告替换、template 内容 churn）时，WARC-Revisit 抓的是 *整个响应是否同 digest*，无法识别局部相同。** Restic 把这个问题在备份场景下解决得很彻底——它用 **content-defined chunking (CDC, Rabin fingerprint)** 把任意输入切成可变长 chunk，再用 SHA-256 作为 chunk id，所以"95% 相似的两个 HTML"只在差异 chunk 上付出新存储。这是把 10^11 capture 的实际存储压低一个数量级的最有可能的技术线索。同时 Restic 的 **pack file** 设计回答了"10^9 个小 chunk 上 S3 怎么活下来"，可与已有 `seaweedfs/` 与 `apache-ozone/` 互补。

## 公开资料里的实现框架细节

- **Content-Defined Chunking (CDC)**：
  - 滚动 Rabin fingerprint 在内容上滑窗，遇到匹配条件的位置切分。
  - 默认 chunk 大小：**512 KiB 平均**，min 512 KiB / max 8 MiB，可调。
  - 性质：**只在变更附近重新分块**。两份 HTML 局部差异只影响差异附近 1-2 chunk，其余 chunk id 保持稳定，去重。
- **Blob graph**：
  - 三类对象都按 SHA-256 内容寻址：`data`（chunk）、`tree`（目录/manifest 节点）、`snapshot`（顶层 root）。
  - 没有 mutable name；快照之间共享所有未变 chunk。
- **Pack file**：
  - 多个 blob 被组装到大约 **16 MiB** 的 pack file，统一写入对象存储。
  - 每个 pack file 内有 header 列出包含的 blob id 与 offset/length。
  - 单个 pack file 落到 S3 = 一次 PUT，避免对每个 chunk 发起独立 PUT 请求。
- **Index file**：
  - 独立 index 描述"chunk id -> pack file + offset"映射，类似 CDX 索引或 RocksDB LSM 的 sst manifest。
  - 索引可重建：从 pack file header 重建，不依赖外部数据库。
- **Append-only repo** ("repository is append-only by design")：
  - 任何 mutation 都是写新对象，旧对象保留直到显式 prune。
  - 配合 backend WORM/Object Lock 即可天然抗删改。
- **Backend 抽象**：
  - 内置 20+ backend：local、SFTP、S3 (含 MinIO / B2 / Wasabi)、Azure Blob、GCS、REST server、rclone bridge。
  - 所有 backend 实现 `Save`/`Load`/`Stat`/`List`/`Remove` 五个接口；archive logic 与底层存储完全解耦。
- **Encryption**：每个 chunk 在写入前 AES-256 加密，key 由 master key 派生；本项目可借鉴 envelope-style key 设计，但加密本身不是当前主线 1 的瓶颈。

## 与 WebArchiver 的相同点

- 都需要把"大量小对象 + 大量重复内容"塞到对象存储里而不爆 S3 API 成本。
- 都需要保留可追溯证据：Restic 的 SHA-256 chunk id ↔ WebArchiver 的 content-addressed artifact key。
- 都需要快照/版本概念：Restic 的 snapshot ↔ WebArchiver 的 capture / capture_manifest。
- 都需要支持多 backend，application 层不绑死实现：Restic 的 `Backend` 接口 ↔ WebArchiver 的 `ArtifactStorage` 接口。
- 都需要 append-only 语义来支持长期归档与法律保留。

## 与 WebArchiver 的关键差异

- Restic 备份的是 *已知文件系统*；WebArchiver 抓的是 *未知 Web 页面*，单 capture 内含 raw HTML、headers、screenshots、WARC record，结构更复杂。
- Restic 的 snapshot 是树形 manifest；WebArchiver 还要承载 capture lineage、route package version、AI script version、replay interpretation。
- Restic 的 dedupe 是 fully content-based，不需要知道内容语义；WebArchiver 应区分 "raw HTML chunk dedupe" 与 "structured field dedupe / near-duplicate"——后者已经走 SimHash / MinHash 路线。
- Restic 用单一 key 池；WebArchiver 已经做 zstd dictionary + 数字证书化 evidence，需要额外管理 dictionary id 与 chunk id 的耦合度。
- Restic 不需要处理 web archive 特有的 WARC-revisit、CDX、replay rewrite。

## 对本项目的启发

1. **Payload chunk dedupe 层应在 WARC-Revisit 之上叠加 CDC**：
   - 当前 `warc-revisit-records/` 只能识别 *整响应 digest 相等*；CDC 可以在响应级 digest 不同但内容大部分相同时（template 抓取最典型）仍命中 chunk 级 dedupe。
   - 建议先做 metadata-only `GET /api/captures/cdc-chunk-dedupe-capacity-plan`，估算 `payload chunks / distinct chunk digests / dedup ratio`，不在运行时切 chunk。
2. **小对象打包 = pack file**：
   - 千亿次抓取 + 多 artifact / capture（HTML、headers、screenshots、WACZ component fragments…）= 10^11 ~ 10^12 个小对象，对 S3 每次 PUT 都是钱。
   - Restic pack file 给出工程答案：聚合到 ~16 MiB 一次 PUT。
   - 建议在 `artifact-storage-deletion-plan` / `payload-fixity-plan` 之外补一个 `pack-file-readiness-profile`，标识哪些 artifact 已被打包、哪些仍为独立小对象、pack file header 是否已经回归 index。
3. **可重建索引 = 灾难恢复 + 审计**：
   - Restic 的 chunk 索引可以从 pack header 重算，没有外部数据库依赖。
   - WebArchiver 的 CDX / artifact index / payload digest index 也应保留 *从 artifact bytes 重建* 的能力，避免在 DB 故障后无法恢复 replay/search 入口。
4. **Backend capability profile 应扩 CDC/pack 维度**：
   - 已有 `artifact_storage_backend_capability_profile` 标识 listing / object lock / versioning。
   - 应再加 `supports_multipart_upload`（pack file ≥ 16 MiB 时 multipart 是默认路径）、`min_object_size_recommendation`（对 SeaweedFS / Ozone / S3 都不同）、`per_request_pricing_class`（避免在 deep storage tier 上做高频小对象 PUT）。
5. **append-only repo 与 deletion approval 配套**：
   - 当前已有 `artifact_storage_deletion_plan_and_approval_status`。
   - Restic 把 deletion 收敛到 `prune`：必须先做 *全 repo 引用图扫描*，再删除 unreferenced pack file。
   - 建议 prune-like 步骤前提是 `payload_digest_index` 与 `cdc_chunk_dedupe_index` 都已稳定，不能在 hot 路径上做 reference 扫描。
6. **encryption envelope** 不在本轮主线，但 Restic 给出的"master key + chunk key + repo-level rotation" 是后续 governance 升级的合理参照。

## 与已有目录的关系

- 与 `warc-revisit-records/`：互补。前者识别完整响应去重，CDC 识别局部 chunk 去重。两者应在 `payload_digest_index` 之上叠加，不互斥。
- 与 `zstandard-dictionary/`：互补。zstd dictionary 解决"小独立对象压缩比低"，CDC 解决"对象之间有大量共享内容"。理想路径是 CDC -> chunk -> zstd-with-dictionary -> pack file -> object store。
- 与 `seaweedfs/` / `apache-ozone/`：互补。这两个回答"对象存储后端怎么放 10^9 小对象"，Restic 回答"是否应该让它们成为 10^9 小对象，还是先打包成 10^7 个 16 MiB pack file"。
- 与 `s3-object-lock/`：互补。pack file + object lock 是天然的 WORM 单元，避免对每个 chunk 单独配 retention。
- 与 `bagit/` / `wacz/`：参考。WACZ 已是一种 pack file（zip），WebArchiver 后续 multi-capture WACZ build manifest 可以借鉴 Restic 的 *header-listing + content-addressed blob* 表达方式，避免每 capture 一个 pack 的成本。

## 不在本研究条目范围

- 不引入 Restic 进程、library 或 daemon。
- 不在本轮代码层切 chunk、做 CDC、写 pack file。所有上述都先以 metadata-only readiness/capacity profile 落地。
- 不替换现有 WARC 写入路径。WARC 是 archival ground truth，CDC dedupe 只能作用在 *响应 body chunk* 层，且必须保证 replay/CDX 仍可用。

## 参考资料

- <https://github.com/restic/restic>
- <https://restic.readthedocs.io/en/stable/100_references.html#design>
- <https://restic.net/blog/2015-09-12/restic-foundation1-cdc/>
- <https://github.com/restic/restic/blob/master/doc/design.rst>
- <https://forum.restic.net/t/restic-pack-design-and-performance/2017>
