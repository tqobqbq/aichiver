# 需求与框架总览

本文件同时记录两件事：

1. WebArchiver 的产品意图和关键工程约束
2. 当前仓库已经确认的目标框架决定

它不是“当前代码实现说明书”。如果需要了解现有实现与目标框架的偏差，请同时阅读 `docs/current-state-and-architecture-debt.md`。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| Python-first 归档平台，以 PostgreSQL 和对象存储式 artifact 为核心 | ORM/final schema、artifact storage、capture/replay、metadata-only search、schema drift gate 已存在 | productization gate 当前仍受本机 `WEBARCHIVER_SECRET_KEY` 等环境项阻塞 |
| 采集方式覆盖 requests、Playwright、POST 与治理后的站点脚本 | baseline requests、Playwright fallback metadata、POST baseline、capability policy、route package trial 路径已接通 | 浏览器扩展采集不在一期承诺；扩展已整体删除 |
| AI 生成站点脚本经过 trial、评估、审核再进入可信路径 | `site_ai/` 生成、materialize、trial、review governance 和 AI smoke surface 已存在；site-ai dry-run smoke 与 Operator Dashboard 已落地 | 真实 LLM / 第三方站点的长链路仍需 operator 验证 |

## 文档角色

- 本文负责回答“项目应该做成什么样”
- `docs/architecture.md` 负责回答“运行时怎么拆分”
- `docs/repository-structure.md` 负责回答“代码应该放在哪里”
- `docs/current-state-and-architecture-debt.md` 负责回答“当前仓库离目标态还差什么”

## 产品目标

WebArchiver 是一个 Python-first 的归档抓取系统，目标上更接近“可治理、可演进的归档平台”，而不是一次性脚本工具。

系统应当支持：

- 以 PostgreSQL 记录核心状态
- 通过多种采集方式保留页面证据
- 通过迭代 crawl frontier 持续扩展高价值 URL 集合
- 让脚本承载领域特定抓取逻辑、持久化逻辑和渲染逻辑
- 让 AI 分析已抓取页面并生成新的领域脚本或路由包
- 让 AI 产物先试运行，再经审核晋升为受信任执行单元

## 一期优先站点

当前优先处理：

- 论坛
- 博客
- 个人站点

这意味着一期能力应偏向：

- 列表页与详情页的发现关系
- 线程、文章、归档页等常见 URL 结构
- HTML 为主的证据保存与离线重建

## 采集方式

目标框架需要支持以下采集方式：

- requests / httpx 风格采集
- Playwright 采集
- 浏览器扩展单页采集（**远期目标，未实现**：扩展已整体删除，见 `docs/plugin.md`）
- 浏览器扩展时间窗口采集（**远期目标，未实现**，同上）

这些方式共享一套平台治理、持久化和渲染契约，但各自可以有不同的 transport 行为。浏览器扩展采集不属于一期承诺，扩展代码已删除。

## AI 脚本生成职责

AI 在本项目中不是单纯做摘要或结构化抽取，而是直接参与脚本或路由包生成。

预期流程：

1. 先抓取并保存页面证据
2. 让 AI 分析样本页面和 URL 模式
3. 生成新的领域脚本或路由包
4. 写入项目脚本目录并登记
5. 挂接到目标 apex domain 或进入试运行
6. 在通过试运行、自验证和人工审核后晋升为受信任包

## 渲染要求

项目当前坚持以下渲染约束：

- 只有一个无歧义的 capture 回放面：`render_capture(capture_kind, capture_id)`；`render_view(capture_id)` 仅作为旧 GET 脚本兼容 hook
- 没有独立的“回放产品面”
- 渲染必须只依赖已存储的 capture / artifact 数据
- 渲染不能访问线上实时网络
- 目标是尽可能逼近原页面，而不是只输出抽取结果

## Artifact 与存储规则

以下是当前稳定约束：

