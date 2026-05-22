# Frontera

## 基本信息

- 类型：开源 web crawling frontier 框架
- 主线归属：主线 2
- GitHub：<https://github.com/scrapinghub/frontera>
- 官方文档：项目 README 和 Read the Docs 文档
- GitHub stars：1,329（截至 2026-05-16）
- 最近活跃：`2025-06-06T14:41:02Z`

## 公开资料里的实现框架细节

- 核心定位是把 crawling frontier 做成独立组件，而不是附着在 spider 或 fetcher 里的队列函数。
- 公开架构里有清晰的职责拆分：
  - crawler / spider worker
  - frontier manager
  - backend
  - queue
  - metadata / state
  - scoring / strategy
- crawler 向 frontier 汇报已抓页面、错误和新发现链接。
- frontier 根据 URL 状态、metadata 和策略返回下一批 request。
- backend 可以替换，适合从单机状态演进到分布式状态。
- 它的模型天然强调 scheduler-owned queue：worker 产生候选和反馈，但是否调度由 frontier 决定。
- link metadata / state / scoring 是 frontier manager 的输入，不应散落在 crawler worker 的局部控制流里。

## 与 WebArchiver 的相同点

- 都把 URL 调度视为长期状态，而不是一次性列表。
- 都需要把“发现链接”和“选择下一批链接”分开。
- 都需要对 URL 评分、去重、状态更新和 worker 反馈建立统一入口。

## 与 WebArchiver 的关键差异

- Frontera 是通用 frontier 框架，不处理归档证据、回放和结构化保存。
- Frontera 不包含 WebArchiver 的 AI 生成脚本、route package、trial worker 和 DDL 治理。
- WebArchiver 当前以 `FrontierRunner` 串联选择和执行；Frontera 更强调 frontier manager 作为独立服务边界。

## 对本项目的启发

- `FrontierRunner` 后续应继续拆成策略对象、状态仓储和执行编排三层。
- AI 生成脚本应该发出 discovered link、topic evidence、save decision 等事件，而不是直接拥有全局 traversal。
- worker 发出的 discovered link 需要携带 anchor、surrounding text、DOM region 等 metadata；WebArchiver 的 scheduler-owned scoring 可以用 `boilerplate_region_penalty` 审计这些信号，而不是让脚本私自决定全局优先级。
- `FrontierAttempt` 适合作为一次调度事实，不应退化成新的通用持久队列表。
- frontier strategy 应版本化，后续才能比较 best-first、topic-weighted、branch-yield-weighted 等策略。
- URL state、topic frontier state、attempt、lease、host budget、learning event 的拆分方向是对的，但还需要更硬的 platform-owned frontier contract。
- 本轮继续补齐：`GET /api/frontier/page` 提供 `frontera-inspired-keyset-frontier-page-v1` 诊断/export page，使用 `Url.id` keyset cursor（`after_url_id`、`limit`、`next_cursor`、`has_more`）顺序扫描 runtime frontier projection。它保留 `url_id_order_not_priority_order`、`bounded_page_only` 和 `not_live_selection_order` limitations，明确不是 `run_next()` 的 priority live selection queue。
- 本轮继续补齐：`GET /api/frontier/ready-queue/claim-preview` 和 `POST /api/frontier/ready-queue/claim-next` 返回 `claim_order_policy`，明确 `single_shard_hot_key_order` 与 `global_ready_bucket_topic_order` 的差异。全局 ready queue scan 把 `shard_id` 降为 tie-breaker，优先 `ready_bucket`、topic score 和 branch-yield evidence，贴近 Frontera 式 frontier manager 拥有调度优先级，而不是 worker / shard id 拥有全局优先级。

## 建议优先借鉴

1. 把 frontier 是独立服务边界写入架构基线。
2. 把 scheduler-owned queue 作为脚本与平台之间的默认责任分界。
3. 把 discovered link metadata 作为 frontier scoring evidence，而不是只保存裸 URL。
4. 把策略、状态和后端访问拆开，为后续 frontier strategy version 做准备。
5. 把 worker/script 反馈统一成事件流，而不是让脚本直接改全局调度语义。
6. 对 operator/export inspection 使用 keyset page，而不是 offset scan 或无界 projection JSON。

## 参考资料

- <https://github.com/scrapinghub/frontera>
