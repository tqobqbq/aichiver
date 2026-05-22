# LOCKSS

## 基本信息

- 类型：distributed digital preservation / peer-to-peer audit and repair
- 主线归属：主线 1
- 官方资料：
  - How LOCKSS Works：<https://www.lockss.org/use-lockss/how-lockss-works>
  - LOCKSS Network Introduction：<https://lockss.github.io/administrators/admin/introduction.html>
  - LOCKSS Software：<https://www.lockss.org/about/software>

## 为什么纳入

WebArchiver 的类 Wayback Machine 主线不能只解决“保存一次”和“能回放”。十亿级 artifact objects 长期保存时，单副本 object store、单次 fixity sample 或单个 WACZ package manifest 都不足以解释长期可恢复性。LOCKSS 的核心启发是：多个独立节点保存副本，系统定期比较副本，发现损坏或丢失后从其他副本修复，并把 access policy 和 preservation policy 分开。

## 公开资料里的实现框架细节

- LOCKSS 把保存目标组织为 Archival Unit，用于管理内容范围和 preservation status。
- LOCKSS preservation network 是一组节点，节点共同使用 audit and repair protocol 保存内容。
- ingest 后，LOCKSS 系统会定期协商比较副本，判断内容是否损坏或丢失，并可以从其他节点安排 repair。
- repair 需要达到 consensus thresholds，避免错误节点伪造比较结果或未经授权修复。
- LOCKSS 还区分 preservation 与 delivery/access；保存网络可以是 dark 或 gray，访问策略由社区决定。

## 与 WebArchiver 的相同点

- 都需要长期保存网页/对象证据，并且需要证明 payload 未损坏。
- 都需要把保存状态、fixity evidence 和 access/replay delivery 分层。
- 都适合用 compact digest / manifest evidence 表达长期健康，而不是在诊断面返回 raw URL 或 payload bytes。

## 与 WebArchiver 的关键差异

- LOCKSS 是完整分布式 preservation network；WebArchiver 当前只是单仓库应用和对象存储抽象。
- LOCKSS 的 poll / repair protocol 是运行时协议；本轮 WebArchiver 只新增 capacity plan，不实现 peer-to-peer poller、replicator 或 repair executor。
- WebArchiver 的 WARC/WACZ export、payload digest index、artifact storage audit 仍保持独立；LOCKSS-inspired plan 只补长期多副本 preservation sizing。

## 对本项目的启发

- 新增 `capture_preservation_replica_quorum_plan()` 和 `GET /api/captures/preservation-replica-quorum-plan`。
- profile 为 `lockss-inspired-payload-preservation-replica-quorum-plan-v1`，按 payload object count、average payload bytes、replica count、tolerated unavailable replicas、quorum audit interval、audit row bytes、repair candidate rate 和 shard count 估算：
  - single-replica 与 replicated payload capacity。
  - available replica count、quorum replica count 和 quorum margin。
  - daily audited object count、daily quorum digest reads、payload read bytes 和 compact audit manifest bytes。
  - bounded repair queue rows / bytes。
  - audit-day + digest-prefix shard sizing。
- `fixity_boundaries` 声明 sha256、bounded quorum audit window、operator-reviewed repair candidates、BagIt manifest compatibility 和 WARC export 仍需重新计算 `WARC-Payload-Digest`。
- limitations 包含 `not_runtime_replicator`、`not_runtime_quorum_protocol`、`not_lockss_poll_daemon`、`not_repair_execution`、`not_storage_inventory_reader`、`not_warc_writer` 和 `not_wacz_builder`。

## 建议优先借鉴

1. 先把 payload preservation 从“单对象 fixity sample”提升为“多副本 quorum audit plan”。
2. repair 只进入 bounded queue / operator review，不直接在诊断 endpoint 自动修复对象。
3. 将 access/replay policy 与 preservation quorum policy 分离，避免 replay 可用性被误认为长期保存完整性。
4. 继续保留 WARC/WACZ export-time digest recomputation，避免长期 quorum manifest 替代导出校验。

## 参考资料

- <https://www.lockss.org/use-lockss/how-lockss-works>
- <https://lockss.github.io/administrators/admin/introduction.html>
- <https://www.lockss.org/about/software>
