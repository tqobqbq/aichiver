# Singer Spec

调研日期：2026-05-20

## 可借鉴点

Singer 把抽取任务拆成 tap / target 的流式协议，核心输出围绕 schema、record 和 state message。对 WebArchiver 当前目标有用的部分不是实现 Singer runtime，而是借鉴 record identity 和增量进度边界：

- `primary key`：用于说明一条业务记录的稳定身份字段。
- `replication key`：用于说明增量同步的 cursor 字段。
- `STATE`：用于在同步之间携带 cursor / progress，而不是把所有历史记录重新比较一遍。

## WebArchiver 对应决策

WebArchiver 的 generated spec path 已能暴露 `record_identity.key_fields` 和 `record_identity.incremental_cursor_field`。generated run 列表/详情现在会从 evaluation trial results 的 `saved_records` / `records` / `structured_fields` / `fields` 派生 `saved_information_summary.saved_record_count`、`structured_field_count` 和 `record_identity_evidence`；frontier attempt 也会把这些信号压缩成同一 `saved_information_summary.record_identity_evidence`，profile 为 `airbyte-singer-inspired-saved-record-identity-v1`。

该 evidence 会对 key-field payload 或 compact record payload 生成 bounded SHA-256 identity digest，并对 cursor value 只保存 digest。scorecard 再用 `saved_identity_evidence_hit_rate` 和 `mean_saved_identity_digest_count` 汇总最近 attempts 的 saved-record identity 覆盖度。

## 边界

- 不保存 raw record value。
- 不建立 entity store。
- 不把 cursor digest 当作可逆字段值。
- `not_deduplication_decision`：该 evidence 只说明 generated/script result 能否提供稳定记录身份，不直接决定 frontier 去重、搜索去重或实体合并。
