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

## 建议优先借鉴

1. declarative manifest 作为主生成目标。
2. visual review + direct spec edit 双通路。
3. schema-first validation。
4. runtime 解释 manifest，而不是直接执行模型生成代码。

## 参考资料

- <https://github.com/airbytehq/airbyte>
- <https://docs.airbyte.com/platform/connector-development/config-based/low-code-cdk-overview>
- <https://docs.airbyte.com/platform/connector-development/connector-builder-ui/overview>

