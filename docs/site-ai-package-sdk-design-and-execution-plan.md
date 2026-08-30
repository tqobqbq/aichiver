# Site-AI Package SDK、Runtime 与执行方案

> 状态：Historical / Superseded。原 2026-08-18 混合设计/执行正文已拆分，并由
> `2026-08-24-code-redundancy-audit-and-fresh-refactor-plan.md` 取代；本路径只保留旧链接。

请按用途读取：

- 当前 package/runtime 契约与 recovery matrix：[`site-ai-package-runtime-contract.md`](site-ai-package-runtime-contract.md)
- 日期性实施历史与旧方案边界：[`site-ai-package-runtime-history.md`](site-ai-package-runtime-history.md)
- package 编写指南：[`script-authoring.md`](script-authoring.md)
- as-built 组合架构：[`architecture.md`](architecture.md)
- 当前实现差距：[`current-state-and-architecture-debt.md`](current-state-and-architecture-debt.md)
- 已实现机制与 activation 边界的主线二设计：[`learning-link-value-and-adaptive-frontier-design.md`](learning-link-value-and-adaptive-frontier-design.md)
- 主线二机制状态与尚缺 rollout 证据：[`learning-link-value-and-adaptive-frontier-execution-plan.md`](learning-link-value-and-adaptive-frontier-execution-plan.md)

产品冲突依次服从 `requirements-and-framework.md`、`architecture.md`、`persistence-principles.md` 和
`repository-structure.md`。旧 2700 行正文、阶段 0～8 checklist、测试数字和被放弃方案从 Git history 追溯，不得恢复为现行
需求或完成门。
