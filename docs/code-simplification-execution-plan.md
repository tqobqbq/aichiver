# 代码精简、重构与优化：历史摘要

> 状态：**Historical / Superseded**。本文只保留2026-08-23～24的决定与结果；当前owner和合同见
> `requirements-and-framework.md`、`architecture.md`、`repository-structure.md`。原241行阶段手册从Git history读取。

## 1. 固定原则

- 数据正确性、typed identity、事务/COMMIT unknown、graph verification和资源durability优先于机械减少行数。
- fresh项目删除旧入口、dead facade、compat alias和零行为wrapper，不建立双栈。
- 只有字节语义、异常边界和owner完全相同的primitive才合并；不创建通用`utils.py`。
- fully trusted package、capture/replay、source/activation、learning checkpoint和browser origin等不同信任边界不得为“去重”强行合并。
- 优化真实热路径：先消除N+1、重复parse/validation与无consumer索引，再考虑复杂cache。

## 2. 当轮完成项

- 合并strict JSON、cursor、ID、origin、Content-Type、deadline/limit等重复primitive；
- 删除CLI/API假入口、dead exports、宽barrel和tests-onlyproduction facade；
- overview/readiness改条件聚合与light/deep分层；
- Artifact storage、HTTP client和verified release source按正确生命周期复用；
- frontend共享route/DTO/query/format边界收缩；
- default discovery/readable-text路径减少重复HTML parse；
- schema/model/import/layout contract测试补齐；
- 保留Template-tree、worker recovery、capture graph、Git source和learning sealed机制中的必要复杂度。

## 3. 后来被取代的描述

本文原有PackageTree、candidate source、accepted ref、runtime pointer、Authoring MCP/DB和旧frontend digest描述已由2026-08-24以后的Git+DB/direct-authoring cutover取代，不得恢复为现行方案。

2026-08-31 严格 Hash 决定覆盖了本文曾认可的普通 cursor/schema/frontend/model 摘要；这些旧机制后来已清理。剩余用途与待办统一见[当前状态](current-state-and-architecture-debt.md)。

## 4. 仍有价值的优化候选

- learning启用前继续减少同一bounded document的重复DOM evidence parse；
- 只在真实profile证明收益后增加cache，并给出owner、容量、失效和cleanup；
- 保持overview单一聚合DTO、定向polling和frontier/worker资源上限；
- 超过名义文件行数但拥有单一状态机/信任边界的模块不做机械拆分。

## 5. 验收解释

历史测试数字、并行fsync timeout与逐文件删除证据只属于当时冻结树。当前验证必须重新运行对应unit/contract/integration/frontend命令；完整旧记录从Git history读取。