- 默认主存储只允许一份主 payload，并且数据库不内联保存主内容。
- 主 payload 只能通过 `payload_storage_key` 指向 artifact / object storage；数据库只保存 URL、状态、hash、size、payload kind、content type、评分、调度和必要 lineage 元数据。
- AI 生成脚本或受治理路由包可以决定主 payload 是原始 response body、压缩后的正文 payload、或由脚本生成的有用信息 payload；但即使是 AI 抽取结果，也必须序列化为对象存储 payload，再由 `payload_storage_key` 引用，不能作为 `structured JSON` 直接塞进数据库主记录。
- 平台可以提供截图、PDF、正文清洗结果、结构化字段等能力作为可选派生能力，但默认不额外保存；启用时必须经过明确策略或人工/治理门控。用户已明确不要 WARC/WACZ 导出，该能力不是可选项，不应在代码、路由或文档中重新设计为待启用功能。
- AI 生成脚本如确实需要建立站点专用表，应只保存索引、状态、统计、关系、payload 指针和必要治理元数据；不把大正文、完整结构化结果或网页模板内容内联到表里。
- 对重复框架噪声的抑制属于 AI 脚本和保存策略的一部分；是否保存完整模板框架由脚本策略决定
- GET capture 使用 GET artifact 保存响应体
- POST 请求体规范化为 `RequestBody(artifact_id, request_content_type_code)`（内容寻址，同一表单体复用一行），由 `post_captures.request_body_id` 引用——请求体记录在 capture 上，不在 URL 上；`post_urls` 只承载端点身份，响应体使用独立 artifact
- artifact 复用键为 `(size, hash)`

## 域名与 URL 模型

目标模型保持以下决定：

- 保留两张域名表：
  - `apex_domains`
  - `full_domains`
- `full_domains` 指向 `apex_domains`
- apex 域名的 `subdomain` 为 `NULL`
- GET 与 POST 分离为两张表：`get_urls`（轮转扫描的唯一对象，目标 10^9 行的巨表，保持最窄）与 `post_urls`（端点注册表，无调度语义）
- `get_urls` 唯一性基于：
  - `full_domain_id`
  - `scheme_code`
  - `path`
- `post_urls` 唯一性多一列端点方言 `request_content_type_code`（form vs JSON）；不含 request_body_id/调度列
- `path` 包含 query，不包含 fragment；HTTP 方法由表名承载，无 `method_code` 码表

## 脚本与路由模型

当前目标方向不是把领域抓取逻辑吸进平台内核，而是保持脚本优先。

稳定约束：

- 领域行为由脚本或路由包承载
- 主程序负责选择执行单元、提供受控上下文、记录治理证据
- 路由选择首先看受治理的 route package 选择
- 对没有专用受治理选择的域名，执行 `script_id=0` 的默认 route package
- 主文档不再把数据库路由表视为默认未来方向

## 信任与治理模型

系统采用“脚本优先 + 试运行晋升”的治理模式。

关键规则：

- 新生成的路由包先进入 trial 状态
- trial 包可以执行真实抓取逻辑，但写入受隔离的 trial schema
- trial 成功只产生审查证据，不直接记为正式归档成功
- trial 配额耗尽时，本次 attempt 返回并记录 `blocked_trial_quota`，不把 URL 写入持久 blocked 状态
- 人工审核后，trial 包可以晋升为 trusted active package

## DDL 安全模型

脚本默认不能立刻执行正式 DDL。

目标规则：

- 脚本从 `simulate` 模式开始
- 至少累计 10 次成功且自验证通过的 trial
- 同时存在人工审核元数据
- 之后才允许真实 DDL

route package trial 写入通过隔离 trial schema 承载；晋升后的脚本继续通过 `apply_schema()` 与治理 API 执行 DDL，不再保留未接入 runtime 的 standalone structured-table placement helper。

这个门控属于平台治理职责，脚本作者不应绕开它自造规则。

## Frontier 与调度模型

调度模型先服务“当前单 topic frontier”。“可恢复、可审计、可学习”已由 2026-07-10 GET/POST 分离 + 轮转扫描重构落地（完成水位 cursor 崩溃恢复、`get_urls` 单表事实、FTRL 在线学习）；礼貌层现为进程内 per-apex fixed-window LRU，淘汰/重启可重置且不保证同 apex 串行。

