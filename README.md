# WebArchiver

面向论坛、博客和个人站点的 Python-first 归档爬虫平台。

## 项目定位

WebArchiver 的目标不是做一个通用抓取脚本集合，而是做一个以归档证据、脚本化领域特化、治理式上线为核心的系统。当前主方向是：

- 以 PostgreSQL 作为系统记录源
- 由 AI 生成脚本或受治理路由包决定唯一主 payload；数据库只保存 `payload_storage_key`、hash、size、类型和最小调度/评分元数据
- 以动态脚本或路由包承载领域特化抓取逻辑
- 以 `render_capture(capture_kind, capture_id)` 作为唯一、无歧义的 capture 回放面；`render_view(capture_id)` 仅保留为 GET 兼容 hook
- 以 AI 分析和生成脚本作为增量能力，而不是旁路工具

## 当前仓库状态

主文档描述的是目标框架和后续实现契约，不等同于“所有内容都已经完全落地”。当前仓库处于目标态与过渡实现并存阶段：

- `application/`、`api/`、`route_packages/`、`worker/` 已经明确了推荐边界
- 根级 orchestration facade 已删除；旧路由流和若干过渡 API 仍然存在
- Alembic 迁移、ORM 映射、挂载 API、运维入口之间仍有未收敛差异

这些现实差异集中记录在 `docs/current-state-and-architecture-debt.md`，供后续实现和排期使用。

## 核心目标

系统应当支持：

- 通过多种采集方式归档页面
- 以轮转扫描(sweep)按发现序遍历 `get_urls`、用准入分在发现阶段过滤入口、支持无限轮次重访的方式迭代发现高价值 URL
- 使用脚本持久化领域特定结果
- 使用 AI 分析已抓取页面并生成新脚本
- 让 AI 生成的路由包先试运行，再经人工审核晋升为受信任包
- 通过只依赖存储数据的渲染路径回看归档结果

## Single-topic frontier

The Stage 1 topic frontier reads `config/topic-profile.json` and ranks
discovered URLs by topic relevance. Operators can review uncertain pages through
`/api/topic-review/queue` and persist labels through
`/api/topic-review/labels`.

## 一期范围

当前优先站点类型：

- 论坛
- 博客
- 个人站点

当前实现重点：

- 脚本优先的抓取与持久化
- 路由包试运行与治理式上线
- 以 `get_urls` 轮转扫描(sweep 轮次 + 完成水位)为基础、准入分只在发现时过滤的迭代调度
- requests / Playwright / POST 基线脚本

## 核心技术栈

- Python 3.11+
- FastAPI
- SQLAlchemy 2.x
- Alembic
- PostgreSQL
- Playwright
- 对象存储风格的 artifact 持久化，开发环境可退回本地目录

## 文档阅读顺序

建议按下面顺序理解项目：

1. `docs/requirements-and-framework.md`
2. `docs/architecture.md`
3. `docs/persistence-principles.md`
4. `docs/repository-structure.md`
5. `docs/2026-05-28-three-mainline-simplification-log.md`
6. `docs/current-state-and-architecture-debt.md`
7. `docs/productization-readiness.md`
8. `docs/security.md`、`docs/rollout.md`、`docs/script-authoring.md`、`docs/setup-local.md`

## 文档判定规则

- 顶层 `docs/` 主文档是当前产品方向和架构边界的工作契约。
- 如果代码与主文档冲突，默认把它视为实现债务，除非主文档被明确修订。
- `docs/current-state-and-architecture-debt.md` 负责解释当前仓库与目标框架之间的现实偏差。
- `docs/2026-05-28-three-mainline-simplification-log.md` 记录三主线简化的关键决策与执行历史。

当主文档之间需要解释优先级时，使用以下顺序：

1. `docs/requirements-and-framework.md`
2. `docs/architecture.md`
3. `docs/persistence-principles.md`
4. `docs/repository-structure.md`

## 代码结构摘要

- `src/webarchiver/application/`：推荐的编排层入口
- `src/webarchiver/api/`：FastAPI 路由和 HTTP 组装层
- `src/webarchiver/db/`：数据库模型、枚举、session、bootstrap
- `src/webarchiver/route_packages/`：路由包治理、试运行、激活、回滚
- `src/webarchiver/worker/`：试运行包受限子进程执行
- `src/webarchiver/scheduler/`：共享调度、URL 身份和运行时选择策略
- `scripts/`：动态加载脚本和路由包目录
- `tests/unit/`：契约、边界和回归测试

## 运行入口

当前 CLI 入口是 `webarchiver.main:main`，常用命令：

- `webarchiver serve`
- `webarchiver bootstrap`
- `python3 -m webarchiver.main serve`
- `python3 -m webarchiver.main print-config`
- `python3 -m webarchiver.main run-topic`
- `python3 -m webarchiver.main productization-gate`
- `python3 -m webarchiver.main bootstrap`

数据库迁移仍然通过 Alembic 进行：

- `alembic upgrade head`

本机直装路径是当前推荐运行方式，见 `docs/setup-local.md`。常用 Make 入口：

- `make local-migrate`
- `make local-bootstrap`
- `make local-readiness`
- `make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"`
- `make local-serve`

## 现阶段最重要的事实

- 已挂载 API 以 `src/webarchiver/api/app.py` 为准，不以“文件存在”作为接口存在的判断。
- apex 的 `route_script_id` 选择受治理 route package；默认值 `0` 执行已注册的 `scripts/site_packages/0/router.py → 0.py`。`0` 是合法、可修改的 `script_id`，不会回退到 `domain/requests_baseline.py`；顶层 `scripts/router.py` 已删除。
- `db/models.py` 当前并未映射初始迁移中的身份与工作区表（这些表已决策移除）。
- `script_routes` 相关表与 runtime 已退休，主文档不再把它视为未来默认路由真相。
