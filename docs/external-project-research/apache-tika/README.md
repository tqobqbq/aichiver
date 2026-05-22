# Apache Tika

## 基本信息

- 类型：内容检测、文本抽取和 metadata extraction toolkit
- 主线归属：主线 1 和主线 3，同时影响搜索索引质量
- 官网：<https://tika.apache.org/>
- GitHub：<https://github.com/apache/tika>
- 官方文档：<https://tika.apache.org/3.2.1/>

## 为什么纳入

- Tika 是通用文档解析生态里的高质量参考，长期用于从多格式文档中抽取 text、metadata 和 content type。
- WebArchiver 当前主要处理网页 HTML artifact，但搜索索引、WET-like 派生文本和 AI trial review 最终都需要更完整的 metadata extraction 边界。

## 公开资料里的实现框架细节

- Tika 的核心能力包括：
  - content type detection
  - text extraction
  - metadata extraction
  - language detection
  - parser / detector 可配置
- metadata 不是附属信息，而是和正文抽取并列的输出面。
- Tika 还提供 server / app / parser API 等多种集成方式，适合后续作为可选 runtime extractor。

## 与 WebArchiver 的相同点

- 都需要把原始 artifact 转成可搜索、可审查、可再解释的派生文本。
- 都需要保留 metadata lineage，避免派生文本变成不可解释的黑箱。
- 都需要区分“原始保存证据”和“搜索/AI 使用的派生解释”。

## 与 WebArchiver 的关键差异

- Tika 是通用文档解析工具，不是网页归档、replay 或 frontier 系统。
- Tika 不解决主题爬取、AI 生成站点爬虫治理或 route package 晋升。
- WebArchiver 当前先做轻量 HTML fallback；完整 Tika 接入应作为后续可选 extractor，而不是替换原始 artifact。

## 对本项目的启发

- readable-text fallback 不应只输出正文文本，也应逐步保留稳定 metadata。
- 搜索索引和 generated-script trial review 应能看到语言、标题、描述、作者、发布时间等派生字段。
- metadata extraction 需要版本化 descriptor，后续切换到 Tika / trafilatura / readability 等正式 extractor 时能区分来源。

## 本轮已借鉴

- `readability_signal.derived_metadata.language` 现在会从 HTML `lang`、`meta http-equiv=content-language`、`meta name=language` / `dc.language` 和 `og:locale` 中保守提取语言标签。
- `READABLE_TEXT_EXTRACTION_DESCRIPTOR.version` 升级为 `2026-05-20.1`，`template_noise_policy` 标明 basic meta、language extraction、readable-text hash 和 near-duplicate readable-text fingerprint。
- 这仍不是完整 Apache Tika runtime；只是先把 Tika 式 text + metadata extraction 边界落实到现有 HTML fallback 证据里。

## 建议优先借鉴

1. 将正文抽取和 metadata extraction 都作为派生 artifact descriptor。
2. 后续增加可选 Tika backend，用于 HTML 之外的 PDF、Office、WARC payload 等内容。
3. 搜索索引保留 extractor name/version 和 metadata 字段来源。

## 参考资料

- <https://tika.apache.org/>
- <https://github.com/apache/tika>
- <https://tika.apache.org/3.2.1/configuring.html>
- <https://tika.apache.org/2.1.0/detection.html>
