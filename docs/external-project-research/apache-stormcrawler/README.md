# Apache StormCrawler

## 基本信息

- 类型：基于 Apache Storm 的低延迟分布式爬虫组件集
- 主线归属：主线 2
- GitHub：<https://github.com/apache/stormcrawler>
- 官方文档：<https://stormcrawler.apache.org/docs/>
- GitHub stars：976（截至 2026-05-14）
- 最近活跃：`2026-05-11T16:05:24Z`

## 公开资料里的实现框架细节

- 不是单体框架，而是“building blocks for scalable crawlers”。
- 官方 archetype 直接生成 crawl topology。
- 典型运行模型基于 Storm topology，把 crawl 流程拆成多个 stage：
  - spout
  - fetcher
  - parser bolt
  - filters
  - status updates
  - metrics / output bolts
- 配置文件也明确围绕 topology 和 stage wiring 展开。
- 这是标准 streaming crawler 思维：
  - URL 不是在一个函数里从头跑到尾
  - 各阶段都可扩、可观测、可并行

## 与 WebArchiver 的相同点

- 都想做持续迭代抓取，不是一次性批任务。
- 都需要对每个 URL 的生命周期做细粒度追踪。
- 都需要良好的可观测性和 worker 拆分。

## 与 WebArchiver 的关键差异

- StormCrawler 基于 Storm，天然偏流式拓扑；WebArchiver 当前还是应用内编排为主。
- StormCrawler 不关心你的 replay/render/AI specialization。
- WebArchiver 需要比它更强的治理层和证据层。

## 对本项目的启发

- `FrontierRunner` 不应长期同时承担：
  - 选 URL
  - 抓 URL
  - 解析页面
  - 更新状态
  - 决定后续发现
- 更合理的是逐步拆成 stage：
  - scheduler claim
  - capture worker
  - parse/discovery
  - scoring/update
  - indexing/review
- 一旦拆出 stage，topic scoring、人工 review、render escalation、dedupe 这些就更容易加在正确位置。
- 本轮已借鉴为 `GET /api/frontier/next-decision` 的 `status_flow_summary`：用 `profile=stormcrawler-inspired-url-status-v1` 把 runtime frontier projection 中的 URL status 聚合为 `scheduler_selectable`、`waiting`、`suppressed`、`terminal` 和 `unknown` stage counts。
- `status_flow_summary.status_counts` 保留原始 projected status 分布，`stage_counts` 则给 operator 一个 StormCrawler-style status update / topology stage 视角，便于区分“可调度”“等待中”“已抑制”和“终态”。
- 这仍不是 Storm topology，也不是异步 worker 流；它是同步 run-next 演进到 stage 化调度之前的轻量观测边界。
- 本轮进一步把 status stream / next fetch date vocabulary 借鉴到 `scheduler.url_identity.frontier_refetch_due_window_plan()` 和 HTTP `GET /api/frontier/refetch-due-window-plan?expected_revisit_url_count=1000000000&due_window_seconds=86400&average_refetch_interval_seconds=604800&ready_bucket_seconds=300&shard_count=1024&average_due_row_bytes=128&target_page_size=1000&expected_changed_rate=0.2`。
- 响应 `nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1`，与 Nutch `FetchSchedule` / `AdaptiveFetchSchedule` vocabulary 合并，使用 `refetch_model=crawldb_fetch_time_plus_ready_bucket_due_window` 估算 revisit URL 在 due window 内的 refetch pressure、ready bucket scan pressure、changed / unchanged count 和 per-shard sizing。
- 当前运行时映射仍是 `topic_frontier_states.next_eligible_at`、`topic_frontier_states.revisit_after`、`frontier_ready_queue` 和 `frontier_attempts`；limitations 明确 `not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_runtime_due_window_scanner`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`，因此它不是 StormCrawler topology、真实 status stream、next-fetch-date runtime 或 Nutch AdaptiveFetchSchedule runtime。
- 本轮再补一个 runtime observation：`FrontierRunner.frontier_adaptive_refetch_status_profile()` 和 HTTP `GET /api/frontier/adaptive-refetch-status-profile?limit=1000` 返回 `nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1`，source 为 `topic_frontier_states_refetch_metadata`。
- `adaptive_refetch_policy.reference_model=nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date`；当前 due 字段是 `topic_frontier_states.next_eligible_at`，fallback due 字段是 `topic_frontier_states.retry_after` 和 `topic_frontier_states.revisit_after`，content-change signal 是 `topic_frontier_states.last_content_signature`，status stream field 是 `crawl_status`。
- profile 聚合 `due_now_count`、`waiting_count`、`stale_due_count`、`overdue_bucket_counts`、`future_wait_bucket_counts`、`revisit_hint_counts` 和 `adaptive_refetch_evidence`，用于 operator 观察 queued / retry / revisit rows 的等待压力和 refetch evidence coverage。
- limitations 明确 `read_only_profile`、`bounded_recent_frontier_states_only`、`not_full_due_window_scan`、`not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`；因此它不是 StormCrawler topology、真实 status stream、ready queue mutation、worker lease 或 crawler execution。

## 建议优先借鉴

1. stage 化和事件流化。
2. 每一阶段独立指标和审计。
3. 把同步 “run-next” 逐步演进成可恢复 worker 流程。

## 参考资料

- <https://github.com/apache/stormcrawler>
- <https://stormcrawler.apache.org/docs/>
- <https://stormcrawler.apache.org/docs/quickstart/>
