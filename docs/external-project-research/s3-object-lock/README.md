# S3 Object Lock / MinIO Object Retention research note

调研日期：2026-05-22

## 外部模型

AWS S3 Object Lock 用于防止对象在固定时间内或无限期被删除或覆盖，并以 WORM（Write Once Read Many）语义作为核心保护模型。官方文档把保护机制拆成两类：retention period 和 legal hold；retention mode 包含 governance 和 compliance 两种模式。参考：

- https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html

MinIO / AIStor 的 Object Locking（Object Retention）同样把 versioned object 的删除保护建模为 WORM immutability，支持 duration-based retention 与 indefinite legal hold retention。参考：

- https://min.io/docs/minio/linux/administration/object-management/object-retention.html

## WebArchiver 映射

WebArchiver 当前不应把 object storage 配置写入应用代码。更合适的边界是只读 readiness profile：

- 后端能力来自 `artifact_storage_backend_capability_profile().retention`，尤其是 `backend_retention_capabilities.object_lock_supported`。
- 应用侧保护来自 `artifact_storage_deletion_plan()`、`artifact_storage_deletion_plan_page()`、`approve_artifact_storage_deletion_plan()` 和 `artifact_storage_deletion_approval_status()`。
- 删除前最小保留期证据来自 `minimum_age_seconds` 和 `blocked_retention_keys`。
- 引用覆盖来自 `artifact_storage_reference_profile()` 的 count summary，但 readiness profile 不返回 `top_referenced_keys`。

本轮新增 `artifact_storage_object_lock_readiness_profile()` 和 `GET /api/captures/artifact-storage-object-lock-readiness-profile`，返回 `s3-object-lock-inspired-artifact-retention-readiness-profile-v1`。该 profile 借用 `s3_object_lock_retention_legal_hold`、`retention_modes`、`governance`、`compliance` 和 `legal_hold` vocabulary，但只做 metadata-only readiness evidence。

## 明确边界

这个 profile 是 operator evidence，不是 storage control plane：

- `not_object_lock_configuration`
- `not_object_lock_verification`
- `not_legal_hold_writer`
- `not_retention_policy_enforcement`
- `not_delete_execution`
- `not_storage_inventory_reader`
- `not_payload_fixity_verification`
- `payload_bytes_not_read`
- `raw_urls_not_returned`
- `artifact_paths_not_returned`

因此它不能证明 bucket 已经正确启用 object lock，也不能证明后端 WORM 合规；它只说明后端 capability profile 的声明值，以及 WebArchiver 应用侧 deletion plan / approval status / minimum-age gate 是否已经具备可审计入口。
