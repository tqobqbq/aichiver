# Apache Nutch

## 基本信息

- 类型：开源可扩展搜索引擎爬虫
- 主线归属：主线 2
- GitHub：<https://github.com/apache/nutch>
- 官方站点：<https://nutch.apache.org/>
- GitHub stars：约 3.1k 量级，仓库活跃（本次调研时 GitHub API 直取异常，以下架构信息以官方文档为主）

## 公开资料里的实现框架细节

- Nutch 是典型的“搜索引擎 crawl lifecycle”体系。
- 关键对象和阶段都公开得很清楚：
  - Injector：把 seed 注入 CrawlDb
  - CrawlDb：持久化 URL 状态
  - Generate / Fetch / Parse / Update：分阶段处理
  - Segments：每轮 crawl 的批次产物
  - DeduplicationJob：去重
  - IndexingJob：索引输出
- 它的思想不是一张简单 frontier 表，而是：
  - URL 持久状态
  - 批次处理阶段
  - 去重与签名
  - index/export 阶段
- plugin model 很重：
  - parsing
  - scoring
  - protocol
  - url filtering
  - indexing
- `FetchSchedule` 把 `fetchTime`、`fetchInterval`、retry、gone page 和 `shouldFetch()` 明确建模为 URL 选择契约。
- `AdaptiveFetchSchedule` 会根据页面 changed / not changed 调整 refetch interval，并允许按 hostname 配置 min/max refetch interval；这说明 revisit policy 应该是可审计的调度策略，而不是写死在 runner 成功路径里。
- Generate / fetchlist 阶段把“按 due time、状态、score/filter 和 top-N 选择下一批 URL”与 fetcher 执行分离；这能避免 worker 把完整 CrawlDb 当成 live queue 扫描。
- ScoringFilter / URL normalizer / URL filter 把优先级、规范化和范围过滤作为插件边界，而不是混在 fetcher 里。

## 与 WebArchiver 的相同点

- 都不是单次 scrape，而是迭代型 crawl system。
- 都需要发现、调度、抓取、解析、更新状态、再索引。
- 都适合把“URL 状态”提升为一等公民。
- 都需要把 frontier state、fetch eligibility、score ranking、抓取执行和结果反馈拆开。
- WebArchiver 已有 `topic_frontier_states.next_eligible_at`、`frontier_ready_queue`、strategy scorecard、topic score 和 branch-yield evidence，可以映射到 Nutch generate / scoring 边界。

## 与 WebArchiver 的关键差异

- Nutch 主要面向搜索索引，不面向高保真归档回放。
- Nutch 偏 batch/segment 文化，WebArchiver 当前更偏在线控制面 + API + route package。
- Nutch 没有 WebArchiver 的 AI specialization 和 capture-centric render surface。
- Nutch segment 是 fetcher 输入批次；WebArchiver 当前 hot path 是 `frontier_ready_queue` claim / lease / attempt，不生成真正 Nutch segment。
- Nutch scoring 插件不等同于 WebArchiver 的 topic-learning loop；WebArchiver 的 score 还要结合主题命中、uncertainty、branch yield、generated-crawler saved-information yield 和 replay/archive 约束。

## 对本项目的启发

- `urls` 表不应该只装“当前能不能抓”这点轻状态，后续应该像 CrawlDb 一样承载更完整的 URL lifecycle。
- 可以引入类似 segment 的概念，即便不是完全 batch，也可以有“调度批次 / run cohort / crawl job snapshot”。
- 去重、签名、变更判断应该成为正式模块，不只是 incidental logic。
- scoring/filtering/indexing 最终要插件化，而不是全部写死在 baseline scripts 或应用层。
- refetch / revisit 应进入 strategy descriptor 和 URL lifecycle evidence；最小实现可以先用 `revisit_hint` 映射 interval，后续再接入签名 changed / not-modified 证据。
- 在 `run_next()` 和 `ready_queue` 之外，需要一个只读 generate-readiness profile：告诉 operator 当前 bounded projection 里有多少 URL 会进入 fetchlist、多少因状态/未来 eligible time/domain/suppression/topic floor 被跳过。
- top-N 需要作为显式字段暴露，不能让 bounded preview 被误读为完整 frontier。
- skip reason 必须低基数，且不返回 raw URL；候选只返回 URL id、hash prefix、topic score、priority 和 render flag。
- `min_topic_score` 可作为 topic-aware generate floor 的诊断参数，先不改变 live claim policy。

## 本轮落地

