# Crawlee

## 基本信息

- 类型：现代化开源 crawling / browser automation library
- 主线归属：主线 2，同时影响主线 3
- GitHub：<https://github.com/apify/crawlee>
- 官方文档：<https://crawlee.dev/>
- GitHub stars：23,261（截至 2026-05-14）
- 最近活跃：`2026-05-13T16:33:35Z`

## 公开资料里的实现框架细节

- 一个统一接口覆盖两类 crawl：
  - HTTP crawling
  - real browser crawling
- 文档明确列出核心能力：
  - persistent queue
  - breadth/depth-first
  - request storage
  - automatic scaling
  - proxy rotation
  - session management
  - hooks
  - retries
  - routing
- 典型代码模式里：
  - crawler 运行 `requestHandler`
  - 结果进入 Dataset
  - 新链接用 `enqueueLinks()`
- 存储默认落到本地 `./storage`，但设计上就是 storage-backed runtime。
- 与 Apify 平台衔接紧密，但本身可独立运行。

## 与 WebArchiver 的相同点

- 都兼顾 HTTP 和 browser crawling。
- 都想把请求队列、会话、代理、重试做成平台能力。
- 都需要持续 crawl，而不是单页工具。

## 与 WebArchiver 的关键差异

- Crawlee 是库，不是归档产品，也不是 AI specialization governance system。
- 它更关注“稳定抓取”而不是“证据回放”和“人工晋升”。
- WebArchiver 已经有 route package / capture manifest / render surface，这些比 Crawlee 产品更上层。

## 对本项目的启发

- 现代 crawl 平台的最小完备集合应包括：
  - request queue
  - session pool
  - proxy policy
  - storage-backed state
  - adaptive autoscaling
- `enqueueLinks()` 这类能力本质上是“把页面发现逻辑和 frontier 操作标准化”，值得在 WebArchiver 中抽象。
- browser 与 HTTP 不应做成两套完全分裂的世界，而是共享统一 queue / session / retry 模型。
- 本轮已借鉴为 `FrontierStrategyDescriptor.queue_policy`：默认记录 `source=runtime_projection`、`queue_model=projection`、`ordering=priority`、`dedupe_scope=canonical_url`、`max_retries=3` 和 `session_pool=not_configured`，并进入 policy snapshot / decision audit。
- `queue_policy` 当前是 Crawlee request queue / session pool / retry 模型的审计边界，不是新的 durable request queue；`queue_model=durable_request_queue` 只作为 candidate descriptor 可声明目标形态。
- descriptor 校验只接受 `ordering=priority/fifo/lifo`、`dedupe_scope=canonical_url/none`、正整数 `max_retries` 和 `session_pool=not_configured/host_scoped/domain_scoped`，避免 operator 写入 runner 不理解的 queue/session 语义。

## 建议优先借鉴

1. request queue 作为显式对象。
2. session / proxy / retry 进入平台级控制面。
3. browser 和 requests 统一到同一调度抽象下。

## 参考资料

- <https://github.com/apify/crawlee>
- <https://crawlee.dev/js/docs/introduction>
- <https://crawlee.dev/js/docs/guides/request-storage>
- <https://crawlee.dev/js/docs/guides/session-management>
- <https://crawlee.dev/js/docs/guides/result-storage>
