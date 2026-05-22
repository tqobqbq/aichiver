# Amazon S3 Inventory / Batch Operations

调研日期：2026-05-21

## 关注点

Amazon S3 Inventory 提供按 daily / weekly cadence 生成对象元数据清单的机制，输出可以是 CSV、ORC 或 Parquet；S3 Batch Operations 可以使用 inventory report 作为 manifest 来对大批对象执行受控任务。对 WebArchiver 来说，这个模式适合十亿级 artifact object 的离线审计：不要把所有维护任务都建在同步 `ListObjectsV2` / live listing 上，而是把对象清单作为冷路径输入，再和 DB 中 active artifact references 做离线 join。

## 可借鉴点

- inventory report 是 scheduled object metadata snapshot，适合 bucket 级对象盘点、storage class / size / key shape 审计、orphan candidate 预计算。
- Parquet / ORC 比 CSV 更适合大规模 scan 和列裁剪；WebArchiver 的诊断默认把 Parquet 作为 preferred format。
- Batch Operations 可以消费 inventory manifest，但 WebArchiver 不能把 inventory 直接等同于删除授权；删除仍应先生成 join output、绑定 plan digest，并经过 approval ledger。
- inventory snapshot 有滞后和周期边界，不能替代 capture commit path 的同步写入、也不能证明 payload bytes 与 digest 一致。

## 已落地到 WebArchiver

- 新增 `artifact_storage_inventory_audit_plan()`，返回 `s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1`。
- 该 plan 估算 expected object count、average key bytes、inventory row bytes、inventory scan bytes、per-shard object count，并声明 required inventory fields：bucket、key、size、last modified、etag/checksum 和 storage class。
- `offline_audit_join` 明确左侧为 inventory manifest keys，右侧为 active artifact storage paths，join key 为 storage key，输出 orphan candidate keys、malformed content-addressed keys、digest path mismatch candidates 和 duplicate storage path references。
- `batch_operation_manifest_policy` 明确 delete manifest 只能来自 approved inventory join output，必须绑定 deletion plan digest 和 latest approval，不能直接从 inventory 执行删除。
- 新增 HTTP `GET /api/captures/artifact-storage-inventory-audit-plan` 和 CLI `storage-audit --inventory-audit-plan`，作为 operator / 维护服务的 capacity diagnostic。
- 新增 `artifact_storage_missing_reference_profile()`、HTTP `GET /api/captures/artifact-storage-missing-reference-profile` 和 CLI `storage-audit --missing-reference-profile`，把 active DB artifact references 左连接到当前 storage listing，先落地 inventory-style missing-object audit shape；它只返回 key/count metadata，不读取 payload bytes、不执行修复或删除。

## 未做

- 还没有 runtime inventory reader、manifest parser、Parquet/ORC scan job 或 Batch Operations executor。
- 当前 plan 不替代 paged live audit，也不是跨页一致 snapshot 的实际验证结果。
- 当前仍不做 payload byte compare、object lock verification 或自动引用计数 GC。

## 参考

- Amazon S3 Inventory: https://docs.aws.amazon.com/AmazonS3/latest/userguide/storage-inventory.html
- Amazon S3 Batch Operations with S3 Inventory: https://docs.aws.amazon.com/AmazonS3/latest/userguide/batch-ops-create-job.html
