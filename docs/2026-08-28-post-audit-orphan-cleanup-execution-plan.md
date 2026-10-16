# 审计收尾：孤儿代码与保留决定摘要

> 状态：**Historical / Completed（2026-08-30）**。原逐文件审计、命令和commit计划从Git history读取。

## 1. Owner决定

- Template Tree 继续保留，包含 `tool.py` 与全部测试；当时路径为 `site_ai/template_tree/`，现已迁至 `src/site_package_sdk/template_tree/`；它是authoring能力储备和可选codec格式，不因当前无production consumer而标成死代码。
- 本轮不修改schema，也不接管其他在飞WP的业务逻辑。
- fresh项目不保留空shim、未引用compat alias、测试专用production facade或无owner文件。

## 2. 已完成清理

- 删除`capture/escalation/`全部源与占位测试；
- 删除旧`db/models/proxies.py`、`runtime/context/proxies.py`和无引用`ProxyHealth`；
- 保留显式per-request`proxy_url` transport及测试；
- 删除无引用、未跟踪且不属其他WP的`src/aichiver/db/url_digest.py`空/孤儿文件；
- 清理零字节源码、空`__init__`兼容壳与旧路径引用；
- 扫描源码NUL字节、import/string entrypoint和动态模块路径，避免把活入口误删。

后来新增的Authoring无状态proxy route工具属于主线三direct能力，不恢复被删除的产品持久proxy pool/session。

## 3. 误删防护

以下为当轮核对过的“静态零 import”形态，部分机制后来已删除；不能将其当作当前必须保留的入口：

- `aichiver.main:main` console script与Make targets；
- execution/governance worker module-path spawn；
- migration、plugin/provider、frontend build和test discovery入口；
- package templates、Package 0和可选codec工具。

## 4. 验收边界

当轮使用结构测试、import/path scan、定向unit/contract、compile/diff-check和Git状态核对。测试数字只证明对应日期；当前owner与债务看`repository-structure.md`和`current-state-and-architecture-debt.md`。
