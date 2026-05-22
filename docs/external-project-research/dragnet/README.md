# Dragnet

## 基本信息

- 类型：开源网页正文 / comments 抽取与 boilerplate removal 项目
- 主线归属：主线 3，兼顾主线 2 的搜索去重和主线 1 的派生 WET-like 文本层
- GitHub：<https://github.com/dragnet-org/dragnet>
- 论文：Dragnet: What are the contents of a web page?
- 项目定位：把网页切成文本块，用机器学习模型判断 main content、comments 和 boilerplate，而不是把整页 HTML 当作有用内容

## 公开资料里的实现框架细节

- Dragnet 把 HTML 内容抽取建模为 block-level classification。
- 它区分正文、评论和模板/boilerplate，适合构造更干净的 NLP、搜索和信息抽取输入。
- 项目运行时依赖较重，例如 lxml、numpy、scikit-learn 和预训练模型；它不是 crawler、frontier、WARC 或 replay runtime。
- 它的核心启发是：有用信息判断应落在 derived content layer，而不是 raw artifact hash 或整页模板。

## 与 WebArchiver 的相同点

- 都需要避免导航、页脚、推荐、广告、评论等模板文本污染搜索索引和 AI trial。
- 都需要把原始归档证据与派生正文/结构化抽取结果分开。
- 都需要可审计的抽取版本，方便回放、搜索、benchmark 和后续模型改进复现。

## 与 WebArchiver 的关键差异

- Dragnet 是抽取库；WebArchiver 还要处理 capture、replay、frontier、topic learning、generated-script governance 和存储格式。
- Dragnet 依赖训练模型和较重 Python 依赖；WebArchiver 当前默认 fallback 保持标准库、保守、高可部署性。
- WebArchiver 的“只保存有用信息”最终要绑定脚本 schema、字段 provenance、benchmark expectation 和长期去重，而不是只输出正文文本。

## 对本项目的启发

- raw artifact `content_hash` 只能识别字节级重复，遇到模板变化但正文相同的页面会失效。
- readable-text fallback 应提供 compact useful-content signature，作为后续 generated-script trial、search dedupe、WET-like 派生文本和实体级保存策略的共同证据。
- 该 signature 应记录 extractor/profile/version/source，明确它是派生文本指纹，不是原始归档证据，也不是完整 Dragnet runtime。
- near duplicate evidence 应和 exact useful-content digest 分层：前者帮助 reviewer/learner 发现轻微改写正文，后者才适合当前自动 dedupe。

## 本轮已借鉴

- `readability_signal.useful_text_signature` 现在记录 `profile=dragnet-inspired-readable-content-signature-v1`、`algorithm=sha256`、`source=readable_text_preview`、normalized readable text length 和 digest。
- `readability_signal.near_duplicate_signature` 现在记录 `profile=simhash-inspired-readable-near-duplicate-signature-v1`、`algorithm=simhash64-token-frequency` 和 64-bit fingerprint evidence，用于标记近似重复正文候选。
- `READABLE_TEXT_EXTRACTION_DESCRIPTOR.version` 升级为 `2026-05-20.1`，`template_noise_policy` 标明会对 readable text 生成 compact hash 和 near-duplicate fingerprint。
- Search dedupe 在有 `useful_text_signature.digest` 时优先用它分组；没有该字段时仍回退到 raw artifact `content_hash`，避免破坏旧索引。
- `near_duplicate_signature` 带有 `near_duplicate_evidence_only` 和 `not_deduplication_decision` limitations；当前不会替代 `useful_text_signature.digest` 或 raw artifact `content_hash`。
- Generated-script benchmark 的 `quality_expectations.expected_useful_text_digest` 也会比较同一 `useful_text_signature.digest`，让 trial acceptance 能用 compact useful-text evidence 拒绝模板或无关正文。
- Generated run 的 `saved_information_summary.profile=generated-crawler-saved-information-summary-v1` 会汇总 useful text digest count、near-duplicate fingerprint count、readability / low-noise readable counts 和 failed quality metrics；若 trial SimHash fingerprint 在 hamming distance 8 内，还会输出 `near_duplicate_storage_skip_advisory.profile=simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1`，作为 future storage-skip policy 的 compact review evidence。
- summary / advisory limitations 明确包含 `not_raw_text_store`、`not_template_deduplication_decision`、`not_storage_skip_decision` 和 `not_payload_delete_decision`，不复制 raw readable text，也不替代正式去重或删除决策。
- 这不是完整 block-level ML boilerplate removal，也不会替代原始 artifact hash；它只是把“有用正文相同”作为更小、更接近 AI 保存目标的派生证据。

## 建议优先借鉴

1. 继续保持标准库 fallback，但把 useful-content signature 和 near-duplicate evidence 持久写入所有 readable-text extraction metadata。
2. 后续若引入 Dragnet/trafilatura/readability-lxml 等正式 extractor，应复用同一个 signature contract 并记录 extractor profile。
3. generated-script benchmark 可以增加“同正文重复但模板变化”的 acceptance case，推动脚本保存结构化记录而不是重复保存模板页面。

## 参考资料

- <https://github.com/dragnet-org/dragnet>
- Dragnet: What are the contents of a web page?