- `FrontierStrategyDescriptor` 新增 `refetch_policy`，随 `policy_snapshot_json` 和 decision audit 一起记录。
- 默认 refetch policy 以 `path_heuristics.revisit_hint` 为来源，把 `rapid` / `normal` / `slow` / `rare` 映射为 1 小时、7 天、30 天和 90 天。
- `FrontierRunner.run_next()` 成功路径现在会按选中 URL 的 `revisit_hint` 计算 `TopicFrontierState.revisit_after`，不再所有成功 capture 固定 7 天。
- `TopicFrontierState.next_eligible_at` 现在同步 retry / revisit 的下一次可执行时间，并由 `ix_topic_frontier_states_status_next_eligible_priority` 支持 compact ready-row scan；这借鉴 CrawlDb / FetchSchedule 把 URL 选择时间作为持久 URL lifecycle state 的思路，但仍不是新的 durable request queue。
- `frontier_strategy_versions.descriptor_json.refetch_policy` 会被校验：只允许 `source` 和四个正整数 interval 字段，避免 operator 写入不可执行的 revisit policy。
- 这仍不是完整 Nutch AdaptiveFetchSchedule：当前还没有把 HTTP 304、内容签名 changed / not-modified 或 host-specific min/max interval 接入 URL 状态。
- 新增 `scheduler.url_identity.frontier_refetch_due_window_plan()` 和 HTTP `GET /api/frontier/refetch-due-window-plan?expected_revisit_url_count=1000000000&due_window_seconds=86400&average_refetch_interval_seconds=604800&ready_bucket_seconds=300&shard_count=1024&average_due_row_bytes=128&target_page_size=1000&expected_changed_rate=0.2`。
- 响应 `nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1`，`refetch_model=crawldb_fetch_time_plus_ready_bucket_due_window`，按 FetchSchedule / CrawlDb-style due time 和 StormCrawler status stream / next fetch date vocabulary 估算 revisit URL 在 due window 中产生的 `estimated_due_url_count`、`estimated_refetches_per_second`、changed / unchanged count、due index bytes、per-shard sizing 和 ready bucket scan pressure。
- `adaptive_refetch_state` 把当前 `FrontierStrategyDescriptor.refetch_policy`、`topic_frontier_states.next_eligible_at` 和 `topic_frontier_states.revisit_after` 映射到 future `changed` / `not_modified` / host min-max interval adjustment inputs。
- limitations 明确 `capacity_plan_only`、`not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_runtime_due_window_scanner`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`；因此它只是 capacity diagnostic，不是完整 AdaptiveFetchSchedule runtime、StormCrawler status stream、HTTP 304 validator 或内容签名变更检测。
- 新增 `FrontierRunner.frontier_adaptive_refetch_status_profile()` 和 HTTP `GET /api/frontier/adaptive-refetch-status-profile?limit=1000`，把 Nutch `FetchSchedule` / `AdaptiveFetchSchedule` 的 due time / interval / changed evidence vocabulary 映射为当前 `topic_frontier_states` 的只读状态观察。
- 响应 `nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1`，source 为 `topic_frontier_states_refetch_metadata`，`adaptive_refetch_policy.reference_model=nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date`；当前 due 字段是 `topic_frontier_states.next_eligible_at`，fallback due 字段是 `topic_frontier_states.retry_after` 和 `topic_frontier_states.revisit_after`，content-change signal 是 `topic_frontier_states.last_content_signature`。
- profile 聚合 `due_now_count`、`waiting_count`、`stale_due_count`、`overdue_bucket_counts`、`future_wait_bucket_counts`、`revisit_hint_counts` 和 `adaptive_refetch_evidence`，并把 revisit interval 映射回 `FrontierStrategyDescriptor.refetch_policy` 的 rapid / normal / slow / rare hints。
- limitations 明确 `read_only_profile`、`bounded_recent_frontier_states_only`、`not_full_due_window_scan`、`not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`；因此它是当前 runtime metadata observation，不是 Nutch AdaptiveFetchSchedule runtime、full due-window scan、HTTP validator、content-change detector 或 worker claim。
- 新增 `GET /api/captures/http-validator-coverage-profile`，响应 `norconex-nutch-inspired-capture-http-validator-coverage-profile-v1`，把 Nutch AdaptiveFetchSchedule 后续所需的 ETag / Last-Modified / HTTP 304 / payload digest evidence 先落成 capture 层只读覆盖率 profile。它只读取 recent capture metadata 和 artifact digest metadata，不返回 raw URL、raw header values 或 payload bytes；limitations 包含 `not_conditional_fetch_runtime`、`not_http_validator_store`、`not_adaptive_fetchschedule_runtime`、`not_ready_queue_mutation` 和 `not_content_change_detector`，因此仍不是 AdaptiveFetchSchedule runtime 或 content changed/not-modified 判定器。
- 新增 `FrontierRunner.frontier_generate_readiness_profile()`。
- 新增 HTTP `GET /api/frontier/generate-readiness-profile?limit=100&top_n=25&min_topic_score=50`。
- 响应 `nutch-inspired-frontier-generate-readiness-profile-v1`，输出 `eligible_candidate_count`、`fetchlist_candidate_count`、`fetchlist_truncated`、`skip_reason_counts`、`status_counts`、`candidate_score_summary` 和 bounded `fetchlist_candidates`。
- `fetchlist_candidates` 不返回 raw URL，只返回 `url_id`、`canonical_hash_prefix`、`host_hash_prefix`、status、priority/topic/uncertainty/branch-yield score、render flag 和 next eligible time。
- limitations 明确 `bounded_projection_only`、`not_nutch_crawldb_segment_generator`、`not_full_frontier_queue`、`not_live_claim`、`not_fetch_segment_writer` 和 `raw_urls_not_returned`。

## 建议优先借鉴

1. URL 持久状态模型。
2. generate/fetch/parse/update 的阶段化。
3. content signature / dedup / recrawl 判断。
4. scoring/filter/indexing 的插件边界。
5. 把 ready queue sync 进一步演化成后台 generate worker，明确 generate batch id、top-N、topic floor 和 segment/fetchlist evidence。
6. 把 strategy scoring plugin 化，但仍通过 WebArchiver 的 activation gate 和 scorecard 控制生效。
7. 将 CrawlDb-style due time / status / score selection 与 ready queue worker lease 结合，避免 runtime projection fallback 长期承担热路径。

## 参考资料

- <https://github.com/apache/nutch>
- <https://nutch.apache.org/>
- <https://cwiki.apache.org/confluence/display/NUTCH/NutchTutorial>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/Injector.html>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/CrawlDb.html>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/DeduplicationJob.html>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/FetchSchedule.html>
- <https://nutch.apache.org/documentation/javadoc/api/org/apache/nutch/crawl/AdaptiveFetchSchedule.html>
