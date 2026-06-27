# 实现计划基线

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 按文档优先级收敛架构，不在实现中反复横跳 | 主线边界、final schema、本机直装、route package trial、metadata-only search 已定稿 | 剩余工作应继续按 `code-structure-completion-review.md` 逐项消减 |
| 先清边界，再补产品化闭环 | CLI/API/application/db/site-ai/route package 拆分和 readiness/gate 已大幅收敛；integration smoke、extension smoke、dashboard、低基数错误输出已落地 | 真实第三方 live targets 和更细 operator drill-down 仍需继续验证 |
| 不引入没有第二消费者的抽象层 | route package lifecycle、storage 后端、subprocess 协议等均按当前消费者规模保守处理 | 新抽象必须由真实第二实现或第二消费者驱动 |

## 文档用途

本文不是一次性冲刺清单，而是后续实现前必须遵守的约束文档。它回答的问题是：

- 接下来应该按什么顺序收敛架构
- 哪些方向已经决定，不再反复横跳
- 哪些现实债务需要先被显式承认

在修改代码前，建议先阅读：

1. `docs/requirements-and-framework.md`
2. `docs/architecture.md`
3. `docs/repository-structure.md`
4. `docs/current-state-and-architecture-debt.md`
5. 本文

## 当前共识

以下决定已经稳定：

- 主数据库是 PostgreSQL
- artifact 走对象存储风格持久化，开发环境允许本地回退
- 动态脚本与路由包仍保留在项目目录
- 正式渲染只有 `render_view(capture_id)`
- `crawl_frontier` 已决策为不恢复独立表；调度状态由 `urls` 表承载
- 新编排优先落到 `src/webarchiver/application/`
- 新治理逻辑优先落到 `src/webarchiver/route_packages/`
- route package trial 是当前默认受治理路径
- 对未纳入治理选择的域名，使用已注册的 requests baseline；顶层 `scripts/router.py` 已删除

## 非协商约束

### 文档优先级

- 顶层主文档描述目标态和架构契约
- `docs/current-state-and-architecture-debt.md` 描述现实偏差
- 代码与主文档冲突时，默认记为实现债务

### 编排边界

- 新服务编排优先走 `src/webarchiver/application/`
- API 层通过 `src/webarchiver/api/runtime.py` 共享组装
- 不再新增新的根级 orchestration 模块

### 治理边界

- route package review / trial / activate / rollback 继续集中在 `route_packages/`
- trial isolation 继续以 worker + restricted DB role 为主线
- 不把 trial 包直接纳入 trusted 主进程路径

### 脚本边界

- 动态脚本继续留在 `scripts/`
- 脚本运行契约经 `ScriptContext`、script base class、runtime helper 暴露
- 新能力不能只改运行时，不改文档与模板

## 接下来应按顺序收敛的工作

### 阶段 1：锁定文档工作契约

目标：

- 主文档口径一致
- 目标态、当前实现、过渡债务三者分离
- 后续实现计划有稳定基线

交付物：

- 中文主文档
- 明确的阅读顺序
- 集中的债务文档
- 更稳健的文档契约测试

### 阶段 2：完成编排边界收敛

目标：

- `application/` 真正成为新编排代码入口
- 根级 orchestration facade 删除，`application/__init__.py` 也不保留包级 Python import 兼容 re-export
- API route 不再各自构建 service
- 清理死代码和空别名模块

交付物：

- `ArchiveService`、`ScriptExecutionService`、`FrontierRunner`、`GeneratedScriptWorkflow` 从具体 `application.*` 模块导入
- 不再新增根级 wrapper；剩余根级模块必须有明确领域职责
- route handler 共享 `api/runtime.py`（当前 `api/runtime.py` 已组装 archive、generated workflow、generated script file、route package、router、review dashboard、search、script governance、脚本模板等共享对象）
- 已删除 `persistence.py`（空占位）、`config.py`（空别名）
- 已删除 `scripts/system/shared_storage.py`（旧版死代码）

### 阶段 3：完成 governed route package 主路径

目标：

- route package control plane 成为默认主路径
- 无 governed selection 时固定走已注册 requests baseline

交付物：

- 更清晰的 active / trial selection 规则
- 更清晰的 baseline 默认执行规则
- operator 能看到 trial、promotion、rejection、rollback 的完整操作路径
- `/api/router` 和 `POST /api/router/register` 端点已移除，路由治理统一走 route-packages API

### 阶段 4：收敛数据模型现实差异

目标：

- 迁移层、ORM、主文档对齐
- 身份与工作区表从迁移中移除（已决策不保留）
- 历史 `script_routes` 方向已明确退休

交付物：

- schema 合同与 ORM 映射对齐方案（ORM 模型即 schema 真相，见 `src/webarchiver/db/models.py`）
- 挂载 API 与数据库边界的真实对应关系
- 明确保留、兼容或移除的历史模型列表
- 新迁移移除 `users`、`workspaces`、`workspace_members`、`plan_limits`、`access_tokens`、`audit_logs` 表及相关 `workspace_id` 列
- `CrawlFrontier` 导入失败问题已修复：删除旧 `script_persistence.py`
- 旧 frontier/job 状态枚举已清理
- `search/service.py` 中 `error_message` 列引用已修复

### 阶段 5：强化脚本包契约与运维面

目标：

- 动态脚本契约更清晰
- 包作者和操作员都能理解实际运行边界
- 试运行到晋升的路径更稳

交付物：

- 更清晰的包目录和 hook 文档
- 更强的 runtime validation
- 更完整的 operator quickstart / rollback / readiness 文档

## 实施时的判断规则

如果一项工作同时涉及多个方向，优先级如下：

1. 先修正文档契约和结构边界
2. 再修正编排路径
3. 再收敛数据模型与治理面
4. 最后再扩展新功能面

## 下一轮架构清理完成信号

当以下条件同时成立时，说明下一轮结构清理达标：

- 新编排代码默认落在 `application/`
- mounted API surface 能从 `api/app.py` 和文档快速识别
- route package control plane 被读作默认主路径，而不是旁路系统
- 兼容模块不再主导新实现
- schema 合同、ORM、迁移和 operator 文档能对上（ORM 模型 `src/webarchiver/db/models.py` 即 schema 真相，迁移与之对齐）
- 脚本契约变更会同步更新到文档、模板、helper 和测试
- `api/runtime.py` 成为所有 route handler 的统一 service 组装点
- `crawl_frontier` 去留已决策（`urls` 承载调度状态）并落地
- 渲染 hook 命名在代码、文档、provenance label 中统一为 `render_view`
- `DomainRoutePackage` 状态值命名与 `rollout.md` 目标状态对齐（`validated`/`rolled_back`）
- 死代码模块已清理（`persistence.py`、`config.py`、`scripts/system/shared_storage.py`、`routes_extractors.py`）
