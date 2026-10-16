# Aichiver Fresh 大重构：历史决定与执行摘要

> 状态：**Historical / Completed**。本文只证明2026-08-24～27对应工作树的决定、cutover与验收，不是现行合同。
> 当前需求：`requirements-and-framework.md`。当前架构与债务：`architecture.md`、`current-state-and-architecture-debt.md`。
> 原997行审计、EPIC/WP手册、逐文件清单和命令输出从Git history读取。

## 1. 当轮已确认的不可逆决定

1. **彻底删除 PackageTree**：删除`tree.py`、entry bytes、tree digest、stable capture、custom materialization/restore和第二套source integrity owner。
2. **Package 0属于主项目deployment**：不创建candidate、accepted ref、独立deployment、source digest或runtime pointer。
3. **非零package current revision只看数据库**：`site_ai_packages.current_commit_oid`是唯一业务真相；Git ref只保持object reachable。
4. **Candidate只使用Git commit OID**：普通可写workspace由Host提交；static、dynamic validation、human diff和Accept面对同一exact commit。
5. **不保留moving accepted ref/runtime pointer**：commit-addressed runtime/frontend export只是可重建cache，不能反向决定current。
6. **Authoring使用正式数据库完整SQL**：不创建SELECT-only、Apex-scoped、round-local或disposable database；SQL effect可能在review前永久提交。
7. **直接能力替代旧MCP数据面**：模型使用SQL、原packfile、普通文件、shell/Python和网络；不保留Artifact/Apex投影、draft MCP或旧tool broker。
8. **Frontend registration属于immutable source**：exact source根可选strict`frontend.json`；activation不运行非确定性build。
9. **Fresh项目直接cutover**：不建立compatibility layer、dual-read/write、backfill、deprecated alias或旧入口。

这些决定已迁入现行需求、source/runtime、rollout、security和authoring文档；本文不能覆盖后来Owner决定。

## 2. 目标架构与owner

当轮把 Site-AI 拆成四个组合平面；09-03 重构已将其替换为唯一 AppResources/PackageRuntime 与驻留 Cell，以下仅解释历史设计：

| 平面 | Owner |
|---|---|
| execution | DB-current/Package 0的process、render、periodic、frontend与frontier |
| governance | candidate Git、validation、activation、review、delete与recovery |
| authoring | provider、agent、direct SQL/packfile/files/network与generation |
| learning | coordinator-owned model/checkpoint、read-only worker RPC与adaptive frontier |

规范依赖方向是composition→application/protocol→owner leaf；execution child不导入candidate/activation graph，authoring不参与在线route/settlement。

## 3. 主要删除与替换

- 删除旧`PackageTree`/candidate snapshot/accepted publication/runtime pointer链；
- 删除自定义Site-AI MCP、round-local DB、Artifact JSON/base64投影和旧broker；
- 删除无consumer wrapper/barrel、假settings、重复readiness/overview路径与dead learning helper；
- candidate publication改为Host Git commit、job current/best refs和DB candidate/current OID；
- activation改为DB-authoritative单一transaction与COMMIT readback；
- runtime/frontend cache改为commit-addressed、缺失可重建；
- knowledge proposal保留为独立review面，不与package Accept自动混合；主线三实验笔记治理后来已由2026-08-31决定再次调整。

## 4. 当轮性能与结构原则

- 先删除无行为、无consumer和重复事实，再合并相同语义primitive，最后优化真实热路径；
- overview/readiness使用聚合SQL与light/deep分层，不为高频探针扫描完整schema/storage；
- HTTP/browser资源按operation/service生命周期复用，frontend请求只打开目标immutable文件，不重扫整树；
- disabled learning不得构造不会消费的model/features/lane；
- 超过名义行数阈值但拥有单一状态机/信任边界的文件不做机械拆分；
- Template-tree在本轮冻结，后来由Owner于2026-08-28明确继续保留。

## 5. 日期性执行结果

截至2026-08-27，对当时冻结树取得过：

- Python：`3337 passed`；
- fresh PostgreSQL integration：`483 passed`、无skip；
- frontend：47个测试与production build通过；
- Chromium/Firefox相关browser验证通过；
- Codex `0.148.0` provider/preflight与完整SQL、packfile range、Unix socket、private HTTP、proxy transport canary通过；
- compileall、静态检查、diff check与当时冻结值复验通过。

这些数字只证明对应日期的代码和环境。**当轮未完成的唯一B5大门**是由真实Generator把generate/repair/review/activation/current execution串成一次完整业务链；no-model canary不能替代。后续主线三实验状态只看
`site-ai-authoring-cli-progressive-disclosure-plan.md`和`current-state-and-architecture-debt.md`。

## 6. 仍有效的否决理由

- 不恢复PackageTree或第二套digest/source状态；Git+DB已经拥有所需identity与recovery。
- 不把Authoring收窄为只读数据库；fully trusted package和operator均可绕过业务层，仍需按具体执行点保留必要数据库约束；09-23 已明确接受 raw SQL 绕过部分 writer 校验的风险，当前边界见[持久化原则](persistence-principles.md#约束边界)。
- 不用“为了安全”恢复自定义MCP/broker；真实安全边界是信任、最小日志、浏览器origin、typed graph/CAS和数据库fail-closed。
- 不把历史测试数字冒充当前工作树验证。
- 不为未上线fresh项目增加兼容双栈。

## 7. 历史检索

需要原审计矩阵、目标目录、EPIC-A/B、WP-00～05、逐文件行数、完整命令或2026-08-24～27逐日记录时，从本文件Git history读取；不要把它们复制回现行合同。
