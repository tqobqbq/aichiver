# 研究与历史结论索引

历史设计、外部研究和逐轮评测正文不具有规范效力。仍有效的产品决定已经迁入 `docs/requirements-and-framework.md`、`docs/review-decisions.md` 和领域契约；过程细节从 Git 历史检索，不在现行文档中叠加“取代注”。

## 当前权威入口

- 候选发现与静态结构型页面文本学习：`docs/candidate-discovery-learning1.md`
- GET sweep 运行语义：`docs/g2-topic-frontier-loop.md`
- 可选 template-tree codec 算法：`docs/template-tree-codec-contract-reference.md`
- 脚本与主动计划：`docs/script-authoring.md`、`docs/script-runtime.md`
- Site-AI validation、审核与发布：`docs/architecture.md`、`docs/security.md`、`docs/rollout.md`
- Site-AI package-only 与零强制持久化目标：`docs/site-ai-package-storage-simplification-plan.md`
- 真正未实现或待决定事项：`docs/open-questions.md`

## 链接发现研究结论

已采纳并落地：

- hard gate、规则分和概率带准入；已准入 URL 按 id sweep，不做 best-first 排序。
- `relevance_score` 与 `discovery_score` 两类规则信号。
- hashed FTRL 使用静态结构型 anchor/context 文本和有限 DOM 结构；`head/script/style/noscript/template` 不贡献文本，不判断 CSS、`hidden`、`aria-hidden` 或 computed style。带这些属性的 `<a>` 正常参与抽取；权重保存为单一 WAFT 文件。
- 每页至多一条 fast-feedback 样本，以及有界 `quality_factor` / `hub_credit` reward。
- 离线主题词挖掘和人工审批；运行时不调用 per-page LLM。
- 不保存 source-target 边、全量 outlink 或独立执行队列表。

明确否决或删除：

- URL、host、path、query、document title、aria 等不可见属性特征。
- 持久 best-first 队列、scorer-version 表和外部在线学习依赖栈。
- 页面正文签名、SimHash、duplicate reward 和相似内容唯一索引。
- 运行时 LLM 仲裁与代码自动提出 volatile/derive/one-of 等价值判断。

仍未实现的 bridge value、trap 检测、recrawl signals 和 deterministic replay trace 只在 `docs/open-questions.md` 保留一次。

## Site-AI 与 Codec 研究结论

- Site-AI 只使用通用 prompt；主题是结构化输入，不使用站点 `mission`，代理地址不向模型暴露。
- LLM 可以决定不创建 package；这不产生 package row，并与人工拒绝一个已创建 candidate 区分。
- Site-AI 普通 fetch 默认只在内存中处理，不自动创建 URL/capture/Artifact/record/provenance；package 可以显式写表、保存 archive capture/Artifact，或什么都不保存。目标 schema 已删除统一 record view，不能用 locator/index 替代。
- crawler、codec、parser 和 template 只是 package 内部实现，不形成逐文件数据库身份、append-only
  registry 或版本 lineage；编号和配对不是平台要求。完整非零 package仍由accepted-only bare Git管理。
- codec 对漂移零容忍；离线审查应获得完整可用证据，但不强制用 batch Artifact 或统一 indirection 搬运记录。
- 多形态使用统一 one-of，关系执行必须确定；induce/derive 代码不提出价值判断。

## 可复现 Benchmark

下列文档只应保留数据来源、可复现命令、当前结论和限制，不保存逐轮施工日记：

- `docs/g2-dataset-benchmark.md`
- `docs/g2-readable-text-benchmark.md`
- `docs/g2-webkb-benchmark.md`
- `docs/codec-dataset-benchmark.md`

`docs/2026-07-28-site-ai-real-generation-current-log.md` 是保留的历史真实评测日志，不是产品约束；其中模型、effort、站点、代理和归档层级仅属于对应轮次。更早的逐轮正文只从 Git 历史检索。
