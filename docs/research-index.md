# 研究与历史结论索引

历史设计、外部研究和逐轮评测正文不具有规范效力。仍有效的产品决定必须迁入领域契约；带日期的执行记录只证明对应
基线，旧方案正文优先从 Git 历史检索。为兼容既有链接而保留的重定向文件不得继续承载独立契约。

## 当前权威入口

- GET sweep 运行语义：`docs/g2-topic-frontier-loop.md`
- 可选 template-tree codec 算法：`docs/template-tree-codec-contract-reference.md`
- 脚本与主动计划：`docs/script-authoring.md`、`docs/script-runtime.md`
- Site-AI validation、审核与发布：`docs/architecture.md`、`docs/security.md`、`docs/rollout.md`
- Site-AI package/runtime 与 recovery matrix：`docs/site-ai-package-runtime-contract.md`
- 已确认但尚未落地的差距：`docs/current-state-and-architecture-debt.md`
- 代码冗余、DB-authoritative source、PackageTree退役、直接正式DB Authoring与执行顺序：
  `docs/2026-08-24-code-redundancy-audit-and-fresh-refactor-plan.md`
- 尚未批准的研究方向：`docs/open-questions.md`
- 已落地机制与 activation 边界的主线二设计：`docs/learning-link-value-and-adaptive-frontier-design.md`
- 主线二机制实施状态及尚缺 F0/rollout 证据：`docs/learning-link-value-and-adaptive-frontier-execution-plan.md`

## 已移除的实验链

旧候选 URL pipeline、DOM 链接 scorer 和 WebKB frontier replay 已没有生产入口；对应实验实现、测试和逐轮说明已删除。
当前页面/link价值、一跳 expansion、主进程 learning singleton、默认完整 helper、URL admission/fast override 和 adaptive
ID-sweep 由正式 design 定义并已实现机制；版本化 policy 仍 disabled，且 F0/Gate A–E 尚无真实数据证据。旧实验链既不能证明
当前实现正确，也不能把 disabled 误写成 active。

## 非规范执行与实验记录

- `docs/code-file-relayout-execution-log.md`：2026-08-18～19 代码重排的唯一历史摘要；两份 relayout plan 只保留旧链接。
- `docs/site-ai-package-runtime-history.md`：原 Site-AI SDK/runtime 混合方案的实施历史与被取代方向。
- `docs/persistence-density-execution-plan.md`：2026-08-14～15 持久化改造、备份/restore 与发布门证据。
- `docs/site-ai-authoring-cli-progressive-disclosure-plan.md`：尚未合入正式 generation path 的候选架构和真实模型实验。

## Site-AI 与 Codec 研究结论

- Site-AI 使用通用 prompt，并只追加结构化 apex/topic 输入；不得加入站点特异 `mission` 或前轮答案。目标全库信任流程
  向模型提供上线后真实可用的数据库、原 packfile、网络、代理池和系统工具，不把代理坐标误判为评测泄漏。
- LLM 可以决定不创建 package；这不产生 package row，并与人工拒绝一个已创建 candidate 区分。
- Site-AI 普通 fetch 默认只在内存中处理，不自动创建 URL/capture/Artifact/record/provenance；package 可以显式写表、保存 archive capture/Artifact，或什么都不保存。
- codec 对漂移零容忍；离线审查应获得完整可用证据，但不强制用 batch Artifact 或统一 indirection 搬运记录。
- 多形态使用统一 one-of，关系执行必须确定；induce/derive 代码不提出价值判断。

## 可复现 Benchmark

- `docs/g2-dataset-benchmark.md`
- `docs/g2-readable-text-benchmark.md`
