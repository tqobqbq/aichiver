# Airbyte

## 基本信息

- 类型：成熟开源数据连接平台
- 主线归属：主线 3
- GitHub：<https://github.com/airbytehq/airbyte>
- 官方文档：<https://docs.airbyte.com/>
- GitHub stars：21,250（截至 2026-05-14）
- 最近活跃：`2026-05-14T05:52:45Z`

## 为什么纳入

- 它不是爬虫系统，但它公开展示了一个对 WebArchiver 非常关键的方向：
  - 不直接生成任意代码
  - 而是把 connector 先写成 declarative manifest / YAML
  - 再由受控 runtime 执行

## 公开资料里的实现框架细节

- 官方文档明确说：
  - low-code CDK 是 Python CDK 的一部分
  - 通过 connector manifest YAML 映射到实际行为实现
- 同时提供两个入口：
  - Connector Builder UI
  - 直接编辑 YAML manifest
- 文档强调可在 visual UI 和 direct YAML editing 之间切换。
- 还公开了 declarative component schema。
- 对使用者来说，真正被审核和分享的是 manifest，不是底层 runtime 代码。
- connector manifest 会把 stream、primary key、cursor / incremental state 这类同步契约显式化，而不是藏在任意代码里。

## 与 WebArchiver 的相同点

- 都需要“根据站点/API 生成专用连接逻辑”。
- 都需要让人审阅生成结果。
- 都需要在灵活性和可治理性之间找平衡。

## 与 WebArchiver 的关键差异

- Airbyte 面向 API/data connector，而不是网页归档。
- 它不涉及 replay/frontier/browser capture。
- 它的目标是 connector sync，不是 capture evidence。

## 对本项目的启发

- 这是 WebArchiver 主线 3 最关键的外部启发之一。
- 你现在的 generated script 虽然有 `extraction_schema`、capability policy、trial worker，但生成物仍主要是 Python 文件。
- 更强的方向应该是：
  - LLM 生成 declarative site manifest / route manifest / extraction manifest
  - manifest 通过 schema 校验
  - 受控 runtime 根据 manifest 执行
  - 只有少数特殊 hook 才允许进入人工编写代码
- 这会让“持续学习改进准确率”更安全，因为改的是 spec，不是随时变异的任意代码。
- 映射到 WebArchiver，`ExtractionSpec.key_fields` 应承担 record primary key 角色；新增 `incremental_cursor_field` 可声明递增 cursor，让 Generated Spec review summary 暴露 `record_identity`，便于审核一个站点特化爬虫如何避免重复保存同一实体或如何做增量更新。

## 建议优先借鉴

1. declarative manifest 作为主生成目标。
2. visual review + direct spec edit 双通路。
3. schema-first validation。
4. runtime 解释 manifest，而不是直接执行模型生成代码。
5. stream primary key / cursor / state 明确进入 review summary。

## 本轮映射到 WebArchiver 的改动

- `GeneratedSpecV1.extraction_spec` 新增 `incremental_cursor_field`。
- `incremental_cursor_field` 必须引用已声明字段，避免生成模型写出不存在的 cursor。
- `review_summary()` 会在存在 cursor 时输出 `record_identity`，包含 `key_fields` 和 `incremental_cursor_field`。
- 编译到 legacy script plan 的 `extraction_schema` 会保留 `incremental_cursor_field`，供后续 trial scoring、去重或增量同步策略使用。
- `POST /api/generated-scripts` 可用 JSON boolean `use_generated_spec` 显式请求 Generated Spec trial path，非 boolean 会在 workflow 前返回 `400`；`GeneratedScriptWorkflow.create_and_optionally_trial(use_generated_spec=True)` 会把 provider 返回的 `comparable_spec` 持久化为 `generation_json.generated_spec_comparable`。
- generated run 列表和详情会输出 `generated_spec_manifest_summary.profile=airbyte-inspired-generated-spec-manifest-summary-v1`，包含 `record_identity`、`workflow_graph`、route/capability 摘要、`comparable_spec_available` / `review_summary_available`，并对 canonical JSON 形式的 comparable spec 计算稳定 `manifest_hash`。
- generated run 的 `saved_information_summary` 也会输出 Airbyte/Singer-inspired compact record identity evidence：只保存 bounded identity digest、field names、digest count、truncation flag 和 cursor value digest，不保存 raw record value，便于后续 frontier scorecard 统计 saved identity 覆盖度。
- 该摘要是 Airbyte-style manifest review surface：operator 可以先比较 declarative manifest hash 和 review summary，再打开完整 `generated_spec` 或 fallback Python 脚本。它仍不是 route-package-native runtime、activation state 或独立 persisted spec review event。

## 参考资料

- <https://github.com/airbytehq/airbyte>
- <https://docs.airbyte.com/platform/connector-development/config-based/low-code-cdk-overview>
- <https://docs.airbyte.com/platform/connector-development/connector-builder-ui/overview>
