# Diffbot

## 基本信息

- 类型：automatic structured extraction / web-scale entity and Knowledge Graph product
- 主线归属：主线 3，兼顾主线 2 的 entity-level change tracking
- 项目页：<https://www.diffbot.com/>
- 文档：<https://docs.diffbot.com/>

## 为什么纳入

Diffbot 的核心启发是把页面类型识别、automatic structured extraction、字段 confidence、字段 provenance 和实体级 Knowledge Graph 串成产品边界。WebArchiver 的 AI 生成爬虫如果只看字段是否非空，仍然可能把导航、模板、错误 selector 或低置信字段当成有效信息保存。

对 WebArchiver 来说，Diffbot 提醒我们：站点特化脚本不应重新定义所有抽取语义。平台应拥有 typed `extraction_schema`、page type、字段置信度阈值和字段证据要求；脚本只是在这些平台契约内提供站点适配。

## 公开资料里的实现框架细节

- Extract API 面向文章、商品、讨论、图片等类型输出结构化对象。
- 系统会做页面分类，再选择合适的抽取模型和 schema。
- 字段级 confidence 和 provenance 是判断结果是否可信的重要治理信号。
- Knowledge Graph 把网页抽取结果提升到 entity-level 数据产品，支持后续查询、去重和跨 URL 变化跟踪。

## 与 WebArchiver 的相同点

- 都需要把 raw capture 与 derived structured extraction 分层保存。
- 都需要从网页中提取可查询、可复用的结构化数据。
- 都需要在脚本或模型改进时比较字段质量，而不是只比较运行是否成功。

## 与 WebArchiver 的关键差异

- Diffbot 是托管式自动抽取和知识图谱产品；WebArchiver 是自托管的归档、frontier 和生成脚本系统。
- Diffbot 以通用模型自动抽取为主；WebArchiver 当前以 AI 生成站点特化脚本和可审查 Generated Spec 为主。
- WebArchiver 还必须保留 WARC/WACZ 归档证据、replay、topic frontier 和 benchmark trial 证据。

## 对本项目的启发

- `ExtractionField.confidence_threshold` 应进入 generated-script benchmark scoring，低于阈值的字段即使非空也不能算通过。
- `ExtractionField.provenance_selector` 应进入 benchmark scoring，要求结果提供匹配的字段证据来源。
- trial result 可以用 `field_confidences` 保存每个字段的实际 confidence，用 `field_provenance` 保存每个字段的 selector / source / evidence path。
- page-type classification 应继续作为 schema selection signal，而不是只作为 UI 标签。
- 后续 entity identity / entity resolution 可让同一内容跨 URL、分页或改版继续被追踪。

## 建议优先借鉴

1. page-type classification -> schema selection。
2. automatic structured extraction 的字段级 confidence gate。
3. provenance / evidence path 作为字段是否可信的硬约束。
4. entity-level identity 和 change tracking。

## 本轮映射到 WebArchiver 的改动

- `application/generated_benchmarks.py` 会在 `metadata.extraction_schema.fields` 声明 `confidence_threshold` 时读取 trial result 的 `field_confidences`。
- 同一 scoring path 会在字段声明 `provenance_selector` 时读取 trial result 的 `field_provenance`。
- `schema_field_expectations` 会暴露 `actual_confidence`、`confidence_passed`、`actual_provenance` 和 `provenance_passed`，让 reviewer 能区分字段缺失、低 confidence 和 provenance mismatch。
- Generated run 的 `saved_information_summary.profile=generated-crawler-saved-information-summary-v1` 会把 `schema_field_expectations` 压缩成 failed schema fields、provenance failure count 和 confidence failure count，便于列表页先定位字段证据问题；它不复制完整 provenance blob，也不是 entity resolution。

## 参考资料

- <https://www.diffbot.com/>
- <https://docs.diffbot.com/>
