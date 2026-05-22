# Apache Ozone

## 基本信息

- 类型：开源分布式对象存储
- 主线归属：主线 1 / 主线 2
- 官网文档：<https://ozone.apache.org/docs/current/>
- 架构概览：<https://ozone.apache.org/docs/next/core-concepts/architecture/overview/>
- Namespace 文档：<https://ozone.apache.org/docs/core-concepts/namespace/overview>
- GitHub：<https://github.com/apache/ozone>

## 为什么纳入

WebArchiver 的长期目标包含十亿级 URL 和千亿次抓取。这个规模下，网页保存系统不能把 artifact 当作普通本地文件目录来设计；它需要明确区分：

- 小而热的事务状态：URL、frontier、lease、attempt 状态。
- 大而冷的归档对象：WARC/WACZ、capture payload、screenshot、DOM snapshot、generated script run artifact。
- 可审计的对象清单：digest、object key、size、storage tier、retention、deletion approval。

Apache Ozone 的公开设计直接围绕大数据对象存储，目标是扩展到 billions of objects 和 exabytes capacity，并通过分离 namespace management 与 block/data management 来扩展。它不一定是 WebArchiver 当前应立即引入的依赖，但非常适合作为 artifact storage architecture 的对照。

## 公开资料里的实现框架细节

- Ozone 是 fault-tolerant distributed object store，面向 Big Data workloads。
- Ozone Manager (OM) 负责 namespace：volumes、buckets、keys。
- Storage Container Manager (SCM) 负责 physical/data layer：datanodes、blocks、replication。
- Namespace 是三层结构：Volume -> Bucket -> Key。
- 支持 S3-compatible REST interface，也支持 Hadoop-compatible filesystem / Java client / CLI。
- Recon 提供管理和监控视图。
- 官方文档强调 metadata management 与 data storage 分离，以支持独立扩展和增量扩容。

## 与 WebArchiver 的相同点

- 都需要保存大量不可变或近似不可变的对象。
- 都需要把对象 key 命名、metadata、quota/accounting 和实际 payload 存储拆开。
- 都要面对小文件/小对象数量巨大时的 namespace 压力。
- 都需要让上层计算/分析系统能稳定读取历史对象，而不是依赖应用进程本地目录。

## 与 WebArchiver 的关键差异

- Ozone 是通用对象存储系统；WebArchiver 是爬取、调度、归档、AI 提取的一体化应用，不应把业务状态放进对象存储 keyspace。
- Ozone 的 OM/SCM 是独立集群组件；本仓库当前更适合先保持 storage backend 抽象（local/S3-compatible），而不是直接绑定 Ozone。
- Ozone 解决对象存储和 namespace 扩展，不解决 URL frontier、主题学习、robots policy、AI script generation。

## 对本项目的直接启发

1. Artifact key 必须稳定且可分片，不能依赖 raw URL 路径作为对象路径。建议保持 `capture_id` / digest / date shard / type 的组合 key。
2. Postgres 只保存 artifact metadata、digest、object key、size、content type、retention/deletion state；payload 永远放对象存储。
3. 面向千亿次抓取时，需要对象清单和后台校验路径：对象存在性、digest mismatch、orphan object、missing metadata、retention violation。
4. storage backend 应保持 S3-compatible profile，这样未来可以接 AWS S3、MinIO、Ozone S3 Gateway 或其他对象存储。
5. 不要把 artifact lifecycle 与 frontier hot queue 混在一个事务里。claim/attempt 是热状态；artifact finalize 是 append-only metadata + object write evidence。

## 可落地到 WebArchiver 的改进方向

- 在 `docs/schema.md` 中把 artifact metadata 与 payload object 明确分层，避免未来把 large JSON / raw body 塞进数据库。
- 为 `src/webarchiver/storage/` 增加“backend capability profile”：是否支持 object listing、multipart upload、versioning、retention lock、S3 inventory-like audit。
- 把 `storage_lifecycle` 的 deletion approval 和 object digest index 串成定期 audit report：metadata-only audit 先行，后续再扩展到 backend inventory。
- 对 WARC/WACZ artifact 使用 content digest + capture manifest 双重证据，降低重复存储和误删风险。

## 本轮落地

- 已新增 artifact storage backend capability profile contract。
- Local backend 明确标记为 development-only live listing，不适合 billion-object audit。
- S3-compatible backend 明确标记 scheduled inventory、versioning、object lock 和 lifecycle policy 均为 provider-dependent，避免把 AWS S3、MinIO、Ozone S3 Gateway、SeaweedFS S3 Gateway 的能力混为一谈。
- 新增 API `GET /api/captures/artifact-storage-backend-capability-profile` 和 CLI `webarchiver storage-audit --backend-capability-profile`，用于部署前检查当前后端是否符合十亿级 artifact 规划。
- 新增 `s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1`，以 active DB artifact references 为左侧、storage listing / future inventory manifest 为右侧，输出 missing reference/key counts 和 bounded missing key examples，用于发现对象 namespace 中缺失但数据库仍引用的 artifact；该 profile 仍不读取 payload bytes、不执行 repair/delete。

## 暂不引入的原因

- 当前开发阶段的主要瓶颈仍是 frontier correctness、learning loop 和 generated crawler workflow，不是对象存储集群本身。
- 引入 Ozone 会显著增加部署和运维复杂度；更务实的做法是保持 S3-compatible backend contract，让 Ozone 成为未来可选后端。

## 参考资料

- <https://ozone.apache.org/docs/current/>
- <https://ozone.apache.org/docs/next/core-concepts/architecture/overview/>
- <https://ozone.apache.org/docs/core-concepts/namespace/overview>
- <https://github.com/apache/ozone>
