# URLFrontier

## 基本信息

- 类型：开源 gRPC API 规范 + 参考实现
- 主线归属：主线 2
- GitHub：<https://github.com/crawler-commons/url-frontier>
- 官方文档：项目 README 和 gRPC proto 定义
- GitHub stars：约 200（截至 2026-05-22）
- 最近活跃：持续维护中

## 公开资料里的实现框架细节

- 核心定位是语言中立的 crawl frontier 服务接口规范，而不是嵌入式队列库。
- 通过 gRPC proto 定义 frontier 的标准操作：
  - `GetURLs`：crawler 拉取下一批待抓 URL
  - `SetURLs`：crawler 推送发现的新 URL 和抓取结果
  - `DeleteQueue`、`ListQueues`：队列管理
- crawler 与 frontier 之间通过 gRPC 通信，frontier 实现可以独立替换。
- 参考实现用 Java 编写，但任何语言的 crawler 都可以通过 proto 接入。
- 设计目标是让 frontier 成为独立服务，而不是 crawler 进程内的数据结构。

## 与 WebArchiver 的相同点

- 都把 frontier 视为独立的调度服务边界，而不是 worker 内部状态。
- 都需要支持多 worker 并发拉取和推送 URL。
- 都需要对 URL 状态、优先级和去重建立统一入口。

## 与 WebArchiver 的关键差异

- URLFrontier 是纯接口规范，不包含归档证据、WARC 写入和结构化保存。
- URLFrontier 不处理 WebArchiver 的 AI 生成脚本、topic scoring 和 learning loop。
- WebArchiver 当前 frontier 逻辑嵌在 `FrontierRunner` 里；URLFrontier 强调 frontier 是独立部署的 gRPC 服务。

## 对本项目的启发

- WebArchiver 可以把 `FrontierRunner` 的调度接口对齐 URLFrontier gRPC 契约，使 frontier 后端可替换。
- 采用 gRPC 契约后，可以在不改动 crawler worker 代码的前提下切换 frontier 实现（内存、Redis、Postgres）。
- `GetURLs` / `SetURLs` 的请求-响应模型可以映射到 WebArchiver 的 `run_next()` 和 `record_attempt()` 语义。
- 把 frontier 接口标准化为 proto 定义，有助于后续对 frontier 策略版本做 A/B 测试。

## 建议优先借鉴

1. 把 frontier 的 pull/push 接口抽象为语言中立契约，而不是 Python 内部函数调用。
2. 用 gRPC 服务边界隔离 frontier 实现，为后续替换后端做准备。
3. 参考 proto 定义中的队列管理操作，补齐 WebArchiver frontier 的运维接口。

## 本轮已落地

- 新增 `scheduler.url_identity.frontier_service_contract_plan()`，输出 `urlfrontier-inspired-frontier-service-contract-plan-v1`，用于把 URLFrontier `GetURLs` / `SetURLs` pull/push 模型映射到当前 WebArchiver frontier 边界。
- 新增 HTTP `GET /api/frontier/service-contract-plan?expected_fetches_per_second=1000000&worker_count=2000&get_urls_batch_size=100&average_discovered_urls_per_fetch=20&average_get_url_entry_bytes=160&average_set_url_event_bytes=192&shard_count=1024`。
- contract model 固定为 `frontier_service_pull_geturls_push_seturls`，external reference 固定为 `crawler_commons_url_frontier_grpc_geturls_seturls`。
- `GetURLs` 当前映射到 `GET /api/frontier/ready-queue/claim-preview`、`POST /api/frontier/ready-queue/claim-next` 和 `POST /api/frontier/worker-tick`；这只是 batch GetURLs response shape / capacity plan，不是 runtime gRPC GetURLs service。
- `SetURLs` 当前映射到 `frontier_result_commit`、`frontier_attempts.result_json`、`topic_frontier_states` 和 `discovered_url_upsert_path`；这只是 result/discovery event envelope plan，不是外部 SetURLs ingest runtime。
- `ListQueues` / `DeleteQueue` 只映射到 `GET /api/frontier/jobs` 和 `crawl_jobs.status` 这类 crawl job control plane，不声明 URLFrontier queue admin。
- limitations 明确 `not_grpc_service`、`not_urlfrontier_implementation`、`not_batch_geturls_runtime`、`not_seturls_ingest_runtime`、`not_frontier_backend_replacement`、`not_worker_auth_protocol` 和 `raw_urls_not_returned`；当前 `FrontierRunner` 仍是 authoritative runtime，不返回 raw URLs。

## 参考资料

- <https://github.com/crawler-commons/url-frontier>
