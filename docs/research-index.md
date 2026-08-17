# 研究与历史结论索引

历史设计、外部研究和逐轮评测正文不具有规范效力。仍有效的产品决定已经迁入领域契约；过程细节从 Git 历史检索，不在现行文档中叠加“取代注”。

## 当前权威入口

- GET sweep 运行语义：`docs/g2-topic-frontier-loop.md`
- 可选 template-tree codec 算法：`docs/template-tree-codec-contract-reference.md`
- 脚本与主动计划：`docs/script-authoring.md`、`docs/script-runtime.md`
- Site-AI validation、审核与发布：`docs/architecture.md`、`docs/security.md`、`docs/rollout.md`
- Site-AI package-only 与零强制持久化目标：`docs/site-ai-package-storage-simplification-plan.md`
- 真正未实现或待决定事项：`docs/open-questions.md`

## 已移除的实验链

候选 URL 规则评分、概率准入、DOM 链接 scorer 和 WebKB frontier replay 已没有生产入口；对应实验实现、测试和逐轮说明已删除。在线模型文件格式与离线主题词挖掘仍由各自的生产模块和契约维护。

## Site-AI 与 Codec 研究结论

- Site-AI 只使用通用 prompt；主题是结构化输入，不使用站点 `mission`，代理地址不向模型暴露。
- LLM 可以决定不创建 package；这不产生 package row，并与人工拒绝一个已创建 candidate 区分。
- Site-AI 普通 fetch 默认只在内存中处理，不自动创建 URL/capture/Artifact/record/provenance；package 可以显式写表、保存 archive capture/Artifact，或什么都不保存。
- codec 对漂移零容忍；离线审查应获得完整可用证据，但不强制用 batch Artifact 或统一 indirection 搬运记录。
- 多形态使用统一 one-of，关系执行必须确定；induce/derive 代码不提出价值判断。

## 可复现 Benchmark

- `docs/g2-dataset-benchmark.md`
- `docs/g2-readable-text-benchmark.md`

`docs/2026-07-28-site-ai-real-generation-current-log.md` 是保留的历史真实评测日志，不是产品约束。
