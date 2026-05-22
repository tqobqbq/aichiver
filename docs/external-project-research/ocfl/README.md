# OCFL / Oxford Common File Layout

## 基本信息

- 类型：digital preservation object layout / fixity inventory
- 主线归属：主线 1
- 项目主页：<https://ocfl.io/>
- 规范：<https://ocfl.io/1.1/spec/>
- 维护仓库：<https://github.com/OCFL/spec>

## 为什么纳入

WebArchiver 已有 content-addressed artifact keys、WARC/WACZ export、BagIt-inspired fixity manifest plan、S3 Inventory / Ozone-style missing-object audit 和 LOCKSS-inspired preservation quorum plan。仍缺的一层是：十亿级 payload object 如何拥有长期可审计的 preservation object / inventory control plane，而不把每个 payload 都膨胀成多个 metadata sidecar 文件。OCFL 的 storage root、object root、`inventory.json`、inventory digest sidecar 和 versioned content model，适合作为 preservation layout vocabulary。

## 公开资料里的实现框架细节

- OCFL storage root 用 conformance declaration 标明 root 遵循的 OCFL 版本，例如 `0=ocfl_1.1`。
- OCFL object root 内有 `inventory.json`，记录对象版本、manifest、state、digest algorithm 和 object metadata。
- OCFL 要求 inventory digest sidecar；规范常见示例使用 `inventory.json.sha512`。
- OCFL object version directory 用 `v1`、`v2` 等版本目录承载 content path，inventory 负责说明每个版本状态。
- OCFL 关注 preservation object 的 layout、fixity 和 update rules，不定义网页 replay、CDX service、crawler scheduling 或访问控制。

## 与 WebArchiver 的相同点

- 都需要 immutable payload identity、digest-based fixity 和可审计 inventory。
- 都需要把 payload bytes 与 metadata / inventory evidence 分开。
- 都适合让 deletion、missing-reference audit 和 fixity plan 先消费 metadata，而不是在 operator endpoint 返回 payload bytes、raw URL 或 artifact paths。

## 与 WebArchiver 的关键差异

- OCFL 是完整 object layout specification；WebArchiver 当前仍是应用内 content-addressed artifact store 和对象存储 backend 抽象。
- WebArchiver 不应声称每个 payload object 都是 OCFL object。十亿个 payload 若每个都生成 object root、`inventory.json`、inventory sidecar 和 version directories，会产生巨量 metadata file count。
- 本轮实现是 OCFL-inspired capacity/control-plane plan，不是 OCFL runtime writer、validator 或 per-payload OCFL object layout。
- WebArchiver 的 plan 使用 `inventory.json.sha256`，用于和项目内 sha256 artifact identity 保持一致；OCFL 规范示例常见 `inventory.json.sha512`，因此这里不能声称完全 OCFL conformance。

## 对本项目的启发

- 新增 `artifact_storage_ocfl_lifecycle_plan()`、CLI `storage-audit --ocfl-lifecycle-plan` 和 HTTP `GET /api/captures/artifact-storage-ocfl-lifecycle-plan`。
- profile 为 `ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1`。
- lifecycle model 是 `content_addressed_payload_objects_plus_sharded_ocfl_inventory_sidecars`：payload 继续使用 `get-artifacts/{sha256[0:2]}/{sha256}.html|.bin` 与 `post-artifacts/{sha256[0:2]}/{sha256}.bin`，inventory 使用 `artifact-inventory/{shard_id}/{segment_id}/inventory.json`。
- inventory policy 是 `sharded_inventory_segments_not_one_ocfl_object_per_payload`，默认按每 1,000,000 payload objects 一个 segment 估算 manifest bytes 和 `inventory.json.sha256` sidecar bytes。
- per-payload OCFL baseline 只作为对照，输出 `avoid_per_payload_ocfl_object_at_billion_scale`，避免把十亿级 payload store 做成十亿个小型 OCFL object。
- deletion safety gates 继续引用已有 reference profile、missing-reference profile、immutable write policy audit、deletion plan 和 approval status；该 plan 自身不执行删除。
- limitations 包含 `not_ocfl_runtime_writer`、`not_ocfl_validator`、`not_per_payload_ocfl_object_layout`、`payload_bytes_not_read`、`artifact_paths_not_returned` 和 `raw_urls_not_returned`。

## 建议优先借鉴

1. 使用 OCFL 的 storage root / inventory vocabulary 来描述 WebArchiver 的 artifact preservation control plane。
2. 保留 content-addressed payload key，不把每个 payload 改造成完整 OCFL object。
3. 对十亿级对象优先规划 sharded inventory segments 和 digest sidecars。
4. 后续若要接入真正 OCFL writer / validator，应单独做 package-level 或 shard-level object，而不是改写当前 capture artifact write path。

## 参考资料

- <https://ocfl.io/>
- <https://ocfl.io/1.1/spec/>
- <https://github.com/OCFL/spec>
