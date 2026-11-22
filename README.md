# Aichiver

面向论坛、博客和个人站点的 Python 归档平台。PostgreSQL 保存 URL、调度和发布事实，完整 Site-AI package
负责抓取、解析、发现、归档、render、periodic task 和可选 frontend。

README 只提供入口和导航，产品需求与运行合同由下面的文档维护。

## 三条主线

1. **网页保存**：package 显式写入 Capture 和 Artifact；离线 replay 只读取已保存、已验证的数据，未命中不回源。
2. **主题 Frontier**：目标 package 准入 URL，来源页面的主题分位决定分层首抓，已处理 URL 由 adaptive sweep 复抓。
3. **Site-AI**：LLM 生成或修改完整 package，宿主验证 exact Git commit，人工接受后 activation。

一个单 worker `serve` 进程拥有 AppResources、resident coordinator 和唯一 PackageRuntime。每个 package 至多一个常驻
脚本进程（Cell），调用并发与队列规则见 [Runtime 合同](docs/site-ai-package-runtime-contract.md#常驻-cell-与共享资源)；SDK 不使用 `ctx`，经统一 RPC 使用宿主唯一资源中心。
在线 CLI 通过 operator HTTP API 调用该服务。本轮设计与实施清单见[常驻脚本进程与无 ctx SDK](docs/2026-10-07-resident-cell-runtime-design.md)。运行实现位于
[packages/runtime.py](src/aichiver/packages/runtime.py)，其他职责与路径见[仓库结构](docs/repository-structure.md)。

package 是可信应用代码。普通 live 调用按 SDK 阶段提交，异常只回滚未完成阶段，调用方随后独立结算；系统接受至少一次执行。
validation 保留业务根事务回滚；中性主域身份登记与 HTTP 配额独立提交。发布后的 current source 由数据库 commit OID 决定；Package 0 首次修复发布前使用应用部署源码。

项目只支持 PostgreSQL 18 和唯一 fresh migration，不保留历史数据库、API、import 或 package 入口兼容层。
SDK 只有 `site_package_sdk` 一个公共命名空间，保留默认 hooks、Learning 和 Template Tree。

页面模型、首抓分层、自动标注和复抓参数由 [policy](config/topic-learning-policy.json) 定义，实际加载状态以服务 API 为准。
模型效果和运行容量仍需实际测量，见[现状与债务](docs/current-state-and-architecture-debt.md)。

## 文档

仓库文档发生冲突时，按以下顺序解释，用户明确指示优先：

1. [产品需求与工程约束](docs/requirements-and-framework.md)
2. [当前架构](docs/architecture.md)
3. [持久化原则](docs/persistence-principles.md)
4. [目录与代码归属](docs/repository-structure.md)

常用入口：

- [Package Runtime 合同](docs/site-ai-package-runtime-contract.md)与[编写指南](docs/script-authoring.md)
- [常驻脚本进程与无 ctx SDK](docs/2026-10-07-resident-cell-runtime-design.md)、[并行脚本与统一 RPC（历史）](docs/2026-10-04-parallel-script-rpc-design.md)
- [本机配置与运行](docs/setup-local.md)、[运维界面](docs/operator-console.md)、[安全边界](docs/security.md)
- [单 URL 保存](docs/g1-single-url-archive.md)、[主题调度](docs/g2-topic-frontier-loop.md)、[有界 run-topic](docs/g4-integrated-run-topic.md)
- [浏览器采集讨论记录](docs/2026-11-06-browser-capture-decisions.md)与[执行计划](docs/2026-11-06-browser-capture-execution-plan.md)：已确认需求，待实现
- [第四轮精简决定与执行状态](docs/2026-10-10-fourth-simplification-audit-and-decisions.md)、[第二轮决定](docs/2026-09-24-second-simplification-audit-and-decisions.md)
- [主线三实验计划](docs/site-ai-authoring-cli-progressive-disclosure-plan.md)、[现行 Learning 与主题调度](docs/g2-topic-frontier-loop.md)
- [域名身份与表密度调整](docs/2026-11-05-schema-density-and-domain-identity.md)：整数主域引用、数字账号、当前标签与展示统计
- [Template Tree](docs/template-tree-codec-contract-reference.md)、[API 清单](docs/api-route-inventory.md)、[研究与历史](docs/research-index.md)

## 本机启动

需要 Python 3.11+、PostgreSQL 18；构建运维界面另需 Node.js/npm。先按[本机指南](docs/setup-local.md)配置环境，再运行：

```bash
make local-install
make local-migrate
make local-bootstrap
make frontend-build
make local-serve
```

服务保持运行，在另一个终端执行：

```bash
make local-readiness
make archive-url URL="https://example.com/"
make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"
```

bootstrap/reset 与 migration 在服务停止时执行。后端使用 `make test`，真实 PostgreSQL 集成使用
`make test-integration`，前端使用 `make frontend-test`；运行结果必须针对同一工作树解释。
