# MarkItDown (Microsoft)

## 基本信息

- 类型：HTML/PDF/DOCX/PPTX/image/audio -> Markdown converter
- 主线归属：主线 1（archive interpretation）+ 主线 3（AI extraction normalization）
- 官网：<https://github.com/microsoft/markitdown>

## 为什么纳入

WebArchiver 的 generated script 当前可以输出任意 schema 的结构化 fields。但是不同站点抽取出的 "标题/正文/作者/发布时间" 长尾不一致，AI 又要做二次理解。MarkItDown 给出另一条路线：

- 不为每个站点定义独立 schema，而是统一转成 Markdown，把结构（heading hierarchy、列表、表格）保留在文本里
- LLM 消费 Markdown 比消费 HTML/任意 schema 更稳定（token 效率高、结构信号强）
- 一份 Markdown adapter per 资产类型（HTML/PDF/DOCX/PPTX/IMG OCR/Audio ASR），不是 per 站点

这与 WebArchiver "AI 决定保存什么" 的目标兼容：generated script 可以选择 "保存 Markdown 形式的 useful content" 而不是定义私有 schema 表。

## 可借鉴点

- **Single target format**：所有输入 -> Markdown。WebArchiver 当前是 `extraction_schema` 字段表 + 可选 raw response artifact；增加一个 `markdown_render` 输出作为人类/LLM 可读的统一表示。
- **Plugin-style converter**：MarkItDown 内部按 MIME 路由到不同 converter。WebArchiver 的 `readable_text.py` 可以扩展为 plugin-style：HTML 走 trafilatura/readability，PDF 走 PyMuPDF + table extraction，image 走 OCR。
- **OCR / ASR 默认集成**：用 Azure Document Intelligence / Whisper 处理非文本资源。这给 capture 中的图片、PDF、音频提供了一致 fallback。
- **OOXML 结构保留**：表格、列表层级、heading 层级转成 Markdown 等价物，而不是 flatten 成纯文本。

## 与 WebArchiver 的差异

- MarkItDown 是 batch CLI，不是流式 API；引入 WebArchiver 后需要包成 `markdown_render(capture_id)` 接口。
- MarkItDown 不做 boilerplate removal；它假设输入已经是 clean content。WebArchiver 应该先用 Trafilatura/Readability 提取 main content，再交给 MarkItDown 转 Markdown。
- MarkItDown OCR / ASR 走 Azure；本地 fallback 需要 Tesseract / Whisper。

## 本轮落地

- 写入 `docs/external-project-research/markitdown/README.md`。
- 不在本轮引入 MarkItDown 作为依赖。
- 在 `extract/schemas.py` 后续 design 时，考虑增加 `markdown_render` 作为 first-class 输出形态，与 typed schema fields 并存。

## 后续建议

1. 给 `capture_manifest` 增加 `markdown_render` 字段：从 readable text + 保留的 heading 层级生成简洁 Markdown，作为 LLM-friendly interpretation 层。
2. 评估把 PDF/image OCR/audio ASR 作为 capture plugin 接入；先以最小 PDF 文本抽取 (PyMuPDF) 为切入点。
3. Generated Spec v1 增加 `save_policy.target_format = markdown` 选项，AI 可以选择把 useful content 落盘为 Markdown 而不是字段表。

## 参考资料

- <https://github.com/microsoft/markitdown>
- <https://github.com/microsoft/markitdown/blob/main/packages/markitdown/README.md>
