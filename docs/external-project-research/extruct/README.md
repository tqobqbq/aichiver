# extruct

调研日期：2026-05-22

## 基本信息

- 类型：Python embedded structured metadata extraction library
- 主线归属：主线 3
- GitHub：<https://github.com/scrapinghub/extruct>
- PyPI：<https://pypi.org/project/extruct/>

## 公开资料里的实现框架细节

- extruct 面向网页中已经嵌入的结构化数据，支持 JSON-LD、Microdata、RDFa、OpenGraph、Microformats 和 Dublin Core 等格式。
- 它的价值不在于完整浏览器自动化，而在于把网页已有的 machine-readable facts 取出来，减少从模板正文里猜字段的压力。
- 对 generated crawler 来说，这类 metadata 可以作为结构化字段、record identity、schema field provenance 和 monitoring change evidence 的低成本候选信号。

## 与 WebArchiver 的相同点

- WebArchiver 也需要优先保存有用 structured facts，而不是重复保存 header/footer/nav 等模板框架。
- Generated crawler trial result 已有 `structured_fields`、`saved_records`、`record_identity`、readability signal 和 schema validation evidence；embedded metadata 是这些证据的补充来源。
- 两者都适合输出 compact evidence：vocabulary、type、field name、count 和 hit rate，而不是 raw metadata value。

## 与 WebArchiver 的关键差异

- extruct 是 extraction library，不管理 generated script registry、trial worker、quality gate、learning backlog 或 scheduled monitoring。
- extruct 返回的 JSON-LD / RDFa / OpenGraph payload 可能包含 raw URL、title、author 或 site-specific values；WebArchiver 的 operator scorecard 不能直接回显这些 raw values。
- WebArchiver 需要把 structured metadata 作为 candidate evidence，并继续通过 schema validation、field quality expectations 和 manual promotion gate 管控。

## 已落地到 WebArchiver

- 新增 `structured_metadata_summary`，从 generated crawler trial result 的 `result.structured_metadata` / `result.embedded_metadata` / `result.extruct` 中读取 extruct-style vocabularies。
- 支持的 vocabulary buckets 包含 `json_ld`、`microdata`、`rdfa`、`opengraph`、`microformats` 和 `dublin_core`。
- 新增 `GeneratedScriptRunService.structured_metadata_scorecard()` 和 `GET /api/generated-scripts/structured-metadata-scorecard`，返回 `extruct-inspired-generated-structured-metadata-profile-v1`。
- scorecard 聚合最近 generated runs 的 structured metadata hit rate、item count、vocabulary counts、bounded type profiles 和 bounded field profiles。
- 响应只返回 type / field names 和 counts，不返回 raw metadata values、raw URL、raw title、raw author 或 page text；limitations 包含 `not_raw_metadata_store`、`not_raw_metadata_values`、`not_entity_resolution` 和 `not_schema_org_validation`。

## 对本项目的启发

1. 生成爬虫的保存策略应优先读取 embedded structured metadata，再回退到正文抽取；这通常比从模板化 HTML 里猜字段更稳定。
2. Schema field provenance 可以把 `json_ld` / `microdata` / `opengraph` 作为低成本 provenance bucket，后续用于 field quality expectations。
3. 定期监控时，metadata type / field coverage 的变化可以作为 selector drift 或 site template change 的早期信号，但不应保存 raw metadata values。

## 未做

- 还没有把 extruct 作为 runtime dependency 或在 trial worker 中自动调用。
- 还没有把 structured metadata provenance 写入 per-field validation report。
- 还没有做 schema.org 类型校验、entity resolution 或 automatic script promotion。

## 参考资料

- <https://github.com/scrapinghub/extruct>
- <https://pypi.org/project/extruct/>