当前边界：

- `get_urls` 表是唯一 frontier 持久化表：身份三元组（full_domain_id/scheme_code/path）、最新抓取摘要（最近尝试/成功/capture/HTTP/error、连续失败数），加 frontier 列——`score`、`topic_score`、`uncertainty`、`content_signature`、`suppression_reason` 与 seen 时间戳。没有 state 状态机，也没有 claim 租约。
- `post_urls` 是端点注册表（身份含 request_content_type_code），无任何调度语义；POST 由脚本在 capture 会话中 fire-once 显式发起，请求体记录在 `post_captures.request_body_id` 上。
- `sweep_state` 是单行调度 meta 表（完成水位 cursor、sweep_started_at、round_number），与完成攒批同事务更新。
- `apex_domains` 表保留域名身份和健康摘要：域名状态、成功/失败计数、crawl count 和人工备注。
- FTRL 在线模型是单个磁盘 WAFT 权重文件（原子写、单写者、可丢失重学）。

`get_urls` 不是执行队列表。运行时由 `SweepFrontier` 做轮转游标扫描：按 id 升序补批，轮次判据 `last_attempted_at < sweep_started_at`，不排序（topic_score 只在发现时准入过滤），fast-feedback lane 优先出队并按相同门槛重新校验。互斥由进程内锁 + 单爬取进程契约承担；失败即完成，本轮不重试；完成事实攒批批量刷库并与完成水位同事务推进；轮次切换有屏障。等待、公平性、分组、per-apex fixed-window 计数/重试时钟和 worker 协调都不落盘（进程内存）。

下一阶段需要补齐：

- 更完整的学习画像：从 get_urls 列和 topic labels 生成 reward / ranking / drift 视图
- 可选的离线重试命令（按 error kind/时间窗清 last_attempted_at，让失败行本轮即重新可选）
- 人工审查后的 compact metadata 写回：审查证据归属到 label 或产生该事实的 row，不新增 standalone learning-event 表

基本原则：

- 让脚本发现新 URL 并写入 `get_urls` 表（攒批批量 INSERT，冲突忽略）
- 平台调度层负责通用重访轮次、失败退避与抑制（per-apex fixed-window LRU 在进程内存），短期执行控制保留在内存中
- 领域特定抓取策略仍然留在 trusted package 中
- 平台调度层提供共享宿主级策略，而不是接管全部领域策略
- 低风险的调度学习、scorer 参数和优先级调整可以自动生效，但必须把证据记录在产生该事实的 row 上，后续允许追加审查 metadata；scorer 权重/阈值是代码常量，不再有 scorer 版本表
- 已审查的学习证据保留在 label 或 get_urls 列上，不维护独立 append-only event 表
- 新脚本、新 DDL、capability policy 扩权和高风险执行逻辑仍然需要 trial、review 和 promotion

## 当前已确认的框架边界

以下边界已经足够稳定，后续新代码应按此推进：

- 新编排代码优先放到 `src/webarchiver/application/`
- FastAPI 共享组装优先走 `src/webarchiver/api/runtime.py`
- 路由包治理逻辑优先集中在 `src/webarchiver/route_packages/`
- trial 隔离优先通过 `src/webarchiver/worker/` 和 trial DB role 路径实现
- 动态脚本仍保留在 `scripts/`，不把它们迁回 `src/`

## 当前已存在的运行面

仓库已经围绕以下运行面构建：

- FastAPI 应用
- PostgreSQL
- artifact storage
- route package control plane
- restricted trial worker

（浏览器扩展客户端已整体删除，不再是运行面。）

## 使用本文时的判定原则

- 如果实现细节与本文冲突，优先修正文档债务认知，再决定是否改代码
- 如果主文档之间冲突，按 README 中声明的优先级解释
- 如果需要确认仓库现状，不要从本文倒推，请改看 `docs/current-state-and-architecture-debt.md`
