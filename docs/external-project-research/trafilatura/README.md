# Trafilatura

## 基本信息

- 类型：开源网页正文抽取 / boilerplate removal / metadata extraction 库
- 主线归属：主线 3，兼顾主线 1 的派生文本层和主线 2 的搜索索引质量
- GitHub：<https://github.com/adbar/trafilatura>
- 官方文档：<https://trafilatura.readthedocs.io/>
- 项目定位：从网页 HTML 中抽取主要文本、metadata、评论等，减少模板、导航和广告噪声

## 公开资料里的实现框架细节

- Trafilatura 的核心不是 crawler frontier，而是高质量正文抽取。
- 它把网页 HTML 解释为可供 NLP、搜索、归档派生文本使用的正文层。
- 项目强调 precision / recall 权衡，可根据目标选择更保守或更完整的抽取。
- 输出不只是一段纯文本，也可携带 metadata、日期、作者等结构化信息。
- 它适合作为 WET-like 派生文本生成器，而不是替代 WARC/capture 原始证据。

## 与 WebArchiver 的相同点

- 都需要从网页中提取有用信息，而不是保存或索引整页模板。
- 都需要把原始证据和派生正文分开。
- 都面对搜索索引和 AI 输入中的模板噪声问题。

## 与 WebArchiver 的关键差异

- Trafilatura 是抽取库，不负责 URL frontier、capture manifest、replay、AI 脚本治理或 DDL。
- WebArchiver 的保存决策由站点脚本/route package 决定；Trafilatura 更适合作为一个可选正文抽取工具。
- WebArchiver 还需要保留 artifact lineage，不能用正文抽取结果替代原始 capture。

## 对本项目的启发

- search index 和 AI trial acceptance 不应默认使用 raw HTML preview；至少要有 readable-text fallback。
- 完整 boilerplate removal 后续可以作为 capability/tool 接入，而不是散落在业务逻辑里。
- WET-like 派生文本应该可重建、可版本化，并与 WARC/capture manifest 分开。
- 对 AI 生成脚本来说，“保存有用信息”应包含可审计的 template noise reduction 证据。
- 本轮的 fallback 只新增 `derived_metadata.document_title` 和 `derived_metadata.leading_heading` 标题候选，保持 raw capture 与派生正文/metadata 的边界清晰。

## 建议优先借鉴

1. 给 search indexing 增加轻量 readable text fallback，先去掉明显的 script/style/nav/header/footer 噪声。
2. 后续引入正式正文抽取工具时，把 extractor 名称和版本写入 WET/search metadata。
3. 把正文抽取质量纳入 generated script trial scoring，而不是只看运行是否成功。

## 参考资料

- <https://github.com/adbar/trafilatura>
- <https://trafilatura.readthedocs.io/>
