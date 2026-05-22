# readability-lxml

## 基本信息

- 类型：Python article readability / main body extraction library
- 主线归属：主线 3，兼顾主线 1 的派生文本层和主线 2 的搜索索引质量
- PyPI：<https://pypi.org/project/readability-lxml/>
- Homepage：<https://github.com/buriy/python-readability>
- 当前状态：PyPI 最新版本 `0.8.4.1`，发布于 2025-05-03，支持 Python 3.8-3.13（截至 2026-05-17 查询）

## 公开资料里的实现框架细节

- 项目描述为从 HTML document 中抽取并清理 main body text 和 title。
- Python API 使用 `readability.Document`，可调用 `title()` 和 `summary()`。
- 项目是 Readability 系列算法的 Python/lxml 生态实现。
- 它适合 Python 侧快速正文抽取，但仍然是正文解释层，不是原始归档证据或 replay runtime。

## 与 WebArchiver 的相同点

- 都需要把 raw HTML 转成更适合搜索和 AI 输入的正文。
- 都需要抽取 title / main body 这类基础结构化信息。
- 都需要在正文抽取失败时保留原始证据，避免把派生文本当成唯一事实。

## 与 WebArchiver 的关键差异

- readability-lxml 依赖 lxml 和 Readability 风格算法；WebArchiver 当前 fallback 是标准库实现，部署面更轻。
- readability-lxml 输出偏 article summary；WebArchiver 的站点脚本还可能保存非文章型结构化数据，例如商品、论坛、列表、API 响应。
- WebArchiver 需要把抽取器版本、输入来源和 fallback 策略记录到 search/WET metadata。

## 对本项目的启发

- 未来可以把 readability-lxml 作为 Python optional extractor，用于文章型页面的正式正文抽取。
- 当前 fallback 仍应保守，只排除高置信模板噪声，不做 aggressive subtree 选择。
- `readable_text_extraction` descriptor 应继续保留 extractor、version、input 和 noise policy，为后续替换成 readability-lxml/trafilatura/jusText 留接口。
- 本轮先落地轻量 `derived_metadata.document_title` 和 `derived_metadata.leading_heading`，对应 readability-lxml 的 title / main body metadata 方向，但仍只是标准库 fallback 的标题候选 evidence。

## 建议优先借鉴

1. 将正文抽取保持为可替换 extractor 边界。
2. 给 fallback 增加少量高置信 negative class/id/role 规则。
3. 后续把 title / summary / text length 扩展为正式 extractor metadata 和 AI trial quality score。

## 参考资料

- <https://pypi.org/project/readability-lxml/>
- <https://github.com/buriy/python-readability>
