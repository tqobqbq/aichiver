# Outlines

## 基本信息

- 类型：开源 structured generation / constrained decoding library
- 主线归属：主线 3
- GitHub：<https://github.com/dottxt-ai/outlines>
- 官方文档：<https://dottxt-ai.github.io/outlines/latest/>
- GitHub stars：13.8k（截至 2026-05-17）

## 为什么纳入

- Outlines 不是 crawler，但它直接对应 WebArchiver 主线 3 的一个关键风险：AI 生成站点 spec 时，如果只靠 prompt 后验解析，结构化输出仍可能漂移。
- 它把“生成后解析/修补”前移成“生成过程中约束输出”，适合给 Generated Spec v1、后续 route/extraction/action IR 和 benchmark rubric 定边界。

## 公开资料里的实现框架细节

- 官方文档强调 structured outputs are guaranteed during generation，而不是生成后再靠 fragile parsing 修正。
- 输出类型可以由 Python type、Pydantic model、JSON Schema、regular expressions 或 context-free grammars 表达。
- 支持多种推理后端和 API，包括 OpenAI、Anthropic、Gemini、Ollama、Transformers、vLLM、TGI、SGLang 等。
- README 和文档都把 schema audit 作为显式主题：检查 schema 在生成过程中的失败点、约束和 compliance rate。

## 与 WebArchiver 的相同点

- 都需要让 LLM 产出可验证、可审计的结构化对象。
- 都需要把自由文本生成收敛到 typed schema，而不是直接信任模型 prose。
- 都需要让 schema 演进成为可测试、可比较的工程资产。

## 与 WebArchiver 的关键差异

- Outlines 是 structured generation 基础设施，不提供 crawl、capture、trial worker、route package、frontier 或 replay。
- 它解决的是“输出形状可靠性”，不是字段事实正确性；WebArchiver 仍需要用 sample evidence、trial benchmark 和人工 review 判断抽取内容是否真实。

## 对本项目的启发

- Generated Spec v1 当前已用 Pydantic 做后验校验；provider prompt 现在也直接使用 `GeneratedSpecV1.model_json_schema(mode="validation")` 作为 strict JSON Schema，减少只靠松散顶层 schema 和后验修补的无效输出。
- `field_quality_expectations`、`evidence_selectors`、`browser_action`、`save_policy` 这类字段越多，越需要 schema-first generation，而不只是 prompt 中描述字段。
- Run 列表摘要应暴露 schema 约束密度，例如 `field_quality_summary`，帮助运营优先 review 具备字段证据边界的生成结果。

## 建议优先借鉴

1. 用 JSON Schema / Pydantic model 作为 Generated Spec 的生成时约束。
2. 对 Generated Spec schema 做 schema audit，记录失败字段、修复约束和合规率。
3. 对 route / extraction / action IR 分层使用不同约束：JSON Schema 负责对象结构，regex/CFG 负责路径、selector、动作词汇等局部语法。
4. 把 constrained generation 的合规率写入 generated run evidence，为后续模型/提示词学习提供质量信号。

## 参考资料

- <https://github.com/dottxt-ai/outlines>
- <https://dottxt-ai.github.io/outlines/latest/>
