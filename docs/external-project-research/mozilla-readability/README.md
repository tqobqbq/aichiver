# Mozilla Readability

## 基本信息

- 类型：JavaScript article extraction / reader mode content extraction library
- 主线归属：主线 3，兼顾主线 1 的派生文本层和主线 2 的搜索索引质量
- GitHub：<https://github.com/mozilla/readability>
- npm：<https://www.npmjs.com/package/@mozilla/readability>
- 项目定位：Firefox Reader View 使用的独立 Readability library，用 DOM document 提取主要文章内容、正文文本和 metadata

## 公开资料里的实现框架细节

- 核心 API 是 `new Readability(document, options).parse()`。
- `parse()` 返回 article 对象，包含 `title`、`content`、`textContent`、`length`、`excerpt`、`byline`、`siteName`、`lang` 和 `publishedTime` 等字段。
- `isProbablyReaderable()` 是快速预检查，用于避免对明显不适合 reader mode 的页面运行完整抽取。
- Node.js 使用时需要外部 DOM 实现，例如 jsdom；官方文档提醒对不可信输入的输出使用 sanitizer。
- Readability 不是 crawler、frontier 或归档格式，它是正文提取和 reader-mode 解释层。

## 与 WebArchiver 的相同点

- 都需要把原始 HTML 和“可读正文”分开，避免搜索、AI 输入和派生文本层被模板噪声污染。
- 都需要保留 title、正文文本、excerpt、作者/站点/发布时间这类可审查的派生 metadata。
- 都需要把抽取器行为视为可版本化解释，而不是原始归档证据本身。

## 与 WebArchiver 的关键差异

- Mozilla Readability 运行在 DOM/JS 生态里；WebArchiver 当前正文 fallback 是 Python 标准库 `HTMLParser` 的保守实现。
- Readability 会选择主要内容 subtree；WebArchiver 当前只做轻量标签过滤和文本拼接。
- WebArchiver 还要把正文抽取结果连接到 capture manifest、WET readiness、search index、AI generated script trial 和保存策略审查。

## 对本项目的启发

- `readable_text.py` 不应长期只按 tag 跳过模板；应逐步引入 class/id/role 等负面线索，例如 sidebar、related、comment、ad、share、promo。
- 未来正式 extractor 可以输出 `title`、`excerpt`、`byline`、`siteName`、`publishedTime`，但现阶段应先保持轻量 fallback 可解释。
- 对不可信 HTML 的 reader output 不能直接当安全 HTML 渲染；WebArchiver 当前只把纯文本进入搜索索引，这个边界应保留。
- 正式接入前，search index 与 WET readiness 应继续记录 extractor name/version，确保正文派生可重建。
- 本轮已借鉴 `isProbablyReaderable()` 思路，在 `readable_text.py` 增加低成本 `readability_signal`，输出 `is_probably_readable`、文本长度、段落数、内容块数、分数、`template_noise_text_length`、`template_noise_ratio` 和可选正文派生指纹；该信号进入 `indexed_fields_json.readable_text_extraction.readability_signal`，用于搜索信心、正文级去重和后续 AI trial acceptance 参考。
- 本轮也先把 `title` / leading heading 的方向做成轻量 `derived_metadata.document_title` 和 `derived_metadata.leading_heading`，只记录可审计标题候选，不把 fallback 伪装成完整 Reader View article extraction。
- 同一信号也已进入 generated-script benchmark quality gate：`quality_expectations.require_probably_readable`、`quality_expectations.min_readability_score`、`quality_expectations.max_template_noise_ratio` 和 `quality_expectations.expected_useful_text_digest` 会读取 trial result 的 `readability_signal`，避免只抓到导航/模板文本、模板噪声比例过高或 useful text digest 不匹配的 successful trial 自动通过。

## 建议优先借鉴

1. 保留轻量 fallback，但把模板噪声策略从 tag-only 扩展到 attribute-aware。
2. 将 `is_probably_readable` 风格的低成本质量信号保留为可审计 metadata，而不是把它当作完整正文抽取成功证明。
3. 正式 extractor 输出应进入 derived metadata，而不是替代 capture artifact。

## 参考资料

- <https://github.com/mozilla/readability>
- <https://www.npmjs.com/package/@mozilla/readability>
