# 研究与历史结论索引

本页用于找到研究、实验与历史证据。有效产品约束由[需求](requirements-and-framework.md)和领域合同维护；
历史报告只证明对应代码、数据和配置，完整旧正文与命令从 Git history 检索。

## 当前入口

| 主题 | 文档 |
|---|---|
| 产品、架构、持久化 | [需求](requirements-and-framework.md)、[架构](architecture.md)、[持久化原则](persistence-principles.md) |
| Runtime 与 package authoring | [运行合同](site-ai-package-runtime-contract.md)、[编写指南](script-authoring.md) |
| Runtime 重构历史 | [Runtime 重构决定与执行方案](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md) |
| 当前证据与债务 | [现状](current-state-and-architecture-debt.md) |
| 精简审计与决定 | [第二轮精简审计及决定](2026-09-24-second-simplification-audit-and-decisions.md) |
| Learning 算法与评估 | [当前合同](g2-topic-frontier-loop.md)、[早期设计](learning-link-value-and-adaptive-frontier-design.md)、[早期执行与证据](learning-link-value-and-adaptive-frontier-execution-plan.md) |
| 流式挖词 | [分词、统计合同与历史测量](2026-09-07-term-mining-tokenization-and-streaming-statistics.md) |
| 主线三当前实验 | [真实 LLM 实验计划](site-ai-authoring-cli-progressive-disclosure-plan.md) |
| Template Tree | [格式参考](template-tree-codec-contract-reference.md) |
| 未批准研究方向 | [开放问题](open-questions.md) |

Runtime 重构方案保存对应时期的决定和证据；后续已批准变更及未完成工作见第二轮精简决定。
长期运行规则集中在当前合同；日期性方案中的已批准未实现项仍是待办，不能仅因代码尚未实现而删除。

## 主线三实验结论的使用规则

真实实验的方法、模型矩阵、clean-room 输入、notes 控制器和操作者命令集中在
[实验操作计划](site-ai-authoring-cli-progressive-disclosure-plan.md)，不在索引重复维护。
初始 URL 只是观察入口，单站 evaluator 不能替代通用生产合同；基础设施失败与 candidate 语义失败分开记录。
重构后的真实 LLM 实验仍未完成，旧轮次或 fake adapter 测试不能作为当前模型质量、成本或站点覆盖证据。

## 主线二与 Benchmark

Learning policy 仍为 disabled，F0 与 Gate A–E 尚未评估。当前模型、one-hop evidence、单队列 frontier 与 adaptive sweep
的实现测试不能替代真实数据 rollout 证据；旧实验不能把当前 disabled 路径写成 active。
所有模式共用 fast 抓取、只有训练开启时消费 X/Y 的要求已实施；具体边界见 Learning 设计。

- [G2 数据集 benchmark](g2-dataset-benchmark.md)
- [Readable text benchmark](g2-readable-text-benchmark.md)

报告应保存代码和上游数据 revision、完整参数及输入来源。旧报告中的 fingerprint 只属于其历史证据格式；
当前 benchmark 的摘要已替换为原值、已有 ID 与整数 seed，批准例外由
[严格 Hash 禁令](requirements-and-framework.md#最小机制与严格-hash-禁令)定义，已有实现不产生新授权。

## 压缩后的历史执行记录

| 记录 | 可查证内容 |
|---|---|
| [持久化密度执行](persistence-density-execution-plan.md) | fresh schema、Artifact locator 与日期性备份/恢复证据 |
| [数据库效率审计](2026-08-24-database-table-field-and-constraint-efficiency-audit.md) | row width、schema 候选及其成本 |
| [最大化删减决定](2026-08-27-maximal-schema-and-code-deletion-decisions.md)与[执行](2026-08-27-maximal-schema-and-code-deletion-execution-plan.md) | 删除取舍、并发与已回滚候选 |
| [代码冗余审计](2026-08-24-code-redundancy-audit-and-fresh-refactor-plan.md) | DB-authoritative source 与 direct authoring 的历史切换 |
| [孤儿清理](2026-08-28-post-audit-orphan-cleanup-execution-plan.md) | 孤儿代码清理与 Template Tree 保留 |
| [代码精简](code-simplification-execution-plan.md)、[目录重排记录](code-file-relayout-execution-log.md) | 对应日期的重排检查点 |
| [SDK/Runtime 历史](site-ai-package-runtime-history.md) | 已替换方案的实施摘要 |

旧测试数字、模型对话、逐轮 candidate 和废弃架构不复制回现行合同。当前路径以[仓库结构](repository-structure.md)为准；
Runtime 重构的 Phase 12B 已在行为完成门之后独立迁移路径；历史摘要仍保留当时的目录叙述。
