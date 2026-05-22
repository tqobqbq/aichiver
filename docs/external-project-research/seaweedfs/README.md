# SeaweedFS

## 基本信息

- 类型：开源分布式对象存储 / 文件系统 / S3-compatible gateway
- 主线归属：主线 1
- GitHub：<https://github.com/seaweedfs/seaweedfs>
- S3 API wiki：<https://github-wiki-see.page/m/seaweedfs/seaweedfs/wiki/Amazon-S3-API>
- Object Lock wiki：<https://github-wiki-see.page/m/seaweedfs/seaweedfs/wiki/S3-Object-Lock-and-Retention>

## 为什么纳入

WebArchiver 的网页保存主线最终会面对两类相反压力：

- 千亿次抓取会产生大量小对象：HTML、headers、screenshots、script run artifact、manifest fragments、WACZ components。
- 运维又需要把这些对象当成稳定、可审计、可分层迁移的归档对象，而不是把对象路径塞进数据库后就不再管理。

SeaweedFS 的公开设计重点正是大量小文件：目标是保存 billions of files，并通过 volume server 管理 blob metadata，避免把所有文件 metadata 压到中心 master。它对 WebArchiver 的启发不是“立刻换存储”，而是提醒本项目的 artifact storage contract 必须显式区分 live listing、paged listing、scheduled inventory、object lock、versioning 和 S3-compatible capability。

## 公开资料里的实现框架细节

- SeaweedFS 目标是存储 billions of files 并快速读取。
- Master 主要管理 volume 到 volume server 的位置；volume server 管理 blob metadata 和 data。
- README 描述其读取路径通常是 O(1) disk access，并强调小文件场景。
- 支持 S3-compatible object store gateway。
- 支持 replication、erasure coding、TTL、compaction、storage tiers 等能力。
- 近期 wiki 记录了 S3 Object Lock / Retention API 支持，但具体能力仍应按部署和版本实测。

## 与 WebArchiver 的相同点

- 都需要面向大量小对象保持 keyspace 和 metadata 可管理。
- 都需要把对象 payload 与 namespace / metadata 分离。
- 都需要让上层应用通过稳定 object key 读取，而不是依赖本地目录遍历。
- 都可通过 S3-compatible API 接入，而无需让业务层绑定具体存储实现。

## 与 WebArchiver 的关键差异

- SeaweedFS 是存储系统；WebArchiver 仍需要负责 capture manifest、WARC/WACZ、frontier、AI script governance 和 deletion approval。
- SeaweedFS 的 S3/retention/versioning 能力是后端能力，不等同于 WebArchiver 的法律/业务保留策略。
- 即使后端支持 live listing，十亿级对象审计也不应依赖在线全量 list；仍应优先使用 inventory manifest / 离线 join。

## 本轮落地

- 新增 artifact storage backend capability profile contract。
- `LocalArtifactStorage.backend_capability_profile()` 标记本地文件系统只适合 development live listing，不适合 billion-object audit。
- `S3ArtifactStorage.backend_capability_profile()` 标记 S3-compatible 后端支持 object-key path、conditional create、paged listing，并把 scheduled inventory / versioning / object lock 标记为 provider-dependent。
- 新增 `artifact_storage_backend_capability_profile()` lifecycle 函数，不执行 list/get/delete，只读取 backend 自我描述。
- 新增 API `GET /api/captures/artifact-storage-backend-capability-profile` 和 CLI `webarchiver storage-audit --backend-capability-profile`。

## 对本项目的后续启发

1. 后续接入 MinIO / Ozone / SeaweedFS / AWS S3 时，必须先让 backend profile 暴露 inventory、object lock、versioning、lifecycle policy 的真实探测结果。
2. `storage_lifecycle` 的删除 approval 应把 backend capability profile snapshot 写入 plan evidence，避免在不支持 object lock 的后端误以为 retention 已由存储层保护。
3. 对大量小 artifact，应优先做 WACZ part packing、manifest inventory 和 digest index，避免把每个小片段都当成长期独立对象。
4. 对 live listing 继续保持 bounded prefix/page 语义，禁止引入“全 bucket 扫描后同步删除”的运行时路径。

## 参考资料

- <https://github.com/seaweedfs/seaweedfs>
- <https://github-wiki-see.page/m/seaweedfs/seaweedfs/wiki/Amazon-S3-API>
- <https://github-wiki-see.page/m/seaweedfs/seaweedfs/wiki/S3-Object-Lock-and-Retention>
